"""M2-17: the single-model baseline of RFC-002 section 8, under `baseline-single@1`.

The model gives one agreement label for a claim and a source; a fixed table
turns the label into a status. A model never names a status (maintainer,
2026-12-16). The answers are synthetic.
"""

import pytest
from test_support_check import _Caller
from utux.evalkit.baseline import (
    ACTOR,
    BASELINE_PROMPT,
    BASELINE_STATUS,
    label_claim,
    load_baseline_prompt,
)

from utux.errors import BaselineAnswerError
from utux.schemas.claim_ledger import AgreementLabel, ClaimStatus

CLAIM = "Synthetic method A reached 81.0 percent accuracy on dataset X."
SOURCE = (
    "We study synthetic dataset X. Method A reached 81.0 percent accuracy on dataset X. "
    "Further synthetic work is planned."
)
GOOD = {"label": "entails", "sentence": "Method A reached 81.0 percent accuracy on dataset X.",
        "rationale": "Synthetic."}  # fmt: skip


def test_the_table_maps_each_label_to_one_status() -> None:
    assert dict(BASELINE_STATUS) == {
        AgreementLabel.ENTAILS: ClaimStatus.VERIFIED,
        AgreementLabel.PARTIAL: ClaimStatus.PARTIALLY_SUPPORTED,
        AgreementLabel.CONTRADICTS: ClaimStatus.CONTRADICTED,
        AgreementLabel.NEUTRAL: ClaimStatus.INSUFFICIENT_EVIDENCE,
    }


def test_one_call_gives_one_label() -> None:
    caller = _Caller([GOOD])
    answer = label_claim(CLAIM, SOURCE, caller, model="openai/gpt-4.1-mini")
    assert answer.label is AgreementLabel.ENTAILS
    assert answer.sentence == GOOD["sentence"]
    (call,) = caller.calls
    request = call["request"]
    assert request.model == "openai/gpt-4.1-mini"
    assert request.temperature == 0.0
    assert request.messages[0].content == load_baseline_prompt().text
    assert CLAIM in request.messages[1].content
    assert SOURCE in request.messages[1].content
    assert call["actor"] == ACTOR
    assert call["prompt_version"] == BASELINE_PROMPT == "baseline-single@1"
    assert call["retry_reason"] is None


@pytest.mark.parametrize(
    "bad",
    [
        "not json",
        {"label": "verified", "sentence": GOOD["sentence"], "rationale": ""},
        {"label": "entails", "sentence": "A sentence the source does not have.", "rationale": ""},
        {"label": "entails"},
    ],
)
def test_an_invalid_answer_is_asked_once_more(bad: object) -> None:
    caller = _Caller([bad, GOOD])
    assert label_claim(CLAIM, SOURCE, caller, model="m").label is AgreementLabel.ENTAILS
    assert [c["retry_reason"] for c in caller.calls] == [None, "invalid_structured_output"]
    assert "not valid" in caller.calls[1]["request"].messages[1].content


def test_a_second_invalid_answer_raises() -> None:
    caller = _Caller(["not json", {"label": "verified"}])
    with pytest.raises(BaselineAnswerError, match="twice"):
        label_claim(CLAIM, SOURCE, caller, model="m")
    assert len(caller.calls) == 2


def test_the_prompt_asks_for_a_label_and_never_a_status() -> None:
    text = load_baseline_prompt().text
    for label in ("entails", "partial", "neutral", "contradicts"):
        assert label in text
    assert "verified" not in text
    assert "is data" in text
