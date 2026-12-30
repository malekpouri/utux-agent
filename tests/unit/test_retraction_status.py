"""What each source says of a work's retraction, and how long an answer is kept.

The rules follow the services' documentation, read on 2026-12-29 (ADR-0017).
Every work and answer here is synthetic.
"""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from utux.errors import (
    LiteratureInvalidResponseError,
    LiteratureNotFoundError,
    LiteratureUnavailableError,
)
from utux.events.log import EventLog
from utux.interfaces.literature_source import RetractionStatus, WorkMetadata
from utux.schemas.project_config import DataPolicy
from utux.schemas.source_record import Concern
from utux.sources.arxiv import ArxivSource
from utux.sources.cache import ContentCache
from utux.sources.calls import LoggedLiteratureSource
from utux.sources.crossref import CrossrefSource
from utux.sources.http import HttpResponse, RecordedTransport
from utux.sources.openalex import OpenAlexSource
from utux.sources.pubmed import _metadata as pubmed_metadata

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "literature"
KNOWN = "doi:10.0000/synthetic-known"
RETRACTED = RetractionStatus.RETRACTED
NOTICE = RetractionStatus.RETRACTION_NOTICE
NOT_RETRACTED = RetractionStatus.NOT_RETRACTED
NOT_KNOWN = RetractionStatus.NOT_KNOWN


def _openalex(**fields: Any) -> RetractionStatus:
    document = json.loads((FIXTURES / "openalex" / "work_known.json").read_text("utf-8")) | fields
    url = "https://api.openalex.org/works/https://doi.org/10.0000/synthetic-known"
    transport = RecordedTransport({url: [HttpResponse(200, json.dumps(document).encode())]})
    return OpenAlexSource(transport, environ={}, sleep=lambda s: None).resolve(KNOWN).retraction


@pytest.mark.parametrize(
    ("fields", "status"),
    [
        ({"is_retracted": True, "is_pulled": True, "type": "article"}, RETRACTED),
        # A withdrawal or a removal is "pulled" and not "retracted" in OpenAlex.
        ({"is_retracted": False, "is_pulled": True, "type": "preprint"}, RETRACTED),
        ({"is_retracted": False, "is_pulled": False, "type": "article"}, NOT_RETRACTED),
        ({"is_retracted": False, "type": "article"}, NOT_RETRACTED),
        # The notice is a work of its own type; it is not itself retracted.
        ({"is_retracted": False, "type": "retraction"}, NOTICE),
        ({"is_retracted": True, "type": "retraction"}, NOTICE),
        ({}, NOT_KNOWN),
        ({"is_retracted": None}, NOT_KNOWN),
        ({"is_retracted": "false"}, NOT_KNOWN),
    ],
)
def test_openalex(fields: dict[str, Any], status: RetractionStatus) -> None:
    assert _openalex(**fields) is status


def _update(kind: str, doi: str = "10.0000/synthetic-other") -> dict[str, str]:
    return {"type": kind, "DOI": doi, "source": "retraction-watch", "label": "Synthetic"}


def _crossref(**fields: Any) -> RetractionStatus:
    return _crossref_work(**fields).retraction


def _crossref_work(**fields: Any) -> WorkMetadata:
    document = json.loads((FIXTURES / "crossref" / "work_known.json").read_text("utf-8"))
    document["message"] |= fields
    url = "https://api.crossref.org/works/10.0000/synthetic-known"
    transport = RecordedTransport({url: [HttpResponse(200, json.dumps(document).encode())]})
    return CrossrefSource(transport, sleep=lambda s: None).resolve(KNOWN)


@pytest.mark.parametrize("kind", ["retraction", "withdrawal", "removal"])
def test_crossref_names_the_retracted_work_and_its_notice(kind: str) -> None:
    assert _crossref(**{"updated-by": [_update("correction"), _update(kind)]}) is RETRACTED
    assert _crossref(**{"update-to": [_update(kind)]}) is NOTICE


@pytest.mark.parametrize(
    ("fields", "status"),
    [
        ({}, NOT_RETRACTED),
        ({"updated-by": [_update("correction")]}, NOT_RETRACTED),
        ({"updated-by": [_update("expression_of_concern")]}, NOT_RETRACTED),
        ({"updated-by": [_update("partial_retraction")]}, NOT_RETRACTED),
        ({"update-to": [_update("erratum")]}, NOT_RETRACTED),
        # A publisher may retract a work under the work's own DOI.
        ({"update-to": [_update("retraction", "10.0000/SYNTHETIC-known")]}, RETRACTED),
        # A notice that was itself retracted.
        (
            {"update-to": [_update("retraction")], "updated-by": [_update("retraction")]},
            RETRACTED,
        ),
        ({"updated-by": "synthetic"}, NOT_KNOWN),
        ({"updated-by": ["synthetic"]}, NOT_KNOWN),
    ],
)
def test_crossref_without_a_retraction(fields: dict[str, Any], status: RetractionStatus) -> None:
    assert _crossref(**fields) is status


