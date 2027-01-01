"""M2-15: numeric traceability and internal consistency, on synthetic texts.

Every manuscript and record here is synthetic. The expected values are worked
out by hand in the comments: a marked number equals its record's value at
the precision shown when they differ by at most half a unit of its last
decimal.
"""

import pytest

from utux.core.agents import AnalysisOutput, render_results
from utux.schemas.result_record import ResultRecord
from utux.verification.numeric import CHECK, NumericCheck, check_numbers


def _record(
    rid: str,
    value: float,
    *,
    metric: str = "accuracy",
    unit: str = "score",
    dataset: str = "breast_cancer",
    model: str | None = "logistic_regression",
    split: str | None = "cv5",
    tolerance: float = 0.005,
) -> ResultRecord:
    return ResultRecord(
        schema_version=1,
        id=rid,
        metric=metric,
        value=value,
        unit=unit,
        dataset=dataset,
        model=model,
        split=split,
        run_id="r001",
        source="runs/r001/outputs/metrics.json",
        tolerance=tolerance,
    )


LR = _record("R0001", 0.9512)
TREE = _record("R0002", 0.9161, model="decision_tree")


def _codes(check: NumericCheck) -> list[str]:
    return [finding.code for finding in check.findings]


def _results(body: str) -> str:
    return f"# Results\n\n{body}\n"


def test_the_check_has_a_version() -> None:
    assert CHECK == "numeric_check@2"


def test_results_md_as_utux_writes_it_has_no_finding() -> None:
    text = render_results(
        AnalysisOutput(
            done="Both models were fitted.",
            answer=(),
            departures=(),
            text="Under 5-fold cross-validation, logistic regression reached [R0001] "
            "and the decision tree [R0002].",
        ),
        [LR, TREE],
    )
    check = check_numbers(text, "results.md", [LR, TREE])
    assert check.findings == ()
    assert [(m.record_id, m.number, m.matches) for m in check.marked] == [
        ("R0001", "0.95", True),
        ("R0002", "0.92", True),
    ]


@pytest.mark.parametrize(
    ("shown", "matches"),
    [
        # 0.9512 to two decimals is 0.95; |0.9512 - 0.95| = 0.0012 <= 0.005.
        ("0.95", True),
        # |0.9512 - 0.951| = 0.0002 <= 0.0005.
        ("0.951", True),
        # |0.9512 - 0.9512| = 0.
        ("0.9512", True),
        # |0.9512 - 1.0| = 0.0488 <= 0.05.
        ("1.0", True),
        # |0.9512 - 0.9| = 0.0512 > 0.05.
        ("0.9", False),
        # |0.9512 - 0.93| = 0.0212 > 0.005.
        ("0.93", False),
        # |0.9512 - 0.952| = 0.0008 > 0.0005: the extra decimal must be right too.
        ("0.952", False),
    ],
)
def test_a_marked_number_equals_its_record_at_the_precision_shown(
    shown: str, matches: bool
) -> None:
    text = _results(f"Logistic regression reached {shown} [R0001].")
    check = check_numbers(text, "results.md", [LR])
    assert [m.matches for m in check.marked] == [matches]
    if matches:
        assert check.findings == ()
    else:
        (finding,) = check.findings
        assert (finding.code, finding.severity) == ("value_mismatch", "error")
        assert (finding.record_id, finding.found, finding.expected) == ("R0001", shown, "0.9512")
        assert text[finding.start : finding.end] == shown


def test_an_integer_is_compared_to_the_nearest_unit() -> None:
    seconds = _record("R0003", 12.4, metric="training time", unit="s", model=None, split=None)
    assert (
        check_numbers(_results("Training took 12 s [R0003]."), "results.md", [seconds]).findings
        == ()
    )
    (finding,) = check_numbers(
        _results("Training took 13 s [R0003]."), "results.md", [seconds]
    ).findings
    assert finding.code == "value_mismatch"


def test_a_negative_number_keeps_its_sign() -> None:
    change = _record("R0004", -0.031, metric="accuracy change", model=None)
    assert (
        check_numbers(_results("The change was -0.031 [R0004]."), "results.md", [change]).findings
        == ()
    )
    (finding,) = check_numbers(
        _results("The change was 0.031 [R0004]."), "results.md", [change]
    ).findings
    assert finding.code == "value_mismatch"


def test_an_unknown_record_is_an_error() -> None:
    (finding,) = check_numbers(_results("It reached 0.95 [R0009]."), "results.md", [LR]).findings
    assert (finding.code, finding.severity, finding.record_id) == (
        "unknown_record",
        "error",
        "R0009",
    )


# Context: the M1-16 finding and the closed lists -------------------------------------------


def test_the_m1_16_finding_test_split_for_a_cv5_record() -> None:
    text = _results("Logistic regression reached 0.95 [R0001] on the test split.")
    (finding,) = check_numbers(text, "results.md", [LR]).findings
    assert (finding.code, finding.severity, finding.field) == ("context_mismatch", "error", "split")
    assert (finding.expected, finding.found) == ("cv5", "test")


