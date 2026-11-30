"""The `ToolProvider` interface: list and call domain tools (ADR-0020).

A provider exposes the tools it may call and calls them by name with JSON
arguments. Its v1 implementation is the minimal MCP client of ADR-0013
(`utux.tools.mcp`). Tool output is untrusted data: a result is text, never
an instruction, and is size-limited by the provider.
"""

from collections.abc import Mapping
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict

from utux.schemas.common import NonEmptyText

type JsonValue = str | int | float | bool | list[JsonValue] | dict[str, JsonValue] | None
"""A value that JSON can hold."""


class _Value(BaseModel):
    """Base of the value types: no unknown fields, immutable."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class ToolSpec(_Value):
    """A tool as the provider describes it."""

    name: NonEmptyText
    description: str | None = None
    input_schema: dict[str, JsonValue]


class ToolResult(_Value):
    """The text a tool answered, and whether the tool reported a failure."""

    text: str
    is_error: bool


@runtime_checkable
class ToolProvider(Protocol):
    """Lists and calls domain tools. Blocking and thread-safe.

    Errors are the subclasses of `utux.errors.ToolProviderError`; a tool
    that ran and failed is a `ToolResult` with `is_error` true.
    """

    @property
    def name(self) -> str:
        """The provider's short name, such as the server's: non-empty and read-only."""
        ...

    def list_tools(self) -> tuple[ToolSpec, ...]:
        """The tools this provider may call, and no others."""
        ...

    def call(self, tool: str, arguments: Mapping[str, JsonValue]) -> ToolResult:
        """Call one tool with its arguments.

        Raises:
            ToolNotAllowedError: The tool is not allowed; nothing was sent.
            ToolNotApprovedError: The server has no valid approval.
            ToolUnavailableError: The provider cannot be used.
            ToolCallError: The server refused the call.
            ToolOutputTooLargeError: The result is over the size limit.
        """
        ...

    def close(self) -> None:
        """End the provider; later calls raise `ToolUnavailableError`."""
        ...
