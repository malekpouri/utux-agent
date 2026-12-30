"""M3-05 follow-up: `utux approve` detects hand edits, but not the edit at its gate.

The model is scripted by role; nothing is executed. The person `alex` and the
artifacts `a` and `b` are synthetic.
"""

import json
from pathlib import Path

import pytest
from workflow_scripts import CODE, METHOD, QUESTION, configure_models, services

from utux.core.approvals import Decision, answer_approval
from utux.core.workflow import resume_workflow, run_workflow
from utux.errors import RunPausedError
from utux.events.log import EventLog
from utux.schemas.artifact_metadata import ArtifactState, load_artifact_metadata
from utux.schemas.common import Stage
from utux.schemas.event import EventType
from utux.schemas.project_config import DataPolicy
from utux.workspace.hashing import hash_file
from utux.workspace.project import init_project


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
    meta = project / ".utux" / "meta"
    for name, inputs in (("a-v001", []), ("b-v001", ["a-v001"])):
        path = project / f"{name[0]}.md"
        path.write_text(f"synthetic {name}\n", encoding="utf-8")
        sidecar = {
            "artifact_id": name,
            "path": f"{name[0]}.md",
            "stage": "methodology",
            "schema_version": 1,
            "created_by": "system:utux",
            "created_at": "2026-12-28T09:00:00Z",
            "input_artifacts": inputs,
            "content_hash": hash_file(path),
            "state": "valid",
        }
        (meta / f"{name}.json").write_text(json.dumps(sidecar), encoding="utf-8")
    # guided mode: the run pauses at the method gate, a-000001 on method.md.
    with pytest.raises(RunPausedError):
        run_workflow(project, services(project, (METHOD, CODE)), from_stage=Stage.METHODOLOGY)
    return project


def _sidecar(project: Path, artifact_id: str) -> object:
    return load_artifact_metadata(project / ".utux" / "meta" / f"{artifact_id}.json")


def test_an_edit_saved_at_a_gate_is_not_an_unexpected_edit(project: Path) -> None:
    method = project / "method.md"
    method.write_text(method.read_text(encoding="utf-8") + "\nEdited at the gate.\n", "utf-8")
    answer = answer_approval(project, "a-000001", Decision.EDIT, person="alex")
    assert answer.response.edited_artifact_id == "method-v002"
    # Not recorded by human:unknown: the answer names the version the person saved.
    assert not (project / ".utux" / "meta" / "method-v002.json").exists()
    assert not [e for e in EventLog(project / "events.jsonl") if e.type is EventType.ARTIFACT_STALE]
    with pytest.raises(RunPausedError):
        resume_workflow(project, services(project, (CODE,)))
    version = load_artifact_metadata(project / ".utux" / "meta" / "method-v002.json")
    assert (version.created_by, version.state) == ("human:alex", ArtifactState.VALID)


def test_an_edit_elsewhere_during_approve_is_detected(project: Path) -> None:
    (project / "a.md").write_text("synthetic a, edited by hand\n", encoding="utf-8")
    answer_approval(project, "a-000001", Decision.APPROVE, person="alex")
    edited = load_artifact_metadata(project / ".utux" / "meta" / "a-v002.json")
    assert (edited.created_by, edited.input_artifacts) == ("human:unknown", ("a-v001",))
    assert load_artifact_metadata(project / ".utux" / "meta" / "b-v001.json").state is (
        ArtifactState.STALE
    )
    # The method under the open request is left alone.
    assert not (project / ".utux" / "meta" / "method-v002.json").exists()
