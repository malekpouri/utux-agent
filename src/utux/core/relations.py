"""Relations between result records, and how their values are shown (M3-10).

The analyst proposes which records to relate and never says what the relation
is. Code decides it from the records, and writes the sentence from a fixed
template. So no model output decides what follows from the results, and no
template says "significant", "better" or "outperforms".

- **Comparable.** Related records share their execution, unit, dataset and
  split, and measure the same thing: two metrics that the numeric check knows
  as different are not related, nor is a spread (a standard deviation) and a
  mean. Otherwise the relation is refused, with its reason.
- **compare** (two records): the greater one is named only when the
  difference is larger than the two tolerances together. Else the sentence
  says that there is no difference beyond the tolerance.
- **difference** (three records): the third is the first minus the second,
  within the largest of the three tolerances; else it is refused.
- **share** (two or more counts): the first is all, or none, of what the
  counts cover. For counts of folds of a k-fold split they must cover all k.

**Shown values.** A value has the decimals its tolerance implies, at most
four, or four significant digits for a small one. When a difference is not the
difference of the numbers shown, all three get one more decimal, and never
more: further digits would claim a precision that the tolerance denies
(maintainer, 2027-01-01). If they still do not add up, `ROUNDING_NOTE` says
why, once. Only two values that differ beyond their tolerances and would look
equal get the decimals that tell them apart. A whole number whose tolerance is
0, such as a count, is shown without decimals.
"""

import math
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from itertools import combinations, permutations
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from utux.schemas.claim_ledger import ClaimRelation, RelationKind
from utux.schemas.result_record import ResultRecord
from utux.verification.numeric import known_metrics, sentence_spans

DIMENSIONLESS_UNITS = frozenset({"score", "ratio", "fraction", "dimensionless", "1", "count"})
"""Units that are not shown after a value."""

MAX_DECIMALS = 4
"""The most decimals a tolerance alone gives a value of 0.001 or more."""
MAX_ADDED = 8
"""The most decimals added to tell two values apart that must not look equal."""
ROUNDING_NOTE = "Differences are computed before rounding."
"""What a text says once when a difference is not that of the numbers it shows."""
_SPREAD = frozenset({"std", "sd", "stdev", "se", "sem", "var", "variance", "deviation", "error"})
_FOLDS = re.compile(r"^(?:cv[-_ ]?(\d+)|(\d+)[-_ ]?fold(?:[-_ ]cv)?)$", flags=re.IGNORECASE)


# Shown values


def _is_whole(record: ResultRecord) -> bool:
    return record.tolerance == 0 and float(record.value).is_integer()


def _decimals(record: ResultRecord) -> int:
    """The decimals of one value by itself."""
    size = abs(record.value)
    most = MAX_DECIMALS
    if 0 < size < 0.001:
        most = 3 - math.floor(math.log10(size))
    if record.tolerance <= 0:
        return most
    return min(most, max(0, math.ceil(-math.log10(2 * record.tolerance) - 1e-9)))


def _same_setting(records: Sequence[ResultRecord]) -> bool:
    return len({(r.run_id, r.unit, r.dataset, r.split) for r in records}) == 1


def _is_difference(first: ResultRecord, second: ResultRecord, third: ResultRecord) -> bool:
    """Whether the third value is exactly the first minus the second."""
    size = max(abs(first.value), abs(second.value))
    return abs(first.value - second.value - third.value) <= 1e-9 * max(size, 1e-300)


def _beyond_tolerance(first: ResultRecord, second: ResultRecord) -> bool:
    return abs(first.value - second.value) > first.tolerance + second.tolerance


def _adds_up(first: str, second: str, third: str) -> bool:
    return Decimal(first) - Decimal(second) == Decimal(third)


