"""S6, the decision rules of RFC-001 sections 4 and 5, as pure functions (M2-13).

`decide_source` gives one cited source's status in RFC-001's fixed order,
and the first rule that matches ends it:

1. **Step failures.** `no_source`, `no_text` and `no_evidence_found` give
   `insufficient_evidence`; `second_assessor_unavailable` gives
   `unverified` (section 3).
2. **Conflict within the source.** If either assessor labels the source
   `conflicting`, it is `insufficient_evidence` with
   `conflict_within_source`, for a human.
3. **A critical scope flag.** The source is `insufficient_evidence` for a
   human, with the flag in `reasons`.
4. **The agreement matrix** of S3's and S5's labels (`MATRIX`). Where the
   two disagree and the source is left `insufficient_evidence`, the reason
   is `assessor_disagreement`; where they give `partially_supported`, it is
   `partial_support`.
5. **Major and minor flags.** A major flag downgrades `verified` to
   `partially_supported`; a minor flag changes no status. Every flag is
   recorded in `reasons`, and flags never upgrade a status.

`combine` then combines the sources by section 5 and sets the confidence:

- **No source.** No cited source is `insufficient_evidence` with
  `no_source`.
- **A failed reference.** A cited reference that failed the citation
  existence check (ADR-0016) makes the claim `unverified`, whatever else.
- **Conflict across sources.** Support (`verified` or
  `partially_supported`) beside `contradicted` is `insufficient_evidence`
  with `conflict_across_sources`, for a human.
- **Support only.** Support beside unsettled sources follows the weakest
  supporting status, and each unsettled source gives
  `citation_not_supporting`.
- **Unchecked sources.** A source that could not be checked (`no_text`,
  `no_evidence_found`, `second_assessor_unavailable`) beside a supporting
  one leaves the claim its support, at confidence at most `medium`; it is
  listed with its reason (`unchecked_sources`), not as a citation that
  fails to support (RFC-001 section 5, amended 1 Dec 2026).
- **Unverified.** With no supporting source, an `unverified` source, for
  which the second assessor was unavailable, makes the claim `unverified`.
- **Contradicted.** A contradiction beside unsettled sources is
  `contradicted`.
- **Unsettled only.** Otherwise the claim is `insufficient_evidence`.

A quantitative claim with any `degraded` evidence goes to a human with
`degraded_source_text` (RFC-001 S2). The confidence is `high` for a
`verified` claim whose supporting sources are full text of `clean` or
`good` quality with no flag, `medium` for any other `verified` claim, and
`low` otherwise. The 5% audit sample is drawn in `utux.verification.record`.
"""

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from utux.schemas.claim_ledger import (
    STEP_FAILURES,
    AgreementLabel,
    CheckedText,
    ClaimKind,
    ClaimStatus,
    Confidence,
    ExtractionQuality,
    Reason,
    ScopeFlagEntry,
    Severity,
    SourceLabel,
)

STEP_FAILURE_STATUS: Mapping[Reason, ClaimStatus] = {
    Reason.NO_SOURCE: ClaimStatus.INSUFFICIENT_EVIDENCE,
    Reason.NO_TEXT: ClaimStatus.INSUFFICIENT_EVIDENCE,
    Reason.NO_EVIDENCE_FOUND: ClaimStatus.INSUFFICIENT_EVIDENCE,
    Reason.SECOND_ASSESSOR_UNAVAILABLE: ClaimStatus.UNVERIFIED,
}
"""The status of each step failure (RFC-001 section 3)."""

_E, _P, _N, _C = (
    AgreementLabel.ENTAILS,
    AgreementLabel.PARTIAL,
    AgreementLabel.NEUTRAL,
    AgreementLabel.CONTRADICTS,
)
_V, _PS, _CO, _IE = (
    ClaimStatus.VERIFIED,
    ClaimStatus.PARTIALLY_SUPPORTED,
    ClaimStatus.CONTRADICTED,
    ClaimStatus.INSUFFICIENT_EVIDENCE,
)

MATRIX: Mapping[tuple[AgreementLabel, AgreementLabel], tuple[ClaimStatus, bool]] = {
    (_E, _E): (_V, False), (_E, _P): (_PS, False), (_E, _N): (_IE, False), (_E, _C): (_IE, True),
    (_P, _E): (_PS, False), (_P, _P): (_PS, False), (_P, _N): (_IE, False), (_P, _C): (_IE, True),
    (_N, _E): (_IE, False), (_N, _P): (_IE, False), (_N, _N): (_IE, False), (_N, _C): (_IE, True),
    (_C, _E): (_IE, True), (_C, _P): (_IE, True), (_C, _N): (_IE, True), (_C, _C): (_CO, False),
}  # fmt: skip
"""The agreement matrix of RFC-001 section 4: rows S3, columns S5, to status and human review."""

_SUPPORT = frozenset({ClaimStatus.VERIFIED, ClaimStatus.PARTIALLY_SUPPORTED})
_GOOD_TEXT = frozenset({ExtractionQuality.CLEAN, ExtractionQuality.GOOD})


@dataclass(frozen=True)
class SourceInput:
    """What S6 knows about one cited source after S2 to S5."""

    source_id: str
    failure: Reason | None
    primary: SourceLabel | None
    secondary: SourceLabel | None
    flags: tuple[ScopeFlagEntry, ...] = ()
    checked_text: CheckedText | None = None
    extraction_quality: ExtractionQuality | None = None


