"""M2-07: the minimal MCP client of ADR-0013 and ADR-0020, on the scripted server.

The server runs as a child process; nothing reaches the network. An
unapproved server is never started: the scripted server writes a marker
file the moment it starts, and these tests check that file.
"""

import hashlib
import json
from pathlib import Path

import pytest
from mcp_fakes import approve, new_project, provider, write_manifest

from utux.errors import (
    ToolCallError,
    ToolNotAllowedError,
    ToolNotApprovedError,
    ToolOutputTooLargeError,
    ToolUnavailableError,
)
from utux.events.log import EventLog
from utux.schemas.event import EventStatus, EventType
from utux.tools.mcp import PROTOCOL_VERSION, SUPPORTED_PROTOCOL_VERSIONS
from utux.workspace.layout import EVENT_LOG_FILE


@pytest.fixture
def project(tmp_path: Path) -> Path:
    return new_project(tmp_path)


def _tool_calls(project: Path) -> list[object]:
    return [e for e in EventLog(project / EVENT_LOG_FILE) if e.type is EventType.TOOL_CALL]


# Approval comes first, and binds manifest, version and executable --------------------


def test_an_unapproved_server_is_never_started(project: Path, tmp_path: Path) -> None:
    marker = tmp_path / "started"
    manifest = write_manifest(tmp_path / "pack", marker=marker)
    client = provider(project, manifest)
    with pytest.raises(ToolNotApprovedError, match="utux mcp approve"):
        client.call("echo", {})
    with pytest.raises(ToolNotApprovedError):
        client.list_tools()
    assert not marker.exists()


def test_an_approved_server_starts_and_answers(project: Path, tmp_path: Path) -> None:
    marker = tmp_path / "started"
    manifest = write_manifest(tmp_path / "pack", marker=marker)
    approve(project, manifest)
    client = provider(project, manifest)
    try:
        assert client.call("echo", {"a": 1}).text == '{"a": 1}'
        assert marker.exists()
    finally:
        client.close()


def test_a_changed_manifest_voids_the_approval(project: Path, tmp_path: Path) -> None:
    marker = tmp_path / "started"
    manifest = write_manifest(tmp_path / "pack", marker=marker)
    approve(project, manifest)
    # The same server, with one tool more in its manifest.
    write_manifest(tmp_path / "pack", marker=marker, tools=("echo", "env", "big", "fail", "hidden"))
    client = provider(project, manifest)
    with pytest.raises(ToolNotApprovedError):
        client.call("echo", {})
    assert not marker.exists()


def test_a_changed_pinned_version_voids_the_approval(project: Path, tmp_path: Path) -> None:
    manifest = write_manifest(tmp_path / "pack", version="1.0.0")
    approve(project, manifest)
    write_manifest(tmp_path / "pack", version="1.0.1")
    with pytest.raises(ToolNotApprovedError):
        provider(project, manifest).call("echo", {})


def test_a_changed_executable_voids_the_approval(project: Path, tmp_path: Path) -> None:
    from utux.tools.approval import ServerBinding, approval_problem

    manifest = write_manifest(tmp_path / "pack")
    binding = approve(project, manifest)
    other = ServerBinding(
        server=binding.server,
        manifest_hash=binding.manifest_hash,
        version=binding.version,
        binary_path=binding.binary_path,
        binary_hash="sha256:" + "0" * 64,
    )
    assert approval_problem(project, binding) is None
    assert approval_problem(project, other) == "binary_changed"


def test_a_server_reporting_another_version_is_stopped(project: Path, tmp_path: Path) -> None:
    manifest = write_manifest(tmp_path / "pack", version="1.0.0", reported="2.0.0")
    approve(project, manifest)
    client = provider(project, manifest)
    with pytest.raises(ToolUnavailableError, match=r"2\.0\.0"):
        client.call("echo", {})
    # It stays unavailable.
    with pytest.raises(ToolUnavailableError):
        client.list_tools()


# The protocol ----------------------------------------------------------------------------


def test_the_protocol_version_is_a_constant_the_client_supports() -> None:
    assert PROTOCOL_VERSION in SUPPORTED_PROTOCOL_VERSIONS


@pytest.mark.parametrize("mode", ["old-protocol", "garbage", "crash"])
def test_a_server_that_breaks_the_protocol_is_unavailable(
    project: Path, tmp_path: Path, mode: str
) -> None:
    manifest = write_manifest(tmp_path / "pack", mode=mode)
    approve(project, manifest)
    client = provider(project, manifest, timeout_seconds=5.0)
    with pytest.raises(ToolUnavailableError):
        client.list_tools()


def test_a_server_that_does_not_answer_times_out(project: Path, tmp_path: Path) -> None:
    manifest = write_manifest(tmp_path / "pack", mode="silent")
    approve(project, manifest)
    client = provider(project, manifest, timeout_seconds=1.0)
    with pytest.raises(ToolUnavailableError, match=r"1\.0 seconds"):
        client.list_tools()
    client.close()


