"""Scoring the protocol on a frozen gold release: `utux eval verify` (M2-17).

RFC-002 sections 7 and 8, with the maintainer's decisions of 2026-12-16:

- **Entry at S2.** Each gold claim enters the protocol at S2, with the
  sources of its pairs read from the release's `sources/` directory by
  their text hashes. This is RFC-002's score "with reference inputs from
  the earlier steps". S1 and end-to-end scoring wait for gold v1, whose
  items carry claim lists; the run record says so.
- **Configurations.** The full protocol and the three baselines of RFC-002
  section 8: `single_model` (one label per pair under `baseline-single@1`
  on S3's model, turned into a status by a fixed table; never a status
  named by a model), `s1_s3` (S2 and S3 only, S6's rules with S3's label
  and no flags), and `same_model` (S3's model in S5, allowed only here and
  recorded in the run record).
- **Runs.** Three runs per configuration, as RFC-002 section 8 requires.
  `runs` may be lowered on the dev split only.
- **Budget.** Before the first call, the calls are estimated per model and
  priced at the mean cost of the same model's calls in earlier evaluations
  under `out`, and under `price_from` when given (a new directory, such as
  one for test looks, has none of its own); the record lists both
  (`priced_from`). A model with no such call has an unknown price, which is
  refused unless `allow_unknown_cost`. The estimate is refused over the
  budget; an upper bound, twice the estimate, is reported beside it. Each
  run's caller holds the budget left.
- **The test split.** A test run needs `test_look`; it is refused unless
  the repository has the tag `eval-protocol-v0.1` and the protocol file at
  that tag defines the H3 thresholds (`protocol_lock_problem`). It writes
  numbers only: no item id, label or text is printed or written. Every
  test look is recorded in `out/test-looks.jsonl`, and the number of
  earlier looks is reported.
- **The code that ran.** Every record names the utux version, the git
  commit and whether the tree was clean (`code`); each look's line names
  the version and the commit. A test look is refused from a tree with a
  change to a tracked file or an untracked file under `src/`, so that its
  configuration is the commit's (protocol v0.1, section 5.2; maintainer,
  2026-12-27).

Every run is recorded in `out/<evaluation id>/evaluation.json` with the
protocol version, prompt versions, model ids and the release's hash, its
metrics with intervals, breakdowns, the McNemar tests against the full
protocol, and its cost. On the dev split each run also writes its
per-claim predictions, for error analysis.
"""

import os
import re
import statistics
import subprocess
import time
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from decimal import ROUND_UP, Decimal
from pathlib import Path

from pydantic import ValidationError

import utux
from utux.budget.accounting import CostTotals, shown_usd, summarize_costs, usd
from utux.errors import (
    BaselineAnswerError,
    BudgetExhaustedError,
    EvaluationRefusedError,
    EvaluationStoppedError,
    EvidenceLocalisationError,
    GoldSetError,
    ModelProviderError,
    OutputLimitError,
    ScopeAssessmentError,
    SemanticAgreementError,
)
from utux.evalkit.agreement import cohens_kappa
from utux.evalkit.baseline import BASELINE_PROMPT, BASELINE_STATUS, label_claim
from utux.evalkit.evaluation_record import (
    MIN_GROUP_ON_TEST,
    SMALL_GROUP,
    CodePart,
    Configuration,
    EvaluationLook,
    EvaluationPrediction,
    EvaluationRecord,
    EvaluationTrace,
    PredictionPairPart,
    RetrievalPart,
    TraceCallPart,
    TraceErrorPart,
)
from utux.evalkit.gold import GoldClaim, GoldItem, GoldPair, GoldSplit, NotScored, read_gold_release
from utux.evalkit.intervals import (
    BinomialInterval,
    BootstrapInterval,
    claim_clusters,
    cluster_bootstrap,
    exact_binomial_interval,
    exact_mcnemar,
)
from utux.evalkit.metrics import (
    ClaimMetrics,
    ClaimPrediction,
    Evaluation,
    PairMetrics,
    PairPrediction,
    Predictions,
    Rate,
    claim_metrics,
    evaluate,
    not_scored_pairs,
    pair_metrics,
)
from utux.evalkit.public import ensure_outside_git
from utux.events.log import EventLog
from utux.interfaces.model_provider import ModelProvider, ModelRequest, ModelResponse
from utux.interfaces.tool_provider import JsonValue
from utux.providers import profiles
from utux.schemas.claim_ledger import (
    CheckedText,
    ClaimKind,
    ClaimStatus,
    ScopeFlag,
    SourceLabel,
)
from utux.schemas.event import EventType
from utux.schemas.project_config import Budget, ProjectConfig, load_project_config
from utux.schemas.source_record import Redistribution, SourceRecord, SourceVersion
from utux.sources.passages import split_passages
from utux.sources.store import StoredSource
from utux.verification.claims import (
    MAX_OUTPUT_TOKENS,
    OUTPUT_LIMIT_REACHED,
    ModelCaller,
    output_limit,
)
from utux.verification.decide import SourceInput, SourceVerdict, combine
from utux.verification.evidence import FULL_TEXT_K, retrieval_settings
from utux.verification.independent import redact_secrets, scrub_provider_text
from utux.verification.record import CHECK
from utux.verification.support import (
    PROMPTS,
    ProtocolOutcome,
    ProtocolVariant,
    resolve_routing,
    run_protocol,
)
from utux.workspace.atomic import atomic_write_text
from utux.workspace.hashing import hash_bytes, hash_file
from utux.workspace.layout import CONFIG_FILE

LOCK_TAG = "eval-protocol-v0.1"
"""The tag that locks the H3 thresholds after the v0 pilot (docs/eval/protocol.md, section 6)."""
PROTOCOL_FILE = "docs/eval/protocol.md"
H3_METRICS = (
    "False-verified rate",
    "Critical miss rate",
    "Verified coverage",
    "Macro-F1 of status",
    "Review load",
)
"""The rows the protocol's H3 table must have, each with a number, for a test look."""
RUNS = 3
"""Runs per configuration (RFC-002 section 8, step 2)."""
DEFAULT_SEED = 20261216
DEFAULT_REPLICATES = 1000
RE_ASK_FACTOR = 2
"""The upper bound of the estimate assumes one re-ask per step: twice the estimate."""
EVALUATION_FILE = "evaluation.json"
TRACES_DIRECTORY = "traces"
"""A dev run's directory of claim traces, `runs/<run>/traces/<claim_id>.json`."""
LOOKS_FILE = "test-looks.jsonl"
PREDICTIONS_FILE = "predictions.jsonl"
SCHEMA_VERSION = EvaluationRecord.SCHEMA_VERSION

NOTES = (
    "Gold claims enter the protocol at S2, with their sources from the release: the score "
    "with reference inputs from the earlier steps (RFC-002 section 7). S1 and end-to-end "
    "scoring wait for gold v1, whose items carry claim lists (maintainer, 2026-12-16).",
    "A claim whose kind is null in the release is checked as a finding.",
    "This command applies no threshold. The H3 thresholds are locked after the v0 pilot "
    "(tag eval-protocol-v0.1) and judged on the v1 test split.",
    "Agreement labels are scored per pair for S3 and, apart, for S5; scope flags per pair "
    "on items scored on S4; S2 on items scored on S2 (RFC-002 section 7, not_scored).",
)
HEADLINE = (
    "false_verified_rate",
    "critical_miss_rate",
    "verified_coverage",
    "review_load",
    "failure_rate",
    "status_macro_f1",
)
_STEP_ERRORS = (
    EvidenceLocalisationError,
    SemanticAgreementError,
    ScopeAssessmentError,
    OutputLimitError,
    ModelProviderError,
)


_VARIANTS = {
    Configuration.FULL: ProtocolVariant.FULL,
    Configuration.S1_S3: ProtocolVariant.S1_S3,
    Configuration.SAME_MODEL: ProtocolVariant.SAME_MODEL,
}
_CALLS_PER_CLAIM = {
    Configuration.FULL: ("s2", "s3", "s4", "s5"),
    Configuration.S1_S3: ("s2", "s3"),
    Configuration.SAME_MODEL: ("s2", "s3", "s4", "s5"),
}


def _now() -> datetime:
    return datetime.now(UTC)


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# The protocol lock ----------------------------------------------------------------------------


def default_repository() -> Path:
    """The git work tree this package was loaded from; a test look needs its tags."""
    return Path(__file__).resolve().parents[3]


