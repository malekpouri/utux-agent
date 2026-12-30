"""M2-11: S4, scope and conditions (RFC-001 S4), on scripted answers.

A model fills the slot template for the claim and for each passage labelled
`entails` or `partial`; a deterministic comparator raises the seven flags
with their severities. Numbers are compared by code, including relative
against absolute change. All texts are synthetic; no test calls a real model.
"""

import json
from collections.abc import Sequence

import pytest

from utux.errors import ScopeAssessmentError
from utux.interfaces.model_provider import MessageRole, ModelRequest, ModelResponse
from utux.providers.scripted import ScriptedModelProvider, ScriptedReply
from utux.schemas.claim_ledger import AgreementLabel, ScopeFlag, Severity
from utux.verification.scope import (
    SCOPE_PROMPT,
    Number,
    Slots,
    assess_scope,
    compare_slots,
    load_scope_prompt,
    numbers_match,
)
from utux.verification.semantic import PairLabel

MODEL = "synthetic/scope"


def _slots(**change: object) -> Slots:
    base: dict[str, object] = {
        "population": ["dataset x"],
        "method": "method a",
        "comparator": "method b",
        "outcome": ["accuracy"],
        "direction": "increase",
        "magnitude": [],
        "conditions": [],
        "certainty": "established",
        "study_type": "experimental",
        "causal": False,
    }
    return Slots.model_validate({**base, **change})


def _flags(claim: Slots, evidence: Slots, **relations: str) -> set[ScopeFlag]:
    return {entry.flag for entry in compare_slots(claim, evidence, relations)}


# The comparator, flag by flag ----------------------------------------------------------------


def test_identical_slots_raise_no_flag() -> None:
    assert compare_slots(_slots(), _slots()) == ()


def test_direction_mismatch_only_for_opposite_directions() -> None:
    assert _flags(_slots(direction="increase"), _slots(direction="decrease")) == {
        ScopeFlag.DIRECTION_MISMATCH
    }
    assert _flags(_slots(direction="increase"), _slots(direction="none")) == set()
    assert _flags(_slots(direction="no_difference"), _slots(direction="increase")) == set()


def test_causal_overreach_only_on_observational_evidence() -> None:
    # RFC-002, Pending for v0.1: controlled experiments support causal language.
    assert _flags(_slots(causal=True), _slots(study_type="observational")) == {
        ScopeFlag.CAUSAL_OVERREACH
    }
    assert _flags(_slots(causal=True), _slots(study_type="experimental")) == set()
    assert _flags(_slots(causal=False), _slots(study_type="observational")) == set()


def test_overgeneralisation_only_when_the_model_relates_the_claim_as_broader() -> None:
    evidence = _slots(population=["dataset x", "mice"], conditions=["at low dose"])
    claim = _slots(population=["dataset x"], conditions=[])
    relations = {"population": "claim_broader", "conditions": "claim_broader"}
    (entry,) = compare_slots(claim, evidence, relations)
    assert (entry.flag, entry.severity) == (ScopeFlag.OVERGENERALISATION, Severity.MAJOR)
    assert entry.claim_slot == "dataset x"
    assert entry.evidence_slot == "dataset x; mice; at low dose"
    # With the condition kept, only the model's population relation decides.
    kept = _slots(population=["dataset x"], conditions=["at low dose"])
    for relation in ("claim_narrower", "different", "same"):
        assert _flags(kept, evidence, population=relation) == set()
    # Phrases equal without case or extra spaces need no relation.
    assert _flags(_slots(population=["Dataset  X"]), _slots()) == set()


def test_a_reworded_shared_restriction_raises_no_flag() -> None:
    # Maintainer, PR #74 review: "same" means only the wording differs.
    claim = _slots(population=["adult mice"])
    evidence = _slots(population=["mice, adults"])
    assert _flags(claim, evidence, population="same") == set()


def test_a_slot_that_differs_needs_a_relation() -> None:
    with pytest.raises(ValueError, match="population"):
        compare_slots(_slots(population=["adult mice"]), _slots(population=["mice, adults"]))


def test_a_relation_for_a_slot_that_does_not_differ_is_ignored() -> None:
    assert _flags(_slots(), _slots(), population="claim_broader") == set()


