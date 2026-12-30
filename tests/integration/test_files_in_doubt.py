"""M3-06: a file an interrupted stage may have written, over an older version.

A stage moves its files before their sidecars. If it dies between the two,
the file no longer matches the sidecar of the version before it, as after a
hand edit; the open stage in the log tells the two apart. The model is
scripted by role, nothing is executed, and the people and files are synthetic.
"""

import importlib
import os
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner
from workflow_scripts import CODE, METHOD, QUESTION, configure_models, services, switch_gates_off

from utux.core.approvals import answer_approval
from utux.core.status import project_status
from utux.core.workflow import resume_workflow, run_workflow
from utux.errors import (
    ApprovalAnswerError,
    ArtifactAcceptError,
    RunPausedError,
    RunRefusedError,
    VerifyInputError,
)
from utux.events.log import EventLog
from utux.schemas.approval import Decision
from utux.schemas.artifact_metadata import ArtifactMetadata, load_artifact_metadata
from utux.schemas.claim_ledger import ClaimLedgerEntry, ClaimStatus
from utux.schemas.common import Stage
from utux.schemas.event import Event, EventType
from utux.schemas.project_config import DataPolicy
from utux.verification.review import review_claim
from utux.verification.verify import verify_project
from utux.workspace.hashing import hash_file
from utux.workspace.project import init_project
from utux.workspace.staleness import accept_artifact
from utux.workspace.validation import validate_project

cli = importlib.import_module("utux.cli.app")
runner = CliRunner(env={"NO_COLOR": "1", "TERM": "dumb"})
SECOND = "print('synthetic second code')\n"
HAND = "print('synthetic code, written by hand')\n"


class _CrashError(Exception):
    """A synthetic crash."""


