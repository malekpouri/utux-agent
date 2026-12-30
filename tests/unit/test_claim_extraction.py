"""M2-08: S1, atomic claim extraction (RFC-001 S1), on scripted model answers.

A model proposes the claims; code checks them: every span is inside the
input, every citation key exists, and no citing sentence is left without a
claim. A claim without a citation gets `insufficient_evidence` with
`no_source`. All texts are synthetic. No test calls a real model.
"""

import json
from collections.abc import Sequence

import pytest

from utux.errors import CitationKeyError, ClaimExtractionError
from utux.interfaces.model_provider import MessageRole, ModelRequest, ModelResponse
from utux.providers.scripted import ScriptedModelProvider, ScriptedReply
from utux.schemas.claim_ledger import ClaimKind, ClaimStatus, Reason
from utux.verification.claims import (
    CLAIM_PROMPT,
    TextUnit,
    citation_keys,
    extract_claims,
    load_claim_prompt,
)

MODEL = "synthetic/claims"
BIBLIOGRAPHY = {"doe2020", "roe2021", "wu2019"}
TEXT = (
    "Method A is faster and more accurate than method B [@doe2020]. "
    "Pretraining helps small models [@roe2021] but not large ones [@wu2019, p. 3]. "
    "Synthetic benchmarks are widely used."
)
UNIT = TextUnit(file="literature.md", start=100, text=TEXT)


class _Caller:
    """A model caller on a scripted provider; it keeps what it was asked."""

    def __init__(self, answers: Sequence[object]) -> None:
        replies = [
            ScriptedReply(content=a if isinstance(a, str) else json.dumps(a)) for a in answers
        ]
        self.provider = ScriptedModelProvider(replies)
        self.calls: list[dict[str, object]] = []

    def call(self, request: ModelRequest, **options: object) -> ModelResponse:
        self.calls.append({"request": request, **options})
        return self.provider.complete(request)


def _claim(text: str, excerpt: str, citations: list[str], kind: str = "finding") -> object:
    return {"text": text, "excerpt": excerpt, "citations": citations, "kind": kind}


GOOD = {
    "claims": [
        _claim(
            "Method A is faster than method B.",
            "Method A is faster and more accurate than method B",
            ["doe2020"],
        ),
        _claim(
            "Method A is more accurate than method B.",
            "Method A is faster and more accurate than method B",
            ["doe2020"],
        ),
        _claim("Pretraining helps small models.", "Pretraining helps small models", ["roe2021"]),
        _claim("Pretraining does not help large models.", "but not large ones", ["wu2019"]),
        _claim(
            "Synthetic benchmarks are widely used.",
            "Synthetic benchmarks are widely used.",
            [],
            "background",
        ),
    ]
}


# Citation markers ------------------------------------------------------------------------


def test_citation_keys_are_pandoc_citations() -> None:
    text = "A [@doe2020; @roe2021, p. 3] and @wu2019 found it; mail x@example.org, not a key."
    assert [key for key, _, _ in citation_keys(text)] == ["doe2020", "roe2021", "wu2019"]
    for key, start, end in citation_keys(text):
        assert text[start:end] == "@" + key


def test_an_unknown_citation_key_refuses_the_unit_before_any_call() -> None:
    caller = _Caller([GOOD])
    unit = TextUnit(file="literature.md", start=0, text="A claim [@missing2020] and [@doe2020].")
    with pytest.raises(CitationKeyError, match="missing2020"):
        extract_claims(unit, BIBLIOGRAPHY, caller, model=MODEL)
    assert caller.calls == []


# A good answer ----------------------------------------------------------------------------


def test_claims_get_ids_spans_in_the_file_sources_and_kinds() -> None:
    result = extract_claims(UNIT, BIBLIOGRAPHY, _Caller([GOOD]), model=MODEL, first_number=31)
    ids = [c.claim_id for c in result.claims]
    assert ids == ["C031", "C032", "C033", "C034", "C035"]
    first, second, third, fourth, fifth = result.claims
    assert first.text == "Method A is faster than method B."
    assert first.cited_sources == ("doe2020",)
    assert first.kind is ClaimKind.FINDING
    # The span is in code points of the file: the unit starts at 100.
    assert (first.span.file, first.span.start) == ("literature.md", 100)
    assert TEXT[first.span.start - 100 : first.span.end - 100] == (
        "Method A is faster and more accurate than method B"
    )
    # Both claims of the first sentence point at its words.
    assert second.span == first.span
    assert TEXT[fourth.span.start - 100 : fourth.span.end - 100] == "but not large ones"
    assert fifth.kind is ClaimKind.BACKGROUND
    assert third.cited_sources == ("roe2021",)


def test_a_claim_without_a_citation_is_insufficient_evidence_with_no_source() -> None:
    result = extract_claims(UNIT, BIBLIOGRAPHY, _Caller([GOOD]), model=MODEL)
    (verdict,) = result.no_source
    assert verdict.claim_id == "C005"
    assert verdict.status is ClaimStatus.INSUFFICIENT_EVIDENCE
    assert verdict.reasons == (Reason.NO_SOURCE,)