@pytest.mark.parametrize(
    ("sentence", "findings"),
    [
        ("Under 5-fold cross-validation it reached 0.95 [R0001].", []),
        ("Under cross-validation it reached 0.95 [R0001].", []),
        ("Under 10-fold cross-validation it reached 0.95 [R0001].", ["split"]),
        ("On the held-out set it reached 0.95 [R0001].", ["split"]),
        ("On the validation set it reached 0.95 [R0001].", ["split"]),
        ("It reached 0.95 [R0001].", []),
    ],
)
def test_split_words_must_name_the_records_split(sentence: str, findings: list[str]) -> None:
    check = check_numbers(_results(sentence), "results.md", [LR])
    assert [f.field for f in check.findings] == findings


def test_a_test_split_record_takes_test_words() -> None:
    test = _record("R0005", 0.95, split="test")
    assert (
        check_numbers(
            _results("On the test set it reached 0.95 [R0005]."), "results.md", [test]
        ).findings
        == ()
    )


@pytest.mark.parametrize(
    ("sentence", "findings"),
    [
        ("The accuracy was 0.95 [R0001].", []),
        ("The AUC was 0.95 [R0001].", ["metric"]),
        ("The balanced accuracy was 0.95 [R0001].", ["metric"]),
        ("The F1 score was 0.95 [R0001].", ["metric"]),
    ],
)
def test_a_metric_named_must_be_the_records(sentence: str, findings: list[str]) -> None:
    check = check_numbers(_results(sentence), "results.md", [LR])
    assert [f.field for f in check.findings] == findings


def test_a_dataset_or_model_named_must_be_the_records() -> None:
    iris = _record("R0006", 0.97, dataset="iris")
    records = [LR, TREE, iris]
    # R0001 is logistic regression on breast_cancer.
    wrong_dataset = _results("On iris, logistic regression reached 0.95 [R0001].")
    (finding,) = check_numbers(wrong_dataset, "results.md", records).findings
    assert (finding.field, finding.expected, finding.found) == ("dataset", "breast_cancer", "iris")
    wrong_model = _results("The decision tree reached 0.95 [R0001].")
    (finding,) = check_numbers(wrong_model, "results.md", records).findings
    assert (finding.field, finding.expected, finding.found) == (
        "model",
        "logistic_regression",
        "decision_tree",
    )
    # A sentence that names both models covers both records.
    both = _results("Logistic regression reached 0.95 [R0001] and the decision tree 0.92 [R0002].")
    assert check_numbers(both, "results.md", records).findings == ()


def test_a_percent_sign_needs_a_percent_record() -> None:
    (finding,) = check_numbers(_results("It reached 95.12% [R0001]."), "results.md", [LR]).findings
    assert (finding.code, finding.field, finding.found) == ("context_mismatch", "unit", "%")
    percent = _record("R0007", 95.12, unit="%")
    assert (
        check_numbers(_results("It reached 95.12% [R0007]."), "results.md", [percent]).findings
        == ()
    )
    (finding,) = check_numbers(
        _results("It reached 95.12 [R0007]."), "results.md", [percent]
    ).findings
    assert (finding.field, finding.expected, finding.found) == ("unit", "%", None)


# Untraced numbers -------------------------------------------------------------------------------


def test_an_unmarked_number_in_results_is_a_warning() -> None:
    text = _results("The tree reached 0.91 overall.")
    (finding,) = check_numbers(text, "results.md", [LR]).findings
    assert (finding.code, finding.severity, finding.found) == ("untraced_number", "warning", "0.91")
    assert text[finding.start : finding.end] == "0.91"


def test_a_configuration_parameter_is_a_warning_in_v1() -> None:
    text = "# Method\n\nWe trained with a learning rate of 0.001 for 20 epochs.\n"
    check = check_numbers(text, "method.md", [])
    assert [(f.code, f.severity, f.found) for f in check.findings] == [
        ("untraced_number", "warning", "0.001"),
        ("untraced_number", "warning", "20"),
    ]


MANUSCRIPT = """# A synthetic study

## Introduction

Accuracy rose from 0.81 to 0.95 between 2015 and 2020.

## 2 Methods

We follow Section 3.1 and Figure 2a, as in the 2nd study [3] and [2, 5]. Smith
reported 0.88 on the same data [@smith2020]. GPT-4 and COVID-19 and F1 are
names. See `seed = 42` and https://example.org/run/17. Five-fold, the 5-fold
cross-validation. In 2019 we ran 3 seeds.

### 2.1 Setup

Batch size 64.

## Results

Table 1: Accuracy under 5-fold cross-validation.

| Model | Accuracy |
| --- | --- |
| Logistic regression | 0.95 [R0001] |
| Decision tree | 0.92 [R0002] |

## Discussion

The 0.03 gap is small.
"""


