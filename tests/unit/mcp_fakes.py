"""Helpers for the MCP tests (M2-07): a manifest for the scripted server, an approved project.

The server is `tests/fixtures/mcp/scripted_server.py`, run with this Python
in isolated mode. Everything here is synthetic.
"""

import json
import os
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path

from utux.schemas.project_config import DataPolicy
from utux.tools.approval import ServerBinding, record_approval, resolve_binding
from utux.tools.manifest import load_manifest
from utux.tools.mcp import McpToolProvider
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


@contextmanager
def synthetic_git_identity(directory: Path) -> Iterator[None]:
    """A synthetic git identity while the body runs, as a project's first commit needs one."""
    config = directory / "synthetic.gitconfig"
    config.write_text(
        "[user]\n\tname = Synthetic Person\n\temail = person@example.org\n", encoding="utf-8"
    )
    saved = {name: os.environ.get(name) for name in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM")}
    os.environ["GIT_CONFIG_GLOBAL"] = str(config)
    os.environ["GIT_CONFIG_NOSYSTEM"] = "1"
    try:
        yield
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def new_project(directory: Path, *, domain_pack: str | None = None) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    with synthetic_git_identity(directory):
        return init_project(
            directory / "project",
            budget_usd=1.0,
            data_policy=DataPolicy.EXTERNAL_ALLOWED,
            domain_pack=domain_pack,
        )


def approve(project: Path, manifest: Path) -> ServerBinding:
    binding = resolve_binding(manifest)
    record_approval(project, binding, person="a01")
    return binding


def provider(project: Path, manifest: Path, **options: float) -> McpToolProvider:
    return McpToolProvider(
        load_manifest(manifest), resolve_binding(manifest), project=project, **options
    )
