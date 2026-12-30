"""M3-10: which model, side, dataset, split or measure a sentence gives each number to.

Every record and sentence is synthetic. The property tests run every form the
check accepts: with the two names swapped, no number of it may be verified.
"""

from collections.abc import Sequence
from itertools import product

import pytest

from utux.core.relations import Related, RelationProposal, relate, shown_values, stated_relations
from utux.schemas.result_record import ResultRecord
from utux.verification.numeric import NumericFinding, check_numbers

A, B = "logistic_regression", "decision_tree"
BOTH = f"{A}_minus_{B}"
COMPARED = "comparison_not_checked"


def _record(
    rid: str,
    value: float,
    metric: str = "accuracy_mean",
    model: str | None = A,
    *,
    unit: str = "score",
    dataset: str = "alpha_table",
    split: str = "cv5",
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


RECORDS = [
    _record("R0001", 0.9737),
    _record("R0002", 0.9174, model=B),
    _record("R0003", 0.0186, "accuracy_std"),
    _record("R0004", 0.0287, "accuracy_std", B),
    _record("R0005", 0.0563, "accuracy_difference_mean", BOTH),
    _record("R0006", 4.0, f"folds_won_{A}", BOTH, unit="folds", tolerance=0.0),
    _record("R0007", 0.0, "folds_tied", BOTH, unit="folds", tolerance=0.0),
    _record("R0008", 1.0, f"folds_won_{B}", BOTH, unit="folds", tolerance=0.0),
]


def _findings(
    text: str, records: Sequence[ResultRecord] = RECORDS, stated: str = ""
) -> dict[str, list[NumericFinding]]:
    """The findings of a text by record; `stated` holds the relations code wrote elsewhere."""
    relations = {**stated_relations(stated, records), **stated_relations(text, records)}
    check = check_numbers(text, "results.md", records, relations)
    found: dict[str, list[NumericFinding]] = {m.record_id: [] for m in check.marked}
    for finding in check.findings:
        if finding.record_id is not None:
            found[finding.record_id].append(finding)
    return found


def _codes(text: str, stated: str = "") -> dict[str, list[str]]:
    return {r: [f.code for f in fs] for r, fs in _findings(text, stated=stated).items()}


def _compared(*ids: str, records: Sequence[ResultRecord] = RECORDS, kind: str = "compare") -> str:
    proposal = RelationProposal.model_validate({"relation": kind, "records": ids})
    related = relate(proposal, records, shown_values(records))
    assert isinstance(related, Related)
    return related.sentence


# Every form that is accepted ------------------------------------------------------------------

MODEL_FORMS = [
    "Mean accuracy was 0.97 [R0001] for {a} and 0.92 [R0002] for {b}.",
    "The accuracies reached were 0.97 [R0001] by {a} and 0.92 [R0002] by {b}.",
    "The accuracies were 0.97 [R0001] ({a}) and 0.92 [R0002] ({b}).",
    "We compared {a} (0.97 [R0001]) with {b} (0.92 [R0002]).",
    "We compared {a} (accuracy 0.97 [R0001]) with {b} (accuracy 0.92 [R0002]).",
    "{a}: 0.97 [R0001]; {b}: 0.92 [R0002].",
    "{a} reached 0.97 [R0001] and {b} reached 0.92 [R0002].",
    "{a} reached 0.97 [R0001] and {b} 0.92 [R0002].",
    "{a} had a mean accuracy of 0.97 [R0001], while {b} had a mean accuracy of 0.92 [R0002].",
    "Unlike {b}, {a} achieved 0.97 [R0001].",
    "The accuracy of {a} was 0.97 [R0001], and the accuracy of {b} was 0.92 [R0002].",
    "The mean for {a} was 0.97 [R0001], and the mean for {b} was 0.92 [R0002].",
    "{a} and {b} reached 0.97 [R0001] and 0.92 [R0002], respectively.",
    "Mean accuracy was 0.97 [R0001] and 0.92 [R0002] for {a} and {b}, respectively.",
    "Mean accuracy was 0.97 [R0001] for {a} and 0.92 [R0002] for {b}, with standard deviations "
    "of 0.02 [R0003] and 0.03 [R0004], respectively.",
    "The standard deviations over the outer folds were 0.02 [R0003] for {a} and 0.03 [R0004] "
    "for {b}.",
    "{a} reached 0.97 [R0001].",
    "For {a}, the mean accuracy was 0.97 [R0001]; for {b}, the mean accuracy was 0.92 [R0002].",
    "{a} reached 0.97 [R0001], with a standard deviation of 0.02 [R0003].",
    "{a} had a mean accuracy of 0.97 [R0001] \u00b1 0.02 [R0003].",
]
SIDE_FORMS = [
    "{a} won 4 folds [R0006] and {b} won 1 folds [R0008].",
    "{a} won in 4 folds [R0006].",
    "{b} won 1 folds [R0008].",
    "{a} was more accurate in 4 folds [R0006], {b} was more accurate in 1 folds [R0008], and the "
    "models tied in 0 folds [R0007].",
    "The count of folds with higher accuracy for {a} was 4 folds [R0006], the count with tied "
    "accuracy was 0 folds [R0007], and the count with higher accuracy for {b} was 1 folds [R0008].",
    "Of the folds, 4 [R0006] were won by {a} and 1 [R0008] were won by {b}.",
]
NAMES = [
    ("logistic regression", "the decision tree"),
    ("Logistic regression", "The decision tree"),
    ("logistic_regression", "decision_tree"),
    ("the logistic regression model", "the decision-tree classifier"),
]


@pytest.mark.parametrize(("form", "names"), list(product(MODEL_FORMS + SIDE_FORMS, NAMES)))
def test_an_accepted_form_passes_and_its_swap_is_never_verified(
    form: str, names: tuple[str, str]
) -> None:
    a, b = names
    right = _findings(form.format(a=a, b=b))
    assert right
    assert {r: [f.code for f in fs] for r, fs in right.items()} == {r: [] for r in right}
    swapped = _findings(form.format(a=b, b=a))
    assert swapped.keys() == right.keys()
    # A tie belongs to no side, so a swap leaves it right.
    assert [r for r, fs in swapped.items() if not fs and r != "R0007"] == []


@pytest.mark.parametrize("form", MODEL_FORMS + SIDE_FORMS)
def test_swapping_the_records_is_never_verified_either(form: str) -> None:
    pairs = {"R0001": "R0002", "R0003": "R0004", "R0006": "R0008"}
    pairs |= {b: a for a, b in pairs.items()}
    values = {r.id: r.value for r in RECORDS}
    other = [
        r.model_copy(update={"value": values[pairs[r.id]]}) if r.id in pairs else r for r in RECORDS
    ]
    text = form.format(a="logistic regression", b="the decision tree")
    for one, two in list(pairs.items())[:3]:
        text = text.replace(one, "R#").replace(two, one).replace("R#", two)
    found = _findings(text, other)
    assert [r for r, fs in found.items() if not fs and r != "R0007"] == []


def _relation_sentences() -> list[str]:
    equal, sides = list(RECORDS), list(RECORDS)
    equal[1] = equal[1].model_copy(update={"value": 0.9736})
    sides[5] = sides[5].model_copy(update={"value": 5.0})
    sides[7] = sides[7].model_copy(update={"value": 0.0})
    return [
        _compared("R0001", "R0002"),
        _compared("R0001", "R0002", records=equal),
        _compared("R0001", "R0002", "R0005", kind="difference"),
        _compared("R0006", "R0007", "R0008", kind="share", records=sides),
        _compared("R0008", "R0007", "R0006", kind="share", records=sides),
    ]


@pytest.mark.parametrize("number", range(5))
def test_a_relation_template_passes_and_its_swap_is_never_verified(number: int) -> None:
    sentence = _relation_sentences()[number]
    records = list(RECORDS)
    if number == 1:
        records[1] = records[1].model_copy(update={"value": 0.9736})
    if number > 2:
        records[5] = records[5].model_copy(update={"value": 5.0})
        records[7] = records[7].model_copy(update={"value": 0.0})
    right = _findings(sentence, records)
    assert len(right) >= 2
    assert not any(right.values())
    a, b = "logistic regression", "decision tree"
    text = sentence.replace(a, "#").replace(b, a).replace("#", b)
    assert text != sentence
    # The true sentence stands elsewhere in the project: it must not back the swap.
    found = _findings(text, records, stated=sentence)
    assert [r for r, fs in found.items() if not fs and r != "R0007"] == []


def test_a_relation_code_wrote_is_recognised_in_a_list_item_and_with_its_records() -> None:
    sentence = _compared("R0001", "R0002")
    (stated,) = stated_relations(f"# Conclusions\n\n- {sentence}\n", RECORDS).items()
    assert stated[0] == sentence
    assert (stated[1].kind.value, stated[1].records) == ("greater", ("R0001", "R0002"))
    assert stated_relations(sentence.replace("greater", "lower"), RECORDS) == {}


# What is wrong, and what code cannot decide ---------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "Mean accuracy was 0.97 [R0001] for the decision tree and 0.92 [R0002] for logistic "
        "regression.",
        "The decision tree reached 0.97 [R0001], more than logistic regression.",
        "The decision tree won 4 folds [R0006].",
        "The models tied in 4 folds [R0006].",
    ],
)
def test_a_number_given_to_the_wrong_model_contradicts_its_record(text: str) -> None:
    found = _codes(text)
    assert found
    assert all("context_mismatch" in codes for codes in found.values())


