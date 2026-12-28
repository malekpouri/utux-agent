"""The files `utux eval verify` writes, and their contracts (M2-17).

Three files, each with its own `schema_version` (maintainer, 2026-12-18):

- `EvaluationRecord`: `<out>/<evaluation id>/evaluation.json`, the record
  of one evaluation. It holds counts, rates and intervals only: no item
  id, label or text.
- `EvaluationLook`: one line of `<out>/test-looks.jsonl`, one test look.
- `EvaluationPrediction`: one line of a dev run's `predictions.jsonl`, one
  claim's predicted status and labels, for error analysis. A test
  evaluation never has one.

On the test split a breakdown group of fewer than `MIN_GROUP_ON_TEST`
claims is written as `SMALL_GROUP`, with no counts or metrics, so that the
numbers of a small group cannot tell how the system did on its few claims.
The dev split shows every group.

The configurations scored, the protocol and its baselines of RFC-002
section 8, are named here so that the scoring and the contracts share one
list. `utux validate` checks these files where they live in a project, in
`evaluations/` (`utux.workspace.validation`).
"""

import json
from enum import StrEnum
from pathlib import Path
from typing import Annotated, ClassVar, Literal, Self

from pydantic import Field, StrictBool, StrictInt, field_validator, model_validator
from pydantic_core import InitErrorDetails, PydanticCustomError

from utux.evalkit.gold import GoldSplit
from utux.interfaces.tool_provider import JsonValue
from utux.schemas.base import ContractDocument, ContractPart, field_problem, raise_field_problems
from utux.schemas.claim_ledger import ClaimStatus, ScopeFlag, SourceLabel
from utux.schemas.common import Count, NonEmptyText, PositiveInt, Sha256Hash, UtcTimestamp
from utux.schemas.json_io import read_json


class Configuration(StrEnum):
    """The configurations scored: the protocol and its baselines (RFC-002 section 8)."""

    FULL = "full"
    SINGLE_MODEL = "single_model"
    S1_S3 = "s1_s3"
    SAME_MODEL = "same_model"


MIN_GROUP_ON_TEST = 10
"""The fewest claims a breakdown group needs on the test split to show its numbers."""
SMALL_GROUP = "<10"
"""What a test breakdown group of fewer than `MIN_GROUP_ON_TEST` claims is written as."""

Probability = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False, strict=True)]
Number = Annotated[float, Field(allow_inf_nan=False, strict=True)]
Kappa = Annotated[float, Field(ge=-1, le=1, allow_inf_nan=False, strict=True)]
UsdText = Annotated[str, Field(pattern=r"^-?[0-9]+(\.[0-9]+)?([eE][+-]?[0-9]+)?$", strict=True)]
"""An amount in USD as decimal text, so that no rounding of a float enters the record."""
EvaluationId = Annotated[str, Field(pattern=r"^ev-[0-9]{4,}$", strict=True)]
"""An evaluation's id: `ev-` and a number of at least four digits, as its directory is named."""


# Metrics -----------------------------------------------------------------------------------------


class RatePart(ContractPart):
    """A rate on its stated unit: `utux.evalkit.metrics.Rate`."""

    numerator: Count
    denominator: Count
    value: Probability | None


class LabelScorePart(ContractPart):
    """The counts and scores of one label: `utux.evalkit.metrics.LabelScore`."""

    tp: Count
    fp: Count
    fn: Count
    precision: Probability | None
    recall: Probability | None
    f1: Probability | None
    false_positive_rate: Probability | None


class LabelScoresPart(ContractPart):
    """Per-label scores and their macro-F1: `utux.evalkit.metrics.LabelScores`."""

    per_label: dict[str, LabelScorePart]
    macro_f1: Probability | None
    micro: LabelScorePart | None


class ExpertReviewPart(LabelScorePart):
    """The review flag against `expert_would_review`: `utux.evalkit.metrics.ExpertReview`."""

    claims: Count


class ClaimMetricsPart(ContractPart):
    """Claim-level metrics: `utux.evalkit.metrics.ClaimMetrics`."""

    claims: Count
    status: LabelScoresPart
    false_verified_rate: RatePart
    critical_miss_rate: RatePart
    verified_coverage: RatePart
    review_load: RatePart
    failure_rate: RatePart
    failure_reasons: dict[str, Count]
    wrong_status_flagged: RatePart
    # Absent from records written before 2026-12-28.
    expert_review: ExpertReviewPart | None = None


