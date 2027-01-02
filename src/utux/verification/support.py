"""The support check end to end: S1 to S6 for text units and their sources (M2-14).

`verify_units` runs RFC-001's six steps on each text unit of a project and
records the result. It is the function `utux verify` (M2-16) and the pilot
call; it writes under the caller's project lock.

- **Routing.** Each step is a role, `verifier_s1` to `verifier_s5`, whose
  tier is `models.roles.<role>` in `utux.yaml` or else its default: light
  for S1 and S2, standard for S3 and S4, strong for S5. The tier's model
  comes from `models.tiers`. The family check of ADR-0021 runs on the
  models resolved for S3 and S5, and the run refuses to start when they
  share a family (maintainer, 2026-12-01). Each request asks for its
  model's output limit, `models.output_limits.<model>`, or else 4096
  tokens (maintainer, 2026-12-27).
- **Logged calls.** Every model call goes through the caller given, the
  project's `LoggedModelCaller` in a run, with the step's actor, prompt
  version and the run's id, so the data policy and the budget stop apply.
- **Early exit and the cache (RFC-001 section 7).** After S2, a claim
  without stored text or candidate passages goes straight to S6. A claim
  whose inputs (text, sources, stored texts, prompt versions) are those of
  its stored verdict is not checked again; a change of model id alone does
  not discard the verdict.
- **Nothing partial.** Each unit's traces are written to
  `.utux/staging/verify/` and moved into `verification/` only when the
  whole unit is done; the ledger is then rewritten at once, atomically, and
  the events follow. A crash or a budget stop in the middle of a unit
  leaves no trace and no ledger entry of it, and the next run starts from
  an empty staging area.
- **Failed references.** A claim that cites a reference which failed the
  existence check, or could not be resolved or fetched, is `unverified`,
  and no model is asked about it (spec section 8; maintainer, 2026-12-15).
- **Retracted works.** A claim that cites a retracted work is `unverified`
  with `retracted_source`, whatever S6 decides (ADR-0016, amended). The steps
  run as for any claim, so that a person sees the evidence and may accept it
  with `utux review`. A later run keeps that decision for as long as the
  claim, its sources and the retraction are the same.
- **Units and claims not checked.** A unit S1 cannot read twice, or one
  that cites a key the bibliography lacks, is listed in the run's record
  with its reason, with an `error` event; a claim whose step failed stays
  `unverified`. Either makes the run `incomplete`, and the summary says
  first how many units and claims were not checked (maintainer,
  2026-12-01).
- **The run's record** is `verification/runs/<run_id>.json`
  (`VerificationRun`): the routing, S5's families and how each was found,
  what was checked, cached and not checked, and the result.
"""

import dataclasses
import enum
import json
import os
import re
import shutil
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence, Set
from datetime import UTC, datetime
from pathlib import Path
from typing import ClassVar, Literal, Protocol

from pydantic import BaseModel, Field

from utux.errors import (
    BudgetExhaustedError,
    CitationKeyError,
    ClaimExtractionError,
    EvidenceLocalisationError,
    ModelCallRefusedError,
    ModelProviderConfigError,
    ModelProviderError,
    OutputLimitError,
    ScopeAssessmentError,
    SemanticAgreementError,
)
from utux.events.log import EventLog
from utux.interfaces.model_provider import ModelRequest, ModelResponse
from utux.interfaces.tool_provider import JsonValue
from utux.providers.profiles import models_for
from utux.schemas.base import ContractDocument, ContractPart
from utux.schemas.claim_ledger import (
    ClaimKind,
    ClaimLedgerEntry,
    ClaimStatus,
    ClaimType,
    Confidence,
    Reason,
    ScopeFlagEntry,
    SourceEvidence,
    SourceLabel,
    Span,
    UncheckedSourceEvidence,
)
from utux.schemas.common import ClaimId, NonEmptyText, Tier, UtcTimestamp
from utux.schemas.event import EventStatus, EventType, NewEvent
from utux.schemas.project_config import ProjectConfig, load_project_config
from utux.schemas.roles import VERIFIER_TIERS
from utux.sources.passages import split_passages
from utux.sources.store import StoredSource, read_source
from utux.verification.claims import (
    CLAIM_PROMPT,
    OUTPUT_LIMIT_REACHED,
    ExtractedClaim,
    ModelCaller,
    TextUnit,
    cited_sentences,
    extract_claims,
    output_limit,
)
from utux.verification.decide import ClaimVerdict, SourceInput, combine, decide_source
from utux.verification.evidence import EVIDENCE_PROMPT, Localisation, localise_evidence, retrieve
from utux.verification.independent import (
    INDEPENDENT_PROMPT,
    Independence,
    assess_independently,
    check_independence,
)
from utux.verification.record import (
    CHECK,
    TRACE_DIRECTORY,
    RecordingCaller,
    TraceInputs,
    VerificationTrace,
    claim_hash,
    in_audit_sample,
    ledger_entry,
    reverification,
    source_evidence,
    support_event,
    trace_path,
    unchecked_evidence,
)
from utux.verification.scope import SCOPE_PROMPT, assess_scope
from utux.verification.semantic import AGREEMENT_PROMPT, assess_agreement
from utux.workspace.atomic import atomic_write_text
from utux.workspace.layout import (
    CLAIM_LEDGER_FILE,
    CONFIG_FILE,
    EVENT_LOG_FILE,
    MANUSCRIPT_FILE,
    REVIEWS_FILE,
)
from utux.workspace.staleness import mark_current_stale, unusable_versions

ROLES = ("verifier_s1", "verifier_s2", "verifier_s3", "verifier_s4", "verifier_s5")
DEFAULT_TIERS: Mapping[str, Tier] = VERIFIER_TIERS
"""The default tier of each step's role (maintainer, 2026-12-01), from the role registry.

The steps never escalate: a re-ask stays at the step's tier (ADR-0025, M3-03)."""