@pytest.mark.parametrize(
    "text",
    [
        "Logistic regression and the decision tree reached 0.97 [R0001] and 0.92 [R0002].",
        "The decision tree lost to logistic regression with 0.92 [R0002].",
        "The gap from the decision tree to logistic regression gave 0.97 [R0001].",
        "Logistic regression, the decision tree and 0.97 [R0001].",
        "Mean accuracy was 0.97 [R0001] for logistic regression and the decision tree.",
        "A fold count of 4 folds [R0006].",
        "Logistic regression did well in 4 folds [R0006].",
    ],
)
def test_without_a_pattern_the_model_is_not_attributed(text: str) -> None:
    found = _codes(text)
    assert found
    assert all("model_not_attributed" in codes for codes in found.values())


def test_a_difference_is_one_name_and_never_one_of_its_models() -> None:
    fine = "The mean accuracy difference (logistic regression minus the decision tree) was 0.06 "
    assert _codes(f"{fine}[R0005].") == {"R0005": []}
    turned = "The mean accuracy difference (decision tree minus logistic regression) was 0.06 "
    assert _codes(f"{turned}[R0005].")["R0005"]
    one = (
        "Accuracy was 0.97 [R0001] for logistic regression and 0.06 [R0005] for the decision tree."
    )
    assert _codes(one)["R0001"] == []
    assert _codes(one)["R0005"]


