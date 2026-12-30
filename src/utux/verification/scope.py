"""S4, scope and conditions (RFC-001, step S4; M2-11).

S4 runs only on pairs that S3 labelled `entails` or `partial`.

- **The model fills the templates.** It fills one slot template for the
  claim and one for each such passage, in a form code can compare: phrase
  lists for restrictions, outcomes and the comparator, and enumerations for
  direction, certainty and study type. Numbers come with their unit and
  kind. Where a phrase-list slot (population, conditions, outcome) names
  something on both sides and the phrases differ, the model picks a
  relation from a fixed set: `same` (only the wording differs),
  `claim_broader`, `claim_narrower` or `different` (maintainer, PR #74
  review). A restriction the evidence has and the claim lacks is
  `claim_broader` by rule; the model's relation cannot override it. A
  relation for a slot that takes none is ignored and counted. The model
  never names a flag, and relations never touch certainty, direction, study
  type or numbers.
- **Code raises the flags.** A deterministic comparator (`compare_slots`)
  raises the seven flags of RFC-001 S4, with their severities:

  - `direction_mismatch`: one side increases and the other decreases.
  - `causal_overreach`: the claim is causal and the evidence observational
    (RFC-001 S4, amended 1 Dec 2026: controlled experiments support causal
    language).
  - `magnitude_mismatch`: a claim number matches no evidence number of its
    unit after rounding to the claim's shown precision, or matches only one
    of another kind: relative against absolute change, or points.
  - `overgeneralisation`: the claim's population or conditions are
    `claim_broader` than the passage's, by the rule above or by the model's
    relation. A description of a study that states no finding may leave a
    detail out (M3-20, `_describes_a_study`).
  - `metric_mismatch`: the model relates the claim's outcome to the
    passage's as `different`.
  - `certainty_escalation`: hedged evidence, stated as established.
  - `missing_comparator`: the evidence has a comparator and the claim drops
    it.

Numbers are compared by code, never by the model. Every number the model
puts in a template must occur in that text, or the answer fails the check.
A negative number occurs where the text writes it with a minus sign (a
hyphen or U+2212, not after a letter, digit or dot); its size alone also
occurs there.
An answer that fails a check is asked once more; a second failure raises
`ScopeAssessmentError`.
"""

import json
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum
from importlib.resources import files

from pydantic import BaseModel, ConfigDict, ValidationError

from utux.errors import OutputLimitError, ScopeAssessmentError
from utux.interfaces.model_provider import Message, MessageRole, ModelRequest
from utux.schemas.claim_ledger import FLAG_SEVERITY, AgreementLabel, ScopeFlag, ScopeFlagEntry
from utux.verification.claims import (
    MAX_OUTPUT_TOKENS,
    ModelCaller,
    Prompt,
    complete_text,
    retry_reason,
)
from utux.verification.semantic import PairLabel

SCOPE_PROMPT = "scope-slots@3"
ACTOR = "agent:verifier-s4"
TIMEOUT_SECONDS = 120.0

_FENCE = re.compile(r"^```(?:json)?\s*\n(.*)\n```$", re.DOTALL)
_NUMBER = re.compile(r"\d+(?:\.\d+)?")
# A minus sign, hyphen or U+2212, not after a word character or a dot.
_MINUS = re.compile(r"(?<![\w.])[-\u2212]$")
_PERCENT = {"%", "percent", "per cent", "percentage", "pct"}
NONE = "(none)"


class Direction(StrEnum):
    """Which way the statement says the outcome moves."""

    INCREASE = "increase"
    DECREASE = "decrease"
    NO_DIFFERENCE = "no_difference"
    NONE = "none"


class NumberKind(StrEnum):
    """What a number states: a level, a change relative to a baseline, or points."""

    ABSOLUTE = "absolute"
    RELATIVE = "relative"
    POINTS = "points"


class Certainty(StrEnum):
    """How firmly the statement is worded."""

    HEDGED = "hedged"
    ESTABLISHED = "established"


class StudyType(StrEnum):
    """The kind of study the evidence reports."""

    EXPERIMENTAL = "experimental"
    OBSERVATIONAL = "observational"
    REVIEW = "review"
    OTHER = "other"
    NONE = "none"


