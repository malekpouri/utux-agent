"""M3-09a: runs left unfinished by another version of utux.

The projects of `tests/fixtures/old_runs` were left by the version before
the graph gained stages 1 and 2 (its README says how). Each resumes where it
was; what cannot be resumed is refused in one line, and is never taken for a
finished run, after which `utux run` would start a new one.
"""

import importlib
import shutil
import sqlite3
import subprocess
from pathlib import Path

import pytest
from langgraph.graph import START, StateGraph
from typer.testing import CliRunner
from workflow_scripts import CODE, METHOD, services

from utux.cli import app
from utux.core.approvals import answer_approval
from utux.core.workflow import RunState, _saver, _thread, resume_workflow
from utux.errors import NoRunToResumeError, RunPausedError
from utux.events.log import EventLog
from utux.schemas.approval import Decision
from utux.schemas.event import Event, EventType
from utux.workspace.validation import validate_project

OLD_RUNS = Path(__file__).resolve().parents[1] / "fixtures" / "old_runs"
STAGES_3_TO_5 = ["methodology", "implementation", "experiment", "analysis", "ledger", "manuscript"]
cli = importlib.import_module("utux.cli.app")


@pytest.fixture(autouse=True)
def git_identity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = tmp_path / "synthetic.gitconfig"
    config.write_text(
        "[user]\n\tname = Synthetic Person\n\temail = person@example.org\n", encoding="utf-8"
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setattr(cli, "services_for_run", lambda project: services(project, (METHOD, CODE)))


def _old(tmp_path: Path, name: str) -> Path:
    project = tmp_path / "p"
    shutil.copytree(OLD_RUNS / name / "project", project)
    connection = sqlite3.connect(project / ".utux" / "checkpoints.sqlite")
    connection.executescript((OLD_RUNS / name / "checkpoints.sql").read_text(encoding="utf-8"))
    connection.close()
    for command in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "synthetic"]):
        subprocess.run(["git", "-C", str(project), *command], check=True, capture_output=True)
    assert validate_project(project).problems == ()
    return project


def _events(project: Path, kind: EventType) -> list[Event]:
    return [e for e in EventLog(project / "events.jsonl") if e.type is kind]


def _ended(project: Path) -> list[object]:
    return [e.data["node"] for e in _events(project, EventType.STAGE_END)]


def _refused(project: Path) -> str:
    """`utux run` fails in one line, starts nothing and changes nothing."""
    before = (project / "events.jsonl").read_bytes()
    result = CliRunner().invoke(app, ["run", str(project)])
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    (line,) = result.output.splitlines()
    assert line.startswith("error: ")
    assert (project / "events.jsonl").read_bytes() == before
    return line


@pytest.mark.parametrize("name", ["killed_methodology", "killed_input"])
def test_a_run_stopped_before_the_methodology_resumes_there(tmp_path: Path, name: str) -> None:
    project = _old(tmp_path, name)
    result = CliRunner().invoke(app, ["run", str(project)])
    assert result.exit_code == 0, result.output
    # The old run goes on; no new one starts, and none of the new stages runs.
    assert len(_events(project, EventType.RUN_STARTED)) == 1
    assert len(_events(project, EventType.RUN_RESUMED)) == 1
    assert _ended(project) == STAGES_3_TO_5
    assert validate_project(project).problems == ()


def test_a_run_paused_at_the_method_gate_waits_there_and_goes_on(tmp_path: Path) -> None:
    project = _old(tmp_path, "gate_method")
    for approval_id in ("a-000001", "a-000002"):
        with pytest.raises(RunPausedError) as paused:
            resume_workflow(project, services(project, (CODE,)))
        assert paused.value.approval_id == approval_id
        answer_approval(project, approval_id, Decision.APPROVE, person="jane")
    assert resume_workflow(project, services(project, ())).finished
    assert _ended(project) == STAGES_3_TO_5
    assert validate_project(project).problems == ()


def test_a_run_at_a_step_this_version_does_not_have_is_refused(tmp_path: Path) -> None:
    project = _old(tmp_path, "killed_methodology")
    (project / ".utux" / "checkpoints.sqlite").unlink()
    (started,) = _events(project, EventType.RUN_STARTED)
    # As a later version leaves it, whose graph has one more step.
    graph: StateGraph[RunState, None, RunState, RunState] = StateGraph(RunState)
    graph.add_node("synthetic_step", lambda state: state)
    graph.add_edge(START, "synthetic_step")
    with _saver(project) as saver:
        graph.compile(checkpointer=saver).invoke(
            {"stages": {}, "results": []},
            _thread(started.event_id),
            interrupt_before=["synthetic_step"],
            durability="sync",
        )
    line = _refused(project)
    assert started.event_id in line
    assert "another version of utux" in line
    assert f"utux run {project} --from" in line


@pytest.mark.parametrize("damage", ["not a database", "no tables", "an object"])
def test_checkpoints_that_cannot_be_read_are_refused(tmp_path: Path, damage: str) -> None:
    project = _old(tmp_path, "killed_methodology")
    path = project / ".utux" / "checkpoints.sqlite"
    if damage == "not a database":
        path.write_bytes(b"synthetic, not a database\n" * 100)
    elif damage == "no tables":
        path.write_bytes(b"")
    else:
        with sqlite3.connect(path) as connection:
            connection.execute("update checkpoints set type = 'json', checkpoint = '{}'")
        connection.close()
    assert "checkpoints.sqlite" in _refused(project)


def test_a_finished_run_is_still_finished(tmp_path: Path) -> None:
    project = _old(tmp_path, "killed_methodology")
    assert resume_workflow(project, services(project, (METHOD, CODE))).finished
    with pytest.raises(NoRunToResumeError, match="is finished"):
        resume_workflow(project, services(project, ()))
