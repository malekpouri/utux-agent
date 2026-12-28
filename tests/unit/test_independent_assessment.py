"""M2-12: S5, independent assessment (RFC-001 S5; ADR-0021), on scripted answers.

S5 uses a model of another family than S3's, sees only the claim and the
retrieved passages, gives a label and a verbatim quote per source, and its
quote passes S2's check. If it is unavailable, the claim cannot become
`verified`. All texts are synthetic; no test calls a real model.
"""

import json
from collections.abc import Sequence
from pathlib import Path

import pytest

from utux.errors import AssessorConfigError, ModelRequestRejectedError, ModelUnavailableError
from utux.interfaces.model_provider import MessageRole, ModelRequest, ModelResponse
from utux.providers.scripted import ScriptedFailure, ScriptedModelProvider, ScriptedReply
from utux.schemas.claim_ledger import CheckedText, Reason, SourceLabel
from utux.schemas.project_config import ProjectConfig
from utux.schemas.source_record import SourceRecord
from utux.sources.passages import split_passages
from utux.sources.store import StoredSource
from utux.verification.independent import (
    INDEPENDENT_PROMPT,
    FamilySource,
    assess_independently,
    check_independence,
    load_independent_prompt,
    model_family,
)

S3 = "openai/gpt-4o-mini"
S5 = "anthropic/claude-synthetic"
CLAIM = "Synthetic method A reached 81.0 percent accuracy on dataset X."
RECORDS = Path(__file__).resolve().parents[1] / "fixtures" / "source_record" / "valid"
TEXT = (
    "We compare synthetic methods. Method A reached 81.0 percent accuracy on dataset X. "
    "Method B reached 74.0 percent."
)


# The family (ADR-0021) --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("model", "family"),
    [
        ("openai/gpt-4o-mini", "openai"),
        ("anthropic/claude-synthetic", "anthropic"),
        ("google/gemini-synthetic", "google"),
        ("meta-llama/llama-synthetic", "meta"),
        ("mistralai/mistral-synthetic", "mistral"),
        ("synthetic-vendor/model-x", "synthetic-vendor"),
    ],
)
def test_the_family_of_an_id_with_a_vendor_prefix(model: str, family: str) -> None:
    assert model_family(model, {}) == (family, FamilySource.PREFIX)


def test_a_declared_family_wins_over_the_prefix() -> None:
    # A distill on another vendor's base is declared as that base's family.
    declared = {"deepseek/synthetic-distill-llama": "meta"}
    assert model_family("deepseek/synthetic-distill-llama", declared) == (
        "meta",
        FamilySource.DECLARED,
    )


def test_an_id_without_prefix_or_declaration_has_no_family() -> None:
    assert model_family("llama3.1:8b", {}) is None
    assert model_family("llama3.1:8b", {"llama3.1:8b": "meta"}) == ("meta", FamilySource.DECLARED)


def test_different_families_are_independent_and_recorded() -> None:
    independence = check_independence(S3, S5, {})
    assert (independence.s3_family, independence.s3_family_source) == (
        "openai",
        FamilySource.PREFIX,
    )
    assert (independence.s5_family, independence.s5_family_source) == (
        "anthropic",
        FamilySource.PREFIX,
    )
    assert independence.same_model_baseline is False


def test_one_family_is_refused() -> None:
    with pytest.raises(AssessorConfigError, match="openai"):
        check_independence(S3, "openai/gpt-synthetic", {})
    # Two vendors declared as one base are one family.
    declared = {"nvidia/llama-synthetic": "meta"}
    with pytest.raises(AssessorConfigError, match="meta"):
        check_independence("meta-llama/llama-synthetic", "nvidia/llama-synthetic", declared)


def test_an_unknown_family_is_refused() -> None:
    with pytest.raises(AssessorConfigError, match=r"llama3\.1:8b"):
        check_independence(S3, "llama3.1:8b", {})


