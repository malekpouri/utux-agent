"""M2-07: approving an MCP server, and the events of approvals and tool calls.

An approval binds the manifest's hash, the pinned version and the
executable's hash; any change voids it (ADR-0013; maintainer, 2026-11-30).
"""

import json
from pathlib import Path

import pytest
from mcp_fakes import new_project, write_manifest
from utux.tools.approval import approval_problem, record_approval, resolve_binding

from utux.errors import ContractValidationError
from utux.events.log import EventLog
from utux.schemas.event import Event, EventType
from utux.workspace.layout import EVENT_LOG_FILE


def test_an_approval_is_an_event_with_the_binding(tmp_path: Path) -> None:
    project = new_project(tmp_path)
    manifest = write_manifest(tmp_path / "pack")
    binding = resolve_binding(manifest)
    assert approval_problem(project, binding) == "not_approved"
    event = record_approval(project, binding, person="a01")
    assert (event.type, event.actor) == (EventType.MCP_SERVER_APPROVED, "human:a01")
    assert event.data == {
        "server": "synthetic",
        "manifest_hash": binding.manifest_hash,
        "version": "1.0.0",
        "binary_path": binding.binary_path,
        "binary_hash": binding.binary_hash,
    }
    assert approval_problem(project, binding) is None


def test_each_change_voids_the_approval_and_a_new_approval_restores_it(tmp_path: Path) -> None:
    project = new_project(tmp_path)
    manifest = write_manifest(tmp_path / "pack", version="1.0.0")
    record_approval(project, resolve_binding(manifest), person="a01")
    write_manifest(tmp_path / "pack", version="1.0.1")
    changed = resolve_binding(manifest)
    assert approval_problem(project, changed) == "manifest_changed"
    record_approval(project, changed, person="a01")
    assert approval_problem(project, changed) is None


def test_an_approval_of_another_server_does_not_count(tmp_path: Path) -> None:
    project = new_project(tmp_path)
    first = write_manifest(tmp_path / "pack", name="first")
    second = write_manifest(tmp_path / "pack", name="second")
    record_approval(project, resolve_binding(first), person="a01")
    assert approval_problem(project, resolve_binding(second)) == "not_approved"


def test_an_unrecordable_person_is_refused(tmp_path: Path) -> None:
    from utux.errors import ApprovalAnswerError

    project = new_project(tmp_path)
    binding = resolve_binding(write_manifest(tmp_path / "pack"))
    with pytest.raises(ApprovalAnswerError):
        record_approval(project, binding, person="Not An Id")


def _approval_document(tmp_path: Path) -> dict[str, object]:
    project = new_project(tmp_path)
    record_approval(project, resolve_binding(write_manifest(tmp_path / "pack")), person="a01")
    line = (project / EVENT_LOG_FILE).read_text(encoding="utf-8").splitlines()[-1]
    document = json.loads(line)
    assert isinstance(document, dict)
    return document


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("manifest_hash", "not-a-hash"),
        ("binary_hash", None),
        ("server", ""),
        ("version", 3),
    ],
)
def test_an_approval_event_checks_its_data(tmp_path: Path, key: str, value: object) -> None:
    document = _approval_document(tmp_path)
    Event.validate_document(document, "s")
    data = document["data"]
    assert isinstance(data, dict)
    with pytest.raises(ContractValidationError):
        Event.validate_document({**document, "data": {**data, key: value}}, "s")
    with pytest.raises(ContractValidationError):
        Event.validate_document(
            {**document, "data": {k: v for k, v in data.items() if k != key}}, "s"
        )


def test_a_tool_call_event_names_its_server_and_tool(tmp_path: Path) -> None:
    from utux.schemas.event import EventStatus, NewEvent

    project = new_project(tmp_path)
    log = EventLog(project / EVENT_LOG_FILE)
    event = log.append(
        NewEvent(
            actor="system:utux",
            type=EventType.TOOL_CALL,
            status=EventStatus.OK,
            tool_version="1.0.0",
            input_hash="sha256:" + "a" * 64,
            output_hash="sha256:" + "b" * 64,
            data={"server": "synthetic", "tool": "echo"},
        )
    )
    document = json.loads(event.to_json())
    for broken in ({"server": "synthetic"}, {"server": "", "tool": "echo"}, {}):
        with pytest.raises(ContractValidationError):
            Event.validate_document({**document, "data": broken}, "s")