PROMPTS: Mapping[str, str] = {
    "s1": CLAIM_PROMPT,
    "s2": EVIDENCE_PROMPT,
    "s3": AGREEMENT_PROMPT,
    "s4": SCOPE_PROMPT,
    "s5": INDEPENDENT_PROMPT,
}
RUN_DIRECTORY = f"{TRACE_DIRECTORY}/runs"
STAGING = ".utux/staging/verify"
SYSTEM_ACTOR = "system:utux"
CLAIM_EXTRACTION_FAILED = "claim_extraction_failed"
UNKNOWN_CITATION_KEY = "unknown_citation_key"

_STEP_ERRORS = (
    EvidenceLocalisationError,
    SemanticAgreementError,
    ScopeAssessmentError,
    OutputLimitError,
    ModelProviderError,
)


class RunCaller(Protocol):
    """The project's logged caller, as the support check uses it."""

    def call(
        self,
        request: ModelRequest,
        *,
        actor: str,
        prompt_version: str | None,
        run_id: str | None = None,
        retry_reason: str | None = None,
    ) -> ModelResponse:
        """Make one logged model call."""
        ...


@dataclasses.dataclass(frozen=True)
class Routing:
    """Each role's tier and model, and S3's and S5's families."""

    tiers: Mapping[str, Tier]
    models: Mapping[str, str]
    independence: Independence


def resolve_routing(config: ProjectConfig) -> Routing:
    """Each role's tier and model, with the family check on the resolved models.

    Raises:
        ModelProviderConfigError: A role's tier has no model in `models.tiers`.
        AssessorConfigError: S3's and S5's models share a family, or one's is
            unknown (ADR-0021).
    """
    own = models_for(config)
    tiers = {role: own.roles.get(role, DEFAULT_TIERS[role]) for role in ROLES}
    models: dict[str, str] = {}
    for role, tier in tiers.items():
        model = own.tiers.get(tier)
        if model is None:
            raise ModelProviderConfigError(
                f"no model is configured for the tier {tier.value} of the role {role} in "
                f"{CONFIG_FILE} (models.tiers)"
            )
        models[role] = model
    independence = check_independence(models["verifier_s3"], models["verifier_s5"], own.families)
    return Routing(tiers, models, independence)


# The run's record --------------------------------------------------------------------------


class UnitFailure(ContractPart):
    """A text unit that was not checked, and why.

    `text` is the statement and `problems` what was wrong with each answer
    of S1 (M3-10); both may be left out.
    """

    file: NonEmptyText
    start: int
    end: int
    reason: NonEmptyText
    text: NonEmptyText | None = None
    problems: tuple[NonEmptyText, ...] = ()


class ClaimFailure(ContractPart):
    """A claim left `unverified` because a step failed, and which."""

    claim_id: ClaimId
    step: NonEmptyText
    error_type: NonEmptyText


class VerificationRun(ContractDocument):
    """The record of one run of the support check (M2-14)."""

    SCHEMA_VERSION: ClassVar[int] = 1

    run_id: str = Field(pattern=r"^vr-[0-9]{6,}$")
    started_at: UtcTimestamp
    finished_at: UtcTimestamp
    routing: dict[str, dict[str, str]]
    independence: dict[str, JsonValue]
    units_checked: int = Field(ge=0)
    units_not_checked: tuple[UnitFailure, ...]
    files: tuple[NonEmptyText, ...] = ()
    """The files whose text the run was given (M3-10)."""
    claims: tuple[ClaimId, ...]
    claims_cached: tuple[ClaimId, ...]
    claims_not_checked: tuple[ClaimFailure, ...]
    result: Literal["complete", "incomplete"]
    stopped_by: NonEmptyText | None

    @property
    def path(self) -> str:
        """Where the record is stored, in the project."""
        return f"{RUN_DIRECTORY}/{self.run_id}.json"

    def summary_lines(self) -> list[str]:
        """The summary, which says first what was not checked."""
        lines: list[str] = []
        units = len(self.units_not_checked)
        if units:
            lines.append(
                f"{units} text unit was not checked."
                if units == 1
                else f"{units} text units were not checked."
            )
        claims = len(self.claims_not_checked)
        if claims:
            lines.append(
                f"{claims} claim was not checked."
                if claims == 1
                else f"{claims} claims were not checked."
            )
        if self.stopped_by is not None:
            lines.append(f"The run stopped: {self.stopped_by}.")
        if self.result == "incomplete":
            lines.append("Result: incomplete. Some text was not checked; see the run's record.")
        else:
            lines.append("Result: complete. Every text unit and claim was checked.")
        lines.append(
            f"Claims checked: {len(self.claims) - len(self.claims_cached)}; "
            f"from earlier checks: {len(self.claims_cached)}; text units: {self.units_checked}."
        )
        return lines


# Helpers -------------------------------------------------------------------------------------


def _now() -> datetime:
    return datetime.now(UTC)


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _json(value: object) -> JsonValue:
    """A plain JSON value of step outputs: models, dataclasses, enums, tuples."""
    if isinstance(value, BaseModel):
        return _json(value.model_dump(mode="json"))
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return _json({f.name: getattr(value, f.name) for f in dataclasses.fields(value)})
    if isinstance(value, enum.Enum):
        return _json(value.value)
    if isinstance(value, Mapping):
        return {str(k): _json(v) for k, v in value.items()}
    if isinstance(value, list | tuple | set | frozenset):
        return [_json(v) for v in value]
    if value is None or isinstance(value, str | int | float | bool):
        return value
    return str(value)


def _numbers(names: Collection[str], pattern: str) -> int:
    found = [int(m.group(1)) for n in names if (m := re.match(pattern, n))]
    return max(found, default=0)


class _WithRun:
    """Adds the run's id to every call of the steps."""

    def __init__(self, caller: RunCaller, run_id: str) -> None:
        self._caller = caller
        self._run_id = run_id

    def call(
        self,
        request: ModelRequest,
        *,
        actor: str,
        prompt_version: str | None,
        retry_reason: str | None = None,
    ) -> ModelResponse:
        return self._caller.call(
            request,
            actor=actor,
            prompt_version=prompt_version,
            run_id=self._run_id,
            retry_reason=retry_reason,
        )


