"""M2-09: S2, evidence localisation (RFC-001 S2), on scripted model answers.

Retrieval is BM25 on the standard library: the top 8 passages per full
text, every passage of an abstract (RFC-001 section 8). A model picks
passages and quotes them; code keeps a quote only if it is an exact
substring of its passage after whitespace normalisation, and counts what
it discards. All texts are synthetic; no test calls a real model.
"""

import json
import math
from collections.abc import Sequence
from pathlib import Path

import pytest

from utux.errors import EvidenceLocalisationError
from utux.interfaces.model_provider import MessageRole, ModelRequest, ModelResponse
from utux.providers.scripted import ScriptedModelProvider, ScriptedReply
from utux.schemas.claim_ledger import CheckedText, ExtractionQuality, Reason
from utux.schemas.source_record import SourceRecord
from utux.sources.passages import split_passages
from utux.sources.store import StoredSource
from utux.verification.evidence import (
    EVIDENCE_PROMPT,
    FULL_TEXT_K,
    bm25_scores,
    load_evidence_prompt,
    localise_evidence,
    retrieve,
    tokens,
)

MODEL = "synthetic/evidence"
CLAIM = "Synthetic method A reached 81.0 percent accuracy on dataset X."


RECORDS = Path(__file__).resolve().parents[1] / "fixtures" / "source_record" / "valid"


def _record(source_id: str, kind: CheckedText | None) -> SourceRecord:
    """A valid synthetic record: the abstract fixture, or the one without text."""
    name = "abstract_from_index.json" if kind is not None else "no_text_stored.json"
    record = SourceRecord.from_json((RECORDS / name).read_text(encoding="utf-8"), name)
    return record.model_copy(update={"source_id": source_id})


ABSTRACT = (
    "We compare synthetic methods. Method A reached 81.0 percent accuracy on dataset X. "
    "Method B reached 74.0 percent. The code is public."
)


def _abstract(source_id: str = "doi:10.0000/synthetic-a") -> StoredSource:
    return StoredSource(record=_record(source_id, CheckedText.ABSTRACT), text=ABSTRACT)


class _Caller:
    def __init__(self, answers: Sequence[object]) -> None:
        self.provider = ScriptedModelProvider(
            [ScriptedReply(content=a if isinstance(a, str) else json.dumps(a)) for a in answers]
        )
        self.calls: list[dict[str, object]] = []

    def call(self, request: ModelRequest, **options: object) -> ModelResponse:
        self.calls.append({"request": request, **options})
        return self.provider.complete(request)


def _passage_id(text: str, sentence: str) -> str:
    (passage,) = [p for p in split_passages(text, CheckedText.ABSTRACT) if sentence in p.text]
    return passage.passage_id


# BM25 ---------------------------------------------------------------------------------------


def test_bm25_on_a_hand_computed_example() -> None:
    # k1 = 1.5, b = 0.75, idf = ln((N - n + 0.5) / (n + 0.5) + 1), N = 3, avgdl = 2.
    # idf(alpha) = ln(1.5 / 2.5 + 1) = ln(1.6) = 0.470004
    # idf(beta)  = ln(2.5 / 1.5 + 1) = ln(2.666667) = 0.980829
    # P1 "alpha beta" (dl 2): each term 1 * 2.5 / (1 + 1.5 * 1) = 1, so 1.450833
    # P2 "alpha gamma gamma" (dl 3): 2.5 / (1 + 1.5 * (0.25 + 0.75 * 1.5)) = 0.816327,
    #    times idf(alpha) = 0.383677
    # P3 "delta": 0
    scores = bm25_scores(
        ["alpha", "beta"], [["alpha", "beta"], ["alpha", "gamma", "gamma"], ["delta"]]
    )
    assert scores == pytest.approx([1.450833, 0.383677, 0.0], abs=1e-6)
    assert math.log(1.6) == pytest.approx(0.470004, abs=1e-6)


