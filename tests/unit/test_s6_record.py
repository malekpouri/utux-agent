"""M2-13: the ledger entry, the trace, re-verification and the audit sample (RFC-001 sections 6, 7).

All values are synthetic.
"""

import hashlib
import json
from pathlib import Path

import pytest

from utux.errors import ContractValidationError
from utux.interfaces.model_provider import Message, MessageRole, ModelRequest, ModelResponse
from utux.providers.scripted import ScriptedModelProvider, ScriptedReply
from utux.schemas.claim_ledger import (
    AgreementLabel,
    CheckedText,
    ClaimKind,
    ClaimLedgerEntry,
    ClaimStatus,
    Confidence,
    ExtractionQuality,
    Reason,
    SourceLabel,
    Span,
)
from utux.schemas.event import Event, EventStatus, EventType
from utux.schemas.project_config import ProjectConfig
from utux.verification.claims import ExtractedClaim
from utux.verification.decide import ClaimVerdict
from utux.verification.evidence import EvidenceCandidate
from utux.verification.record import (
    CHECK,
    RecordingCaller,
    TraceInputs,
    VerificationTrace,
    claim_hash,
    discard_verdict,
    in_audit_sample,
    ledger_entry,
    reverification,
    source_evidence,
    support_event,
    trace_path,
    write_trace,
)
from utux.verification.semantic import PairLabel

CLAIM = ExtractedClaim(
    claim_id="C031",
    text="Synthetic method A outperforms method B on dataset X.",
    span=Span(file="literature.md", start=10, end=60),
    cited_sources=("doe2020",),
    kind=ClaimKind.FINDING,
)
SOURCE = "doi:10.0000/synthetic"


def _candidate(passage: str, start: int, quote: str) -> EvidenceCandidate:
    return EvidenceCandidate(
        source_id=SOURCE,
        passage_id=passage,
        offsets=(start, start + len(quote)),
        quote=quote,
        checked_text=CheckedText.ABSTRACT,
        extraction_quality=ExtractionQuality.CLEAN,
    )


def _pair(passage: str, label: AgreementLabel, start: int, sentence: str) -> PairLabel:
    return PairLabel(
        source_id=SOURCE,
        passage_id=passage,
        label=label,
        sentence=sentence,
        sentence_offsets=(start, start + len(sentence)),
        rationale="Synthetic.",
    )


# The claim hash and re-verification (RFC-001 sections 6 and 7) -----------------------------------


def test_the_claim_hash_covers_the_text_and_the_source_ids() -> None:
    first = claim_hash("A claim.", ["doi:10.0000/b", "doi:10.0000/a"])
    canonical = json.dumps(
        {"sources": ["doi:10.0000/a", "doi:10.0000/b"], "text": "A claim."},
        sort_keys=True,
        separators=(",", ":"),
    )
    assert first == "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()
    assert first == claim_hash("A claim.", ["doi:10.0000/a", "doi:10.0000/b"])
    assert first != claim_hash("A claim!", ["doi:10.0000/a", "doi:10.0000/b"])
    assert first != claim_hash("A claim.", ["doi:10.0000/a"])


def _inputs(**change: object) -> TraceInputs:
    base: dict[str, object] = {
        "protocol": CHECK,
        "claim_hash": claim_hash(CLAIM.text, [SOURCE]),
        "source_text_hashes": {SOURCE: "sha256:" + "a" * 64},
        "prompt_versions": {"s1": "claim-extraction@1", "s3": "semantic-agreement@1"},
        "models": {"s3": "openai/gpt-4o-mini", "s5": "anthropic/claude-haiku-5.5"},
    }
    return TraceInputs.model_validate({**base, **change})


def test_unchanged_inputs_keep_the_verdict() -> None:
    result = reverification(_inputs(), _inputs())
    assert (result.discard, result.reasons, result.models_changed) == (False, (), ())


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"claim_hash": claim_hash("Another claim.", [SOURCE])}, "claim_changed"),
        ({"source_text_hashes": {SOURCE: "sha256:" + "b" * 64}}, "source_text_changed"),
        ({"protocol": "support_check@2"}, "protocol_changed"),
        ({"prompt_versions": {"s1": "claim-extraction@2", "s3": "semantic-agreement@1"}},
         "prompt_changed"),
    ],
)  # fmt: skip
def test_each_trigger_discards_the_verdict(change: dict[str, object], reason: str) -> None:
    result = reverification(_inputs(), _inputs(**change))
    assert result.discard is True
    assert result.reasons == (reason,)


