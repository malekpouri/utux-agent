"""The gold v0 sample and its splits (M0-15c, gold v0 strategy, section 9).

The sample is drawn by a fixed, recorded seed:

- 150 SciFact items, 50 of each status (`verified`, `contradicted`,
  `insufficient_evidence`);
- 100 SciClaimEval ML items, 50 `verified` and 50 `contradicted`;
- about 50 perturbations whose parents are in the sample, ML first where the
  type allows, at most 10 uncited abstracts.

The items are split into `dev` and `test` by source group with
`assign_splits`; a perturbation goes with its parent (RFC-002, section 6).
Reports hold counts only.
"""

import random
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from utux.errors import GoldSetError
from utux.evalkit.annotation import with_splits
from utux.evalkit.gold import (
    Domain,
    GoldItem,
    GoldStatus,
    Origin,
    PerturbationRecord,
    PublicDataset,
    read_gold_release,
)
from utux.evalkit.perturb import MAX_UNCITED, PerturbationType
from utux.evalkit.splits import assign_splits

DEV_SHARE = 0.3
"""The share of items in `dev` (RFC-002, section 6)."""

V0_PERTURBATION_TYPES = (
    PerturbationType.UNCITED_ABSTRACT,
    PerturbationType.NUMBER_CHANGE,
    PerturbationType.METRIC_SWAP,
    PerturbationType.DIRECTION,
    PerturbationType.MISSING_COMPARATOR,
)
"""The perturbation types of gold v0, after the first audit (maintainer,
2026-11-30; gold v0 strategy, section 8)."""

EXCLUDED_FROM_V0: Mapping[PerturbationType, str] = {
    PerturbationType.HEDGE_REMOVAL: "where the evidence shows exceptions, removing the hedge "
    "makes the claim overreach, so the constructed verified does not hold",
    PerturbationType.CAUSAL: "where the evidence is a controlled experiment or an ablation, "
    "causal language is legitimate, so the construction does not create the error",
    PerturbationType.OVERGENERALISATION: "the widened claim was still supported, so the "
    "construction did not create the error",
}
"""The types left out of gold v0, with the reasons of the first audit's
adjudication (maintainer, 2026-11-30)."""


@dataclass(frozen=True)
class SampleSizes:
    """How many items of each kind the sample takes."""

    scifact_per_status: int = 50
    sciclaimeval_ml_per_status: int = 50
    perturbations: int = 50
    max_uncited: int = MAX_UNCITED


_SCIFACT_STATUSES = (
    GoldStatus.VERIFIED,
    GoldStatus.CONTRADICTED,
    GoldStatus.INSUFFICIENT_EVIDENCE,
)
_SCICLAIMEVAL_STATUSES = (GoldStatus.VERIFIED, GoldStatus.CONTRADICTED)


def _dataset(item: GoldItem) -> PublicDataset | None:
    return item.provenance.dataset if item.provenance is not None else None


def select_imported(
    items: Sequence[GoldItem], sizes: SampleSizes, *, seed: int
) -> tuple[GoldItem, ...]:
    """The imported items of the sample, stratified by dataset and status.

    Raises:
        GoldSetError: A stratum has fewer items than the sample needs.
    """
    rng = random.Random(seed)
    public = sorted((i for i in items if i.origin is Origin.PUBLIC), key=lambda i: i.item_id)
    strata = [
        (PublicDataset.SCIFACT, None, status, sizes.scifact_per_status)
        for status in _SCIFACT_STATUSES
    ] + [
        (PublicDataset.SCICLAIMEVAL, Domain.ML, status, sizes.sciclaimeval_ml_per_status)
        for status in _SCICLAIMEVAL_STATUSES
    ]
    chosen: list[GoldItem] = []
    for dataset, domain, status, wanted in strata:
        pool = [
            i
            for i in public
            if _dataset(i) is dataset
            and (domain is None or i.domain is domain)
            and i.claims[0].status is status
        ]
        if len(pool) < wanted:
            raise GoldSetError(
                f"only {len(pool)} {dataset.value} items are {status.value}; the sample "
                f"needs {wanted}"
            )
        chosen += rng.sample(pool, wanted)
    return tuple(sorted(chosen, key=lambda i: i.item_id))


def read_perturbed(paths: Sequence[Path], *, allow_empty: bool) -> tuple[GoldItem, ...]:
    """The perturbed items of these files, as `perturb` wrote them.

    Raises:
        ContractValidationError: A file cannot be read, or an item is invalid.
        GoldSetError: A file holds no items and `allow_empty` is false. A
            failed run writes an empty file, and the sample must not pass
            over it silently (maintainer, 2026-11-30).
    """
    items: list[GoldItem] = []
    for path in paths:
        read = read_gold_release(path)
        if not read and not allow_empty:
            raise GoldSetError(
                f"{path} holds no items; check the run that wrote it, or pass --allow-empty "
                "to sample without them"
            )
        items += read
    return tuple(items)