def test_tokens_are_lower_case_words_and_numbers_without_stop_words() -> None:
    assert tokens("The Method reached 81.0 percent of X-ray accuracy") == [
        "method",
        "reached",
        "81",
        "0",
        "percent",
        "x",
        "ray",
        "accuracy",
    ]


def test_an_abstract_gives_all_its_passages_ranked() -> None:
    passages = retrieve(CLAIM, ABSTRACT, CheckedText.ABSTRACT)
    assert len(passages) == len(split_passages(ABSTRACT, CheckedText.ABSTRACT))
    assert "81.0 percent accuracy on dataset X" in passages[0].text


def test_a_full_text_gives_its_top_eight() -> None:
    paragraphs = [f"Paragraph {n} about synthetic topic {n}." for n in range(12)]
    paragraphs[9] = "Method A reached 81.0 percent accuracy on dataset X."
    text = "\n\n".join(paragraphs)
    passages = retrieve(CLAIM, text, CheckedText.FULL_TEXT)
    assert FULL_TEXT_K == 8
    assert len(passages) == 8
    assert passages[0].text == paragraphs[9]


# The model's quotes, checked by code -------------------------------------------------------------


def test_a_verbatim_quote_becomes_a_candidate_with_its_offsets() -> None:
    source = _abstract()
    pid = _passage_id(ABSTRACT, "Method A reached")
    answer = {
        "candidates": [
            {
                "source_id": "doi:10.0000/synthetic-a",
                "passage_id": pid,
                "quote": "Method A reached 81.0 percent  accuracy",
            }
        ]
    }
    result = localise_evidence(CLAIM, [source], _Caller([answer]), model=MODEL)
    (candidate,) = result.candidates
    assert (candidate.source_id, candidate.passage_id) == ("doi:10.0000/synthetic-a", pid)
    start, end = candidate.offsets
    # The quote is the stored text at its offsets, whatever the model's spacing.
    assert ABSTRACT[start:end] == candidate.quote == "Method A reached 81.0 percent accuracy"
    assert candidate.checked_text is CheckedText.ABSTRACT
    assert candidate.extraction_quality is ExtractionQuality.CLEAN
    assert result.discarded == {}
    assert result.reason is None


def test_quotes_that_fail_are_discarded_and_counted() -> None:
    pid = _passage_id(ABSTRACT, "Method A reached")
    other = _passage_id(ABSTRACT, "Method B reached")
    answer = {
        "candidates": [
            {"source_id": "doi:10.0000/synthetic-a", "passage_id": pid, "quote": "reached 91.0"},
            {"source_id": "doi:10.0000/synthetic-a", "passage_id": other, "quote": "Method A"},
            {"source_id": "doi:10.0000/synthetic-a", "passage_id": "p-unknown-0", "quote": "x"},
            {"source_id": "doi:10.0000/other", "passage_id": pid, "quote": "Method A"},
        ]
    }
    result = localise_evidence(CLAIM, [_abstract()], _Caller([answer]), model=MODEL)
    assert result.candidates == ()
    assert result.discarded == {"quote_not_found": 2, "unknown_passage": 2}
    assert result.reason is Reason.NO_EVIDENCE_FOUND


def test_no_source_with_text_is_no_text_without_a_call() -> None:
    caller = _Caller([])
    empty = StoredSource(record=_record("doi:10.0000/synthetic-b", None), text=None)
    result = localise_evidence(CLAIM, [empty], caller, model=MODEL)
    assert (result.candidates, result.reason) == ((), Reason.NO_TEXT)
    assert result.no_text == ("doi:10.0000/synthetic-b",)
    assert caller.calls == []


def test_a_source_without_text_is_listed_beside_the_others() -> None:
    pid = _passage_id(ABSTRACT, "Method A reached")
    answer = {
        "candidates": [
            {"source_id": "doi:10.0000/synthetic-a", "passage_id": pid, "quote": "Method A reached"}
        ]
    }
    empty = StoredSource(record=_record("doi:10.0000/synthetic-b", None), text=None)
    result = localise_evidence(CLAIM, [_abstract(), empty], _Caller([answer]), model=MODEL)
    assert len(result.candidates) == 1
    assert result.no_text == ("doi:10.0000/synthetic-b",)
    assert result.reason is None


