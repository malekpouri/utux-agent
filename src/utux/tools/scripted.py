"""A scripted `ToolProvider` for tests: it answers from a table and starts nothing."""

import threading
from collections.abc import Callable, Mapping

from utux.errors import ToolNotAllowedError, ToolProviderError, ToolUnavailableError
from utux.interfaces.tool_provider import JsonValue, ToolResult, ToolSpec

Answer = ToolResult | ToolProviderError | Callable[[Mapping[str, JsonValue]], ToolResult]
"""A fixed result, an error to raise, or a function of the arguments."""


class ScriptedToolProvider:
    """Answers each allowed tool from its entry; any other tool is not allowed.

    With `unavailable`, every call and listing raises that error, as a
    provider whose server cannot be reached.
    """

    def __init__(
        self,
        tools: Mapping[str, Answer],
        *,
        name: str = "scripted",
        unavailable: ToolUnavailableError | None = None,
    ) -> None:
        self._tools = dict(tools)
        self._name = name
        self._unavailable = unavailable
        self._closed = False
        self._lock = threading.Lock()

    @property
    def name(self) -> str:
        """The provider's name."""
        return self._name

    def _usable(self) -> None:
        if self._closed:
            raise ToolUnavailableError(f"{self._name}: the provider is closed")
        if self._unavailable is not None:
            raise self._unavailable

    def list_tools(self) -> tuple[ToolSpec, ...]:
        """The scripted tools, with an empty object schema each."""
        self._usable()
        return tuple(ToolSpec(name=name, input_schema={"type": "object"}) for name in self._tools)

    def call(self, tool: str, arguments: Mapping[str, JsonValue]) -> ToolResult:
        """The scripted answer of the tool."""
        self._usable()
        if tool not in self._tools:
            raise ToolNotAllowedError(f"{self._name}: {tool} is not an allowed tool")
        with self._lock:
            answer = self._tools[tool]
        if isinstance(answer, ToolProviderError):
            raise answer
        if isinstance(answer, ToolResult):
            return answer
        return answer(arguments)

    def close(self) -> None:
        """Close the provider."""
        self._closed = True
