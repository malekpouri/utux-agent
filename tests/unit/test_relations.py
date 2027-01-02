"""M3-10: relations between result records, their sentences, and the values shown.

Every record is synthetic. The expected sentences and numbers are written out
by hand; the values of `_folds` are those of the maintainer's toy run.
"""

import pytest

from utux.core.agents import (
    AnalysisOutput,
    check_done,
    check_results,
    departures_in,
    render_results,
)
from utux.core.project_claims import render_conclusions
from utux.core.relations import (
    ROUNDING_NOTE,
    Refused,
    Related,
    RelationProposal,
    relate,
    rounding_note,
    scope_text,
    shown_values,
    stated_relations,
)
from utux.errors import AnswerRejectedError
from utux.schemas.claim_ledger import RelationKind
from utux.schemas.claim_limits import ClaimLimits
from utux.schemas.result_record import ResultRecord
from utux.verification.numeric import NumericFinding, check_numbers

LR, TREE = "logistic_regression", "decision_tree"
BOTH = "logistic_regression_minus_decision_tree"


def _record(number: int, metric: str, value: float, **changed: object) -> ResultRecord:
    fields: dict[str, object] = {
        "schema_version": 1,
        "id": f"R{number:04d}",
        "metric": metric,
        "value": value,
        "unit": "score",
        "dataset": "dataset_x",
        "model": None,
        "split": "cv5",
        "run_id": "r002",
        "source": "runs/r002/outputs/metrics.json",
        "tolerance": 0.005,
    }
    return ResultRecord.model_validate(fields | changed)


def _folds() -> list[ResultRecord]:
    count = {"unit": "folds", "model": BOTH, "tolerance": 0.0}
    return [
        _record(1, f"accuracy_{LR}_nested_mean", 0.9736686849868033, model=LR),
        _record(2, f"accuracy_{LR}_nested_std", 0.018589799576866343, model=LR),
        _record(3, f"accuracy_{TREE}_nested_mean", 0.9174351808725353, model=TREE),
        _record(4, "accuracy_difference_mean", 0.05623350411426795, model=BOTH),
        _record(5, f"folds_won_{LR}", 5.0, **count),
        _record(6, "folds_tied", 0.0, **count),
        _record(7, f"folds_won_{TREE}", 0.0, **count),
    ]


def _relate(relation: str, *numbers: int, records: list[ResultRecord]) -> Related | Refused:
    proposal = RelationProposal.model_validate(
        {"relation": relation, "records": [f"R{n:04d}" for n in numbers]}
    )
    return relate(proposal, records, shown_values(records))


# The values shown


def test_related_numbers_get_one_more_decimal_at_most() -> None:
    shown = shown_values(_folds())
    # Two decimals give 0.97 - 0.92 = 0.05, not 0.06. One more gives 0.057, not
    # 0.056, and no more is added: a note says why (maintainer, 2027-01-01).
    assert (shown["R0001"], shown["R0003"], shown["R0004"]) == ("0.974", "0.917", "0.056")
    # A number that is part of no difference keeps the decimals of its tolerance.
    assert shown["R0002"] == "0.02"


@pytest.mark.parametrize("tolerance", [0.05, 0.005, 0.0005, 1e-9, 0.0])
def test_no_value_has_more_than_one_decimal_beyond_its_own(tolerance: float) -> None:
    values = (0.9736686849868033, 0.9174351808725353)
    records = [_record(n, "f1", v, tolerance=tolerance) for n, v in enumerate(values, start=1)]
    records.append(_record(3, "f1 difference", values[0] - values[1], tolerance=tolerance))
    alone = {r.id: shown_values([r])[r.id] for r in records}
    for record_id, text in shown_values(records).items():
        assert len(text) <= len(alone[record_id]) + (2 if "." not in alone[record_id] else 1)


def test_the_note_is_added_only_where_shown_differences_do_not_add_up() -> None:
    records = _folds()
    related = _relate("difference", 1, 3, 4, records=records)
    compared = _relate("compare", 1, 3, records=records)
    assert isinstance(related, Related)
    assert isinstance(compared, Related)
    assert rounding_note([related, compared], records) == ROUNDING_NOTE
    assert ROUNDING_NOTE == "Differences are computed before rounding."
    assert rounding_note([compared], records) is None
    exact = [_record(n, "f1", v) for n, v in ((1, 0.95), (2, 0.9), (3, 0.05))]
    agreed = _relate("difference", 1, 2, 3, records=exact)
    assert isinstance(agreed, Related)
    assert rounding_note([agreed], exact) is None


def test_a_count_is_shown_as_a_whole_number() -> None:
    shown = shown_values(_folds())
    assert (shown["R0005"], shown["R0006"]) == ("5", "0")