class Relation(StrEnum):
    """How a claim's slot relates to the passage's, where their phrases differ."""

    SAME = "same"
    CLAIM_BROADER = "claim_broader"
    CLAIM_NARROWER = "claim_narrower"
    DIFFERENT = "different"


RELATION_SLOTS = ("population", "conditions", "outcome")
"""The phrase-list slots that need a relation wherever claim and passage differ."""


class Number(BaseModel):
    """A number of the magnitude slot, as the text shows it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    value: float
    unit: str | None
    kind: NumberKind
    shown: str | None = None


class Slots(BaseModel):
    """The slot template of RFC-001 S4."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    population: list[str]
    method: str | None
    comparator: str | None
    outcome: list[str]
    direction: Direction
    magnitude: list[Number]
    conditions: list[str]
    certainty: Certainty
    study_type: StudyType
    causal: bool


def load_scope_prompt() -> Prompt:
    """The prompt `SCOPE_PROMPT`, from the package."""
    text = files("utux.verification").joinpath(f"prompts/{SCOPE_PROMPT}.md").read_text("utf-8")
    return Prompt(SCOPE_PROMPT, text)


def _phrase(text: str) -> str:
    return " ".join(text.lower().split())


def _unit(unit: str | None) -> str | None:
    if unit is None:
        return None
    normal = _phrase(unit)
    return "%" if normal in _PERCENT else normal


def _decimals(number: Number) -> int:
    shown = number.shown if number.shown is not None else repr(number.value)
    digits = re.search(r"\.(\d+)", shown.replace(",", ""))
    return len(digits.group(1)) if digits else 0


def numbers_match(claim: Number, evidence: Number) -> bool:
    """Whether two numbers agree: one unit, and equal at the claim's shown precision."""
    if _unit(claim.unit) != _unit(evidence.unit):
        return False
    step = Decimal(1).scaleb(-_decimals(claim))
    left = Decimal(repr(claim.value)).quantize(step, rounding=ROUND_HALF_UP)
    right = Decimal(repr(evidence.value)).quantize(step, rounding=ROUND_HALF_UP)
    return left == right


def _shown(numbers: Sequence[Number]) -> str:
    parts = []
    for n in numbers:
        text = n.shown if n.shown is not None else f"{n.value:g}"
        unit = f" {n.unit}" if n.unit else ""
        kind = "" if n.kind is NumberKind.ABSOLUTE else f" ({n.kind.value})"
        parts.append(f"{text}{unit}{kind}")
    return "; ".join(parts) or NONE


def _entry(flag: ScopeFlag, claim: str, evidence: str) -> ScopeFlagEntry:
    return ScopeFlagEntry(
        flag=flag,
        severity=FLAG_SEVERITY[flag],
        claim_slot=claim or NONE,
        evidence_slot=evidence or NONE,
    )


RESTRICTION_SLOTS = ("population", "conditions")


