"""M2-13: S6's decision rules (RFC-001 sections 4 and 5), as pure functions, table-driven.

Every cell of the agreement matrix, every flag severity, every conflict case
of section 5 and every failure reason, written out from the RFC's tables.
"""

import pytest

from utux.schemas.claim_ledger import (
    AgreementLabel,
    CheckedText,
    ClaimKind,
    ClaimStatus,
    Confidence,
    ExtractionQuality,
    Reason,
    ScopeFlag,
    ScopeFlagEntry,
    SourceLabel,
)
from utux.verification.decide import (
    MATRIX,
    STEP_FAILURE_STATUS,
    ClaimVerdict,
    SourceInput,
    SourceVerdict,
    combine,
    decide_source,
)

E, P, N, C, X = (
    SourceLabel.ENTAILS,
    SourceLabel.PARTIAL,
    SourceLabel.NEUTRAL,
    SourceLabel.CONTRADICTS,
    SourceLabel.CONFLICTING,
)
V, PS, CO, IE, UV = (
    ClaimStatus.VERIFIED,
    ClaimStatus.PARTIALLY_SUPPORTED,
    ClaimStatus.CONTRADICTED,
    ClaimStatus.INSUFFICIENT_EVIDENCE,
    ClaimStatus.UNVERIFIED,
)


def _flag(flag: ScopeFlag) -> ScopeFlagEntry:
    from utux.schemas.claim_ledger import FLAG_SEVERITY

    return ScopeFlagEntry(
        flag=flag, severity=FLAG_SEVERITY[flag], claim_slot="c", evidence_slot="e"
    )


def _source(
    primary: SourceLabel | None = E,
    secondary: SourceLabel | None = E,
    *,
    failure: Reason | None = None,
    flags: tuple[ScopeFlag, ...] = (),
    checked_text: CheckedText = CheckedText.FULL_TEXT,
    quality: ExtractionQuality = ExtractionQuality.CLEAN,
    source_id: str = "doi:10.0000/a",
) -> SourceInput:
    return SourceInput(
        source_id=source_id,
        failure=failure,
        primary=primary,
        secondary=secondary,
        flags=tuple(_flag(f) for f in flags),
        checked_text=checked_text,
        extraction_quality=quality,
    )


# The agreement matrix: every cell (RFC-001 section 4) --------------------------------------------

CELLS = {
    (E, E): (V, False), (E, P): (PS, False), (E, N): (IE, False), (E, C): (IE, True),
    (P, E): (PS, False), (P, P): (PS, False), (P, N): (IE, False), (P, C): (IE, True),
    (N, E): (IE, False), (N, P): (IE, False), (N, N): (IE, False), (N, C): (IE, True),
    (C, E): (IE, True), (C, P): (IE, True), (C, N): (IE, True), (C, C): (CO, False),
}  # fmt: skip


@pytest.mark.parametrize(("labels", "expected"), CELLS.items(), ids=lambda x: str(x))
def test_every_cell_of_the_agreement_matrix(
    labels: tuple[SourceLabel, SourceLabel], expected: tuple[ClaimStatus, bool]
) -> None:
    primary, secondary = labels
    verdict = decide_source(_source(primary, secondary))
    assert (verdict.status, verdict.needs_human) == expected
    assert MATRIX[(AgreementLabel(primary.value), AgreementLabel(secondary.value))] == expected
    # Disagreement that leaves the claim unsettled is named.
    disagree = primary is not secondary and verdict.status is IE
    assert (Reason.ASSESSOR_DISAGREEMENT in verdict.reasons) is disagree


# Step failures, before everything (rule 1) -------------------------------------------------------


@pytest.mark.parametrize(
    ("failure", "status"),
    [
        (Reason.NO_SOURCE, IE),
        (Reason.NO_TEXT, IE),
        (Reason.NO_EVIDENCE_FOUND, IE),
        (Reason.SECOND_ASSESSOR_UNAVAILABLE, UV),
    ],
)
def test_every_step_failure_gives_its_status(failure: Reason, status: ClaimStatus) -> None:
    assert STEP_FAILURE_STATUS[failure] is status
    # Even with labels and a critical flag, the failure comes first.
    verdict = decide_source(_source(C, C, failure=failure, flags=(ScopeFlag.DIRECTION_MISMATCH,)))
    assert (verdict.status, verdict.reasons, verdict.needs_human) == (status, (failure,), False)


def test_a_missing_second_label_without_a_failure_is_refused() -> None:
    with pytest.raises(ValueError, match="label"):
        decide_source(_source(E, None))


# Conflict within a source (rule 2), before flags and the matrix ----------------------------------