def shown_values(records: Sequence[ResultRecord]) -> dict[str, str]:
    """Each record's value as a text shows it, by record id."""
    decimals = {r.id: _decimals(r) for r in records if not _is_whole(r)}

    def shown(record: ResultRecord) -> str:
        if record.id not in decimals:
            return str(int(record.value))
        text = f"{record.value:.{decimals[record.id]}f}"
        # A tolerance of 0 says nothing of the decimals, so no zeros are added.
        return text.rstrip("0").rstrip(".") if record.tolerance == 0 and "." in text else text

    measured = [r for r in records if r.id in decimals]
    differences = [
        group
        for group in permutations(measured, 3)
        if group[2].value != 0 and _same_setting(group) and _is_difference(*group)
    ]
    pairs = [p for p in combinations(measured, 2) if _same_setting(p) and _beyond_tolerance(*p)]
    own = dict(decimals)
    changed = True
    while changed:
        changed = False
        for group in [*differences, *pairs]:
            values = [shown(r) for r in group]
            level = max(decimals[r.id] for r in group)
            if len(group) == 3:
                agree, added = _adds_up(*values), 1
            else:
                agree, added = Decimal(values[0]) != Decimal(values[1]), MAX_ADDED
            if agree or any(level + 1 > own[r.id] + added for r in group):
                continue
            decimals |= {r.id: level + 1 for r in group}
            changed = True
    return {r.id: shown(r) for r in records}


def rounding_note(related: Sequence["Related"], records: Sequence[ResultRecord]) -> str | None:
    """`ROUNDING_NOTE` if a stated difference is not that of the numbers shown, else None."""
    by_id = {r.id: r for r in records}
    shown = shown_values(records)
    for relation in related:
        if relation.kind is not RelationKind.DIFFERENCE:
            continue
        group = [by_id[i] for i in relation.records]
        if _is_difference(*group) and not _adds_up(*(shown[r.id] for r in group)):
            return ROUNDING_NOTE
    return None


def value_text(record: ResultRecord, shown: Mapping[str, str]) -> str:
    """A value with its unit and its record's marker."""
    unit = "" if record.unit in DIMENSIONLESS_UNITS else f" {record.unit}"
    return f"{shown[record.id]}{unit} [{record.id}]"


# The scope of the results


def unique(values: Sequence[str | None]) -> tuple[str, ...]:
    """The values that are given, once each, in order."""
    return tuple(dict.fromkeys(v for v in values if v is not None))


def _listed(names: Sequence[str]) -> str:
    if len(names) == 1:
        return names[0]
    return f"{', '.join(names[:-1])} and {names[-1]}"


def scope_text(records: Sequence[ResultRecord]) -> str:
    """What the results are about, in one sentence made from the records."""
    datasets = unique([r.dataset for r in records])
    splits = unique([r.split for r in records])
    models = unique([r.model for r in records])
    runs = unique([r.run_id for r in records])
    parts = [f"the {'dataset' if len(datasets) == 1 else 'datasets'} {_listed(datasets)}"]
    if splits:
        parts.append(f"the {'split' if len(splits) == 1 else 'splits'} {_listed(splits)}")
    if models:
        parts.append(f"the {'model' if len(models) == 1 else 'models'} {_listed(models)}")
    source = "one execution" if len(runs) == 1 else "more than one execution"
    return (
        f"The results support conclusions only about {', '.join(parts)}, "
        f"from {source} ({_listed(runs)})."
    )


def split_folds(split: str | None) -> int | None:
    """The folds a split's name states, such as 5 for `cv5`, or None."""
    found = _FOLDS.match(split or "")
    return None if found is None else int(found.group(1) or found.group(2))


# Proposals


