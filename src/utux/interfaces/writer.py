"""The `Writer` interface: the source of a manuscript from checked parts (ADR-0023).

`Writer` is internal in v1 (ADR-0004), with the same typed contract and
conformance suite as the public interfaces. A writer only sets what it is
given: it words nothing, and it calls no model and no tool. What may enter
the manuscript is decided before, in `utux.core.manuscript`; every writer
refuses what may not enter at all (`check_manuscript`).

A factual sentence is the ledger's text word for word. Only its first letter,
its full stop and, for a literature claim, a fixed attribution and the
citation are added (maintainer, 2027-01-01). Claim and record ids are marks
in the source, which a reader of the manuscript does not see.
"""

import re
from collections.abc import Sequence
from typing import Annotated, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from utux.errors import WriterInputError
from utux.schemas.claim_ledger import (
    ClaimLedgerEntry,
    ClaimStatus,
    ClaimType,
    Reason,
    SourceEvidence,
    SourceLabel,
    UncheckedSourceEvidence,
)
from utux.schemas.common import ClaimId, NonEmptyText, RelativePath, ResultId

RECORD_MARK = re.compile(r" ?\[(R[0-9]{3,})\]")
"""A result record's mark after its number, in the text of a claim."""
DISABLED_LEAD = "Verification disabled."
DISABLED_NOTICE = (
    f"{DISABLED_LEAD} The statements from the literature in this document were not checked "
    "against their sources. Only the existence of the references and the numbers from our own "
    "results were checked."
)
"""What stands under the title when verification is off (maintainer, 2027-01-01)."""
NOT_CHECKED_MARK = "(not checked)"
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u2028\u2029]")
# Words whose capital at the start of a claim is only that of a sentence.
_LOWERED = frozenset(
    [
        "a",
        "an",
        "the",
        "this",
        "these",
        "in",
        "on",
        "at",
        "for",
        "with",
        "without",
        "when",
        "while",
        "among",
        "between",
        "both",
        "all",
        "each",
        "some",
        "most",
        "many",
        "no",
        "using",
        "under",
        "after",
        "before",
        "across",
    ]
)


class _Value(BaseModel):
    """Base of the contract's types: no unknown fields, immutable."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class CitedWork(_Value):
    """A work of the bibliography that passed the existence check.

    Attributes:
        key: Its key in `references.bib`.
        source_id: Its identifier, as in the evidence of a claim.
        authors: The family names, in order.
        more_authors: Whether the bibliography says that there are others.
    """

    key: Annotated[str, Field(pattern=r"^[A-Za-z0-9_][A-Za-z0-9_:.+/-]*$", strict=True)]
    source_id: NonEmptyText
    authors: Annotated[tuple[NonEmptyText, ...], Field(min_length=1)]
    more_authors: bool = False
    year: Annotated[int, Field(ge=1000, le=2999, strict=True)]
    title: NonEmptyText
    venue: NonEmptyText | None = None
    url: Annotated[str, Field(pattern=r"^https?://[^\s/]+\S*$", strict=True)] | None = None


class Figure(_Value):
    """A figure file of the project, with the caption that code wrote."""

    id: Annotated[str, Field(pattern=r"^F[0-9]+$", strict=True)]
    path: RelativePath
    caption: NonEmptyText


class ClaimBlock(_Value):
    """A claim of the ledger, as one sentence."""

    kind: Literal["claim"] = "claim"
    claim_id: ClaimId


class CodeText(_Value):
    """Text that code wrote or took word for word from `source`, such as a limit."""

    kind: Literal["code"] = "code"
    text: NonEmptyText
    source: NonEmptyText


class Quotation(_Value):
    """A text of the project, word for word and line for line, set apart as a quotation."""

    kind: Literal["quotation"] = "quotation"
    text: NonEmptyText
    source: NonEmptyText


class LinkingText(_Value):
    """A model's text that states nothing. It holds no digit and no citation."""

    kind: Literal["linking"] = "linking"
    text: NonEmptyText


class FigureBlock(_Value):
    """The place of a figure."""

    kind: Literal["figure"] = "figure"
    figure_id: str