class PairMetricsPart(ContractPart):
    """Pair-level metrics: `utux.evalkit.metrics.PairMetrics`."""

    pairs: Count
    agreement_label: LabelScoresPart
    scope_pairs: Count
    scope_flags: LabelScoresPart


class EvaluationMetricsPart(ContractPart):
    """The metrics of one run: `utux.evalkit.metrics.Evaluation`."""

    claims: ClaimMetricsPart
    pairs: PairMetricsPart
    ambiguous_claims: ClaimMetricsPart
    ambiguous_pairs: PairMetricsPart


class S2Part(ContractPart):
    """S2's retrieval and selection of passages."""

    k_full_text: PositiveInt
    retrieval_recall: RatePart
    selection_precision: RatePart
    selection_recall: RatePart
    quotes_passed: RatePart


class ExactIntervalPart(ContractPart):
    """An exact binomial interval."""

    lower: Probability
    upper: Probability


class BootstrapIntervalPart(ContractPart):
    """A cluster-bootstrap percentile interval."""

    estimate: Probability | None
    lower: Probability | None
    upper: Probability | None
    used: Count
    undefined: Count


class IntervalsPart(ContractPart):
    """A metric's intervals. `exact` is null where no exact interval is computed."""

    exact: ExactIntervalPart | None
    bootstrap: BootstrapIntervalPart


class RunCostPart(ContractPart):
    """The cost of one run, from its own `model_call` events."""

    calls: Count
    known_usd: UsdText
    unknown_cost_calls: Count
    per_claim_usd: UsdText | None


Breakdown = dict[str, ClaimMetricsPart | Literal["<10"]]


class RunPart(ContractPart):
    """The numbers of one run of one configuration."""

    run: PositiveInt
    metrics: EvaluationMetricsPart
    s5_pairs: PairMetricsPart | None
    s3_s5_kappa: Kappa | None
    s2: S2Part | None
    intervals: dict[str, IntervalsPart]
    breakdowns: dict[str, Breakdown]
    cost: RunCostPart


class SummaryPart(ContractPart):
    """A headline metric over the runs: its mean and range, null where undefined."""

    mean: Number | None
    range: tuple[Number, Number] | None


class ConfigurationPart(ContractPart):
    """A configuration's models, the output limit of each, its runs and summary.

    `output_limits` holds the limit every request to a model asked for, by
    model id (maintainer, 2026-12-27). When it is given, each model of
    `models` has one (`output_limit_missing`). A record written before it
    has no such key and reads as empty; its limit is the record's
    `max_output_tokens`.
    """

    models: dict[str, NonEmptyText]
    output_limits: dict[NonEmptyText, PositiveInt] = Field(default_factory=dict)
    same_model_baseline: StrictBool
    runs: tuple[RunPart, ...]
    summary: dict[str, SummaryPart]
    mean_cost_usd: UsdText | None

    @model_validator(mode="after")
    def _a_limit_for_each_model(self) -> Self:
        missing = sorted(set(self.models.values()) - set(self.output_limits))
        if self.output_limits and missing:
            raise_field_problems(
                type(self).__name__,
                [
                    field_problem(
                        "output_limit_missing",
                        f"no output limit is recorded for {', '.join(missing)}",
                        "output_limits",
                    )
                ],
            )
        return self


GitCommit = Annotated[str, Field(pattern=r"^[0-9a-f]{40}$", strict=True)]
"""A full git commit id, 40 lower-case hex digits."""


class EstimatePart(ContractPart):
    """The estimate made before the first call.

    `priced_from` lists the directories whose earlier evaluations priced it:
    `--out`, then `--price-from` if given. A record written before it has no
    such key and reads as empty.
    """

    calls: Count
    per_model: dict[str, Count]
    estimated_cost_usd: UsdText | None
    unknown_models: tuple[NonEmptyText, ...]
    upper_calls: Count
    upper_cost_usd: UsdText | None
    priced_from: tuple[NonEmptyText, ...] = ()


