"""The maintainer's blind audit of gold v0 (M0-15c, gold v0 strategy, section 8).

`export_audit` draws 30 items by a fixed seed: 20 of the model-written types
(`confirmation: model_check`) and 10 imported items. It writes them as a
sheet with the claim, the evidence and an empty status column, and no item
id, origin, constructed label or flag. A separate key maps each row to its
item; the maintainer does not need to open it.

`score_audit` reads the filled sheet and computes Cohen's kappa between the
maintainer's statuses and the constructed ones. A kappa below 0.6, or one
that cannot be computed, is flagged: it triggers a review of the mapping. A
perturbation the maintainer agrees with becomes `confirmation: audit`, with
the maintainer's pseudonymous id. No label is ever changed.
"""

import csv
import io
import json
import random
from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from utux.errors import DOCUMENT_FIELD, ContractValidationError, GoldSetError, Problem
from utux.evalkit.agreement import cohens_kappa
from utux.evalkit.gold import Confirmation, GoldItem, GoldStatus, Origin, PerturbationRecord
from utux.evalkit.perturb import PerturbationType, evidence_text
from utux.schemas.text_io import read_contract_text

AUDIT_COLUMNS = ("row", "claim", "evidence", "status")
KAPPA_FLOOR = 0.6
"""Below this kappa the label mapping is reviewed (maintainer, 2026-11-22)."""
MODEL_WRITTEN = 20
IMPORTED = 10
SECOND_AUDIT_PER_TYPE = 3
"""Items of each retained type in the second, pre-registered audit
(maintainer, 2026-11-30; gold v0 strategy, section 8)."""


def _confirmation(item: GoldItem) -> Confirmation | None:
    return item.hidden.confirmation if isinstance(item.hidden, PerturbationRecord) else None


def export_audit(
    items: Sequence[GoldItem],
    texts: Mapping[str, str],
    *,
    seed: int,
    model_written: int = MODEL_WRITTEN,
    imported: int = IMPORTED,
    types: Sequence[PerturbationType] | None = None,
    per_type: int = SECOND_AUDIT_PER_TYPE,
    exclude: Collection[str] = (),
) -> tuple[str, dict[str, str]]:
    """The blind sheet, as CSV, and the key from row to item id.

    Without `types`, it draws `model_written` items of `confirmation:
    model_check` and `imported` imported items, as the first audit did.
    With `types`, it draws `per_type` items of each of these perturbation
    types and nothing else, as the second, pre-registered audit does. Items
    whose ids are in `exclude`, those of an earlier audit, are never drawn.

    Raises:
        GoldSetError: There are too few items of a kind or a type.
    """
    left = [i for i in items if i.item_id not in set(exclude)]
    rng = random.Random(seed)
    if types is not None:
        picked: list[GoldItem] = []
        for kind in types:
            pool = sorted(
                (i for i in left if PerturbationType.of(i) is kind), key=lambda i: i.item_id
            )
            if len(pool) < per_type:
                raise GoldSetError(
                    f"only {len(pool)} {kind.value} items can be drawn; the audit needs {per_type}"
                )
            picked += rng.sample(pool, per_type)
        rng.shuffle(picked)
        return _sheet(picked, texts)
    checked = sorted(
        (i for i in left if _confirmation(i) is Confirmation.MODEL_CHECK), key=lambda i: i.item_id
    )
    public = sorted((i for i in left if i.origin is Origin.PUBLIC), key=lambda i: i.item_id)
    if len(checked) < model_written:
        raise GoldSetError(
            f"only {len(checked)} items have confirmation model_check; the audit needs "
            f"{model_written}"
        )
    if len(public) < imported:
        raise GoldSetError(f"only {len(public)} imported items; the audit needs {imported}")
    picked = rng.sample(checked, model_written) + rng.sample(public, imported)
    rng.shuffle(picked)
    return _sheet(picked, texts)


def _sheet(picked: Sequence[GoldItem], texts: Mapping[str, str]) -> tuple[str, dict[str, str]]:
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=list(AUDIT_COLUMNS), lineterminator="\n")
    writer.writeheader()
    key: dict[str, str] = {}
    for number, item in enumerate(picked, start=1):
        row = f"r{number:02d}"
        claim = item.claims[0]
        evidence = "\n---\n".join(evidence_text(pair, texts) for pair in claim.pairs)
        writer.writerow({"row": row, "claim": item.text_unit, "evidence": evidence, "status": ""})
        key[row] = item.item_id
    return out.getvalue(), key


