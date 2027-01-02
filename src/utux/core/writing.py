"""What the writer role is given and what the report says of a manuscript (M3-12).

The writer gets claims, limits and figures, each with its id, and nothing else:
no file of the project, no claim that may not be used and not why (ADR-0023).
It answers with an order of those ids and with linking text.
"""

import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass

from utux.core.manuscript import Assembly, ManuscriptDraft
from utux.core.manuscript_check import FinishedCheck
from utux.interfaces.writer import RECORD_MARK, CitedWork, Figure, claim_sentence, works_of
from utux.schemas.claim_ledger import ClaimLedgerEntry, ClaimType
from utux.schemas.claim_limits import ClaimLimits
from utux.schemas.result_record import ResultRecord

MANUSCRIPT_HEADING = "## The manuscript"
_SECTION = re.compile(rf"\n{MANUSCRIPT_HEADING}\n.*", re.DOTALL)
NO_LINKING = "Linking text is not used in this manuscript: give ids only."


@dataclass(frozen=True)
class Given:
    """What the writer may place: the usable claims, the limits and the figures."""

    claims: tuple[ClaimLedgerEntry, ...]
    limits: ClaimLimits
    figures: tuple[Figure, ...]

    @property
    def ids(self) -> frozenset[str]:
        """Every id that a draft may name."""
        limits = (limit.id for limit in self.limits.limits)
        return frozenset([c.id for c in self.claims] + [*limits] + [f.id for f in self.figures])


def _listed(items: Sequence[tuple[str, str]]) -> str:
    return "\n".join(f"- {name}: {' '.join(text.split())}" for name, text in items) or "None."


def writer_request(given: Given, works: Sequence[CitedWork], *, linking: bool) -> str:
    """The writer's input: every sentence as the manuscript will hold it."""
    literature: list[tuple[str, str]] = []
    results: list[tuple[str, str]] = []
    for claim in given.claims:
        own = claim.type is not ClaimType.LITERATURE
        sentence = claim_sentence(claim, () if own else works_of(claim, works))
        text = RECORD_MARK.sub("", sentence) + "."
        (results if own else literature).append((claim.id, text))
    parts = [
        "## Claims from the literature\n\n" + _listed(literature),
        "## Claims about our results\n\n" + _listed(results),
        "## Limits\n\n" + _listed([(limit.id, limit.text) for limit in given.limits.limits]),
        "## Figures\n\n" + _listed([(f.id, f.caption) for f in given.figures]),
    ]
    return "\n\n".join(parts if linking else [*parts, NO_LINKING])


def unknown_ids(draft: ManuscriptDraft, given: Given) -> list[str]:
    """The ids of a draft that the writer was not given, each once."""
    named = (
        block.claim or block.limit or block.figure
        for section in draft.sections
        for paragraph in section.paragraphs
        for block in paragraph
    )
    return [name for name in dict.fromkeys(named) if name is not None and name not in given.ids]


def linking_names(records: Sequence[ResultRecord]) -> tuple[str, ...]:
    """The names that no linking text may hold: models, datasets and measures."""
    found = (name for r in records for name in (r.model, r.dataset, r.metric) if name)
    return tuple(dict.fromkeys(found))


def _count(number: int, thing: str) -> str:
    return f"{number} {thing}{'' if number == 1 else 's'}"


def _report_lines(path: str, found: Assembly, check: FinishedCheck) -> Iterator[str]:
    if check.problems:
        yield f"**Blocked.** `{path}` was not written, because the finished text failed a check:"
        yield ""
        yield from (f"- {' '.join(problem.split())}" for problem in check.problems)
    else:
        yield f"The finished text of `{path}` was read again and passed the four checks."
        yield ""
        yield f"- Citation existence: {_count(check.works, 'cited work')}, each found in this run."
        yield (
            f"- Citation support: {_count(check.sentences, 'sentence')} with a claim id, each "
            "the ledger's text with its own sources. The verdicts are those of the claims above; "
            "no model read the sentences again."
        )
        yield f"- Numbers: {_count(check.numbers, 'number')} compared with the result records."
        yield "- Consistency: each result record has one value in the whole text."
    if found.refused:
        yield ""
        yield "Left out of the writer's draft:"
        yield ""
        for r in found.refused:
            yield " ".join(f"- {r.section}, {r.item}: {r.reason.value} ({r.detail})".split())


def with_manuscript(report: str, path: str, found: Assembly, check: FinishedCheck) -> str:
    """`verification.md` with what was checked of the manuscript at its end.

    The section of an earlier attempt is replaced.
    """
    lines = "\n".join(_report_lines(path, found, check))
    return f"{_SECTION.sub('', report).rstrip()}\n\n{MANUSCRIPT_HEADING}\n\n{lines}\n"


def failed_references(
    entries: Mapping[str, str], outcomes: Mapping[str, bool], stored: frozenset[str]
) -> frozenset[str]:
    """The source ids that may not be cited: not found in this run, or not stored.

    `entries` maps each key to its source id, and `outcomes` each key that this
    run checked to whether the work exists as cited.
    """
    return frozenset(
        source
        for key, source in entries.items()
        if not outcomes.get(key, False) or source not in stored
    )
