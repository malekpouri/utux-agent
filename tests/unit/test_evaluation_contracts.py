"""M2-17: the contracts of the files `utux eval verify` writes.

The evaluation record (`evaluation.json`), a line of `test-looks.jsonl` and a
line of a run's `predictions.jsonl` (maintainer, 2026-12-18). The fixtures
are synthetic (`tests/fixtures/<contract>/README.md`).
"""

import json
from pathlib import Path

import pytest
from contract_checks import (
    FIXTURES_ROOT,
    Row,
    check_invalid,
    check_round_trip,
    check_table,
    problems,
    read_valid,
    valid_paths,
)

from utux.evalkit.evaluation_record import (
    MIN_GROUP_ON_TEST,
    SMALL_GROUP,
    Configuration,
    EvaluationLook,
    EvaluationPrediction,
    EvaluationRecord,
    EvaluationTrace,
    load_evaluation_look,
    load_evaluation_prediction,
    load_evaluation_record,
    load_evaluation_trace,
)
from utux.evalkit.gold import GoldSplit
from utux.schemas.claim_ledger import ClaimStatus, SourceLabel

RECORD_INVALID: list[Row] = [
    ("missing_release.json", "release", "missing"),
    ("unknown_key.json", "comment", "unknown_key"),
    ("split_unknown.json", "split", "enum"),
    ("newer_schema_version.json", "schema_version", "schema_version_newer"),
    ("malformed_json.json", "<document>", "invalid_json"),
    ("evaluation_id_malformed.json", "evaluation_id", "string_pattern_mismatch"),
    ("runs_above_three.json", "runs", "less_than_equal"),
    ("p_value_above_one.json", "mcnemar.single_model.0.p_value", "less_than_equal"),
    ("configuration_unknown.json", "configurations.two_models", "enum"),
    ("test_look_on_dev.json", "test_look", "test_look_on_dev"),
    ("test_without_test_look.json", "test_look", "test_look_missing"),
    (
        "small_group_on_test.json",
        "configurations.full.runs.0.breakdowns.domain.ml",
        "small_group_on_test",
    ),
    ("more_runs_than_stated.json", "configurations.full.runs", "more_runs_than_stated"),
    ("output_limit_zero.json", "max_output_tokens", "greater_than"),
    ("retrieval_k_zero.json", "retrieval.full_text_k", "greater_than"),
    ("paired_run_zero.json", "paired.single_model.0.run", "greater_than"),
    (
        "paired_cost_with_unknown_calls.json",
        "paired.single_model.0.cost_usd",
        "cost_with_unknown_calls",
    ),
    ("paired_cost_missing.json", "paired.single_model.0.cost_usd", "cost_missing"),
    ("code_commit_malformed.json", "code.commit", "string_pattern_mismatch"),
    ("test_code_tree_changed.json", "code.tree_clean", "tree_changed_on_test"),
    ("test_without_code.json", "code", "code_missing_on_test"),
    (
        "configuration_output_limit_zero.json",
        "configurations.full.output_limits.openai/gpt-4.1-mini",
        "greater_than",
    ),
    (
        "output_limit_missing_for_a_model.json",
        "configurations.full.output_limits",
        "output_limit_missing",
    ),
    (
        "expert_review_count_negative.json",
        "configurations.full.runs.0.metrics.claims.expert_review.tp",
        "greater_than_equal",
    ),
]
PREDICTION_INVALID: list[Row] = [
    ("missing_status.json", "status", "missing"),
    ("status_unknown.json", "status", "enum"),
    ("label_unknown.json", "pairs.G9103-c1-s1.s3", "enum"),
    ("flag_unknown.json", "pairs.G9103-c1-s1.flags.0", "enum"),
    ("unknown_key.json", "comment", "unknown_key"),
    ("newer_schema_version.json", "schema_version", "schema_version_newer"),
    ("empty_claim_id.json", "claim_id", "string_too_short"),
    ("malformed_json.json", "<document>", "invalid_json"),
]
LOOK_INVALID: list[Row] = [
    ("missing_content_hash.json", "content_hash", "missing"),
    ("content_hash_malformed.json", "content_hash", "string_pattern_mismatch"),
    ("looked_at_without_z.json", "looked_at", "utc_timestamp"),
    ("no_configurations.json", "configurations", "too_short"),
    ("configuration_unknown.json", "configurations.0", "enum"),
    ("runs_not_three.json", "runs", "literal_error"),
    ("unknown_key.json", "comment", "unknown_key"),
    ("newer_schema_version.json", "schema_version", "schema_version_newer"),
    ("malformed_json.json", "<document>", "invalid_json"),
    ("commit_malformed.json", "commit", "string_pattern_mismatch"),
]


