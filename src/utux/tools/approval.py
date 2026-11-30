"""The approval of an MCP server, bound to its manifest, version and executable (ADR-0013).

`utux mcp approve` records an approval as an `mcp_server_approved` event
in the project's log, with the hash of the manifest file, the version the
manifest pins, and the path and SHA-256 of the resolved executable. A
server runs only while its current binding equals the latest approval of
that server; any change voids it, and an unapproved server is never
started (maintainer, 2026-11-30).
"""

import os
import shutil
from dataclasses import dataclass
from pathlib import Path

from utux.core.approvals import person_actor
from utux.errors import ToolNotApprovedError, ToolUnavailableError
from utux.events.log import EventLog
from utux.schemas.event import Event, EventStatus, EventType, NewEvent
from utux.tools.manifest import load_manifest
from utux.workspace.hashing import hash_file
from utux.workspace.layout import EVENT_LOG_FILE
from utux.workspace.writer import writing_command


@dataclass(frozen=True)
class ServerBinding:
    """What an approval binds: the server's manifest, version and executable."""

    server: str
    manifest_hash: str
    version: str
    binary_path: str
    binary_hash: str

    def data(self) -> dict[str, str | int | float | bool | None]:
        """The binding as the data of an `mcp_server_approved` event."""
        return {
            "server": self.server,
            "manifest_hash": self.manifest_hash,
            "version": self.version,
            "binary_path": self.binary_path,
            "binary_hash": self.binary_hash,
        }


def resolve_binding(manifest_path: Path, override: str | None = None) -> ServerBinding:
    """The binding of a manifest: its hash, its pinned version and the resolved executable.

    The executable is `override` when given (from `mcp.binaries` in
    `utux.yaml`), else the manifest's command, found on `PATH` unless it is
    an absolute path. Symbolic links are resolved, and the file is hashed.
    Nothing is run.

    Raises:
        ContractValidationError: The manifest is not valid.
        ToolUnavailableError: The executable is not found.
    """
    manifest = load_manifest(manifest_path)
    command = override or manifest.command
    found = command if os.path.isabs(command) else shutil.which(command)
    if found is None or not Path(found).is_file():
        raise ToolUnavailableError(
            f"{manifest.name}: the executable {command} is not found; install it, or set its "
            f"path under mcp.binaries.{manifest.name} in utux.yaml"
        )
    executable = Path(found).resolve()
    return ServerBinding(
        server=manifest.name,
        manifest_hash=hash_file(manifest_path),
        version=manifest.version,
        binary_path=str(executable),
        binary_hash=hash_file(executable),
    )


def record_approval(project: Path, binding: ServerBinding, *, person: str) -> Event:
    """Record a person's approval of a server's binding, under the project lock.

    Raises:
        ApprovalAnswerError: The person's id cannot be recorded.
        ProjectLockedError: Another command holds the project lock.
    """
    actor = person_actor(person)
    with writing_command(project, "mcp approve"):
        return EventLog(project / EVENT_LOG_FILE).append(
            NewEvent(
                actor=actor,
                type=EventType.MCP_SERVER_APPROVED,
                status=EventStatus.OK,
                data=binding.data(),
            )
        )


def approval_problem(project: Path, binding: ServerBinding) -> str | None:
    """None when the latest approval of the server matches the binding, else why not.

    The reasons are `not_approved`, `manifest_changed`, `version_changed`
    and `binary_changed`, checked in that order.
    """
    latest = None
    for event in EventLog(project / EVENT_LOG_FILE):
        if event.type is EventType.MCP_SERVER_APPROVED and event.data.get("server") == (
            binding.server
        ):
            latest = event
    if latest is None:
        return "not_approved"
    for key, reason in (
        ("manifest_hash", "manifest_changed"),
        ("version", "version_changed"),
        ("binary_hash", "binary_changed"),
    ):
        if latest.data.get(key) != getattr(binding, key):
            return reason
    return None


def check_approval(project: Path, binding: ServerBinding) -> None:
    """Raise unless the server's binding is approved.

    Raises:
        ToolNotApprovedError: No approval, or one voided by a change.
    """
    problem = approval_problem(project, binding)
    if problem is not None:
        raise ToolNotApprovedError(
            f"{binding.server}: {problem.replace('_', ' ')}; it is not started. Review and "
            f"approve it with utux mcp approve {project} {binding.server}"
        )
