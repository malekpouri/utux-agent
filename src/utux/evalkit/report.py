"""The report of one dev run: `utux eval report` (M2-18).

The maintainer's decisions of 2026-12-19. The report reads what one dev run
of `utux eval verify` wrote, its record and its per-claim predictions, with
the frozen release it scored, and writes `report.md` beside the record:

- **Per-step scores:** S2's retrieval and selection, S3's and S5's
  agreement labels with their confusion tables, S4's scope flags, and S6's
  status with the headline metrics and their intervals.
- **Error groups**, each ranked by size: wrong statuses by (reference ->
  predicted), failures by reason, and pairs where S3 and S5 disagree. Each
  group gives up to `MAX_EXAMPLES` item ids, the lowest first.
- **Passage boundaries after a single capital letter**, such as an author's
  initial, over the source texts of the dev pairs: the known limitation of
  `passages@1` (`docs/passages.md`). Gold evidence spans are whole
  passages, so a boundary is never inside one; the count that matters is
  the boundaries at the edge of a reference passage, where a cut sentence
  can make a correct quote fail S2.

The report holds item ids and numbers only, never a claim or a source
text, so that it can be shared: SciFact texts are not redistributable. A
test evaluation is refused; it has no predictions in any case.
"""

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path

from utux.errors import EvaluationRefusedError, GoldSetError
from utux.evalkit.evaluation_record import (
    Configuration,
    EvaluationPrediction,
    EvaluationRecord,
    IntervalsPart,
    LabelScoresPart,
    PredictionPairPart,
    RatePart,
    RunPart,
    load_evaluation_record,
)
from utux.evalkit.gold import GoldClaim, GoldItem, GoldSplit, read_gold_release
from utux.evalkit.public import ensure_outside_git
from utux.evalkit.scoring import EVALUATION_FILE, PREDICTIONS_FILE, read_source_texts
from utux.schemas.claim_ledger import CheckedText, ClaimStatus, SourceLabel
from utux.sources.passages import split_passages
from utux.workspace.atomic import atomic_write_text
from utux.workspace.hashing import hash_file

REPORT_FILE = "report.md"
MAX_EXAMPLES = 5
"""The most item ids an error group shows, the lowest first."""
NO_LABEL = "none"

_RUN_NAME = re.compile(r"^(?P<configuration>[a-z0-9_]+)-r(?P<number>[1-9][0-9]*)$")
# The passage ends with a capital letter alone before its full stop: "J." or "(A.".
_SINGLE_CAPITAL = re.compile(r"(?:^|[^\w])[A-Z]\.$")
_WITH_S4 = (Configuration.FULL, Configuration.SAME_MODEL)
_HEADLINE = (
    ("false_verified_rate", "False-verified rate"),
    ("critical_miss_rate", "Critical miss rate"),
    ("verified_coverage", "Verified coverage"),
    ("review_load", "Review load"),
    ("failure_rate", "Failure rate"),
)
NOT_RUN = "Not run in this configuration."


# Passage boundaries ------------------------------------------------------------------------------


@dataclass(frozen=True)
class BoundaryCount:
    """Passage boundaries over the source texts of the dev pairs.

    Attributes:
        texts: Distinct source texts.
        boundaries: Boundaries between consecutive passages.
        single_capital: Those whose passage before ends with a single capital
            letter and a full stop.
        at_reference: Of those, the ones at the edge of a reference evidence
            passage of a pair on that text.
        item_ids: The items of those pairs, the lowest first, at most
            `MAX_EXAMPLES`.
    """

    texts: int
    boundaries: int
    single_capital: int
    at_reference: int
    item_ids: tuple[str, ...]


def single_capital_boundaries(items: Iterable[GoldItem], texts: Mapping[str, str]) -> BoundaryCount:
    """Count the passage boundaries after a single capital letter in the items' pair texts."""
    kinds: dict[str, CheckedText] = {}
    references: dict[str, dict[tuple[int, int], set[str]]] = {}
    for item in items:
        for claim in item.claims:
            for pair in claim.pairs:
                kinds.setdefault(pair.text_hash, pair.checked_text)
                spans = references.setdefault(pair.text_hash, {})
                for span in pair.evidence_spans:
                    spans.setdefault(span.offsets, set()).add(item.item_id)
    boundaries = single = at_reference = 0
    found: set[str] = set()
    for text_hash, kind in kinds.items():
        passages = split_passages(texts[text_hash], kind)
        spans = references[text_hash]
        for before, after in pairwise(passages):
            boundaries += 1
            if _SINGLE_CAPITAL.search(before.text.rstrip()) is None:
                continue
            single += 1
            touched = spans.get(before.offsets, set()) | spans.get(after.offsets, set())
            if touched:
                at_reference += 1
                found |= touched
    return BoundaryCount(
        len(kinds), boundaries, single, at_reference, tuple(sorted(found)[:MAX_EXAMPLES])
    )