@pytest.mark.parametrize(("primary", "secondary"), [(X, E), (E, X), (X, X), (X, C), (N, X)])
def test_a_conflicting_source_is_insufficient_and_goes_to_a_human(
    primary: SourceLabel, secondary: SourceLabel
) -> None:
    verdict = decide_source(_source(primary, secondary, flags=(ScopeFlag.MISSING_COMPARATOR,)))
    assert (verdict.status, verdict.needs_human) == (IE, True)
    assert verdict.reasons == (Reason.CONFLICT_WITHIN_SOURCE,)


# Scope flags: every severity (rules 3 and 5) -----------------------------------------------------


@pytest.mark.parametrize(
    "flag", [ScopeFlag.DIRECTION_MISMATCH, ScopeFlag.CAUSAL_OVERREACH, ScopeFlag.MAGNITUDE_MISMATCH]
)
def test_a_critical_flag_is_insufficient_with_human_review_whatever_the_matrix(
    flag: ScopeFlag,
) -> None:
    for primary, secondary in ((E, E), (C, C), (E, P)):
        verdict = decide_source(_source(primary, secondary, flags=(flag,)))
        assert (verdict.status, verdict.needs_human) == (IE, True)
        assert Reason(flag.value) in verdict.reasons


@pytest.mark.parametrize("flag", [ScopeFlag.OVERGENERALISATION, ScopeFlag.METRIC_MISMATCH])
def test_a_major_flag_downgrades_verified_only(flag: ScopeFlag) -> None:
    assert decide_source(_source(E, E, flags=(flag,))).status is PS
    assert decide_source(_source(E, P, flags=(flag,))).status is PS
    assert decide_source(_source(C, C, flags=(flag,))).status is CO
    assert decide_source(_source(N, N, flags=(flag,))).status is IE
    assert Reason(flag.value) in decide_source(_source(E, E, flags=(flag,))).reasons


@pytest.mark.parametrize("flag", [ScopeFlag.CERTAINTY_ESCALATION, ScopeFlag.MISSING_COMPARATOR])
def test_a_minor_flag_changes_no_status(flag: ScopeFlag) -> None:
    for labels, (status, _) in CELLS.items():
        assert decide_source(_source(*labels, flags=(flag,))).status is status
    assert Reason(flag.value) in decide_source(_source(E, E, flags=(flag,))).reasons


def test_flags_never_upgrade_a_status() -> None:
    for labels, (status, _) in CELLS.items():
        for flag in ScopeFlag:
            got = decide_source(_source(*labels, flags=(flag,))).status
            order = [UV, IE, CO, PS, V]
            if status is not CO:
                assert order.index(got) <= order.index(status), (labels, flag)


# Combining sources (RFC-001 section 5) and confidence --------------------------------------------


def _v(status: ClaimStatus, *reasons: Reason, human: bool = False, sid: str = "a") -> SourceVerdict:
    return SourceVerdict(
        source_id=f"doi:10.0000/{sid}", status=status, needs_human=human, reasons=tuple(reasons)
    )


def _combine(*verdicts: SourceVerdict, inputs: tuple[SourceInput, ...] = ()) -> ClaimVerdict:
    return combine(
        ClaimKind.FINDING,
        verdicts,
        inputs or tuple(_source(source_id=v.source_id) for v in verdicts),
    )


def test_no_cited_source_is_insufficient_with_no_source() -> None:
    verdict = combine(ClaimKind.FINDING, (), ())
    assert (verdict.status, verdict.reasons) == (IE, (Reason.NO_SOURCE,))


def test_all_supporting_sources_give_the_weakest() -> None:
    assert _combine(_v(V, sid="a"), _v(V, sid="b")).status is V
    assert _combine(_v(V, sid="a"), _v(PS, sid="b")).status is PS


def test_support_beside_neutral_follows_the_support_and_flags_the_citation() -> None:
    verdict = _combine(_v(V, sid="a"), _v(IE, sid="b"))
    assert verdict.status is V
    assert Reason.CITATION_NOT_SUPPORTING in verdict.reasons
    assert verdict.citations_not_supporting == ("doi:10.0000/b",)


def test_support_beside_a_contradiction_is_a_conflict_across_sources() -> None:
    verdict = _combine(_v(V, sid="a"), _v(CO, sid="b"))
    assert (verdict.status, verdict.needs_human) == (IE, True)
    assert Reason.CONFLICT_ACROSS_SOURCES in verdict.reasons


def test_a_contradiction_beside_unsettled_sources_is_contradicted() -> None:
    assert _combine(_v(CO, sid="a"), _v(IE, sid="b")).status is CO


