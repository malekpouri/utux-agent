"""Synthetic works, sources and answers for stage 2, shared by the tests that run it.

`WITH_STAGE_2` holds the answers of a review that finds no close match. Every
work, abstract and author here is synthetic.
"""

import json
from collections.abc import Sequence

from workflow_scripts import Raw

from utux.interfaces.literature_source import FetchedSource, WorkMetadata
from utux.schemas.claim_ledger import CheckedText
from utux.schemas.source_record import Author, SourceVersion
from utux.sources.scripted import ScriptedLiteratureSource

QUERY = Raw("query_writer", json.dumps({"queries": ["line fits"]}))


def work(number: int, *, text: bool = True, title: str | None = None) -> FetchedSource:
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


def judge(count: int = 6, *, first: int = 1, shares: str = "", data: str = "not_stated") -> Raw:
    """The judge's answer for a batch; its first work shares what `shares` names."""
    judged = []
    for number in range(first, first + count):
        close = number == first
        quote = {"passage": f"W{number}.1", "quote": "asks if a line fits a table"}
        method = {"passage": f"W{number}.2", "quote": "uses the least squares method"}
        stated = {"passage": f"W{number}.3", "quote": "one synthetic table"}
        judged.append(
            {
                "id": f"W{number}",
                "question": quote if close and "q" in shares else None,
                "approach": method if close and "a" in shares else None,
                "data": data if close else "not_stated",
                "data_quote": stated if close and data != "not_stated" else None,
            }
        )
    return Raw("literature_judge", json.dumps({"works": judged}))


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