# Formatting --------------------------------------------------------------------------------------


def _number(value: float | None) -> str:
    return "undefined" if value is None else f"{value:.4g}"


def _row(cells: Iterable[object]) -> str:
    return "| " + " | ".join(str(cell) for cell in cells) + " |"


def _table(header: Sequence[str], rows: Iterable[Sequence[object]]) -> list[str]:
    return [_row(header), _row("---" for _ in header), *(_row(row) for row in rows)]


def _rate(rate: RatePart) -> str:
    return f"{rate.numerator}/{rate.denominator}"


def _label_table(scores: LabelScoresPart) -> list[str]:
    lines = [f"Macro-F1: {_number(scores.macro_f1)}", ""]
    lines += _table(
        ("Label", "Precision", "Recall", "F1", "TP", "FP", "FN"),
        (
            (label, _number(s.precision), _number(s.recall), _number(s.f1), s.tp, s.fp, s.fn)
            for label, s in scores.per_label.items()
        ),
    )
    return lines


def _confusion(
    corner: str,
    labels: Sequence[str],
    pairs: Sequence[tuple[str, str]],
    *,
    columns: Sequence[str] | None = None,
) -> list[str]:
    """Rows are the reference labels; columns the predicted ones, by default with `none`."""
    columns = [*labels, NO_LABEL] if columns is None else list(columns)
    counts = {(r, p): 0 for r in labels for p in columns}
    for reference, predicted in pairs:
        counts[(reference, predicted)] = counts.get((reference, predicted), 0) + 1
    rows = [[reference, *(counts[(reference, p)] for p in columns)] for reference in labels]
    return _table((corner, *columns), rows)


def _interval(intervals: IntervalsPart | None, kind: str) -> str:
    if intervals is None:
        return ""
    if kind == "exact":
        exact = intervals.exact
        return "" if exact is None else f"[{exact.lower:.4g}, {exact.upper:.4g}]"
    boot = intervals.bootstrap
    if boot.lower is None or boot.upper is None:
        return "undefined"
    return f"[{boot.lower:.4g}, {boot.upper:.4g}]"


@dataclass
class _Group:
    count: int = 0
    items: set[str] | None = None

    def add(self, item_id: str) -> None:
        self.count += 1
        self.items = (self.items or set()) | {item_id}


def _groups(header: str, groups: Mapping[str, _Group], unit: str) -> list[str]:
    if not groups:
        return ["None."]
    ranked = sorted(groups.items(), key=lambda entry: (-entry[1].count, entry[0]))
    return _table(
        (header, unit, f"Item ids (up to {MAX_EXAMPLES}, lowest first)"),
        (
            (key, group.count, ", ".join(sorted(group.items or ())[:MAX_EXAMPLES]))
            for key, group in ranked
        ),
    )


# The report --------------------------------------------------------------------------------------


def _read_predictions(path: Path) -> list[EvaluationPrediction]:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise EvaluationRefusedError(f"{path} cannot be read: {error}") from error
    return [
        EvaluationPrediction.from_json(line, f"{path}:{number}")
        for number, line in enumerate(text.splitlines(), start=1)
        if line.strip()
    ]


def _run_part(record: EvaluationRecord, run: str) -> tuple[Configuration, RunPart]:
    match = _RUN_NAME.fullmatch(run)
    configuration: Configuration | None = None
    if match is not None:
        try:
            configuration = Configuration(match["configuration"])
        except ValueError:
            configuration = None
    part = record.configurations.get(configuration) if configuration is not None else None
    found = (
        [r for r in part.runs if r.run == int(match["number"])]
        if part is not None and match is not None
        else []
    )
    if configuration is None or not found:
        names = sorted(
            f"{c.value}-r{r.run}" for c, p in record.configurations.items() for r in p.runs
        )
        raise EvaluationRefusedError(
            f"the evaluation has no run {run}; its runs are {', '.join(names) or 'none'}"
        )
    return configuration, found[0]