def read_audit_key(path: Path) -> dict[str, str]:
    """The key that `export_audit` wrote: a JSON object from row to item id.

    Raises:
        ContractValidationError: The file cannot be read, or is not a key.
    """
    text = read_contract_text(path)
    try:
        key = json.loads(text)
    except ValueError:
        key = None
    if not isinstance(key, dict) or not all(
        isinstance(row, str) and isinstance(item_id, str) for row, item_id in key.items()
    ):
        problem = Problem(
            DOCUMENT_FIELD, "the key must be a JSON object from row to item id", "not_an_audit_key"
        )
        raise ContractValidationError(str(path), (problem,))
    return key


@dataclass(frozen=True)
class AuditResult:
    """The audit's agreement, and the items with the confirmed ones upgraded."""

    kappa: float | None
    agreed: int
    disagreed: int
    below_floor: bool
    upgraded: tuple[str, ...]
    items: tuple[GoldItem, ...]

    def report(self) -> dict[str, object]:
        """Counts and kappa only."""
        return {
            "rows": self.agreed + self.disagreed,
            "agreed": self.agreed,
            "disagreed": self.disagreed,
            "cohens_kappa": self.kappa,
            "kappa_floor": KAPPA_FLOOR,
            "below_floor": self.below_floor,
            "upgraded_to_audit": len(self.upgraded),
        }


def _answers(sheet: str, key: Mapping[str, str]) -> dict[str, str]:
    """The maintainer's status for each row of the filled sheet.

    Raises:
        GoldSetError: The sheet does not match the key, or a status is
            missing or not one of the four statuses.
    """
    reader = csv.DictReader(io.StringIO(sheet))
    if tuple(reader.fieldnames or ()) != AUDIT_COLUMNS:
        raise GoldSetError(f"the sheet's columns must be {', '.join(AUDIT_COLUMNS)}")
    answers: dict[str, str] = {}
    statuses = {status.value for status in GoldStatus}
    for row in reader:
        answer = (row.get("status") or "").strip().lower()
        if answer not in statuses:
            raise GoldSetError(
                f"row {row.get('row')}: the status must be one of {', '.join(sorted(statuses))}"
            )
        answers[str(row.get("row"))] = answer
    if set(answers) != set(key):
        raise GoldSetError("the sheet's rows do not match the key")
    return answers


def score_audit(
    items: Sequence[GoldItem], key: Mapping[str, str], sheet: str, *, annotator: str
) -> AuditResult:
    """Score the filled sheet against the constructed labels.

    Raises:
        GoldSetError: The sheet does not match the key, or a status is
            missing or not one of the four statuses.
    """
    answers = _answers(sheet, key)
    statuses = {status.value for status in GoldStatus}
    by_id = {item.item_id: item for item in items}
    pairs = [(answers[row], by_id[item_id].claims[0].status.value) for row, item_id in key.items()]
    kappa = cohens_kappa(pairs, sorted(statuses))
    confirmed = {
        item_id
        for row, item_id in key.items()
        if answers[row] == by_id[item_id].claims[0].status.value
        and _confirmation(by_id[item_id]) is Confirmation.MODEL_CHECK
    }
    upgraded_items = []
    for item in items:
        if item.item_id in confirmed and isinstance(item.hidden, PerturbationRecord):
            hidden = PerturbationRecord.model_validate(
                {
                    **item.hidden.model_dump(),
                    "confirmation": Confirmation.AUDIT,
                    "confirmed_by": annotator,
                }
            )
            item = item.model_copy(update={"hidden": hidden})
        upgraded_items.append(item)
    agreed = sum(1 for mine, theirs in pairs if mine == theirs)
    return AuditResult(
        kappa=kappa,
        agreed=agreed,
        disagreed=len(pairs) - agreed,
        below_floor=kappa is None or kappa < KAPPA_FLOOR,
        upgraded=tuple(sorted(confirmed)),
        items=tuple(upgraded_items),
    )