class RelationProposal(BaseModel):
    """What the analyst proposes: which records to relate, never the outcome."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    relation: Literal["compare", "difference", "share"]
    records: Annotated[tuple[str, ...], Field(min_length=2, max_length=12)]

    @model_validator(mode="after")
    def _records_fit_the_relation(self) -> Self:
        wanted = {"compare": 2, "difference": 3}.get(self.relation)
        if wanted is not None and len(self.records) != wanted:
            raise ValueError(f"{self.relation} takes {wanted} records, not {len(self.records)}")
        if len(set(self.records)) != len(self.records):
            raise ValueError("a relation names each record once")
        return self


@dataclass(frozen=True)
class Related:
    """A relation that holds: what code found, and its sentence."""

    kind: RelationKind
    records: tuple[str, ...]
    sentence: str


@dataclass(frozen=True)
class Refused:
    """A proposal that code does not turn into a sentence, and why."""

    records: tuple[str, ...]
    reason: str


def _words(name: str) -> str:
    return " ".join(re.split(r"[_\s]+", name.strip()))


def _contains(text: str, part: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(part)}(?!\w)", text, flags=re.IGNORECASE) is not None


class _Names:
    """How records are named in a sentence, by their own fields only."""

    def __init__(self, records: Sequence[ResultRecord]) -> None:
        self.models = [_words(r.model) for r in records if r.model]

    def metric(self, record: ResultRecord) -> str:
        """The metric in words, without the record's own model when it holds it."""
        metric, model = _words(record.metric), _words(record.model or "")
        if model and _contains(metric, model):
            left = re.sub(rf"(?<!\w){re.escape(model)}(?!\w)", " ", metric, flags=re.IGNORECASE)
            return " ".join(left.split()) or metric
        return metric

    def of_other(self, record: ResultRecord) -> bool:
        """Whether the metric names a model that is not the record's own."""
        own = _words(record.model or "")
        metric = _words(record.metric)
        return any(m != own and _contains(metric, m) for m in self.models)

    def quantity(self, record: ResultRecord) -> str:
        metric = self.metric(record)
        if record.model is None or self.of_other(record):
            return f"the {metric}"
        return f"the {metric} of {_words(record.model)}"

    def place(self, records: Sequence[ResultRecord]) -> str:
        """Where the records come from, and the model of those that name another's."""
        first = records[0]
        split = "" if first.split is None else f" (split {first.split})"
        models = unique([_words(r.model) for r in records if r.model and self.of_other(r)])
        about = f", for {_listed(models)}" if models else ""
        return f"On the dataset {first.dataset}{split}{about}, "


def _not_comparable(records: Sequence[ResultRecord]) -> str | None:
    fields: tuple[tuple[str, Callable[[ResultRecord], object]], ...] = (
        ("execution", lambda r: r.run_id),
        ("unit", lambda r: r.unit),
        ("dataset", lambda r: r.dataset),
        ("split", lambda r: r.split),
    )
    for name, value in fields:
        if len({value(r) for r in records}) > 1:
            return f"the records differ in their {name}"
    return None


def _measures(record: ResultRecord) -> tuple[frozenset[str], bool]:
    words = set(_words(record.metric).lower().split())
    return frozenset(known_metrics(record.metric)), bool(words & _SPREAD)


def _different_measures(first: ResultRecord, second: ResultRecord) -> bool:
    (one, one_spread), (two, two_spread) = _measures(first), _measures(second)
    return one_spread != two_spread or bool(one and two and not one & two)


def relate(
    proposal: RelationProposal, records: Sequence[ResultRecord], shown: Mapping[str, str]
) -> Related | Refused:
    """Decide a proposed relation from the records, and write its sentence.

    `records` are the project's current result records; the proposal's ids are
    among them.
    """
    by_id = {r.id: r for r in records}
    chosen = [by_id[i] for i in proposal.records]
    problem = _not_comparable(chosen)
    if problem is None and proposal.relation != "share" and _different_measures(*chosen[:2]):
        problem = "the records measure different things"
    if problem is not None:
        return Refused(proposal.records, problem)
    names = _Names(records)

    def value(record: ResultRecord) -> str:
        return value_text(record, shown)

    place = names.place(chosen)
    if proposal.relation == "compare":
        return _compared(chosen, names, place, value)
    if proposal.relation == "difference":
        return _difference(chosen, names, place, value)
    return _share(chosen, names, place, value)