class McNemarPart(ContractPart):
    """The exact McNemar test of a baseline against the full protocol, for one run index."""

    run: PositiveInt
    b: Count
    c: Count
    p_value: Probability


class DifferencePart(ContractPart):
    """A paired cluster-bootstrap interval of a mean difference per claim, baseline minus full."""

    estimate: Number | None
    lower: Number | None
    upper: Number | None
    used: Count
    undefined: Count


class PairedPart(ContractPart):
    """The paired bootstrap of cost and model time, a baseline against full, for one run index.

    `cost_usd` is null exactly when a call of either run had an unknown cost,
    and `cost_unknown_calls` counts those calls (`cost_with_unknown_calls`,
    `cost_missing`). `model_time_ms` is the summed `duration_ms` of a
    claim's model calls.
    """

    run: PositiveInt
    claims: Count
    cost_usd: DifferencePart | None
    cost_unknown_calls: Count
    model_time_ms: DifferencePart

    @model_validator(mode="after")
    def _cost_follows_unknown_calls(self) -> Self:
        problems: list[InitErrorDetails] = []
        if self.cost_unknown_calls and self.cost_usd is not None:
            problems.append(
                field_problem(
                    "cost_with_unknown_calls",
                    "a cost comparison is not computable when a call had an unknown cost",
                    "cost_usd",
                )
            )
        if not self.cost_unknown_calls and self.cost_usd is None:
            problems.append(
                field_problem(
                    "cost_missing",
                    "the cost comparison is computed when every call's cost is known",
                    "cost_usd",
                )
            )
        raise_field_problems(type(self).__name__, problems)
        return self


class ReweightingPart(ContractPart):
    """Whether the re-weighted false-verified rate was computed, and why not."""

    computable: StrictBool
    reason: NonEmptyText


class ReleasePart(ContractPart):
    """The release scored."""

    file: NonEmptyText
    content_hash: Sha256Hash
    gold_version: NonEmptyText


class EarlierLooksPart(ContractPart):
    """What a test evaluation records of earlier looks."""

    earlier_looks: Count


# The files ---------------------------------------------------------------------------------------


class RetrievalPart(ContractPart):
    """What decided the passages shown to the steps: the splitter, k and the table view."""

    splitter: NonEmptyText
    full_text_k: PositiveInt
    tables: NonEmptyText
    table_max_characters: PositiveInt


class CodePart(ContractPart):
    """The code that ran: the utux version, and the git commit with whether the tree was clean.

    `commit` and `tree_clean` are null when the package was not loaded from
    a git work tree. A clean tree has no change to a tracked file and no
    untracked file under `src/`.
    """

    utux_version: NonEmptyText
    commit: GitCommit | None
    tree_clean: StrictBool | None