def test_metric_mismatch_only_when_the_model_relates_the_outcome_as_different() -> None:
    claim, evidence = _slots(outcome=["f1 score"]), _slots(outcome=["accuracy"])
    assert _flags(claim, evidence, outcome="different") == {ScopeFlag.METRIC_MISMATCH}
    assert _flags(_slots(outcome=["f1"]), _slots(outcome=["f1 score"]), outcome="same") == set()
    narrower = _slots(outcome=["accuracy"]), _slots(outcome=["accuracy", "f1 score"])
    assert _flags(*narrower, outcome="claim_narrower") == set()


def test_certainty_escalation_when_hedged_evidence_is_stated_as_fact() -> None:
    assert _flags(_slots(certainty="established"), _slots(certainty="hedged")) == {
        ScopeFlag.CERTAINTY_ESCALATION
    }
    assert _flags(_slots(certainty="hedged"), _slots(certainty="established")) == set()


def test_missing_comparator_when_the_claim_drops_the_baseline() -> None:
    assert _flags(_slots(comparator=None), _slots(comparator="method b")) == {
        ScopeFlag.MISSING_COMPARATOR
    }
    assert _flags(_slots(comparator="method b"), _slots(comparator=None)) == set()


def test_each_flag_has_its_rfc_severity() -> None:
    claim = _slots(
        direction="decrease",
        causal=True,
        population=[],
        outcome=["recall"],
        comparator=None,
        magnitude=[{"value": 91.0, "unit": "%", "kind": "absolute"}],
    )
    evidence = _slots(
        study_type="observational",
        certainty="hedged",
        magnitude=[{"value": 81.0, "unit": "%", "kind": "absolute"}],
    )
    relations = {"population": "claim_broader", "outcome": "different"}
    entries = {e.flag: e.severity for e in compare_slots(claim, evidence, relations)}
    assert entries == {
        ScopeFlag.DIRECTION_MISMATCH: Severity.CRITICAL,
        ScopeFlag.CAUSAL_OVERREACH: Severity.CRITICAL,
        ScopeFlag.MAGNITUDE_MISMATCH: Severity.CRITICAL,
        ScopeFlag.OVERGENERALISATION: Severity.MAJOR,
        ScopeFlag.METRIC_MISMATCH: Severity.MAJOR,
        ScopeFlag.CERTAINTY_ESCALATION: Severity.MINOR,
        ScopeFlag.MISSING_COMPARATOR: Severity.MINOR,
    }


# Numbers, compared by code ----------------------------------------------------------------------


def _n(
    value: float, unit: str | None = "%", kind: str = "absolute", shown: str | None = None
) -> Number:
    return Number.model_validate({"value": value, "unit": unit, "kind": kind, "shown": shown})


@pytest.mark.parametrize(
    ("claim", "evidence", "match"),
    [
        (_n(81.0, shown="81"), _n(81.04), True),  # equal at the claim's shown precision
        (_n(81.0, shown="81.0"), _n(81.04), True),
        (_n(81.0, shown="81.0"), _n(81.06), False),
        (_n(80.0, shown="80"), _n(81.0), False),
        (_n(81.0, unit="percent"), _n(81.0, unit="%"), True),  # one unit, two spellings
        (_n(81.0, unit="ms"), _n(81.0, unit="%"), False),
    ],
)
def test_numbers_match_after_rounding_to_the_shown_precision(
    claim: Number, evidence: Number, match: bool
) -> None:
    assert numbers_match(claim, evidence) is match


def test_magnitude_mismatch_for_a_number_the_evidence_does_not_have() -> None:
    claim = _slots(magnitude=[{"value": 91.0, "unit": "%", "kind": "absolute", "shown": "91"}])
    evidence = _slots(magnitude=[{"value": 81.0, "unit": "%", "kind": "absolute"}])
    (entry,) = compare_slots(claim, evidence)
    assert entry.flag is ScopeFlag.MAGNITUDE_MISMATCH
    assert entry.claim_slot == "91 %"
    assert entry.evidence_slot == "81 %"


def test_magnitude_mismatch_for_relative_against_absolute_change() -> None:
    # A 20 percent relative reduction stated as 20 percentage points.
    claim = _slots(magnitude=[{"value": 20.0, "unit": "%", "kind": "points"}])
    evidence = _slots(magnitude=[{"value": 20.0, "unit": "%", "kind": "relative"}])
    assert _flags(claim, evidence) == {ScopeFlag.MAGNITUDE_MISMATCH}


def test_no_magnitude_flag_without_numbers_on_both_sides() -> None:
    claim = _slots(magnitude=[{"value": 91.0, "unit": "%", "kind": "absolute"}])
    assert _flags(claim, _slots()) == set()
    assert _flags(_slots(), claim) == set()


