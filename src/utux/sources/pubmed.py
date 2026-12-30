"""PubMed through BioMCP: a `LiteratureSource` on top of a `ToolProvider` (M2-07).

BioMCP (`biomcp-cli` 0.9.3, MIT) has no PubMed tool of its own: articles go
through its typed `search` and `get` tools with `entity: article`, and
`json: true` asks for its JSON answer (its MCP reference). The source asks
for PMIDs only, `pmid:<digits>`, and reads the abstract as the text.

**Against the recordings.** The maintainer recorded BioMCP 0.9.3's answers
on 2026-11-30. Its `search` schema has `keyword`, an array of strings, as
the free-text field; it refuses `query` for articles ("unknown article
search field: query"). A `get` answer holds `pmid`, `title`, `journal`,
`date` (`YYYY-MM-DD`), `authors` (names) and `abstract_text`. A missing
PMID gives `isError` with "Error: article '<pmid>' not found." The shape
of a successful search, asked as `keyword`, `source: pubmed` and `sort:
relevance`, holds rows under `results` with `pmid`, `title`, `journal`,
`date`, `source` and `is_retracted`, and no authors. The schema limits
`limit` to 25 and a keyword to 256 characters: a search asks for at most
25, and a longer query is cut at a word within 256 characters.
"""

import json
import os
import re
from collections.abc import Mapping

from utux.errors import (
    LiteratureInvalidResponseError,
    LiteratureNotFoundError,
    LiteratureRateLimitError,
    LiteratureUnavailableError,
    ToolOutputTooLargeError,
    ToolProviderError,
)
from utux.interfaces.literature_source import (
    FetchedSource,
    RetractionStatus,
    WorkMetadata,
    check_search,
)
from utux.interfaces.tool_provider import JsonValue, ToolProvider
from utux.schemas.claim_ledger import CheckedText
from utux.schemas.source_record import Author, SourceVersion

NAME = "pubmed"
SEARCH_TOOL = "search"
GET_TOOL = "get"
ENTITY = "article"
"""Unconfirmed: the tools and their entity, from BioMCP's MCP reference."""

QUERY_FIELD = "keyword"
"""The recorded schema's free-text field of `search`, an array of strings."""

SEARCH_OPTIONS: dict[str, JsonValue] = {"source": "pubmed", "sort": "relevance"}
"""PubMed only, by relevance: BioMCP then leaves out retracted articles and
keeps Semantic Scholar off (maintainer's recordings, 2026-11-30)."""

MAX_LIMIT = 25
MAX_KEYWORD_CHARACTERS = 256
"""The recorded schema's limits: `limit` from 1 to 25, a keyword of 1 to 256 characters."""

ROWS = "results"
"""Where a recorded search answer holds its rows."""

PMID, TITLE, JOURNAL, DATE, AUTHORS, ABSTRACT = (
    "pmid",
    "title",
    "journal",
    "date",
    "authors",
    "abstract_text",
)
"""The keys read from a recorded `get` answer; search rows have the same, without authors."""

RETRACTED = "is_retracted"

SCRUBBED_VARIABLES = ("NCBI_API_KEY", "S2_API_KEY")
"""The credentials BioMCP's manifest passes to it; their values are never quoted."""

ERROR_CHARACTERS = 200

_PMID = re.compile(r"^pmid:([0-9]+)$")
_YEAR = re.compile(r"^([12][0-9]{3})")
_RATE_LIMIT = re.compile(r"rate.?limit|too many requests|\b429\b", re.IGNORECASE)
_NOT_FOUND = re.compile(r"not found|no article|\b404\b", re.IGNORECASE)


