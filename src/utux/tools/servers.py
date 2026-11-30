"""The MCP servers of a project: those its domain pack defines (M2-07).

A project enables a pack with `domain_pack`; the pack's `mcp/` directory
holds its servers' manifests. `utux.yaml` may set only a server's executable
path (`mcp.binaries`).
"""

from pathlib import Path

from utux.core.services import packs_directory
from utux.errors import ToolUnavailableError
from utux.schemas.project_config import load_project_config
from utux.tools.approval import ServerBinding, resolve_binding
from utux.tools.manifest import ServerManifest, load_manifest, pack_servers
from utux.tools.mcp import DEFAULT_TIMEOUT_SECONDS, McpToolProvider
from utux.workspace.layout import CONFIG_FILE


def server_binding(
    project: Path, server: str, packs: Path | None = None
) -> tuple[ServerManifest, ServerBinding]:
    """The manifest of a server of the project's pack, and its current binding.

    Raises:
        ContractValidationError: `utux.yaml` or the manifest is not valid.
        ToolUnavailableError: The pack does not define the server, or its
            executable is not found.
    """
    config = load_project_config(project / CONFIG_FILE)
    servers = pack_servers(packs or packs_directory(), config.domain_pack)
    if server not in servers:
        defined = ", ".join(sorted(servers)) or "none"
        raise ToolUnavailableError(
            f"the domain pack {config.domain_pack} defines no MCP server {server}; it defines: "
            f"{defined}"
        )
    path = servers[server]
    return load_manifest(path), resolve_binding(path, config.mcp.binaries.get(server))


def open_server(
    project: Path,
    server: str,
    packs: Path | None = None,
    *,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> McpToolProvider:
    """A provider for a server of the project's pack. It starts on first use, if approved.

    Raises:
        As `server_binding`.
    """
    manifest, binding = server_binding(project, server, packs)
    return McpToolProvider(manifest, binding, project=project, timeout_seconds=timeout_seconds)