def test_unsettled_sources_only_are_insufficient() -> None:
    verdict = _combine(_v(IE, Reason.NO_TEXT, sid="a"), _v(IE, Reason.NO_EVIDENCE_FOUND, sid="b"))
    assert verdict.status is IE
    assert verdict.reasons == (Reason.NO_TEXT, Reason.NO_EVIDENCE_FOUND)


# Unchecked sources and failed references (maintainer, PR #76 review) ------------------------


def _unchecked(reason: Reason, sid: str) -> tuple[SourceVerdict, SourceInput]:
    source = _source(None, None, failure=reason, source_id=f"doi:10.0000/{sid}")
    return decide_source(source), source


@pytest.mark.parametrize(
    "reason", [Reason.NO_TEXT, Reason.NO_EVIDENCE_FOUND, Reason.SECOND_ASSESSOR_UNAVAILABLE]
)
def test_an_unchecked_source_beside_a_verifying_one_keeps_verified_at_medium(
    reason: Reason,
) -> None:
    # Before the review, an unavailable assessor on any source blocked verified.
    verdict, source = _unchecked(reason, "b")
    claim = combine(
        ClaimKind.FINDING, (_v(V, sid="a"), verdict), (_source(source_id="doi:10.0000/a"), source)
    )
    assert (claim.status, claim.confidence) == (V, Confidence.MEDIUM)
    assert claim.unchecked_sources == (("doi:10.0000/b", reason),)
    assert reason in claim.reasons
    # An unchecked source is not a citation that fails to support the claim.
    assert Reason.CITATION_NOT_SUPPORTING not in claim.reasons
    assert claim.citations_not_supporting == ()


def test_an_unchecked_source_beside_partial_support_follows_the_support() -> None:
    verdict, source = _unchecked(Reason.SECOND_ASSESSOR_UNAVAILABLE, "b")
    claim = combine(
        ClaimKind.FINDING, (_v(PS, sid="a"), verdict), (_source(source_id="doi:10.0000/a"), source)
    )
    assert (claim.status, claim.confidence) == (PS, Confidence.LOW)


def test_without_a_supporting_source_an_unavailable_assessor_leaves_it_unverified() -> None:
    verdict, source = _unchecked(Reason.SECOND_ASSESSOR_UNAVAILABLE, "b")
    claim = combine(
        ClaimKind.FINDING, (_v(CO, sid="a"), verdict), (_source(source_id="doi:10.0000/a"), source)
    )
    assert claim.status is UV
    alone = combine(ClaimKind.FINDING, (verdict,), (source,))
    assert alone.status is UV
    assert alone.reasons == (Reason.SECOND_ASSESSOR_UNAVAILABLE,)


def test_a_reference_that_failed_the_existence_check_makes_the_claim_unverified() -> None:
    claim = combine(
        ClaimKind.FINDING,
        (_v(V, sid="a"), _v(V, sid="b")),
        (_source(source_id="doi:10.0000/a"), _source(source_id="doi:10.0000/b")),
        failed_references=("doi:10.0000/b",),
    )
    assert (claim.status, claim.confidence) == (UV, Confidence.LOW)


def test_a_source_that_needs_a_human_makes_the_claim_need_one() -> None:
    assert _combine(_v(IE, Reason.CONFLICT_WITHIN_SOURCE, human=True)).needs_human is True


def test_confidence_high_only_for_verified_full_clean_text_without_flags() -> None:
    assert _combine(_v(V)).confidence is Confidence.HIGH
    good = _source(quality=ExtractionQuality.GOOD)
    assert _combine(_v(V), inputs=(good,)).confidence is Confidence.HIGH


@pytest.mark.parametrize(
    "source",
    [
        _source(checked_text=CheckedText.ABSTRACT),
        _source(quality=ExtractionQuality.DEGRADED),
        _source(flags=(ScopeFlag.CERTAINTY_ESCALATION,)),
    ],
    ids=["abstract-only", "degraded", "minor flag"],
)
def test_confidence_medium_for_verified_with_a_limit(source: SourceInput) -> None:
    assert _combine(_v(V), inputs=(source,)).confidence is Confidence.MEDIUM


@pytest.mark.parametrize("status", [PS, CO, IE, UV])
def test_confidence_low_for_every_other_status(status: ClaimStatus) -> None:
    assert _combine(_v(status)).confidence is Confidence.LOW


def test_a_quantitative_claim_on_degraded_text_goes_to_a_human() -> None:
    degraded = _source(quality=ExtractionQuality.DEGRADED)
    verdict = combine(ClaimKind.QUANTITATIVE, (_v(V),), (degraded,))
    assert verdict.needs_human is True
    assert Reason.DEGRADED_SOURCE_TEXT in verdict.reasons
    assert combine(ClaimKind.FINDING, (_v(V),), (degraded,)).needs_human is False