@dataclasses.dataclass
class _State:
    project: Path
    config: ProjectConfig
    routing: Routing
    citations: Mapping[str, str]
    failed_references: Collection[str]
    retracted_sources: Collection[str]
    caller: _WithRun
    clock: Callable[[], datetime]
    ledger: dict[str, ClaimLedgerEntry]
    next_claim: int
    next_check: int


# One claim -------------------------------------------------------------------------------------


def _check_claim(
    state: _State, claim: ExtractedClaim, s1_calls: Sequence[object]
) -> tuple[ClaimLedgerEntry, VerificationTrace, ClaimFailure | None]:
    sources = [state.citations[key] for key in claim.cited_sources]
    # A reference that failed or could not be resolved has no stored source.
    stored = [
        read_source(state.project, sid)
        for sid in dict.fromkeys(sources)
        if sid not in state.failed_references
    ]
    models = state.routing.models
    inputs = TraceInputs(
        protocol=CHECK,
        claim_hash=claim_hash(claim.text, sources),
        source_text_hashes={
            s.record.source_id: s.record.text_hash for s in stored if s.record.text_hash is not None
        },
        prompt_versions=dict(PROMPTS),
        models={f"s{n}": models[f"verifier_s{n}"] for n in range(1, 6)},
    )
    check_id = f"k-{state.next_check:06d}"
    state.next_check += 1
    checked_at = _stamp(state.clock())
    recorder = RecordingCaller(state.caller)
    steps: dict[str, JsonValue] = {}
    failure: ClaimFailure | None = None
    evidence: list[SourceEvidence | UncheckedSourceEvidence] = []
    try:
        verdict, evidence = _run_steps(state, claim, stored, recorder, steps)
    except _STEP_ERRORS as error:
        step = str(steps.get("_step", "s2"))
        failure = ClaimFailure(claim_id=claim.claim_id, step=step, error_type=type(error).__name__)
        steps["failure"] = {"step": step, "error_type": type(error).__name__}
        verdict = ClaimVerdict(
            ClaimStatus.UNVERIFIED, Confidence.LOW, False, (Reason.CHECK_FAILED,)
        )
        evidence = []
    steps.pop("_step", None)
    audit = in_audit_sample(inputs.claim_hash, check_id, state.config.verification.audit_share)
    entry = ledger_entry(
        claim,
        verdict,
        evidence,
        check_id=check_id,
        checked_at=checked_at,
        sources=sources,
        audit_sample=audit,
    )
    trace = VerificationTrace(
        schema_version=VerificationTrace.SCHEMA_VERSION,
        claim_id=claim.claim_id,
        check_id=check_id,
        checked_at=checked_at,
        inputs=inputs,
        calls=(*s1_calls, *recorder.calls),  # type: ignore[arg-type]
        steps=steps,
        audit_sample=audit and verdict.status is ClaimStatus.VERIFIED,
    )
    return entry, trace, failure


def _run_steps(
    state: _State,
    claim: ExtractedClaim,
    stored: Sequence[StoredSource],
    caller: RecordingCaller,
    steps: dict[str, JsonValue],
) -> tuple[ClaimVerdict, list[SourceEvidence | UncheckedSourceEvidence]]:
    models = state.routing.models
    failed = set(state.failed_references)
    cited = dict.fromkeys(state.citations[key] for key in claim.cited_sources)
    failed_cited = [sid for sid in cited if sid in failed]
    unusable = _unusable(state, claim)
    if failed_cited:
        # Spec section 8: the claims of a reference that is not resolved are
        # unverified. No model is asked (maintainer, 2026-12-15).
        reasons = unusable or (Reason.REFERENCE_FAILED,)
        verdict = ClaimVerdict(ClaimStatus.UNVERIFIED, Confidence.LOW, False, reasons)
        steps["s6"] = _json({"failed_references": failed_cited, "claim": verdict})
        return verdict, []
    if set(unusable) - {Reason.RETRACTED_SOURCE}:
        # ADR-0026: nothing found from a stale search verifies a claim.
        verdict = ClaimVerdict(ClaimStatus.UNVERIFIED, Confidence.LOW, False, unusable)
        steps["s6"] = _json({"unusable_sources": [r.value for r in unusable], "claim": verdict})
        return verdict, []
    outcome = run_protocol(
        claim.text,
        claim.kind,
        stored,
        caller,
        models=models,
        families=models_for(state.config).families,
        steps=steps,
        failed_references=failed,
        output_limits=models_for(state.config).output_limits,
    )
    if unusable:
        # Only a person may accept a claim on a retracted work (ADR-0016, amended).
        reasons = (*outcome.verdict.reasons, Reason.RETRACTED_SOURCE)
        verdict = ClaimVerdict(ClaimStatus.UNVERIFIED, Confidence.LOW, True, reasons)
        steps["retraction"] = _json({"claim": verdict})
        return verdict, outcome.evidence
    return outcome.verdict, outcome.evidence


class ProtocolVariant(enum.StrEnum):
    """The steps run for a claim: the protocol, or a variant for a gold-set baseline.

    `S1_S3` and `SAME_MODEL` exist only for scoring on the gold set (RFC-002
    section 8, "Baselines for the protocol itself"; M2-17). The support check
    always runs `FULL`.
    """

    FULL = "full"
    S1_S3 = "s1_s3"
    """S2 and S3 only, no scope check and no second assessor. S6's rules take
    S3's label in place of S5's, with no flags (maintainer, 2026-12-16)."""
    SAME_MODEL = "same_model"
    """The full protocol with S3's model in S5, the one place the family check
    allows it (ADR-0021)."""


