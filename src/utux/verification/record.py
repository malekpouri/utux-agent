"""S6's record: the ledger entry, the trace, re-verification and the audit sample (M2-13).

- **The ledger entry** of RFC-001 section 6 (`ledger_entry`). Each cited
  source with checked evidence gives one evidence entry, with the quote
  that decides its primary label; for a `conflicting` source, the
  contradicting passage.
- **The trace** of one check, `verification/<claim_id>/<check_id>.json`
  (`VerificationTrace`), written once (`write_trace`). It holds:
  - the inputs that decide whether a re-check is needed;
  - every model call with its prompt version, model id and raw output, as
    `RecordingCaller` keeps them;
  - the steps' outputs: retrieval results, filled slot templates and the
    others;
  - whether the claim was drawn for the audit.
- **Re-verification (RFC-001 section 7).** A change of the claim's text or
  its sources (`claim_hash`), of a stored source text, of the protocol or
  of any step's prompt version discards a stored verdict. A change of
  model id alone keeps it and is reported (`reverification`).
  `discard_verdict` returns the claim to `unverified`.
- **The audit sample.** A `verified` claim is drawn for human review when a
  hash of its claim hash and check id falls under the project's share, 5%
  by default (`in_audit_sample`). The draw is fixed by those two values,
  and is recorded in the trace, not in `reasons`.
- **The `verification_result` event** of the support check
  (`support_event`), whose keys and rules are defined here (plan rule 13).
"""

import hashlib
import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar

from pydantic import Field, StrictBool

from utux.interfaces.model_provider import ModelRequest, ModelResponse
from utux.interfaces.tool_provider import JsonValue
from utux.schemas.base import ContractDocument, ContractPart
from utux.schemas.claim_ledger import (
    AgreementLabel,
    CheckId,
    ClaimLedgerEntry,
    ClaimStatus,
    Confidence,
    Reason,
    ScopeFlagEntry,
    SourceEvidence,
    SourceLabel,
    UncheckedSourceEvidence,
)
from utux.schemas.common import ClaimId, NonEmptyText, Sha256Hash, UtcTimestamp
from utux.schemas.event import EventStatus, EventType, NewEvent
from utux.verification.claims import ExtractedClaim, ModelCaller
from utux.verification.decide import ClaimVerdict
from utux.verification.evidence import EvidenceCandidate
from utux.verification.semantic import PairLabel
from utux.workspace.atomic import atomic_write_text

CHECK = "support_check@1"
"""The check and its protocol version, as the ledger's `verified_by` names it."""

SUPPORT_CHECK = "claim_support"
"""The `check` of the support check's `verification_result` event."""

ACTOR = "system:utux"
TRACE_DIRECTORY = "verification"


def claim_hash(text: str, source_ids: Iterable[str]) -> str:
    """The hash of a claim's text and its sorted source ids, as canonical JSON."""
    canonical = json.dumps(
        {"sources": sorted(set(source_ids)), "text": text}, sort_keys=True, separators=(",", ":")
    )
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def trace_path(claim_id: str, check_id: str) -> str:
    """Where the trace of one check of a claim is stored, in the project."""
    return f"{TRACE_DIRECTORY}/{claim_id}/{check_id}.json"


# Re-verification ---------------------------------------------------------------------------------


class TraceInputs(ContractPart):
    """What a verdict rests on; a change of any but `models` discards it."""

    protocol: NonEmptyText
    claim_hash: Sha256Hash
    source_text_hashes: dict[str, Sha256Hash]
    prompt_versions: dict[str, NonEmptyText]
    models: dict[str, NonEmptyText]


@dataclass(frozen=True)
class Reverification:
    """Whether a stored verdict is discarded, why, and which steps' models changed."""

    discard: bool
    reasons: tuple[str, ...] = ()
    models_changed: tuple[str, ...] = ()


