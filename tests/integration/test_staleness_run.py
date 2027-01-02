"""M3-05: a hand edit after later stages ran makes what was built from it stale.

The model is scripted by role; nothing is executed. The person `human:alex`
is synthetic.
"""

import json
from pathlib import Path
from typing import Any

import pytest
from workflow_scripts import (
    CODE,
    METHOD,
    QUESTION,
    configure_models,
    services,
    switch_gates_off,
)

from utux.core.workflow import resume_workflow, run_workflow
from utux.errors import RunPausedError, RunRefusedError
from utux.events.log import EventLog
from utux.schemas.approval import load_approval_request
from utux.schemas.artifact_metadata import ArtifactState, load_artifact_metadata
from utux.schemas.common import Stage
from utux.schemas.event import Event, EventType
from utux.schemas.project_config import DataPolicy
from utux.workspace.project import init_project

CODE_FIXED = "print('synthetic experiment, second version')\n"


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
    return project


def _events(project: Path, kind: EventType) -> list[Event]:
    return [e for e in EventLog(project / "events.jsonl") if e.type is kind]


def _sidecar(project: Path, artifact_id: str) -> Any:
    return load_artifact_metadata(project / ".utux" / "meta" / f"{artifact_id}.json")


def _edit_method(project: Path) -> None:
    path = project / "method.md"
    path.write_text(path.read_text(encoding="utf-8") + "\nSynthetic note.\n", encoding="utf-8")


def test_an_edit_before_a_run_starts_makes_the_later_artifacts_stale(project: Path) -> None:
    switch_gates_off(project)
    run_workflow(project, services(project), from_stage=Stage.METHODOLOGY)
    _edit_method(project)
    # The experiment would run code built from the old method: refused, after recording.
    with pytest.raises(RunRefusedError, match="stale"):
        run_workflow(project, services(project), from_stage=Stage.EXPERIMENT)
    edited = _sidecar(project, "method-v002")
    assert (edited.created_by, edited.input_artifacts) == ("human:unknown", ("method-v001",))
    stale = _events(project, EventType.ARTIFACT_STALE)
    assert [(e.data["artifact_id"], e.data["changed"]) for e in stale] == [
        ("code-v001", "method-v001"),
        ("conclusions-v001", "method-v001"),
        ("limits-v001", "method-v001"),
        ("manuscript-v001", "method-v001"),
        ("metrics-v001", "method-v001"),
        ("results-v001", "method-v001"),
    ]
    for artifact_id in ("code-v001", "metrics-v001", "results-v001"):
        assert _sidecar(project, artifact_id).state is ArtifactState.STALE


def test_a_rerun_rebuilds_new_versions_and_keeps_the_stale_ones(project: Path) -> None:
    switch_gates_off(project)
    run_workflow(project, services(project), from_stage=Stage.METHODOLOGY)
    _edit_method(project)
    run_workflow(project, services(project, (CODE_FIXED,)), from_stage=Stage.IMPLEMENTATION)
    assert _sidecar(project, "code-v002").state is ArtifactState.VALID
    assert _sidecar(project, "code-v002").input_artifacts == ("method-v002",)
    assert _sidecar(project, "code-v001").state is ArtifactState.STALE


def test_a_run_over_unchanged_files_marks_only_the_manuscript(project: Path) -> None:
    switch_gates_off(project)
    run_workflow(project, services(project), from_stage=Stage.METHODOLOGY)
    run_workflow(project, services(project), from_stage=Stage.EXPERIMENT)
    # The new execution has its own result records, so the claims are others. Nothing
    # else was built from the ledger, which has no version of its own (M3-12).
    (event,) = _events(project, EventType.ARTIFACT_STALE)
    assert (event.data["artifact_id"], event.data["changed"]) == ("manuscript-v001", "claims.jsonl")


def _approve(project: Path, approval_id: str) -> None:
    request = load_approval_request(project / "approvals" / f"{approval_id}.request.json")
    response = {
        "schema_version": 1,
        "approval_id": approval_id,
        "kind": request.kind.value,
        "artifact_id": request.artifact_id,
        "content_hash": request.content_hash,
        "decision": "approve",
        "answered_by": "human:alex",
        "answered_at": "2026-12-28T12:00:00Z",
        "feedback": None,
        "edited_artifact_id": None,
        "edited_content_hash": None,
    }
    (project / "approvals" / f"{approval_id}.response.json").write_text(
        json.dumps(response), encoding="utf-8"
    )


def test_an_edit_while_a_run_is_paused_makes_what_it_fed_stale(project: Path) -> None:
    # Only the experiment-plan gate is on: the run pauses after the implementation.
    config = project / "utux.yaml"
    text = config.read_text(encoding="utf-8")
    config.write_text(text.replace("    method: null\n", "    method: false\n"), "utf-8")
    with pytest.raises(RunPausedError) as paused:
        run_workflow(
            project, services(project, (METHOD, CODE, CODE_FIXED)), from_stage=Stage.METHODOLOGY
        )
    _edit_method(project)
    _approve(project, paused.value.approval_id)
    with pytest.raises(RunPausedError):
        resume_workflow(project, services(project, (CODE_FIXED,)))
    assert _sidecar(project, "code-v001").state is ArtifactState.STALE
    (stale,) = _events(project, EventType.ARTIFACT_STALE)
    assert (stale.data["artifact_id"], stale.data["changed"]) == ("code-v001", "method-v001")
