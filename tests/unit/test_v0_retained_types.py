"""Gold v0 after the first audit (maintainer, 2026-11-30); synthetic items only.

Overgeneralisation, causal overreach and hedge removal are left out of v0.
The sample keeps the five retained types, and a second blind audit draws a
fixed number of each retained type, none of them an item of the first audit.
"""

import csv
import io
from pathlib import Path

import pytest
from synthetic_gold_corpus import synthetic_corpus

from utux.errors import GoldSetError
from utux.evalkit.audit import export_audit
from utux.evalkit.gold import Confirmation, GoldItem, PerturbationRecord
from utux.evalkit.perturb import PerturbationType, is_parent, make_child
from utux.evalkit.sample import (
    EXCLUDED_FROM_V0,
    V0_PERTURBATION_TYPES,
    SampleSizes,
    sample_v0,
)

RULES = {
    PerturbationType.UNCITED_ABSTRACT,
    PerturbationType.NUMBER_CHANGE,
    PerturbationType.METRIC_SWAP,
}
RETAINED = (
    PerturbationType.UNCITED_ABSTRACT,
    PerturbationType.NUMBER_CHANGE,
    PerturbationType.METRIC_SWAP,
    PerturbationType.DIRECTION,
    PerturbationType.MISSING_COMPARATOR,
)
EXCLUDED = (
    PerturbationType.HEDGE_REMOVAL,
    PerturbationType.CAUSAL,
    PerturbationType.OVERGENERALISATION,
)
LITE = "gemini-3.1-flash-lite"


@pytest.fixture
def corpus(tmp_path: Path) -> tuple[tuple[GoldItem, ...], dict[str, str]]:
    return synthetic_corpus(tmp_path)


def _children(items: tuple[GoldItem, ...]) -> tuple[GoldItem, ...]:
    """One synthetic child of every type for every verified parent."""
    children = []
    for parent in (i for i in items if is_parent(i)):
        for kind in PerturbationType:
            deterministic = kind in RULES
            children.append(
                make_child(
                    parent,
                    kind,
                    f"Synthetic claim of type {kind.value}.",
                    None,
                    Confirmation.DETERMINISTIC if deterministic else Confirmation.MODEL_CHECK,
                    model=None if deterministic else LITE,
                )
            )
    return tuple(children)


def test_the_retained_and_excluded_types_are_fixed() -> None:
    assert V0_PERTURBATION_TYPES == RETAINED
    assert tuple(EXCLUDED_FROM_V0) == EXCLUDED
    # Each exclusion keeps its reason (strategy, first audit).
    for kind in EXCLUDED:
        assert EXCLUDED_FROM_V0[kind]


def test_the_sample_takes_only_the_retained_types(
    corpus: tuple[tuple[GoldItem, ...], dict[str, str]],
) -> None:
    items, _ = corpus
    sizes = SampleSizes(scifact_per_status=1, sciclaimeval_ml_per_status=1, perturbations=50)
    drawn = sample_v0(items, _children(items), sizes, seed=11)
    kinds = {PerturbationType.of(i) for i in drawn.items} - {None}
    assert kinds
    assert kinds <= set(RETAINED)
    assert not kinds & set(EXCLUDED)


def test_the_sample_report_counts_types_and_the_items_left_out(
    corpus: tuple[tuple[GoldItem, ...], dict[str, str]],
) -> None:
    items, _ = corpus
    sizes = SampleSizes(scifact_per_status=1, sciclaimeval_ml_per_status=1, perturbations=50)
    report = sample_v0(items, _children(items), sizes, seed=11).report()
    types: dict[str, int] = {}
    for counts in report["by_split"].values():  # type: ignore[attr-defined]
        for kind, count in counts["type"].items():
            types[kind] = types.get(kind, 0) + count
    assert "imported" in types
    assert set(types) - {"imported"} <= {k.value for k in RETAINED}
    assert report["types"] == [k.value for k in RETAINED]
    # Children of chosen parents whose type is left out of v0, by type.
    left_out = report["left_out_by_type"]
    assert set(left_out) == {k.value for k in EXCLUDED}  # type: ignore[arg-type]
    assert all(n > 0 for n in left_out.values())  # type: ignore[attr-defined]


# The second, pre-registered audit ------------------------------------------------------


def _pool(items: tuple[GoldItem, ...]) -> tuple[GoldItem, ...]:
    return items + _children(items)


def test_the_second_audit_draws_per_type_and_nothing_else(
    corpus: tuple[tuple[GoldItem, ...], dict[str, str]],
) -> None:
    items, texts = corpus
    pool = _pool(items)
    sheet, key = export_audit(pool, texts, seed=5, types=RETAINED, per_type=2)
    by_id = {i.item_id: i for i in pool}
    drawn = [PerturbationType.of(by_id[item_id]) for item_id in key.values()]
    assert len(key) == 10
    assert sorted(k.value for k in drawn if k) == sorted(k.value for k in RETAINED for _ in "ab")
    rows = list(csv.DictReader(io.StringIO(sheet)))
    assert [row["row"] for row in rows] == [f"r{n:02d}" for n in range(1, 11)]
    assert all(row["status"] == "" for row in rows)
    # The draw is fixed by the seed.
    assert export_audit(pool, texts, seed=5, types=RETAINED, per_type=2) == (sheet, key)


def test_the_second_audit_leaves_out_every_item_of_the_first(
    corpus: tuple[tuple[GoldItem, ...], dict[str, str]],
) -> None:
    items, texts = corpus
    pool = _pool(items)
    # Four parents give four children of each type; two of each are excluded.
    first = {
        c.item_id
        for kind in RETAINED
        for c in [i for i in pool if PerturbationType.of(i) is kind][:2]
    }
    _, key = export_audit(pool, texts, seed=5, types=RETAINED, per_type=2, exclude=first)
    assert len(key) == 10
    assert not set(key.values()) & first


def test_the_second_audit_refuses_a_type_with_too_few_items(
    corpus: tuple[tuple[GoldItem, ...], dict[str, str]],
) -> None:
    items, texts = corpus
    pool = _pool(items)
    with pytest.raises(GoldSetError, match="direction"):
        export_audit(pool, texts, seed=5, types=(PerturbationType.DIRECTION,), per_type=5)


def test_the_first_audits_draw_is_unchanged(
    corpus: tuple[tuple[GoldItem, ...], dict[str, str]],
) -> None:
    items, texts = corpus
    pool = _pool(items)
    _sheet, key = export_audit(pool, texts, seed=5, model_written=2, imported=1)
    assert len(key) == 3
    by_id = {i.item_id: i for i in pool}
    confirmations = [
        by_id[i].hidden.confirmation
        for i in key.values()
        if isinstance(by_id[i].hidden, PerturbationRecord)
    ]
    assert confirmations == [Confirmation.MODEL_CHECK] * 2
