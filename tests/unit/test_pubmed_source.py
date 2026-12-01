"""M2-07: the PubMed source on top of a ToolProvider: arguments sent, fields read.

The answers are synthetic, in an assumed shape that is unconfirmed until
the maintainer records real BioMCP answers.
"""

import json
from collections.abc import Mapping
from pathlib import Path

import pytest

from utux.errors import (
    LiteratureInvalidResponseError,
    LiteratureNotFoundError,
    LiteratureUnavailableError,
    ToolNotApprovedError,
    ToolOutputTooLargeError,
)
from utux.interfaces.tool_provider import JsonValue, ToolResult
from utux.schemas.claim_ledger import CheckedText
from utux.schemas.source_record import SourceVersion
from utux.sources.pubmed import PubMedSource
from utux.tools.scripted import ScriptedToolProvider

RECORDED = Path(__file__).resolve().parents[1] / "fixtures" / "literature" / "pubmed_biomcp"


class _Recording:
    """A scripted BioMCP that keeps the arguments of each call."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, JsonValue]]] = []

    def answer(self, tool: str, name: str) -> object:
        def run(arguments: Mapping[str, JsonValue]) -> ToolResult:
            self.calls.append((tool, dict(arguments)))
            return ToolResult(text=(RECORDED / name).read_text(encoding="utf-8"), is_error=False)

        return run


def _source() -> tuple[PubMedSource, _Recording]:
    recording = _Recording()
    tools = ScriptedToolProvider(
        {
            "search": recording.answer("search", "search_comparison.json"),  # type: ignore[dict-item]
            "get": recording.answer("get", "article_known.json"),  # type: ignore[dict-item]
        },
        name="biomcp",
    )
    return PubMedSource(tools), recording


def test_search_asks_for_articles_as_json_and_reads_the_rows() -> None:
    source, recording = _source()
    works = source.search("synthetic method comparison", 3)
    assert recording.calls == [
        (
            "search",
            # The recorded request (maintainer, 2026-11-30): PubMed only, by
            # relevance; BioMCP refuses "query" for articles.
            {
                "entity": "article",
                "keyword": ["synthetic method comparison"],
                "source": "pubmed",
                "sort": "relevance",
                "limit": 3,
                "json": True,
            },
        )
    ]
    assert [w.identifier for w in works] == [
        "pmid:9990000001",
        "pmid:9990000002",
        "pmid:9990000003",
    ]
    first = works[0]
    assert first.title == "A synthetic method comparison in cultured cells."
    assert first.year == 2021
    assert first.venue == "Synthetic Journal of Methods"
    # A search row carries no authors; get gives them.
    assert first.authors == ()
    assert first.url == "https://pubmed.ncbi.nlm.nih.gov/9990000001/"
    assert works[1].year == 2019
    assert (works[2].year, works[2].venue) == (2018, "Synthetic Letters")


def test_fetch_gives_the_abstract_as_the_text() -> None:
    source, recording = _source()
    fetched = source.fetch("pmid:9990000001")
    assert recording.calls == [("get", {"entity": "article", "id": "9990000001", "json": True})]
    assert fetched.text is not None
    assert fetched.text.startswith("Synthetic method A reached 81.0 percent")
    assert fetched.checked_text is CheckedText.ABSTRACT
    assert fetched.source_version is SourceVersion.INDEX_ABSTRACT
    assert fetched.extraction_method == "biomcp_article"
    assert fetched.metadata.identifier == "pmid:9990000001"


def test_resolve_gives_the_metadata_only() -> None:
    source, _ = _source()
    work = source.resolve("pmid:9990000001")
    assert (work.identifier, work.year) == ("pmid:9990000001", 2021)


@pytest.mark.parametrize("identifier", ["doi:10.0000/synthetic", "pmid:", "pmid:12ab"])
def test_an_identifier_that_is_not_a_pmid_is_not_found(identifier: str) -> None:
    source, recording = _source()
    with pytest.raises(LiteratureNotFoundError):
        source.resolve(identifier)
    assert recording.calls == []


def test_name_and_external() -> None:
    source, _ = _source()
    assert (source.name, source.is_external) == ("pubmed", True)


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (ToolNotApprovedError("synthetic"), LiteratureUnavailableError),
        (ToolOutputTooLargeError("synthetic"), LiteratureInvalidResponseError),
    ],
)
def test_tool_provider_errors_become_literature_errors(
    error: Exception, expected: type[Exception]
) -> None:
    def fail(arguments: Mapping[str, JsonValue]) -> ToolResult:
        raise error

    source = PubMedSource(ScriptedToolProvider({"get": fail, "search": fail}, name="biomcp"))
    with pytest.raises(expected):
        source.resolve("pmid:9990000001")


@pytest.mark.parametrize(
    "text",
    [
        json.dumps({"title": "An answer without its PMID"}),
        json.dumps({"pmid": "9990000002", "title": "Another PMID than asked for"}),
        json.dumps(["not", "an", "object"]),
    ],
)
def test_an_answer_that_does_not_fit_is_an_invalid_response(text: str) -> None:
    source = PubMedSource(
        ScriptedToolProvider({"get": ToolResult(text=text, is_error=False)}, name="biomcp")
    )
    with pytest.raises(LiteratureInvalidResponseError):
        source.resolve("pmid:9990000001")


# Against the maintainer's recordings of BioMCP 0.9.3 (2026-11-30) ----------------------------


def _failing(text: str) -> PubMedSource:
    answer = ToolResult(text=text, is_error=True)
    return PubMedSource(ScriptedToolProvider({"search": answer, "get": answer}, name="biomcp"))


def test_a_missing_pmid_is_not_found_by_biomcps_own_wording() -> None:
    text = (RECORDED / "article_not_found.txt").read_text(encoding="utf-8")
    with pytest.raises(LiteratureNotFoundError, match="article '9990000009' not found"):
        _failing(text).resolve("pmid:9990000009")


def test_biomcps_error_text_is_in_the_error_cut_and_scrubbed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    refused = (RECORDED / "search_unknown_field.txt").read_text(encoding="utf-8")
    with pytest.raises(LiteratureUnavailableError, match="unknown article search field: query"):
        _failing(refused).search("synthetic", 3)
    monkeypatch.setenv("NCBI_API_KEY", "synthetic-ncbi-key-0123")
    monkeypatch.setenv("S2_API_KEY", "synthetic-s2-key-4567")
    text = "failed with synthetic-ncbi-key-0123 and synthetic-s2-key-4567 " + "x" * 400
    with pytest.raises(LiteratureUnavailableError) as caught:
        _failing(text).search("synthetic", 3)
    message = str(caught.value)
    assert "synthetic-ncbi-key-0123" not in message
    assert "synthetic-s2-key-4567" not in message
    assert "[redacted]" in message
    # No more than the first 200 characters of BioMCP's text.
    assert "x" * 200 not in message


def test_the_recorded_get_structure_is_read() -> None:
    source, _ = _source()
    fetched = source.fetch("pmid:9990000001")
    assert fetched.text == (
        "Synthetic method A reached 81.0 percent accuracy in synthetic cells. "
        "Method B reached 74.0 percent."
    )
    assert fetched.metadata.venue == "Synthetic Journal of Methods"


def test_the_source_calls_only_search_and_get() -> None:
    source, recording = _source()
    source.search("synthetic", 2)
    source.fetch("pmid:9990000001")
    source.resolve("pmid:9990000001")
    assert {tool for tool, _ in recording.calls} == {"search", "get"}


def _search_with(document: dict[str, object]) -> tuple[PubMedSource, _Recording]:
    recording = _Recording()

    def run(arguments: Mapping[str, JsonValue]) -> ToolResult:
        recording.calls.append(("search", dict(arguments)))
        return ToolResult(text=json.dumps(document), is_error=False)

    return PubMedSource(ScriptedToolProvider({"search": run}, name="biomcp")), recording


def _recorded_search() -> dict[str, object]:
    document = json.loads((RECORDED / "search_comparison.json").read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    return document


def test_search_asks_biomcp_for_at_most_its_limit_of_25() -> None:
    # The recorded schema: limit from 1 to 25. The contract allows up to 100.
    source, recording = _search_with(_recorded_search())
    source.search("synthetic", 100)
    assert recording.calls[0][1]["limit"] == 25


def test_a_long_query_is_cut_at_a_word_within_256_characters() -> None:
    # The recorded schema: one keyword of at most 256 characters.
    source, recording = _search_with(_recorded_search())
    query = " ".join(["synthetic"] * 40)
    source.search(query, 3)
    (keyword,) = recording.calls[0][1]["keyword"]  # type: ignore[misc]
    assert isinstance(keyword, str)
    assert len(keyword) <= 256
    assert query.startswith(keyword)
    assert not keyword.endswith(" ")
    assert query[len(keyword)] == " "


def test_a_retracted_row_is_left_out() -> None:
    document = _recorded_search()
    rows = document["results"]
    assert isinstance(rows, list)
    rows[1] = {**rows[1], "is_retracted": True}
    source, _ = _search_with(document)
    assert [w.identifier for w in source.search("synthetic", 3)] == [
        "pmid:9990000001",
        "pmid:9990000003",
    ]


def test_a_single_overlong_word_is_cut_to_256_characters() -> None:
    source, recording = _search_with(_recorded_search())
    source.search("x" * 300, 3)
    assert recording.calls[0][1]["keyword"] == ["x" * 256]