def test_values_that_differ_beyond_their_tolerances_never_look_equal() -> None:
    records = [_record(n, "f1", v, tolerance=1e-7) for n, v in ((1, 0.91231), (2, 0.91234))]
    # Four decimals, the most a tolerance gives, would show 0.9123 for both.
    assert shown_values(records) == {"R0001": "0.91231", "R0002": "0.91234"}


@pytest.mark.parametrize(
    ("value", "tolerance", "shown"),
    [
        (0.956140350877193, 1e-12, "0.9561"),
        (0.956140350877193, 0.0, "0.9561"),
        (0.5, 0.0, "0.5"),
        (0.00001234567, 0.0, "0.00001235"),
        (12.3456, 0.5, "12"),
    ],
)
def test_the_tolerance_alone_does_not_decide_the_decimals(
    value: float, tolerance: float, shown: str
) -> None:
    record = _record(1, "loss", value, tolerance=tolerance)
    assert shown_values([record]) == {"R0001": shown}


# The relations


def test_the_greater_value_is_named_whatever_the_order_of_the_proposal() -> None:
    found = _relate("compare", 3, 1, records=_folds())
    assert isinstance(found, Related)
    assert (found.kind, found.records) == (RelationKind.GREATER, ("R0001", "R0003"))
    assert found.sentence == (
        "On the dataset dataset_x (split cv5), the accuracy nested mean of logistic regression "
        "was greater than the accuracy nested mean of decision tree: 0.974 [R0001] against "
        "0.917 [R0003]."
    )


@pytest.mark.parametrize(("second", "kind"), [(0.905, "no_difference"), (0.889, "greater")])
def test_a_difference_must_be_larger_than_the_tolerances(second: float, kind: str) -> None:
    # The tolerances of 0.005 allow 0.01 together: 0.005 is within, 0.011 beyond.
    records = [_record(1, "accuracy", 0.9, model="a"), _record(2, "accuracy", second, model="b")]
    found = _relate("compare", 1, 2, records=records)
    assert isinstance(found, Related)
    assert found.kind.value == kind
    assert ("no difference beyond the tolerance" in found.sentence) == (kind == "no_difference")


def test_a_difference_names_its_three_records() -> None:
    found = _relate("difference", 1, 3, 4, records=_folds())
    assert isinstance(found, Related)
    assert found.sentence == (
        "On the dataset dataset_x (split cv5), the accuracy difference mean of logistic "
        "regression minus decision tree was 0.056 [R0004], the difference between the accuracy "
        "nested mean of logistic regression, 0.974 [R0001], and the accuracy nested mean of "
        "decision tree, 0.917 [R0003]."
    )
    wrong = _relate("difference", 3, 1, 4, records=_folds())
    assert wrong == Refused(("R0003", "R0001", "R0004"), "R0004 is not R0003 minus R0001")


def test_all_and_none_of_the_folds() -> None:
    everything = _relate("share", 5, 6, 7, records=_folds())
    assert isinstance(everything, Related)
    assert everything.kind is RelationKind.ALL
    assert everything.sentence == (
        "On the dataset dataset_x (split cv5), for logistic regression minus decision tree, all "
        "the folds counted belong to the folds won logistic regression: 5 folds [R0005], with "
        "0 folds [R0006] for the folds tied and 0 folds [R0007] for the folds won decision tree."
    )
    nothing = _relate("share", 7, 5, 6, records=_folds())
    assert isinstance(nothing, Related)
    assert nothing.kind is RelationKind.NONE


def test_counts_that_leave_folds_out_are_refused() -> None:
    records = _folds()
    records[4] = records[4].model_copy(update={"value": 4.0})
    found = _relate("share", 5, 6, 7, records=records)
    assert found == Refused(("R0005", "R0006", "R0007"), "the counts do not cover the folds of cv5")
    some = [_record(1, "hits", 3.0, tolerance=0.0), _record(2, "misses", 1.0, tolerance=0.0)]
    assert isinstance(_relate("share", 1, 2, records=some), Refused)


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ({"unit": "percent"}, "unit"),
        ({"dataset": "dataset_y"}, "dataset"),
        ({"split": "test"}, "split"),
        ({"run_id": "r001"}, "execution"),
    ],
)
def test_records_of_another_setting_are_not_related(change: dict[str, str], field: str) -> None:
    records = [_record(1, "accuracy", 0.9), _record(2, "accuracy", 0.8, **change)]
    for relation in ("compare", "share"):
        found = _relate(relation, 1, 2, records=records)
        assert found == Refused(("R0001", "R0002"), f"the records differ in their {field}")