def write_dev_report(evaluation: Path, *, gold: Path, sources: Path, run: str = "full-r1") -> Path:
    """Write `report.md` for one dev run of an evaluation, and return its path.

    Args:
        evaluation: The evaluation's directory, `<out>/ev-NNNN`.
        gold: The frozen release the evaluation scored.
        sources: The directory of the release's source texts, `<hash>.txt`.
        run: The run, `<configuration>-r<number>`, as its directory is named.

    Raises:
        EvaluationRefusedError: The evaluation is not on the dev split, has
            no such run, or the run has no predictions.
        GoldSetError: The release is not the one the evaluation scored, a
            source text is missing or wrong, the predictions do not match the
            release's dev claims, or the directory is in a git work tree.
        ContractValidationError: The record or a prediction breaks its contract.
    """
    record = load_evaluation_record(evaluation / EVALUATION_FILE)
    if record.split is not GoldSplit.DEV:
        raise EvaluationRefusedError(
            "a report is written for a dev run only; a test look writes numbers only"
        )
    ensure_outside_git(evaluation)
    configuration, part = _run_part(record, run)
    predictions_path = evaluation / "runs" / run / PREDICTIONS_FILE
    if not predictions_path.is_file():
        raise EvaluationRefusedError(f"the run {run} has no {PREDICTIONS_FILE}")
    if hash_file(gold) != record.release.content_hash:
        raise GoldSetError(
            f"{gold.name} is not the release the evaluation scored: its content hash differs "
            f"from {record.release.content_hash}"
        )
    predictions = {p.claim_id: p for p in _read_predictions(predictions_path)}
    items = sorted(
        (item for item in read_gold_release(gold) if item.split is GoldSplit.DEV),
        key=lambda item: item.item_id,
    )
    claims = {claim.claim_id: (item, claim) for item in items for claim in item.claims}
    if set(claims) != set(predictions):
        raise GoldSetError("the run's predictions do not match the release's dev claims")
    texts = read_source_texts(items, sources)
    lines = _report(record, configuration, part, run, items, predictions, texts)
    path = evaluation / REPORT_FILE
    atomic_write_text(path, "\n".join(lines) + "\n")
    return path


def _report(
    record: EvaluationRecord,
    configuration: Configuration,
    part: RunPart,
    run: str,
    items: Sequence[GoldItem],
    predictions: Mapping[str, EvaluationPrediction],
    texts: Mapping[str, str],
) -> list[str]:
    scored = [(item, c) for item in items for c in item.claims if not c.ambiguous]
    ambiguous = sum(1 for item in items for c in item.claims if c.ambiguous)
    models = record.configurations[configuration].models
    lines = [
        f"# Dev report: {record.evaluation_id}, run {run}",
        "",
        f"Release: {record.release.file} ({record.release.content_hash}), gold version "
        f"{record.release.gold_version}. Split: dev. Protocol: {record.protocol}.",
        "",
        "Prompts: "
        + ", ".join(f"{step} {version}" for step, version in record.prompt_versions.items())
        + ". Models: "
        + ", ".join(f"{step} {model}" for step, model in models.items())
        + ".",
        "",
        "Item ids only: this report holds no claim or source text, so that it can be "
        "shared (SciFact texts are not redistributable).",
        "",
        f"Claims: {len(scored)} scored, {ambiguous} ambiguous left out.",
        "",
        "## Per-step scores",
        "",
    ]
    lines += _per_step(configuration, part, scored, predictions)
    lines += ["", "## Error groups", ""]
    lines += _error_groups(part, scored, predictions)
    count = single_capital_boundaries(items, texts)
    lines += [
        "",
        "## Passage boundaries after a single capital letter",
        "",
        "Over the source texts of the dev pairs, split by `passages@1`. Gold evidence spans "
        "are whole passages, so the boundaries that matter are those at the edge of a "
        "reference passage: there a cut sentence can make a correct quote fail S2.",
        "",
        *_table(
            ("Texts", "Boundaries", "After a single capital letter", "At a reference passage"),
            [(count.texts, count.boundaries, count.single_capital, count.at_reference)],
        ),
        "",
        "Items with a reference passage at such a boundary "
        f"(up to {MAX_EXAMPLES}, lowest first): " + (", ".join(count.item_ids) or "none") + ".",
    ]
    return lines


def _pair_labels(
    scored: Sequence[tuple[GoldItem, GoldClaim]],
    predictions: Mapping[str, EvaluationPrediction],
    step: Callable[[PredictionPairPart], SourceLabel | None],
) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for _, claim in scored:
        prediction = predictions[claim.claim_id]
        for pair in claim.pairs:
            predicted = prediction.pairs.get(pair.pair_id)
            label = None if predicted is None else step(predicted)
            found.append((pair.agreement_label.value, NO_LABEL if label is None else label.value))
    return found


