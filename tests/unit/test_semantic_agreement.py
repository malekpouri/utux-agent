"""M2-10: S3, semantic agreement (RFC-001 S3, as amended 2026-12-01), on scripted answers.

A model labels each claim-passage pair with one of the four labels of
RFC-001 and names the sentence that justifies it; code checks that the
sentence is in the passage. The source-level label is a pure function of
the pair labels. All texts are synthetic; no test calls a real model.
"""

import itertools
import json
from collections.abc import Sequence
from pathlib import Path

import pytest
from utux.verification.semantic import (
    AGREEMENT_PROMPT,
    assess_agreement,
    load_agreement_prompt,
    source_label,
)

from utux.errors import SemanticAgreementError
from utux.interfaces.model_provider import MessageRole, ModelRequest, ModelResponse
from utux.providers.scripted import ScriptedModelProvider, ScriptedReply
from utux.schemas.claim_ledger import (
    AgreementLabel,
    CheckedText,
    ExtractionQuality,
    SourceLabel,
)
from utux.schemas.source_record import SourceRecord
from utux.sources.passages import split_passages
from utux.sources.store import StoredSource
from utux.verification.evidence import EvidenceCandidate

MODEL = "synthetic/agreement"
CLAIM = "Synthetic method A reached 81.0 percent accuracy on dataset X."
RECORDS = Path(__file__).resolve().parents[1] / "fixtures" / "source_record" / "valid"
TEXT = (
    "We compare synthetic methods. Method A reached 81.0 percent accuracy on dataset X. "
    "Method B reached 74.0 percent. On dataset Y, method A reached only 60.0 percent."
)
E, P, N, C = (
    AgreementLabel.ENTAILS,
    AgreementLabel.PARTIAL,
    AgreementLabel.NEUTRAL,
    AgreementLabel.CONTRADICTS,
)


def _source(source_id: str = "doi:10.0000/synthetic-a") -> StoredSource:
    record = SourceRecord.from_json(
        (RECORDS / "abstract_from_index.json").read_text(encoding="utf-8"), "record"
    )
    return StoredSource(record=record.model_copy(update={"source_id": source_id}), text=TEXT)


PASSAGES = split_passages(TEXT, CheckedText.ABSTRACT)