class TableRow(_Value):
    """One result record, as the cells of a row."""

    record_id: ResultId
    cells: Annotated[tuple[str, ...], Field(min_length=1)]


class ResultsTable(_Value):
    """A table of result records, written by code."""

    kind: Literal["table"] = "table"
    caption: NonEmptyText
    header: Annotated[tuple[NonEmptyText, ...], Field(min_length=1)]
    rows: Annotated[tuple[TableRow, ...], Field(min_length=1)]


Block = Annotated[
    ClaimBlock | CodeText | Quotation | LinkingText | FigureBlock | ResultsTable,
    Field(discriminator="kind"),
]


class Section(_Value):
    """A heading, which code chose, and its paragraphs."""

    heading: NonEmptyText
    paragraphs: tuple[tuple[Block, ...], ...]


class Sections(_Value):
    """The title, a notice that stands under it, and the sections, in order.

    The only notice is `DISABLED_NOTICE`. Without it no unverified claim may
    be written.
    """

    title: NonEmptyText
    notice: NonEmptyText | None = None
    sections: tuple[Section, ...]


class SourceFile(_Value):
    """One source file of a manuscript, with a path relative to the manuscript's directory."""

    path: RelativePath
    text: str


class FactualSentence(_Value):
    """A sentence of the manuscript that states a claim.

    Attributes:
        claim_id: The claim.
        text: The sentence, with the marks of its result records and without
            the format's own markup.
        file: The source file it is in.
    """

    claim_id: ClaimId
    text: NonEmptyText
    file: RelativePath


class RenderedManuscript(_Value):
    """What a writer gives back.

    Attributes:
        files: The source files; the first is the manuscript.
        sentences: Each factual sentence with its claim, in order.
        references: The keys of the works cited, in order of their first citation.
    """

    files: Annotated[tuple[SourceFile, ...], Field(min_length=1)]
    sentences: tuple[FactualSentence, ...]
    references: tuple[str, ...]