_UNIT = (
    r"(?:samples?|instances?|cases?|patients?|records?|observations?|features?|variables?"
    r"|attributes?|folds?|classifiers?|models?|classes)"
)
"""What a count that describes a study counts."""
_COUNT = re.compile(rf"(?:the )?number of (?:[\w-]+ ){{0,3}}{_UNIT}")
_COUNT_UNIT = re.compile(rf"(?:[\w-]+ ){{0,3}}{_UNIT}")
_DESIGN = re.compile(
    r"\b(?:includ(?:es|ed)|compris(?:es|ed)|contain(?:s|ed)|consist(?:s|ed)|describ(?:es|ed)"
    r"|evaluated|compared|conducted|trained|tested|tuned|split|enrolled|recruited|collected"
    r"|performed|repeated|use[sd](?! (?:to|for|in|as|by)\b))\b",
    re.IGNORECASE,
)
"""The verbs of a sentence that says how a study was done."""
_RESULT = re.compile(
    # Decimals and percentages: a study is described with whole numbers.
    r"\d\.\d|\d ?%|\b(?:percent|per cent"
    # Comparisons, and claims about all or none.
    r"|than|better|best|worse|worst|more|most|less|least|fewer|fewest|greater|greatest|larger"
    r"|largest|smaller|smallest|higher|highest|lower|lowest|faster|slower|stronger|weaker|high|low"
    r"|good|poor|strong|weak|equal\w*|equivalent|similar\w*|comparable|same|differ\w*|superior\w*"
    r"|inferior\w*|all|every|any|each|always|never|no|not|none|neither|nor|without|only"
    # What a study finds.
    r"|find\w*|found|show\w*|demonstrat\w*|suggest\w*|reveal\w*|indicat\w*|conclu\w*|confirm\w*"
    r"|achiev\w*|reach\w*|obtain\w*|yield\w*|attain\w*|gave|gives?|result\w*|perform(?:s|ance)"
    r"|outperform\w*|improv\w*|increas\w*|decreas\w*|reduc\w*|rais\w*|fell|falls?|rose|rises?"
    r"|chang\w*|affect\w*|effect\w*|efficac\w*|benefi\w*|caus\w*|leads?|led|predict\w*|associat\w*"
    r"|correlat\w*|depend\w*|significan\w*|generali\w*|works?|worked|help\w*|fail\w*|succe\w*"
    r"|suitab\w*|useful|sufficient|enough|robust\w*|reliab\w*|safe\w*|harm\w*|toxic\w*|risk\w*"
    r"|treats?|prevent\w*|protect\w*|cures?|cured|because|therefore|thus"
    # How well: measures, and counts of right, wrong or affected cases.
    r"|accura\w*|precis\w*|recall|sensitivity|specificity|auc|auroc|score[sd]?|error\w*|loss"
    r"|correct\w*|incorrect\w*|wrong\w*|misclassif\w*|miss|missed|false|true|positives?|negatives?"
    r"|detect\w*|diagnosed|died|dead|deaths?|surviv\w*|recover\w*|respon\w*|relaps\w*|infect\w*)\b",
    re.IGNORECASE,
)
"""Words of a finding. One of them in the claim keeps the flag."""


def _describes_a_study(claim: Slots, text: str) -> bool:
    """Whether a claim only says how a study was done, and states no finding.

    Its slots must state none: no comparator, direction or causal wording,
    and no outcome or number, other than a count of samples, features, folds
    and the like. The model can leave a finding out of its slots, so the
    claim's own words must agree: a verb of `_DESIGN`, and no word of
    `_RESULT`. What fails a condition is read as a finding.
    """
    if claim.comparator or claim.causal or claim.direction is not Direction.NONE:
        return False
    outcomes = [_phrase(o) for o in claim.outcome]
    units = [_phrase(n.unit) for n in claim.magnitude if n.unit]
    if claim.magnitude and not outcomes:
        return False
    if not all(_COUNT.fullmatch(o) for o in outcomes):
        return False
    if not all(_COUNT_UNIT.fullmatch(u) for u in units):
        return False
    if any(n.value < 0 or not n.value.is_integer() or _decimals(n) for n in claim.magnitude):
        return False
    words = " ; ".join([text, *outcomes, *units])
    return _DESIGN.search(text) is not None and _RESULT.search(words) is None


def _leaves_out(claim: Slots, evidence: Slots, slot: str) -> bool:
    """Whether a claim names nothing in a slot but some of what the passage names."""
    return {_phrase(p) for p in getattr(claim, slot)} < {
        _phrase(p) for p in getattr(evidence, slot)
    }


def _rule_relation(claim: Slots, evidence: Slots, slot: str) -> Relation | None:
    """The relation code fixes for a slot, or None.

    A restriction the evidence has and the claim lacks is `claim_broader`.
    """
    if slot in RESTRICTION_SLOTS and getattr(evidence, slot) and not getattr(claim, slot):
        return Relation.CLAIM_BROADER
    return None


def differing_slots(claim: Slots, evidence: Slots) -> tuple[str, ...]:
    """The phrase-list slots for which the model must give a relation.

    They are those where both sides name something and the phrases differ,
    after case and spaces are ignored. A restriction or outcome only one
    side has needs no relation.
    """
    return tuple(
        slot
        for slot in RELATION_SLOTS
        if getattr(claim, slot)
        and getattr(evidence, slot)
        and {_phrase(x) for x in getattr(claim, slot)}
        != {_phrase(x) for x in getattr(evidence, slot)}
    )