# The model step ---------------------------------------------------------------------------------


CLAIM = "Synthetic method A improves accuracy to 81.0 percent on dataset X."
PASSAGE_TEXT = "Method A may improve accuracy to 81.0 percent over method B on dataset X in mice."
TEXTS = {("doi:10.0000/synthetic-a", "p-0000000a-0"): PASSAGE_TEXT}


def _pair(label: AgreementLabel, passage_id: str = "p-0000000a-0") -> PairLabel:
    return PairLabel(
        source_id="doi:10.0000/synthetic-a",
        passage_id=passage_id,
        label=label,
        sentence=PASSAGE_TEXT,
        sentence_offsets=(0, len(PASSAGE_TEXT)),
        rationale="Synthetic.",
    )


class _Caller:
    def __init__(self, answers: Sequence[object]) -> None:
        self.provider = ScriptedModelProvider(
            [ScriptedReply(content=a if isinstance(a, str) else json.dumps(a)) for a in answers]
        )
        self.calls: list[dict[str, object]] = []

    def call(self, request: ModelRequest, **options: object) -> ModelResponse:
        self.calls.append({"request": request, **options})
        return self.provider.complete(request)


def _template(**change: object) -> dict[str, object]:
    return {**_slots().model_dump(mode="json"), **change}


NUMBER = {"value": 81.0, "unit": "%", "kind": "absolute", "shown": "81.0"}
GOOD = {
    "claim": _template(comparator=None, magnitude=[NUMBER]),
    "evidence": [
        {
            "pair": "1",
            **_template(population=["dataset x", "mice"], certainty="hedged", magnitude=[NUMBER]),
            "relations": {"population": "claim_broader"},
        }
    ],
}


def test_flags_are_raised_per_pair_from_the_two_templates() -> None:
    result = assess_scope(
        CLAIM, TEXTS, [_pair(AgreementLabel.ENTAILS)], _Caller([GOOD]), model=MODEL
    )
    (pair,) = result.pairs
    assert pair.passage_id == "p-0000000a-0"
    assert {e.flag for e in pair.flags} == {
        ScopeFlag.OVERGENERALISATION,
        ScopeFlag.CERTAINTY_ESCALATION,
        ScopeFlag.MISSING_COMPARATOR,
    }


def test_only_entailing_and_partial_pairs_are_sent() -> None:
    caller = _Caller([GOOD])
    pairs = [
        _pair(AgreementLabel.NEUTRAL, "p-0000000b-0"),
        _pair(AgreementLabel.ENTAILS),
        _pair(AgreementLabel.CONTRADICTS, "p-0000000c-0"),
    ]
    texts = {(p.source_id, p.passage_id): PASSAGE_TEXT for p in pairs}
    result = assess_scope(CLAIM, texts, pairs, caller, model=MODEL)
    assert [p.passage_id for p in result.pairs] == ["p-0000000a-0"]
    user = caller.calls[0]["request"].messages[1].content  # type: ignore[attr-defined]
    assert user.count("<passage") == 1


def test_no_entailing_or_partial_pair_needs_no_call() -> None:
    caller = _Caller([])
    result = assess_scope(
        CLAIM,
        {("doi:10.0000/synthetic-a", "p"): PASSAGE_TEXT},
        [_pair(AgreementLabel.NEUTRAL, "p")],
        caller,
        model=MODEL,
    )
    assert (result.pairs, caller.calls) == ((), [])


def test_the_request_uses_the_versioned_prompt_and_delimits_the_texts() -> None:
    caller = _Caller([GOOD])
    assess_scope(
        CLAIM,
        TEXTS,
        [_pair(AgreementLabel.PARTIAL)],
        caller,
        model=MODEL,
    )
    (call,) = caller.calls
    request = call["request"]
    assert isinstance(request, ModelRequest)
    assert (request.model, request.temperature) == (MODEL, 0.0)
    system, user = request.messages
    assert system.role is MessageRole.SYSTEM
    assert system.content == load_scope_prompt().text
    assert call["prompt_version"] == SCOPE_PROMPT == "scope-slots@3"
    assert f"<claim>\n{CLAIM}\n</claim>" in user.content
    assert f'<passage pair="1">\n{PASSAGE_TEXT}\n</passage>' in user.content