@dataclasses.dataclass(frozen=True)
class ProtocolOutcome:
    """What S2 to S6 gave for one claim, kept for scoring on the gold set (M2-17).

    Attributes:
        verdict: S6's verdict on the claim.
        evidence: The ledger's evidence entries.
        retrieved: S2's retrieved passage ids, by source id.
        localisation: S2's selection, or None when no source had text.
        primary: S3's label of each source that had evidence.
        secondary: S5's label of each source it assessed.
        flags: S4's flags of each source.
    """

    verdict: ClaimVerdict
    evidence: list[SourceEvidence | UncheckedSourceEvidence]
    retrieved: Mapping[str, list[str]] = dataclasses.field(default_factory=dict)
    localisation: Localisation | None = None
    primary: Mapping[str, SourceLabel] = dataclasses.field(default_factory=dict)
    secondary: Mapping[str, SourceLabel] = dataclasses.field(default_factory=dict)
    flags: Mapping[str, tuple[ScopeFlagEntry, ...]] = dataclasses.field(default_factory=dict)


def run_protocol(
    claim_text: str,
    kind: ClaimKind,
    stored: Sequence[StoredSource],
    caller: ModelCaller,
    *,
    models: Mapping[str, str],
    families: Mapping[str, str],
    steps: dict[str, JsonValue],
    failed_references: Collection[str] = frozenset(),
    variant: ProtocolVariant = ProtocolVariant.FULL,
    output_limits: Mapping[str, int] | None = None,
) -> ProtocolOutcome:
    """Run S2 to S6 for one claim against its stored sources, writing each step into `steps`.

    Each step asks for its model's limit in `output_limits`, by model id, or
    for the default (`output_limit`).

    `steps["_step"]` names the step running, so that a caller that catches a
    step's error can say which step failed. `variant` is for the gold-set
    baselines only (`ProtocolVariant`).

    Raises:
        EvidenceLocalisationError, SemanticAgreementError, ScopeAssessmentError,
        OutputLimitError, ModelProviderError: A step failed.
    """
    failed = set(failed_references)
    if not stored:
        verdict = combine(kind, (), ())
        steps["s6"] = _json({"claim": verdict})
        return ProtocolOutcome(verdict, [])
    steps["_step"] = "s2"
    retrieved = {
        s.record.source_id: [
            p.passage_id for p in retrieve(claim_text, s.text, s.record.stored_text)
        ]
        for s in stored
        if s.text is not None and s.record.stored_text is not None
    }

    def limit(role: str) -> int:
        return output_limit(models[role], output_limits)

    found = localise_evidence(
        claim_text,
        stored,
        caller,
        model=models["verifier_s2"],
        max_output_tokens=limit("verifier_s2"),
    )
    steps["s2"] = _json({"retrieved": retrieved, "localisation": found})
    with_evidence = {c.source_id for c in found.candidates}
    labels: dict[str, SourceLabel] = {}
    flags: dict[str, tuple[ScopeFlagEntry, ...]] = {}
    secondary: dict[str, SourceLabel] = {}
    pairs: Sequence[object] = ()
    if with_evidence:
        steps["_step"] = "s3"
        agreement = assess_agreement(
            claim_text,
            found.candidates,
            stored,
            caller,
            model=models["verifier_s3"],
            max_output_tokens=limit("verifier_s3"),
        )
        steps["s3"] = _json(agreement)
        labels = dict(agreement.sources)
        pairs = agreement.pairs
        if variant is not ProtocolVariant.S1_S3:
            steps["_step"] = "s4"
            texts = {
                (s.record.source_id, p.passage_id): p.text
                for s in stored
                if s.text is not None and s.record.stored_text is not None
                for p in split_passages(s.text, s.record.stored_text)
            }
            scope = assess_scope(
                claim_text,
                texts,
                agreement.pairs,
                caller,
                model=models["verifier_s4"],
                max_output_tokens=limit("verifier_s4"),
            )
            steps["s4"] = _json(scope)
            for scoped in scope.pairs:
                current = {e.flag: e for e in flags.get(scoped.source_id, ())}
                for flag_entry in scoped.flags:
                    current.setdefault(flag_entry.flag, flag_entry)
                flags[scoped.source_id] = tuple(current.values())
            steps["_step"] = "s5"
            independent = assess_independently(
                claim_text,
                stored,
                caller,
                model=models["verifier_s5"],
                s3_model=models["verifier_s3"],
                families=families,
                same_model_baseline=variant is ProtocolVariant.SAME_MODEL,
                max_output_tokens=limit("verifier_s5"),
            )
            steps["s5"] = _json(independent)
            secondary = {s.source_id: s.label for s in independent.sources}
    inputs: list[SourceInput] = []
    for source in stored:
        sid = source.record.source_id
        failure: Reason | None = None
        if source.text is None:
            failure = Reason.NO_TEXT
        elif sid not in with_evidence or sid not in labels:
            failure = Reason.NO_EVIDENCE_FOUND
        elif variant is not ProtocolVariant.S1_S3 and sid not in secondary:
            failure = Reason.SECOND_ASSESSOR_UNAVAILABLE
        inputs.append(
            SourceInput(
                source_id=sid,
                failure=failure,
                primary=None if failure else labels.get(sid),
                # The S1-to-S3 baseline puts S3's label in S5's place.
                secondary=None
                if failure
                else labels.get(sid)
                if variant is ProtocolVariant.S1_S3
                else secondary.get(sid),
                flags=flags.get(sid, ()),
                checked_text=source.record.stored_text,
                extraction_quality=source.record.extraction_quality,
            )
        )
    verdicts = [decide_source(i) for i in inputs]
    verdict = combine(kind, verdicts, inputs, failed_references=failed)
    steps["s6"] = _json({"sources": verdicts, "claim": verdict})
    evidence: list[SourceEvidence | UncheckedSourceEvidence] = []
    for source_input in inputs:
        if source_input.failure is None and source_input.primary is not None:
            entry = source_evidence(
                source_input.source_id,
                source_input.primary,
                source_input.secondary,
                found.candidates,
                pairs,  # type: ignore[arg-type]
                source_input.flags,
            )
            if entry is not None:
                evidence.append(entry)
    evidence += unchecked_evidence(verdict)
    return ProtocolOutcome(
        verdict,
        evidence,
        retrieved=retrieved,
        localisation=found,
        primary=labels,
        secondary=secondary,
        flags=flags,
    )