def _git(repository: Path, *arguments: str) -> str | None:
    try:
        done = subprocess.run(
            ["git", "-C", str(repository), *arguments],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def code_identity(repository: Path) -> CodePart:
    """The utux version, the commit of `repository` and whether its tree is clean.

    A clean tree has no change to a tracked file and no untracked file under
    `src/`. Outside a git work tree the commit and the cleanliness are None.
    """
    head = _git(repository, "rev-parse", "HEAD")
    commit = head.strip() if head is not None else None
    if commit is None or not re.fullmatch(r"[0-9a-f]{40}", commit):
        return CodePart(utux_version=utux.__version__, commit=None, tree_clean=None)
    status = _git(repository, "status", "--porcelain", "--untracked-files=all")
    clean: bool | None = None
    if status is not None:
        changed = [
            line
            for line in status.splitlines()
            if line and (not line.startswith("?? ") or line[3:].startswith("src/"))
        ]
        clean = not changed
    return CodePart(utux_version=utux.__version__, commit=commit, tree_clean=clean)


def protocol_lock_problem(repository: Path) -> str | None:
    """Why no test look is possible yet, or None when the protocol is locked.

    A test look needs the tag `LOCK_TAG` in `repository`, and the protocol
    file at that tag must have a section on hypothesis H3 whose table gives a
    number for each metric of `H3_METRICS` (maintainer, 2026-12-16).
    """
    if (
        _git(repository, "rev-parse", "--verify", "--quiet", f"refs/tags/{LOCK_TAG}^{{commit}}")
        is None
    ):
        return (
            f"the tag {LOCK_TAG} does not exist in {repository}: no test look is possible "
            "until the v0 pilot is done and the H3 thresholds are locked"
        )
    text = _git(repository, "show", f"{LOCK_TAG}:{PROTOCOL_FILE}")
    if text is None:
        return f"{PROTOCOL_FILE} is not in the tag {LOCK_TAG}"
    lines = text.splitlines()
    heading = next(
        (n for n, line in enumerate(lines) if re.match(r"^#+\s.*\bHypothesis H3\b", line)), None
    )
    if heading is None:
        return f"the protocol at {LOCK_TAG} has no section on hypothesis H3"
    level = len(lines[heading]) - len(lines[heading].lstrip("#"))
    section: list[str] = []
    for line in lines[heading + 1 :]:
        found = re.match(r"^(#+)\s", line)
        if found is not None and len(found.group(1)) <= level:
            break
        section.append(line)
    missing = [
        metric
        for metric in H3_METRICS
        if not any(re.match(rf"^\|\s*{re.escape(metric)}\s*\|.*\d", line) for line in section)
    ]
    if missing:
        return f"the protocol at {LOCK_TAG} does not define the H3 threshold of " + ", ".join(
            missing
        )
    return None


# Results --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Estimate:
    """The calls an evaluation is expected to make, and their price from earlier evaluations.

    Each model is priced only from earlier calls of the same model id. `usd`
    is None when a model's price is unknown: no earlier evaluation under `out`
    has a call of it with a known cost. `per_model_usd` and `past_calls` hold
    the models whose price is known, so that the lines can show each model's
    calls and cost, and a model the run should not use is visible.
    """

    calls: int
    per_model: Mapping[str, int]
    usd: Decimal | None
    unknown_models: tuple[str, ...]
    per_model_usd: Mapping[str, Decimal] = field(default_factory=dict)
    past_calls: Mapping[str, int] = field(default_factory=dict)
    priced_from: tuple[str, ...] = ()

    @property
    def upper_calls(self) -> int:
        """The upper bound of the calls, assuming one re-ask per step."""
        return RE_ASK_FACTOR * self.calls

    @property
    def upper_usd(self) -> Decimal | None:
        """The upper bound of the price, or None when a price is unknown."""
        return None if self.usd is None else RE_ASK_FACTOR * self.usd

    def lines(self) -> list[str]:
        """The estimate and its upper bound, as `utux verify` prints them."""
        price = (
            "unknown price for " + ", ".join(self.unknown_models)
            if self.usd is None
            else f"about {shown_usd(self.usd)} USD from the mean cost of past calls"
        )
        upper = (
            " (unknown price)"
            if self.upper_usd is None
            else f", about {shown_usd(self.upper_usd)} USD"
        )
        where = (
            [f"Priced from past calls in: {', '.join(self.priced_from)}"]
            if self.priced_from
            else []
        )
        return [
            f"Estimated model calls: {self.calls} ({price}). This is an estimate.",
            *where,
            *self.breakdown(),
            f"Upper bound, assuming one re-ask per step: {self.upper_calls} model calls{upper}. "
            "The budget check uses the estimate.",
        ]

    def breakdown(self) -> list[str]:
        """One indented line per model, sorted by model id: its calls and its cost."""
        lines = []
        for model, calls in sorted(self.per_model.items()):
            if not calls:
                continue
            cost = self.per_model_usd.get(model)
            if cost is None:
                lines.append(f"  {model}: {calls} calls, unknown price (no past call with a cost)")
                continue
            past = self.past_calls[model]
            noun = "call" if past == 1 else "calls"
            lines.append(
                f"  {model}: {calls} calls, about {_shown_usd(cost)} USD "
                f"(mean of {past} past {noun})"
            )
        return lines

    def to_json(self) -> dict[str, object]:
        """The estimate as JSON."""
        return {
            "calls": self.calls,
            "per_model": dict(sorted(self.per_model.items())),
            "estimated_cost_usd": None if self.usd is None else str(self.usd),
            "unknown_models": list(self.unknown_models),
            "upper_calls": self.upper_calls,
            "upper_cost_usd": None if self.upper_usd is None else str(self.upper_usd),
            "priced_from": list(self.priced_from),
        }


@dataclass(frozen=True)
class S2Metrics:
    """S2 on pairs (RFC-002 section 7): retrieval and selection of passages.

    Attributes:
        retrieval_recall: Reference spans contained in a retrieved passage.
        selection_precision: Selected passages that overlap a reference span.
        selection_recall: Reference spans overlapped by a selected passage.
        quotes_passed: Quotes that passed the string check, of all quotes given.
    """

    retrieval_recall: Rate
    selection_precision: Rate
    selection_recall: Rate
    quotes_passed: Rate

    def to_json(self) -> dict[str, object]:
        """The metrics as JSON."""
        return {
            "k_full_text": FULL_TEXT_K,
            "retrieval_recall": self.retrieval_recall.to_json(),
            "selection_precision": self.selection_precision.to_json(),
            "selection_recall": self.selection_recall.to_json(),
            "quotes_passed": self.quotes_passed.to_json(),
        }


@dataclass(frozen=True)
class RunCost:
    """The cost of one run, from its own `model_call` events."""

    calls: int
    known_usd: Decimal
    unknown_cost_calls: int
    per_claim_usd: Decimal | None

    def to_json(self) -> dict[str, object]:
        """The cost as JSON; amounts as decimal text."""
        return {
            "calls": self.calls,
            "known_usd": str(self.known_usd),
            "unknown_cost_calls": self.unknown_cost_calls,
            "per_claim_usd": None if self.per_claim_usd is None else str(self.per_claim_usd),
        }


Interval = BinomialInterval | BootstrapInterval


@dataclass(frozen=True)
class RunScore:
    """The scores of one run of one configuration."""

    configuration: Configuration
    run: int
    evaluation: Evaluation
    s5_pairs: PairMetrics | None
    s3_s5_kappa: float | None
    s2: S2Metrics | None
    intervals: Mapping[str, Mapping[str, Interval]]
    breakdowns: Mapping[str, Mapping[str, ClaimMetrics]]
    cost: RunCost
    statuses: Mapping[str, ClaimStatus] = field(default_factory=dict, repr=False)
    """Each claim's status, in memory only, for the paired test; never written."""
    spend: Mapping[str, CostTotals] = field(default_factory=dict, repr=False)
    """Each claim's model calls: cost totals, in memory only, for the paired bootstrap."""
    model_time_ms: Mapping[str, int] = field(default_factory=dict, repr=False)
    """Each claim's summed model-call `duration_ms`, in memory only, for the paired bootstrap."""
    hide_small_groups: bool = False
    """On the test split: a breakdown group under `MIN_GROUP_ON_TEST` claims is written
    as `SMALL_GROUP`, with no counts or metrics (maintainer, 2026-12-18)."""

    def value(self, name: str) -> float | None:
        """A headline metric's value: one of `HEADLINE`."""
        claims = self.evaluation.claims
        if name == "status_macro_f1":
            return claims.status.macro_f1
        rate = getattr(claims, name)
        assert isinstance(rate, Rate)
        return rate.value

    def _group(self, metrics: ClaimMetrics) -> object:
        if self.hide_small_groups and metrics.claims < MIN_GROUP_ON_TEST:
            return SMALL_GROUP
        return metrics.to_json()

    def to_json(self) -> dict[str, object]:
        """The run's numbers as JSON. It holds no item id, label or text."""
        return {
            "run": self.run,
            "metrics": self.evaluation.to_json(),
            "s5_pairs": None if self.s5_pairs is None else self.s5_pairs.to_json(),
            "s3_s5_kappa": self.s3_s5_kappa,
            "s2": None if self.s2 is None else self.s2.to_json(),
            "intervals": {
                name: {
                    "exact": None if (exact := found.get("exact")) is None else asdict(exact),
                    "bootstrap": asdict(found["bootstrap"]),
                }
                for name, found in self.intervals.items()
            },
            "breakdowns": {
                view: {value: self._group(metrics) for value, metrics in groups.items()}
                for view, groups in self.breakdowns.items()
            },
            "cost": self.cost.to_json(),
        }


@dataclass
class ConfigurationSummary:
    """A configuration's models, the output limit of each, and its runs."""

    configuration: Configuration
    models: Mapping[str, str]
    same_model_baseline: bool
    runs: list[RunScore] = field(default_factory=list)
    output_limits: Mapping[str, int] = field(default_factory=dict)

    def _values(self, name: str) -> list[float]:
        return [v for run in self.runs if (v := run.value(name)) is not None]

    def mean(self, name: str) -> float | None:
        """The mean of a headline metric over the runs where it is defined."""
        values = self._values(name)
        return statistics.fmean(values) if values else None

    def range(self, name: str) -> tuple[float, float] | None:
        """The lowest and highest value of a headline metric over the runs."""
        values = self._values(name)
        return (min(values), max(values)) if values else None

    def to_json(self) -> dict[str, object]:
        """The configuration as JSON."""
        known = [run.cost.known_usd for run in self.runs]
        return {
            "models": dict(self.models),
            "output_limits": dict(self.output_limits),
            "same_model_baseline": self.same_model_baseline,
            "runs": [run.to_json() for run in self.runs],
            "summary": {
                name: {"mean": self.mean(name), "range": self.range(name)} for name in HEADLINE
            },
            "mean_cost_usd": str(sum(known, Decimal(0)) / len(known)) if known else None,
        }


@dataclass(frozen=True)
class McNemar:
    """The exact McNemar test of a baseline against the full protocol, for one run index.

    `b` counts the claims the full protocol got right and the baseline wrong,
    `c` the reverse; a claim left unverified is not right.
    """

    run: int
    b: int
    c: int
    p_value: float


@dataclass(frozen=True)
class Paired:
    """The paired bootstrap of cost and model time, a baseline against full, for one run index.

    Each claim's difference is the baseline's minus the full protocol's; the
    intervals are cluster-bootstrap intervals of the mean difference per
    claim (RFC-002 section 8, step 6; maintainer, 2026-12-20). `cost_usd`
    is None when `cost_unknown_calls` of either run had an unknown cost.
    """

    run: int
    claims: int
    cost_usd: BootstrapInterval | None
    cost_unknown_calls: int
    model_time_ms: BootstrapInterval

    def to_json(self) -> dict[str, object]:
        """The comparison as the record's `PairedPart`."""
        return {
            "run": self.run,
            "claims": self.claims,
            "cost_usd": None if self.cost_usd is None else asdict(self.cost_usd),
            "cost_unknown_calls": self.cost_unknown_calls,
            "model_time_ms": asdict(self.model_time_ms),
        }

    def line(self, configuration: Configuration) -> str:
        """The comparison as printed."""
        if self.cost_usd is None:
            cost = f"cost not computable ({self.cost_unknown_calls} calls of unknown cost)"
        else:
            cost = f"cost per claim {_difference_text(self.cost_usd, 'USD')}"
        return (
            f"Paired bootstrap, {configuration.value} minus full, run {self.run}: {cost}; "
            f"model time per claim {_difference_text(self.model_time_ms, 'ms')}"
        )


def _difference_text(interval: BootstrapInterval, unit: str) -> str:
    estimate = "undefined" if interval.estimate is None else f"{interval.estimate:.4g}"
    if interval.lower is None or interval.upper is None:
        return f"{estimate} {unit} (bootstrap undefined)"
    return f"{estimate} {unit} [{interval.lower:.4g}, {interval.upper:.4g}]"


@dataclass
class EvaluationResult:
    """What one `utux eval verify` did."""

    evaluation_id: str
    directory: Path
    split: GoldSplit
    estimate: Estimate
    summaries: dict[Configuration, ConfigurationSummary]
    mcnemar: dict[Configuration, tuple[McNemar, ...]]
    earlier_looks: int
    record: dict[str, object]
    paired: dict[Configuration, tuple[Paired, ...]] = field(default_factory=dict)

    def lines(self) -> list[str]:
        """The results as printed: numbers only, never an item, a label or a text."""
        found: list[str] = []
        for summary in self.summaries.values():
            for run in summary.runs:
                found += _run_lines(run)
            if len(summary.runs) > 1:
                found.append(f"{summary.configuration.value}, over {len(summary.runs)} runs:")
                for name in HEADLINE:
                    mean, spread = summary.mean(name), summary.range(name)
                    shown = (
                        "undefined"
                        if mean is None or spread is None
                        else f"mean {mean:.4g}, range {spread[0]:.4g} to {spread[1]:.4g}"
                    )
                    found.append(f"  {_TITLES[name]}: {shown}")
        for configuration, tests in self.mcnemar.items():
            for test in tests:
                found.append(
                    f"McNemar, full against {configuration.value}, run {test.run}: "
                    f"b={test.b}, c={test.c}, p={test.p_value:.4g}"
                )
        for configuration, comparisons in self.paired.items():
            found += [comparison.line(configuration) for comparison in comparisons]
        found.append(
            "Re-weighted false-verified rate: not computable ("
            + str(_reweighting_reason(self.record))
            + ")"
        )
        if self.split is GoldSplit.TEST:
            found.append(f"Earlier test looks: {self.earlier_looks}")
        found += [f"Note: {note}" for note in NOTES]
        found.append(f"Wrote {self.directory / EVALUATION_FILE}")
        return found


_TITLES = {
    "false_verified_rate": "False-verified rate",
    "critical_miss_rate": "Critical miss rate",
    "verified_coverage": "Verified coverage",
    "review_load": "Review load",
    "failure_rate": "Failure rate",
    "status_macro_f1": "Macro-F1 of status",
}


def _reweighting_reason(record: Mapping[str, object]) -> object:
    found = record.get("reweighted_false_verified_rate")
    return found.get("reason") if isinstance(found, dict) else None


def _number(value: float | None) -> str:
    return "undefined" if value is None else f"{value:.4g}"


def _interval_text(interval: Interval) -> str:
    if isinstance(interval, BinomialInterval):
        return f"exact 95% [{interval.lower:.4g}, {interval.upper:.4g}]"
    if interval.lower is None or interval.upper is None:
        return "bootstrap undefined"
    return f"bootstrap [{interval.lower:.4g}, {interval.upper:.4g}]"


def _run_lines(run: RunScore) -> list[str]:
    claims = run.evaluation.claims
    per_claim = run.cost.per_claim_usd
    lines = [
        f"{run.configuration.value}, run {run.run}: {claims.claims} claims, "
        f"cost {shown_usd(run.cost.known_usd)} USD"
        + ("" if per_claim is None else f" ({shown_usd(per_claim)} per claim)")
        + (
            f", {run.cost.unknown_cost_calls} calls of unknown cost"
            if run.cost.unknown_cost_calls
            else ""
        )
    ]
    failures = claims.failure_rate
    if failures.denominator and failures.numerator / failures.denominator > MAX_FAILURE_SHARE:
        lines.append(
            f"  Warning: {failures.numerator} of {failures.denominator} claims failed "
            f"(failure rate {failures.numerator / failures.denominator:.4g}); the numbers of "
            "this run are not meaningful"
        )
    for name in HEADLINE:
        if name == "status_macro_f1":
            text = _number(claims.status.macro_f1)
        else:
            rate = getattr(claims, name)
            text = f"{_number(rate.value)} ({rate.numerator}/{rate.denominator})"
        shown = [_interval_text(i) for i in run.intervals.get(name, {}).values()]
        lines.append(f"  {_TITLES[name]}: {text}" + (", " + ", ".join(shown) if shown else ""))
    expert = claims.expert_review
    lines.append(
        f"  Review flag against expert_would_review: {expert.claims} claims with the field"
        + (
            ""
            if not expert.claims
            else f", precision {_number(expert.score.precision)}, "
            f"recall {_number(expert.score.recall)}"
        )
    )
    if run.s3_s5_kappa is not None or run.s5_pairs is not None:
        lines.append(f"  Kappa, S3 against S5: {_number(run.s3_s5_kappa)}")
    lines.append(
        f"  Macro-F1 of the agreement label, S3: "
        f"{_number(run.evaluation.pairs.agreement_label.macro_f1)}"
        + (
            ""
            if run.s5_pairs is None
            else f", S5: {_number(run.s5_pairs.agreement_label.macro_f1)}"
        )
    )
    if run.s2 is not None:
        s2 = run.s2
        lines.append(
            "  S2: retrieval recall "
            f"{_number(s2.retrieval_recall.value)}, selection precision "
            f"{_number(s2.selection_precision.value)}, selection recall "
            f"{_number(s2.selection_recall.value)}"
        )
    return lines


# Reading the release ---------------------------------------------------------------------------


def read_source_texts(items: Sequence[GoldItem], sources: Path) -> dict[str, str]:
    """The source text of every pair of the items, by text hash, read from `sources/<hex>.txt`.

    Raises:
        GoldSetError: A text cannot be read or does not hash to its pair's `text_hash`.
    """
    texts: dict[str, str] = {}
    for pair in (p for item in items for claim in item.claims for p in claim.pairs):
        if pair.text_hash in texts:
            continue
        path = sources / f"{pair.text_hash.removeprefix('sha256:')}.txt"
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as error:
            raise GoldSetError(
                f"the source text {pair.text_hash} cannot be read: {error}"
            ) from error
        if hash_bytes(text.encode("utf-8")) != pair.text_hash:
            raise GoldSetError(f"{path.name} does not hash to {pair.text_hash}")
        texts[pair.text_hash] = text
    return texts


SOURCE_VERSION_OF_TEXT: dict[CheckedText, SourceVersion] = {
    CheckedText.ABSTRACT: SourceVersion.INDEX_ABSTRACT,
    CheckedText.FULL_TEXT: SourceVersion.PUBLISHER,
}
"""The source version of a release source's in-memory record, by the text its pair checks.

A release does not record which version of a source its text came from,
and no step reads it; the steps read `stored_text`. Gold v0 holds abstracts
and tables rendered as text, checked as `full_text`, which the record's
contract allows only beside a version other than an index abstract.
"""


def _stored(pair: GoldPair, text: str, retrieved_at: str) -> StoredSource:
    """A source in memory, as the steps read it; it is never written to a project."""
    record = SourceRecord(
        schema_version=SourceRecord.SCHEMA_VERSION,
        source_id=pair.source_id,
        url="https://gold.invalid/source",
        licence="gold release",
        redistribution=Redistribution.NONE,
        source_version=SOURCE_VERSION_OF_TEXT[pair.checked_text],
        retrieval_route="gold_release",
        retrieved_at=retrieved_at,
        stored_text=pair.checked_text,
        text_hash=pair.text_hash,
        extraction_method="gold_release",
        extraction_tool_version=None,
        extraction_quality=pair.extraction_quality,
        storage_permitted=True,
        title=None,
        authors=(),
        year=None,
        venue=None,
    )
    return StoredSource(record, text)


def stored_sources(
    items: Sequence[GoldItem], texts: Mapping[str, str], retrieved_at: str
) -> dict[str, StoredSource]:
    """The in-memory source of every pair of the items, by pair id, each checked by its contract.

    Called before the estimate, so that a source the steps could not read
    stops the evaluation before any model call or file.

    Raises:
        GoldSetError: A pair's source breaks the source record's contract;
            one line naming the source, the pair and the problem.
    """
    found: dict[str, StoredSource] = {}
    for pair in (p for item in items for claim in item.claims for p in claim.pairs):
        try:
            found[pair.pair_id] = _stored(pair, texts[pair.text_hash], retrieved_at)
        except ValidationError as error:
            problems = "; ".join(
                f"{'.'.join(str(part) for part in e['loc']) or 'record'}: {e['msg']}"
                for e in error.errors()
            )
            raise GoldSetError(
                f"the source {pair.source_id} of pair {pair.pair_id} "
                f"({pair.checked_text.value}) cannot be read: {problems}"
            ) from error
    return found


# The estimate -----------------------------------------------------------------------------------


def _models(configuration: Configuration, roles: Mapping[str, str]) -> dict[str, str]:
    if configuration is Configuration.SINGLE_MODEL:
        return {"baseline": roles["verifier_s3"]}
    steps = _CALLS_PER_CLAIM[configuration]
    found = {step: roles[f"verifier_{step}"] for step in steps}
    if configuration is Configuration.SAME_MODEL:
        found["s5"] = roles["verifier_s3"]
    return found


def _past_costs(out: Path) -> dict[str, list[Decimal]]:
    costs: dict[str, list[Decimal]] = {}
    for path in sorted(out.glob("ev-*/runs/*/events.jsonl")):
        for event in EventLog(path):
            if event.type is EventType.MODEL_CALL and event.model and event.cost_usd is not None:
                costs.setdefault(event.model, []).append(usd(event.cost_usd))
    return costs


def estimate_evaluation(
    out: Path,
    items: Sequence[GoldItem],
    roles: Mapping[str, str],
    configurations: Sequence[Configuration],
    runs: int,
    *,
    price_from: Path | None = None,
) -> Estimate:
    """Estimate the calls of an evaluation, priced at the mean cost of earlier ones.

    One call per step per claim for the protocol and its variants, and one
    per pair for the single-model baseline. The earlier evaluations are
    those under `out` and, when given, under `price_from`.
    """
    claims = [claim for item in items for claim in item.claims]
    pairs = sum(len(claim.pairs) for claim in claims)
    per_model: Counter[str] = Counter()
    for configuration in configurations:
        models = _models(configuration, roles)
        for model in models.values():
            count = pairs if configuration is Configuration.SINGLE_MODEL else len(claims)
            per_model[model] += count * runs
    directories = [out] if price_from is None else [out, price_from]
    costs: dict[str, list[Decimal]] = {}
    for directory in directories:
        for model, found in _past_costs(directory).items():
            costs.setdefault(model, []).extend(found)
    unknown = tuple(sorted(m for m, n in per_model.items() if n and m not in costs))
    # Each model is priced only from its own past calls, never from another model's.
    per_model_usd = {
        model: calls * sum(costs[model], Decimal(0)) / len(costs[model])
        for model, calls in per_model.items()
        if calls and model in costs
    }
    total = None if unknown else sum(per_model_usd.values(), Decimal(0))
    return Estimate(
        sum(per_model.values()),
        dict(per_model),
        total,
        unknown,
        per_model_usd,
        {model: len(costs[model]) for model in per_model_usd},
        tuple(str(directory.resolve()) for directory in directories),
    )


def _shown_usd(amount: Decimal) -> Decimal:
    """An amount in USD to four decimal places, rounded up so that a cost never shows as 0."""
    return amount.quantize(Decimal("0.0001"), rounding=ROUND_UP).normalize()


MAX_CONSECUTIVE_FAILURES = 5
"""Failed model calls in a row after which an evaluation stops (maintainer, 2026-12-19)."""

MAX_FAILURE_SHARE = 0.5
"""Above this failure rate a finished run's lines open with a warning (maintainer, 2026-12-19)."""


@dataclass
class _FailureStreak:
    """The failed model calls in a row per model, across the runs of one evaluation.

    Counted per model so that successful calls to another model in between
    (S2 on the light tier before each S3 call, in the pilot's run ev-0002) do
    not hide a model whose every call fails.
    """

    counts: dict[str, int] = field(default_factory=dict)


@dataclass
class _WatchedCaller:
    """A model caller that stops the evaluation after too many failed calls in a row.

    A call that raises `ModelProviderError` is a failed call. Failed calls are
    counted per model, and a call that returns resets its own model's count;
    any model reaching the limit stops the evaluation. The stop is an
    `EvaluationStoppedError`, which no step catches, so it ends the evaluation
    instead of leaving one more claim unverified.
    """

    inner: ModelCaller
    streak: _FailureStreak
    calls: int = 0
    """Calls made through this caller; each writes one `model_call` event."""

    def call(
        self,
        request: ModelRequest,
        *,
        actor: str,
        prompt_version: str | None,
        retry_reason: str | None = None,
    ) -> ModelResponse:
        """Make one model call through the logged caller."""
        self.calls += 1
        try:
            response = self.inner.call(
                request, actor=actor, prompt_version=prompt_version, retry_reason=retry_reason
            )
        except ModelProviderError as error:
            count = self.streak.counts.get(request.model, 0) + 1
            self.streak.counts[request.model] = count
            if count >= MAX_CONSECUTIVE_FAILURES:
                raise EvaluationStoppedError(_stop_message(request.model, error)) from error
            raise
        self.streak.counts[request.model] = 0
        return response


def _stop_message(model: str, error: ModelProviderError) -> str:
    """One line naming the last failure: its type, HTTP status and the provider's message."""
    status = "none" if error.http_status is None else str(error.http_status)
    message = scrub_provider_text(error.provider_message or str(error)) or "none"
    return (
        f"the evaluation stopped after {MAX_CONSECUTIVE_FAILURES} consecutive failed model "
        f"calls to {model}; the last: {type(error).__name__}, HTTP {status}, "
        f"provider message: {message}. "
        "No evaluation.json was written"
    )


# One run ---------------------------------------------------------------------------------------


@dataclass
class _ClaimOutput:
    """What one claim gave: its prediction, each step's scores, and its trace.

    The per-step scores (S2's retrieval and candidates, S3's and S5's
    labels) come from the steps that ran, also when a later step failed;
    the status is S6's, or unverified on a failure (maintainer, 2026-12-20).
    """

    prediction: ClaimPrediction
    s3: dict[str, PairPrediction] = field(default_factory=dict)
    s5: dict[str, PairPrediction] = field(default_factory=dict)
    s2_ran: bool = False
    retrieved: dict[str, tuple[str, ...]] = field(default_factory=dict)
    candidates: tuple[tuple[str, str], ...] = ()
    discarded: int = 0
    steps: dict[str, JsonValue] = field(default_factory=dict)
    calls: tuple[TraceCallPart, ...] = ()
    failed_step: str | None = None
    failure: TraceErrorPart | None = None


def _flags(outcome: ProtocolOutcome, source_id: str) -> frozenset[ScopeFlag]:
    return frozenset(entry.flag for entry in outcome.flags.get(source_id, ()))


def _failure_reason(error: Exception) -> str:
    """Why a claim is unverified: the error's type, or the code of a cut-off answer."""
    return OUTPUT_LIMIT_REACHED if isinstance(error, OutputLimitError) else type(error).__name__


def _error_part(error: Exception) -> TraceErrorPart:
    """An error for a trace: its type, HTTP status and message, keys redacted."""
    message = str(error)
    status = getattr(error, "http_status", None)
    provider_message = getattr(error, "provider_message", None)
    if isinstance(provider_message, str) and provider_message not in message:
        message = f"{message} ({provider_message})"
    return TraceErrorPart(
        type=type(error).__name__,
        http_status=status if isinstance(status, int) and status > 0 else None,
        message=" ".join(redact_secrets(message).split()) or type(error).__name__,
    )


@dataclass
class _TracingCaller:
    """A model caller that keeps each call's raw output, or its error, for the claim's trace."""

    inner: ModelCaller
    calls: list[TraceCallPart] = field(default_factory=list)

    def call(
        self,
        request: ModelRequest,
        *,
        actor: str,
        prompt_version: str | None,
        retry_reason: str | None = None,
    ) -> ModelResponse:
        """Make the call through the inner caller and keep what came back."""

        def entry(raw_output: str | None, error: TraceErrorPart | None) -> TraceCallPart:
            return TraceCallPart(
                actor=actor,
                prompt_version=prompt_version,
                model=request.model,
                retry_reason=retry_reason,
                raw_output=raw_output,
                error=error,
            )

        try:
            response = self.inner.call(
                request, actor=actor, prompt_version=prompt_version, retry_reason=retry_reason
            )
        except ModelProviderError as error:
            self.calls.append(entry(None, _error_part(error)))
            raise
        self.calls.append(entry(redact_secrets(response.content), None))
        return response


def _redacted(value: JsonValue) -> JsonValue:
    """A JSON value with every string's keys redacted, for a trace's steps."""
    if isinstance(value, str):
        return redact_secrets(value)
    if isinstance(value, list):
        return [_redacted(v) for v in value]
    if isinstance(value, dict):
        return {k: _redacted(v) for k, v in value.items()}
    return value


def _mapping(value: JsonValue | None) -> dict[str, JsonValue]:
    return value if isinstance(value, dict) else {}


def _list(value: JsonValue | None) -> list[JsonValue]:
    return value if isinstance(value, list) else []


def _step_scores(
    claim: GoldClaim,
    steps: Mapping[str, JsonValue],
    prediction: ClaimPrediction,
    flags_of: Callable[[str], frozenset[ScopeFlag]],
) -> _ClaimOutput:
    """The scores of the steps that ran, read from what `run_protocol` wrote into `steps`."""
    s2 = _mapping(steps.get("s2"))
    localisation = _mapping(s2.get("localisation"))
    retrieved = {
        str(sid): tuple(str(p) for p in _list(ids))
        for sid, ids in _mapping(s2.get("retrieved")).items()
    }
    candidates = tuple(
        (str(c["source_id"]), str(c["passage_id"]))
        for c in map(_mapping, _list(localisation.get("candidates")))
        if "source_id" in c and "passage_id" in c
    )
    discarded = sum(
        int(n) for n in _mapping(localisation.get("discarded")).values() if isinstance(n, int)
    )
    s3_labels = {
        str(sid): SourceLabel(str(label))
        for sid, label in _mapping(_mapping(steps.get("s3")).get("sources")).items()
    }
    s5_labels = {
        str(entry["source_id"]): SourceLabel(str(entry["label"]))
        for entry in map(_mapping, _list(_mapping(steps.get("s5")).get("sources")))
        if "source_id" in entry and "label" in entry
    }
    output = _ClaimOutput(
        prediction,
        s2_ran="s2" in steps,
        retrieved=retrieved,
        candidates=candidates,
        discarded=discarded,
        steps=dict(steps),
    )
    for pair in claim.pairs:
        flags = flags_of(pair.source_id)
        output.s3[pair.pair_id] = PairPrediction(s3_labels.get(pair.source_id), flags)
        output.s5[pair.pair_id] = PairPrediction(s5_labels.get(pair.source_id), flags)
    return output


def _protocol_claim(
    claim: GoldClaim,
    stored: Sequence[StoredSource],
    caller: object,
    roles: Mapping[str, str],
    families: Mapping[str, str],
    variant: ProtocolVariant,
    output_limits: Mapping[str, int],
) -> _ClaimOutput:
    steps: dict[str, JsonValue] = {}
    try:
        outcome = run_protocol(
            claim.text,
            claim.kind or ClaimKind.FINDING,
            stored,
            caller,  # type: ignore[arg-type]
            models=roles,
            families=families,
            steps=steps,
            variant=variant,
            output_limits=output_limits,
        )
    except _STEP_ERRORS as error:
        # The status is unverified; the steps that ran before the failure are still scored.
        failed = ClaimPrediction(ClaimStatus.UNVERIFIED, False, _failure_reason(error))
        output = _step_scores(claim, steps, failed, lambda source_id: frozenset())
        output.failed_step = str(steps.get("_step", "unknown"))
        output.failure = _error_part(error)
        return output
    verdict = outcome.verdict
    reason = None
    if verdict.status is ClaimStatus.UNVERIFIED:
        reason = " ".join(r.value for r in verdict.reasons) or "unverified"
        # S5 does not raise: its cause is in its step.
        s5_failure = _mapping(_mapping(steps.get("s5")).get("failure"))
        if s5_failure.get("kind") == OUTPUT_LIMIT_REACHED:
            reason = OUTPUT_LIMIT_REACHED
    prediction = ClaimPrediction(verdict.status, verdict.needs_human, reason)
    return _step_scores(claim, steps, prediction, lambda source_id: _flags(outcome, source_id))


def _baseline_claim(
    claim: GoldClaim,
    stored: Sequence[StoredSource],
    caller: object,
    model: str,
    output_limits: Mapping[str, int],
) -> _ClaimOutput:
    verdicts: list[SourceVerdict] = []
    inputs: list[SourceInput] = []
    labels: dict[str, PairPrediction] = {}
    for pair, source in zip(claim.pairs, stored, strict=True):
        assert source.text is not None
        try:
            answer = label_claim(
                claim.text,
                source.text,
                caller,  # type: ignore[arg-type]
                model=model,
                max_output_tokens=output_limit(model, output_limits),
            )
        except (BaselineAnswerError, OutputLimitError, ModelProviderError) as error:
            failed = ClaimPrediction(ClaimStatus.UNVERIFIED, False, _failure_reason(error))
            return _ClaimOutput(
                failed,
                {p.pair_id: PairPrediction(None) for p in claim.pairs},
                failed_step="baseline",
                failure=_error_part(error),
            )
        label = SourceLabel(answer.label.value)
        labels[pair.pair_id] = PairPrediction(label)
        # The fixed table gives each source's status; RFC-001 section 5 combines sources.
        verdicts.append(SourceVerdict(pair.source_id, BASELINE_STATUS[answer.label], False, ()))
        inputs.append(
            SourceInput(
                source_id=pair.source_id,
                failure=None,
                primary=label,
                secondary=label,
                flags=(),
                checked_text=pair.checked_text,
                extraction_quality=pair.extraction_quality,
            )
        )
    if not claim.pairs:
        verdict = combine(claim.kind or ClaimKind.FINDING, (), ())
    else:
        verdict = combine(claim.kind or ClaimKind.FINDING, verdicts, inputs)
    reason = None
    if verdict.status is ClaimStatus.UNVERIFIED:
        reason = " ".join(r.value for r in verdict.reasons) or "unverified"
    return _ClaimOutput(ClaimPrediction(verdict.status, verdict.needs_human, reason), labels)


def _overlaps(a: tuple[int, int], b: tuple[int, int]) -> bool:
    return a[0] < b[1] and b[0] < a[1]


def _s2_metrics(
    items: Sequence[GoldItem], outputs: Mapping[str, _ClaimOutput], texts: Mapping[str, str]
) -> S2Metrics:
    skipped = not_scored_pairs(items, NotScored.S2)
    spans_found = spans = selected_right = selected = spans_selected = 0
    quotes = quotes_given = 0
    for item in items:
        for claim in item.claims:
            if claim.ambiguous:
                continue
            output = outputs[claim.claim_id]
            scored = [p for p in claim.pairs if p.pair_id not in skipped]
            if not scored:
                continue
            if output.s2_ran:
                quotes += len(output.candidates)
                quotes_given += len(output.candidates) + output.discarded
            for pair in scored:
                passages = {
                    p.passage_id: p.offsets
                    for p in split_passages(texts[pair.text_hash], pair.checked_text)
                }
                references = [span.offsets for span in pair.evidence_spans]
                retrieved = [
                    passages[p] for p in output.retrieved.get(pair.source_id, ()) if p in passages
                ]
                chosen = [
                    passages[passage_id]
                    for source_id, passage_id in output.candidates
                    if source_id == pair.source_id and passage_id in passages
                ]
                spans += len(references)
                spans_found += sum(
                    any(p[0] <= s[0] and s[1] <= p[1] for p in retrieved) for s in references
                )
                spans_selected += sum(any(_overlaps(p, s) for p in chosen) for s in references)
                selected += len(chosen)
                selected_right += sum(any(_overlaps(p, s) for s in references) for p in chosen)
    return S2Metrics(
        retrieval_recall=Rate(spans_found, spans),
        selection_precision=Rate(selected_right, selected),
        selection_recall=Rate(spans_selected, spans),
        quotes_passed=Rate(quotes, quotes_given),
    )


def _intervals(
    items: Sequence[GoldItem], predictions: Predictions, *, seed: int, replicates: int
) -> dict[str, dict[str, Interval]]:
    primary = [claim for item in items for claim in item.claims if not claim.ambiguous]
    cluster_of = claim_clusters(items)
    clusters: dict[str, list[GoldClaim]] = {}
    for claim in primary:
        clusters.setdefault(cluster_of[claim.claim_id], []).append(claim)
    whole = claim_metrics(primary, predictions)
    found: dict[str, dict[str, Interval]] = {}
    for name in ("false_verified_rate", "critical_miss_rate", "verified_coverage", "review_load"):
        rate = getattr(whole, name)
        entry: dict[str, Interval] = {}
        if name in ("false_verified_rate", "critical_miss_rate") and rate.denominator:
            entry["exact"] = exact_binomial_interval(rate.numerator, rate.denominator)

        def statistic(claims: list[GoldClaim], name: str = name) -> float | None:
            value: float | None = getattr(claim_metrics(claims, predictions), name).value
            return value

        entry["bootstrap"] = cluster_bootstrap(
            clusters, statistic, replicates=replicates, seed=seed
        )
        found[name] = entry

    def macro(claims: list[GoldClaim]) -> float | None:
        return claim_metrics(claims, predictions).status.macro_f1

    found["status_macro_f1"] = {
        "bootstrap": cluster_bootstrap(clusters, macro, replicates=replicates, seed=seed)
    }
    return found


def _evidence_text(claim: GoldClaim) -> str:
    kinds = {pair.checked_text.value for pair in claim.pairs}
    return kinds.pop() if len(kinds) == 1 else ("none" if not kinds else "mixed")


def _breakdowns(
    items: Sequence[GoldItem], predictions: Predictions
) -> dict[str, dict[str, ClaimMetrics]]:
    views: dict[str, dict[str, list[GoldClaim]]] = {
        "domain": {},
        "origin": {},
        "evidence_text": {},
        "hard_case": {},
        "error_class": {},
    }
    for item in items:
        error_class = getattr(item.hidden, "error_class", None)
        for claim in item.claims:
            if claim.ambiguous:
                continue
            keys = {
                "domain": item.domain.value,
                "origin": item.origin.value,
                "evidence_text": _evidence_text(claim),
                "hard_case": item.hard_case.value if item.hard_case is not None else "none",
                "error_class": error_class.value if error_class is not None else "none",
            }
            for view, key in keys.items():
                views[view].setdefault(key, []).append(claim)
    return {
        view: {key: claim_metrics(groups[key], predictions) for key in sorted(groups)}
        for view, groups in views.items()
    }


def _cost(log_path: Path, claims: int) -> RunCost:
    totals: CostTotals = (
        summarize_costs(EventLog(log_path)).total if log_path.exists() else CostTotals()
    )
    per_claim = totals.known_cost_usd / claims if claims else None
    return RunCost(totals.calls, totals.known_cost_usd, totals.unknown_cost_calls, per_claim)


def _run(
    configuration: Configuration,
    number: int,
    *,
    items: Sequence[GoldItem],
    texts: Mapping[str, str],
    sources: Mapping[str, StoredSource],
    models: Mapping[str, str],
    roles: Mapping[str, str],
    config: ProjectConfig,
    provider: ModelProvider,
    directory: Path,
    budget_left: Decimal,
    allow_unknown_cost: bool,
    write_predictions: bool,
    seed: int,
    replicates: int,
    hide_small_groups: bool,
    streak: _FailureStreak,
    call_clock: Callable[[], float],
) -> RunScore:
    from utux.workspace.model_calls import LoggedModelCaller

    if budget_left <= 0:
        raise BudgetExhaustedError("the evaluation's budget is spent; no further run starts")
    directory.mkdir(parents=True, exist_ok=True)
    log_path = directory / "events.jsonl"
    budget = Budget(total_usd=float(budget_left), allow_unknown_cost=allow_unknown_cost)
    caller = _WatchedCaller(
        LoggedModelCaller(
            EventLog(log_path), provider, config.data_policy, budget, clock=call_clock
        ),
        streak,
    )
    calls_of: dict[str, int] = {}
    own = profiles.models_for(config)
    run_roles = dict(roles)
    if configuration is Configuration.SAME_MODEL:
        run_roles["verifier_s5"] = run_roles["verifier_s3"]
    outputs: dict[str, _ClaimOutput] = {}
    for item in items:
        for claim in item.claims:
            stored = [sources[p.pair_id] for p in claim.pairs]
            tracer = _TracingCaller(caller)
            before = caller.calls
            if configuration is Configuration.SINGLE_MODEL:
                output = _baseline_claim(
                    claim,
                    stored,
                    tracer,
                    models["baseline"],
                    own.output_limits,
                )
            else:
                output = _protocol_claim(
                    claim,
                    stored,
                    tracer,
                    run_roles,
                    own.families,
                    _VARIANTS[configuration],
                    own.output_limits,
                )
            output.calls = tuple(tracer.calls)
            outputs[claim.claim_id] = output
            calls_of[claim.claim_id] = caller.calls - before
    spend, model_time = _claim_spend(log_path, calls_of)
    predictions = Predictions(
        claims={cid: out.prediction for cid, out in outputs.items()},
        pairs={pid: p for out in outputs.values() for pid, p in out.s3.items()},
    )
    evaluation = evaluate(items, predictions)
    s5_pairs: PairMetrics | None = None
    kappa: float | None = None
    primary_pairs = [
        pair
        for item in items
        for claim in item.claims
        if not claim.ambiguous
        for pair in claim.pairs
    ]
    if configuration in (Configuration.FULL, Configuration.SAME_MODEL):
        s5_predictions = Predictions(
            claims=predictions.claims,
            pairs={pid: p for out in outputs.values() for pid, p in out.s5.items()},
        )
        s5_pairs = pair_metrics(
            primary_pairs, s5_predictions, not_scored_pairs(items, NotScored.S4)
        )
        labelled = [
            (s3.agreement_label.value, s5.agreement_label.value)
            for pair in primary_pairs
            if (s3 := predictions.pairs[pair.pair_id]).agreement_label is not None
            and (s5 := s5_predictions.pairs[pair.pair_id]).agreement_label is not None
        ]
        if labelled:
            kappa = cohens_kappa(labelled, [label.value for label in SourceLabel])
    s2 = None if configuration is Configuration.SINGLE_MODEL else _s2_metrics(items, outputs, texts)
    if write_predictions:
        rows = [
            EvaluationPrediction(
                schema_version=EvaluationPrediction.SCHEMA_VERSION,
                claim_id=cid,
                status=out.prediction.status,
                sent_to_review=out.prediction.sent_to_review,
                failure_reason=out.prediction.failure_reason,
                pairs={
                    pid: PredictionPairPart(
                        s3=p.agreement_label,
                        s5=None if (s5p := out.s5.get(pid)) is None else s5p.agreement_label,
                        flags=tuple(sorted(p.scope_flags)),
                    )
                    for pid, p in out.s3.items()
                },
            )
            for cid, out in outputs.items()
        ]
        atomic_write_text(directory / PREDICTIONS_FILE, "".join(r.to_json_line() for r in rows))
        # Dev only: traces hold source text and model output (maintainer, 2026-12-20).
        traces = directory / TRACES_DIRECTORY
        traces.mkdir(exist_ok=True)
        for cid, out in outputs.items():
            trace = EvaluationTrace(
                schema_version=EvaluationTrace.SCHEMA_VERSION,
                claim_id=cid,
                configuration=configuration,
                run=number,
                retrieval=RetrievalPart.model_validate(retrieval_settings()),
                calls=out.calls,
                steps={k: _redacted(v) for k, v in out.steps.items()},
                failed_step=out.failed_step,
                failure=out.failure,
            )
            atomic_write_text(traces / f"{cid}.json", trace.to_json())
    claims_run = sum(len(item.claims) for item in items)
    return RunScore(
        configuration=configuration,
        run=number,
        evaluation=evaluation,
        s5_pairs=s5_pairs,
        s3_s5_kappa=kappa,
        s2=s2,
        intervals=_intervals(items, predictions, seed=seed, replicates=replicates),
        breakdowns=_breakdowns(items, predictions),
        cost=_cost(log_path, claims_run),
        statuses={cid: out.prediction.status for cid, out in outputs.items()},
        spend=spend,
        model_time_ms=model_time,
        hide_small_groups=hide_small_groups,
    )


def _claim_spend(
    log_path: Path, calls_of: Mapping[str, int]
) -> tuple[dict[str, CostTotals], dict[str, int]]:
    """Each claim's cost totals and model time, from the run's `model_call` events in order.

    Claims run one after another and each call writes one `model_call`
    event, so the events split by the claims' call counts. Cost follows
    `CostTotals`: a local provider's unpriced call is zero, an external
    one's is unknown. Model time is the summed `duration_ms`.
    """
    events = (
        [e for e in EventLog(log_path) if e.type is EventType.MODEL_CALL]
        if log_path.exists()
        else []
    )
    if len(events) != sum(calls_of.values()):
        raise GoldSetError(
            f"{log_path} holds {len(events)} model calls, but the run made "
            f"{sum(calls_of.values())}; the cost per claim cannot be attributed"
        )
    spend: dict[str, CostTotals] = {}
    model_time: dict[str, int] = {}
    position = 0
    for claim_id, count in calls_of.items():
        own = events[position : position + count]
        position += count
        totals = CostTotals()
        for event in own:
            totals = totals.add(event)
        spend[claim_id] = totals
        model_time[claim_id] = sum(e.duration_ms or 0 for e in own)
    return spend, model_time


def _paired(
    items: Sequence[GoldItem], full: RunScore, other: RunScore, *, seed: int, replicates: int
) -> Paired:
    """The paired bootstrap of cost and model time per claim, `other` minus `full`."""
    cluster_of = claim_clusters(items)
    claim_ids = [claim.claim_id for item in items for claim in item.claims]
    unknown = sum(run.spend[cid].unknown_cost_calls for run in (full, other) for cid in claim_ids)
    cost_differences = {
        cid: float(other.spend[cid].known_cost_usd - full.spend[cid].known_cost_usd)
        for cid in claim_ids
    }
    time_differences = {
        cid: float(other.model_time_ms[cid] - full.model_time_ms[cid]) for cid in claim_ids
    }

    def bootstrap(differences: Mapping[str, float]) -> BootstrapInterval:
        clusters: dict[str, list[float]] = {}
        for cid in claim_ids:
            clusters.setdefault(cluster_of[cid], []).append(differences[cid])
        return cluster_bootstrap(
            clusters,
            lambda values: statistics.fmean(values) if values else None,
            replicates=replicates,
            seed=seed,
        )

    return Paired(
        run=other.run,
        claims=len(claim_ids),
        cost_usd=None if unknown else bootstrap(cost_differences),
        cost_unknown_calls=unknown,
        model_time_ms=bootstrap(time_differences),
    )


def _mcnemar(items: Sequence[GoldItem], full: RunScore, other: RunScore) -> McNemar:
    references = {
        claim.claim_id: claim.status.value
        for item in items
        for claim in item.claims
        if not claim.ambiguous
    }
    first, second = full.statuses, other.statuses
    b = sum(first[cid].value == r and second[cid].value != r for cid, r in references.items())
    c = sum(first[cid].value != r and second[cid].value == r for cid, r in references.items())
    return McNemar(other.run, b, c, exact_mcnemar(b, c))


# The evaluation --------------------------------------------------------------------------------


def evaluation_provider(config: ProjectConfig) -> ModelProvider:
    """The model provider of the system configuration's profile.

    Raises:
        EvaluationRefusedError: The profile's provider needs an API key and
            its variable is not set, or holds only whitespace. No call is made.
    """
    variable = profiles.key_variable_for_profile(config.profile)
    if variable is not None and not os.environ.get(variable, "").strip():
        raise EvaluationRefusedError(
            f"{variable} is not set: the {config.profile} profile's provider needs it. "
            "No model call was made"
        )
    return profiles.provider_for_profile(
        config.profile, local_base_url=config.local_server.base_url
    )


def _write_record(directory: Path, record: Mapping[str, object]) -> None:
    """Write the record through its contract, so that a record that breaks it is never written.

    Raises:
        ContractValidationError: The record breaks its contract: a bug, never a fallback.
    """
    path = directory / EVALUATION_FILE
    atomic_write_text(path, EvaluationRecord.validate_document(record, str(path)).to_json())


def _next_id(out: Path) -> str:
    numbers = [int(p.name[3:]) for p in out.glob("ev-*") if p.name[3:].isdigit()]
    return f"ev-{max(numbers, default=0) + 1:04d}"


def _refuse_before_start(
    split: GoldSplit, runs: int, test_look: bool, repository: Path | None
) -> None:
    if split is GoldSplit.TEST:
        if not test_look:
            raise EvaluationRefusedError(
                "a run on the test split is a test look: give --test-look to make one. Test "
                "looks are limited (RFC-002 section 6), and each one is recorded"
            )
        problem = protocol_lock_problem(repository or default_repository())
        if problem is not None:
            raise EvaluationRefusedError(f"no test look: {problem}")
        if runs != RUNS:
            raise EvaluationRefusedError(
                f"a test run takes three runs per configuration (RFC-002 section 8); got {runs}"
            )
    elif not 1 <= runs <= RUNS:
        raise EvaluationRefusedError(f"--runs must be 1, 2 or 3 on the dev split; got {runs}")


def evaluate_release(
    release: Path,
    *,
    sources: Path,
    split: GoldSplit,
    project: Path,
    provider: ModelProvider | None = None,
    out: Path,
    budget_usd: Decimal,
    configurations: Sequence[Configuration] = tuple(Configuration),
    runs: int = RUNS,
    allow_unknown_cost: bool = False,
    price_from: Path | None = None,
    test_look: bool = False,
    repository: Path | None = None,
    seed: int = DEFAULT_SEED,
    replicates: int = DEFAULT_REPLICATES,
    clock: Callable[[], datetime] = _now,
    call_clock: Callable[[], float] = time.monotonic,
    report: Callable[[str], None] = lambda line: None,
) -> EvaluationResult:
    """Score the protocol and its baselines on one split of a frozen release.

    Args:
        release: The frozen release, a JSON Lines file of gold items.
        sources: The directory of the source texts, `<hash>.txt`.
        split: `dev`, or `test` for a test look.
        project: The utux project whose `utux.yaml` is the system configuration.
        provider: The model provider; by default the profile's.
        out: The directory of evaluations, outside any git work tree.
        budget_usd: The most this evaluation may spend.
        configurations: The configurations to score, run in the order of `Configuration`.
        runs: Runs per configuration: three, or fewer on dev.
        allow_unknown_cost: Go on when a model's price is unknown.
        price_from: Another directory of evaluations whose past calls also
            price the estimate.
        test_look: Confirm a run on the test split.
        repository: The repository whose tag locks the protocol; by default
            the one this package was loaded from.
        seed: The seed of the cluster bootstrap.
        replicates: The bootstrap's replicates.
        clock: The time source.
        call_clock: The monotonic clock of each model call's duration, in seconds.
        report: Called with the estimate before the first call, then with progress.

    Raises:
        EvaluationRefusedError: The run may not start: a test look not
            confirmed or before the lock, a test look from a tree with
            uncommitted changes, runs out of range, `price_from` not a
            directory, an unknown price,
            an estimate over the budget, or the profile's API key not set.
            Nothing was called or written.
        GoldSetError: `out` is inside a git work tree, a source text is
            missing or does not match its hash, or a source breaks the
            source record's contract. Nothing was called or written.
        BudgetExhaustedError: The budget ran out during a run.
        EvaluationStoppedError: Five model calls in a row failed. The runs'
            model-call logs are kept; no evaluation.json is.
    """
    _refuse_before_start(split, runs, test_look, repository)
    code = code_identity(repository or default_repository())
    if split is GoldSplit.TEST and (code.commit is None or code.tree_clean is not True):
        raise EvaluationRefusedError(
            "no test look: the working tree has uncommitted changes (a tracked file, or an "
            "untracked file under src/), or no commit could be read. Commit or stash them, so "
            "that the look's configuration is the commit's"
        )
    if price_from is not None and not price_from.is_dir():
        raise EvaluationRefusedError(f"--price-from {price_from} is not a directory")
    if budget_usd <= 0:
        raise EvaluationRefusedError("--budget-usd must be more than zero")
    ensure_outside_git(out)
    chosen_configurations = [c for c in Configuration if c in set(configurations)]
    if not chosen_configurations:
        raise EvaluationRefusedError("no configuration to score")
    config = load_project_config(project / CONFIG_FILE)
    routing = resolve_routing(config)
    roles = dict(routing.models)
    items = [item for item in read_gold_release(release) if item.split is split]
    if not items:
        raise EvaluationRefusedError(f"the release has no {split.value} items")
    texts = read_source_texts(items, sources)
    started = _stamp(clock())
    stored = stored_sources(items, texts, retrieved_at=started)
    estimate = estimate_evaluation(
        out, items, roles, chosen_configurations, runs, price_from=price_from
    )
    if estimate.unknown_models and not allow_unknown_cost:
        raise EvaluationRefusedError(
            f"the price of {', '.join(estimate.unknown_models)} is unknown: no earlier "
            f"evaluation in {', '.join(estimate.priced_from)} has a call of it with a known "
            "cost. Give --price-from DIR to price it from earlier evaluations in another "
            "directory, or --allow-unknown-cost to go on without an estimate"
        )
    if estimate.usd is not None and estimate.usd > budget_usd:
        raise EvaluationRefusedError(
            f"the evaluation estimates {shown_usd(estimate.usd)} USD for {estimate.calls} model "
            f"calls, more than the budget of {shown_usd(budget_usd)} USD. The estimate is the "
            "mean cost of past calls, not a price. Per model:\n" + "\n".join(estimate.breakdown())
        )
    for line in estimate.lines():
        report(line)
    # Built after every refusal, so that a refusal is never hidden by a provider's error.
    model_provider = provider if provider is not None else evaluation_provider(config)
    out.mkdir(parents=True, exist_ok=True)
    evaluation_id = _next_id(out)
    directory = out / evaluation_id
    directory.mkdir()
    content_hash = hash_file(release)
    earlier_looks = 0
    if split is GoldSplit.TEST:
        looks = out / LOOKS_FILE
        previous = looks.read_text(encoding="utf-8").splitlines() if looks.exists() else []
        earlier_looks = len([line for line in previous if line.strip()])
        look = EvaluationLook(
            schema_version=EvaluationLook.SCHEMA_VERSION,
            looked_at=started,
            evaluation_id=evaluation_id,
            content_hash=content_hash,
            gold_version=items[0].gold_version,
            configurations=tuple(chosen_configurations),
            runs=3,
            utux_version=code.utux_version,
            commit=code.commit,
        )
        # A look counts once it starts, whether or not it finishes.
        atomic_write_text(looks, "".join(f"{line}\n" for line in previous) + look.to_json_line())
        report(f"Earlier test looks: {earlier_looks}")
    summaries = {
        c: ConfigurationSummary(
            c,
            _models(c, roles),
            c is Configuration.SAME_MODEL,
            output_limits={
                model: output_limit(model, profiles.models_for(config).output_limits)
                for model in sorted(set(_models(c, roles).values()))
            },
        )
        for c in chosen_configurations
    }
    has_system_generated = any(item.origin.value == "system_generated" for item in items)
    record: dict[str, object] = {
        "schema_version": SCHEMA_VERSION,
        "evaluation_id": evaluation_id,
        "started_at": started,
        "split": split.value,
        "protocol": CHECK,
        "prompt_versions": {
            **{step: version for step, version in PROMPTS.items() if step != "s1"},
            "baseline": BASELINE_PROMPT,
        },
        "max_output_tokens": MAX_OUTPUT_TOKENS,
        "retrieval": retrieval_settings(),
        "code": code.model_dump(mode="json"),
        "release": {
            "file": release.name,
            "content_hash": content_hash,
            "gold_version": items[0].gold_version,
        },
        "claims": sum(1 for item in items for claim in item.claims if not claim.ambiguous),
        "ambiguous_claims": sum(1 for item in items for claim in item.claims if claim.ambiguous),
        "runs": runs,
        "seed": seed,
        "replicates": replicates,
        "budget_usd": str(budget_usd),
        "estimate": estimate.to_json(),
        "reweighted_false_verified_rate": {
            "computable": False,
            "reason": (
                "system_generated items are present, but the re-weighting is not computed "
                "before gold v1"
                if has_system_generated
                else "the release has no system_generated items"
            ),
        },
        "notes": list(NOTES),
        "configurations": {},
        "mcnemar": {},
        "paired": {},
    }
    record["test_look"] = {"earlier_looks": earlier_looks} if split is GoldSplit.TEST else None
    spent = Decimal(0)
    streak = _FailureStreak()
    try:
        for configuration in chosen_configurations:
            for number in range(1, runs + 1):
                run_dir = directory / "runs" / f"{configuration.value}-r{number}"
                score = _run(
                    configuration,
                    number,
                    items=items,
                    texts=texts,
                    sources=stored,
                    models=summaries[configuration].models,
                    roles=roles,
                    config=config,
                    provider=model_provider,
                    directory=run_dir,
                    budget_left=budget_usd - spent,
                    allow_unknown_cost=allow_unknown_cost,
                    write_predictions=split is GoldSplit.DEV,
                    seed=seed,
                    replicates=replicates,
                    hide_small_groups=split is GoldSplit.TEST,
                    streak=streak,
                    call_clock=call_clock,
                )
                spent += score.cost.known_usd
                summaries[configuration].runs.append(score)
                record["configurations"] = {c.value: s.to_json() for c, s in summaries.items()}
                _write_record(directory, record)
                report(f"Done: {configuration.value}, run {number}")
    except EvaluationStoppedError:
        # A stopped evaluation keeps its runs' model-call logs, but no record of metrics.
        (directory / EVALUATION_FILE).unlink(missing_ok=True)
        raise
    mcnemar: dict[Configuration, tuple[McNemar, ...]] = {}
    if Configuration.FULL in summaries:
        full_runs = summaries[Configuration.FULL].runs
        for configuration, summary in summaries.items():
            if configuration is Configuration.FULL:
                continue
            mcnemar[configuration] = tuple(
                _mcnemar(items, full, other)
                for full, other in zip(full_runs, summary.runs, strict=False)
            )
    record["mcnemar"] = {c.value: [asdict(test) for test in tests] for c, tests in mcnemar.items()}
    paired: dict[Configuration, tuple[Paired, ...]] = {}
    if Configuration.FULL in summaries:
        for configuration, summary in summaries.items():
            if configuration is not Configuration.FULL:
                paired[configuration] = tuple(
                    _paired(items, full, other, seed=seed, replicates=replicates)
                    for full, other in zip(
                        summaries[Configuration.FULL].runs, summary.runs, strict=False
                    )
                )
    record["paired"] = {c.value: [p.to_json() for p in tests] for c, tests in paired.items()}
    _write_record(directory, record)
    return EvaluationResult(
        evaluation_id,
        directory,
        split,
        estimate,
        summaries,
        mcnemar,
        earlier_looks,
        record,
        paired,
    )
