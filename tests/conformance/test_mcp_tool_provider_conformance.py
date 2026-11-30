"""M2-07: the MCP client passes the ToolProvider conformance suite.

It runs against the scripted MCP server of `tests/fixtures/mcp/`, started as
a child process; no network.
"""

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "unit"))

from mcp_fakes import approve, new_project, provider, write_manifest
from tool_provider_suite import ToolProviderConformance

from utux.interfaces.tool_provider import ToolProvider


class TestMcpToolProvider(ToolProviderConformance):
    def _approved(self, mode: str) -> ToolProvider:
        root = Path(tempfile.mkdtemp(prefix="utux-mcp-"))
        project = new_project(root)
        manifest = write_manifest(root / "pack", mode=mode)
        approve(project, manifest)
        return provider(project, manifest, timeout_seconds=5.0)

    def make_provider(self) -> ToolProvider:
        return self._approved("normal")

    def make_unavailable(self) -> ToolProvider:
        return self._approved("crash")
