"""M3-06: where a run starts, and files a person supplies.

The model is scripted by role; nothing is executed. The people `jane` and
`alex` and every supplied file are synthetic.
"""

import dataclasses
import importlib
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from literature_scripts import CLEAR, scripted_sources
from test_ideation_stage import _critique, _ideas
from test_literature_stage import _critic
from typer.testing import CliRunner
from workflow_scripts import (
    CODE,
    METHOD,
    METHOD_MD,
    QUESTION,
    RoleScriptedProvider,
    configure_models,
    services,
    switch_gates_off,
)

from utux.cli import app
from utux.core.approvals import answer_approval
from utux.core.entry import RunStart
from utux.core.workflow import WorkflowServices, resume_workflow, run_or_resume, run_workflow
from utux.errors import MethodFormatError, RunPausedError, RunRefusedError
from utux.events.log import EventLog
from utux.schemas.approval import Decision, load_approval_request
from utux.schemas.artifact_metadata import ArtifactMetadata, load_artifact_metadata
from utux.schemas.common import Stage
from utux.schemas.event import Event, EventType
from utux.schemas.project_config import DataPolicy
from utux.workspace.hashing import hash_file
from utux.workspace.project import init_project
from utux.workspace.validation import validate_project

cli = importlib.import_module("utux.cli.app")
runner = CliRunner(env={"NO_COLOR": "1", "TERM": "dumb"})
HAND_CODE = "print('synthetic code, written by hand')\n"


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A project with no input file and every gate of stages 1 to 5 off."""
    config = tmp_path / "synthetic.gitconfig"
    config.write_text(
        "[user]\n\tname = Synthetic Person\n\temail = person@example.org\n", encoding="utf-8"
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    project = init_project(tmp_path / "p", budget_usd=5, data_policy=DataPolicy.LOCAL_ONLY)
    configure_models(project)
    switch_gates_off(project)
    # A supplied idea passes the idea gate since M3-07 (test_ideation_stage.py).
    file = project / "utux.yaml"
    text = file.read_text(encoding="utf-8")
    assert text.count("    idea: null\n") == 1
    file.write_text(text.replace("    idea: null\n", "    idea: false\n"), encoding="utf-8")
    return project


def _write(project: Path, *paths: str) -> None:
    contents = {"method.md": METHOD_MD, "code/main.py": HAND_CODE}
    for path in paths:
        target = project / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(contents.get(path, f"Synthetic text of {path}.\n"), encoding="utf-8")


def _events(project: Path, kind: EventType) -> list[Event]:
    return [e for e in EventLog(project / "events.jsonl") if e.type is kind]


def _started(project: Path) -> tuple[object, object]:
    data = _events(project, EventType.RUN_STARTED)[-1].data
    return data["entry_stage"], data["first_stage"]


def _nodes(project: Path) -> list[object]:
    run = _events(project, EventType.RUN_STARTED)[-1].event_id
    return [e.data["node"] for e in _events(project, EventType.STAGE_START) if e.run_id == run]


def _sidecar(project: Path, artifact_id: str) -> ArtifactMetadata:
    return load_artifact_metadata(project / ".utux" / "meta" / f"{artifact_id}.json")


def _has_sidecar(project: Path, artifact_id: str) -> bool:
    return (project / ".utux" / "meta" / f"{artifact_id}.json").exists()


def _all_stages(project: Path) -> WorkflowServices:
    """Scripted services with the answers of stages 1 and 2 too."""
    found = services(project, (_ideas(), _critique(), _critic(), *CLEAR, METHOD, CODE))
    found.literature = scripted_sources()
    return found


def _asked(run_services: Any, role: str) -> str:
    provider = run_services.provider
    assert isinstance(provider, RoleScriptedProvider)
    return provider.of(role)[0].messages[-1].content


# The inputs decide the entry stage


@pytest.mark.parametrize(
    ("files", "entry"),
    [
        (("question",), "ideation"),
        (("data",), "ideation"),
        (("question", "data"), "ideation"),
        (("hypothesis",), "literature"),
        (("hypothesis", "question"), "literature"),
        (("hypothesis", "data"), "literature"),
        (("hypothesis", "question", "data"), "literature"),
    ],
)
def test_the_inputs_decide_the_entry_stage(
    project: Path, files: tuple[str, ...], entry: str
) -> None:
    _write(project, *(f"inputs/{name}.md" for name in files))
    run_workflow(project, _all_stages(project))
    assert _started(project) == (entry, entry)
    assert _nodes(project)[0] == entry


def test_other_input_files_stay_context_but_decide_nothing(project: Path) -> None:
    _write(project, "inputs/hypothesis.md", "inputs/notes.md")
    run_services = _all_stages(project)
    run_workflow(project, run_services)
    assert _started(project) == ("literature", "literature")
    assert "Synthetic text of inputs/notes.md." in _asked(run_services, "methodologist")


@pytest.mark.parametrize("extra", [(), ("inputs/notes.md",)])
@pytest.mark.parametrize("from_stage", [None, Stage.METHODOLOGY])
def test_a_project_with_nothing_to_start_from_is_refused(
    project: Path, extra: tuple[str, ...], from_stage: Stage | None
) -> None:
    _write(project, *extra)
    with pytest.raises(RunRefusedError) as caught:
        run_workflow(project, services(project), from_stage=from_stage)
    message = str(caught.value)
    assert "\n" not in message
    for name in ("inputs/question.md", "inputs/hypothesis.md", "inputs/data.md"):
        assert name in message
    assert _events(project, EventType.RUN_STARTED) == []


def test_an_explicit_from_wins_and_both_stages_are_recorded(project: Path) -> None:
    _write(project, "inputs/question.md", "method.md")
    run_workflow(project, services(project), from_stage=Stage.METHODOLOGY, supplied_by="jane")
    assert _started(project) == ("implementation", "methodology")
    assert _nodes(project)[0] == "methodology"
    # The person's version was recorded, and committed, before it was replaced.
    assert _sidecar(project, "method-v001").created_by == "human:jane"
    assert _sidecar(project, "method-v002").created_by == "agent:methodologist"
    subjects = subprocess.run(
        ["git", "-C", str(project), "log", "--format=%s"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "utux: supplied files (" in subjects


# Files a person supplies


@pytest.mark.parametrize(
    ("files", "entry", "first"),
    [
        (("idea.md",), "literature", "literature"),
        (("literature.md",), "methodology", "methodology"),
        (("method.md",), "implementation", "implementation"),
        (("method.md", "code/main.py"), "experiment", "experiment"),
        # Latest in stage order.
        (("idea.md", "method.md"), "implementation", "implementation"),
    ],
)
def test_a_supplied_file_starts_the_run_after_its_stage(
    project: Path, files: tuple[str, ...], entry: str, first: str
) -> None:
    _write(project, *files)
    run_workflow(project, _all_stages(project), supplied_by="jane")
    assert _started(project) == (entry, first)
    assert _nodes(project)[0] == first
    names = {"code/main.py": "code"}
    for path in files:
        sidecar = _sidecar(project, f"{names.get(path, path.removesuffix('.md'))}-v001")
        assert (sidecar.path, sidecar.created_by) == (path, "human:jane")
        # What it was built from is not known, so nothing is claimed.
        assert sidecar.input_artifacts == ()
    assert validate_project(project).problems == ()


def test_latest_means_stage_order_not_file_time(project: Path) -> None:
    _write(project, "method.md", "code/main.py")
    os.utime(project / "code" / "main.py", (1_000_000, 1_000_000))
    os.utime(project / "method.md", (2_000_000, 2_000_000))
    run_workflow(project, services(project), supplied_by="jane")
    assert _started(project) == ("experiment", "experiment")


def test_a_supplied_idea_reaches_the_methodologist_and_is_an_input(project: Path) -> None:
    _write(project, "idea.md")
    run_services = _all_stages(project)
    run_workflow(project, run_services, supplied_by="jane")
    assert "Synthetic text of idea.md." in _asked(run_services, "methodologist")
    assert _sidecar(project, "method-v001").input_artifacts == (
        "idea-v001",
        "literature-v001",
    )


def test_code_supplied_without_the_method_is_refused(project: Path) -> None:
    _write(project, "inputs/question.md", "code/main.py")
    with pytest.raises(RunRefusedError, match=r"method\.md"):
        run_workflow(project, services(project), supplied_by="jane")
    assert not _has_sidecar(project, "code-v001")
    assert _events(project, EventType.RUN_STARTED) == []


def test_a_supplied_method_that_names_no_metric_does_not_reach_the_experiment(
    project: Path,
) -> None:
    # The metric check after the analysis would have nothing to check.
    _write(project, "method.md", "code/main.py")
    (project / "method.md").write_text("Synthetic method, no metric.\n", encoding="utf-8")
    with pytest.raises(MethodFormatError):
        run_workflow(project, services(project), supplied_by="jane")
    assert _events(project, EventType.RUN_STARTED) == []


def test_a_supplied_file_needs_a_person(project: Path) -> None:
    _write(project, "method.md")
    for person in (None, "Jane Doe", "unknown"):
        with pytest.raises(RunRefusedError, match="--by"):
            run_workflow(project, services(project), supplied_by=person)
    assert not _has_sidecar(project, "method-v001")


def test_supplied_code_passes_the_experiment_plan_gate(project: Path) -> None:
    config = project / "utux.yaml"
    text = config.read_text(encoding="utf-8")
    config.write_text(
        text.replace("    experiment_plan: false\n", "    experiment_plan: null\n"), "utf-8"
    )
    _write(project, "method.md", "code/main.py")
    run_services = services(project)
    with pytest.raises(RunPausedError) as paused:
        run_workflow(project, run_services, supplied_by="jane")
    request = load_approval_request(
        project / "approvals" / f"{paused.value.approval_id}.request.json"
    )
    assert (request.path, request.artifact_id) == ("code/main.py", "code-v001")
    assert run_services.executor.steps == []  # type: ignore[attr-defined]


def test_supplied_code_passes_the_checks_after_the_analysis(project: Path) -> None:
    # The scripted run reports r2 0.97, which this code gives as the value.
    _write(project, "method.md", "code/main.py")
    (project / "code" / "main.py").write_text(
        "row = {'metric': 'r2', 'value': 0.97}\n", encoding="utf-8"
    )
    run_workflow(project, services(project, (CODE,), runs=2), supplied_by="jane")
    (route,) = _events(project, EventType.ROUTE_BACK)
    assert route.data["finding"] == "hardcoded_metric"


def test_a_file_with_a_sidecar_follows_the_edit_rule(project: Path) -> None:
    _write(project, "inputs/question.md")
    run_workflow(project, services(project), from_stage=Stage.METHODOLOGY)
    (project / "method.md").write_text(METHOD_MD + "\nSynthetic edit.\n", encoding="utf-8")
    run_workflow(project, services(project), from_stage=Stage.IMPLEMENTATION, supplied_by="jane")
    assert _sidecar(project, "method-v002").created_by == "human:unknown"
    assert _started(project) == ("ideation", "implementation")


def test_a_later_run_does_not_replace_a_supplied_method(project: Path) -> None:
    _write(project, "inputs/question.md", "method.md")
    run_workflow(project, services(project), supplied_by="jane")
    run_workflow(project, services(project))
    assert _started(project) == ("implementation", "implementation")
    assert (project / "method.md").read_text(encoding="utf-8") == METHOD_MD
    assert not _has_sidecar(project, "method-v002")


# A file an interrupted stage may have written


class _CrashError(Exception):
    """A synthetic crash."""


def _crash_before_the_code_sidecar(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Run until the implementation moved code/main.py, and die before its sidecar."""
    _write(project, "inputs/question.md")
    replace = os.replace

    def dying(source: Any, target: Any) -> None:
        if Path(target) == project / ".utux" / "meta" / "code-v001.json":
            raise _CrashError
        replace(source, target)

    with monkeypatch.context() as patch:
        patch.setattr("utux.core.workflow.os.replace", dying)
        with pytest.raises(_CrashError):
            run_workflow(project, services(project), from_stage=Stage.METHODOLOGY)
    assert (project / "code" / "main.py").is_file()
    assert not _has_sidecar(project, "code-v001")