def compare_slots(
    claim: Slots,
    evidence: Slots,
    relations: Mapping[str, str] | None = None,
    *,
    claim_text: str = "",
) -> tuple[ScopeFlagEntry, ...]:
    """The scope flags of a claim against one passage, by fixed rules, in flag order.

    `relations` holds the model's relation for each phrase-list slot whose
    phrases differ while both sides name something. A restriction the
    evidence has and the claim lacks is `claim_broader` by rule, whatever
    the model says. A relation for a slot that does not need one, or for a
    slot that takes none, is ignored.

    A claim that only describes a study, and states no finding, may leave a
    restriction out without `overgeneralisation` (RFC-001 S4, M3-20). Without
    `claim_text`, no claim is read as one.

    Raises:
        ValueError: A slot differs and has no relation, or a relation is unknown.
    """
    given = {
        slot: Relation(value) for slot, value in (relations or {}).items() if slot in RELATION_SLOTS
    }
    related: dict[str, Relation] = {}
    for slot in RELATION_SLOTS:
        fixed = _rule_relation(claim, evidence, slot)
        if fixed is not None:
            # A rule's relation; the model's cannot override it.
            related[slot] = fixed
    for slot in differing_slots(claim, evidence):
        if slot not in given:
            raise ValueError(f"{slot} differs and has no relation")
        related[slot] = given[slot]
    found: dict[ScopeFlag, ScopeFlagEntry] = {}
    opposite = {Direction.INCREASE, Direction.DECREASE}
    if {claim.direction, evidence.direction} == opposite:
        found[ScopeFlag.DIRECTION_MISMATCH] = _entry(
            ScopeFlag.DIRECTION_MISMATCH, claim.direction.value, evidence.direction.value
        )
    if claim.causal and evidence.study_type is StudyType.OBSERVATIONAL:
        found[ScopeFlag.CAUSAL_OVERREACH] = _entry(
            ScopeFlag.CAUSAL_OVERREACH, "causal", evidence.study_type.value
        )
    if claim.magnitude and evidence.magnitude:
        for number in claim.magnitude:
            same = [n for n in evidence.magnitude if numbers_match(number, n)]
            if not same or all(n.kind is not number.kind for n in same):
                found[ScopeFlag.MAGNITUDE_MISMATCH] = _entry(
                    ScopeFlag.MAGNITUDE_MISMATCH,
                    _shown(claim.magnitude),
                    _shown(evidence.magnitude),
                )
                break
    broader = [slot for slot in RESTRICTION_SLOTS if related.get(slot) is Relation.CLAIM_BROADER]
    if broader and _describes_a_study(claim, claim_text):
        broader = [slot for slot in broader if not _leaves_out(claim, evidence, slot)]
    if broader:
        found[ScopeFlag.OVERGENERALISATION] = _entry(
            ScopeFlag.OVERGENERALISATION,
            "; ".join(p for slot in broader for p in getattr(claim, slot)),
            "; ".join(p for slot in broader for p in getattr(evidence, slot)),
        )
    if related.get("outcome") is Relation.DIFFERENT:
        found[ScopeFlag.METRIC_MISMATCH] = _entry(
            ScopeFlag.METRIC_MISMATCH, "; ".join(claim.outcome), "; ".join(evidence.outcome)
        )
    if evidence.certainty is Certainty.HEDGED and claim.certainty is Certainty.ESTABLISHED:
        found[ScopeFlag.CERTAINTY_ESCALATION] = _entry(
            ScopeFlag.CERTAINTY_ESCALATION, claim.certainty.value, evidence.certainty.value
        )
    if evidence.comparator and not claim.comparator:
        found[ScopeFlag.MISSING_COMPARATOR] = _entry(
            ScopeFlag.MISSING_COMPARATOR, "", evidence.comparator
        )
    return tuple(found[flag] for flag in ScopeFlag if flag in found)


@dataclass(frozen=True)
class ScopedPair:
    """One `entails` or `partial` pair: both templates and the flags they raise."""

    source_id: str
    passage_id: str
    claim_slots: Slots
    evidence_slots: Slots
    relations: Mapping[str, Relation]
    flags: tuple[ScopeFlagEntry, ...]
    ignored_relations: tuple[str, ...] = ()


