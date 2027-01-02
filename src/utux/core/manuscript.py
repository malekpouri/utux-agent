"""What may enter a manuscript, decided by code (M3-11).

A model (the role `writer`, M3-12) proposes where claims, limits, figures and
linking text stand. It words no fact. This module decides each proposal and
builds the sections that a `Writer` sets:

- **Claims.** Only a `verified` claim of the ledger, by the machine or by a
  person's review, word for word. A literature claim must be clear alone and
  have its work in the bibliography. A claim about our results must be the
  sentence that code writes from the result records now.
- **Linking text.** A fixed filter refuses digits, number words, citations,
  names of models, datasets and measures, and words of comparison, of finding
  and of own work. What passes goes to S1, and a text from which S1 extracts
  any claim is refused. So is one that S1 could not read.
- **Code alone writes** the table of results, every relation sentence that the
  draft left out, the Limitations, word for word from `limits.json`, and the
  Methods (`utux.core.methods`).
- **The abstract** holds only what the body holds, and no linking text. One
  that states a result holds every relation sentence and the scope.
- **With verification off** the cited sentences of the review may stand, each
  marked as not checked, under a notice, and there is no linking text.

A paper is never filled up (maintainer, 2027-01-02). A literature claim stands
once in the body, a section of linking text alone is left out, and when no
literature claim is used, Background says so in one sentence.

What is refused is left out of the sections and returned with its reason.
Nothing is changed to make it pass.
"""

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from utux.core.agents import NUMBER_WORDS
from utux.core.relations import (
    ROUNDING_NOTE,
    Related,
    rounding_note,
    shown_values,
    stated_relations,
)
from utux.errors import ClaimExtractionError, ModelProviderError, OutputLimitError
from utux.interfaces.writer import (
    DISABLED_NOTICE,
    Block,
    CitedWork,
    ClaimBlock,
    CodeText,
    Figure,
    FigureBlock,
    LinkingText,
    Quotation,
    ResultsTable,
    Section,
    Sections,
    TableRow,
    is_unchecked_sentence,
    supporting_sources,
    works_of,
)
from utux.schemas.claim_ledger import (
    CheckedText,
    ClaimLedgerEntry,
    ClaimStatus,
    ClaimType,
    SourceEvidence,
)
from utux.schemas.claim_limits import LIMITS_FILE, ClaimLimits, LimitKind
from utux.schemas.common import NonEmptyText
from utux.schemas.result_record import ResultRecord
from utux.verification.attribution import compares, norm
from utux.verification.bibtex import BibEntry
from utux.verification.claims import MAX_OUTPUT_TOKENS, ModelCaller, TextUnit, extract_claims
from utux.verification.numeric import known_metrics

METHODS = "Methods"
LIMITATIONS = "Limitations"
TABLE_CAPTION = "The result records of the execution that the results come from."


class SectionName(StrEnum):
    """The sections that a draft may fill, in the order of the manuscript."""

    ABSTRACT = "abstract"
    INTRODUCTION = "introduction"
    BACKGROUND = "background"
    RESULTS = "results"
    DISCUSSION = "discussion"
    CONCLUSIONS = "conclusions"


_HEADINGS = {
    SectionName.ABSTRACT: "Abstract",
    SectionName.INTRODUCTION: "Introduction",
    SectionName.BACKGROUND: "Background",
    SectionName.RESULTS: "Results",
    SectionName.DISCUSSION: "Discussion",
    SectionName.CONCLUSIONS: "Conclusions",
}


_BEFORE_METHODS = (SectionName.INTRODUCTION, SectionName.BACKGROUND)


class DraftBlock(BaseModel):
    """One proposal: a claim, a limit or a figure by its id, or linking text."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    claim: NonEmptyText | None = None
    limit: NonEmptyText | None = None
    figure: NonEmptyText | None = None
    text: NonEmptyText | None = None

    @model_validator(mode="after")
    def _is_one_thing(self) -> Self:
        if sum(v is not None for v in (self.claim, self.limit, self.figure, self.text)) != 1:
            raise ValueError("a block is exactly one of claim, limit, figure and text")
        return self


class DraftSection(BaseModel):
    """The paragraphs proposed for a section."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    section: SectionName
    paragraphs: list[list[DraftBlock]]