# The run ---------------------------------------------------------------------------------------


def read_ledger(project: Path) -> dict[str, ClaimLedgerEntry]:
    """The project's claim ledger by claim id; empty when there is none."""
    path = project / CLAIM_LEDGER_FILE
    if not path.exists():
        return {}
    entries = (
        ClaimLedgerEntry.from_json(line, CLAIM_LEDGER_FILE)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    )
    return {entry.id: entry for entry in entries}


def reasons_text(entry: ClaimLedgerEntry) -> str:
    """Why a claim is not verified, in words when its entry holds no reason.

    An entry written before `partial_support` existed has none. Only a
    `contradicted` claim may be said to differ from its source (M3-10).
    """
    if entry.reasons:
        return ", ".join(r.value for r in entry.reasons)
    if entry.status is ClaimStatus.CONTRADICTED:
        return "its source says otherwise"
    if entry.status is ClaimStatus.PARTIALLY_SUPPORTED:
        return Reason.PARTIAL_SUPPORT.value
    return "" if entry.status is ClaimStatus.VERIFIED else "no reason was recorded"


def _lines(entries: Iterable[ClaimLedgerEntry]) -> str:
    return "".join(
        json.dumps(entry.model_dump(mode="json"), ensure_ascii=False) + "\n" for entry in entries
    )


def _kept_reviews(project: Path) -> list[ClaimLedgerEntry]:
    path = project / REVIEWS_FILE
    if not path.exists():
        return []
    return [
        ClaimLedgerEntry.from_json(line, REVIEWS_FILE)
        for line in path.read_text(encoding="utf-8").split("\n")
        if line.strip()
    ]


def _same_review(entry: ClaimLedgerEntry, other: ClaimLedgerEntry | None) -> bool:
    """Whether two entries hold one review; the place of the claim may have moved."""
    return other is not None and (entry.id, entry.check_id, entry.claim_hash, entry.human) == (
        other.id,
        other.check_id,
        other.claim_hash,
        other.human,
    )


def past_reviews(project: Path) -> tuple[ClaimLedgerEntry, ...]:
    """The reviewed claims, as the person judged them, that the ledger no longer holds.

    None of them backs anything: they are kept so that no review is lost.
    """
    ledger = read_ledger(project)
    return tuple(e for e in _kept_reviews(project) if not _same_review(e, ledger.get(e.id)))


def next_claim_number(project: Path, ledger: Mapping[str, ClaimLedgerEntry]) -> int:
    """The number of the next claim; that of a claim whose review is kept is not used again."""
    return _numbers([*ledger, *(e.id for e in _kept_reviews(project))], r"^C(\d+)$") + 1


def review_lines(
    ledger: Mapping[str, ClaimLedgerEntry], past: Sequence[ClaimLedgerEntry]
) -> list[str]:
    """Each review that no longer stands, and why, in one line."""
    hashes = {e.claim_hash for e in ledger.values()}
    lines = []
    for entry in past:
        assert entry.human is not None
        now = ledger.get(entry.id)
        if entry.claim_hash not in hashes:
            why = "no longer in the text"
        elif now is not None and now.human is not None and now.check_id == entry.check_id:
            why = "replaced by a later review"
        else:
            why = "checked again, as what its verdict rests on changed"
        note = "" if entry.human.note is None else f' Note: "{" ".join(entry.human.note.split())}"'
        lines.append(
            f"{entry.id} ({why}): {entry.human.reviewer} decided "
            f"{entry.human.decision.value} on {entry.human.reviewed_at}: {entry.text}{note}"
        )
    return lines


def write_ledger(project: Path, ledger: Mapping[str, ClaimLedgerEntry]) -> None:
    """Rewrite the claim ledger at once, atomically.

    A person's review is never deleted (maintainer, 2026-12-30). One that
    the new ledger drops or replaces is first written to `REVIEWS_FILE`, so
    a crash between the two files loses nothing. A manuscript written from
    another verdict or wording is stale (M3-12).
    """
    kept = _kept_reviews(project)
    lost = [
        e
        for e in read_ledger(project).values()
        if e.human is not None
        and not _same_review(e, ledger.get(e.id))
        and not any(_same_review(e, k) for k in kept)
    ]
    if lost:
        (project / REVIEWS_FILE).parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(project / REVIEWS_FILE, _lines([*kept, *lost]))
    changed = _said(read_ledger(project)) != _said(ledger)
    atomic_write_text(project / CLAIM_LEDGER_FILE, _lines(ledger.values()))
    if changed:
        mark_current_stale(project, MANUSCRIPT_FILE, CLAIM_LEDGER_FILE)


def _said(ledger: Mapping[str, ClaimLedgerEntry]) -> list[tuple[object, ...]]:
    """What a manuscript takes from the ledger: not when or by which check it was decided."""
    return [(e.id, e.text, e.status, e.reasons, e.evidence, e.relation) for e in ledger.values()]


def _unusable(state: _State, claim: ExtractedClaim) -> tuple[Reason, ...]:
    cited = {state.citations[key] for key in claim.cited_sources}
    return _unusable_sources(state.project, cited, state.failed_references, state.retracted_sources)


def _unusable_sources(
    project: Path, cited: Set[str], failed: Collection[str], retracted: Collection[str]
) -> tuple[Reason, ...]:
    """Why a cited source cannot back a claim now, whatever it says (M3-08).

    A source the literature review found rests on the idea and the search
    it was found from (ADR-0026). A retracted work backs nothing by itself
    (ADR-0016, amended).
    """
    found_from = [
        artifact_id
        for sid in cited
        if sid not in failed
        for artifact_id in read_source(project, sid).record.found_from
    ]
    stale, unrecorded = unusable_versions(project, found_from)
    given = (
        (stale, Reason.STALE_EVIDENCE),
        (unrecorded, Reason.EVIDENCE_IN_DOUBT),
        (cited & set(retracted), Reason.RETRACTED_SOURCE),
    )
    return tuple(reason for holds, reason in given if holds)