@pytest.mark.parametrize("other", ["auc", "accuracy_std"])
def test_different_measures_are_not_compared(other: str) -> None:
    records = [_record(1, "accuracy", 0.9), _record(2, other, 0.8)]
    found = _relate("compare", 1, 2, records=records)
    assert found == Refused(("R0001", "R0002"), "the records measure different things")


def _findings(text: str, file: str, records: list[ResultRecord]) -> tuple[NumericFinding, ...]:
    """The numeric check as the ledger step makes it: it knows the sentences code wrote."""
    return check_numbers(text, file, records, stated_relations(text, records)).findings


def test_no_sentence_overclaims_and_the_numeric_check_finds_nothing_in_any() -> None:
    records = _folds()
    proposals = (("compare", 1, 3), ("difference", 1, 3, 4), ("share", 5, 6, 7), ("share", 7, 5, 6))
    for relation, *numbers in proposals:
        found = _relate(str(relation), *(int(n) for n in numbers), records=records)
        assert isinstance(found, Related)
        for word in ("significant", "better", "outperform"):
            assert word not in found.sentence
        assert _findings(found.sentence, "conclusions.md", records) == ()


# conclusions.md


def test_conclusions_say_once_that_differences_are_computed_before_rounding() -> None:
    records = _folds()
    found = [
        _relate("difference", 1, 3, 4, records=records),
        _relate("compare", 1, 3, records=records),
    ]
    related = [r for r in found if isinstance(r, Related)]
    limits = ClaimLimits.model_validate(
        {
            "schema_version": 1,
            "scope": None,
            "supported_claim": None,
            "search_artifact": None,
            "limits": [{"id": "L001", "kind": "novelty", "text": "No search was made."}],
        }
    )
    text = render_conclusions(related, [], limits, records)
    assert text.count(ROUNDING_NOTE) == 1
    assert text.index(related[-1].sentence) < text.index(ROUNDING_NOTE) < text.index("## Limits")
    assert set(stated_relations(text, records)) == {r.sentence for r in related}
    assert _findings(text, "conclusions.md", records) == ()
    assert ROUNDING_NOTE not in render_conclusions(related[1:], [], limits, records)


# results.md


def test_results_md_says_what_was_done_and_answers_within_the_scope() -> None:
    records = _folds()
    output = AnalysisOutput.model_validate(
        {
            "done": "Both models were tuned in inner folds of each of the five outer folds.",
            "text": "The mean accuracy was [R0001] for logistic regression.",
            "departures": [],
            "answer": [
                {"relation": "compare", "records": ["R0001", "R0003"]},
                {"relation": "compare", "records": ["R0001", "R0002"]},
            ],
        }
    )
    text = render_results(output, records)
    assert text == (
        "# Results\n\n"
        "## What was done\n\n"
        "Both models were tuned in inner folds of each of the five outer folds.\n\n"
        "## Findings\n\n"
        "The mean accuracy was 0.974 [R0001] for logistic regression.\n\n"
        "## Answer to the question\n\n"
        "On the dataset dataset_x (split cv5), the accuracy nested mean of logistic regression "
        "was greater than the accuracy nested mean of decision tree: 0.974 [R0001] against "
        "0.917 [R0003].\n\n"
        "## Scope\n\n"
        "The results support conclusions only about the dataset dataset_x, the split cv5, the "
        "models logistic_regression, decision_tree and logistic_regression_minus_decision_tree, "
        "from one execution (r002).\n"
    )
    check_results(text, records)
    assert _findings(text, "results.md", records) == ()


def test_results_md_lists_the_departures_the_analyst_reports() -> None:
    output = AnalysisOutput.model_validate(
        {
            "done": "A fit.",
            "text": "The mean accuracy was [R0001].",
            "answer": [],
            "departures": ["No scaling was\napplied."],
        }
    )
    text = render_results(output, _folds())
    assert "## Departures from the plan\n\n" in text
    assert "No code checked them.\n\n- No scaling was applied.\n\n## Findings" in text
    assert departures_in(text) == ("No scaling was applied.",)
    check_results(text, _folds())
    assert departures_in(text.replace("Departures from", "Other")) == ()


def test_the_scope_says_when_there_is_more_than_one_execution() -> None:
    records = [_record(1, "f1", 0.5), _record(2, "f1", 0.6, run_id="r003")]
    assert "from more than one execution (r002 and r003)." in scope_text(records)


def test_the_folds_named_must_be_those_of_the_records() -> None:
    check_done("There were five outer folds, each with three inner folds.", _folds())
    with pytest.raises(AnswerRejectedError) as refused:
        check_done("Both models were scored on ten outer folds.", _folds())
    assert refused.value.code == "fold_count_mismatch"
    with pytest.raises(AnswerRejectedError):
        check_done("The accuracy was [R0001].", _folds())