def reverification(stored: TraceInputs, current: TraceInputs) -> Reverification:
    """Compare a stored verdict's inputs with the current ones (RFC-001 section 7)."""
    reasons = [
        reason
        for reason, changed in (
            ("claim_changed", stored.claim_hash != current.claim_hash),
            ("source_text_changed", stored.source_text_hashes != current.source_text_hashes),
            ("protocol_changed", stored.protocol != current.protocol),
            ("prompt_changed", stored.prompt_versions != current.prompt_versions),
        )
        if changed
    ]
    models = sorted(
        step
        for step in set(stored.models) | set(current.models)
        if stored.models.get(step) != current.models.get(step)
    )
    return Reverification(bool(reasons), tuple(reasons), tuple(models))


# The trace ---------------------------------------------------------------------------------------


class TraceCall(ContractPart):
    """One model call of a check, with its raw output."""

    actor: NonEmptyText
    prompt_version: NonEmptyText | None
    model: NonEmptyText
    raw_output: str
    retry_reason: NonEmptyText | None


class VerificationTrace(ContractDocument):
    """The full record of one check of one claim (RFC-001 section 6)."""

    SCHEMA_VERSION: ClassVar[int] = 1

    claim_id: ClaimId
    check_id: CheckId
    checked_at: UtcTimestamp
    inputs: TraceInputs
    calls: tuple[TraceCall, ...]
    steps: dict[str, JsonValue] = Field(default_factory=dict)
    audit_sample: StrictBool


class RecordingCaller:
    """A model caller that keeps every call's raw output for the trace."""

    def __init__(self, inner: ModelCaller) -> None:
        self._inner = inner
        self.calls: list[TraceCall] = []

    def call(
        self,
        request: ModelRequest,
        *,
        actor: str,
        prompt_version: str | None,
        retry_reason: str | None = None,
    ) -> ModelResponse:
        """Make the call through the inner caller and keep its answer."""
        response = self._inner.call(
            request, actor=actor, prompt_version=prompt_version, retry_reason=retry_reason
        )
        self.calls.append(
            TraceCall(
                actor=actor,
                prompt_version=prompt_version,
                model=request.model,
                raw_output=response.content,
                retry_reason=retry_reason,
            )
        )
        return response


def write_trace(project: Path, trace: VerificationTrace) -> str:
    """Write a check's trace once, atomically, and return its path in the project.

    Raises:
        FileExistsError: The check already has a trace; a trace is never
            written over.
    """
    relative = trace_path(trace.claim_id, trace.check_id)
    path = project / relative
    if path.exists():
        raise FileExistsError(f"{relative} exists; a check's trace is written once")
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, trace.to_json())
    return relative


# The ledger entry --------------------------------------------------------------------------------


def source_evidence(
    source_id: str,
    primary: SourceLabel,
    secondary: SourceLabel | None,
    candidates: Sequence[EvidenceCandidate],
    pairs: Sequence[PairLabel],
    flags: tuple[ScopeFlagEntry, ...],
) -> SourceEvidence | None:
    """One source's evidence entry, with the quote that decides its primary label.

    For a `conflicting` source the quote is the contradicting passage's. The
    quote is S2's checked quote in that passage, else S3's checked sentence.
    A source with no labelled passage has no entry.
    """
    mine = [p for p in pairs if p.source_id == source_id]
    if not mine:
        return None
    wanted = (
        AgreementLabel.CONTRADICTS
        if primary is SourceLabel.CONFLICTING
        else AgreementLabel(primary.value)
    )
    pair = next((p for p in mine if p.label is wanted), mine[0])
    quotes = sorted(
        (c for c in candidates if (c.source_id, c.passage_id) == (source_id, pair.passage_id)),
        key=lambda c: c.offsets,
    )
    any_candidate = next((c for c in candidates if c.source_id == source_id), None)
    if any_candidate is None:
        return None
    offsets, quote = (
        (quotes[0].offsets, quotes[0].quote)
        if quotes
        else (
            pair.sentence_offsets,
            pair.sentence,
        )
    )
    return SourceEvidence(
        evidence_type="source",
        source_id=source_id,
        passage_id=pair.passage_id,
        offsets=offsets,
        quote=quote,
        checked_text=any_candidate.checked_text,
        extraction_quality=any_candidate.extraction_quality,
        primary_label=primary,
        secondary_label=secondary,
        scope_flags=flags,
    )