_UNUSABLE = {Reason.STALE_EVIDENCE, Reason.EVIDENCE_IN_DOUBT, Reason.RETRACTED_SOURCE}


def _cached(state: _State, claim: ExtractedClaim, current: TraceInputs) -> ClaimLedgerEntry | None:
    """An earlier verdict on the same claim, if all it rests on is unchanged.

    A claim that is not in the ledger may have had a review that is kept: with
    its wording back, and its sources and checks unchanged, the review stands.
    """
    entries = list(state.ledger.values())
    if all(e.claim_hash != current.claim_hash for e in entries):
        entries = _kept_reviews(state.project)[::-1]
    for entry in entries:
        if entry.claim_hash != current.claim_hash or entry.trace is None:
            continue
        if Reason.CHECK_FAILED in entry.reasons:
            # There is no verdict to keep: the check did not end (M3-10).
            return None
        then, now = _UNUSABLE & set(entry.reasons), set(_unusable(state, claim))
        if then != now or now - {Reason.RETRACTED_SOURCE}:
            # The verdict says what the source rested on then, not now. A
            # retraction that has not changed keeps it, with a person's review.
            return None
        path = state.project / entry.trace
        if not path.is_file():
            return None
        stored = VerificationTrace.from_json(path.read_text(encoding="utf-8"), entry.trace)
        return None if reverification(stored.inputs, current).discard else entry
    return None


def _inputs_of(state: _State, claim: ExtractedClaim) -> TraceInputs:
    sources = [state.citations[key] for key in claim.cited_sources]
    # A reference that failed or could not be resolved has no stored source.
    stored = [
        read_source(state.project, sid)
        for sid in dict.fromkeys(sources)
        if sid not in state.failed_references
    ]
    models = state.routing.models
    return TraceInputs(
        protocol=CHECK,
        claim_hash=claim_hash(claim.text, sources),
        source_text_hashes={
            s.record.source_id: s.record.text_hash for s in stored if s.record.text_hash
        },
        prompt_versions=dict(PROMPTS),
        models={f"s{n}": models[f"verifier_s{n}"] for n in range(1, 6)},
    )


def verify_units(
    project: Path,
    units: Sequence[TextUnit],
    citations: Mapping[str, str],
    caller: RunCaller,
    *,
    failed_references: Collection[str] = (),
    retracted_sources: Collection[str] = (),
    whole: bool = False,
    clock: Callable[[], datetime] = _now,
) -> VerificationRun:
    """Check every text unit's claims against their cited sources, and record the run.

    `citations` maps each citation key of the bibliography to the stored
    source id it resolved to; `failed_references` are the source ids of
    references that failed the citation existence check (ADR-0016), and
    `retracted_sources` those of retracted works.

    The claims of a statement that is read again replace its earlier ones
    (M3-10). With `whole`, the units are every cited statement of their
    files, so the claims of a statement no longer there go too.

    Raises:
        ModelProviderConfigError: A role's tier has no model.
        AssessorConfigError: S3's and S5's models share a family.
        Exception: A crash in a unit is raised again; nothing of that unit
            is written.
    """
    config = load_project_config(project / CONFIG_FILE)
    routing = resolve_routing(config)
    runs = project / RUN_DIRECTORY
    run_number = _numbers([p.stem for p in runs.glob("vr-*.json")], r"^vr-(\d+)$") + 1
    run_id = f"vr-{run_number:06d}"
    started = clock()
    staging = project / STAGING
    shutil.rmtree(staging, ignore_errors=True)
    ledger = read_ledger(project)
    traces = [p.stem for p in (project / TRACE_DIRECTORY).glob("C*/k-*.json")]
    checks = [e.check_id for e in ledger.values() if e.check_id] + traces
    state = _State(
        project=project,
        config=config,
        routing=routing,
        citations=citations,
        failed_references=failed_references,
        retracted_sources=retracted_sources,
        caller=_WithRun(caller, run_id),
        clock=clock,
        ledger=ledger,
        next_claim=next_claim_number(project, ledger),
        next_check=_numbers(checks, r"^k-(\d+)$") + 1,
    )
    log = EventLog(project / EVENT_LOG_FILE)
    units_checked = 0
    read: list[TextUnit] = []
    failures: list[UnitFailure] = []
    claims: list[str] = []
    cached: list[str] = []
    not_checked: list[ClaimFailure] = []
    stopped_by: str | None = None
    for index, unit in enumerate(units):
        try:
            entries, staged, unit_claims, unit_cached, unit_failures = _verify_unit(
                state, unit, staging
            )
        except (ClaimExtractionError, CitationKeyError, OutputLimitError) as error:
            if isinstance(error, OutputLimitError):
                reason = OUTPUT_LIMIT_REACHED
            elif isinstance(error, ClaimExtractionError):
                reason = CLAIM_EXTRACTION_FAILED
            else:
                reason = UNKNOWN_CITATION_KEY
            failures.append(
                UnitFailure(
                    file=unit.file,
                    start=unit.start,
                    end=unit.start + len(unit.text),
                    reason=reason,
                    text=unit.text.strip(),
                    problems=(
                        error.problems if isinstance(error, ClaimExtractionError) else (str(error),)
                    ),
                )
            )
            read.append(unit)
            log.append(
                NewEvent(
                    actor=SYSTEM_ACTOR,
                    type=EventType.ERROR,
                    status=EventStatus.ERROR,
                    status_reason=reason,
                    run_id=run_id,
                    data={"trace": None},
                )
            )
            continue
        except ModelCallRefusedError as error:
            stopped_by = (
                "budget_exhausted"
                if isinstance(error, BudgetExhaustedError)
                else "model_call_refused"
            )
            shutil.rmtree(staging, ignore_errors=True)
            for rest in units[index:]:
                failures.append(
                    UnitFailure(
                        file=rest.file,
                        start=rest.start,
                        end=rest.start + len(rest.text),
                        reason=stopped_by,
                        text=rest.text.strip(),
                    )
                )
            break
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        # The unit is done: traces into place, then the ledger at once, then events.
        for relative in staged:
            target = project / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(staging / relative, target)
        for entry in entries:
            state.ledger[entry.id] = entry
        write_ledger(project, state.ledger)
        for entry in entries:
            log.append(
                support_event(
                    entry.id, entry.status, entry.reasons, str(entry.check_id)
                ).model_copy(update={"run_id": run_id})
            )
        shutil.rmtree(staging, ignore_errors=True)
        units_checked += 1
        claims += unit_claims
        cached += unit_cached
        not_checked += unit_failures
        read.append(unit)
    _replace_earlier(state, read, claims, whole=whole and stopped_by is None)
    incomplete = bool(failures or not_checked or stopped_by)
    run = VerificationRun(
        schema_version=VerificationRun.SCHEMA_VERSION,
        run_id=run_id,
        started_at=_stamp(started),
        finished_at=_stamp(clock()),
        routing={
            role: {"tier": routing.tiers[role].value, "model": routing.models[role]}
            for role in ROLES
        },
        independence=_json(routing.independence),  # type: ignore[arg-type]
        units_checked=units_checked,
        units_not_checked=tuple(failures),
        files=tuple(dict.fromkeys(u.file for u in units)),
        claims=tuple(claims),
        claims_cached=tuple(cached),
        claims_not_checked=tuple(not_checked),
        result="incomplete" if incomplete else "complete",
        stopped_by=stopped_by,
    )
    runs.mkdir(parents=True, exist_ok=True)
    atomic_write_text(project / run.path, run.to_json())
    return run


