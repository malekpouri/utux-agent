"""M3-20: a claim that only leaves out a detail of how a study was done (RFC-001 S4).

Dropping a restriction is `claim_broader`, except in a description of a study
that states no finding. All sentences and slots are synthetic.
"""

import pytest

from utux.schemas.claim_ledger import ScopeFlag
from utux.verification.scope import Slots, compare_slots

DATASET = "synthetic dataset x"
DESCRIPTION = "The study used nested cross-validation."


def _slots(**change: object) -> Slots:
    base: dict[str, object] = {
        "population": [],
        "method": None,
        "comparator": None,
        "outcome": [],
        "direction": "none",
        "magnitude": [],
        "conditions": [],
        "certainty": "established",
        "study_type": "other",
        "causal": False,
    }
    return Slots.model_validate({**base, **change})


def _number(value: float, unit: str | None) -> dict[str, object]:
    return {"value": value, "unit": unit, "kind": "absolute", "shown": f"{value:g}"}


def _broader(text: str, claim: Slots, evidence: Slots, **relations: str) -> bool:
    flags = compare_slots(claim, evidence, relations, claim_text=text)
    return ScopeFlag.OVERGENERALISATION in {f.flag for f in flags}


EVIDENCE = _slots(population=[DATASET, "120 samples"], conditions=["five outer folds"])


@pytest.mark.parametrize(
    ("text", "claim", "relations"),
    [
        (DESCRIPTION, _slots(), {}),
        ("A comparison of six models included a decision tree.", _slots(), {}),
        (
            "The study was conducted on dataset x.",
            _slots(population=[DATASET]),
            {"population": "claim_broader"},
        ),
    ],
)
def test_a_study_description_may_leave_out_a_detail(
    text: str, claim: Slots, relations: dict[str, str]
) -> None:
    assert not _broader(text, claim, EVIDENCE, **relations)


@pytest.mark.parametrize(
    ("text", "outcome", "unit"),
    [
        ("The study described 30 nuclear features.", "number of nuclear features", "features"),
        ("The trial enrolled 30 patients.", "the number of patients", "patients"),
        ("The study compared 30 classifiers.", "number of classifiers", None),
    ],
)
def test_a_count_that_describes_the_study_is_no_finding(
    text: str, outcome: str, unit: str | None
) -> None:
    claim = _slots(outcome=[outcome], magnitude=[_number(30, unit)])
    assert not _broader(text, claim, EVIDENCE)


@pytest.mark.parametrize(
    "change",
    [
        {"outcome": ["accuracy"]},
        {"direction": "increase"},
        {"direction": "no_difference"},
        {"comparator": "method b"},
        {"causal": True},
        {"magnitude": [_number(0.97, None)]},
        {"outcome": ["accuracy"], "magnitude": [_number(97, "%")]},
        {"outcome": ["number of samples"], "magnitude": [_number(12.5, "samples")]},
        {"outcome": ["number of samples"], "magnitude": [_number(12, "%")]},
        {"outcome": ["number of misclassified samples"], "magnitude": [_number(12, "samples")]},
        {"outcome": ["number of samples", "accuracy"], "magnitude": [_number(12, "samples")]},
        {"outcome": ["number of samples"], "direction": "increase"},
        {"outcome": ["number of samples"], "comparator": "method b"},
        {"outcome": ["number of samples"], "causal": True},
    ],
)
def test_a_finding_that_drops_a_restriction_keeps_the_flag(change: dict[str, object]) -> None:
    # Whatever the sentence looks like, a slot that states a finding is enough.
    assert _broader(DESCRIPTION, _slots(**change), EVIDENCE)
    partly = _slots(**{**change, "population": [DATASET]})
    assert _broader(DESCRIPTION, partly, EVIDENCE, population="claim_broader")


@pytest.mark.parametrize(
    "text",
    [
        "Logistic regression is the best classifier.",
        "Drug x treats asthma.",
        "Method a works.",
        "The tuned models generalise to new hospitals.",
        "The study used method a, which outperformed method b.",
        "The study found that method a is effective.",
        "Method a, tested in patients, is safe.",
        "The models evaluated reached 0.97.",
        "The models evaluated reached 97%.",
        "The study tested the drug and showed a benefit.",
        "Drug x is used to treat pain.",
        "Drug x is used in adults.",
        "The compared methods are equivalent.",
        "The study included all patients.",
        "The study used no control group.",
        "The study used more samples than earlier work.",
        "The six models evaluated misclassified 12 samples.",
        "",
    ],
)
def test_a_finding_whose_slots_are_empty_keeps_the_flag(text: str) -> None:
    # S4's model may leave the outcome out of its template. The claim's own
    # words must then show a description, or today's rule stays.
    assert _broader(text, _slots(), EVIDENCE)


def test_without_the_text_the_flag_stays() -> None:
    flags = compare_slots(_slots(), EVIDENCE)
    assert [f.flag for f in flags] == [ScopeFlag.OVERGENERALISATION]


def test_a_phrase_of_its_own_related_as_broader_keeps_the_flag() -> None:
    claim = _slots(population=["any tumour dataset"])
    assert _broader("The study used any data.", claim, EVIDENCE, population="claim_broader")
    text = "The study was conducted on tumour datasets."
    claim = _slots(population=["tumour datasets"])
    assert _broader(text, claim, EVIDENCE, population="claim_broader")
    # One slot only omits, the other is broader in its own words.
    claim = _slots(population=[DATASET], conditions=["cross-validation"])
    assert _broader(
        DESCRIPTION, claim, EVIDENCE, population="claim_broader", conditions="claim_broader"
    )


def test_the_other_flags_do_not_change() -> None:
    claim = _slots(magnitude=[_number(30, "folds")], outcome=["number of folds"])
    evidence = _slots(
        population=[DATASET],
        outcome=["number of folds"],
        magnitude=[_number(10, "folds")],
        certainty="hedged",
        comparator="method b",
    )
    flags = {f.flag for f in compare_slots(claim, evidence, claim_text="The study used 30 folds.")}
    assert flags == {
        ScopeFlag.MAGNITUDE_MISMATCH,
        ScopeFlag.CERTAINTY_ESCALATION,
        ScopeFlag.MISSING_COMPARATOR,
    }