class EvaluationRecord(ContractDocument):
    """The record of one evaluation, `evaluation.json`.

    Rules between fields:

    - A test evaluation has `test_look` (`test_look_missing`); a dev one
      has it null (`test_look_on_dev`).
    - On test, a breakdown group of fewer than `MIN_GROUP_ON_TEST` claims
      is `SMALL_GROUP` (`small_group_on_test`); on dev no group is
      (`small_group_on_dev`).
    - No configuration has more runs than `runs` (`more_runs_than_stated`).
    - `max_output_tokens` is the default limit, asked for by every request
      to a model without its own in `models.output_limits`; each
      configuration's `output_limits` gives the limit of each of its models.
      A record written before the limit has no such key and reads as none.
    - `paired` holds the paired bootstrap of cost and model time (M2-20); a
      record written before it has no such key and reads as none.
    - `code` names the code that ran (maintainer, 2026-12-27). A test
      evaluation has a commit (`code_missing_on_test`) and a clean tree
      (`tree_changed_on_test`);
      a dev record written before it has no such key and reads as none.
    - `retrieval` names the passage splitter, k and the table view
      (`tables@1`, M2-18); a record written before it has no such key and
      reads as none.
    """

    SCHEMA_VERSION: ClassVar[int] = 1

    evaluation_id: EvaluationId
    started_at: UtcTimestamp
    split: GoldSplit
    protocol: NonEmptyText
    prompt_versions: dict[str, NonEmptyText]
    max_output_tokens: PositiveInt | None = None
    retrieval: RetrievalPart | None = None
    release: ReleasePart
    claims: Count
    ambiguous_claims: Count
    runs: Annotated[int, Field(ge=1, le=3, strict=True)]
    seed: StrictInt
    replicates: PositiveInt
    budget_usd: UsdText
    estimate: EstimatePart
    reweighted_false_verified_rate: ReweightingPart
    notes: tuple[NonEmptyText, ...]
    configurations: dict[Configuration, ConfigurationPart]
    mcnemar: dict[Configuration, tuple[McNemarPart, ...]]
    test_look: EarlierLooksPart | None
    paired: dict[Configuration, tuple[PairedPart, ...]] = Field(default_factory=dict)
    code: CodePart | None = None

    @model_validator(mode="after")
    def _rules(self) -> Self:
        problems: list[InitErrorDetails] = []
        test = self.split is GoldSplit.TEST
        if test and (self.code is None or self.code.commit is None):
            problems.append(
                field_problem(
                    "code_missing_on_test", "a test evaluation records its commit", "code"
                )
            )
        elif test and self.code is not None and self.code.tree_clean is not True:
            problems.append(
                field_problem(
                    "tree_changed_on_test",
                    "a test evaluation runs from a tree with no uncommitted change",
                    "code",
                    "tree_clean",
                )
            )
        if test and self.test_look is None:
            problems.append(
                field_problem(
                    "test_look_missing", "a test evaluation records its earlier looks", "test_look"
                )
            )
        if not test and self.test_look is not None:
            problems.append(
                field_problem(
                    "test_look_on_dev", "a dev evaluation is not a test look", "test_look"
                )
            )
        for configuration, part in self.configurations.items():
            name = configuration.value
            if len(part.runs) > self.runs:
                problems.append(
                    field_problem(
                        "more_runs_than_stated",
                        f"{len(part.runs)} runs, more than the {self.runs} the record states",
                        "configurations",
                        name,
                        "runs",
                    )
                )
            for index, run in enumerate(part.runs):
                for view, groups in run.breakdowns.items():
                    for key, group in groups.items():
                        where = ("configurations", name, "runs", index, "breakdowns", view, key)
                        if test and not isinstance(group, str) and group.claims < MIN_GROUP_ON_TEST:
                            problems.append(
                                field_problem(
                                    "small_group_on_test",
                                    f"a test group of fewer than {MIN_GROUP_ON_TEST} claims "
                                    f'is written as "{SMALL_GROUP}", with no counts or metrics',
                                    *where,
                                )
                            )
                        if not test and isinstance(group, str):
                            problems.append(
                                field_problem(
                                    "small_group_on_dev",
                                    "a dev evaluation shows every group with its numbers",
                                    *where,
                                )
                            )
        raise_field_problems(type(self).__name__, problems)
        return self


class EvaluationLook(ContractDocument):
    """One line of `test-looks.jsonl`: a test look, recorded when it starts.

    `utux_version` and `commit` name the code that ran (maintainer,
    2026-12-27); a line written before them has neither and reads as none.
    """

    SCHEMA_VERSION: ClassVar[int] = 1

    looked_at: UtcTimestamp
    evaluation_id: EvaluationId
    content_hash: Sha256Hash
    gold_version: NonEmptyText
    configurations: Annotated[tuple[Configuration, ...], Field(json_schema_extra={"minItems": 1})]
    runs: Literal[3]
    utux_version: NonEmptyText | None = None
    commit: GitCommit | None = None

    @field_validator("configurations")
    @classmethod
    def _some_configuration(cls, value: tuple[Configuration, ...]) -> tuple[Configuration, ...]:
        # Checked after the items, so that an unknown configuration is reported alone.
        if not value:
            raise PydanticCustomError("too_short", "at least one configuration is looked at")
        return value

    def to_json_line(self) -> str:
        """The look as one line of JSON that ends with a newline."""
        return json.dumps(self.model_dump(mode="json"), ensure_ascii=False) + "\n"


class PredictionPairPart(ContractPart):
    """One pair's predicted labels: S3's, S5's where it ran, and the scope flags."""

    s3: SourceLabel | None
    s5: SourceLabel | None
    flags: tuple[ScopeFlag, ...]