@pytest.mark.parametrize(
    ("bad", "problem"),
    [
        ("not json", "not a JSON object"),
        ({"claim": GOOD["claim"], "evidence": []}, "pair 1 has no template"),
        (
            {"claim": _template(magnitude=[{**NUMBER, "value": 91.0, "shown": "91.0"}]),
             "evidence": GOOD["evidence"]},
            "91.0 is not in the claim",
        ),
        (
            {"claim": GOOD["claim"],
             "evidence": [{**GOOD["evidence"][0], "magnitude": [{**NUMBER, "value": 7.0}]}]},
            "7.0 is not in passage 1",
        ),
        ({"claim": _template(direction="up"), "evidence": GOOD["evidence"]}, "direction"),
    ],
)  # fmt: skip
def test_an_answer_that_fails_a_check_is_asked_once_more(bad: object, problem: str) -> None:
    caller = _Caller([bad, GOOD])
    assess_scope(
        CLAIM,
        TEXTS,
        [_pair(AgreementLabel.ENTAILS)],
        caller,
        model=MODEL,
    )
    second = caller.calls[1]
    assert second["retry_reason"] == "invalid_structured_output"
    assert problem in second["request"].messages[-1].content  # type: ignore[attr-defined]


def test_a_second_failing_answer_is_an_error() -> None:
    caller = _Caller(["not json", "still not json"])
    with pytest.raises(ScopeAssessmentError):
        assess_scope(CLAIM, TEXTS, [_pair(AgreementLabel.ENTAILS)], caller, model=MODEL)


@pytest.mark.parametrize(
    ("relations", "problem"),
    [
        ({}, "pair 1: population differs and has no relation"),
        ({"population": "wider"}, "relations"),
    ],
)
def test_a_missing_or_unknown_relation_is_asked_once_more(
    relations: dict[str, str], problem: str
) -> None:
    bad = {"claim": GOOD["claim"], "evidence": [{**GOOD["evidence"][0], "relations": relations}]}
    caller = _Caller([bad, GOOD])
    assess_scope(CLAIM, TEXTS, [_pair(AgreementLabel.ENTAILS)], caller, model=MODEL)
    assert problem in caller.calls[1]["request"].messages[-1].content  # type: ignore[attr-defined]


def test_the_relations_are_kept_with_the_pair() -> None:
    result = assess_scope(
        CLAIM, TEXTS, [_pair(AgreementLabel.ENTAILS)], _Caller([GOOD]), model=MODEL
    )
    assert dict(result.pairs[0].relations) == {"population": "claim_broader"}


@pytest.mark.parametrize(
    ("claim", "flagged"),
    [("The study was conducted on dataset x.", False), ("Method a works on dataset x.", True)],
)
def test_the_claims_own_words_decide_whether_it_only_describes_a_study(
    claim: str, flagged: bool
) -> None:
    # M3-20: both have the same slots, with no finding in them.
    slots = {"comparator": None, "outcome": [], "direction": "none"}
    evidence = _template(**slots, population=["dataset x", "120 samples"])
    answer = {
        "claim": _template(**slots),
        "evidence": [{"pair": "1", **evidence, "relations": {"population": "claim_broader"}}],
    }
    result = assess_scope(
        claim, TEXTS, [_pair(AgreementLabel.ENTAILS)], _Caller([answer]), model=MODEL
    )
    assert bool(result.pairs[0].flags) is flagged


# After the second live test (maintainer, PR #74) --------------------------------------------


def test_a_restriction_the_claim_lacks_is_claim_broader_by_rule() -> None:
    # (a) The evidence has "mice"; the claim has none: claim_broader in code,
    # whatever the model says, and without asking it.
    claim, evidence = _slots(population=[]), _slots(population=["mice"])
    assert _flags(claim, evidence) == {ScopeFlag.OVERGENERALISATION}
    assert _flags(claim, evidence, population="same") == {ScopeFlag.OVERGENERALISATION}
    claim, evidence = _slots(conditions=[]), _slots(conditions=["at low dose"])
    assert _flags(claim, evidence, conditions="claim_narrower") == {ScopeFlag.OVERGENERALISATION}


def test_a_restriction_only_the_claim_has_needs_no_relation_and_raises_nothing() -> None:
    assert _flags(_slots(population=["adult mice"]), _slots(population=[])) == set()


def test_an_outcome_the_claim_does_not_name_needs_no_relation() -> None:
    assert _flags(_slots(outcome=[]), _slots(outcome=["blood pressure"])) == set()


