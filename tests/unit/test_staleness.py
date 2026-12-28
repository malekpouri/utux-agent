"""M3-05: stale artifacts and `utux accept` (ADR-0026).

The artifacts, ids and the person `human:jane` are synthetic.
"""

import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest
from utux.workspace.staleness import (
    accept_artifact,
    mark_stale,
    record_changed_artifacts,
    stale_artifacts,
)

from utux.errors import ArtifactAcceptError, ProjectLockedError
from utux.events.log import EventLog
from utux.schemas.artifact_metadata import ArtifactState, load_artifact_metadata
from utux.schemas.event import Event, EventStatus, EventType
from utux.schemas.project_config import DataPolicy
from utux.workspace.hashing import hash_file
from utux.workspace.project import init_project
from utux.workspace.writer import project_lock

CHAIN = (("a-v001", []), ("b-v001", ["a-v001"]), ("c-v001", ["b-v001"]))


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    config = tmp_path / "synthetic.gitconfig"
    config.write_text(
        "[user]\n\tname = Synthetic Person\n\temail = person@example.org\n", encoding="utf-8"
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    project = init_project(
        tmp_path / "p",
        budget_usd=1,
        data_policy=DataPolicy.LOCAL_ONLY,
        clock=lambda: datetime(2026, 12, 28, 9, 0, tzinfo=UTC),
    )
    meta = project / ".utux" / "meta"
    for name, inputs in CHAIN:
        (project / f"{name[0]}.txt").write_text(f"synthetic {name}\n", encoding="utf-8")
        sidecar = {
            "artifact_id": name,
            "path": f"{name[0]}.txt",
            "stage": "methodology",
            "schema_version": 1,
            "created_by": "system:utux",
            "created_at": "2026-12-28T09:00:00Z",
            "input_artifacts": inputs,
            "content_hash": hash_file(project / f"{name[0]}.txt"),
            "state": "valid",
        }
        (meta / f"{name}.json").write_text(json.dumps(sidecar), encoding="utf-8")
    return project


def _state(project: Path, artifact_id: str) -> ArtifactState:
    return load_artifact_metadata(project / ".utux" / "meta" / f"{artifact_id}.json").state


def _events(project: Path, kind: EventType) -> list[Event]:
    return [e for e in EventLog(project / "events.jsonl") if e.type is kind]


# Marking


def test_marking_logs_one_event_per_artifact(project: Path) -> None:
    assert mark_stale(project, "a-v001") == ("b-v001", "c-v001")
    events = _events(project, EventType.ARTIFACT_STALE)
    assert [(e.data["artifact_id"], e.data["path"], e.data["changed"]) for e in events] == [
        ("b-v001", "b.txt", "a-v001"),
        ("c-v001", "c.txt", "a-v001"),
    ]
    assert all((e.actor, e.status) == ("system:utux", EventStatus.OK) for e in events)


def test_an_artifact_already_stale_is_not_marked_again(project: Path) -> None:
    mark_stale(project, "a-v001")
    assert mark_stale(project, "a-v001") == ()
    assert len(_events(project, EventType.ARTIFACT_STALE)) == 2


# Detection


def test_a_changed_file_is_a_new_version_and_what_it_fed_goes_stale(project: Path) -> None:
    (project / "a.txt").write_text("synthetic a, edited\n", encoding="utf-8")
    assert record_changed_artifacts(project) == ("a-v002",)
    new = load_artifact_metadata(project / ".utux" / "meta" / "a-v002.json")
    assert (new.created_by, new.input_artifacts, new.state) == (
        "human:unknown",
        ("a-v001",),
        ArtifactState.VALID,
    )
    assert new.content_hash == hash_file(project / "a.txt")
    assert [_state(project, n) for n, _ in CHAIN] == [
        ArtifactState.VALID,
        ArtifactState.STALE,
        ArtifactState.STALE,
    ]
    assert len(_events(project, EventType.ARTIFACT_STALE)) == 2


def test_unchanged_files_change_nothing(project: Path) -> None:
    before = (project / "events.jsonl").read_bytes()
    assert record_changed_artifacts(project) == ()
    assert (project / "events.jsonl").read_bytes() == before


def test_a_missing_file_is_not_a_change(project: Path) -> None:
    # A file kept out of git is missing in a fresh clone; utux validate reports it.
    (project / "a.txt").unlink()
    assert record_changed_artifacts(project) == ()
    assert _state(project, "b-v001") is ArtifactState.VALID


def test_stale_artifacts_are_the_current_versions_that_are_stale(project: Path) -> None:
    mark_stale(project, "a-v001")
    assert [s.artifact_id for s in stale_artifacts(project)] == ["b-v001", "c-v001"]


# utux accept


def test_accept_makes_one_artifact_valid_and_logs_who(project: Path) -> None:
    mark_stale(project, "a-v001")
    accepted = accept_artifact(project, "b-v001", person="jane")
    assert accepted.state is ArtifactState.VALID
    assert _state(project, "b-v001") is ArtifactState.VALID
    # Nothing else: c-v001 was built from b-v001 and stays stale.
    assert _state(project, "c-v001") is ArtifactState.STALE
    (event,) = _events(project, EventType.ARTIFACT_REACCEPTED)
    assert event.actor == "human:jane"
    assert event.data == {"artifact_id": "b-v001", "path": "b.txt"}


def test_accept_refuses_an_unknown_artifact(project: Path) -> None:
    with pytest.raises(ArtifactAcceptError, match="z-v001"):
        accept_artifact(project, "z-v001", person="jane")


def test_accept_refuses_an_artifact_that_is_not_stale(project: Path) -> None:
    with pytest.raises(ArtifactAcceptError, match="not stale"):
        accept_artifact(project, "a-v001", person="jane")
    assert _events(project, EventType.ARTIFACT_REACCEPTED) == []


def test_accept_refuses_an_id_that_is_not_a_person(project: Path) -> None:
    mark_stale(project, "a-v001")
    with pytest.raises(ArtifactAcceptError, match="id"):
        accept_artifact(project, "b-v001", person="Jane Doe")
    assert _state(project, "b-v001") is ArtifactState.STALE


def test_accept_takes_the_project_lock(project: Path) -> None:
    mark_stale(project, "a-v001")
    with project_lock(project, "run"), pytest.raises(ProjectLockedError) as caught:
        accept_artifact(project, "b-v001", person="jane")
    assert f"process {os.getpid()}" in str(caught.value)
    assert _state(project, "b-v001") is ArtifactState.STALE
