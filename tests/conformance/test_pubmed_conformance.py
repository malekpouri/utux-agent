"""M2-07: the PubMed source through BioMCP passes the LiteratureSource conformance suite.

It runs on a scripted tool provider that answers with synthetic texts in the
assumed, unconfirmed shape of BioMCP's answers (see the fixtures' README).
"""

from collections.abc import Mapping
from pathlib import Path

from literature_source_suite import Failure, LiteratureSourceConformance

from utux.errors import ToolUnavailableError
from utux.interfaces.literature_source import LiteratureSource
from utux.interfaces.tool_provider import JsonValue, ToolResult
from utux.sources.pubmed import PubMedSource
from utux.tools.scripted import ScriptedToolProvider

RECORDED = Path(__file__).resolve().parents[1] / "fixtures" / "literature" / "pubmed_biomcp"
KNOWN = "pmid:9990000001"
UNKNOWN = "pmid:9990000009"


def _text(name: str) -> str:
    return (RECORDED / name).read_text(encoding="utf-8")


def _search(arguments: Mapping[str, JsonValue]) -> ToolResult:
    return ToolResult(text=_text("search_comparison.json"), is_error=False)


def _get(arguments: Mapping[str, JsonValue]) -> ToolResult:
    if arguments.get("id") == KNOWN.removeprefix("pmid:"):
        return ToolResult(text=_text("article_known.json"), is_error=False)
    return ToolResult(text=_text("article_not_found.txt"), is_error=True)


class TestPubMedSource(LiteratureSourceConformance):
    known = KNOWN
    unknown = UNKNOWN

    def make_source(self) -> LiteratureSource:
        return PubMedSource(ScriptedToolProvider({"search": _search, "get": _get}, name="biomcp"))

    def make_failing(self, failure: Failure) -> LiteratureSource:
        if failure is Failure.UNAVAILABLE:
            tools = ScriptedToolProvider({}, unavailable=ToolUnavailableError("synthetic"))
        else:
            text, error = {
                Failure.RATE_LIMIT: ("Rate limited: too many requests (429)", True),
                Failure.INVALID_RESPONSE: ("{not json", False),
            }[failure]
            answer = ToolResult(text=text, is_error=error)
            tools = ScriptedToolProvider({"search": answer, "get": answer}, name="biomcp")
        return PubMedSource(tools)