def test_a_new_model_id_alone_keeps_the_verdict_and_is_reported() -> None:
    changed = _inputs(models={"s3": "openai/gpt-4.1-mini", "s5": "anthropic/claude-haiku-5.5"})
    result = reverification(_inputs(), changed)
    assert (result.discard, result.models_changed) == (False, ("s3",))


# The ledger entry (RFC-001 section 6) ------------------------------------------------------------


def test_the_evidence_entry_carries_the_quote_that_decides_the_primary_label() -> None:
    candidates = [
        _candidate("p-a-0", 0, "Method A outperforms method B"),
        _candidate("p-b-50", 50, "Method B outperforms method A"),
    ]
    pairs = [
        _pair("p-a-0", AgreementLabel.ENTAILS, 0, "Method A outperforms method B on X."),
        _pair("p-b-50", AgreementLabel.CONTRADICTS, 50, "Method B outperforms method A on Y."),
    ]
    entry = source_evidence(SOURCE, SourceLabel.ENTAILS, SourceLabel.ENTAILS, candidates, pairs, ())
    assert entry is not None
    assert (entry.passage_id, entry.quote) == ("p-a-0", "Method A outperforms method B")
    # For a conflicting source it is the contradicting passage.
    conflicting = source_evidence(
        SOURCE, SourceLabel.CONFLICTING, SourceLabel.CONFLICTING, candidates, pairs, ()
    )
    assert conflicting is not None
    assert (conflicting.passage_id, conflicting.primary_label) == (
        "p-b-50",
        SourceLabel.CONFLICTING,
    )


def test_a_source_without_a_quote_has_no_evidence_entry() -> None:
    assert source_evidence(SOURCE, SourceLabel.NEUTRAL, None, [], [], ()) is None


def test_the_ledger_entry_is_valid_and_points_at_its_trace() -> None:
    verdict = ClaimVerdict(
        status=ClaimStatus.VERIFIED, confidence=Confidence.MEDIUM, needs_human=False, reasons=()
    )
    evidence = source_evidence(
        SOURCE,
        SourceLabel.ENTAILS,
        SourceLabel.ENTAILS,
        [_candidate("p-a-0", 0, "Method A outperforms method B")],
        [_pair("p-a-0", AgreementLabel.ENTAILS, 0, "Method A outperforms method B on X.")],
        (),
    )
    assert evidence is not None
    entry = ledger_entry(
        CLAIM,
        verdict,
        [evidence],
        check_id="k-000218",
        checked_at="2026-12-01T10:00:00Z",
        sources=[SOURCE],
        audit_sample=False,
    )
    ClaimLedgerEntry.validate_document(json.loads(entry.to_json()), "entry")
    assert entry.trace == "verification/C031/k-000218.json" == trace_path("C031", "k-000218")
    assert entry.verified_by == ("support_check@1",)
    assert entry.claim_hash == claim_hash(CLAIM.text, [SOURCE])


def test_the_audit_sample_sends_a_verified_claim_to_a_human() -> None:
    verdict = ClaimVerdict(
        status=ClaimStatus.VERIFIED, confidence=Confidence.HIGH, needs_human=False, reasons=()
    )
    evidence = source_evidence(
        SOURCE,
        SourceLabel.ENTAILS,
        SourceLabel.ENTAILS,
        [_candidate("p-a-0", 0, "Method A outperforms method B")],
        [_pair("p-a-0", AgreementLabel.ENTAILS, 0, "Method A outperforms method B on X.")],
        (),
    )
    assert evidence is not None
    entry = ledger_entry(
        CLAIM, verdict, [evidence], check_id="k-000219", checked_at="2026-12-01T10:00:00Z",
        sources=[SOURCE], audit_sample=True,
    )  # fmt: skip
    assert entry.needs_human is True
    # The audit is no reason of the verdict; the trace records it.
    assert entry.reasons == ()