def _compared(
    chosen: Sequence[ResultRecord],
    names: _Names,
    place: str,
    value: Callable[[ResultRecord], str],
) -> Related:
    high, low = sorted(chosen, key=lambda r: -r.value)
    if not _beyond_tolerance(high, low):
        first, second = chosen
        return Related(
            RelationKind.NO_DIFFERENCE,
            (first.id, second.id),
            f"{place}there is no difference beyond the tolerance between "
            f"{names.quantity(first)} and {names.quantity(second)}: {value(first)} against "
            f"{value(second)}.",
        )
    return Related(
        RelationKind.GREATER,
        (high.id, low.id),
        f"{place}{names.quantity(high)} was greater than {names.quantity(low)}: "
        f"{value(high)} against {value(low)}.",
    )


def _difference(
    chosen: Sequence[ResultRecord],
    names: _Names,
    place: str,
    value: Callable[[ResultRecord], str],
) -> Related | Refused:
    first, second, third = chosen
    allowed = max(r.tolerance for r in chosen)
    exact = _is_difference(first, second, third)
    if not exact and abs(first.value - second.value - third.value) > allowed:
        return Refused(
            tuple(r.id for r in chosen), f"{third.id} is not {first.id} minus {second.id}"
        )
    return Related(
        RelationKind.DIFFERENCE,
        tuple(r.id for r in chosen),
        # The record's own model comes first: the names of the two models alone
        # would read as a number of another record.
        f"{place}{names.quantity(third)} was {value(third)}, the difference between "
        f"{names.quantity(first)}, {value(first)}, and {names.quantity(second)}, {value(second)}.",
    )


def _share(
    chosen: Sequence[ResultRecord],
    names: _Names,
    place: str,
    value: Callable[[ResultRecord], str],
) -> Related | Refused:
    ids = tuple(r.id for r in chosen)
    part, *rest = chosen
    if any(not float(r.value).is_integer() or r.value < 0 for r in chosen):
        return Refused(ids, "the records are not counts")
    total = sum(int(r.value) for r in chosen)
    unit = chosen[0].unit
    folds = split_folds(part.split)
    if unit in ("fold", "folds") and folds is not None and total != folds:
        return Refused(ids, f"the counts do not cover the folds of {part.split}")
    if total == 0 or 0 < part.value < total:
        return Refused(ids, f"{part.id} is neither all nor none of the counts")
    counted = "cases" if unit in DIMENSIONLESS_UNITS else unit
    everything = part.value == total
    others = _listed([f"{value(r)} for the {names.metric(r)}" for r in rest])
    start = f"all the {counted}" if everything else f"none of the {counted}"
    return Related(
        RelationKind.ALL if everything else RelationKind.NONE,
        ids,
        f"{place}{start} counted belong to the {names.metric(part)}: {value(part)}, with {others}.",
    )


# Sentences that code wrote

_RECORD_MARKER = re.compile(r"\[(R[0-9]{3,})\]")


def stated_relations(text: str, records: Sequence[ResultRecord]) -> dict[str, ClaimRelation]:
    """The sentences of a text that code would write from the records, with their relations.

    Each candidate is computed again from the records that its markers name,
    and only the very same sentence counts. So a sentence that a person or a
    model changed, or whose records changed since, is not one of them.
    """
    by_id = {r.id: r for r in records}
    found: dict[str, ClaimRelation] = {}
    for start, end in sentence_spans(text):
        sentence = " ".join(text[start:end].split()).removeprefix("- ")
        ids = tuple(dict.fromkeys(_RECORD_MARKER.findall(sentence)))
        if not 2 <= len(ids) <= 12 or not set(ids) <= by_id.keys():
            continue
        # The names and the shown values are those of the execution's own records.
        own = [r for r in records if r.run_id == by_id[ids[0]].run_id]
        shown = shown_values(own)
        proposals = [("share", ids)]
        if len(ids) == 2:
            proposals.append(("compare", ids))
        if len(ids) == 3:
            # The template names the difference first.
            proposals.append(("difference", (ids[1], ids[2], ids[0])))
        for kind, chosen in proposals:
            if not set(chosen) <= shown.keys():
                continue
            proposal = RelationProposal.model_validate({"relation": kind, "records": chosen})
            related = relate(proposal, own, shown)
            if isinstance(related, Related) and related.sentence == sentence:
                found[sentence] = ClaimRelation(kind=related.kind, records=related.records)
    return found
