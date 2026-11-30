"""M2-07: the scripted tool provider passes the ToolProvider conformance suite."""

import json
from collections.abc import Mapping

from tool_provider_suite import ToolProviderConformance
from utux.interfaces.tool_provider import JsonValue, ToolProvider, ToolResult
from utux.tools.scripted import ScriptedToolProvider

from utux.errors import ToolUnavailableError


def _echo(arguments: Mapping[str, JsonValue]) -> ToolResult:
    return ToolResult(text=json.dumps(dict(arguments), sort_keys=True), is_error=False)


class TestScriptedToolProvider(ToolProviderConformance):
    def make_provider(self) -> ToolProvider:
        return ScriptedToolProvider(
            {"echo": _echo, "fail": ToolResult(text="synthetic failure", is_error=True)}
        )

    def make_unavailable(self) -> ToolProvider:
        return ScriptedToolProvider({}, unavailable=ToolUnavailableError("synthetic outage"))