class _NoCalls:
    """A caller for a check of numbers only: no model is asked."""

    def call(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("no model call is expected")


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    config = tmp_path / "synthetic.gitconfig"
    config.write_text(
        "[user]\n\tname = Synthetic Person\n\temail = person@example.org\n", encoding="utf-8"
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    project = init_project(tmp_path / "p", budget_usd=5, data_policy=DataPolicy.LOCAL_ONLY)
    (project / "inputs" / "question.md").write_text(QUESTION, encoding="utf-8")
    configure_models(project)
    switch_gates_off(project)
    return project


def _gate(project: Path, name: str) -> None:
    config = project / "utux.yaml"
    text = config.read_text(encoding="utf-8")
    assert f"    {name}: false\n" in text
    config.write_text(text.replace(f"    {name}: false\n", f"    {name}: true\n"), "utf-8")


def _events(project: Path, kind: EventType) -> list[Event]:
    return [e for e in EventLog(project / "events.jsonl") if e.type is kind]


def _sidecar(project: Path, artifact_id: str) -> ArtifactMetadata:
    return load_artifact_metadata(project / ".utux" / "meta" / f"{artifact_id}.json")


def _versions(project: Path, name: str) -> list[str]:
    return sorted(p.stem for p in (project / ".utux" / "meta").glob(f"{name}-v*.json"))


def _die_before(project: Path, artifact_id: str, act: Callable[[], object]) -> None:
    """Do something that dies after the files moved and before this sidecar does."""
    replace = os.replace

    def dying(source: Any, target: Any) -> None:
        if Path(target) == project / ".utux" / "meta" / f"{artifact_id}.json":
            raise _CrashError
        replace(source, target)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("utux.core.workflow.os.replace", dying)
        with pytest.raises(_CrashError):
            act()


def _half_moved_code(project: Path) -> str:
    """code/main.py of a second implementation, beside the sidecar of the first; its run."""
    if not _versions(project, "code"):
        run_workflow(project, services(project), from_stage=Stage.METHODOLOGY)
    shutil.rmtree(project / ".utux" / "cache", ignore_errors=True)
    _die_before(
        project,
        "code-v002",
        lambda: run_workflow(
            project, services(project, (SECOND,)), from_stage=Stage.IMPLEMENTATION
        ),
    )
    assert (project / "code" / "main.py").read_text(encoding="utf-8") == SECOND
    assert _versions(project, "code") == ["code-v001"]
    return _events(project, EventType.RUN_STARTED)[-1].event_id


def _untouched(project: Path) -> None:
    assert _versions(project, "code") == ["code-v001"]
    assert (project / "code" / "main.py").read_text(encoding="utf-8") == SECOND


def _verify(project: Path) -> list[ClaimLedgerEntry]:
    verify_project(project, _NoCalls(), {})  # type: ignore[arg-type]
    lines = (project / "claims.jsonl").read_text(encoding="utf-8").splitlines()
    return [ClaimLedgerEntry.from_json(line, "ledger") for line in lines]


# utux run


def test_a_run_that_would_read_the_file_is_refused(project: Path) -> None:
    run = _half_moved_code(project)
    with pytest.raises(RunRefusedError) as caught:
        run_workflow(project, services(project), from_stage=Stage.EXPERIMENT, supplied_by="jane")
    message = str(caught.value)
    assert f"the implementation stage of run {run} started and did not end" in message
    assert f"utux run {project} --from experiment --supplied code/main.py" in message
    _untouched(project)


def test_a_run_that_writes_the_file_again_leaves_it_until_then(project: Path) -> None:
    _half_moved_code(project)
    run_workflow(
        project, services(project), from_stage=Stage.METHODOLOGY, to_stage=Stage.METHODOLOGY
    )
    _untouched(project)
    # Still in doubt: no run has checked the file or written it since.
    assert [d.path for d in project_status(project).in_doubt] == ["code/main.py"]


def test_supplied_records_it_as_built_from_the_older_version(project: Path) -> None:
    _half_moved_code(project)
    shown: list[Any] = []
    run_services = services(project)
    run_services.start_shown = shown.append
    run_workflow(project, run_services, supplied=("code/main.py",), supplied_by="jane")
    version = _sidecar(project, "code-v002")
    assert (version.created_by, version.input_artifacts) == ("human:jane", ("code-v001",))
    assert [f.artifact_id for f in shown[0].supplied] == ["code-v002"]
    assert _events(project, EventType.RUN_STARTED)[-1].data["first_stage"] == "experiment"
    # What was built from the older version is stale, as after an edit.
    assert _sidecar(project, "metrics-v001").state.value == "stale"
    assert validate_project(project).problems == ()
    # It decides where later runs start, as any supplied file.
    run_workflow(project, services(project))
    assert _events(project, EventType.RUN_STARTED)[-1].data["first_stage"] == "experiment"


def test_resuming_after_a_route_back_does_not_take_it_for_an_edit(project: Path) -> None:
    # The first pass finished the implementation, so its output is one the
    # resumed run compares; the second pass, after the route back, half-moved it.
    literal = "row = {'value': 0.97}\n"
    _die_before(
        project,
        "code-v002",
        lambda: run_workflow(
            project,
            services(project, (METHOD, literal, SECOND), runs=2),
            from_stage=Stage.METHODOLOGY,
        ),
    )
    assert _events(project, EventType.ROUTE_BACK)[0].data["to_stage"] == "implementation"
    resume_workflow(project, services(project, (SECOND,)))
    assert _sidecar(project, "code-v002").created_by == "agent:implementer"
    assert _versions(project, "code") == ["code-v001", "code-v002"]
    assert _events(project, EventType.RUN_RESTARTED) == []


def test_a_real_edit_after_a_route_back_is_still_an_edit(project: Path) -> None:
    literal = "row = {'value': 0.97}\n"

    def stop(node: str) -> None:
        if node == "implementation" and _versions(project, "code"):
            raise _CrashError

    with pytest.raises(_CrashError):
        run_workflow(
            project,
            services(project, (METHOD, literal), before_stage=stop),
            from_stage=Stage.METHODOLOGY,
        )
    (project / "code" / "main.py").write_text(HAND, encoding="utf-8")
    resume_workflow(project, services(project))
    assert _sidecar(project, "code-v002").created_by == "human:unknown"


def test_a_later_run_that_checked_the_file_ends_the_doubt(project: Path) -> None:
    run_workflow(project, services(project), from_stage=Stage.METHODOLOGY)
    shutil.rmtree(project / ".utux" / "cache")

    def fail(node: str, moment: str) -> None:
        if moment == "staged":
            raise _CrashError

    with pytest.raises(_CrashError):
        run_workflow(
            project,
            services(project, (SECOND,), inside_stage=fail),
            from_stage=Stage.IMPLEMENTATION,
        )
    # Nothing moved: the file is still code-v001, and the next run checks that.
    _gate(project, "experiment_plan")
    with pytest.raises(RunPausedError) as paused:
        run_workflow(project, services(project), from_stage=Stage.EXPERIMENT)
    (project / "code" / "main.py").write_text(HAND, encoding="utf-8")
    assert project_status(project).in_doubt == ()
    answer_approval(project, paused.value.approval_id, Decision.EDIT, person="jane")
    resume_workflow(project, services(project))
    assert _sidecar(project, "code-v002").created_by == "human:jane"


# approve, review, accept


def _paused_at_the_method_gate(project: Path) -> str:
    _half_moved_code(project)
    _gate(project, "method")
    with pytest.raises(RunPausedError) as paused:
        run_workflow(project, services(project), from_stage=Stage.METHODOLOGY)
    return paused.value.approval_id


def test_approve_leaves_it_alone_and_names_it(project: Path) -> None:
    approval_id = _paused_at_the_method_gate(project)
    result = runner.invoke(
        cli.app, ["approve", str(project), approval_id, "approve", "--by", "jane"]
    )
    assert result.exit_code == 0, result.output
    assert len([x for x in result.output.splitlines() if "code/main.py is in doubt" in x]) == 1
    _untouched(project)


@pytest.mark.parametrize("decision", [Decision.EDIT, Decision.APPROVE])
def test_approving_the_file_itself_is_refused(project: Path, decision: Decision) -> None:
    _gate(project, "experiment_plan")
    with pytest.raises(RunPausedError) as paused:
        run_workflow(project, services(project), from_stage=Stage.METHODOLOGY)
    _half_moved_code(project)
    with pytest.raises(ApprovalAnswerError, match=r"code/main\.py is in doubt"):
        answer_approval(project, paused.value.approval_id, decision, person="jane")
    assert not (project / "approvals" / f"{paused.value.approval_id}.response.json").exists()
    _untouched(project)


def test_review_leaves_it_alone_and_names_it(project: Path) -> None:
    run_workflow(project, services(project), from_stage=Stage.METHODOLOGY)
    claim = _verify(project)[0]
    assert claim.status is ClaimStatus.VERIFIED
    _half_moved_code(project)
    review_claim(project, claim.id, ClaimStatus.VERIFIED, note=None, person="jane")
    _untouched(project)
    result = runner.invoke(cli.app, ["review", str(project), claim.id, "verified", "--by", "jane"])
    assert result.exit_code == 0, result.output
    assert len([x for x in result.output.splitlines() if "code/main.py is in doubt" in x]) == 1
    _untouched(project)


def test_accept_leaves_it_alone_and_refuses_the_file_itself(project: Path) -> None:
    run_workflow(project, services(project), from_stage=Stage.METHODOLOGY)
    _half_moved_code(project)
    method = project / "method.md"
    method.write_text(method.read_text(encoding="utf-8") + "\nSynthetic edit.\n", encoding="utf-8")
    result = runner.invoke(cli.app, ["accept", "metrics-v001", str(project), "--by", "jane"])
    assert result.exit_code == 0, result.output
    assert len([x for x in result.output.splitlines() if "code/main.py is in doubt" in x]) == 1
    # code-v001 is stale too now, but the file is not known to be that version.
    with pytest.raises(ArtifactAcceptError, match=r"code/main\.py is in doubt"):
        accept_artifact(project, "code-v001", person="jane")
    _untouched(project)


# utux verify


def test_verify_gives_no_verdict_on_evidence_that_rests_on_it(project: Path) -> None:
    run_workflow(project, services(project), from_stage=Stage.METHODOLOGY)
    assert [c.status for c in _verify(project)] == [ClaimStatus.VERIFIED]
    _half_moved_code(project)
    (claim,) = _verify(project)
    assert claim.status is ClaimStatus.UNVERIFIED
    assert [r.value for r in claim.reasons] == ["evidence_in_doubt"]
    assert "evidence_in_doubt" in (project / "verification.md").read_text(encoding="utf-8")
    _untouched(project)


def test_verify_refuses_a_text_in_doubt(project: Path) -> None:
    run_workflow(project, services(project), from_stage=Stage.METHODOLOGY)
    old = (project / "results.md").read_text(encoding="utf-8")
    claims = (project / "claims.jsonl").read_text(encoding="utf-8")
    report = (project / "verification.md").read_text(encoding="utf-8")
    shutil.rmtree(project / ".utux" / "cache")
    _die_before(
        project,
        "results-v002",
        lambda: run_workflow(project, services(project), from_stage=Stage.EXPERIMENT),
    )
    assert (project / "results.md").read_text(encoding="utf-8") != old
    with pytest.raises(VerifyInputError, match=r"results\.md is in doubt"):
        _verify(project)
    assert (project / "claims.jsonl").read_text(encoding="utf-8") == claims
    assert (project / "verification.md").read_text(encoding="utf-8") == report
    assert _versions(project, "results") == ["results-v001"]


# utux status and utux validate


def test_status_and_validate_name_it(project: Path) -> None:
    run = _half_moved_code(project)
    result = runner.invoke(cli.app, ["status", str(project)])
    assert result.exit_code == 0, result.output
    assert f"code/main.py is in doubt: the implementation stage of run {run}" in result.output
    report = validate_project(project)
    warnings = [(w.file, w.code) for w in report.warnings]
    assert ("code/main.py", "file_in_doubt") in warnings
    # The hash still does not match, and that is still a problem.
    assert [p.code for p in report.problems] == ["content_hash_mismatch"]


def test_a_file_with_no_sidecar_is_named_too(project: Path) -> None:
    _die_before(
        project,
        "code-v001",
        lambda: run_workflow(project, services(project), from_stage=Stage.METHODOLOGY),
    )
    assert [d.path for d in project_status(project).in_doubt] == ["code/main.py"]
    assert [w.code for w in validate_project(project).warnings] == ["file_in_doubt"]


# A person's version is never lost


def _kept(project: Path) -> list[str]:
    kept = []
    for event in _events(project, EventType.FILE_KEPT):
        path = project / str(event.data["kept_path"])
        assert hash_file(path) == event.data["content_hash"]
        kept.append(path.read_text(encoding="utf-8"))
    return kept


def _no_commits(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Signing fails, so guided mode runs without commits."""
    config = Path(os.environ["GIT_CONFIG_GLOBAL"])
    config.write_text(
        config.read_text(encoding="utf-8")
        + "[commit]\n\tgpgsign = true\n[gpg]\n\tprogram = /bin/false\n",
        encoding="utf-8",
    )


def test_a_supplied_file_is_kept_when_commits_are_off(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_commits(project, monkeypatch)
    (project / "code").mkdir(exist_ok=True)
    (project / "code" / "main.py").write_text(HAND, encoding="utf-8")
    outcome = run_workflow(
        project, services(project), from_stage=Stage.METHODOLOGY, supplied_by="jane"
    )
    assert not outcome.commits
    assert _sidecar(project, "code-v001").created_by == "human:jane"
    assert _kept(project) == [HAND]


def test_a_supplied_file_that_git_holds_needs_no_copy(project: Path) -> None:
    (project / "code").mkdir(exist_ok=True)
    (project / "code" / "main.py").write_text(HAND, encoding="utf-8")
    run_workflow(project, services(project), from_stage=Stage.METHODOLOGY, supplied_by="jane")
    assert _kept(project) == []


def test_a_recorded_edit_not_yet_committed_is_kept(project: Path) -> None:
    # The new run records the edit as method-v002, and replaces it before any commit.
    run_workflow(project, services(project), from_stage=Stage.METHODOLOGY)
    shutil.rmtree(project / ".utux" / "cache")
    (project / "method.md").write_text("Synthetic edit.\n- metric: r2\n", encoding="utf-8")
    run_workflow(project, services(project), from_stage=Stage.METHODOLOGY)
    assert _sidecar(project, "method-v002").created_by == "human:unknown"
    assert _kept(project) == ["Synthetic edit.\n- metric: r2\n"]


def test_an_edit_saved_at_a_gate_is_kept_when_commits_are_off(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_commits(project, monkeypatch)
    _gate(project, "method")
    with pytest.raises(RunPausedError) as paused:
        run_workflow(project, services(project), from_stage=Stage.METHODOLOGY)
    edited = "Synthetic method, saved at the gate.\n- metric: r2\n"
    (project / "method.md").write_text(edited, encoding="utf-8")
    answer_approval(project, paused.value.approval_id, Decision.EDIT, person="jane")
    resume_workflow(project, services(project, (CODE,)))
    assert _sidecar(project, "method-v002").created_by == "human:jane"
    shutil.rmtree(project / ".utux" / "cache")
    with pytest.raises(RunPausedError):
        run_workflow(project, services(project), from_stage=Stage.METHODOLOGY)
    assert _kept(project) == [edited]


# Forced to disk


def test_the_moves_are_on_disk_before_the_stage_ends(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    steps: list[tuple[str, str]] = []
    fsync, replace = os.fsync, os.replace

    def relative(path: str) -> str:
        return os.path.relpath(path, project)

    def recorded_fsync(fd: int) -> None:
        steps.append(("sync", relative(os.readlink(f"/proc/self/fd/{fd}"))))
        fsync(fd)

    def recorded_replace(source: Any, target: Any) -> None:
        steps.append(("move", relative(os.fspath(target))))
        replace(source, target)

    marks: dict[str, int] = {}

    def mark(node: str, moment: str) -> None:
        if node == "implementation":
            marks[moment] = len(steps)

    monkeypatch.setattr("os.fsync", recorded_fsync)
    monkeypatch.setattr("os.replace", recorded_replace)
    run_workflow(project, services(project, inside_stage=mark), from_stage=Stage.METHODOLOGY)
    # `moved` is called before stage_end is appended.
    during = steps[marks["staged"] : marks["moved"]]
    file, sidecar = ("move", "code/main.py"), ("move", ".utux/meta/code-v001.json")
    synced = ("sync", ".utux/staging/implementation/code/main.py")
    assert during.index(synced) < during.index(file)
    # The file's directory, then the sidecar, then its directory.
    assert during.index(file) < during.index(("sync", "code")) < during.index(sidecar)
    assert ("sync", ".utux/meta") in during[during.index(sidecar) :]
    assert not [s for s in during if s[1] == "events.jsonl"]