def test_the_request_uses_the_versioned_prompt_and_delimits_the_text() -> None:
    caller = _Caller([GOOD])
    extract_claims(UNIT, BIBLIOGRAPHY, caller, model=MODEL)
    (call,) = caller.calls
    request = call["request"]
    assert isinstance(request, ModelRequest)
    assert request.model == MODEL
    assert request.temperature == 0.0
    system, user = request.messages
    assert system.role is MessageRole.SYSTEM
    assert system.content == load_claim_prompt().text
    assert call["prompt_version"] == CLAIM_PROMPT == "claim-extraction@1"
    # The text is data, inside a delimited block, with the keys it cites.
    assert "<text_unit>\n" + TEXT + "\n</text_unit>" in user.content
    assert "doe2020, roe2021, wu2019" in user.content


def test_a_fenced_answer_is_read() -> None:
    fenced = "```json\n" + json.dumps(GOOD) + "\n```"
    assert len(extract_claims(UNIT, BIBLIOGRAPHY, _Caller([fenced]), model=MODEL).claims) == 5


def test_an_excerpt_with_other_whitespace_is_found() -> None:
    unit = TextUnit(file="m.md", start=0, text="Method A  is\nfast [@doe2020].")
    answer = {"claims": [_claim("Method A is fast.", "Method A is fast", ["doe2020"])]}
    (claim,) = extract_claims(unit, BIBLIOGRAPHY, _Caller([answer]), model=MODEL).claims
    assert unit.text[claim.span.start : claim.span.end] == "Method A  is\nfast"


def test_a_repeated_excerpt_is_taken_after_the_previous_claim() -> None:
    text = "Model X improves recall [@doe2020]. Model X improves recall [@roe2021]."
    unit = TextUnit(file="m.md", start=0, text=text)
    answer = {
        "claims": [
            _claim("Model X improves recall.", "Model X improves recall", ["doe2020"]),
            _claim("Model X improves recall.", "Model X improves recall", ["roe2021"]),
        ]
    }
    first, second = extract_claims(unit, BIBLIOGRAPHY, _Caller([answer]), model=MODEL).claims
    assert (first.span.start, second.span.start) == (0, text.index("Model X", 1))


def _unit(text: str) -> TextUnit:
    return TextUnit(file="literature.md", start=0, text=text)


def test_a_citation_after_the_full_stop_belongs_to_the_sentence_before_it() -> None:
    """The statements of literature.md have this form (M3-10)."""
    text = "- Method A is faster. [@doe2020, p-0a1b2c3d-000001; @roe2021]"
    answer = {
        "claims": [_claim("Method A is faster.", "Method A is faster.", ["doe2020", "roe2021"])]
    }
    (claim,) = extract_claims(_unit(text), BIBLIOGRAPHY, _Caller([answer]), model=MODEL).claims
    assert claim.cited_sources == ("doe2020", "roe2021")
    assert text[claim.span.start : claim.span.end] == "Method A is faster."


def test_a_sentence_whose_citation_follows_it_still_needs_a_claim() -> None:
    text = "Method A is faster. [@doe2020] Method B is slower. [@roe2021]"
    answer = {"claims": [_claim("Method A is faster.", "Method A is faster.", ["doe2020"])]}
    with pytest.raises(ClaimExtractionError, match="carries a citation but gives no claim"):
        extract_claims(_unit(text), BIBLIOGRAPHY, _Caller([answer, answer]), model=MODEL)


# Answers that fail a check are asked once more ------------------------------------------------


@pytest.mark.parametrize(
    ("bad", "problem"),
    [
        ("not json", "not a JSON object"),
        ({"claims": [_claim("Invented.", "not in the text", ["doe2020"])]}, "not in the text"),
        (
            {"claims": [*GOOD["claims"][:4], _claim("X.", "Synthetic benchmarks", ["smith1999"])]},
            "smith1999",
        ),
        ({"claims": GOOD["claims"][2:]}, "sentence 1"),
        ({"claims": [{**GOOD["claims"][0], "kind": "opinion"}, *GOOD["claims"][1:]]}, "kind"),
    ],
)
def test_an_answer_that_fails_a_check_is_asked_again_with_the_problem(
    bad: object, problem: str
) -> None:
    caller = _Caller([bad, GOOD])
    result = extract_claims(UNIT, BIBLIOGRAPHY, caller, model=MODEL)
    assert len(result.claims) == 5
    first, second = caller.calls
    assert first.get("retry_reason") is None
    assert second["retry_reason"] == "invalid_structured_output"
    retry = second["request"]
    assert isinstance(retry, ModelRequest)
    assert problem in retry.messages[-1].content


def test_a_second_failing_answer_is_an_error() -> None:
    caller = _Caller(["not json", {"claims": []}])
    with pytest.raises(ClaimExtractionError, match="sentence"):
        extract_claims(UNIT, BIBLIOGRAPHY, caller, model=MODEL)
    assert len(caller.calls) == 2


def test_a_unit_without_citations_may_have_only_claims_without_sources() -> None:
    unit = TextUnit(file="m.md", start=0, text="Synthetic benchmarks are widely used.")
    answer = {
        "claims": [
            _claim(
                "Synthetic benchmarks are widely used.", "Synthetic benchmarks are widely used.", []
            )
        ]
    }
    result = extract_claims(unit, BIBLIOGRAPHY, _Caller([answer]), model=MODEL)
    assert [v.claim_id for v in result.no_source] == ["C001"]


def test_an_empty_answer_is_valid_for_a_unit_without_citations() -> None:
    unit = TextUnit(file="m.md", start=0, text="Is it? We ask.")
    result = extract_claims(unit, BIBLIOGRAPHY, _Caller([{"claims": []}]), model=MODEL)
    assert (result.claims, result.no_source) == ((), ())