def _parent(item: GoldItem) -> str | None:
    return item.hidden.source_item if isinstance(item.hidden, PerturbationRecord) else None


def select_perturbations(
    perturbed: Sequence[GoldItem],
    parents: Sequence[GoldItem],
    sizes: SampleSizes,
    *,
    seed: int,
    types: Sequence[PerturbationType] = V0_PERTURBATION_TYPES,
) -> tuple[GoldItem, ...]:
    """About `sizes.perturbations` children of the chosen parents, by type in turn.

    Only children of `types` are taken. Within each type, children of ML
    parents come first, each group in an order shuffled by `seed`. The
    uncited abstract is capped.
    """
    rng = random.Random(seed)
    chosen_ids = {p.item_id for p in parents}
    queues: dict[PerturbationType, list[GoldItem]] = {}
    # Every type is shuffled in turn, so that the draw of a type does not
    # depend on which other types are taken.
    for kind in PerturbationType:
        pool = sorted(
            (c for c in perturbed if PerturbationType.of(c) is kind and _parent(c) in chosen_ids),
            key=lambda c: c.item_id,
        )
        ml = [c for c in pool if c.domain is Domain.ML]
        others = [c for c in pool if c.domain is not Domain.ML]
        rng.shuffle(ml)
        rng.shuffle(others)
        queue = ml + others
        if kind is PerturbationType.UNCITED_ABSTRACT:
            queue = queue[: sizes.max_uncited]
        queues[kind] = queue
    for kind in PerturbationType:
        if kind not in types:
            queues[kind] = []
    picked: list[GoldItem] = []
    while len(picked) < sizes.perturbations and any(queues.values()):
        for kind in PerturbationType:
            if queues[kind] and len(picked) < sizes.perturbations:
                picked.append(queues[kind].pop(0))
    return tuple(sorted(picked, key=lambda c: c.item_id))


@dataclass(frozen=True)
class V0Sample:
    """The v0 items with their splits, and how they were drawn."""

    items: tuple[GoldItem, ...]
    seed: int
    dev_share: float
    sizes: SampleSizes
    types: tuple[PerturbationType, ...] = V0_PERTURBATION_TYPES
    left_out: Mapping[str, int] | None = None

    def report(self) -> dict[str, object]:
        """Counts only, per split: origin, status, domain, confirmation and model."""
        by_split: dict[str, dict[str, Counter[str]]] = {}
        for item in self.items:
            split = item.split.value if item.split is not None else "none"
            counts = by_split.setdefault(
                split,
                {
                    key: Counter()
                    for key in ("origin", "status", "domain", "confirmation", "model", "type")
                },
            )
            counts["origin"][item.origin.value] += 1
            counts["status"][item.claims[0].status.value] += 1
            counts["domain"][item.domain.value] += 1
            hidden = item.hidden
            confirmation = (
                hidden.confirmation.value if isinstance(hidden, PerturbationRecord) else "imported"
            )
            counts["confirmation"][confirmation] += 1
            # The model that wrote and checked an item; `rules` for a rule-made one.
            model = (
                (hidden.writer_model or "rules")
                if isinstance(hidden, PerturbationRecord)
                else "imported"
            )
            counts["model"][model] += 1
            kind = PerturbationType.of(item)
            counts["type"][kind.value if kind is not None else "imported"] += 1
        ml = sum(1 for i in self.items if i.domain is Domain.ML)
        return {
            "seed": self.seed,
            "dev_share": self.dev_share,
            "sizes": vars(self.sizes),
            "types": [kind.value for kind in self.types],
            "left_out_by_type": dict(sorted((self.left_out or {}).items())),
            "items": len(self.items),
            "ml_share": round(ml / len(self.items), 4) if self.items else None,
            "by_split": {
                split: {key: dict(sorted(c.items())) for key, c in counts.items()}
                for split, counts in sorted(by_split.items())
            },
        }


def sample_v0(
    imported: Sequence[GoldItem],
    perturbed: Sequence[GoldItem],
    sizes: SampleSizes,
    *,
    seed: int,
    dev_share: float = DEV_SHARE,
    types: Sequence[PerturbationType] = V0_PERTURBATION_TYPES,
) -> V0Sample:
    """Draw the v0 sample and split it by source group, all by `seed`.

    Only perturbations of `types` are taken; the children of chosen parents
    of any other type are counted as left out.

    Raises:
        GoldSetError: A stratum is too small, or the split fails.
    """
    parents = select_imported(imported, sizes, seed=seed)
    children = select_perturbations(perturbed, parents, sizes, seed=seed, types=types)
    chosen = {p.item_id for p in parents}
    left_out = Counter(
        kind.value
        for child in perturbed
        if (kind := PerturbationType.of(child)) is not None
        and kind not in types
        and _parent(child) in chosen
    )
    items = (*parents, *children)
    splits = assign_splits(items, dev_share=dev_share, seed=seed)
    return V0Sample(
        with_splits(items, splits), seed, dev_share, sizes, tuple(types), dict(left_out)
    )