@dataclass(frozen=True)
class Scope:
    """The scope flags of a claim's supporting pairs."""

    pairs: tuple[ScopedPair, ...]
    normalised: Mapping[str, int] = field(default_factory=dict)
    """How many null values, per slot, were read as empty in the answers S4 checked.

    A null list slot is read as [] and a null direction as none (the maintainer's
    decision of 2026-12-20, form only). The count shows how often the prompt
    still needs it.
    """


LIST_SLOTS = ("population", "outcome", "magnitude", "conditions")
"""The slots that are lists, where null is read as []."""


def _normalised(document: object, counts: Counter[str]) -> object:
    """The template with null list slots as [] and a null direction as none, counted.

    Only the form changes: any other value is left for the check to accept or refuse.
    """
    if not isinstance(document, dict):
        return document
    out = dict(document)
    for slot in LIST_SLOTS:
        if slot in out and out[slot] is None:
            out[slot] = []
            counts[slot] += 1
    if "direction" in out and out["direction"] is None:
        out["direction"] = Direction.NONE.value
        counts["direction"] += 1
    return out


class _Problem(Exception):  # noqa: N818 - an internal signal with the problem text
    pass


def _in_text(numbers: Sequence[Number], text: str, where: str) -> None:
    text = re.sub(r"(?<=\d),(?=\d{3})", "", text)
    present: set[float] = set()
    for m in _NUMBER.finditer(text):
        value = float(m.group())
        present.add(value)
        # A number written with a minus sign is there with and without it.
        if _MINUS.search(text[max(0, m.start() - 2) : m.start()]):
            present.add(-value)
    for number in numbers:
        if not any(abs(number.value - p) < 1e-9 for p in present):
            raise _Problem(f"the number {number.value!r} is not in {where}")


def _validated(document: object, where: str) -> Slots:
    try:
        return Slots.model_validate(document)
    except ValidationError as error:
        raise _Problem(
            "; ".join(
                f"{where}.{'.'.join(str(p) for p in e['loc'])}: {e['msg']}"
                for e in error.errors(include_url=False)
            )
        ) from None


def _relations(value: object, number: int) -> tuple[dict[str, Relation], tuple[str, ...]]:
    """The relations of the phrase-list slots, and the slots given one that takes none."""
    if value is None:
        return {}, ()
    if not isinstance(value, dict):
        raise _Problem(f"pair {number}.relations: not an object")
    relations: dict[str, Relation] = {}
    ignored: list[str] = []
    for slot, relation in value.items():
        if slot not in RELATION_SLOTS:
            # Not a failure: counted in the trace, and it changes nothing.
            ignored.append(str(slot))
            continue
        try:
            relations[slot] = Relation(relation)
        except ValueError:
            known = ", ".join(r.value for r in Relation)
            raise _Problem(f"pair {number}.relations.{slot}: not one of {known}") from None
    return relations, tuple(sorted(ignored))


def _check(
    claim: str, texts: list[str], content: str, counts: Counter[str] | None = None
) -> tuple[Slots, list[tuple[Slots, dict[str, Relation], tuple[str, ...]]]]:
    text = content.strip()
    fenced = _FENCE.match(text)
    if fenced is not None:
        text = fenced.group(1)
    try:
        document = json.loads(text)
    except ValueError:
        raise _Problem("the answer is not a JSON object") from None
    if not isinstance(document, dict) or not isinstance(document.get("evidence"), list):
        raise _Problem("the answer is not a JSON object with claim and evidence")
    if counts is None:
        counts = Counter()
    claim_slots = _validated(_normalised(document.get("claim"), counts), "claim")
    _in_text(claim_slots.magnitude, claim, "the claim")
    given: dict[int, tuple[Slots, tuple[dict[str, Relation], tuple[str, ...]]]] = {}
    for entry in document["evidence"]:
        if not isinstance(entry, dict):
            raise _Problem("an evidence template is not an object")
        pair = str(entry.get("pair", ""))
        number = int(pair) if pair.isdigit() else 0
        if not 1 <= number <= len(texts):
            raise _Problem(f"there is no pair {pair}")
        if number in given:
            raise _Problem(f"pair {number} has two templates")
        given[number] = (
            _validated(
                _normalised(
                    {k: v for k, v in entry.items() if k not in ("pair", "relations")}, counts
                ),
                f"pair {number}",
            ),
            _relations(entry.get("relations"), number),
        )
    evidence = []
    for number, passage in enumerate(texts, start=1):
        if number not in given:
            raise _Problem(f"pair {number} has no template")
        slots, (relations, ignored) = given[number]
        _in_text(slots.magnitude, passage, f"passage {number}")
        for slot in differing_slots(claim_slots, slots):
            if slot not in relations:
                raise _Problem(f"pair {number}: {slot} differs and has no relation")
        evidence.append((slots, relations, ignored))
    return claim_slots, evidence