def test_a_file_left_by_a_crash_is_never_attributed_to_a_person(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _crash_before_the_code_sidecar(project, monkeypatch)
    with pytest.raises(RunRefusedError, match=r"code/main\.py") as caught:
        run_workflow(project, services(project), from_stage=Stage.EXPERIMENT, supplied_by="jane")
    message = str(caught.value)
    assert "--supplied code/main.py" in message
    # Finishing the last run replaces the file, and says where its copy goes.
    assert ".utux/unrecorded/<run id>/code/main.py" in message
    assert not _has_sidecar(project, "code-v001")
    assert len(_events(project, EventType.RUN_STARTED)) == 1


def test_a_crash_with_a_lost_checkpoint_is_refused_too(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # With nothing to resume, utux run would start a new run and infer its entry.
    _crash_before_the_code_sidecar(project, monkeypatch)
    for path in (project / ".utux").glob("checkpoints.sqlite*"):
        path.unlink()
    with pytest.raises(RunRefusedError, match=r"code/main\.py"):
        run_or_resume(project, services(project), supplied_by="jane")
    assert not _has_sidecar(project, "code-v001")


def test_a_crashed_run_still_resumes(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _crash_before_the_code_sidecar(project, monkeypatch)
    resume_workflow(project, services(project))
    assert _sidecar(project, "code-v001").created_by == "agent:implementer"


def test_a_run_that_writes_the_file_again_goes_ahead(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _crash_before_the_code_sidecar(project, monkeypatch)
    shown: list[RunStart] = []
    run_services = dataclasses.replace(services(project), start_shown=shown.append)
    run_workflow(project, run_services, from_stage=Stage.IMPLEMENTATION, supplied_by="jane")
    assert _sidecar(project, "code-v001").created_by == "agent:implementer"
    assert (shown[0].supplied, shown[0].unattributed) == ((), ("code/main.py",))
    # The scripted answer is the same text, so nothing was lost and nothing is kept.
    assert _events(project, EventType.FILE_KEPT) == []


def test_a_file_beside_an_unfinished_run_is_the_persons(project: Path) -> None:
    # The implementation never started, so it cannot have written the file.
    _write(project, "inputs/question.md")
    first = run_workflow(
        project, services(project), from_stage=Stage.METHODOLOGY, to_stage=Stage.METHODOLOGY
    )
    assert not first.finished
    _write(project, "code/main.py")
    run_workflow(project, services(project), from_stage=Stage.EXPERIMENT, supplied_by="jane")
    assert _sidecar(project, "code-v001").created_by == "human:jane"
    assert _events(project, EventType.FILE_SUPPLIED) == []


def test_an_unattributed_file_is_nothing_to_start_from(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _crash_before_the_code_sidecar(project, monkeypatch)
    (project / "inputs" / "question.md").unlink()
    with pytest.raises(RunRefusedError, match=r"inputs/hypothesis\.md"):
        run_workflow(project, services(project), from_stage=Stage.METHODOLOGY)


def test_a_refused_start_writes_nothing(project: Path) -> None:
    # The gates switched off in utux.yaml are a setting change not yet recorded.
    _write(project, "code/main.py")
    before = (project / "events.jsonl").read_bytes()
    with pytest.raises(RunRefusedError):
        run_workflow(project, services(project), supplied_by="jane")
    assert (project / "events.jsonl").read_bytes() == before


# --supplied: a person confirms a file that is in doubt


def test_a_person_confirms_a_file_in_doubt(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _crash_before_the_code_sidecar(project, monkeypatch)
    _write(project, "code/main.py")
    crashed = _events(project, EventType.RUN_STARTED)[0].event_id
    # It starts a new run, though the last one could be resumed.
    run_or_resume(project, services(project), supplied=("code/main.py",), supplied_by="jane")
    assert _started(project) == ("experiment", "experiment")
    assert _sidecar(project, "code-v001").created_by == "human:jane"
    (event,) = _events(project, EventType.FILE_SUPPLIED)
    assert (event.actor, event.stage) == ("human:jane", Stage.IMPLEMENTATION)
    assert event.data == {
        "path": "code/main.py",
        "content_hash": hash_file(project / "code" / "main.py"),
        "open_stage": "implementation",
        "open_run": crashed,
    }
    assert validate_project(project).problems == ()


@pytest.mark.parametrize(
    ("path", "words"),
    [
        ("results.md", "idea.md, literature.md, method.md, code/main.py"),
        ("../code/main.py", "idea.md, literature.md, method.md, code/main.py"),
        ("idea.md", "does not exist"),
        ("method.md", "not in doubt"),
    ],
)
def test_supplied_refuses_what_is_not_in_doubt(
    project: Path, monkeypatch: pytest.MonkeyPatch, path: str, words: str
) -> None:
    _crash_before_the_code_sidecar(project, monkeypatch)
    before = (project / "events.jsonl").read_bytes()
    with pytest.raises(RunRefusedError, match=re.escape(words)):
        run_workflow(
            project, services(project), supplied=("code/main.py", path), supplied_by="jane"
        )
    assert (project / "events.jsonl").read_bytes() == before
    assert not _has_sidecar(project, "code-v001")


def test_supplied_refuses_a_file_no_stage_can_have_written(project: Path) -> None:
    _write(project, "method.md")
    with pytest.raises(RunRefusedError, match="not in doubt"):
        run_workflow(project, services(project), supplied=("method.md",), supplied_by="jane")


# A file with no record is never destroyed


def _kept(project: Path) -> tuple[str, str]:
    """The kept path and content of the one file_kept event, checked against its hash."""
    (event,) = _events(project, EventType.FILE_KEPT)
    kept = str(event.data["kept_path"])
    assert event.data["content_hash"] == hash_file(project / kept)
    assert event.run_id is not None
    assert kept.startswith(f".utux/unrecorded/{event.run_id}/{event.data['path']}")
    return kept, (project / kept).read_text(encoding="utf-8")


def _pause_at_the_method_gate(project: Path) -> None:
    config = project / "utux.yaml"
    text = config.read_text(encoding="utf-8")
    config.write_text(text.replace("    method: false\n", "    method: null\n"), encoding="utf-8")
    _write(project, "inputs/question.md")
    with pytest.raises(RunPausedError):
        run_workflow(project, services(project), from_stage=Stage.METHODOLOGY)


def test_a_resumed_run_keeps_a_file_it_replaces(project: Path) -> None:
    _pause_at_the_method_gate(project)
    _write(project, "code/main.py")
    answer_approval(project, "a-000001", Decision.APPROVE, person="jane")
    steps: list[str] = []
    run_services = dataclasses.replace(
        services(project),
        before_stage=lambda node: steps.append(f"before {node}"),
        replacing_shown=lambda file: steps.append(f"replacing {file.path}"),
        file_kept_shown=lambda file: steps.append(f"kept {file.path}"),
    )
    resume_workflow(project, run_services)
    # Told before the stage runs, and again with the place when it is replaced.
    assert steps[:3] == [
        "replacing code/main.py",
        "before implementation",
        "kept code/main.py",
    ]
    assert _sidecar(project, "code-v001").created_by == "agent:implementer"
    assert (project / "code" / "main.py").read_text(encoding="utf-8") != HAND_CODE
    kept, content = _kept(project)
    assert content == HAND_CODE
    tracked = subprocess.run(
        ["git", "-C", str(project), "ls-files"], capture_output=True, text=True, check=True
    ).stdout
    assert kept not in tracked
    assert validate_project(project).problems == ()


def test_a_copy_is_never_committed_without_its_gitignore_line(project: Path) -> None:
    # A project made before M3-06 lacks the line.
    ignore = project / ".gitignore"
    text = ignore.read_text(encoding="utf-8")
    ignore.write_text(text.replace(".utux/unrecorded/\n", ""), encoding="utf-8")
    _pause_at_the_method_gate(project)
    _write(project, "code/main.py")
    answer_approval(project, "a-000001", Decision.APPROVE, person="jane")
    resume_workflow(project, services(project))
    tracked = subprocess.run(
        ["git", "-C", str(project), "ls-files"], capture_output=True, text=True, check=True
    ).stdout
    assert "code/main.py" in tracked
    assert _kept(project)[0] not in tracked


def test_a_new_run_keeps_a_file_in_doubt_that_it_replaces(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _crash_before_the_code_sidecar(project, monkeypatch)
    _write(project, "code/main.py")
    run_workflow(project, services(project), from_stage=Stage.IMPLEMENTATION, supplied_by="jane")
    assert _kept(project)[1] == HAND_CODE


def test_an_edit_not_yet_recorded_is_kept_too(project: Path) -> None:
    # The edit is saved while the run is going, after its start recorded edits.
    _write(project, "inputs/question.md", "code/main.py")
    run_workflow(project, services(project), from_stage=Stage.METHODOLOGY, supplied_by="jane")
    shutil.rmtree(project / ".utux" / "cache")

    def edit(node: str) -> None:
        if node == "implementation":
            (project / "code" / "main.py").write_text("synthetic = 'edit'\n", encoding="utf-8")

    second = services(project, (METHOD, "synthetic = 2\n"), before_stage=edit)
    run_workflow(project, second, from_stage=Stage.METHODOLOGY)
    assert _kept(project)[1] == "synthetic = 'edit'\n"


def test_two_files_kept_in_one_run_do_not_replace_each_other(project: Path) -> None:
    _write(project, "inputs/question.md")
    literal = "row = {'value': 0.97}\n"  # routed back once, so the stage writes twice
    edits = iter(("synthetic = 'first'\n", "synthetic = 'second'\n"))

    def edit(node: str) -> None:
        if node == "implementation":
            _write(project, "code/main.py")
            (project / "code" / "main.py").write_text(next(edits), encoding="utf-8")

    twice = services(project, (METHOD, literal, CODE), runs=2, before_stage=edit)
    run_workflow(project, twice, from_stage=Stage.METHODOLOGY)
    paths = [str(e.data["kept_path"]) for e in _events(project, EventType.FILE_KEPT)]
    assert [(project / p).read_text(encoding="utf-8") for p in paths] == [
        "synthetic = 'first'\n",
        "synthetic = 'second'\n",
    ]


def test_a_recorded_file_is_replaced_without_a_copy(project: Path) -> None:
    # The records of a run are added to results.jsonl, which has no sidecar.
    _write(project, "inputs/question.md")
    run_workflow(project, services(project), from_stage=Stage.METHODOLOGY)
    shutil.rmtree(project / ".utux" / "cache")
    run_workflow(
        project, services(project, (METHOD, "synthetic = 2\n")), from_stage=Stage.METHODOLOGY
    )
    assert _events(project, EventType.FILE_KEPT) == []


# utux run


def test_utux_run_says_what_it_replaces_and_how_to_use_it(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _pause_at_the_method_gate(project)
    _write(project, "code/main.py")
    answer_approval(project, "a-000001", Decision.APPROVE, person="jane")
    code, output = _cli(monkeypatch, str(project))
    assert code == 0, output
    told = output.index("code/main.py has no record of its content, and the implementation stage")
    assert "utux run" in output
    assert "--from experiment" in output
    assert "--supplied" not in output  # not in doubt, so --from is enough
    assert told < output.index("Estimate before") < output.index("Kept: ")
    assert _kept(project)[0] in output
    assert hash_file(project / _kept(project)[0]) in output


def test_utux_run_names_supplied_when_the_file_is_in_doubt(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _crash_before_the_code_sidecar(project, monkeypatch)
    _write(project, "code/main.py")
    code, output = _cli(monkeypatch, str(project))
    assert code == 0, output
    assert "--from experiment --supplied code/main.py" in output


def test_utux_run_takes_supplied(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _crash_before_the_code_sidecar(project, monkeypatch)
    code, output = _cli(monkeypatch, str(project), "--supplied", "code/main.py", "--by", "jane")
    assert code == 0, output
    assert "Recorded as human:jane: code/main.py (code-v001)" in output


def _cli(monkeypatch: pytest.MonkeyPatch, *arguments: str) -> tuple[int, str]:
    monkeypatch.setattr(cli, "services_for_run", lambda project: services(project, (METHOD, CODE)))
    result = runner.invoke(app, ["run", *arguments])
    return result.exit_code, result.output


def test_utux_run_names_the_first_stage_and_what_is_not_run(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(project, "inputs/hypothesis.md")
    code, output = _cli(monkeypatch, str(project), "--from", "methodology")
    assert code == 0, output
    assert "First stage: methodology (entry stage: literature)." in output
    assert "Not run: literature: novelty is not tested." in output
    assert "Not run: ideation" not in output
    # Shown before the run starts, so before its first estimate.
    assert output.index("First stage:") < output.index("Estimate before")


def test_utux_run_names_both_stages_not_run_for_a_question(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (project / "inputs" / "question.md").write_text(QUESTION, encoding="utf-8")
    _, output = _cli(monkeypatch, str(project), "--from", "methodology")
    assert "First stage: methodology (entry stage: ideation)." in output
    assert "Not run: ideation: " in output
    assert "Not run: literature: novelty is not tested." in output


def test_utux_run_lists_the_files_it_records_with_the_id(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(project, "method.md", "code/main.py")
    code, output = _cli(monkeypatch, str(project), "--by", "jane")
    assert code == 0, output
    assert "Recorded as human:jane: method.md (method-v001)" in output
    assert "Recorded as human:jane: code/main.py (code-v001)" in output
    assert output.index("Recorded as") < output.index("Estimate before")


def test_the_id_is_the_login_name_by_default(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("getpass.getuser", lambda: "alex")
    _write(project, "method.md")
    code, output = _cli(monkeypatch, str(project))
    assert code == 0, output
    assert _sidecar(project, "method-v001").created_by == "human:alex"


def test_utux_run_with_nothing_to_start_from_prints_one_line(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, output = _cli(monkeypatch, str(project))
    assert code == 1
    assert len(output.strip().splitlines()) == 1
    assert "inputs/hypothesis.md" in output