# Comparisons and negation ---------------------------------------------------------------------


def test_a_comparison_needs_a_checked_relation_in_the_same_direction() -> None:
    more = "Logistic regression reached 0.97 [R0001], more than the decision tree."
    less = "Logistic regression reached 0.97 [R0001], less than the decision tree."
    stated = _compared("R0001", "R0002")
    assert _codes(more) == {"R0001": ["comparison_not_checked"]}
    assert _codes(more, stated) == {"R0001": []}
    assert _codes(less, stated) == {"R0001": ["comparison_not_checked"]}
    low = "The decision tree reached 0.92 [R0002], lower than logistic regression."
    assert _codes(low, stated) == {"R0002": []}
    assert _codes(low.replace("lower", "higher"), stated) == {"R0002": ["comparison_not_checked"]}


@pytest.mark.parametrize(
    "text",
    [
        "Logistic regression had the highest accuracy, 0.97 [R0001].",
        "Logistic regression was better, with 0.97 [R0001].",
        "Logistic regression won with 0.97 [R0001].",
        "Logistic regression outperformed the decision tree: 0.97 [R0001].",
        "Logistic regression reached 0.97 [R0001], a higher recall than the decision tree.",
        "Logistic regression reached 0.97 [R0001], and its training time was lower than the "
        "decision tree.",
        "Logistic regression reached more than 0.97 [R0001].",
    ],
)
def test_other_comparisons_are_not_checked_even_beside_a_relation(text: str) -> None:
    found = _codes(text, _compared("R0001", "R0002"))
    assert "comparison_not_checked" in found["R0001"]