def test_only_methods_and_results_are_scanned_with_the_fixed_exclusions() -> None:
    check = check_numbers(MANUSCRIPT, "paper/main.md", [LR, TREE])
    # Introduction and Discussion are out of scope; in Methods, years, section,
    # figure and table numbers, ordinals, numeric citations, a cited sentence,
    # names with digits, code, URLs and fold counts are excluded. What remains:
    # 3 seeds and batch size 64, in a subsection of Methods.
    assert [(f.code, f.found) for f in check.findings] == [
        ("untraced_number", "3"),
        ("untraced_number", "64"),
    ]
    assert [m.place for m in check.marked] == ["table", "table"]


def test_a_file_other_than_results_or_method_without_headings_is_out_of_scope() -> None:
    assert check_numbers("It reached 0.91.\n", "notes.md", []).findings == ()


def test_a_marked_number_is_checked_in_any_section() -> None:
    text = "# Paper\n\n## Discussion\n\nThe model reached 0.93 [R0001].\n"
    assert _codes(check_numbers(text, "paper/main.md", [LR])) == ["value_mismatch"]


# Internal consistency --------------------------------------------------------------------------


def test_the_same_marker_with_different_numbers_is_inconsistent() -> None:
    # 0.955: 0.95 and 0.96 each match at two decimals (|diff| = 0.005), but
    # they disagree with each other.
    mid = _record("R0008", 0.955)
    text = _results(
        "It reached 0.95 [R0008].\n\n"
        "| Model | Accuracy |\n| --- | --- |\n| LR | 0.96 [R0008] |\n\n"
        "Figure 1: Accuracy, 0.955 [R0008]."
    )
    check = check_numbers(text, "results.md", [mid])
    assert [m.place for m in check.marked] == ["text", "table", "caption"]
    assert all(m.matches for m in check.marked)
    (finding,) = check.findings
    assert (finding.code, finding.severity, finding.record_id) == (
        "inconsistent_number",
        "error",
        "R0008",
    )
    assert (finding.expected, finding.found, finding.place) == ("0.95", "0.96", "table")


def test_the_same_value_at_different_precisions_is_consistent() -> None:
    # 0.951 rounds to 0.95 at the coarser precision.
    text = _results("It reached 0.95 [R0001].\n\nFigure 1: Accuracy, 0.951 [R0001].")
    assert check_numbers(text, "results.md", [LR]).findings == ()


def test_findings_are_in_text_order() -> None:
    text = _results("It reached 0.93 [R0001]. The tree reached 0.91 overall. AUC 0.95 [R0001].")
    check = check_numbers(text, "results.md", [LR])
    starts = [f.start for f in check.findings]
    assert starts == sorted(starts)
    assert _codes(check) == ["value_mismatch", "untraced_number", "context_mismatch"]


# How a marker attaches to its number (maintainer, 2026-12-01) ---------------------------------


def test_a_marker_takes_the_nearest_number_within_three_words() -> None:
    text = _results("It reached 0.95 overall [R0001].")
    check = check_numbers(text, "results.md", [LR])
    assert check.findings == ()
    assert [(m.record_id, m.number) for m in check.marked] == [("R0001", "0.95")]


def test_three_words_between_attach_and_four_do_not() -> None:
    three = _results("It reached 0.95 across all folds [R0001].")
    assert [m.number for m in check_numbers(three, "results.md", [LR]).marked] == ["0.95"]
    four = _results("It reached 0.95 across all the folds [R0001].")
    check = check_numbers(four, "results.md", [LR])
    assert check.marked == ()
    assert [(f.code, f.found) for f in check.findings] == [("untraced_number", "0.95")]


def test_of_two_numbers_the_marker_takes_the_nearer() -> None:
    # The record is 0.931, so 0.93 matches it, and 0.95 is left untraced.
    record = _record("R0001", 0.931)
    text = _results("It reached 0.95 and 0.93 [R0001].")
    check = check_numbers(text, "results.md", [record])
    assert [(m.record_id, m.number, m.matches) for m in check.marked] == [("R0001", "0.93", True)]
    assert [(f.code, f.severity, f.found) for f in check.findings] == [
        ("untraced_number", "warning", "0.95")
    ]


def test_a_marker_does_not_reach_into_another_clause() -> None:
    text = _results("It reached 0.95; the tree [R0001].")
    check = check_numbers(text, "results.md", [LR])
    assert check.marked == ()
    assert [(f.code, f.found) for f in check.findings] == [("untraced_number", "0.95")]


def test_a_marker_with_no_number_is_not_a_finding() -> None:
    check = check_numbers(_results("See [R0001] for the accuracy."), "results.md", [LR])
    assert (check.marked, check.findings) == ((), ())


def test_a_unit_after_the_number_still_counts_with_words_between() -> None:
    seconds = _record("R0003", 12.4, metric="training time", unit="s", model=None, split=None)
    text = _results("Training took 12 s in total [R0003].")
    check = check_numbers(text, "results.md", [seconds])
    assert check.findings == ()
    assert [m.number for m in check.marked] == ["12"]