@dataclass(frozen=True)
class SourceVerdict:
    """One source's status, whether a human must see it, and why."""

    source_id: str
    status: ClaimStatus
    needs_human: bool
    reasons: tuple[Reason, ...]


@dataclass(frozen=True)
class ClaimVerdict:
    """The claim's status, confidence, human review and reasons, from its sources."""

    status: ClaimStatus
    confidence: Confidence
    needs_human: bool
    reasons: tuple[Reason, ...]
    citations_not_supporting: tuple[str, ...] = field(default=())
    unchecked_sources: tuple[tuple[str, Reason], ...] = field(default=())


def _ordered(reasons: Iterable[Reason]) -> tuple[Reason, ...]:
    found = set(reasons)
    return tuple(r for r in Reason if r in found)


def decide_source(source: SourceInput) -> SourceVerdict:
    """One source's verdict, by the order of evaluation of RFC-001 section 4.

    Raises:
        ValueError: A label is missing and no step failure explains it.
    """
    sid = source.source_id
    if source.failure is not None:
        status = STEP_FAILURE_STATUS[source.failure]
        return SourceVerdict(sid, status, False, (source.failure,))
    if source.primary is None or source.secondary is None:
        raise ValueError(f"{sid}: a label is missing without a step failure")
    if SourceLabel.CONFLICTING in (source.primary, source.secondary):
        return SourceVerdict(sid, _IE, True, (Reason.CONFLICT_WITHIN_SOURCE,))
    flags = [Reason(f.flag.value) for f in source.flags]
    severities = {f.severity for f in source.flags}
    if Severity.CRITICAL in severities:
        return SourceVerdict(sid, _IE, True, _ordered(flags))
    primary, secondary = (
        AgreementLabel(source.primary.value),
        AgreementLabel(source.secondary.value),
    )
    status, needs_human = MATRIX[(primary, secondary)]
    reasons = list(flags)
    if primary is not secondary and status is _IE:
        reasons.append(Reason.ASSESSOR_DISAGREEMENT)
    if status is _PS:
        reasons.append(Reason.PARTIAL_SUPPORT)
    if Severity.MAJOR in severities and status is _V:
        status = _PS
    return SourceVerdict(sid, status, needs_human, _ordered(reasons))


def _confidence(
    status: ClaimStatus, verdicts: Sequence[SourceVerdict], inputs: Mapping[str, SourceInput]
) -> Confidence:
    if status is not ClaimStatus.VERIFIED:
        return Confidence.LOW
    for verdict in verdicts:
        if verdict.status not in _SUPPORT:
            continue
        source = inputs.get(verdict.source_id)
        if (
            source is None
            or source.flags
            or source.checked_text is not CheckedText.FULL_TEXT
            or source.extraction_quality not in _GOOD_TEXT
        ):
            return Confidence.MEDIUM
    return Confidence.HIGH


def combine(
    kind: ClaimKind,
    verdicts: Sequence[SourceVerdict],
    inputs: Sequence[SourceInput],
    *,
    failed_references: Collection[str] = (),
) -> ClaimVerdict:
    """The claim's verdict from its sources' verdicts (RFC-001 section 5, amended).

    `failed_references` are the cited references that failed the citation
    existence check (ADR-0016): any one makes the claim `unverified`.
    """
    if not verdicts:
        return ClaimVerdict(_IE, Confidence.LOW, False, (Reason.NO_SOURCE,))
    by_id = {s.source_id: s for s in inputs}
    reasons = [r for v in verdicts for r in v.reasons]
    needs_human = any(v.needs_human for v in verdicts)
    unchecked = tuple(
        (v.source_id, by_id[v.source_id].failure)
        for v in verdicts
        if v.source_id in by_id and by_id[v.source_id].failure in STEP_FAILURES
    )
    unchecked_ids = {source_id for source_id, _ in unchecked}
    statuses = {v.status for v in verdicts}
    not_supporting: tuple[str, ...] = ()
    if any(v.source_id in set(failed_references) for v in verdicts):
        status = ClaimStatus.UNVERIFIED
        reasons.append(Reason.REFERENCE_FAILED)
    elif statuses & _SUPPORT and _CO in statuses:
        status, needs_human = _IE, True
        reasons.append(Reason.CONFLICT_ACROSS_SOURCES)
    elif statuses & _SUPPORT:
        status = _PS if _PS in statuses else _V
        not_supporting = tuple(
            v.source_id
            for v in verdicts
            if v.status not in _SUPPORT and v.source_id not in unchecked_ids
        )
        if not_supporting:
            reasons.append(Reason.CITATION_NOT_SUPPORTING)
    elif ClaimStatus.UNVERIFIED in statuses:
        status = ClaimStatus.UNVERIFIED
    elif _CO in statuses:
        status = _CO
    else:
        status = _IE
    if kind is ClaimKind.QUANTITATIVE and any(
        s.extraction_quality is ExtractionQuality.DEGRADED for s in inputs
    ):
        needs_human = True
        reasons.append(Reason.DEGRADED_SOURCE_TEXT)
    confidence = _confidence(status, verdicts, by_id)
    if unchecked and confidence is Confidence.HIGH:
        # An unchecked source caps the support at medium (amended 1 Dec 2026).
        confidence = Confidence.MEDIUM
    return ClaimVerdict(
        status=status,
        confidence=confidence,
        needs_human=needs_human,
        reasons=tuple(dict.fromkeys(reasons)),
        citations_not_supporting=not_supporting,
        unchecked_sources=tuple((sid, reason) for sid, reason in unchecked if reason is not None),
    )