@pytest.mark.parametrize(
    "text",
    [
        "Logistic regression did not reach 0.97 [R0001].",
        "Logistic regression didn't reach 0.97 [R0001].",
        "Logistic regression reached no more than 0.97 [R0001].",
        "Logistic regression failed to reach 0.97 [R0001].",
        "Logistic regression never reached 0.97 [R0001].",
        "Neither model reached 0.97 [R0001].",
        "The accuracy cannot be 0.97 [R0001].",
    ],
)
def test_a_number_in_a_negated_sentence_is_not_verified(text: str) -> None:
    assert "negated_number" in _codes(text, _compared("R0001", "R0002"))["R0001"]


# Datasets, splits, and means against spreads ---------------------------------------------------

PLACES = [
    _record("R0011", 0.91, dataset="alpha_table", split="test"),
    _record("R0012", 0.83, dataset="beta_table", split="test"),
    _record("R0013", 0.99, dataset="gamma_table", split="train"),
    _record("R0014", 0.88, dataset="gamma_table", split="test"),
]
PLACE_FORMS = [
    ("Accuracy was 0.91 [R0011] on {a} and 0.83 [R0012] on {b}.", "alpha_table", "beta_table"),
    ("Accuracy was 0.91 [R0011] and 0.83 [R0012] on {a} and {b}, respectively.",
     "alpha table", "beta table"),
    ("On {a}, accuracy was 0.91 [R0011]; on {b}, accuracy was 0.83 [R0012].",
     "the alpha_table dataset", "the beta_table dataset"),
    ("On {a} it was 0.91 [R0011], and on {b} it was 0.83 [R0012].", "alpha table", "beta table"),
    ("Accuracy was 0.99 [R0013] on {a} and 0.88 [R0014] on {b}.",
     "the training data", "the test split"),
    ("On {a}, accuracy was 0.99 [R0013]; on {b}, accuracy was 0.88 [R0014].",
     "the training set", "the held-out set"),
]  # fmt: skip


@pytest.mark.parametrize(("form", "a", "b"), PLACE_FORMS)
def test_a_place_form_passes_and_its_swap_is_never_verified(form: str, a: str, b: str) -> None:
    right = _findings(form.format(a=a, b=b), PLACES)
    assert len(right) == 2
    assert not any(right.values()), right
    assert all(_findings(form.format(a=b, b=a), PLACES).values())


def test_two_places_without_a_pattern_are_not_attributed() -> None:
    data = _findings("Alpha_table and beta_table gave 0.91 [R0011] and 0.83 [R0012].", PLACES)
    assert {f.code for fs in data.values() for f in fs} == {"dataset_not_attributed"}
    split = _findings("The training set and the test set gave 0.99 [R0013].", PLACES)
    assert [f.code for f in split["R0013"]] == ["split_not_attributed"]