def _candidate(index: int, source_id: str = "doi:10.0000/synthetic-a") -> EvidenceCandidate:
    passage = PASSAGES[index]
    return EvidenceCandidate(
        source_id=source_id,
        passage_id=passage.passage_id,
        offsets=passage.offsets,
        quote=passage.text,
        checked_text=CheckedText.ABSTRACT,
        extraction_quality=ExtractionQuality.CLEAN,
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


def _label(pair: str, label: str, sentence: str) -> dict[str, str]:
    return {"pair": pair, "label": label, "sentence": sentence, "rationale": "Synthetic."}


# The source-level label (RFC-001 S3, amended) -----------------------------------------------------


def _expected(labels: set[AgreementLabel]) -> SourceLabel:
    if labels & {E, P} and C in labels:
        return SourceLabel.CONFLICTING
    for label in (E, P, C):
        if label in labels:
            return SourceLabel(label.value)
    return SourceLabel.NEUTRAL


@pytest.mark.parametrize(
    "labels",
    [set(c) for r in range(1, 5) for c in itertools.combinations([E, P, N, C], r)],
    ids=lambda s: "+".join(sorted(x.value for x in s)),
)
def test_the_source_label_for_every_set_of_pair_labels(labels: set[AgreementLabel]) -> None:
    assert source_label(sorted(labels)) is _expected(labels)


def test_the_source_labels_written_out() -> None:
    assert source_label([E, C]) is SourceLabel.CONFLICTING
    assert source_label([P, C]) is SourceLabel.CONFLICTING  # amended 2026-12-01
    assert source_label([E, P, N]) is SourceLabel.ENTAILS
    assert source_label([P, N]) is SourceLabel.PARTIAL
    assert source_label([C, N]) is SourceLabel.CONTRADICTS
    assert source_label([N, N]) is SourceLabel.NEUTRAL
    with pytest.raises(ValueError, match="no pair"):
        source_label([])


# Labels with their justifying sentences ----------------------------------------


def test_each_pair_gets_a_label_and_a_sentence_from_its_passage() -> None:
    answer = {
        "labels": [
            _label("1", "entails", "Method A reached 81.0 percent accuracy on dataset X."),
            _label("2", "neutral", "Method B reached 74.0 percent."),
        ]
    }
    result = assess_agreement(
        CLAIM, [_candidate(1), _candidate(2)], [_source()], _Caller([answer]), model=MODEL
    )
    first, second = result.pairs
    assert (first.passage_id, first.label) == (PASSAGES[1].passage_id, E)
    start, end = first.sentence_offsets
    assert TEXT[start:end] == first.sentence
    assert first.rationale == "Synthetic."
    assert second.label is N
    assert result.sources == {"doi:10.0000/synthetic-a": SourceLabel.ENTAILS}


def test_sources_are_labelled_separately() -> None:
    answer = {
        "labels": [
            _label("1", "entails", "Method A reached 81.0 percent accuracy"),
            _label("2", "contradicts", "method A reached only 60.0 percent"),
        ]
    }
    result = assess_agreement(
        CLAIM,
        [_candidate(1, "doi:10.0000/a"), _candidate(3, "doi:10.0000/b")],
        [_source("doi:10.0000/a"), _source("doi:10.0000/b")],
        _Caller([answer]),
        model=MODEL,
    )
    assert result.sources == {
        "doi:10.0000/a": SourceLabel.ENTAILS,
        "doi:10.0000/b": SourceLabel.CONTRADICTS,
    }


def test_two_candidates_of_one_passage_are_one_pair() -> None:
    answer = {"labels": [_label("1", "entails", "Method A reached 81.0 percent")]}
    one = _candidate(1)
    narrower = one.model_copy(update={"quote": "Method A reached", "offsets": (30, 46)})
    result = assess_agreement(CLAIM, [one, narrower], [_source()], _Caller([answer]), model=MODEL)
    assert len(result.pairs) == 1


def test_the_request_shows_each_passage_with_its_context_as_data() -> None:
    caller = _Caller([{"labels": [_label("1", "entails", "Method A reached 81.0 percent")]}])
    assess_agreement(CLAIM, [_candidate(1)], [_source()], caller, model=MODEL)
    (call,) = caller.calls
    request = call["request"]
    assert isinstance(request, ModelRequest)
    assert (request.model, request.temperature) == (MODEL, 0.0)
    system, user = request.messages
    assert system.role is MessageRole.SYSTEM
    assert system.content == load_agreement_prompt().text
    assert call["prompt_version"] == AGREEMENT_PROMPT == "semantic-agreement@1"
    assert f"<claim>\n{CLAIM}\n</claim>" in user.content
    # One passage of context on either side, marked as context.
    assert "<context_before>\nWe compare synthetic methods.\n</context_before>" in user.content
    assert f"<passage>\n{PASSAGES[1].text}\n</passage>" in user.content
    assert "<context_after>\nMethod B reached 74.0 percent.\n</context_after>" in user.content


def test_the_first_passage_has_no_context_before() -> None:
    caller = _Caller([{"labels": [_label("1", "neutral", "We compare synthetic methods.")]}])
    assess_agreement(CLAIM, [_candidate(0)], [_source()], caller, model=MODEL)
    user = caller.calls[0]["request"].messages[1].content  # type: ignore[attr-defined]
    assert "<context_before>\n(none)\n</context_before>" in user


def test_no_candidates_need_no_call() -> None:
    caller = _Caller([])
    result = assess_agreement(CLAIM, [], [_source()], caller, model=MODEL)
    assert (result.pairs, result.sources, caller.calls) == ((), {}, [])


# Answers that fail a check ----------------------------------------------------------------------


GOOD = {"labels": [_label("1", "entails", "Method A reached 81.0 percent accuracy")]}


@pytest.mark.parametrize(
    ("bad", "problem"),
    [
        ("not json", "not a JSON object"),
        ({"labels": []}, "pair 1 has no label"),
        ({"labels": [GOOD["labels"][0], GOOD["labels"][0]]}, "pair 1 is labelled twice"),
        ({"labels": [_label("7", "entails", "x")]}, "no pair 7"),
        ({"labels": [_label("1", "supports", "Method A reached")]}, "label"),
        # The sentence must be in the passage, not in its context.
        (
            {"labels": [_label("1", "entails", "Method B reached 74.0 percent.")]},
            "not in passage 1",
        ),
    ],
)
def test_an_answer_that_fails_a_check_is_asked_once_more(bad: object, problem: str) -> None:
    caller = _Caller([bad, GOOD])
    result = assess_agreement(CLAIM, [_candidate(1)], [_source()], caller, model=MODEL)
    assert result.pairs[0].label is E
    second = caller.calls[1]
    assert second["retry_reason"] == "invalid_structured_output"
    assert problem in second["request"].messages[-1].content  # type: ignore[attr-defined]


def test_a_second_failing_answer_is_an_error() -> None:
    caller = _Caller(["not json", {"labels": []}])
    with pytest.raises(SemanticAgreementError, match="pair 1 has no label"):
        assess_agreement(CLAIM, [_candidate(1)], [_source()], caller, model=MODEL)
