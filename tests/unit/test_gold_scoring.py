"""M2-17: scoring the protocol on a gold release (RFC-002 sections 7 and 8).

Synthetic releases only (`eval_fakes`); no real gold item is read. The four
dev items and what the fake models answer, by configuration:

| Item | Reference | S3 | S5 | Baseline | full | single_model | s1_s3 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| G9100 | verified | entails | entails | entails | verified | verified | verified |
| G9101 | contradicted | entails | entails | entails | verified | verified | verified |
| G9102 | insufficient_evidence | neutral | neutral | neutral | insuff. | insuff. | insuff. |
| G9103 | verified | entails | contradicts | entails | insufficient, review | verified | verified |

The full protocol, by hand: false-verified rate 1/2 (G9101 of G9100 and
G9101), critical miss rate 1/1, verified coverage 1/2, review load 1/4.
The single-model baseline: false-verified rate 1/3, critical miss rate 1/1,
verified coverage 2/2, review load 0/4.
"""

import importlib
import itertools
import json
import subprocess
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from eval_fakes import (
    COST_PER_CALL,
    DEV_SPECS,
    KIND_SPECS,
    TEST_SPECS,
    FakeProvider,
    Spec,
    steps_by_item,
)
from eval_fakes import write_release as _write_release
from mcp_fakes import new_project, synthetic_git_identity
from test_support_check import MODELS, _configure

import utux
from utux.errors import (
    BudgetExhaustedError,
    EvaluationRefusedError,
    EvaluationStoppedError,
    GoldSetError,
    ModelAuthenticationError,
    ModelRequestRejectedError,
)
from utux.evalkit.evaluation_record import (
    SMALL_GROUP,
    EvaluationLook,
    EvaluationPrediction,
    load_evaluation_record,
    load_evaluation_trace,
)
from utux.evalkit.gold import GoldSplit
from utux.evalkit.intervals import exact_binomial_interval
from utux.evalkit.scoring import (
    LOCK_TAG,
    Configuration,
    EvaluationResult,
    evaluate_release,
    protocol_lock_problem,
)
from utux.interfaces.model_provider import ModelRequest, ModelResponse
from utux.schemas.claim_ledger import CheckedText
from utux.schemas.project_config import load_project_config
from utux.schemas.source_record import SourceVersion
from utux.workspace.hashing import hash_file

scoring = importlib.import_module("utux.evalkit.scoring")

NOW = datetime(2026, 12, 16, 9, 0, tzinfo=UTC)
ALL = tuple(Configuration)
H3_PROTOCOL = """# Evaluation protocol (synthetic)

### 4.1 Hypothesis H3

| Metric | Unit and denominator | Locked target |
| --- | --- | --- |
| False-verified rate | claims marked verified | at most 5% |
| Critical miss rate | claims whose reference is contradicted | at most 2% |
| Verified coverage | claims whose reference is verified | at least 60% |
| Macro-F1 of status | all non-ambiguous claims | at least 0.70 |
| Review load | all claims | at most 25% |

### 4.2 Annotation
"""


@pytest.fixture
def project(tmp_path: Path) -> Path:
    project = new_project(tmp_path / "system")
    _configure(project)
    return project


@pytest.fixture
def release(tmp_path: Path) -> tuple[Path, Path]:
    return _write_release(tmp_path / "release")