# The evaluation record ---------------------------------------------------------------------------


def test_a_dev_record_reads_its_fields() -> None:
    record = load_evaluation_record(FIXTURES_ROOT / "evaluation_record" / "valid" / "dev.json")
    assert record.split is GoldSplit.DEV
    assert record.test_look is None
    assert set(record.configurations) == {Configuration.FULL, Configuration.SINGLE_MODEL}
    (run,) = record.configurations[Configuration.FULL].runs
    assert run.intervals["false_verified_rate"].exact is not None
    assert run.intervals["review_load"].exact is None
    assert run.intervals["review_load"].bootstrap.used >= 0
    assert record.mcnemar[Configuration.SINGLE_MODEL][0].run == 1


def test_a_test_record_holds_small_groups_as_a_marker() -> None:
    record = load_evaluation_record(FIXTURES_ROOT / "evaluation_record" / "valid" / "test.json")
    assert record.split is GoldSplit.TEST
    assert record.test_look is not None
    assert record.test_look.earlier_looks == 2
    (run,) = record.configurations[Configuration.FULL].runs
    assert run.breakdowns["domain"]["ml"] == SMALL_GROUP


def test_the_small_group_marker_and_size() -> None:
    assert SMALL_GROUP == "<10"
    assert MIN_GROUP_ON_TEST == 10


def test_a_group_of_ten_claims_on_test_may_hold_metrics() -> None:
    document = read_valid("evaluation_record", "test.json")
    dev = read_valid("evaluation_record", "dev.json")
    group = dev["configurations"]["full"]["runs"][0]["breakdowns"]["domain"]["ml"]
    document["configurations"]["full"]["runs"][0]["breakdowns"]["domain"]["ml"] = {
        **group,
        "claims": 10,
    }
    EvaluationRecord.from_json(json.dumps(document))
    document["configurations"]["full"]["runs"][0]["breakdowns"]["domain"]["ml"]["claims"] = 9
    assert problems(EvaluationRecord, document) == [
        ("configurations.full.runs.0.breakdowns.domain.ml", "small_group_on_test")
    ]


def test_dev_may_not_use_the_small_group_marker() -> None:
    document = read_valid("evaluation_record", "dev.json")
    document["configurations"]["full"]["runs"][0]["breakdowns"]["domain"]["ml"] = SMALL_GROUP
    assert problems(EvaluationRecord, document) == [
        ("configurations.full.runs.0.breakdowns.domain.ml", "small_group_on_dev")
    ]


@pytest.mark.parametrize("path", valid_paths("evaluation_record"), ids=lambda p: p.name)
def test_record_round_trip(path: Path) -> None:
    check_round_trip(EvaluationRecord, load_evaluation_record, path)


def test_record_invalid_fixture_table() -> None:
    check_table("evaluation_record", RECORD_INVALID)


@pytest.mark.parametrize("row", RECORD_INVALID, ids=[row[0] for row in RECORD_INVALID])
def test_record_invalid_fixture_fails_for_its_own_reason(row: Row) -> None:
    check_invalid("evaluation_record", load_evaluation_record, row)


# A line of predictions.jsonl ---------------------------------------------------------------------


def test_a_prediction_reads_its_fields() -> None:
    path = FIXTURES_ROOT / "evaluation_prediction" / "valid" / "sent_to_review.json"
    prediction = load_evaluation_prediction(path)
    assert prediction.status is ClaimStatus.INSUFFICIENT_EVIDENCE
    assert prediction.sent_to_review is True
    pair = prediction.pairs["G9103-c1-s1"]
    assert (pair.s3, pair.s5, pair.flags) == (SourceLabel.ENTAILS, SourceLabel.CONTRADICTS, ())


@pytest.mark.parametrize("path", valid_paths("evaluation_prediction"), ids=lambda p: p.name)
def test_prediction_round_trip_as_one_line(path: Path) -> None:
    prediction = load_evaluation_prediction(path)
    line = prediction.to_json_line()
    again = EvaluationPrediction.from_json(line)
    assert again == prediction
    assert again.to_json_line() == line
    assert line.endswith("\n")
    assert line.count("\n") == 1
    assert json.loads(line) == json.loads(path.read_text(encoding="utf-8"))


def test_prediction_invalid_fixture_table() -> None:
    check_table("evaluation_prediction", PREDICTION_INVALID)


@pytest.mark.parametrize("row", PREDICTION_INVALID, ids=[row[0] for row in PREDICTION_INVALID])
def test_prediction_invalid_fixture_fails_for_its_own_reason(row: Row) -> None:
    check_invalid("evaluation_prediction", load_evaluation_prediction, row)


