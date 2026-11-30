"""Helpers for the MCP tests (M2-07): a manifest for the scripted server, an approved project.

The server is `tests/fixtures/mcp/scripted_server.py`, run with this Python
in isolated mode. Everything here is synthetic.
"""

import json
import sys
from collections.abc import Sequence
from pathlib import Path

from utux.tools.approval import ServerBinding, record_approval, resolve_binding
from utux.tools.manifest import load_manifest
from utux.tools.mcp import McpToolProvider

from utux.schemas.project_config import DataPolicy
from utux.workspace.project import init_project

SERVER = Path(__file__).resolve().parents[1] / "fixtures" / "mcp" / "scripted_server.py"
TOOLS = ("echo", "env", "big", "fail")


def write_manifest(
    directory: Path,
    *,
    mode: str = "normal",
    version: str = "1.0.0",
    reported: str | None = None,
    marker: Path | None = None,
    tools: Sequence[str] = TOOLS,
    credentials: Sequence[str] = (),
    name: str = "synthetic",
) -> Path:
    """A manifest for the scripted server; `reported` is the version it reports."""
    directory.mkdir(parents=True, exist_ok=True)
    args = ["-I", str(SERVER), mode, reported or version]
    if marker is not None:
        args.append(str(marker))
    document = {
        "schema_version": 1,
        "name": name,
        "command": sys.executable,
        "args": args,
        "version": version,
        "tools": list(tools),
        "paths": [],
        "hosts": [],
        "credentials": list(credentials),
        "notes": "A synthetic server for tests.",
    }
    path = directory / f"{name}.json"
    path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    return path


def new_project(directory: Path) -> Path:
    return init_project(
        directory / "project", budget_usd=1.0, data_policy=DataPolicy.EXTERNAL_ALLOWED
    )


def approve(project: Path, manifest: Path) -> ServerBinding:
    binding = resolve_binding(manifest)
    record_approval(project, binding, person="a01")
    return binding


def provider(project: Path, manifest: Path, **options: float) -> McpToolProvider:
    return McpToolProvider(
        load_manifest(manifest), resolve_binding(manifest), project=project, **options
    )