def _repository(directory: Path, protocol: str | None, *, tag: bool = True) -> Path:
    """A synthetic git repository with the protocol file, tagged when asked."""
    directory.mkdir(parents=True)
    with synthetic_git_identity(directory.parent):
        subprocess.run(["git", "init", "-q", str(directory)], check=True)
        target = directory / "docs" / "eval" / "protocol.md"
        target.parent.mkdir(parents=True)
        target.write_text(protocol or "# Evaluation protocol (synthetic)\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(directory), "add", "."], check=True)
        subprocess.run(["git", "-C", str(directory), "commit", "-q", "-m", "Synthetic"], check=True)
        if tag:
            subprocess.run(["git", "-C", str(directory), "tag", LOCK_TAG], check=True)
    return directory


def _evaluate(
    project: Path,
    release: tuple[Path, Path],
    out: Path,
    provider: FakeProvider,
    **options: object,
) -> EvaluationResult:
    settings: dict[str, object] = {
        "split": GoldSplit.DEV,
        "budget_usd": Decimal(1),
        "configurations": (Configuration.FULL,),
        "runs": 1,
        "allow_unknown_cost": True,
        "test_look": False,
        "repository": None,
        "seed": 7,
        "replicates": 50,
        "clock": lambda: NOW,
        **options,
    }
    return evaluate_release(
        release[0],
        sources=release[1],
        project=project,
        provider=provider,
        out=out,
        **settings,  # type: ignore[arg-type]
    )


def _provider(specs: tuple[Spec, ...] = DEV_SPECS + TEST_SPECS) -> FakeProvider:
    return FakeProvider(list(specs))


# The full protocol, by hand ---------------------------------------------------------------------


def test_the_full_protocol_on_dev(
    project: Path, release: tuple[Path, Path], tmp_path: Path
) -> None:
    provider = _provider()
    result = _evaluate(project, release, tmp_path / "out", provider)
    (run,) = result.summaries[Configuration.FULL].runs
    claims = run.evaluation.claims
    assert claims.claims == 4
    assert (claims.false_verified_rate.numerator, claims.false_verified_rate.denominator) == (1, 2)
    assert (claims.critical_miss_rate.numerator, claims.critical_miss_rate.denominator) == (1, 1)
    assert (claims.verified_coverage.numerator, claims.verified_coverage.denominator) == (1, 2)
    assert (claims.review_load.numerator, claims.review_load.denominator) == (1, 4)
    assert claims.failure_rate.numerator == 0
    # Only the dev items were sent, each through S2 to S5 once; no S1. S4 reads only
    # the pairs S3 labelled entails or partial, so G9102 (neutral) skips it.
    expected = {s.item_id: ["s2", "s3", "s4", "s5"] for s in DEV_SPECS}
    expected["G9102"] = ["s2", "s3", "s5"]
    assert steps_by_item(provider) == expected


def test_pair_labels_of_s3_and_s5_and_their_kappa(
    project: Path, release: tuple[Path, Path], tmp_path: Path
) -> None:
    result = _evaluate(project, release, tmp_path / "out", _provider())
    (run,) = result.summaries[Configuration.FULL].runs
    # References e, c, n, e. S3 e, e, n, e: entails 2 TP, 1 FP.
    s3 = run.evaluation.pairs.agreement_label.per_label["entails"]
    assert (s3.tp, s3.fp, s3.fn) == (2, 1, 0)
    # S5 e, e, n, c: entails 1 TP, 1 FP, 1 FN.
    assert run.s5_pairs is not None
    s5 = run.s5_pairs.agreement_label.per_label["entails"]
    assert (s5.tp, s5.fp, s5.fn) == (1, 1, 1)
    # S3 against S5: observed 3/4; expected 3/4 x 2/4 + 1/4 x 1/4 = 7/16; kappa 5/9.
    assert run.s3_s5_kappa == pytest.approx(5 / 9)
    # S4 is not scored on public items (RFC-002 section 7).
    assert run.evaluation.pairs.scope_pairs == 0


def test_s2_retrieval_and_selection(
    project: Path, release: tuple[Path, Path], tmp_path: Path
) -> None:
    result = _evaluate(project, release, tmp_path / "out", _provider())
    (run,) = result.summaries[Configuration.FULL].runs
    s2 = run.s2
    assert s2 is not None
    # Three reference spans (G9102 has none); an abstract keeps every passage.
    assert (s2.retrieval_recall.numerator, s2.retrieval_recall.denominator) == (3, 3)
    # Four selected passages; G9102's overlaps no reference span.
    assert (s2.selection_precision.numerator, s2.selection_precision.denominator) == (3, 4)
    assert (s2.selection_recall.numerator, s2.selection_recall.denominator) == (3, 3)
    assert (s2.quotes_passed.numerator, s2.quotes_passed.denominator) == (4, 4)


def test_intervals(project: Path, release: tuple[Path, Path], tmp_path: Path) -> None:
    first = _evaluate(project, release, tmp_path / "a", _provider())
    second = _evaluate(project, release, tmp_path / "b", _provider())
    (run,) = first.summaries[Configuration.FULL].runs
    assert run.intervals["false_verified_rate"]["exact"] == exact_binomial_interval(1, 2)
    assert run.intervals["critical_miss_rate"]["exact"] == exact_binomial_interval(1, 1)
    for name in (
        "false_verified_rate",
        "critical_miss_rate",
        "verified_coverage",
        "review_load",
        "status_macro_f1",
    ):
        assert "bootstrap" in run.intervals[name]
    # The same seed gives the same bootstrap.
    (again,) = second.summaries[Configuration.FULL].runs
    assert again.intervals == run.intervals


def test_breakdowns(project: Path, release: tuple[Path, Path], tmp_path: Path) -> None:
    result = _evaluate(project, release, tmp_path / "out", _provider())
    (run,) = result.summaries[Configuration.FULL].runs
    claims = {
        view: {value: metrics.claims for value, metrics in groups.items()}
        for view, groups in run.breakdowns.items()
    }
    assert claims == {
        "domain": {"biomedicine": 1, "ml": 3},
        "origin": {"public": 4},
        "evidence_text": {"abstract": 4},
        "hard_case": {"none": 4},
        "error_class": {"none": 4},
    }


def test_a_step_failure_leaves_the_claim_unverified(project: Path, tmp_path: Path) -> None:
    specs = (Spec(0, "dev", "verified", "entails", s3_invalid=True), *DEV_SPECS[1:])
    release = _write_release(tmp_path / "release", specs)
    result = _evaluate(project, release, tmp_path / "out", _provider(specs))
    (run,) = result.summaries[Configuration.FULL].runs
    assert run.evaluation.claims.failure_rate.numerator == 1
    assert run.evaluation.claims.failure_reasons == {"SemanticAgreementError": 1}


# Baselines, McNemar and cost --------------------------------------------------------------------


def test_the_baselines(project: Path, release: tuple[Path, Path], tmp_path: Path) -> None:
    provider = _provider()
    result = _evaluate(project, release, tmp_path / "out", provider, configurations=ALL)
    single = result.summaries[Configuration.SINGLE_MODEL].runs[0].evaluation.claims
    assert (single.false_verified_rate.numerator, single.false_verified_rate.denominator) == (1, 3)
    assert (single.verified_coverage.numerator, single.verified_coverage.denominator) == (2, 2)
    assert single.review_load.numerator == 0
    s1_s3 = result.summaries[Configuration.S1_S3].runs[0]
    assert s1_s3.evaluation.claims.verified_coverage.numerator == 2
    assert s1_s3.s5_pairs is None
    assert result.summaries[Configuration.SINGLE_MODEL].runs[0].s2 is None
    # Steps per item, in the order of the configurations: full, single_model, s1_s3, same_model.
    assert steps_by_item(provider)["G9100"] == [
        *("s2", "s3", "s4", "s5"),
        "baseline",
        *("s2", "s3"),
        *("s2", "s3", "s4", "s5"),
    ]


def test_mcnemar_against_the_full_protocol(
    project: Path, release: tuple[Path, Path], tmp_path: Path
) -> None:
    result = _evaluate(project, release, tmp_path / "out", _provider(), configurations=ALL)
    # Correct statuses: full G9100, G9102; single_model G9100, G9102, G9103.
    # b (full right, baseline wrong) 0, c (the reverse) 1: p = 1.
    (test,) = result.mcnemar[Configuration.SINGLE_MODEL]
    assert (test.b, test.c, test.p_value) == (0, 1, 1.0)
    (same,) = result.mcnemar[Configuration.SAME_MODEL]
    assert (same.b, same.c, same.p_value) == (0, 0, 1.0)
    assert Configuration.FULL not in result.mcnemar


def test_cost_per_configuration_and_per_claim(
    project: Path, release: tuple[Path, Path], tmp_path: Path
) -> None:
    result = _evaluate(project, release, tmp_path / "out", _provider(), configurations=ALL)
    per_call = Decimal(repr(COST_PER_CALL))
    # S2 to S5 on four claims, less S4 for G9102, whose pair S3 labels neutral: 15.
    expected = {
        Configuration.FULL: 15,
        Configuration.SINGLE_MODEL: 4,
        Configuration.S1_S3: 8,
        Configuration.SAME_MODEL: 15,
    }
    for configuration, calls in expected.items():
        cost = result.summaries[configuration].runs[0].cost
        assert cost.calls == calls
        assert cost.known_usd == calls * per_call
        assert cost.per_claim_usd == calls * per_call / 4
        assert cost.unknown_cost_calls == 0


def test_the_same_model_run_is_recorded(
    project: Path, release: tuple[Path, Path], tmp_path: Path
) -> None:
    result = _evaluate(project, release, tmp_path / "out", _provider(), configurations=ALL)
    record = json.loads((result.directory / "evaluation.json").read_text(encoding="utf-8"))
    same = record["configurations"]["same_model"]
    assert same["models"]["s5"] == same["models"]["s3"] == MODELS["standard"]
    assert same["same_model_baseline"] is True
    assert record["configurations"]["full"]["same_model_baseline"] is False
    assert record["configurations"]["single_model"]["models"] == {"baseline": MODELS["standard"]}


# The record --------------------------------------------------------------------------------------


def test_the_run_record(project: Path, release: tuple[Path, Path], tmp_path: Path) -> None:
    result = _evaluate(project, release, tmp_path / "out", _provider())
    record = json.loads((result.directory / "evaluation.json").read_text(encoding="utf-8"))
    assert record["protocol"] == "support_check@2"
    assert record["release"] == {
        "file": "synthetic-release.jsonl",
        "content_hash": hash_file(release[0]),
        "gold_version": "0.1",
    }
    assert record["split"] == "dev"
    assert record["seed"] == 7
    assert record["prompt_versions"]["s3"] == "semantic-agreement@2"
    assert record["prompt_versions"]["s5"] == "independent-assessment@2"
    # k, the passage splitter and the table view (2026-12-26).
    assert record["retrieval"] == {
        "splitter": "passages@1",
        "full_text_k": 8,
        "tables": "tables@1",
        "table_max_characters": 8000,
    }
    assert record["prompt_versions"]["baseline"] == "baseline-single@1"
    assert record["configurations"]["full"]["models"] == {
        "s2": MODELS["light"],
        "s3": MODELS["standard"],
        "s4": MODELS["standard"],
        "s5": MODELS["strong"],
    }
    notes = " ".join(record["notes"])
    assert "S1" in notes
    assert "gold v1" in notes
    assert record["reweighted_false_verified_rate"] == {
        "computable": False,
        "reason": "the release has no system_generated items",
    }
    assert len(record["configurations"]["full"]["runs"]) == 1
    run_dir = result.directory / "runs" / "full-r1"
    assert (run_dir / "events.jsonl").is_file()


def test_three_runs_give_a_mean_and_a_range(
    project: Path, release: tuple[Path, Path], tmp_path: Path
) -> None:
    result = _evaluate(project, release, tmp_path / "out", _provider(), runs=3)
    summary = result.summaries[Configuration.FULL]
    assert len(summary.runs) == 3
    assert summary.mean("false_verified_rate") == pytest.approx(0.5)
    assert summary.range("false_verified_rate") == (0.5, 0.5)
    assert summary.mean("review_load") == pytest.approx(0.25)


def test_dev_writes_per_claim_predictions(
    project: Path, release: tuple[Path, Path], tmp_path: Path
) -> None:
    result = _evaluate(project, release, tmp_path / "out", _provider())
    lines = (result.directory / "runs" / "full-r1" / "predictions.jsonl").read_text("utf-8")
    rows = [json.loads(line) for line in lines.splitlines()]
    assert [row["claim_id"] for row in rows] == [f"{s.item_id}-c1" for s in DEV_SPECS]
    assert rows[3]["status"] == "insufficient_evidence"
    assert rows[3]["sent_to_review"] is True
    assert rows[3]["pairs"]["G9103-c1-s1"] == {"s3": "entails", "s5": "contradicts", "flags": []}


# The estimate and the budget --------------------------------------------------------------------


def test_an_unknown_price_is_refused_without_allow_unknown_cost(
    project: Path, release: tuple[Path, Path], tmp_path: Path
) -> None:
    provider = _provider()
    with pytest.raises(EvaluationRefusedError, match="openai/gpt-4o-mini"):
        _evaluate(project, release, tmp_path / "out", provider, allow_unknown_cost=False)
    assert provider.requests == []


def test_the_estimate_comes_from_past_runs_and_is_refused_over_the_budget(
    project: Path, release: tuple[Path, Path], tmp_path: Path
) -> None:
    out = tmp_path / "out"
    first = _evaluate(project, release, out, _provider())
    # No past run: every price is unknown. The estimate counts S4 for every claim.
    assert first.estimate.calls == 16
    assert first.estimate.usd is None
    provider = _provider()
    # Per claim: full 4, single_model 1, s1_s3 2, same_model 4; 4 claims: 44 calls,
    # at the past mean of 0.001 USD per call of each model: 0.044 USD.
    with pytest.raises(EvaluationRefusedError, match=r"0\.044"):
        _evaluate(
            project,
            release,
            out,
            provider,
            configurations=ALL,
            budget_usd=Decimal("0.04"),
            allow_unknown_cost=False,
        )
    assert provider.requests == []
    result = _evaluate(project, release, out, _provider(), configurations=ALL)
    assert result.estimate.calls == 44
    assert result.estimate.usd == Decimal("0.044")
    # The upper bound assumes one re-ask per step; the check uses the estimate.
    assert result.estimate.upper_calls == 88
    assert result.estimate.upper_usd == Decimal("0.088")


def test_an_exhausted_budget_stops_the_evaluation(
    project: Path, release: tuple[Path, Path], tmp_path: Path
) -> None:
    with pytest.raises(BudgetExhaustedError):
        _evaluate(project, release, tmp_path / "out", _provider(), budget_usd=Decimal("0.002"))


@pytest.mark.parametrize("runs", [0, 4])
def test_runs_outside_one_to_three_are_refused(
    project: Path, release: tuple[Path, Path], tmp_path: Path, runs: int
) -> None:
    with pytest.raises(EvaluationRefusedError, match="runs"):
        _evaluate(project, release, tmp_path / "out", _provider(), runs=runs)


def test_out_inside_a_git_work_tree_is_refused(
    project: Path, release: tuple[Path, Path], tmp_path: Path
) -> None:
    repository = _repository(tmp_path / "repo", None, tag=False)
    with pytest.raises(GoldSetError, match="git work tree"):
        _evaluate(project, release, repository / "out", _provider())


# The test split ---------------------------------------------------------------------------------


def test_the_lock_check(tmp_path: Path) -> None:
    assert protocol_lock_problem(_repository(tmp_path / "locked", H3_PROTOCOL)) is None
    untagged = protocol_lock_problem(_repository(tmp_path / "untagged", H3_PROTOCOL, tag=False))
    assert untagged is not None
    assert LOCK_TAG in untagged
    no_thresholds = protocol_lock_problem(_repository(tmp_path / "empty", None))
    assert no_thresholds is not None
    assert "H3" in no_thresholds
    for missing in ("Critical miss rate", "Review load"):
        text = "\n".join(line for line in H3_PROTOCOL.splitlines() if missing not in line)
        problem = protocol_lock_problem(_repository(tmp_path / missing.replace(" ", "-"), text))
        assert problem is not None
        assert missing in problem
    assert protocol_lock_problem(tmp_path / "not-a-repository") is not None


def test_a_test_run_needs_test_look(
    project: Path, release: tuple[Path, Path], tmp_path: Path
) -> None:
    provider = _provider()
    repository = _repository(tmp_path / "repo", H3_PROTOCOL)
    with pytest.raises(EvaluationRefusedError, match="--test-look"):
        _evaluate(
            project, release, tmp_path / "out", provider,
            split=GoldSplit.TEST, runs=3, repository=repository,
        )  # fmt: skip
    assert provider.requests == []


@pytest.mark.parametrize(("protocol", "tag"), [(H3_PROTOCOL, False), (None, True)])
def test_no_test_look_before_the_protocol_lock(
    project: Path, release: tuple[Path, Path], tmp_path: Path, protocol: str | None, tag: bool
) -> None:
    provider = _provider()
    repository = _repository(tmp_path / "repo", protocol, tag=tag)
    with pytest.raises(EvaluationRefusedError, match=LOCK_TAG):
        _evaluate(
            project, release, tmp_path / "out", provider,
            split=GoldSplit.TEST, runs=3, test_look=True, repository=repository,
        )  # fmt: skip
    assert provider.requests == []
    assert not (tmp_path / "out").exists()


def test_a_test_run_takes_three_runs(
    project: Path, release: tuple[Path, Path], tmp_path: Path
) -> None:
    repository = _repository(tmp_path / "repo", H3_PROTOCOL)
    with pytest.raises(EvaluationRefusedError, match="three runs"):
        _evaluate(
            project, release, tmp_path / "out", _provider(),
            split=GoldSplit.TEST, runs=1, test_look=True, repository=repository,
        )  # fmt: skip


def test_a_test_run_writes_numbers_only_and_counts_the_looks(
    project: Path, release: tuple[Path, Path], tmp_path: Path
) -> None:
    repository = _repository(tmp_path / "repo", H3_PROTOCOL)
    out = tmp_path / "out"
    options: dict[str, object] = {
        "split": GoldSplit.TEST,
        "runs": 3,
        "test_look": True,
        "repository": repository,
    }
    provider = _provider()
    first = _evaluate(project, release, out, provider, **options)
    assert first.earlier_looks == 0
    assert {item for _, item in provider.requests} == {s.item_id for s in TEST_SPECS}
    written = "\n".join(
        path.read_text(encoding="utf-8") for path in first.directory.rglob("*") if path.is_file()
    )
    for spec in TEST_SPECS:
        assert spec.item_id not in written
        assert spec.claim not in written
        assert spec.source_id not in written
        assert spec.key_sentence not in written
    assert not list(first.directory.rglob("predictions.jsonl"))
    printed = "\n".join(first.lines())
    for spec in TEST_SPECS:
        assert spec.item_id not in printed
        assert spec.claim not in printed
    looks = (out / "test-looks.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(looks) == 1
    assert json.loads(looks[0])["content_hash"] == hash_file(release[0])
    second = _evaluate(project, release, out, _provider(), **options)
    assert second.earlier_looks == 1
    assert "Earlier test looks: 1" in "\n".join(second.lines())


# The written files and their contracts (maintainer, 2026-12-18) ---------------------------------


def test_the_files_of_a_dev_run_meet_their_contracts(
    project: Path, release: tuple[Path, Path], tmp_path: Path
) -> None:
    result = _evaluate(
        project,
        release,
        tmp_path / "out",
        _provider(),
        configurations=(Configuration.FULL, Configuration.SINGLE_MODEL),
    )
    record = load_evaluation_record(result.directory / "evaluation.json")
    assert record.evaluation_id == result.evaluation_id
    assert record.test_look is None
    # Dev breakdowns are unchanged: every group with its counts, however small.
    (run,) = record.configurations[Configuration.FULL].runs
    assert run.breakdowns["domain"]["biomedicine"] != SMALL_GROUP
    for path in result.directory.rglob("predictions.jsonl"):
        for line in path.read_text(encoding="utf-8").splitlines():
            assert EvaluationPrediction.from_json(line).schema_version == 1


def _test_look(
    project: Path, release: tuple[Path, Path], tmp_path: Path, specs: tuple[Spec, ...]
) -> EvaluationResult:
    repository = _repository(tmp_path / "repo", H3_PROTOCOL)
    return _evaluate(
        project,
        release,
        tmp_path / "out",
        _provider(specs),
        split=GoldSplit.TEST,
        runs=3,
        test_look=True,
        repository=repository,
    )


def test_the_files_of_a_test_look_meet_their_contracts(
    project: Path, release: tuple[Path, Path], tmp_path: Path
) -> None:
    result = _test_look(project, release, tmp_path, DEV_SPECS + TEST_SPECS)
    record = load_evaluation_record(result.directory / "evaluation.json")
    assert record.test_look is not None
    assert record.test_look.earlier_looks == 0
    looks = (tmp_path / "out" / "test-looks.jsonl").read_text(encoding="utf-8").splitlines()
    assert [EvaluationLook.from_json(line).evaluation_id for line in looks] == [
        result.evaluation_id
    ]


def test_breakdown_groups_under_ten_claims_on_test_hide_their_numbers(
    project: Path, release: tuple[Path, Path], tmp_path: Path
) -> None:
    """Two test claims: every group is under ten, so no group shows a count or a metric."""
    result = _test_look(project, release, tmp_path, DEV_SPECS + TEST_SPECS)
    text = (result.directory / "evaluation.json").read_text(encoding="utf-8")
    record = json.loads(text)
    for summary in record["configurations"].values():
        for run in summary["runs"]:
            assert run["breakdowns"] == {
                "domain": {"ml": SMALL_GROUP},
                "origin": {"public": SMALL_GROUP},
                "evidence_text": {"abstract": SMALL_GROUP},
                "hard_case": {"none": SMALL_GROUP},
                "error_class": {"none": SMALL_GROUP},
            }


def test_a_test_group_of_ten_or_more_claims_keeps_its_metrics(
    project: Path, tmp_path: Path
) -> None:
    """Eleven synthetic ML test claims and one biomedicine claim: only ML shows numbers."""
    ml = [Spec(n, "test", "verified", "entails") for n in range(10, 21)]
    specs = (*ml, Spec(21, "test", "verified", "entails", domain="biomedicine"))
    release = _write_release(tmp_path / "release", specs)
    result = _test_look(project, release, tmp_path, specs)
    record = load_evaluation_record(result.directory / "evaluation.json")
    for run in record.configurations[Configuration.FULL].runs:
        domain = run.breakdowns["domain"]
        assert domain["biomedicine"] == SMALL_GROUP
        ml = domain["ml"]
        assert ml != SMALL_GROUP
        assert not isinstance(ml, str)
        assert ml.claims == 11
        assert run.breakdowns["origin"]["public"] != SMALL_GROUP


# The source kinds of gold v0 (pilot step 1, 2026-12-19) -----------------------------------------


def test_every_source_kind_of_gold_v0_is_scored(project: Path, tmp_path: Path) -> None:
    """A synthetic abstract and a synthetic table rendered as full text both go through S2 to S6.

    Gold v0's dev pairs are SciFact abstracts and SciClaimEval tables checked
    as `full_text`; the table's record used to claim an index abstract and
    failed its contract at the first table pair.
    """
    release = _write_release(tmp_path / "release", KIND_SPECS)
    provider = _provider(KIND_SPECS)
    result = _evaluate(project, release, tmp_path / "out", provider)
    statuses = result.summaries[Configuration.FULL].runs[0].statuses
    assert {cid: s.value for cid, s in statuses.items()} == {
        "G9106-c1": "verified",
        "G9107-c1": "verified",
    }
    assert steps_by_item(provider)["G9107"] == ["s2", "s3", "s4", "s5"]


def test_a_source_that_fails_its_record_stops_the_run_before_any_call(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every source is checked before the estimate: one line naming the source, nothing spent.

    The fault of pilot step 1 is put back by hand: full text read as an
    index abstract, which the source record's contract refuses.
    """
    monkeypatch.setitem(
        scoring.SOURCE_VERSION_OF_TEXT, CheckedText.FULL_TEXT, SourceVersion.INDEX_ABSTRACT
    )
    release = _write_release(tmp_path / "release", KIND_SPECS)
    provider = _provider(KIND_SPECS)
    reports: list[str] = []
    with pytest.raises(GoldSetError) as raised:
        _evaluate(project, release, tmp_path / "out", provider, report=reports.append)
    message = str(raised.value)
    assert "\n" not in message
    assert "synthetic:eval-table-g9107" in message
    assert "an abstract from an index cannot have stored full text" in message
    assert provider.requests == []
    assert reports == []
    assert not (tmp_path / "out").exists()


# Failed model calls (pilot step 1, second attempt, 2026-12-19) ----------------------------------

SECRET = "sk-synthetic-not-a-real-key-0000"


class FailingProvider(FakeProvider):
    """Fails every call for the claims of `failing` item ids, as a refused key would."""

    def __init__(self, specs: tuple[Spec, ...], failing: frozenset[str]) -> None:
        super().__init__(list(specs))
        self.failing = failing

    def complete(self, request: ModelRequest) -> ModelResponse:
        user = request.messages[-1].content
        spec = next(s for s in self.specs if s.claim in user)
        if spec.item_id in self.failing:
            self.requests.append(("failed", spec.item_id))
            raise ModelAuthenticationError(
                "synthetic: HTTP 401: synthetic refusal",
                http_status=401,
                provider_message=f"synthetic refusal of key {SECRET}",
            )
        return super().complete(request)


def test_five_consecutive_failed_calls_stop_the_evaluation(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One line naming the last failure, with any key scrubbed; no evaluation.json."""
    monkeypatch.setenv("SYNTHETIC_API_KEY", SECRET)
    specs = tuple(Spec(n, "dev", "verified", "entails") for n in range(30, 37))
    release = _write_release(tmp_path / "release", specs)
    provider = FailingProvider(specs, frozenset(s.item_id for s in specs))
    with pytest.raises(EvaluationStoppedError) as raised:
        _evaluate(project, release, tmp_path / "out", provider)
    message = str(raised.value)
    assert "\n" not in message
    assert f"5 consecutive failed model calls to {MODELS['light']}" in message
    assert "ModelAuthenticationError" in message
    assert "HTTP 401" in message
    assert "synthetic refusal of key [redacted]" in message
    assert SECRET not in message
    assert len(provider.requests) == 5
    assert not list((tmp_path / "out").glob("ev-*/evaluation.json"))


def test_failures_that_are_not_consecutive_finish_the_run_with_a_warning(
    project: Path, tmp_path: Path
) -> None:
    """Four failed claims, one that succeeds, four more: no stop, and a warning line.

    Each failed claim is one failed call, at S2. Eight of nine claims fail,
    a failure rate above one half, so the run's lines open with a warning.
    """
    specs = tuple(Spec(n, "dev", "verified", "entails") for n in range(40, 49))
    release = _write_release(tmp_path / "release", specs)
    failing = frozenset(s.item_id for s in specs if s.number != 44)
    provider = FailingProvider(specs, failing)
    result = _evaluate(project, release, tmp_path / "out", provider)
    run = result.summaries[Configuration.FULL].runs[0]
    assert run.evaluation.claims.failure_rate.numerator == 8
    lines = result.lines()
    header = next(i for i, line in enumerate(lines) if line.startswith("full, run 1"))
    warning = lines[header + 1]
    assert warning.startswith("  Warning: ")
    assert "8 of 9 claims failed" in warning
    assert "not meaningful" in warning
    assert (result.directory / "evaluation.json").exists()


def test_a_failure_rate_of_one_half_has_no_warning(project: Path, tmp_path: Path) -> None:
    specs = (Spec(50, "dev", "verified", "entails"), Spec(51, "dev", "verified", "entails"))
    release = _write_release(tmp_path / "release", specs)
    provider = FailingProvider(specs, frozenset({"G9150"}))
    result = _evaluate(project, release, tmp_path / "out", provider)
    assert result.summaries[Configuration.FULL].runs[0].evaluation.claims.failure_rate.value == 0.5
    assert not any("Warning" in line for line in result.lines())


def test_a_clean_run_has_no_warning(
    project: Path, release: tuple[Path, Path], tmp_path: Path
) -> None:
    result = _evaluate(project, release, tmp_path / "out", _provider())
    assert not any("Warning" in line for line in result.lines())


def test_the_profile_s_key_must_be_set_before_any_call(
    project: Path, release: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The default profile's provider, OpenRouter, needs OPENROUTER_API_KEY; refused at once."""
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    with pytest.raises(EvaluationRefusedError) as raised:
        _evaluate(project, release, tmp_path / "out", None)  # type: ignore[arg-type]
    message = str(raised.value)
    assert "\n" not in message
    assert "OPENROUTER_API_KEY is not set" in message
    assert not (tmp_path / "out").exists()


def test_an_empty_key_is_not_set(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "  ")
    with pytest.raises(EvaluationRefusedError, match="OPENROUTER_API_KEY is not set"):
        scoring.evaluation_provider(load_project_config(project / "utux.yaml"))


def test_the_local_profile_needs_no_key(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    config = load_project_config(project / "utux.yaml").model_copy(update={"profile": "local"})
    assert scoring.evaluation_provider(config).name == "ollama"


# Per-step scores when a later step fails, and dev traces (pilot ev-0001, 2026-12-20) ------------

S4_FAILS = (
    Spec(0, "dev", "verified", "entails", s4_invalid=True),
    *DEV_SPECS[1:],
)
"""DEV_SPECS with G9100's S4 answers invalid twice: S2 and S3 ran, S4 failed, S5 never ran."""


def _predictions(result: EvaluationResult) -> dict[str, dict[str, object]]:
    path = result.directory / "runs" / "full-r1" / "predictions.jsonl"
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    return {row["claim_id"]: row for row in rows}


def test_a_later_step_failure_keeps_the_earlier_steps_scores(project: Path, tmp_path: Path) -> None:
    """S2's retrieval and selection and S3's label of a claim whose S4 failed are scored.

    The claim's status stays unverified with the step's error, as S6 gives
    it. By hand: three dev spans (G9100, G9101, G9103; G9102 has none),
    each retrieved and selected, so retrieval and selection recall are 3/3;
    before the fix G9100's span counted as neither (2/3). Quotes are counted
    per claim with a scored pair, G9102 included: four quotes, all passing
    (3/3 before the fix, which left G9100 out).
    """
    release = _write_release(tmp_path / "release", S4_FAILS)
    result = _evaluate(project, release, tmp_path / "out", _provider(S4_FAILS))
    run = result.summaries[Configuration.FULL].runs[0]
    assert run.statuses["G9100-c1"].value == "unverified"
    row = _predictions(result)["G9100-c1"]
    assert row["status"] == "unverified"
    assert row["failure_reason"] == "ScopeAssessmentError"
    assert row["pairs"] == {"G9100-c1-s1": {"s3": "entails", "s5": None, "flags": []}}
    assert run.s2 is not None
    assert (run.s2.retrieval_recall.numerator, run.s2.retrieval_recall.denominator) == (3, 3)
    assert (run.s2.selection_recall.numerator, run.s2.selection_recall.denominator) == (3, 3)
    assert (run.s2.quotes_passed.numerator, run.s2.quotes_passed.denominator) == (4, 4)


def test_a_dev_run_keeps_a_trace_per_claim(project: Path, tmp_path: Path) -> None:
    """Raw outputs of every call and the steps, under the run; the failed step and its message."""
    release = _write_release(tmp_path / "release", S4_FAILS)
    result = _evaluate(project, release, tmp_path / "out", _provider(S4_FAILS))
    traces = result.directory / "runs" / "full-r1" / "traces"
    assert sorted(p.name for p in traces.iterdir()) == [f"G910{n}-c1.json" for n in range(4)]
    clean = load_evaluation_trace(traces / "G9101-c1.json")
    assert [c.actor for c in clean.calls] == [
        "agent:verifier-s2",
        "agent:verifier-s3",
        "agent:verifier-s4",
        "agent:verifier-s5",
    ]
    assert all(c.raw_output and c.error is None for c in clean.calls)
    assert set(clean.steps) >= {"s2", "s3", "s4", "s5", "s6"}
    assert clean.failed_step is None
    assert clean.failure is None
    assert clean.retrieval is not None
    assert clean.retrieval.model_dump() == {
        "splitter": "passages@1",
        "full_text_k": 8,
        "tables": "tables@1",
        "table_max_characters": 8000,
    }
    failed = load_evaluation_trace(traces / "G9100-c1.json")
    assert [c.actor for c in failed.calls] == [
        "agent:verifier-s2",
        "agent:verifier-s3",
        "agent:verifier-s4",
        "agent:verifier-s4",
    ]
    assert failed.calls[3].retry_reason == "invalid_structured_output"
    assert failed.failed_step == "s4"
    assert failed.failure is not None
    assert failed.failure.type == "ScopeAssessmentError"
    assert "pair 1 has no template" in failed.failure.message
    assert "s4" not in failed.steps


def test_a_trace_scrubs_keys_from_outputs_and_errors(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A key's value in a raw output or a provider's error message is replaced by [redacted]."""
    monkeypatch.setenv("SYNTHETIC_API_KEY", SECRET)

    class Leaky(FailingProvider):
        def _answer(self, step: str, spec: Spec) -> object:
            answer = super()._answer(step, spec)
            if step == "s3":
                assert isinstance(answer, dict)
                answer["labels"][0]["rationale"] = f"Synthetic, with {SECRET}."
            return answer

    specs = (Spec(60, "dev", "verified", "entails"), Spec(61, "dev", "verified", "entails"))
    release = _write_release(tmp_path / "release", specs)
    result = _evaluate(project, release, tmp_path / "out", Leaky(specs, frozenset({"G9161"})))
    traces = result.directory / "runs" / "full-r1" / "traces"
    for path in traces.iterdir():
        assert SECRET not in path.read_text(encoding="utf-8")
    leaked = load_evaluation_trace(traces / "G9160-c1.json")
    assert any("[redacted]" in (c.raw_output or "") for c in leaked.calls)
    refused = load_evaluation_trace(traces / "G9161-c1.json")
    (call,) = refused.calls
    assert call.raw_output is None
    assert call.error is not None
    assert call.error.type == "ModelAuthenticationError"
    assert call.error.http_status == 401
    assert "[redacted]" in call.error.message
    assert refused.failed_step == "s2"


def test_a_test_look_keeps_no_trace(project: Path, tmp_path: Path) -> None:
    release = _write_release(tmp_path / "release")
    result = _test_look(project, release, tmp_path, DEV_SPECS + TEST_SPECS)
    assert not list(result.directory.glob("runs/*/traces"))


# The paired bootstrap for cost and time (M2-20; RFC-002 section 8, step 6) -----------------------


def _ticking() -> Callable[[], float]:
    """A monotonic clock that moves 0.25 s at each reading: 250 ms per call, read twice."""
    ticks = itertools.count()
    return lambda: next(ticks) * 0.25


def test_paired_bootstrap_of_cost_and_model_time(
    project: Path, release: tuple[Path, Path], tmp_path: Path
) -> None:
    """Baseline minus full, per claim, by hand.

    Calls per dev claim (G9100 to G9103): full 4, 4, 3, 4 (G9102 skips S4);
    s1_s3 2 each; single_model 1 each. At 0.001 USD and 250 ms per call:
    s1_s3 minus full is -0.002, -0.002, -0.001, -0.002 USD, mean -0.00175,
    and -500, -500, -250, -500 ms, mean -437.5; single_model minus full is
    -0.003, -0.003, -0.002, -0.003 USD, mean -0.00275, and -750, -750,
    -500, -750 ms, mean -687.5. Each claim is its own cluster, so every
    bootstrap mean lies between the smallest and largest difference.
    """
    configurations = (Configuration.FULL, Configuration.SINGLE_MODEL, Configuration.S1_S3)
    result = _evaluate(
        project,
        release,
        tmp_path / "out",
        _provider(),
        configurations=configurations,
        call_clock=_ticking(),
    )
    expected = {
        Configuration.S1_S3: (-0.00175, (-0.002, -0.001), -437.5, (-500.0, -250.0)),
        Configuration.SINGLE_MODEL: (-0.00275, (-0.003, -0.002), -687.5, (-750.0, -500.0)),
    }
    assert set(result.paired) == set(expected)
    for configuration, (cost, cost_range, time, time_range) in expected.items():
        (paired,) = result.paired[configuration]
        assert paired.run == 1
        assert paired.claims == 4
        assert paired.cost_unknown_calls == 0
        assert paired.cost_usd is not None
        assert paired.cost_usd.estimate == pytest.approx(cost)
        assert paired.cost_usd.lower is not None
        assert paired.cost_usd.upper is not None
        assert cost_range[0] - 1e-12 <= paired.cost_usd.lower <= cost
        assert cost <= paired.cost_usd.upper <= cost_range[1] + 1e-12
        assert paired.model_time_ms.estimate == pytest.approx(time)
        assert paired.model_time_ms.lower is not None
        assert paired.model_time_ms.upper is not None
        assert time_range[0] <= paired.model_time_ms.lower <= time
        assert time <= paired.model_time_ms.upper <= time_range[1]
        assert paired.cost_usd.used == paired.model_time_ms.used == 50
    record = load_evaluation_record(result.directory / "evaluation.json")
    (stored,) = record.paired[Configuration.S1_S3]
    assert stored.model_time_ms.estimate == pytest.approx(-437.5)
    lines = result.lines()
    line = next(x for x in lines if x.startswith("Paired bootstrap, s1_s3 minus full, run 1"))
    assert "cost per claim -0.00175 USD" in line
    assert "model time per claim -437.5 ms" in line


class ExternalFakeProvider(FakeProvider):
    """The fake provider, reported as external, so that an unpriced call has an unknown cost."""

    @property
    def is_external(self) -> bool:
        return True


def test_an_unknown_cost_leaves_the_cost_comparison_not_computable(
    project: Path, release: tuple[Path, Path], tmp_path: Path
) -> None:
    """An external provider that reports no price: 15 full and 8 s1_s3 calls of unknown cost.

    A local provider's unpriced call counts as zero (`CostTotals`), so the
    fake is made external here. Time is still compared.
    """
    provider = ExternalFakeProvider(list(DEV_SPECS + TEST_SPECS), cost_usd=None)
    result = _evaluate(
        project,
        release,
        tmp_path / "out",
        provider,
        configurations=(Configuration.FULL, Configuration.S1_S3),
        call_clock=_ticking(),
    )
    (paired,) = result.paired[Configuration.S1_S3]
    assert paired.cost_usd is None
    assert paired.cost_unknown_calls == 23
    assert paired.model_time_ms.estimate == pytest.approx(-437.5)
    line = next(x for x in result.lines() if x.startswith("Paired bootstrap, s1_s3"))
    assert "cost not computable (23 calls of unknown cost)" in line


def test_no_paired_comparison_without_the_full_protocol(
    project: Path, release: tuple[Path, Path], tmp_path: Path
) -> None:
    result = _evaluate(
        project, release, tmp_path / "out", _provider(), configurations=(Configuration.S1_S3,)
    )
    assert result.paired == {}
    assert load_evaluation_record(result.directory / "evaluation.json").paired == {}


# Failures counted per model (pilot sensitivity run ev-0002, 2026-12-20) ----------------------


class OneModelFailing(FakeProvider):
    """Fails every call to one model, as OpenRouter refused the S3 and S4 model in ev-0002."""

    def __init__(self, specs: tuple[Spec, ...], model: str) -> None:
        super().__init__(list(specs))
        self.model = model
        self.failed = 0

    def complete(self, request: ModelRequest) -> ModelResponse:
        if request.model == self.model:
            self.failed += 1
            raise ModelRequestRejectedError(
                "synthetic: HTTP 402: synthetic credit refusal",
                http_status=402,
                provider_message="synthetic: requires more credits",
            )
        return super().complete(request)


def test_five_failed_calls_to_one_model_stop_although_another_model_succeeds_between(
    project: Path, tmp_path: Path
) -> None:
    """S2's model succeeds before each S3 call; S3's model fails every time.

    Counted across all models, each S2 success would reset the count and the
    run would finish with most claims failed. Counted per model, the fifth
    failed call to S3's model stops the evaluation, and the line names it.
    """
    specs = tuple(Spec(n, "dev", "verified", "entails") for n in range(60, 68))
    release = _write_release(tmp_path / "release", specs)
    provider = OneModelFailing(specs, MODELS["standard"])
    with pytest.raises(EvaluationStoppedError) as raised:
        _evaluate(project, release, tmp_path / "out", provider)
    message = str(raised.value)
    assert "\n" not in message
    assert f"5 consecutive failed model calls to {MODELS['standard']}" in message
    assert "HTTP 402" in message
    assert provider.failed == 5
    assert not list((tmp_path / "out").glob("ev-*/evaluation.json"))


def test_a_success_of_the_same_model_resets_its_count(project: Path, tmp_path: Path) -> None:
    """Four failed claims, one that succeeds, four more, all on one model: no stop."""
    specs = tuple(Spec(n, "dev", "verified", "entails") for n in range(70, 79))
    release = _write_release(tmp_path / "release", specs)
    provider = FailingProvider(specs, frozenset(s.item_id for s in specs if s.number != 74))
    result = _evaluate(project, release, tmp_path / "out", provider)
    assert (
        result.summaries[Configuration.FULL].runs[0].evaluation.claims.failure_rate.numerator == 8
    )


# The code that ran (maintainer, 2026-12-27) ------------------------------------------------------


def _head(repository: Path) -> str:
    done = subprocess.run(
        ["git", "-C", str(repository), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


def test_a_test_look_records_the_utux_version_and_the_commit(
    project: Path, release: tuple[Path, Path], tmp_path: Path
) -> None:
    result = _test_look(project, release, tmp_path, DEV_SPECS + TEST_SPECS)
    head = _head(tmp_path / "repo")
    record = load_evaluation_record(result.directory / "evaluation.json")
    assert record.code is not None
    assert (record.code.utux_version, record.code.commit, record.code.tree_clean) == (
        utux.__version__,
        head,
        True,
    )
    (line,) = (tmp_path / "out" / "test-looks.jsonl").read_text(encoding="utf-8").splitlines()
    look = EvaluationLook.from_json(line)
    assert (look.utux_version, look.commit) == (utux.__version__, head)


@pytest.mark.parametrize("change", ["tracked file", "untracked file under src"])
def test_a_test_look_is_refused_on_uncommitted_changes(
    project: Path, release: tuple[Path, Path], tmp_path: Path, change: str
) -> None:
    repository = _repository(tmp_path / "repo", H3_PROTOCOL)
    if change == "tracked file":
        (repository / "docs" / "eval" / "protocol.md").write_text("# Changed\n", encoding="utf-8")
    else:
        (repository / "src" / "utux").mkdir(parents=True)
        (repository / "src" / "utux" / "extra.py").write_text("", encoding="utf-8")
    provider = _provider()
    with pytest.raises(EvaluationRefusedError, match="uncommitted"):
        _evaluate(
            project, release, tmp_path / "out", provider,
            split=GoldSplit.TEST, runs=3, test_look=True, repository=repository,
        )  # fmt: skip
    assert provider.requests == []
    assert not (tmp_path / "out").exists()


def test_an_untracked_file_outside_src_does_not_stop_a_test_look(
    project: Path, release: tuple[Path, Path], tmp_path: Path
) -> None:
    repository = _repository(tmp_path / "repo", H3_PROTOCOL)
    (repository / "notes.txt").write_text("synthetic\n", encoding="utf-8")
    result = _evaluate(
        project, release, tmp_path / "out", _provider(),
        split=GoldSplit.TEST, runs=3, test_look=True, repository=repository,
    )  # fmt: skip
    record = load_evaluation_record(result.directory / "evaluation.json")
    assert record.code is not None
    assert record.code.tree_clean is True


def test_a_dev_run_records_a_changed_tree_and_goes_on(
    project: Path, release: tuple[Path, Path], tmp_path: Path
) -> None:
    repository = _repository(tmp_path / "repo", H3_PROTOCOL)
    (repository / "docs" / "eval" / "protocol.md").write_text("# Changed\n", encoding="utf-8")
    result = _evaluate(project, release, tmp_path / "out", _provider(), repository=repository)
    record = load_evaluation_record(result.directory / "evaluation.json")
    assert record.code is not None
    assert (record.code.commit, record.code.tree_clean) == (_head(repository), False)


def test_a_dev_run_outside_a_git_tree_records_no_commit(
    project: Path, release: tuple[Path, Path], tmp_path: Path
) -> None:
    result = _evaluate(
        project, release, tmp_path / "out", _provider(), repository=tmp_path / "no-repository"
    )
    record = load_evaluation_record(result.directory / "evaluation.json")
    assert record.code is not None
    assert (record.code.utux_version, record.code.commit, record.code.tree_clean) == (
        utux.__version__,
        None,
        None,
    )


def test_a_refusal_at_the_estimate_writes_nothing_and_counts_no_look(
    project: Path, release: tuple[Path, Path], tmp_path: Path
) -> None:
    """The maintainer's first test-look attempt was refused at an unknown price (2026-12-27)."""
    repository = _repository(tmp_path / "repo", H3_PROTOCOL)
    provider = _provider()
    with pytest.raises(EvaluationRefusedError, match="unknown"):
        _evaluate(
            project, release, tmp_path / "out", provider,
            split=GoldSplit.TEST, runs=3, test_look=True, repository=repository,
            allow_unknown_cost=False,
        )  # fmt: skip
    assert provider.requests == []
    assert not (tmp_path / "out").exists()


def test_each_run_asks_the_models_and_no_run_uses_the_response_cache(
    project: Path, release: tuple[Path, Path], tmp_path: Path
) -> None:
    """M3-04 (maintainer, 2026-12-28): the three runs stay independent (protocol v0.1)."""
    from utux.events.log import EventLog
    from utux.schemas.event import EventType
    from utux.workspace.layout import MODEL_CACHE_DIRECTORY

    once = _provider()
    _evaluate(project, release, tmp_path / "one", once, runs=1)
    three = _provider()
    _evaluate(project, release, tmp_path / "three", three, runs=3)
    # Every run makes the same fresh calls as a single run: none is answered from a cache.
    assert len(once.requests) > 0
    assert len(three.requests) == 3 * len(once.requests)
    assert sorted(three.requests) == sorted(once.requests * 3)
    logs = sorted((tmp_path / "three").rglob("events.jsonl"))
    assert len(logs) == 3
    for log in logs:
        calls = [e for e in EventLog(log) if e.type is EventType.MODEL_CALL]
        assert calls
        assert all("cached" not in e.data for e in calls)
    # Nothing is read from or written to a model cache, the project's or the output's.
    assert not (project / MODEL_CACHE_DIRECTORY).exists()
    assert not list(tmp_path.rglob("cache"))