def _per_step(
    configuration: Configuration,
    part: RunPart,
    scored: Sequence[tuple[GoldItem, GoldClaim]],
    predictions: Mapping[str, EvaluationPrediction],
) -> list[str]:
    labels = [label.value for label in SourceLabel]
    lines = ["### S2: evidence", ""]
    if part.s2 is None:
        lines.append(NOT_RUN)
    else:
        rows = (
            ("Retrieval recall", part.s2.retrieval_recall),
            ("Selection precision", part.s2.selection_precision),
            ("Selection recall", part.s2.selection_recall),
            ("Quotes that passed", part.s2.quotes_passed),
        )
        lines += _table(
            ("Metric", "Value", "Count"),
            [(title, _number(rate.value), _rate(rate)) for title, rate in rows],
        )
    lines += ["", "### S3: agreement label", ""]
    lines += _label_table(part.metrics.pairs.agreement_label)
    lines += ["", "Rows are the reference label; `none` where no label was given.", ""]
    s3_pairs = _pair_labels(scored, predictions, lambda p: p.s3)
    lines += _confusion("Reference \\ S3", labels, s3_pairs)
    lines += ["", "### S4: scope flags", ""]
    if configuration not in _WITH_S4:
        lines.append(NOT_RUN)
    else:
        flags = part.metrics.pairs.scope_flags
        micro = flags.micro
        lines += [
            f"On {part.metrics.pairs.scope_pairs} pairs of items scored on S4. Micro precision "
            f"{_number(None if micro is None else micro.precision)}, recall "
            f"{_number(None if micro is None else micro.recall)}.",
            "",
        ]
        lines += _label_table(flags)
    lines += ["", "### S5: independent assessment", ""]
    if part.s5_pairs is None:
        lines.append(NOT_RUN)
    else:
        lines += _label_table(part.s5_pairs.agreement_label)
        lines += ["", f"Kappa, S3 against S5: {_number(part.s3_s5_kappa)}", ""]
        s5_pairs = _pair_labels(scored, predictions, lambda p: p.s5)
        lines += _confusion("Reference \\ S5", labels, s5_pairs)
    lines += ["", "### S6: status", ""]
    claims = part.metrics.claims
    lines += _table(
        ("Metric", "Value", "Count", "Exact 95%", "Bootstrap 95%"),
        [
            (
                title,
                _number(getattr(claims, name).value),
                _rate(getattr(claims, name)),
                _interval(part.intervals.get(name), "exact"),
                _interval(part.intervals.get(name), "bootstrap"),
            )
            for name, title in _HEADLINE
        ],
    )
    lines += [""]
    lines += _label_table(claims.status)
    lines += ["", "Rows are the reference status.", ""]
    # A reference status is one of the four scientific ones; `unverified` is predicted only.
    statuses = [status.value for status in ClaimStatus]
    references = [status for status in statuses if status != ClaimStatus.UNVERIFIED.value]
    status_pairs = [
        (claim.status.value, predictions[claim.claim_id].status.value) for _, claim in scored
    ]
    lines += _confusion("Reference \\ predicted", references, status_pairs, columns=statuses)
    return lines


def _error_groups(
    part: RunPart,
    scored: Sequence[tuple[GoldItem, GoldClaim]],
    predictions: Mapping[str, EvaluationPrediction],
) -> list[str]:
    wrong: dict[str, _Group] = {}
    failures: dict[str, _Group] = {}
    disagree: dict[str, _Group] = {}
    for item, claim in scored:
        prediction = predictions[claim.claim_id]
        reference = claim.status.value
        if prediction.status.value != reference:
            wrong.setdefault(f"{reference} → {prediction.status.value}", _Group()).add(item.item_id)
        if prediction.failure_reason is not None:
            failures.setdefault(prediction.failure_reason, _Group()).add(item.item_id)
        for pair in prediction.pairs.values():
            if pair.s3 is not None and pair.s5 is not None and pair.s3 is not pair.s5:
                disagree.setdefault(f"{pair.s3.value} → {pair.s5.value}", _Group()).add(
                    item.item_id
                )
    lines = ["Non-ambiguous claims only.", "", "### Wrong status", ""]
    lines += _groups("Reference → predicted", wrong, "Claims")
    lines += ["", "### Failures", ""]
    lines += _groups("Reason", failures, "Claims")
    lines += ["", "### S3 and S5 disagree", ""]
    if part.s5_pairs is None:
        lines.append(NOT_RUN)
    else:
        lines += _groups("S3 → S5", disagree, "Pairs")
    return lines