def test_a_discarded_verdict_returns_the_claim_to_unverified() -> None:
    verdict = ClaimVerdict(
        status=ClaimStatus.INSUFFICIENT_EVIDENCE,
        confidence=Confidence.LOW,
        needs_human=False,
        reasons=(Reason.NO_TEXT,),
    )
    entry = ledger_entry(
        CLAIM, verdict, [], check_id="k-000220", checked_at="2026-12-01T10:00:00Z",
        sources=[SOURCE], audit_sample=False,
    )  # fmt: skip
    discarded = discard_verdict(entry)
    assert (discarded.status, discarded.confidence, discarded.check_id, discarded.trace) == (
        ClaimStatus.UNVERIFIED,
        Confidence.LOW,
        None,
        None,
    )
    assert (discarded.reasons, discarded.evidence, discarded.verified_by) == ((), (), ())
    ClaimLedgerEntry.validate_document(json.loads(discarded.to_json()), "discarded")


# The audit sample (RFC-001 section 4) ------------------------------------------------------------


def test_the_audit_sample_is_fixed_by_the_claim_and_check_and_near_its_share() -> None:
    hashes = [claim_hash(f"Synthetic claim {n}.", [SOURCE]) for n in range(4000)]
    sampled = [h for h in hashes if in_audit_sample(h, "k-000001", 0.05)]
    assert 0.03 * 4000 <= len(sampled) <= 0.07 * 4000
    assert sampled == [h for h in hashes if in_audit_sample(h, "k-000001", 0.05)]
    assert not any(in_audit_sample(h, "k-000001", 0.0) for h in hashes[:100])
    assert all(in_audit_sample(h, "k-000001", 1.0) for h in hashes[:100])


def test_the_audit_share_is_a_project_setting() -> None:
    base = {"schema_version": 1, "data_policy": "external_allowed", "budget": {"total_usd": 1.0}}
    assert ProjectConfig.validate_document(base, "s").verification.audit_share == 0.05
    config = ProjectConfig.validate_document({**base, "verification": {"audit_share": 0.1}}, "s")
    assert config.verification.audit_share == 0.1
    for share in (-0.1, 1.5):
        with pytest.raises(ContractValidationError):
            ProjectConfig.validate_document({**base, "verification": {"audit_share": share}}, "s")


# The trace (RFC-001 section 6) -------------------------------------------------------------------


def test_the_recording_caller_keeps_every_raw_answer_for_the_trace() -> None:
    inner = ScriptedModelProvider([ScriptedReply(content='{"claims": []}')])

    class _Inner:
        def call(self, request: ModelRequest, **options: object) -> ModelResponse:
            return inner.complete(request)

    caller = RecordingCaller(_Inner())
    request = ModelRequest(
        model="synthetic/model",
        messages=(Message(role=MessageRole.USER, content="Synthetic."),),
        timeout_seconds=10.0,
    )
    caller.call(request, actor="agent:verifier-s1", prompt_version="claim-extraction@1")
    (call,) = caller.calls
    assert (call.actor, call.prompt_version, call.model, call.raw_output) == (
        "agent:verifier-s1",
        "claim-extraction@1",
        "synthetic/model",
        '{"claims": []}',
    )


def _trace() -> VerificationTrace:
    return VerificationTrace.model_validate(
        {
            "schema_version": 1,
            "claim_id": "C031",
            "check_id": "k-000218",
            "checked_at": "2026-12-01T10:00:00Z",
            "inputs": _inputs().model_dump(mode="json"),
            "calls": [
                {
                    "actor": "agent:verifier-s3",
                    "prompt_version": "semantic-agreement@1",
                    "model": "openai/gpt-4o-mini",
                    "raw_output": "{}",
                    "retry_reason": None,
                }
            ],
            "steps": {"s2": {"retrieved": {SOURCE: ["p-a-0"]}}},
            "audit_sample": False,
        }
    )


def test_the_trace_is_written_once_per_check_at_its_path(tmp_path: Path) -> None:
    (tmp_path / ".utux").mkdir()
    path = write_trace(tmp_path, _trace())
    assert path == "verification/C031/k-000218.json"
    stored = VerificationTrace.from_json((tmp_path / path).read_text(encoding="utf-8"), path)
    assert stored == _trace()
    with pytest.raises(FileExistsError):
        write_trace(tmp_path, _trace())