def test_relations_never_change_the_fixed_comparisons() -> None:
    # (b) Certainty, direction, study type and numbers are compared by fixed
    # rules; relations for them, or any other, change nothing.
    claim = _slots(certainty="established", causal=True, direction="increase")
    evidence = _slots(certainty="hedged", study_type="observational", direction="decrease")
    expected = {
        ScopeFlag.CERTAINTY_ESCALATION,
        ScopeFlag.CAUSAL_OVERREACH,
        ScopeFlag.DIRECTION_MISMATCH,
    }
    assert _flags(claim, evidence) == expected
    relations = {
        "certainty": "same", "study_type": "same", "direction": "same", "magnitude": "same",
    }  # fmt: skip
    assert _flags(claim, evidence, **relations) == expected


LIVE_CASE_ONE = {
    # The shape of the first live failure: the claim drops "in mice" and "may".
    "claim": _template(population=[], comparator="placebo", certainty="established"),
    "evidence": [
        {
            "pair": "1",
            **_template(population=["mice"], comparator="placebo", certainty="hedged"),
            "relations": {"population": "same"},
        }
    ],
}


def test_the_first_live_case_raises_overgeneralisation_and_certainty_escalation() -> None:
    result = assess_scope(
        CLAIM, TEXTS, [_pair(AgreementLabel.ENTAILS)], _Caller([LIVE_CASE_ONE]), model=MODEL
    )
    assert {e.flag for e in result.pairs[0].flags} == {
        ScopeFlag.OVERGENERALISATION,
        ScopeFlag.CERTAINTY_ESCALATION,
    }


def test_a_relation_for_a_slot_that_takes_none_is_ignored_and_counted() -> None:
    # (c) The second live failure: "magnitude takes no relation", twice.
    answer = {
        "claim": GOOD["claim"],
        "evidence": [
            {
                **GOOD["evidence"][0],
                "relations": {"population": "claim_broader", "magnitude": "same"},
            }
        ],
    }
    caller = _Caller([answer])
    result = assess_scope(CLAIM, TEXTS, [_pair(AgreementLabel.ENTAILS)], caller, model=MODEL)
    assert len(caller.calls) == 1
    (pair,) = result.pairs
    assert pair.ignored_relations == ("magnitude",)
    assert dict(pair.relations) == {"population": "claim_broader"}


# scope-slots@2 and the normalisation of empty slots (dev traces of ev-0001, 2026-12-20) -------


def test_scope_slots_2_states_the_forms_the_check_needs() -> None:
    """The pilot's S4 answers wrote null for empty lists and direction, and "none" for certainty."""
    text = " ".join(load_scope_prompt().text.split())
    assert "never null" in text
    assert "[]" in text
    assert 'direction is "none"' in text
    assert 'certainty is only "hedged" or "established"' in text
    assert "a single phrase or null" in text
    assert 'use "same" when they mean the same' in text
    assert "Only these three keys" in text


def test_the_first_prompt_version_is_kept_unchanged() -> None:
    """Earlier runs name scope-slots@1; its file stays as it was."""
    from importlib.resources import files

    old = files("utux.verification").joinpath("prompts/scope-slots@1.md").read_text("utf-8")
    old = " ".join(old.split())
    assert "Fill the same template for the claim and for every passage" in old
    assert "never null" not in old


def test_null_list_slots_and_direction_are_read_as_empty_and_counted() -> None:
    """Form only: null in a list slot is [], a null direction is "none"; each is counted."""
    claim = _template(magnitude=None, conditions=None, comparator=None, direction=None)
    evidence = {
        "pair": "1",
        **_template(population=None, certainty="hedged", magnitude=None, direction=None),
    }
    caller = _Caller([{"claim": claim, "evidence": [evidence]}])
    result = assess_scope(CLAIM, TEXTS, [_pair(AgreementLabel.ENTAILS)], caller, model=MODEL)
    (scoped,) = result.pairs
    assert scoped.claim_slots.magnitude == []
    assert scoped.claim_slots.conditions == []
    assert scoped.claim_slots.direction.value == "none"
    assert scoped.evidence_slots.population == []
    assert scoped.evidence_slots.direction.value == "none"
    assert result.normalised == {"conditions": 1, "direction": 2, "magnitude": 2, "population": 1}
    assert len(caller.calls) == 1