# A line of test-looks.jsonl ----------------------------------------------------------------------


def test_a_test_look_reads_its_fields() -> None:
    look = load_evaluation_look(FIXTURES_ROOT / "test_look" / "valid" / "full_only.json")
    assert look.evaluation_id == "ev-0012"
    assert look.configurations == (Configuration.FULL,)
    assert look.runs == 3


@pytest.mark.parametrize("path", valid_paths("test_look"), ids=lambda p: p.name)
def test_test_look_round_trip_as_one_line(path: Path) -> None:
    look = load_evaluation_look(path)
    line = look.to_json_line()
    again = EvaluationLook.from_json(line)
    assert again == look
    assert again.to_json_line() == line
    assert line.count("\n") == 1
    assert json.loads(line) == json.loads(path.read_text(encoding="utf-8"))


def test_test_look_invalid_fixture_table() -> None:
    check_table("test_look", LOOK_INVALID)


@pytest.mark.parametrize("row", LOOK_INVALID, ids=[row[0] for row in LOOK_INVALID])
def test_test_look_invalid_fixture_fails_for_its_own_reason(row: Row) -> None:
    check_invalid("test_look", load_evaluation_look, row)


# The trace of a claim in a dev run (2026-12-20) ---------------------------------------------------

TRACE_INVALID: list[Row] = [
    ("missing_claim_id.json", "claim_id", "missing"),
    ("unknown_key.json", "comment", "unknown_key"),
    ("newer_schema_version.json", "schema_version", "schema_version_newer"),
    ("malformed_json.json", "<document>", "invalid_json"),
    ("configuration_unknown.json", "configuration", "enum"),
    ("run_above_three.json", "run", "less_than_equal"),
    ("call_with_output_and_error.json", "calls.1.raw_output", "output_or_error"),
    ("call_with_neither.json", "calls.0.raw_output", "output_or_error"),
    ("failure_without_step.json", "failed_step", "failure_without_step"),
    ("step_without_failure.json", "failure", "step_without_failure"),
    ("retrieval_without_splitter.json", "retrieval.splitter", "missing"),
]


def test_a_trace_reads_its_fields() -> None:
    trace = load_evaluation_trace(FIXTURES_ROOT / "evaluation_trace" / "valid" / "step_failed.json")
    assert trace.claim_id == "G9100-c1"
    assert trace.configuration is Configuration.FULL
    assert trace.run == 1
    assert trace.failed_step == "s3"
    assert trace.failure is not None
    assert trace.failure.http_status == 401
    assert trace.calls[0].raw_output == '{"candidates": []}'
    assert trace.calls[1].error is not None
    assert trace.calls[1].error.type == "ModelAuthenticationError"


@pytest.mark.parametrize("path", valid_paths("evaluation_trace"), ids=lambda p: p.name)
def test_trace_round_trip(path: Path) -> None:
    check_round_trip(EvaluationTrace, load_evaluation_trace, path)


def test_trace_invalid_fixture_table() -> None:
    check_table("evaluation_trace", TRACE_INVALID)


@pytest.mark.parametrize("row", TRACE_INVALID, ids=lambda r: r[0])
def test_trace_invalid_fixture_fails_for_its_own_reason(row: Row) -> None:
    check_invalid("evaluation_trace", load_evaluation_trace, row)


def test_a_record_without_paired_comparisons_still_reads() -> None:
    """Records written before M2-20 have no `paired` key; it reads as none."""
    document = read_valid("evaluation_record", "dev.json")
    del document["paired"]
    record = EvaluationRecord.validate_document(document, "dev.json")
    assert record.paired == {}


def test_a_dev_record_reads_its_paired_comparison() -> None:
    record = load_evaluation_record(FIXTURES_ROOT / "evaluation_record" / "valid" / "dev.json")
    (paired,) = record.paired[Configuration.SINGLE_MODEL]
    assert paired.run == 1
    assert paired.claims == 4
    assert paired.cost_unknown_calls == 0
    assert paired.cost_usd is not None
    assert paired.cost_usd.estimate == -0.00275
    assert paired.model_time_ms.estimate == -687.5


def test_a_record_without_an_output_limit_still_reads() -> None:
    """Records written before the limit (2026-12-20) have no such key; it reads as none."""
    document = read_valid("evaluation_record", "dev.json")
    document.pop("max_output_tokens", None)
    record = EvaluationRecord.validate_document(document, "dev.json")
    assert record.max_output_tokens is None


# Output limits per model (maintainer, 2026-12-27) ----------------------------------------------