def test_an_empty_choice_is_no_evidence_found() -> None:
    result = localise_evidence(CLAIM, [_abstract()], _Caller([{"candidates": []}]), model=MODEL)
    assert result.reason is Reason.NO_EVIDENCE_FOUND


def test_the_same_quote_twice_is_one_candidate() -> None:
    pid = _passage_id(ABSTRACT, "Method A reached")
    one = {"source_id": "doi:10.0000/synthetic-a", "passage_id": pid, "quote": "Method A reached"}
    result = localise_evidence(
        CLAIM, [_abstract()], _Caller([{"candidates": [one, one]}]), model=MODEL
    )
    assert len(result.candidates) == 1


# The request, and answers that are not valid ----------------------------------------------------


def test_the_request_holds_the_claim_and_passages_as_data() -> None:
    caller = _Caller([{"candidates": []}])
    localise_evidence(CLAIM, [_abstract()], caller, model=MODEL)
    (call,) = caller.calls
    request = call["request"]
    assert isinstance(request, ModelRequest)
    assert (request.model, request.temperature) == (MODEL, 0.0)
    system, user = request.messages
    assert system.role is MessageRole.SYSTEM
    assert system.content == load_evidence_prompt().text
    assert call["prompt_version"] == EVIDENCE_PROMPT == "evidence-selection@2"
    assert f"<claim>\n{CLAIM}\n</claim>" in user.content
    assert '<source id="doi:10.0000/synthetic-a">' in user.content
    pid = _passage_id(ABSTRACT, "Method A reached")
    assert f"[{pid}] Method A reached 81.0 percent accuracy on dataset X." in user.content


def test_an_answer_that_is_not_valid_is_asked_once_more() -> None:
    caller = _Caller(["not json", {"candidates": []}])
    localise_evidence(CLAIM, [_abstract()], caller, model=MODEL)
    _first, second = caller.calls
    assert second["retry_reason"] == "invalid_structured_output"
    retry = second["request"]
    assert isinstance(retry, ModelRequest)
    assert "not a JSON object" in retry.messages[-1].content


def test_a_second_answer_that_is_not_valid_is_an_error() -> None:
    caller = _Caller(["not json", {"picks": []}])
    with pytest.raises(EvidenceLocalisationError):
        localise_evidence(CLAIM, [_abstract()], caller, model=MODEL)


# evidence-selection@2 (dev traces of ev-0001, 2026-12-20) -----------------------------------------


def test_evidence_selection_2_states_its_general_rules() -> None:
    """Disagreeing values are evidence, doubt means choose, tables are one row per line,
    and quotes keep any markers, symbols or formatting."""
    text = " ".join(load_evidence_prompt().text.split())
    assert "a different value for the same quantity contradicts the claim" in text
    assert "If in doubt, choose the passage" in text
    assert "one row per line" in text
    assert "including any markers, symbols or formatting" in text


def test_evidence_selection_2_names_no_dataset_or_its_markers() -> None:
    """The prompt is not tuned to one dataset (maintainer, 2026-12-20)."""
    text = " ".join(load_evidence_prompt().text.split())
    for word in (
        "[BOLD]",
        "[ITALIC]",
        "[UNDERLINE]",
        "<BOLD>",
        "BOLD",
        "ITALIC",
        "SciClaimEval",
        "SciFact",
    ):
        assert word not in text, word


def test_the_first_evidence_prompt_is_kept_unchanged() -> None:
    from importlib.resources import files

    old = files("utux.verification").joinpath("prompts/evidence-selection@1.md").read_text("utf-8")
    old = " ".join(old.split())
    assert "Choose none if no passage bears on the claim." in old
