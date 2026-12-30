"""Synthetic works, sources and answers for stage 2, shared by the tests that run it.

`WITH_STAGE_2` holds the answers of a review that finds no close match. Every
work, abstract and author here is synthetic.
"""

import json
from collections.abc import Sequence

from workflow_scripts import Raw

from utux.interfaces.literature_source import Concern, FetchedSource, RetractionStatus, WorkMetadata
from utux.schemas.claim_ledger import CheckedText
from utux.schemas.source_record import Author, SourceVersion
from utux.sources.scripted import ScriptedLiteratureSource

QUERY = Raw("query_writer", json.dumps({"queries": ["line fits"]}))


def work(
    number: int,
    *,
    text: bool = True,
    title: str | None = None,
    retraction: RetractionStatus = RetractionStatus.NOT_RETRACTED,
    concerns: tuple[Concern, ...] = (),
) -> FetchedSource:
    abstract = (
        f"Synthetic work {number} asks if a line fits a table. "
        "It uses the least squares method. The data is one synthetic table."
    )
    return FetchedSource(
        metadata=WorkMetadata(
            identifier=f"doi:10.0000/w{number}",
            title=title or f"A line fits table number {number}",
            authors=(Author(display_name="Ann Example"),),
            year=2020,
            retraction=retraction,
            concerns=concerns,
        ),
        text=abstract if text else None,
        checked_text=CheckedText.ABSTRACT if text else None,
        source_version=SourceVersion.INDEX_ABSTRACT,
        licence=None,
        extraction_method="synthetic_catalog" if text else None,
    )


WORKS = tuple(work(n) for n in range(1, 7))


def scripted_sources(
    works: Sequence[FetchedSource] = WORKS,
    crossref: Sequence[FetchedSource] | None = None,
    **changed: ScriptedLiteratureSource,
) -> dict[str, ScriptedLiteratureSource]:
    return {
        "openalex": ScriptedLiteratureSource(works, name="openalex"),
        "arxiv": ScriptedLiteratureSource((), name="arxiv"),
        "crossref": ScriptedLiteratureSource(
            works if crossref is None else crossref, name="crossref"
        ),
    } | changed


def judge(
    count: int = 6,
    *,
    first: int = 1,
    shares: str = "",
    data: str = "not_stated",
    titles: Sequence[str] = (),
) -> Raw:
    """The judge's answer for a batch.

    Its first work shares what `shares` names: q and a for the question and
    the approach, Q and A for ones the abstract does not state. `titles` are
    the unread works it marks.
    """

    def part(letter: str) -> str:
        return "same" if letter in shares else "not_stated"

    judged = []
    for number in range(first, first + count):
        close = number == first
        quote = {"passage": f"W{number}.1", "quote": "asks if a line fits a table"}
        method = {"passage": f"W{number}.2", "quote": "uses the least squares method"}
        stated = {"passage": f"W{number}.3", "quote": "one synthetic table"}
        judged.append(
            {
                "id": f"W{number}",
                "question": part("q") if close and "q" in shares.lower() else "different",
                "question_quote": quote if close and "q" in shares else None,
                "approach": part("a") if close and "a" in shares.lower() else "different",
                "approach_quote": method if close and "a" in shares else None,
                "data": data if close else "not_stated",
                "data_quote": stated if close and data != "not_stated" else None,
            }
        )
    return Raw("literature_judge", json.dumps({"works": judged, "titles": list(titles)}))


def review(passage: str = "W1.2", text: str = "Least squares is one way to fit a line.") -> Raw:
    return Raw(
        "literature_review",
        json.dumps(
            {
                "statements": [{"text": text, "passages": [passage]}],
                "gaps": [{"topic": "Tables", "passages": [passage], "open": "Larger tables."}],
            }
        ),
    )


CLEAR = (QUERY, judge(), review())