MEASURE_FORMS = [
    "The {m} accuracy was 0.97 [R0001], with a {s} of 0.02 [R0003].",
    "The {m} was 0.97 [R0001] and the {s} was 0.02 [R0003].",
    "The {m} and {s} were 0.97 [R0001] and 0.02 [R0003], respectively.",
    "Logistic regression had a {m} accuracy of 0.97 [R0001] and a {s} of 0.02 [R0003].",
]


@pytest.mark.parametrize(
    ("form", "spread"), list(product(MEASURE_FORMS, ["standard deviation", "SD", "std"]))
)
def test_a_measure_form_passes_and_its_swap_is_never_verified(form: str, spread: str) -> None:
    # One model's records: three of the forms name none, which two models do not allow.
    alone = [RECORDS[0], RECORDS[2]]
    right = _findings(form.format(m="mean", s=spread), alone)
    assert right == {"R0001": [], "R0003": []}
    assert all(_findings(form.format(m=spread, s="mean"), alone).values())
    both = _codes(form.format(m="mean", s=spread))
    assert any(both.values()) is not form.startswith("Logistic regression")


@pytest.mark.parametrize(
    ("text", "record"),
    [
        ("Logistic regression had a standard deviation of 0.97 [R0001].", "R0001"),
        ("The mean accuracy was 0.02 [R0003].", "R0003"),
        ("Logistic regression reached 0.02 [R0003].", "R0003"),
        ("The standard deviation was small, and the model scored 0.97 [R0001].", "R0001"),
    ],
)
def test_a_mean_and_a_spread_are_never_taken_for_each_other(text: str, record: str) -> None:
    assert _codes(text)[record]


def test_a_spread_after_a_plus_minus_sign_is_one() -> None:
    text = "Logistic regression reached 0.97 [R0001] \u00b1 0.02 [R0003]."
    assert _codes(text) == {"R0001": [], "R0003": []}
    turned = "Logistic regression reached 0.02 [R0003] \u00b1 0.97 [R0001]."
    assert all(_codes(turned).values())


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("Logistic regression reached 0.97 [R0001], behind the decision tree.", COMPARED),
        ("Logistic regression reached 0.97 [R0001], and the decision tree matched it.", COMPARED),
        ("Logistic regression hardly reached 0.97 [R0001].", "negated_number"),
        ("It is false that logistic regression reached 0.97 [R0001].", "negated_number"),
    ],
)
def test_a_comparison_or_negation_in_other_words_is_not_verified(text: str, code: str) -> None:
    assert code in _codes(text)["R0001"]


def test_matched_folds_are_no_comparison() -> None:
    text = "On matched outer folds, logistic regression reached 0.97 [R0001]."
    assert _codes(text)["R0001"] == []


# Every number needs its own model (maintainer, 2026-12-30) -------------------------------------

SHORT = [("regression", "tree"), ("the regression", "the tree"), ("Regression", "Tree")]
"""The part of each name that fits one model only."""


@pytest.mark.parametrize(("form", "names"), list(product(MODEL_FORMS + SIDE_FORMS, SHORT)))
def test_a_short_name_that_fits_one_model_passes_and_its_swap_never(
    form: str, names: tuple[str, str]
) -> None:
    a, b = names
    right = _codes(form.format(a=a, b=b))
    assert right == {r: [] for r in right}
    swapped = _codes(form.format(a=b, b=a))
    assert [r for r, codes in swapped.items() if not codes and r != "R0007"] == []


@pytest.mark.parametrize("form", MODEL_FORMS + SIDE_FORMS)
@pytest.mark.parametrize("full", NAMES[:1])
def test_the_other_models_short_name_in_place_of_the_right_one_is_never_verified(
    form: str, full: tuple[str, str]
) -> None:
    a, b = full
    # Only one of the two names is replaced: the numbers of that one are wrong.
    first = _codes(form.format(a="the tree", b=b))
    assert [r for r in ("R0001", "R0003", "R0006") if r in first and not first[r]] == []
    second = _codes(form.format(a=a, b="regression"))
    assert [r for r in ("R0002", "R0004", "R0008") if r in second and not second[r]] == []