class PubMedSource:
    """PubMed works by PMID, through BioMCP's article tools."""

    def __init__(self, tools: ToolProvider) -> None:
        self._tools = tools

    @property
    def name(self) -> str:
        """`pubmed`."""
        return NAME

    @property
    def is_external(self) -> bool:
        """True: BioMCP reaches NCBI, PubTator3 and Europe PMC."""
        return True

    def _answer(self, tool: str, arguments: Mapping[str, JsonValue]) -> object:
        try:
            result = self._tools.call(tool, arguments)
        except ToolOutputTooLargeError as error:
            raise LiteratureInvalidResponseError(f"{NAME}: {error}") from None
        except ToolProviderError as error:
            raise LiteratureUnavailableError(f"{NAME}: {error}") from None
        if result.is_error:
            text = _scrub(result.text)[:ERROR_CHARACTERS]
            quoted = " ".join(text.split())
            if _RATE_LIMIT.search(text):
                raise LiteratureRateLimitError(f"{NAME}: BioMCP reported a rate limit: {quoted}")
            if _NOT_FOUND.search(text):
                raise LiteratureNotFoundError(f"{NAME}: BioMCP found no such article: {quoted}")
            raise LiteratureUnavailableError(f"{NAME}: BioMCP reported a failure: {quoted}")
        try:
            return json.loads(result.text)
        except ValueError:
            raise LiteratureInvalidResponseError(f"{NAME}: BioMCP's answer is not JSON") from None

    def search(self, query: str, limit: int) -> tuple[WorkMetadata, ...]:
        """Articles BioMCP finds for a query, at most `limit`."""
        check_search(query, limit)
        answer = self._answer(
            SEARCH_TOOL,
            {
                "entity": ENTITY,
                QUERY_FIELD: [_keyword(query)],
                **SEARCH_OPTIONS,
                "limit": min(limit, MAX_LIMIT),
                "json": True,
            },
        )
        rows = answer.get(ROWS) if isinstance(answer, dict) else None
        if not isinstance(rows, list):
            raise LiteratureInvalidResponseError(f"{NAME}: BioMCP's search answer has no rows")
        works = []
        for row in rows[:limit]:
            if not isinstance(row, dict):
                raise LiteratureInvalidResponseError(f"{NAME}: a search row is not an object")
            if row.get(RETRACTED) is True:
                continue
            works.append(_metadata(row, None))
        return tuple(works)

    def _article(self, identifier: str) -> tuple[WorkMetadata, Mapping[str, object]]:
        match = _PMID.match(identifier)
        if match is None:
            raise LiteratureNotFoundError(
                f"{NAME} resolves only pmid identifiers of digits, not {identifier}"
            )
        answer = self._answer(GET_TOOL, {"entity": ENTITY, "id": match.group(1), "json": True})
        if not isinstance(answer, dict):
            raise LiteratureInvalidResponseError(f"{NAME}: BioMCP's article is not an object")
        return _metadata(answer, identifier), answer

    def resolve(self, identifier: str) -> WorkMetadata:
        """The metadata of an article by its PMID."""
        return self._article(identifier)[0]

    def fetch(self, identifier: str) -> FetchedSource:
        """An article's metadata and its abstract as the text."""
        metadata, answer = self._article(identifier)
        text = _text(answer.get(ABSTRACT))
        return FetchedSource(
            metadata=metadata,
            text=text,
            checked_text=None if text is None else CheckedText.ABSTRACT,
            source_version=SourceVersion.INDEX_ABSTRACT,
            licence=None,
            extraction_method=None if text is None else "biomcp_article",
        )


def _keyword(query: str) -> str:
    """The query as one keyword, cut at a word within the schema's 256 characters."""
    text = " ".join(query.split())
    if len(text) <= MAX_KEYWORD_CHARACTERS:
        return text
    head = text[: MAX_KEYWORD_CHARACTERS + 1]
    # A word longer than the limit is cut inside the word.
    return head.rsplit(" ", 1)[0] if " " in head else text[:MAX_KEYWORD_CHARACTERS]


def _scrub(text: str) -> str:
    """BioMCP's text without the values of the credentials it is given."""
    for name in SCRUBBED_VARIABLES:
        value = os.environ.get(name, "").strip()
        if value:
            text = text.replace(value, "[redacted]")
    return text


def _text(value: object) -> str | None:
    return " ".join(value.split()) if isinstance(value, str) and value.strip() else None


def _retraction(value: object) -> RetractionStatus:
    if value is True:
        return RetractionStatus.RETRACTED
    return RetractionStatus.NOT_RETRACTED if value is False else RetractionStatus.NOT_KNOWN


def _metadata(row: Mapping[str, object], asked: str | None) -> WorkMetadata:
    pmid = row.get(PMID)
    if not isinstance(pmid, str | int) or not str(pmid).isdigit():
        raise LiteratureInvalidResponseError(f"{NAME}: an article without a PMID")
    identifier = f"pmid:{pmid}"
    if asked is not None and identifier != asked:
        raise LiteratureInvalidResponseError(f"{NAME}: BioMCP answered another article")
    date = row.get(DATE)
    year = _YEAR.match(date) if isinstance(date, str) else None
    names = row.get(AUTHORS)
    authors = tuple(
        Author(display_name=" ".join(name.split()))
        for name in (names if isinstance(names, list) else [])
        if isinstance(name, str) and name.strip()
    )
    return WorkMetadata(
        identifier=identifier,
        title=_text(row.get(TITLE)),
        authors=authors,
        year=int(year.group(1)) if year else None,
        venue=_text(row.get(JOURNAL)),
        url=f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
        retraction=_retraction(row.get(RETRACTED)),
    )