def test_crossref_names_concerns_and_partial_retractions() -> None:
    updates = [
        _update("partial_retraction"),
        _update("expression_of_concern"),
        _update("expression_of_concern"),
        _update("correction"),
    ]
    work = _crossref_work(**{"updated-by": updates})
    assert work.concerns == (Concern.EXPRESSION_OF_CONCERN, Concern.PARTIAL_RETRACTION)
    assert work.retraction is NOT_RETRACTED
    # The text of the concern itself is under no concern.
    assert _crossref_work(**{"update-to": updates}).concerns == ()
    assert _crossref_work(**{"updated-by": "synthetic"}).concerns == ()


def test_arxiv_is_never_not_retracted() -> None:
    body = (FIXTURES / "arxiv" / "entry_known.xml").read_bytes()
    transport = RecordedTransport({}, default=HttpResponse(200, body))
    source = ArxivSource(transport, sleep=lambda s: None)
    assert source.resolve("arxiv:0000.00001").retraction is NOT_KNOWN


@pytest.mark.parametrize(
    ("value", "status"), [(True, RETRACTED), (False, NOT_RETRACTED), (None, NOT_KNOWN)]
)
def test_pubmed(value: bool | None, status: RetractionStatus) -> None:
    row = {"pmid": "1", "title": "Synthetic", "is_retracted": value}
    assert pubmed_metadata(row, None).retraction is status


# How long an answer is kept -----------------------------------------------------------------


class _Source:
    """A synthetic source whose answer can change between calls."""

    name = "crossref"
    is_external = True

    def __init__(self) -> None:
        self.answer: WorkMetadata | Exception = WorkMetadata(
            identifier=KNOWN, title="Synthetic", retraction=NOT_RETRACTED
        )
        self.calls = 0

    def resolve(self, identifier: str) -> WorkMetadata:
        self.calls += 1
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


class _Days:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 29, 9, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def kept(tmp_path: Path) -> tuple[_Source, _Days, LoggedLiteratureSource]:
    source, days = _Source(), _Days()
    logged = LoggedLiteratureSource(
        EventLog(tmp_path / "events.jsonl"),
        source,  # type: ignore[arg-type]
        ContentCache(tmp_path / "cache"),
        policy=DataPolicy.EXTERNAL_ALLOWED,
        clock=days,
    )
    return source, days, logged


Kept = tuple[_Source, _Days, LoggedLiteratureSource]


def test_a_later_retraction_is_seen_the_next_day(kept: Kept) -> None:
    source, days, logged = kept
    assert logged.resolve(KNOWN).retraction is NOT_RETRACTED
    source.answer = WorkMetadata(identifier=KNOWN, title="Synthetic", retraction=RETRACTED)
    # The same day the kept answer is used; the next day the source is asked.
    assert logged.resolve(KNOWN).retraction is NOT_RETRACTED
    assert source.calls == 1
    days.now += timedelta(days=1)
    assert logged.resolve(KNOWN).retraction is RETRACTED
    assert source.calls == 2


def test_in_an_outage_an_older_answer_shows_existence_but_no_retraction_status(
    kept: Kept, tmp_path: Path
) -> None:
    source, days, logged = kept
    logged.resolve(KNOWN)
    days.now += timedelta(days=1)
    source.answer = LiteratureUnavailableError("synthetic outage")
    work = logged.resolve(KNOWN)
    assert (work.title, work.retraction) == ("Synthetic", NOT_KNOWN)
    # The outage is in the log, and so is the answer from the cache.
    events = [(e.status_reason, e.data["cache_hit"]) for e in EventLog(tmp_path / "events.jsonl")]
    assert events == [(None, False), ("literature_unavailable", False), (None, True)]
    # The source is asked again as soon as it answers.
    source.answer = WorkMetadata(identifier=KNOWN, title="Synthetic", retraction=RETRACTED)
    assert logged.resolve(KNOWN).retraction is RETRACTED


def test_an_older_answer_known_to_be_retracted_stays_so_in_an_outage(kept: Kept) -> None:
    source, days, logged = kept
    source.answer = WorkMetadata(identifier=KNOWN, title="Synthetic", retraction=RETRACTED)
    logged.resolve(KNOWN)
    days.now += timedelta(days=1)
    source.answer = LiteratureUnavailableError("synthetic outage")
    assert logged.resolve(KNOWN).retraction is RETRACTED


@pytest.mark.parametrize("error", [LiteratureNotFoundError, LiteratureInvalidResponseError])
def test_an_older_answer_replaces_no_other_failure(kept: Kept, error: type[Exception]) -> None:
    source, days, logged = kept
    logged.resolve(KNOWN)
    days.now += timedelta(days=1)
    source.answer = error("synthetic")
    with pytest.raises(error):
        logged.resolve(KNOWN)