def test_the_same_model_baseline_runs_and_is_recorded() -> None:
    independence = check_independence(S3, S3, {}, same_model_baseline=True)
    assert independence.same_model_baseline is True
    assert independence.s3_family == independence.s5_family == "openai"


def test_utux_yaml_declares_families() -> None:
    base = {"schema_version": 1, "data_policy": "external_allowed", "budget": {"total_usd": 1.0}}
    config = ProjectConfig.validate_document(
        {**base, "models": {"families": {"deepseek/synthetic-distill-llama": "meta"}}}, "s"
    )
    assert config.models.families == {"deepseek/synthetic-distill-llama": "meta"}
    assert ProjectConfig.validate_document(base, "s").models.families == {}


# The assessment -------------------------------------------------------------------------------


def _source(source_id: str = "doi:10.0000/synthetic-a", text: str | None = TEXT) -> StoredSource:
    name = "abstract_from_index.json" if text is not None else "no_text_stored.json"
    record = SourceRecord.from_json((RECORDS / name).read_text(encoding="utf-8"), name)
    return StoredSource(record=record.model_copy(update={"source_id": source_id}), text=text)


class _Caller:
    def __init__(self, answers: Sequence[object]) -> None:
        steps = [
            a
            if isinstance(a, ScriptedFailure)
            else ScriptedReply(content=a if isinstance(a, str) else json.dumps(a))
            for a in answers
        ]
        self.provider = ScriptedModelProvider(steps)
        self.calls: list[dict[str, object]] = []

    def call(self, request: ModelRequest, **options: object) -> ModelResponse:
        self.calls.append({"request": request, **options})
        return self.provider.complete(request)


PID = next(p for p in split_passages(TEXT, CheckedText.ABSTRACT) if "Method A" in p.text).passage_id


def _answer(label: str, quote: str = "Method A reached 81.0 percent accuracy") -> dict[str, object]:
    return {
        "sources": [
            {
                "source_id": "doi:10.0000/synthetic-a",
                "label": label,
                "passage_id": PID,
                "quote": quote,
            }
        ]
    }


def _assess(caller: _Caller, sources: Sequence[StoredSource] | None = None) -> object:
    return assess_independently(
        CLAIM, sources or [_source()], caller, model=S5, s3_model=S3, families={}
    )


def test_a_label_and_a_checked_quote_per_source() -> None:
    result = _assess(_Caller([_answer("entails")]))
    (source,) = result.sources  # type: ignore[attr-defined]
    assert (source.source_id, source.label) == ("doi:10.0000/synthetic-a", SourceLabel.ENTAILS)
    start, end = source.offsets
    assert TEXT[start:end] == source.quote == "Method A reached 81.0 percent accuracy"
    assert result.unavailable is False  # type: ignore[attr-defined]
    assert result.independence.s5_family == "anthropic"  # type: ignore[attr-defined]


def test_conflicting_is_one_of_its_labels() -> None:
    result = _assess(_Caller([_answer("conflicting")]))
    assert result.sources[0].label is SourceLabel.CONFLICTING  # type: ignore[attr-defined]


def test_a_quote_that_fails_the_check_discards_that_sources_label() -> None:
    result = _assess(_Caller([_answer("entails", quote="Method A reached 91.0 percent")]))
    assert result.sources == ()  # type: ignore[attr-defined]
    assert result.discarded == {"quote_not_found": 1}  # type: ignore[attr-defined]
    assert result.unavailable is False  # type: ignore[attr-defined]