class ManuscriptDraft(BaseModel):
    """What the writer role proposes: each section at most once."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    sections: list[DraftSection] = Field(default_factory=list)

    @model_validator(mode="after")
    def _each_section_once(self) -> Self:
        names = [s.section for s in self.sections]
        if len(set(names)) != len(names):
            raise ValueError("each section is given at most once")
        return self


class Refusal(StrEnum):
    """Why a proposal was left out."""

    UNKNOWN = "unknown"
    NOT_VERIFIED = "not_verified"
    NOT_SELF_CONTAINED = "not_self_contained"
    NO_REFERENCE = "no_reference"
    NOT_FROM_RECORDS = "not_from_records"
    BEYOND_SUPPORTED_CLAIM = "beyond_supported_claim"
    NOT_LINKING_TEXT = "not_linking_text"
    STATES_A_CLAIM = "states_a_claim"
    NOT_CHECKED = "not_checked"
    NOT_IN_BODY = "not_in_body"
    REPEATED = "repeated"
    NOTHING_TO_LINK = "nothing_to_link"


@dataclass(frozen=True)
class Refused:
    """A proposal that was left out: where it stood, what it was, and why."""

    section: str
    item: str
    reason: Refusal
    detail: str


@dataclass(frozen=True)
class Assembly:
    """What a `Writer` is given, and what was refused."""

    claims: tuple[ClaimLedgerEntry, ...]
    sections: Sections
    figures: tuple[Figure, ...]
    works: tuple[CitedWork, ...]
    refused: tuple[Refused, ...]


LinkingCheck = Callable[[str], tuple[Refusal, str] | None]
"""Decides a linking text: None when it may stand."""


# The bibliography


def cited_works(
    entries: Sequence[BibEntry], citations: Mapping[str, str], failed: frozenset[str]
) -> dict[str, CitedWork]:
    """The works that may be cited, by source id.

    `citations` maps each key to its source id, and `failed` holds the source
    ids that failed the existence check. A work without an author or a year gives
    no attribution and is left out, and so are its claims.
    """
    works = {}
    for entry in entries:
        source = citations.get(entry.key)
        if source is None or source in failed:
            continue
        # A name without a letter, such as ". .", is not a name.
        names = [" ".join(f"{a.particle} {a.family}".split()) for a in entry.authors]
        more = re.search(r"\sand\s+others\s*$", entry.fields.get("author", ""), re.IGNORECASE)
        try:
            works[source] = CitedWork.model_validate(
                {
                    "key": entry.key,
                    "source_id": source,
                    "authors": tuple(n for n in names if re.search(r"[^\W\d_]", n)),
                    "more_authors": more is not None,
                    "year": entry.year,
                    "title": entry.title,
                    "venue": entry.fields.get("journal") and _venue(entry),
                    "url": _url(source),
                }
            )
        except ValidationError:
            continue
    return works


def _venue(entry: BibEntry) -> str | None:
    text = re.sub(r"[{}]", "", entry.fields["journal"]).replace("\\&", "&").strip()
    return text or None


def _url(source: str) -> str | None:
    scheme, _, identifier = source.partition(":")
    base = {
        "doi": "https://doi.org/",
        "arxiv": "https://arxiv.org/abs/",
        "pmid": "https://pubmed.ncbi.nlm.nih.gov/",
    }.get(scheme)
    return None if base is None else base + identifier


# A claim that stands alone

_POINTS_BACK = re.compile(
    r"^(?:it|its|they|their|them|this|these|those|such|he|she|his|her)\b"
    r"|\bthe (?:former|latter|above|aforementioned)\b"
    r"|\bthe (?:(?:proposed|new|novel|same|other|present|final) )?"
    r"(?:model|method|approach|algorithm|classifier|technique|system|framework)s?\b"
)
_OF_THE_WORK = re.compile(
    r"\b(?:the|this) (?:study|paper|work|article|authors?|dataset|data|sample|experiments?)\b"
)
_SIGNIFICANCE = re.compile(r"\bp[- ]?values?\b|\bp\s*[<=>\u2264]|\bsignifican\w*|\bstatistical\w*")
_COMPARED = re.compile(r"\b(?:versus|vs|compared (?:with|to)|against)\b")
_MOST_COMMON = re.compile(r"\bmost (?:common|frequent|often|widely)\w*")
_THAN_A_NUMBER = re.compile(r"\b\w+ than (?:or equal to )?[~<>]?\d[\d.,]*")
_NOT_A_SIDE = (
    r"(?!(?:the |an? |all |any )?(?:others?|rest|previous|existing|its?|their|them|this|these|"
    r"those|both|expected|before|baselines?|chance)\b)(?:that of |those of )?"
    r"(?=[^\W\d_]|\w*[^\W\d])"
)
_OTHER_SIDE = re.compile(
    r"\b(?:than|compared (?:with|to)|versus|vs\.?|over|against|superior to|inferior to|among|"
    r"match(?:es|ed)|outperform\w*|beats?|exceed\w*|surpass\w*|associated with|correlated with) "
    + _NOT_A_SIDE
)
_BOTH_SIDES = re.compile(r"\bbetween .+ and \w|\b(?:effect|impact|influence) of .+ on \w")
_EMPTY_WORDS = frozenset(
    [
        "a",
        "an",
        "the",
        "of",
        "in",
        "on",
        "for",
        "at",
        "to",
        "by",
        "with",
        "and",
        "or",
        "is",
        "are",
        "was",
        "were",
        "be",
        "been",
        "has",
        "have",
        "had",
        "do",
        "does",
        "did",
        "achieved",
        "achieves",
        "reached",
        "reaches",
        "showed",
        "shows",
        "gave",
        "gives",
        "obtained",
        "reported",
        "mean",
        "average",
        "median",
        "overall",
        "score",
        "scores",
        "performance",
        "results",
        "result",
        "difference",
        "value",
        "statistically",
        "significantly",
        "significant",
        "p",
        "there",
        "that",
    ]
)


def _names_the_first_side(text: str, end: int) -> bool:
    """Whether anything but a measure and common words stands before the comparison."""
    before = text[:end]
    for metric in known_metrics(before):
        before = before.replace(metric, " ")
    first = _COMPARISON_WORD.search(before)
    words = re.findall(r"[^\W\d_]+", before[: first.start()] if first else before)
    after = re.findall(r"[^\W\d_]+", before[first.end() :]) if first else []
    return any(w not in _EMPTY_WORDS for w in words) or (
        # "A higher recall of method A than ..." names it after the word.
        " of " in f" {' '.join(after)} " and any(w not in _EMPTY_WORDS for w in after)
    )


_COMPARISON_WORD = re.compile(
    r"\b(?:more|less|fewer|higher|lower|greater|smaller|larger|better|worse|significan\w*|"
    r"outperform\w*|beats?|exceed\w*|surpass\w*|superior|inferior)\b"
)


def self_containment_problem(text: str, works: int) -> str | None:
    """Why a literature claim cannot stand alone in a manuscript, or None.

    Args:
        text: The claim.
        works: How many works it is cited with. With one, the attribution
            says whose study, dataset or authors are meant.
    """
    plain = " ".join(text.lower().split())
    if "@" in plain:
        return "a citation is part of its wording"
    back = _POINTS_BACK.search(plain)
    if back is not None:
        return f"{back.group()!r} names nothing in the claim"
    of_work = _OF_THE_WORK.search(plain)
    if of_work is not None and works != 1:
        return f"{of_work.group()!r} is not clear when {works} works are cited"
    plain = _MOST_COMMON.sub(" ", _THAN_A_NUMBER.sub(" ", plain))
    if not (_SIGNIFICANCE.search(plain) or _COMPARED.search(plain) or compares(plain)):
        return None
    if _BOTH_SIDES.search(plain) is not None:
        return None
    other = _OTHER_SIDE.search(plain)
    if other is None or not _names_the_first_side(plain, other.start()):
        return "it compares, or states a significance, without naming both sides"
    return None


# Linking text

_STATING = re.compile(
    r"\b(?:we|our|ours|us|i|my|this (?:study|work|paper|article|manuscript)|"
    r"show\w*|find(?:s|ings?)?|found|demonstrat\w*|prov(?:e|es|ed|en)|suggest\w*|indicat\w*|"
    r"confirm\w*|reveal\w*|achiev\w*|significan\w*|improv\w*|reduc\w*|increas\w*|decreas\w*|"
    r"caus(?:e|es|ed|al|ally)|effect\w*|support\w*|evidence|conclu(?:de|des|ded)|establish\w*|"
    r"novel\w*|new|first|original\w*|unprecedented|state[- ]of[- ]the[- ]art|robust\w*|"
    r"reliabl\w*|accurate\w*|strong\w*|weak\w*|clear(?:ly)?|important\w*|effective\w*)\b"
)
_NUMBERED = re.compile(r"\d|\b(?:" + "|".join(NUMBER_WORDS) + r"|dozens?|several|per\s+cent)\b")


def linking_problem(text: str, names: Sequence[str]) -> str | None:
    """Why a text may state something, by the fixed filter, or None.

    `names` are the datasets, models and splits of the result records.
    """
    if "\n" in text or not text.isprintable():
        return "it is not one line of plain text"
    plain = norm(text)
    found = re.search(r"[@\[\]<>=%$\\]", text) or _NUMBERED.search(plain) or _STATING.search(plain)
    if found is not None:
        return f"it holds {found.group()!r}"
    if compares(plain):
        return "it holds a word of comparison"
    metrics = known_metrics(text)
    if metrics:
        return f"it names the measure {metrics[0]}"
    for name in names:
        if re.search(rf"(?<!\w){re.escape(norm(name))}(?:e?s)?(?!\w)", plain):
            return f"it names {name}"
    return None


def linking_refusal(
    text: str,
    names: Sequence[str],
    caller: ModelCaller,
    *,
    model: str,
    max_output_tokens: int = MAX_OUTPUT_TOKENS,
) -> tuple[Refusal, str] | None:
    """Decide a linking text: first the fixed filter, then S1; None when it may stand.

    S1 finds facts that no word list can, such as how common an illness is.
    A refused call for the budget is not caught: it stops the run.
    """
    problem = linking_problem(text, names)
    if problem is not None:
        return Refusal.NOT_LINKING_TEXT, problem
    unit = TextUnit(file="manuscript.md", start=0, text=text)
    try:
        found = extract_claims(unit, (), caller, model=model, max_output_tokens=max_output_tokens)
    except (ClaimExtractionError, OutputLimitError, ModelProviderError) as error:
        return Refusal.NOT_CHECKED, f"S1 could not read it: {error}"
    if found.claims:
        return Refusal.STATES_A_CLAIM, f"S1 found in it: {found.claims[0].text}"
    return None


# The title

MAX_TITLE_WORDS = 20
_FINDS = re.compile(
    r"\d|[%<>=@\[\]]|\b(?:why|still|indeed|really|already|win(?:s|ner|ning)?|won|beat\w*|"
    r"fail\w*|los(?:e|es|ing)|lost|succe\w*|unlike)\b"
)


def _title_or_none(text: str | None, names: Sequence[str]) -> str | None:
    """The text on one line if it is short and its words state no finding."""
    title = " ".join((text or "").split())
    if not title or not title.isprintable() or len(title.split()) > MAX_TITLE_WORDS:
        return None
    plain = norm(title)
    for name in sorted({norm(n) for n in names}, key=len, reverse=True):
        # A digit of a dataset's or a model's own name is no result.
        plain = re.sub(rf"(?<!\w){re.escape(name)}(?!\w)", " ", plain)
    bad = _STATING.search(plain) or _FINDS.search(plain)
    return None if bad is not None or compares(plain) else title


def _listed(names: Sequence[str], noun: str) -> str:
    if len(names) > 3:
        return f"{len(names)} {noun}"
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def choose_title(question: str | None, idea: str | None, records: Sequence[ResultRecord]) -> str:
    """The title: the person's question, else the idea's title, else one that code builds.

    A question or a title is taken word for word, and only when it has at most
    `MAX_TITLE_WORDS` words and none that could state a finding or compare. The
    built one names the models and datasets of the result records.
    """
    models = dict.fromkeys(" ".join(re.split(r"[_\s]+", r.model)) for r in records if r.model)
    datasets = list(dict.fromkeys(r.dataset for r in records))
    for given in (question, idea):
        title = _title_or_none(given, [*models, *datasets])
        if title is not None:
            return title
    if not records:
        return "Manuscript without results"
    # "A minus B" names a difference, not a model.
    compared = [m for m in models if " minus " not in m]
    where = _listed(datasets, "datasets")
    if len(compared) > 1:
        return f"Comparison of {_listed(compared, 'models')} on {where}"
    return f"Results of {compared[0]} on {where}" if compared else f"Results on {where}"


# The assembly


@dataclass
class _Parts:
    """The inputs of one assembly, and what it has used and refused so far."""

    disabled: bool

    ledger: Mapping[str, ClaimLedgerEntry]
    limits: ClaimLimits
    works: tuple[CitedWork, ...]
    figures: Mapping[str, Figure]
    linking: LinkingCheck
    current: frozenset[str]
    used: dict[str, ClaimLedgerEntry]
    drawn: dict[str, Figure]
    refused: list[Refused]

    def claim_refusal(self, section: SectionName, claim_id: str) -> tuple[Refusal, str] | None:
        claim = self.ledger.get(claim_id)
        if claim is None:
            return Refusal.UNKNOWN, "it is not in the ledger"
        unchecked = self.disabled and is_unchecked_sentence(claim)
        if claim.status is not ClaimStatus.VERIFIED and not unchecked:
            return Refusal.NOT_VERIFIED, f"its status is {claim.status.value}"
        if claim.type is not ClaimType.LITERATURE:
            if claim_id in self.current:
                return None
            return Refusal.NOT_FROM_RECORDS, "code would not write this sentence from the records"
        works = works_of(claim, self.works)
        if not works:
            wanted = ", ".join(supporting_sources(claim)) or "no source"
            return Refusal.NO_REFERENCE, f"the bibliography has no usable entry for {wanted}"
        problem = self_containment_problem(claim.text, len(works))
        if problem is not None:
            return Refusal.NOT_SELF_CONTAINED, problem
        if section is SectionName.CONCLUSIONS and self.limits.supported_claim is not None:
            return (
                Refusal.BEYOND_SUPPORTED_CLAIM,
                "no step compared it with the narrower claim that the data supports",
            )
        return None

    def section(
        self, section: SectionName, proposed: Sequence[Sequence[DraftBlock]]
    ) -> list[tuple[Block, ...]]:
        """The paragraphs of a section of the body, without repetitions.

        Linking text is decided last, and only where there is something to link.
        """
        here: set[str] = set()
        before = len(self.refused)
        kept: list[list[Block | DraftBlock]] = []
        for paragraph in proposed:
            blocks: list[Block | DraftBlock] = []
            for item in paragraph:
                if item.text is not None:
                    blocks.append(item)
                    continue
                name = item.claim or item.limit or item.figure or ""
                claim = self.ledger.get(item.claim or "")
                once = claim is not None and claim.type is ClaimType.LITERATURE
                if name in here or (once and name in self.used):
                    detail = "it stands there already"
                    self.refused.append(Refused(section.value, name, Refusal.REPEATED, detail))
                    continue
                found = self.block(section, item)
                if found is not None:
                    here.add(name)
                    blocks.append(found)
            kept.append(blocks)
        decided: list[tuple[Block, ...]] = []
        for paragraph_kept in kept:
            done: list[Block] = []
            for part in paragraph_kept:
                if not isinstance(part, DraftBlock):
                    done.append(part)
                elif here:
                    linked = self.block(section, part)
                    done += [] if linked is None else [linked]
                else:
                    detail = "the section holds nothing else"
                    self.refused.append(
                        Refused(section.value, part.text or "", Refusal.NOTHING_TO_LINK, detail)
                    )
            if done:
                decided.append(tuple(done))
        # In the order of the draft, which the two passes do not follow.
        order = [b.claim or b.limit or b.figure or b.text for p in proposed for b in p]
        self.refused[before:] = sorted(self.refused[before:], key=lambda r: order.index(r.item))
        return decided

    def block(self, section: SectionName, proposed: DraftBlock) -> Block | None:
        """The block of a proposal, or None after recording why it is refused."""
        item = proposed.claim or proposed.limit or proposed.figure or proposed.text or ""
        refusal: tuple[Refusal, str] | None = None
        if proposed.claim is not None:
            refusal = self.claim_refusal(section, item)
            if refusal is None:
                self.used[item] = self.ledger[item]
                return ClaimBlock(claim_id=item)
        elif proposed.text is not None:
            refusal = (
                (Refusal.NOT_CHECKED, "verification is off, so S1 does not read it")
                if self.disabled
                else self.linking(item)
            )
            if refusal is None:
                return LinkingText(text=item)
        elif proposed.limit is not None:
            for limit in self.limits.limits:
                if limit.id == item:
                    return CodeText(text=limit.text, source=f"{LIMITS_FILE} {item}")
            refusal = (Refusal.UNKNOWN, f"it is not in {LIMITS_FILE}")
        elif item in self.figures:
            self.drawn[item] = self.figures[item]
            return FigureBlock(figure_id=item)
        else:
            refusal = (Refusal.UNKNOWN, "it is not a figure of the execution")
        self.refused.append(Refused(section.value, item, *refusal))
        return None

    def abstract(
        self,
        proposed: Sequence[Sequence[DraftBlock]],
        body: frozenset[str],
        relations: Mapping[str, Related],
        records: Sequence[ResultRecord],
    ) -> list[tuple[Block, ...]]:
        """The abstract: claims and limits that the body holds, and nothing else.

        One that states a result holds every relation sentence and the scope,
        so that no result stands there alone.
        """
        paragraphs: list[tuple[Block, ...]] = []
        for paragraph in proposed:
            blocks: list[Block] = []
            for item in paragraph:
                if item.limit is not None:
                    found = self.block(SectionName.ABSTRACT, item)
                    blocks += [] if found is None else [found]
                elif item.claim is not None and item.claim in body:
                    blocks.append(ClaimBlock(claim_id=item.claim))
                else:
                    name = item.claim or item.figure or item.text or ""
                    detail = "the abstract holds only claims and limits that the body holds"
                    self.refused.append(
                        Refused(SectionName.ABSTRACT.value, name, Refusal.NOT_IN_BODY, detail)
                    )
            if blocks:
                paragraphs.append(tuple(blocks))
        placed = [b for paragraph in paragraphs for b in paragraph]
        claims = {b.claim_id for b in placed if isinstance(b, ClaimBlock)}
        if all(self.ledger[c].type is ClaimType.LITERATURE for c in claims):
            return paragraphs
        texts = {b.text for b in placed if isinstance(b, CodeText)}
        rest: list[Block] = [ClaimBlock(claim_id=c) for c in relations if c not in claims]
        rest += [
            CodeText(text=limit.text, source=f"{LIMITS_FILE} {limit.id}")
            for limit in self.limits.limits
            if limit.kind is LimitKind.SCOPE and limit.text not in texts
        ]
        if rounding_note(list(relations.values()), records) is not None:
            rest.append(CodeText(text=ROUNDING_NOTE, source="code"))
        return [*paragraphs, tuple(rest)] if rest else paragraphs


def _current_relations(
    ledger: Sequence[ClaimLedgerEntry], records: Sequence[ResultRecord]
) -> dict[str, Related]:
    """The derived claims whose sentence code writes from the records now, by id."""
    found = {}
    for claim in ledger:
        if claim.type is not ClaimType.DERIVED or claim.status is not ClaimStatus.VERIFIED:
            continue
        relation = stated_relations(claim.text, records).get(claim.text)
        if relation is not None and relation == claim.relation:
            found[claim.id] = Related(relation.kind, relation.records, claim.text)
    return found


def usable_claims(
    ledger: Sequence[ClaimLedgerEntry],
    records: Sequence[ResultRecord],
    limits: ClaimLimits,
    works: Mapping[str, CitedWork],
    *,
    verification_disabled: bool,
) -> tuple[ClaimLedgerEntry, ...]:
    """The claims that may stand in the body, in the order of the ledger."""
    parts = _Parts(
        disabled=verification_disabled,
        ledger={claim.id: claim for claim in ledger},
        limits=limits,
        works=tuple(works.values()),
        figures={},
        linking=lambda text: None,
        current=frozenset(_current_relations(ledger, records)),
        used={},
        drawn={},
        refused=[],
    )
    return tuple(c for c in ledger if parts.claim_refusal(SectionName.BACKGROUND, c.id) is None)


def _no_literature(none_usable: bool, disabled: bool) -> str:
    """The one sentence of Background when no claim from the literature is used."""
    said = "No statement from the literature is used here"
    if not none_usable:
        return f"{said}."
    if disabled:
        return f"{said}, because none has a usable reference and is clear on its own."
    return f"{said}, because none was both verified against its source and clear on its own."


def results_table(records: Sequence[ResultRecord]) -> ResultsTable | None:
    """Every record as a row, with the one rounding of the manuscript."""
    if not records:
        return None
    shown = shown_values(records)
    return ResultsTable(
        caption=TABLE_CAPTION,
        header=("Measure", "Model", "Dataset", "Split", "Value", "Unit"),
        rows=tuple(
            TableRow(
                record_id=r.id,
                cells=(r.metric, r.model or "-", r.dataset, r.split or "-", shown[r.id], r.unit),
            )
            for r in records
        ),
    )


def _abstracts_only(claims: Sequence[ClaimLedgerEntry]) -> str | None:
    """What is said when literature claims were checked against abstracts only."""
    literature = [c for c in claims if c.type is ClaimType.LITERATURE]
    short = 0
    for claim in literature:
        supporting = supporting_sources(claim)
        texts = {
            e.checked_text
            for e in claim.evidence
            if isinstance(e, SourceEvidence) and e.source_id in supporting
        }
        short += texts == {CheckedText.ABSTRACT}
    if not short:
        return None
    noun = "statement" if len(literature) == 1 else "statements"
    verb = "was" if short == 1 else "were"
    return (
        f"{short} of the {len(literature)} {noun} from the literature used "
        f"here {verb} checked against abstracts only, not against the full text of the works."
    )


def _limitations(limits: ClaimLimits, used: Sequence[ClaimLedgerEntry], unchecked: int) -> Section:
    texts = [(limit.text, f"{LIMITS_FILE} {limit.id}") for limit in limits.limits]
    short = _abstracts_only(used)
    if short is not None:
        texts.append((short, "claims.jsonl"))
    if unchecked:
        noun = "1 statement" if unchecked == 1 else f"{unchecked} statements"
        verb = "is" if unchecked == 1 else "are"
        texts.append(
            (
                f"{noun} of the literature review could not be checked and {verb} not used here; "
                "verification.md names each with its reason.",
                "verification.md",
            )
        )
    return Section(
        heading=LIMITATIONS,
        paragraphs=tuple((CodeText(text=text, source=source),) for text, source in texts),
    )


def assemble(
    draft: ManuscriptDraft,
    *,
    title: str,
    ledger: Sequence[ClaimLedgerEntry],
    records: Sequence[ResultRecord],
    limits: ClaimLimits,
    works: Mapping[str, CitedWork],
    figures: Sequence[Figure],
    linking: LinkingCheck,
    unchecked: int,
    methods: Sequence[Sequence[CodeText | Quotation]],
    verification_disabled: bool = False,
) -> Assembly:
    """Build a manuscript's sections from a draft, and say what was refused.

    Args:
        draft: What the writer role proposes.
        title: The title (`choose_title`).
        ledger: The project's claims.
        records: The result records of the execution that the results come from.
        limits: The project's limits.
        works: The works that may be cited, by source id (`cited_works`).
        figures: The figures of the execution.
        linking: Decides each linking text (`linking_refusal`).
        unchecked: How many statements of the review could not be checked,
            without those that verification, switched off, did not check.
        methods: The paragraphs of Methods (`utux.core.methods.methods_section`).
        verification_disabled: Whether `verification.enabled` is false.
    """
    current = _current_relations(ledger, records)
    parts = _Parts(
        disabled=verification_disabled,
        ledger={claim.id: claim for claim in ledger},
        limits=limits,
        works=tuple(works.values()),
        figures={figure.id: figure for figure in figures},
        linking=linking,
        current=frozenset(current),
        used={},
        drawn={},
        refused=[],
    )
    proposed = {section.section: section.paragraphs for section in draft.sections}
    filled: dict[SectionName, list[tuple[Block, ...]]] = {}
    for name in SectionName:
        if name is SectionName.ABSTRACT:
            continue
        filled[name] = parts.section(name, proposed.get(name, []))
    if all(claim.type is not ClaimType.LITERATURE for claim in parts.used.values()):
        none_usable = not any(
            c.type is ClaimType.LITERATURE
            for c in usable_claims(
                ledger, records, limits, works, verification_disabled=verification_disabled
            )
        )
        text = _no_literature(none_usable, verification_disabled)
        filled[SectionName.BACKGROUND].append((CodeText(text=text, source="claims.jsonl"),))
    results = filled[SectionName.RESULTS]
    placed = {b.claim_id for paragraph in results for b in paragraph if isinstance(b, ClaimBlock)}
    # No comparison can be left out because of how it came out.
    missing = [claim_id for claim_id in current if claim_id not in placed]
    parts.used.update({claim_id: parts.ledger[claim_id] for claim_id in missing})
    rest = tuple(ClaimBlock(claim_id=claim_id) for claim_id in missing)
    if rest:
        results.append(rest)
    table = results_table(records)
    if table is not None:
        results.append((table,))
    if rounding_note(list(current.values()), records) is not None:
        results.append((CodeText(text=ROUNDING_NOTE, source="code"),))
    abstract = parts.abstract(
        proposed.get(SectionName.ABSTRACT, []), frozenset(parts.used), current, records
    )
    sections = [
        Section(heading=heading, paragraphs=tuple(tuple(p) for p in paragraphs))
        for heading, paragraphs in (
            (_HEADINGS[SectionName.ABSTRACT], abstract),
            *((_HEADINGS[n], filled[n]) for n in _BEFORE_METHODS),
            (METHODS, methods),
            *((_HEADINGS[n], filled[n]) for n in filled if n not in _BEFORE_METHODS),
        )
        if paragraphs
    ]
    used = tuple(parts.used.values())
    sections.append(_limitations(limits, used, unchecked))
    cited = {work.key: work for claim in used for work in works_of(claim, parts.works)}
    return Assembly(
        claims=used,
        sections=Sections(
            title=title,
            notice=DISABLED_NOTICE if verification_disabled else None,
            sections=tuple(sections),
        ),
        figures=tuple(parts.drawn.values()),
        works=tuple(cited.values()),
        refused=tuple(parts.refused),
    )