def _statement(project: Path, entry: ClaimLedgerEntry) -> str | None:
    """The statement a claim was made of, from its trace; None in a trace from before M3-10."""
    path = None if entry.trace is None else project / entry.trace
    if path is None or not path.is_file():
        return None
    trace = VerificationTrace.from_json(path.read_text(encoding="utf-8"), str(entry.trace))
    statement = trace.steps.get("statement")
    return statement if isinstance(statement, str) else None


def _replace_earlier(
    state: _State, read: Sequence[TextUnit], claims: Collection[str], *, whole: bool
) -> None:
    """Drop the claims that earlier runs made of the statements this run read.

    An earlier check of them says nothing now, so nothing is written from
    it. `claims` are those of this run. Done at the end, when every claim
    still made is known: in an edited file, an old span can lie on another
    statement, so the statement is taken from the trace.
    """
    files = {u.file for u in read}

    def earlier(entry: ClaimLedgerEntry) -> bool:
        if entry.type is not ClaimType.LITERATURE or entry.id in claims:
            return False
        if entry.span.file not in files:
            return False
        if whole:
            return True
        statement = _statement(state.project, entry)
        return any(
            u.file == entry.span.file
            and (
                u.text.strip() == statement
                if statement is not None
                else entry.span.start < u.start + len(u.text) and entry.span.end > u.start
            )
            for u in read
        )

    kept = {i: e for i, e in state.ledger.items() if not earlier(e)}
    if len(kept) < len(state.ledger):
        state.ledger.clear()
        state.ledger.update(kept)
        write_ledger(state.project, state.ledger)


def enter_unchecked(
    project: Path,
    units: Sequence[TextUnit],
    citations: Mapping[str, str],
    *,
    failed_references: Collection[str],
    retracted_sources: Collection[str],
    files: Collection[str],
) -> None:
    """Enter each cited sentence as it stands, for a project with verification off (M3-11).

    No model reads it and nothing checks it: it is `unverified`, with the
    reason `verification_disabled`. One whose work does not exist, is retracted
    or rests on a stale search has that reason alone, so that nothing is
    written from it. Earlier claims of `files` are replaced, apart from an entry
    of the same sentence and sources that stands or that a person reviewed.
    """
    ledger = read_ledger(project)
    of_files = {
        i: e for i, e in ledger.items() if e.type is ClaimType.LITERATURE and e.span.file in files
    }
    kept = {i: e for i, e in ledger.items() if i not in of_files}
    number = next_claim_number(project, ledger)
    entered: set[str] = set()
    for unit in units:
        for start, end, text, keys in cited_sentences(unit):
            cited = list(dict.fromkeys(citations.get(k, f"bibtex:{k}") for k in keys))
            failed = {s for s in cited if s in failed_references or s not in citations.values()}
            reasons = _unusable_sources(project, set(cited), failed, retracted_sources)
            if failed:
                reasons = (*reasons, Reason.REFERENCE_FAILED)
            reasons = reasons or (Reason.VERIFICATION_DISABLED,)
            digest = claim_hash(text, cited)
            if digest in entered:
                continue
            entered.add(digest)
            same = [
                e
                for e in of_files.values()
                if e.claim_hash == digest and (e.human is not None or e.trace is None)
            ]
            claim_id = same[0].id if same else f"C{number:03d}"
            number += not same
            span = Span(file=unit.file, start=start, end=end)
            if same and same[0].human is not None and reasons == (Reason.VERIFICATION_DISABLED,):
                kept[claim_id] = same[0].model_copy(update={"span": span})
                continue
            kept[claim_id] = ClaimLedgerEntry(
                schema_version=ClaimLedgerEntry.SCHEMA_VERSION,
                id=claim_id,
                type=ClaimType.LITERATURE,
                # Nobody sorted it.
                kind=ClaimKind.BACKGROUND,
                text=text,
                span=span,
                status=ClaimStatus.UNVERIFIED,
                confidence=Confidence.LOW,
                needs_human=False,
                reasons=reasons,
                evidence=tuple(
                    UncheckedSourceEvidence(
                        evidence_type="unchecked_source",
                        source_id=source,
                        reason=Reason.VERIFICATION_DISABLED,
                    )
                    for source in cited
                ),
                verified_by=(),
                check_id=None,
                trace=None,
                claim_hash=digest,
                checked_at=None,
                human=None,
            )
    write_ledger(project, kept)