def test_tools_are_listed_across_pages_and_only_the_allowed_ones(
    project: Path, tmp_path: Path
) -> None:
    manifest = write_manifest(tmp_path / "pack")
    approve(project, manifest)
    client = provider(project, manifest)
    try:
        names = [tool.name for tool in client.list_tools()]
        assert names == ["echo", "env", "big", "fail"]
    finally:
        client.close()


def test_a_request_from_the_server_is_answered_method_not_found(
    project: Path, tmp_path: Path
) -> None:
    manifest = write_manifest(tmp_path / "pack")
    approve(project, manifest)
    client = provider(project, manifest)
    try:
        # The server asks roots/list mid-call and checks the client's answer.
        assert json.loads(client.call("echo", {"ask": True}).text) == {"ask": True}
    finally:
        client.close()


def test_a_server_error_answer_is_a_call_error(project: Path, tmp_path: Path) -> None:
    # A tool the manifest allows, but the server does not have.
    manifest = write_manifest(tmp_path / "pack", tools=("echo", "missing"))
    approve(project, manifest)
    client = provider(project, manifest)
    try:
        with pytest.raises(ToolCallError, match="unknown tool"):
            client.call("missing", {})
        # The server stays usable.
        assert client.call("echo", {}).text == "{}"
    finally:
        client.close()


# Tool output is data, and size-limited -----------------------------------------------------


def test_an_oversized_result_is_refused_whole(project: Path, tmp_path: Path) -> None:
    manifest = write_manifest(tmp_path / "pack")
    approve(project, manifest)
    client = provider(project, manifest, max_output_chars=1000)
    try:
        assert len(client.call("big", {"size": 1000}).text) == 1000
        with pytest.raises(ToolOutputTooLargeError, match="1000"):
            client.call("big", {"size": 1001})
    finally:
        client.close()


def test_the_child_gets_only_the_credentials_its_manifest_names(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SYNTHETIC_ALLOWED_KEY", "synthetic-value")
    monkeypatch.setenv("SYNTHETIC_OTHER_SECRET", "synthetic-other")
    manifest = write_manifest(
        tmp_path / "pack", credentials=("SYNTHETIC_ALLOWED_KEY", "SYNTHETIC_UNSET_KEY")
    )
    approve(project, manifest)
    client = provider(project, manifest)
    try:
        names = set(json.loads(client.call("env", {}).text))
    finally:
        client.close()
    assert "SYNTHETIC_ALLOWED_KEY" in names
    assert "SYNTHETIC_OTHER_SECRET" not in names
    assert "SYNTHETIC_UNSET_KEY" not in names
    assert "HOME" not in names
    assert "PATH" not in names


# Every call is logged by hashes --------------------------------------------------------------


def test_every_call_writes_a_tool_call_event_with_hashes(project: Path, tmp_path: Path) -> None:
    manifest = write_manifest(tmp_path / "pack")
    approve(project, manifest)
    client = provider(project, manifest)
    try:
        result = client.call("echo", {"b": 2, "a": 1})
        failed = client.call("fail", {})
        with pytest.raises(ToolNotAllowedError):
            client.call("hidden", {"x": 1})
    finally:
        client.close()
    ok, tool_failed, refused = _tool_calls(project)
    canonical = json.dumps({"a": 1, "b": 2}, sort_keys=True, separators=(",", ":"))
    assert ok.input_hash == "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()
    assert ok.output_hash == "sha256:" + hashlib.sha256(result.text.encode()).hexdigest()
    assert (ok.status, ok.status_reason, ok.tool_version) == (EventStatus.OK, None, "1.0.0")
    assert ok.data == {"server": "synthetic", "tool": "echo"}
    assert ok.actor == "system:utux"
    assert failed.is_error is True
    assert (tool_failed.status, tool_failed.status_reason) == (EventStatus.ERROR, "tool_error")
    assert (refused.status, refused.status_reason) == (EventStatus.REFUSED, "tool_not_allowed")
    assert refused.output_hash is None
    log = (project / EVENT_LOG_FILE).read_text(encoding="utf-8")
    # Neither arguments nor results are stored.
    assert '"b": 2' not in log
    assert "synthetic tool failure" not in log


def test_a_run_any_command_tool_is_never_listed_or_called(project: Path, tmp_path: Path) -> None:
    # BioMCP exposes a tool "biomcp" that runs any of its commands; the
    # scripted server has one of that name. No manifest allows it.
    manifest = write_manifest(tmp_path / "pack")
    approve(project, manifest)
    client = provider(project, manifest)
    try:
        assert "biomcp" not in {tool.name for tool in client.list_tools()}
        with pytest.raises(ToolNotAllowedError):
            client.call("biomcp", {"command": "synthetic"})
    finally:
        client.close()
    refused = _tool_calls(project)[-1]
    assert (refused.status_reason, refused.data["tool"]) == ("tool_not_allowed", "biomcp")