def _joined(names: Sequence[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def attribution(works: Sequence[CitedWork]) -> str:
    """Who reported a claim, such as `Doe et al. (2020) and Poe (2021)`."""
    named = []
    for work in works:
        many = work.more_authors or len(work.authors) > 2
        names = f"{work.authors[0]} et al." if many else _joined(work.authors)
        named.append(f"{names} ({work.year})")
    return _joined(named)


def is_unchecked_sentence(claim: ClaimLedgerEntry) -> bool:
    """Whether the claim is a cited sentence that verification, switched off, did not check."""
    return (
        claim.type is ClaimType.LITERATURE
        and claim.status is ClaimStatus.UNVERIFIED
        and claim.reasons == (Reason.VERIFICATION_DISABLED,)
    )


def supporting_sources(claim: ClaimLedgerEntry) -> tuple[str, ...]:
    """The sources that a literature claim is cited with.

    A source that does not support the claim is not cited for it (RFC-001,
    section 5). When a person verified a claim that no source was found to
    support, those that do not contradict it are cited. A sentence that was
    not checked because verification is off is cited as the review cites it.
    """
    if is_unchecked_sentence(claim):
        listed = [e.source_id for e in claim.evidence if isinstance(e, UncheckedSourceEvidence)]
        return tuple(dict.fromkeys(listed))
    sources = [e for e in claim.evidence if isinstance(e, SourceEvidence)]
    agreeing = [
        e.source_id
        for e in sources
        if e.primary_label is SourceLabel.ENTAILS
        and e.secondary_label in (None, SourceLabel.ENTAILS)
    ]
    if not agreeing and claim.human is not None:
        opposed = (SourceLabel.CONTRADICTS, SourceLabel.CONFLICTING)
        agreeing = [
            e.source_id
            for e in sources
            if e.primary_label not in opposed and e.secondary_label not in opposed
        ]
    return tuple(dict.fromkeys(agreeing))


def works_of(claim: ClaimLedgerEntry, refs: Sequence[CitedWork]) -> tuple[CitedWork, ...]:
    """The works to cite for a claim, or none when one of them is missing."""
    by_source = {work.source_id: work for work in refs}
    wanted = supporting_sources(claim)
    return tuple(by_source[s] for s in wanted) if set(wanted) <= by_source.keys() else ()


def claim_sentence(claim: ClaimLedgerEntry, works: Sequence[CitedWork]) -> str:
    """The sentence of a claim, without its full stop and citation.

    The first letter of a literature claim is lowered after the attribution
    only when its first word is a common one: a name keeps its capital. A
    sentence that was not checked says so.
    """
    text = claim.text.strip().removesuffix(".").rstrip()
    if claim.type is not ClaimType.LITERATURE:
        return text[:1].upper() + text[1:]
    if text.split(maxsplit=1)[0].lower() in _LOWERED:
        text = text[:1].lower() + text[1:]
    mark = f" {NOT_CHECKED_MARK}" if is_unchecked_sentence(claim) else ""
    return f"{attribution(works)} reported that {text}{mark}"


def _claim_problem(
    claim: ClaimLedgerEntry | None, refs: Sequence[CitedWork], notice: str | None
) -> str | None:
    if claim is None:
        return "it is not among the claims given"
    allowed = notice == DISABLED_NOTICE and is_unchecked_sentence(claim)
    if claim.status is not ClaimStatus.VERIFIED and not allowed:
        return f"its status is {claim.status.value}, not verified"
    if claim.type is ClaimType.LITERATURE:
        return None if works_of(claim, refs) else "no work of the bibliography supports it"
    marks = RECORD_MARK.findall(claim.text)
    if claim.relation is None or set(marks) != set(claim.relation.records):
        return "it is not a sentence that code wrote from result records"
    return None


def check_manuscript(
    claims: Sequence[ClaimLedgerEntry],
    sections: Sections,
    figures: Sequence[Figure],
    refs: Sequence[CitedWork],
) -> None:
    """Refuse a manuscript that no writer may write, as every writer must.

    Raises:
        WriterInputError: A claim is not verified (one that verification,
            switched off, did not check needs `DISABLED_NOTICE`), not given, without its
            work or not from its records; a figure is unknown; linking text
            holds a digit or a citation; or a text holds a control character.
    """
    by_id = {claim.id: claim for claim in claims}
    known = {figure.id for figure in figures}
    texts = [sections.title, sections.notice or "", *(s.heading for s in sections.sections)]
    texts += [figure.caption for figure in figures]
    for work in refs:
        texts += [*work.authors, work.title, work.venue or "", work.url or ""]
    for section in sections.sections:
        for block in (b for paragraph in section.paragraphs for b in paragraph):
            if isinstance(block, ClaimBlock):
                problem = _claim_problem(by_id.get(block.claim_id), refs, sections.notice)
                if problem is not None:
                    raise WriterInputError(f"{block.claim_id} may not be written: {problem}")
                texts.append(by_id[block.claim_id].text)
            elif isinstance(block, FigureBlock):
                if block.figure_id not in known:
                    raise WriterInputError(f"the figure {block.figure_id} is not given")
            elif isinstance(block, ResultsTable):
                texts += [block.caption, *block.header, *(c for r in block.rows for c in r.cells)]
                if any(len(row.cells) != len(block.header) for row in block.rows):
                    raise WriterInputError("a row of the table does not fit its header")
            else:
                texts.append(block.text)
                if isinstance(block, LinkingText) and re.search(r"[\d@\[\]]", block.text):
                    raise WriterInputError(
                        f"linking text holds a number or a citation: {block.text!r}"
                    )
    for text in texts:
        if _CONTROL.search(text):
            raise WriterInputError(f"a text holds a control character: {text!r}")


@runtime_checkable
class Writer(Protocol):
    """Writes the source of a manuscript."""

    def render(
        self,
        claims: Sequence[ClaimLedgerEntry],
        sections: Sections,
        figures: Sequence[Figure],
        refs: Sequence[CitedWork],
    ) -> RenderedManuscript:
        """The source files, the claim of each factual sentence, and the references used.

        Args:
            claims: The ledger entries that the sections name.
            sections: The title and the sections, in order.
            figures: The figures that the sections name.
            refs: The works that may be cited; only those used are listed.

        Raises:
            WriterInputError: As `check_manuscript`; nothing is written.
        """
        ...