def test_a_clean_answer_normalises_nothing() -> None:
    result = assess_scope(
        CLAIM, TEXTS, [_pair(AgreementLabel.ENTAILS)], _Caller([GOOD]), model=MODEL
    )
    assert result.normalised == {}


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"certainty": "none"}, "certainty"),
        ({"comparator": ["method b"]}, "comparator"),
        ({"outcome": "accuracy"}, "outcome"),
    ],
)
def test_other_forms_are_still_refused(change: dict[str, object], problem: str) -> None:
    """Only null is normalised: a wrong value or type is still a problem for the re-ask."""
    bad = {"claim": _template(**change), "evidence": GOOD["evidence"]}
    caller = _Caller([bad, GOOD])
    assess_scope(CLAIM, TEXTS, [_pair(AgreementLabel.ENTAILS)], caller, model=MODEL)
    assert problem in caller.calls[1]["request"].messages[-1].content  # type: ignore[attr-defined]


def test_the_trace_step_keeps_the_normalisation_counts() -> None:
    from utux.verification.support import _json

    claim = _template(magnitude=None)
    caller = _Caller([{"claim": claim, "evidence": GOOD["evidence"]}])
    result = assess_scope(CLAIM, TEXTS, [_pair(AgreementLabel.ENTAILS)], caller, model=MODEL)
    step = _json(result)
    assert isinstance(step, dict)
    assert step["normalised"] == {"magnitude": 1}


# The sign of a number, and scope-slots@3 (dev traces of ev-0003, 2026-12-26) ----------------

SIGNED_CLAIM = "Synthetic method A changes the score by -0.36 on dataset X."


def _signed(value: float, shown: str, passage: str, claim: str = SIGNED_CLAIM) -> list[object]:
    number = {"value": value, "unit": None, "kind": "absolute", "shown": shown}
    answer = {
        "claim": _template(comparator=None, magnitude=[number] if shown in claim else []),
        "evidence": [{"pair": "1", **_template(comparator=None, magnitude=[number])}],
    }
    texts = {("doi:10.0000/synthetic-a", "p-0000000a-0"): passage}
    plain = {
        "claim": _template(comparator=None),
        "evidence": [{"pair": "1", **_template(comparator=None)}],
    }
    caller = _Caller([answer, plain])
    assess_scope(claim, texts, [_pair(AgreementLabel.ENTAILS)], caller, model=MODEL)
    return caller.calls


@pytest.mark.parametrize(
    "passage",
    [
        "Method A changes the score by -0.36 on dataset X.",
        "Method A changes the score by \u22120.36 on dataset X.",
        "Method A | -0.36 | 74.0",
        "Method A (-0.36) on dataset X.",
    ],
)
def test_a_negative_number_the_text_writes_with_its_sign_passes_the_check(passage: str) -> None:
    """The check read no sign, so -0.36 failed even where the text shows it (bug)."""
    assert len(_signed(-0.36, "-0.36", passage)) == 1


def test_a_number_written_with_a_sign_still_passes_without_it() -> None:
    """A decrease may be given as its size with the direction; that still passes."""
    calls = _signed(0.36, "0.36", "Method A lowers the score by -0.36 on dataset X.")
    assert len(calls) == 1


@pytest.mark.parametrize(
    "passage",
    [
        "Method A changes the score by 0.36 on dataset X.",
        "Method A scores 10-0.36 on dataset X.",
        "Method A scores x-0.36 on dataset X.",
    ],
)
def test_a_negative_number_the_text_writes_without_a_minus_sign_is_refused(passage: str) -> None:
    """A hyphen between a word or number and digits is not a minus sign."""
    calls = _signed(-0.36, "-0.36", passage, claim="Synthetic method A changes the score.")
    assert len(calls) == 2
    assert "-0.36 is not in passage 1" in calls[1]["request"].messages[-1].content  # type: ignore[attr-defined]


def test_scope_slots_3_compares_whole_lists_and_keeps_claim_numbers_to_the_claim() -> None:
    """Most missing relations were on lists sharing a phrase; 3 claim numbers were not in it."""
    text = " ".join(load_scope_prompt().text.split())
    assert "Compare the whole lists" in text
    assert "a phrase on one side only" in text
    assert "only numbers written in the claim itself" in text
    assert "never a number from a passage" in text
    assert "a minus sign only when the text writes one" in text


def test_the_second_prompt_version_is_kept_unchanged() -> None:
    """Earlier runs name scope-slots@2; its file stays as it was."""
    from importlib.resources import files

    old = files("utux.verification").joinpath("prompts/scope-slots@2.md").read_text("utf-8")
    old = " ".join(old.split())
    assert 'use "same" when they mean the same' in old
    assert "Compare the whole lists" not in old