class EvaluationPrediction(ContractDocument):
    """One line of a dev run's `predictions.jsonl`: one claim's prediction."""

    SCHEMA_VERSION: ClassVar[int] = 1

    claim_id: NonEmptyText
    status: ClaimStatus
    sent_to_review: StrictBool
    failure_reason: NonEmptyText | None
    pairs: dict[NonEmptyText, PredictionPairPart]

    def to_json_line(self) -> str:
        """The prediction as one line of JSON that ends with a newline."""
        return json.dumps(self.model_dump(mode="json"), ensure_ascii=False) + "\n"


def load_evaluation_record(path: Path) -> EvaluationRecord:
    """Read and validate an `evaluation.json`.

    Raises:
        ContractValidationError: The file cannot be read or is not valid.
    """
    return EvaluationRecord.validate_document(read_json(path), str(path))


def load_evaluation_look(path: Path) -> EvaluationLook:
    """Read and validate a file that holds one test look as a JSON document.

    Raises:
        ContractValidationError: The file cannot be read or is not valid.
    """
    return EvaluationLook.validate_document(read_json(path), str(path))


def load_evaluation_prediction(path: Path) -> EvaluationPrediction:
    """Read and validate a file that holds one prediction as a JSON document.

    Raises:
        ContractValidationError: The file cannot be read or is not valid.
    """
    return EvaluationPrediction.validate_document(read_json(path), str(path))


# The trace of one claim in a dev run (maintainer, 2026-12-20) -------------------------------------


class TraceErrorPart(ContractPart):
    """An error, with any key in the environment redacted from its message."""

    type: NonEmptyText
    http_status: PositiveInt | None
    message: NonEmptyText


class TraceCallPart(ContractPart):
    """One model call: its raw output, or the error it raised (`output_or_error`)."""

    actor: NonEmptyText
    prompt_version: NonEmptyText | None
    model: NonEmptyText
    retry_reason: NonEmptyText | None
    raw_output: str | None
    error: TraceErrorPart | None

    @model_validator(mode="after")
    def _output_or_error(self) -> Self:
        if (self.raw_output is None) == (self.error is None):
            raise_field_problems(
                type(self).__name__,
                [
                    field_problem(
                        "output_or_error",
                        "a call has either its raw output or its error",
                        "raw_output",
                    )
                ],
            )
        return self


class EvaluationTrace(ContractDocument):
    """The trace of one claim in one dev run, `runs/<run>/traces/<claim_id>.json`.

    It keeps what the steps need for error analysis: every model call's raw
    output or error, the steps as `run_protocol` wrote them, and the step
    that failed with its error. Outputs and messages have any key in the
    environment redacted. A trace holds source text and model output, so
    it is kept outside the repository and never shared, and it is never
    written for a test evaluation.

    Rules: `failed_step` and `failure` are both set or both null
    (`failure_without_step`, `step_without_failure`). `retrieval` names the
    splitter, k and the table view; a trace written before `tables@1` has
    no such key and reads as none.
    """

    SCHEMA_VERSION: ClassVar[int] = 1

    claim_id: NonEmptyText
    configuration: Configuration
    run: Annotated[int, Field(ge=1, le=3, strict=True)]
    retrieval: RetrievalPart | None = None
    calls: tuple[TraceCallPart, ...]
    steps: dict[str, JsonValue]
    failed_step: NonEmptyText | None
    failure: TraceErrorPart | None

    @model_validator(mode="after")
    def _failure_and_step(self) -> Self:
        problems: list[InitErrorDetails] = []
        if self.failure is not None and self.failed_step is None:
            problems.append(
                field_problem(
                    "failure_without_step", "a failure names the step that failed", "failed_step"
                )
            )
        if self.failed_step is not None and self.failure is None:
            problems.append(
                field_problem("step_without_failure", "a failed step has its failure", "failure")
            )
        raise_field_problems(type(self).__name__, problems)
        return self


def load_evaluation_trace(path: Path) -> EvaluationTrace:
    """Read and validate a claim's trace.

    Raises:
        ContractValidationError: The file cannot be read or is not valid.
    """
    return EvaluationTrace.validate_document(read_json(path), str(path))