def test_a_configuration_records_the_output_limit_of_each_of_its_models() -> None:
    record = load_evaluation_record(FIXTURES_ROOT / "evaluation_record" / "valid" / "dev.json")
    full = record.configurations[Configuration.FULL]
    assert full.output_limits == {
        "anthropic/claude-haiku-5.5": 4096,
        "openai/gpt-4.1-mini": 4096,
        "openai/gpt-4o-mini": 4096,
    }
    assert record.configurations[Configuration.SINGLE_MODEL].output_limits == {
        "openai/gpt-4.1-mini": 4096
    }


def test_a_record_written_before_per_model_limits_reads_them_as_empty() -> None:
    document = read_valid("evaluation_record", "dev.json")
    for configuration in document["configurations"].values():
        configuration.pop("output_limits")
    record = EvaluationRecord.validate_document(document, "dev.json")
    assert record.configurations[Configuration.FULL].output_limits == {}


# The review flag against expert_would_review (maintainer, 2026-12-28) ----------------------------


def test_a_run_records_the_review_flag_against_expert_would_review() -> None:
    record = load_evaluation_record(FIXTURES_ROOT / "evaluation_record" / "valid" / "dev.json")
    claims = record.configurations[Configuration.FULL].runs[0].metrics.claims
    assert claims.expert_review is not None
    assert (claims.expert_review.claims, claims.expert_review.precision) == (0, None)


def test_a_record_written_before_the_comparison_reads_it_as_none() -> None:
    document = read_valid("evaluation_record", "dev.json")
    for configuration in document["configurations"].values():
        for run in configuration["runs"]:
            run["metrics"]["claims"].pop("expert_review", None)
    record = EvaluationRecord.validate_document(document, "dev.json")
    assert record.configurations[Configuration.FULL].runs[0].metrics.claims.expert_review is None


# Retrieval settings: k, the splitter and the table view (tables@1, 2026-12-26) -------------------


def test_a_record_names_its_retrieval_settings() -> None:
    record = load_evaluation_record(FIXTURES_ROOT / "evaluation_record" / "valid" / "dev.json")
    assert record.retrieval is not None
    assert record.retrieval.splitter == "passages@1"
    assert record.retrieval.full_text_k == 8
    assert record.retrieval.tables == "tables@1"
    assert record.retrieval.table_max_characters == 8000


def test_a_trace_names_its_retrieval_settings_and_older_ones_read_as_none() -> None:
    folder = FIXTURES_ROOT / "evaluation_trace" / "valid"
    trace = load_evaluation_trace(folder / "completed.json")
    assert trace.retrieval is not None
    assert trace.retrieval.tables == "tables@1"
    # A trace written before tables@1 has no such key.
    document = read_valid("evaluation_trace", "completed.json")
    del document["retrieval"]
    assert EvaluationTrace.validate_document(document, "older").retrieval is None


# The code that ran, and where the estimate was priced (maintainer, 2026-12-27) -------------------


def test_a_record_names_the_code_that_ran_and_where_its_estimate_was_priced() -> None:
    folder = FIXTURES_ROOT / "evaluation_record" / "valid"
    test = load_evaluation_record(folder / "test.json")
    assert test.code is not None
    assert (test.code.utux_version, test.code.commit, test.code.tree_clean) == (
        "0.0.0",
        "1" * 40,
        True,
    )
    assert test.estimate.priced_from == ("/synthetic/out",)
    # On dev a changed tree is recorded, not refused.
    dev = load_evaluation_record(folder / "dev.json")
    assert dev.code is not None
    assert dev.code.tree_clean is False


def test_an_older_dev_record_without_code_or_priced_from_still_reads() -> None:
    document = read_valid("evaluation_record", "dev.json")
    del document["code"]
    del document["estimate"]["priced_from"]
    record = EvaluationRecord.validate_document(document, "older")
    assert record.code is None
    assert record.estimate.priced_from == ()


def test_a_dev_record_outside_a_git_tree_has_no_commit() -> None:
    document = read_valid("evaluation_record", "dev.json")
    document["code"] = {"utux_version": "0.0.0", "commit": None, "tree_clean": None}
    record = EvaluationRecord.validate_document(document, "installed")
    assert record.code is not None
    assert record.code.commit is None


def test_a_look_names_the_utux_version_and_commit_and_older_lines_read_as_none() -> None:
    look = load_evaluation_look(FIXTURES_ROOT / "test_look" / "valid" / "full_only.json")
    assert (look.utux_version, look.commit) == ("0.0.0", "1" * 40)
    document = read_valid("test_look", "full_only.json")
    del document["utux_version"]
    del document["commit"]
    older = EvaluationLook.validate_document(document, "older")
    assert (older.utux_version, older.commit) == (None, None)