@pytest.mark.parametrize("nobody", ["it", "the model", "the former", "the baseline"])
@pytest.mark.parametrize("form", MODEL_FORMS + SIDE_FORMS)
def test_without_a_known_name_no_number_is_verified(form: str, nobody: str) -> None:
    neither = _codes(form.format(a=nobody, b=nobody))
    assert [r for r, codes in neither.items() if not codes and r != "R0007"] == []
    one = _codes(form.format(a=nobody, b="the decision tree"))
    assert [r for r in ("R0001", "R0003", "R0006") if r in one and not one[r]] == []


@pytest.mark.parametrize(
    "text",
    [
        "The tree reached a mean accuracy of 0.97 [R0001].",
        "Tree accuracy fell from 0.97 [R0001] to 0.92 [R0002].",
        "Accuracy fell from 0.97 [R0001] to 0.92 [R0002].",
        "Accuracy rose to 0.97 [R0001].",
        "Regression accuracy crept from 0.92 [R0002] up to 0.97 [R0001].",
        "The mean accuracy was 0.97 [R0001].",
        "Logistic regression was tuned, and accuracy settled at 0.97 [R0001].",
    ],
)
def test_a_number_no_pattern_ties_is_not_verified_whatever_the_words(text: str) -> None:
    assert _codes(text)["R0001"]


@pytest.mark.parametrize(
    "text",
    [
        "Accuracy was 0.92 [R0002] for the tree ensemble.",
        "Accuracy was 0.92 [R0002] for the regression tree.",
        "The boosted tree reached 0.92 [R0002].",
        "Tree depth was 0.92 [R0002].",
    ],
)
def test_a_short_name_inside_another_name_is_not_one(text: str) -> None:
    assert _codes(text)["R0002"] == ["model_not_attributed"]


def test_a_short_name_that_fits_two_models_is_none() -> None:
    records = [*RECORDS, _record("R0021", 0.95, model="regression_tree")]
    for name, record in (("tree", "0.92 [R0002]"), ("regression", "0.97 [R0001]")):
        (codes,) = [
            [f.code for f in fs]
            for fs in _findings(f"The {name} reached {record}.", records).values()
        ]
        assert codes == ["model_not_attributed"]


def test_a_table_row_gives_its_numbers_to_the_one_model_it_names() -> None:
    table = "| Model | Accuracy |\n| --- | --- |\n| {} | 0.97 [R0001] |\n"
    assert _codes(table.format("Logistic regression")) == {"R0001": []}
    assert _codes(table.format("Decision tree"))["R0001"]
    assert _codes(table.format("Tree"))["R0001"]
    assert _codes(table.format("Ours"))["R0001"] == ["model_not_attributed"]


def test_with_one_model_in_scope_a_sentence_need_not_name_it() -> None:
    alone = [RECORDS[0], RECORDS[2]]
    text = "Accuracy crept up to 0.97 [R0001]."
    assert _findings(text, alone) == {"R0001": []}
    # The records of a replaced execution are not in scope.
    old = _record("R0031", 0.5, model="old_model").model_copy(update={"run_id": "r000"})
    check = check_numbers(text, "results.md", [*alone, old], scope=alone)
    assert check.findings == ()
    assert check_numbers(text, "results.md", [*alone, old]).findings != ()


def test_a_number_of_no_model_may_not_be_given_to_one() -> None:
    records = [*RECORDS, _record("R0041", 569.0, "n_samples", None, unit="samples")]
    fine = _findings("The table holds 569 samples [R0041].", records)
    assert fine == {"R0041": []}
    given = _findings("Logistic regression had 569 samples [R0041].", records)
    assert [f.code for f in given["R0041"]] == ["model_not_attributed"]