def unchecked_evidence(verdict: ClaimVerdict) -> list[UncheckedSourceEvidence]:
    """An evidence entry for each source the check could not check, with its reason."""
    return [
        UncheckedSourceEvidence(evidence_type="unchecked_source", source_id=sid, reason=reason)
        for sid, reason in verdict.unchecked_sources
    ]


def ledger_entry(
    claim: ExtractedClaim,
    verdict: ClaimVerdict,
    evidence: Sequence[SourceEvidence | UncheckedSourceEvidence],
    *,
    check_id: str,
    checked_at: str,
    sources: Sequence[str],
    audit_sample: bool,
) -> ClaimLedgerEntry:
    """The ledger line of a checked literature claim (RFC-001 section 6).

    A `verified` claim drawn for the audit goes to a human; the draw is no
    reason of the verdict and is recorded in the trace.
    """
    audited = audit_sample and verdict.status is ClaimStatus.VERIFIED
    return ClaimLedgerEntry.validate_document(
        {
            "schema_version": ClaimLedgerEntry.SCHEMA_VERSION,
            "id": claim.claim_id,
            "type": "literature",
            "kind": claim.kind.value,
            "text": claim.text,
            "span": claim.span.model_dump(mode="json"),
            "status": verdict.status.value,
            "confidence": verdict.confidence.value,
            "needs_human": verdict.needs_human or audited,
            "reasons": [r.value for r in verdict.reasons],
            "evidence": [e.model_dump(mode="json") for e in evidence],
            "verified_by": [CHECK],
            "check_id": check_id,
            "trace": trace_path(claim.claim_id, check_id),
            "claim_hash": claim_hash(claim.text, sources),
            "checked_at": checked_at,
            "human": None,
        },
        f"ledger entry {claim.claim_id}",
    )


def discard_verdict(entry: ClaimLedgerEntry) -> ClaimLedgerEntry:
    """The claim returned to `unverified`, its stored verdict discarded (RFC-001 section 7)."""
    document = entry.model_dump(mode="json")
    document.update(
        {
            "status": ClaimStatus.UNVERIFIED.value,
            "confidence": Confidence.LOW.value,
            "needs_human": False,
            "reasons": [],
            "evidence": [],
            "verified_by": [],
            "check_id": None,
            "trace": None,
            "checked_at": None,
            "human": None,
        }
    )
    return ClaimLedgerEntry.validate_document(document, f"ledger entry {entry.id}")


# The audit sample and the event ------------------------------------------------------------------


def in_audit_sample(claim_hash_value: str, check_id: str, share: float) -> bool:
    """Whether a claim is drawn for the audit, fixed by its claim hash and check id."""
    digest = hashlib.sha256(f"{claim_hash_value}|{check_id}".encode()).digest()
    return int.from_bytes(digest[:8], "big") / 2**64 < share


def support_event(
    claim_id: str, status: ClaimStatus, reasons: Sequence[Reason], check_id: str
) -> NewEvent:
    """The `verification_result` of one claim's support check (plan rule 13).

    `outcome` is the claim's status, `reasons` its reason codes separated by
    single spaces or null, and `resolved_by` the check id.
    """
    return NewEvent(
        actor=ACTOR,
        type=EventType.VERIFICATION_RESULT,
        status=EventStatus.OK,
        data={
            "check": SUPPORT_CHECK,
            "reference": claim_id,
            "outcome": status.value,
            "reasons": " ".join(r.value for r in reasons) or None,
            "resolved_by": check_id,
        },
    )