# The verification_result of the support check (plan rule 13) -------------------------------------


def test_the_support_event_names_the_claim_its_status_and_reasons() -> None:
    event = support_event("C031", ClaimStatus.INSUFFICIENT_EVIDENCE, (Reason.NO_TEXT,), "k-000218")
    assert (event.type, event.status) == (EventType.VERIFICATION_RESULT, EventStatus.OK)
    assert event.data == {
        "check": "claim_support",
        "reference": "C031",
        "outcome": "insufficient_evidence",
        "reasons": "no_text",
        "resolved_by": "k-000218",
    }


@pytest.mark.parametrize(
    ("key", "value"),
    [("outcome", "probably"), ("reasons", "no_text maybe"), ("reasons", "")],
)
def test_a_support_event_with_an_unknown_outcome_or_reason_is_refused(
    tmp_path: Path, key: str, value: str
) -> None:
    from utux.events.log import EventLog

    stored = EventLog(tmp_path / "events.jsonl").append(
        support_event("C031", ClaimStatus.VERIFIED, (), "k-000218")
    )
    document = json.loads(stored.to_json())
    Event.validate_document(document, "ok")
    with pytest.raises(ContractValidationError):
        Event.validate_document({**document, "data": {**document["data"], key: value}}, "s")


FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "verification_trace"


@pytest.mark.parametrize("path", sorted((FIXTURES / "valid").glob("*.json")), ids=lambda p: p.name)
def test_valid_traces_round_trip(path: Path) -> None:
    trace = VerificationTrace.from_json(path.read_text(encoding="utf-8"), path.name)
    assert json.loads(trace.to_json()) == json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "path", sorted((FIXTURES / "invalid").glob("*.json")), ids=lambda p: p.name
)
def test_invalid_traces_are_refused(path: Path) -> None:
    with pytest.raises(ContractValidationError):
        VerificationTrace.from_json(path.read_text(encoding="utf-8"), path.name)


# Unchecked sources in the ledger entry (maintainer, PR #76 review) ---------------------------


def test_an_unchecked_source_appears_in_the_ledger_entry_with_its_reason() -> None:
    from utux.verification.record import unchecked_evidence

    verdict = ClaimVerdict(
        status=ClaimStatus.VERIFIED,
        confidence=Confidence.MEDIUM,
        needs_human=False,
        reasons=(Reason.NO_TEXT,),
        unchecked_sources=(("doi:10.0000/unchecked", Reason.NO_TEXT),),
    )
    checked = source_evidence(
        SOURCE,
        SourceLabel.ENTAILS,
        SourceLabel.ENTAILS,
        [_candidate("p-a-0", 0, "Method A outperforms method B")],
        [_pair("p-a-0", AgreementLabel.ENTAILS, 0, "Method A outperforms method B on X.")],
        (),
    )
    assert checked is not None
    entry = ledger_entry(
        CLAIM,
        verdict,
        [checked, *unchecked_evidence(verdict)],
        check_id="k-000221",
        checked_at="2026-12-01T10:00:00Z",
        sources=[SOURCE, "doi:10.0000/unchecked"],
        audit_sample=False,
    )
    unchecked = entry.evidence[1]
    assert unchecked.model_dump(mode="json") == {
        "evidence_type": "unchecked_source",
        "source_id": "doi:10.0000/unchecked",
        "reason": "no_text",
    }
    ClaimLedgerEntry.validate_document(json.loads(entry.to_json()), "entry")


@pytest.mark.parametrize("reason", ["citation_not_supporting", "overgeneralisation", "maybe"])
def test_an_unchecked_source_takes_only_a_step_failure_as_its_reason(reason: str) -> None:
    document = json.loads(
        (Path(__file__).resolve().parents[1] / "fixtures" / "claim_ledger" / "valid"
         / "literature_verified_with_an_unchecked_source.json").read_text(encoding="utf-8")
    )  # fmt: skip
    document["evidence"][1]["reason"] = reason
    with pytest.raises(ContractValidationError):
        ClaimLedgerEntry.validate_document(document, "entry")