def drop_statements(project: Path, files: Collection[str]) -> None:
    """Remove the literature claims of files that hold no cited statement any more."""
    ledger = read_ledger(project)
    kept = {
        i: e
        for i, e in ledger.items()
        if e.type is not ClaimType.LITERATURE or e.span.file not in files
    }
    if len(kept) < len(ledger):
        write_ledger(project, kept)


@dataclasses.dataclass(frozen=True)
class Unchecked:
    """A statement or claim that a check could not settle, and why (M3-10).

    `claim_id` is None for a statement of which S1 made no claim: nothing of
    it is in the ledger, so nothing can be written from it. `problems` holds
    what was wrong with S1's answers.
    """

    claim_id: str | None
    file: str
    text: str
    reason: str
    problems: tuple[str, ...] = ()

    def line(self) -> str:
        """The statement in one line, with its reason."""
        name = "" if self.claim_id is None else f"{self.claim_id}, "
        problems = "".join(f"; {p}" for p in self.problems)
        text = " ".join(self.text.split())
        return f"{name}{self.file} ({self.reason}{problems}): {text}"


def _failed_step(project: Path, entry: ClaimLedgerEntry) -> str:
    """Which step of a claim's check failed, and its error, from the claim's trace."""
    path = None if entry.trace is None else project / entry.trace
    if path is not None and path.is_file():
        trace = VerificationTrace.from_json(path.read_text(encoding="utf-8"), str(entry.trace))
        failure = trace.steps.get("failure")
        if isinstance(failure, dict):
            return f"{failure['step']}: {failure['error_type']}"
    return Reason.CHECK_FAILED.value


def unchecked(project: Path) -> tuple[Unchecked, ...]:
    """Every statement and claim of the project that was not checked, with its reason.

    The latest run that was given a file says which of its statements could
    not be read, while the file still holds them. The claims whose check
    failed in a later step are in the ledger.
    """
    found: list[Unchecked] = []
    seen: set[str] = set()
    for path in sorted((project / RUN_DIRECTORY).glob("vr-*.json"), reverse=True):
        run = VerificationRun.from_json(path.read_text(encoding="utf-8"), path.name)
        for file in run.files or dict.fromkeys(u.file for u in run.units_not_checked):
            if file in seen:
                continue
            seen.add(file)
            source = project / file
            text = source.read_text(encoding="utf-8") if source.is_file() else ""
            for unit in run.units_not_checked:
                said = unit.text or text[unit.start : unit.end].strip()
                if unit.file == file and said and said in text:
                    found.append(Unchecked(None, file, said, unit.reason, unit.problems))
    for entry in read_ledger(project).values():
        if entry.human is not None:
            continue
        if Reason.CHECK_FAILED in entry.reasons:
            reason = _failed_step(project, entry)
        elif Reason.SCOPE_NOT_CHECKED in entry.reasons:
            reason = Reason.SCOPE_NOT_CHECKED.value
        elif Reason.VERIFICATION_DISABLED in entry.reasons:
            reason = Reason.VERIFICATION_DISABLED.value
        else:
            continue
        found.append(Unchecked(entry.id, entry.span.file, entry.text, reason))
    return tuple(found)


def unchecked_lines(left: Sequence[Unchecked], *, disabled: bool = False) -> list[str]:
    """What a person reads first: whether everything was checked, and what was not."""
    if disabled:
        return [
            "Result: verification disabled. The statements from the literature were not checked.",
            f"Not checked: {len(left)}",
            *(f"  {item.line()}" for item in left),
        ]
    if not left:
        return ["Result: complete. Every statement and claim was checked."]
    return [
        "Result: incomplete. What was not checked backs nothing.",
        f"Not checked: {len(left)}",
        *(f"  {item.line()}" for item in left),
    ]


def _verify_unit(
    state: _State, unit: TextUnit, staging: Path
) -> tuple[list[ClaimLedgerEntry], list[str], list[str], list[str], list[ClaimFailure]]:
    s1 = RecordingCaller(state.caller)
    extraction = extract_claims(
        unit,
        state.citations.keys(),
        s1,
        model=state.routing.models["verifier_s1"],
        first_number=state.next_claim,
        max_output_tokens=output_limit(
            state.routing.models["verifier_s1"], models_for(state.config).output_limits
        ),
    )
    state.next_claim += len(extraction.claims)
    entries: list[ClaimLedgerEntry] = []
    staged: list[str] = []
    claims: list[str] = []
    cached: list[str] = []
    failures: list[ClaimFailure] = []
    for claim in extraction.claims:
        current = _inputs_of(state, claim)
        stored_entry = _cached(state, claim, current)
        if stored_entry is not None:
            # Already there, unless a review that was kept stands again.
            state.ledger.setdefault(stored_entry.id, stored_entry)
            claims.append(stored_entry.id)
            cached.append(stored_entry.id)
            continue
        same = next((e for e in state.ledger.values() if e.claim_hash == current.claim_hash), None)
        if same is not None:
            # A re-check keeps the claim's id.
            claim = claim.model_copy(update={"claim_id": same.id})
        entry, trace, failure = _check_claim(state, claim, s1.calls)
        trace = trace.model_copy(update={"steps": {**trace.steps, "statement": unit.text.strip()}})
        relative = trace_path(trace.claim_id, trace.check_id)
        path = staging / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(path, trace.to_json())
        staged.append(relative)
        entries.append(entry)
        claims.append(entry.id)
        if failure is not None:
            failures.append(failure)
    return entries, staged, claims, cached, failures