def assess_scope(
    claim: str,
    passages: Mapping[tuple[str, str], str],
    pairs: Sequence[PairLabel],
    caller: ModelCaller,
    *,
    model: str,
    max_output_tokens: int = MAX_OUTPUT_TOKENS,
) -> Scope:
    """The scope flags of a claim against each passage S3 labelled `entails` or `partial`.

    `passages` maps a pair's source id and passage id to the passage's text.

    Raises:
        ScopeAssessmentError: The model's templates failed the checks twice.
        ValueError: A pair's passage is not in `passages`.
        ModelProviderError: The call failed, as the caller raises it.
        OutputLimitError: The second answer was cut off by the output limit.
    """
    chosen: list[PairLabel] = []
    seen: set[tuple[str, str]] = set()
    for pair in pairs:
        key = (pair.source_id, pair.passage_id)
        if pair.label in (AgreementLabel.ENTAILS, AgreementLabel.PARTIAL) and key not in seen:
            seen.add(key)
            chosen.append(pair)
    if not chosen:
        return Scope(pairs=())
    texts = []
    for pair in chosen:
        key = (pair.source_id, pair.passage_id)
        if key not in passages:
            raise ValueError(f"no text for the passage {pair.passage_id} of {pair.source_id}")
        texts.append(" ".join(passages[key].split()))
    prompt = load_scope_prompt()
    asked = "\n\n".join(
        [f"<claim>\n{claim}\n</claim>"]
        + [f'<passage pair="{n}">\n{t}\n</passage>' for n, t in enumerate(texts, start=1)]
    )
    problem = ""
    counts: Counter[str] = Counter()
    cut_off: OutputLimitError | None = None
    for attempt in range(2):
        user = (
            asked
            if attempt == 0
            else asked
            + "\n\nYour previous answer was not valid: "
            + problem
            + "\nAnswer again with a single JSON object and nothing else."
        )
        response = caller.call(
            ModelRequest(
                model=model,
                messages=(
                    Message(role=MessageRole.SYSTEM, content=prompt.text),
                    Message(role=MessageRole.USER, content=user),
                ),
                timeout_seconds=TIMEOUT_SECONDS,
                temperature=0.0,
                max_output_tokens=max_output_tokens,
            ),
            actor=ACTOR,
            prompt_version=prompt.version,
            retry_reason=retry_reason(attempt, cut_off),
        )
        try:
            text = complete_text(response)
        except OutputLimitError as error:
            problem, cut_off = str(error), error
            continue
        cut_off = None
        try:
            claim_slots, evidence = _check(claim, texts, text, counts)
        except _Problem as error:
            problem = str(error)
            continue
        return Scope(
            pairs=tuple(
                ScopedPair(
                    source_id=pair.source_id,
                    passage_id=pair.passage_id,
                    claim_slots=claim_slots,
                    evidence_slots=slots,
                    relations=relations,
                    flags=compare_slots(claim_slots, slots, relations, claim_text=claim),
                    ignored_relations=ignored,
                )
                for pair, (slots, relations, ignored) in zip(chosen, evidence, strict=True)
            ),
            normalised=dict(sorted(counts.items())),
        )
    if cut_off is not None:
        raise cut_off
    raise ScopeAssessmentError(
        f"the slot templates failed the checks of RFC-001 S4 twice: {problem}"
    )
