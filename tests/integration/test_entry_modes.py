"""M3-06: where a run starts, and files a person supplies.

The model is scripted by role; nothing is executed. The people `jane` and
`alex` and every supplied file are synthetic.
"""

import dataclasses
import importlib
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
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
from utux.core.entry import RunStart
from utux.core.workflow import resume_workflow, run_or_resume, run_workflow
from utux.errors import MethodFormatError, RunPausedError, RunRefusedError
from utux.events.log import EventLog
from utux.schemas.approval import load_approval_request
from utux.schemas.artifact_metadata import ArtifactMetadata, load_artifact_metadata
from utux.schemas.common import Stage
from utux.schemas.event import Event, EventType
from utux.schemas.project_config import DataPolicy
from utux.workspace.project import init_project
from utux.workspace.validation import validate_project

cli = importlib.import_module("utux.cli.app")
runner = CliRunner(env={"NO_COLOR": "1", "TERM": "dumb"})
HAND_CODE = "print('synthetic code, written by hand')\n"


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A project with no input file and both gates off."""
    config = tmp_path / "synthetic.gitconfig"
    config.write_text(
        "[user]\n\tname = Synthetic Person\n\temail = person@example.org\n", encoding="utf-8"
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    project = init_project(tmp_path / "p", budget_usd=5, data_policy=DataPolicy.LOCAL_ONLY)
    configure_models(project)
    switch_gates_off(project)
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
    run_workflow(project, services(project))
    # Until M3-09 the first stage that exists is the methodology.
    assert _started(project) == (entry, "methodology")
    assert _nodes(project)[0] == "methodology"


def test_other_input_files_stay_context_but_decide_nothing(project: Path) -> None:
    _write(project, "inputs/hypothesis.md", "inputs/notes.md")
    run_services = services(project)
    run_workflow(project, run_services)
    assert _started(project) == ("literature", "methodology")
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
        (("idea.md",), "literature", "methodology"),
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
    run_workflow(project, services(project), supplied_by="jane")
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
    run_services = services(project)
    run_workflow(project, run_services, supplied_by="jane")
    assert "Synthetic text of idea.md." in _asked(run_services, "methodologist")
    assert _sidecar(project, "method-v001").input_artifacts == ("idea-v001",)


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
    # The scripted run reports r2 0.97, which this code writes as a literal.
    _write(project, "method.md", "code/main.py")
    (project / "code" / "main.py").write_text("r2 = 0.97\n", encoding="utf-8")
    run_workflow(project, services(project, (CODE,), runs=2), supplied_by="jane")
    (route,) = _events(project, EventType.ROUTE_BACK)
    assert route.data["finding"] == "hardcoded_metric"


def test_a_file_with_a_sidecar_follows_the_edit_rule(project: Path) -> None:
    _write(project, "inputs/question.md")
    run_workflow(project, services(project))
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
            run_workflow(project, services(project))
    assert (project / "code" / "main.py").is_file()
    assert not _has_sidecar(project, "code-v001")


def test_a_file_left_by_a_crash_is_never_attributed_to_a_person(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _crash_before_the_code_sidecar(project, monkeypatch)
    with pytest.raises(RunRefusedError, match=r"code/main\.py") as caught:
        run_workflow(project, services(project), from_stage=Stage.EXPERIMENT, supplied_by="jane")
    assert "interrupted" in str(caught.value)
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


def test_a_file_beside_an_unfinished_run_is_refused(project: Path) -> None:
    _write(project, "inputs/question.md")
    assert not run_workflow(project, services(project), to_stage=Stage.METHODOLOGY).finished
    _write(project, "code/main.py")
    with pytest.raises(RunRefusedError, match=r"code/main\.py"):
        run_workflow(project, services(project), from_stage=Stage.EXPERIMENT, supplied_by="jane")
    assert not _has_sidecar(project, "code-v001")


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


# utux run


def _cli(monkeypatch: pytest.MonkeyPatch, *arguments: str) -> tuple[int, str]:
    monkeypatch.setattr(cli, "services_for_run", lambda project: services(project, (METHOD, CODE)))
    result = runner.invoke(app, ["run", *arguments])
    return result.exit_code, result.output


def test_utux_run_names_the_first_stage_and_what_is_not_run(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(project, "inputs/hypothesis.md")
    code, output = _cli(monkeypatch, str(project))
    assert code == 0, output
    assert "First stage: methodology (entry stage: literature)." in output
    assert "Not run: literature (not built yet): novelty is not tested." in output
    assert "Not run: ideation" not in output
    # Shown before the run starts, so before its first estimate.
    assert output.index("First stage:") < output.index("Estimate before")


def test_utux_run_names_both_stages_not_run_for_a_question(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (project / "inputs" / "question.md").write_text(QUESTION, encoding="utf-8")
    _, output = _cli(monkeypatch, str(project))
    assert "First stage: methodology (entry stage: ideation)." in output
    assert "Not run: ideation (not built yet): " in output
    assert "Not run: literature (not built yet): novelty is not tested." in output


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