def test_it_sees_the_claim_and_the_retrieved_passages_only() -> None:
    caller = _Caller([_answer("entails")])
    _assess(caller)
    (call,) = caller.calls
    request = call["request"]
    assert isinstance(request, ModelRequest)
    assert (request.model, request.temperature) == (S5, 0.0)
    system, user = request.messages
    assert system.role is MessageRole.SYSTEM
    assert system.content == load_independent_prompt().text
    assert call["prompt_version"] == INDEPENDENT_PROMPT == "independent-assessment@2"
    assert f"<claim>\n{CLAIM}\n</claim>" in user.content
    assert f"[{PID}] Method A reached 81.0 percent accuracy on dataset X." in user.content
    # Its signature takes no output of S2 to S4. The output limit is its own
    # model's, from `models.output_limits` (maintainer, 2026-12-27).
    import inspect

    assert list(inspect.signature(assess_independently).parameters) == [
        "claim", "sources", "caller", "model", "s3_model", "families", "same_model_baseline",
        "max_output_tokens",
    ]  # fmt: skip


def test_a_same_family_configuration_is_refused_before_any_call() -> None:
    caller = _Caller([])
    with pytest.raises(AssessorConfigError):
        assess_independently(
            CLAIM, [_source()], caller, model="openai/gpt-synthetic", s3_model=S3, families={}
        )
    assert caller.calls == []


@pytest.mark.parametrize(
    "answers",
    [
        [ScriptedFailure(ModelUnavailableError("synthetic outage"))],
        ["not json", "still not json"],
    ],
    ids=["unreachable", "invalid twice"],
)
def test_an_unavailable_assessor_blocks_verified(answers: list[object]) -> None:
    result = _assess(_Caller(answers))
    assert result.unavailable is True  # type: ignore[attr-defined]
    assert result.reason is Reason.SECOND_ASSESSOR_UNAVAILABLE  # type: ignore[attr-defined]
    assert result.sources == ()  # type: ignore[attr-defined]


def test_an_invalid_first_answer_is_asked_once_more() -> None:
    caller = _Caller(["not json", _answer("partial")])
    result = _assess(caller)
    assert result.sources[0].label is SourceLabel.PARTIAL  # type: ignore[attr-defined]
    assert caller.calls[1]["retry_reason"] == "invalid_structured_output"


def test_sources_without_text_are_not_assessed() -> None:
    caller = _Caller([])
    result = _assess(caller, [_source("doi:10.0000/no-text", text=None)])
    assert (result.sources, result.unavailable, caller.calls) == ((), False, [])  # type: ignore[attr-defined]


# The cause of an unavailable assessor, for the trace (maintainer, PR #75) --------------------


def test_an_unreachable_assessor_keeps_its_cause_scrubbed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SYNTHETIC_API_KEY", "sk-synthetic-0123")
    error = ModelRequestRejectedError(
        "openrouter: HTTP 404: no endpoints",
        http_status=404,
        provider_code="model_not_found",
        provider_message="No endpoints found for anthropic/synthetic; key sk-synthetic-0123 "
        + "x" * 400,
    )
    result = _assess(_Caller([ScriptedFailure(error)]))
    failure = result.failure  # type: ignore[attr-defined]
    assert result.reason is Reason.SECOND_ASSESSOR_UNAVAILABLE  # type: ignore[attr-defined]
    assert (failure.kind, failure.error_type, failure.http_status, failure.provider_code) == (
        "model_error",
        "ModelRequestRejectedError",
        404,
        "model_not_found",
    )
    assert failure.provider_message is not None
    assert failure.provider_message.startswith("No endpoints found for anthropic/synthetic")
    assert "sk-synthetic-0123" not in failure.provider_message
    assert "[redacted]" in failure.provider_message
    assert len(failure.provider_message) <= 200


def test_an_assessor_that_answers_invalidly_twice_says_so() -> None:
    result = _assess(_Caller(["not json", "still not json"]))
    failure = result.failure  # type: ignore[attr-defined]
    assert (failure.kind, failure.error_type, failure.http_status) == ("invalid_answer", None, None)


def test_an_available_assessor_has_no_failure() -> None:
    assert _assess(_Caller([_answer("entails")])).failure is None  # type: ignore[attr-defined]