@dataclass(frozen=True)
class AuditRow:
    """One row of the filled sheet: where its item came from, and both statuses."""

    row: str
    origin: str
    kind: str
    constructed: str
    annotator: str

    @property
    def agrees(self) -> bool:
        """Whether the annotator gave the constructed status."""
        return self.constructed == self.annotator


def _kind(item: GoldItem) -> str:
    """The perturbation type of a perturbed item, the dataset of an imported one."""
    kind = PerturbationType.of(item)
    if kind is not None:
        return kind.value
    if item.provenance is not None:
        return item.provenance.dataset.value
    return item.origin.value


@dataclass(frozen=True)
class AuditBreakdown:
    """The audit's rows and their agreement, for reading before a mapping decision.

    It holds statuses, origins and types only, never a claim or evidence text.
    """

    rows: tuple[AuditRow, ...]

    STATUSES = tuple(status.value for status in GoldStatus)
    """The order of the confusion matrix's rows and columns."""

    @property
    def agreed(self) -> int:
        """The rows where the annotator gave the constructed status."""
        return sum(1 for row in self.rows if row.agrees)

    def _agreement(self, group: str) -> dict[str, tuple[int, int]]:
        total = Counter(getattr(row, group) for row in self.rows)
        agreed = Counter(getattr(row, group) for row in self.rows if row.agrees)
        return {name: (agreed[name], total[name]) for name in sorted(total)}

    def by_kind(self) -> dict[str, tuple[int, int]]:
        """Agreed and all rows per perturbation type, or dataset for imported items."""
        return self._agreement("kind")

    def by_origin(self) -> dict[str, tuple[int, int]]:
        """Agreed and all rows per origin."""
        return self._agreement("origin")

    def confusion(self) -> list[list[int]]:
        """Counts with the constructed status as row and the annotator's as column."""
        index = {status: n for n, status in enumerate(self.STATUSES)}
        matrix = [[0] * len(self.STATUSES) for _ in self.STATUSES]
        for row in self.rows:
            matrix[index[row.constructed]][index[row.annotator]] += 1
        return matrix

    def lines(self) -> list[str]:
        """The breakdown as lines of text: rows, agreement, the confusion matrix."""
        width = max(len(status) for status in self.STATUSES)
        kinds = max([len("type"), *(len(row.kind) for row in self.rows)])
        out = [
            "Rows (row, origin, type, constructed, annotator):",
            *(
                f"{row.row}  {row.origin:<9}  {row.kind:<{kinds}}  {row.constructed:<{width}}  "
                f"{row.annotator:<{width}}  {'agree' if row.agrees else 'disagree'}"
                for row in self.rows
            ),
            "",
            "Agreement by type (agreed/rows):",
            *(f"  {name:<{kinds}}  {a}/{n}" for name, (a, n) in self.by_kind().items()),
            "",
            "Agreement by origin (agreed/rows):",
            *(f"  {name:<9}  {a}/{n}" for name, (a, n) in self.by_origin().items()),
            f"  {'all':<9}  {self.agreed}/{len(self.rows)}",
            "",
            "Confusion (rows: constructed status; columns: annotator's status):",
            f"  {'':<{width}}  " + "  ".join(f"{status:>{width}}" for status in self.STATUSES),
            *(
                f"  {status:<{width}}  " + "  ".join(f"{count:>{width}}" for count in counts)
                for status, counts in zip(self.STATUSES, self.confusion(), strict=True)
            ),
        ]
        return out


def audit_breakdown(
    items: Sequence[GoldItem], key: Mapping[str, str], sheet: str
) -> AuditBreakdown:
    """Break the filled sheet down by row, type, origin and status. It changes nothing.

    Raises:
        GoldSetError: The sheet does not match the key, a status is missing
            or unknown, or the key names an item that is not in the release.
    """
    answers = _answers(sheet, key)
    by_id = {item.item_id: item for item in items}
    missing = sorted(item_id for item_id in key.values() if item_id not in by_id)
    if missing:
        raise GoldSetError(f"the key names items that are not in the release: {', '.join(missing)}")
    rows = []
    for row in sorted(key, key=lambda name: (len(name), name)):
        item = by_id[key[row]]
        rows.append(
            AuditRow(
                row=row,
                origin=item.origin.value,
                kind=_kind(item),
                constructed=item.claims[0].status.value,
                annotator=answers[row],
            )
        )
    return AuditBreakdown(tuple(rows))
