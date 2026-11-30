"""Conformance suite for `ToolProvider` (ADR-0020).

Every implementation must pass this suite. Subclass `ToolProviderConformance`
in a test module, name the subclass `Test...`, and implement the `make_...`
methods. The suite never reaches the network.
"""

import inspect
from abc import ABC, abstractmethod
from concurrent.futures import ThreadPoolExecutor

import pytest
from utux.interfaces.tool_provider import ToolProvider, ToolResult, ToolSpec

from utux.errors import ToolNotAllowedError, ToolUnavailableError


class ToolProviderConformance(ABC):
    """Tests that every `ToolProvider` implementation must pass.

    The provider of `make_provider` allows the tools `echo` (its text is the
    arguments as JSON with sorted keys) and `fail` (a tool that reports a
    failure), and its server also has a tool `hidden` that is not allowed.
    """

    @abstractmethod
    def make_provider(self) -> ToolProvider:
        """A working provider with the tools above."""

    @abstractmethod
    def make_unavailable(self) -> ToolProvider:
        """A provider whose server cannot be reached or started."""

    def test_is_a_tool_provider(self) -> None:
        provider = self.make_provider()
        try:
            assert isinstance(provider, ToolProvider)
            assert list(inspect.signature(provider.call).parameters) == ["tool", "arguments"]
        finally:
            provider.close()

    def test_name_is_non_empty_text_and_read_only(self) -> None:
        provider = self.make_provider()
        try:
            assert isinstance(provider.name, str)
            assert provider.name.strip()
            with pytest.raises(AttributeError):
                provider.name = "other"  # type: ignore[misc]
        finally:
            provider.close()

    def test_list_tools_gives_only_the_allowed_tools(self) -> None:
        provider = self.make_provider()
        try:
            tools = provider.list_tools()
            assert all(isinstance(tool, ToolSpec) for tool in tools)
            names = {tool.name for tool in tools}
            assert {"echo", "fail"} <= names
            assert "hidden" not in names
        finally:
            provider.close()

    def test_a_call_gives_the_tools_text(self) -> None:
        provider = self.make_provider()
        try:
            result = provider.call("echo", {"b": 2, "a": "x"})
            assert result == ToolResult(text='{"a": "x", "b": 2}', is_error=False)
        finally:
            provider.close()

    def test_a_tool_that_fails_is_a_result_not_an_error(self) -> None:
        provider = self.make_provider()
        try:
            result = provider.call("fail", {})
            assert result.is_error is True
            assert result.text
        finally:
            provider.close()

    @pytest.mark.parametrize("tool", ["hidden", "absent"])
    def test_a_tool_not_allowed_is_refused_before_it_is_sent(self, tool: str) -> None:
        provider = self.make_provider()
        try:
            with pytest.raises(ToolNotAllowedError):
                provider.call(tool, {})
        finally:
            provider.close()

    def test_an_unavailable_provider_raises_a_typed_error(self) -> None:
        provider = self.make_unavailable()
        try:
            with pytest.raises(ToolUnavailableError):
                provider.call("echo", {})
            with pytest.raises(ToolUnavailableError):
                provider.list_tools()
        finally:
            provider.close()

    def test_a_closed_provider_is_unavailable(self) -> None:
        provider = self.make_provider()
        provider.close()
        with pytest.raises(ToolUnavailableError):
            provider.call("echo", {})

    def test_calls_from_several_threads_at_once(self) -> None:
        provider = self.make_provider()
        try:
            with ThreadPoolExecutor(max_workers=8) as pool:
                results = list(pool.map(lambda n: provider.call("echo", {"n": n}), range(24)))
            assert [r.text for r in results] == [f'{{"n": {n}}}' for n in range(24)]
        finally:
            provider.close()
