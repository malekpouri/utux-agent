"""`utux verify`: check a project's results.md, or a Markdown document, and report (M2-16).

Two modes:

- **The project** (`utux verify [DIR]`): the numbers of `results.md` are
  checked against `results.jsonl` (numeric traceability, M2-15), and its
  paragraphs that cite a key of `references.bib` go through S1 to S6.
- **A document** (`utux verify --document FILE.md --bib FILE.bib [DIR]`):
  the first part of the review-only mode. Both files are copied into the
  project's `paper/` directory, so the ledger's spans name project files;
  every paragraph and list item goes through S1 to S6, and its numbers
  through numeric traceability.

In both, the bibliography is read first (`utux.verification.bibtex`) and
each reference goes through the citation existence check (ADR-0016). A
reference that exists is fetched through its routes and stored
(`utux.sources.store`, with the storage terms of 2026-12-15). A claim that
cites a reference that failed, or that could not be resolved or fetched, is
`unverified` with no model call (spec section 8).

**The estimate.** In the document mode, before the first model call, the
number of calls is estimated (one S1 call per unit, and one call of each of
S2 to S5 per citation of a stored source), with an upper bound that assumes
one re-ask per step (twice the estimate), printed beside it and priced at the mean cost of
each model's past `model_call` events in the project. A model with no past
call has an unknown price, and `budget.allow_unknown_cost` decides. The run
is refused when the estimate exceeds what is left of the budget. The
estimate is logged as a `cost_estimate` event and printed; it is never a
cost (ADR-0007; maintainer, 2026-12-15).

**Numbers into the ledger** (maintainer, 2026-12-15). Each marked number is
a `result` claim, `quantitative`, whose text is its sentence and whose
evidence is its result record: `verified`, confidence `high`, when it has no
finding; `contradicted`, confidence `low`, with the finding's code as its
reason, on a value, context or consistency finding (spec section 8, RFC-001
section 6); `unverified`, `low`, for an unknown record. An untraced number
is a warning in `verification.md`, not a claim.

**The report**, `verification.md` (spec section 8), never holds a source's
text beyond the short evidence quote and its offsets (maintainer,
2026-12-15).
"""

import re
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Protocol

from utux.budget.accounting import project_cost_report, remaining, shown_usd, usd
from utux.errors import (
    CostEstimateError,
    LiteratureNotFoundError,
    LiteratureSourceError,
    SourceStoreError,
    ToolUnavailableError,
    VerifyInputError,
)
from utux.events.log import EventLog
from utux.interfaces.literature_source import (
    FetchedSource,
    RetractionStatus,
    WorkMetadata,
    concerns_text,
)
from utux.interfaces.tool_provider import JsonValue
from utux.interfaces.writer import DISABLED_LEAD, DISABLED_NOTICE
from utux.providers import profiles
from utux.schemas.claim_ledger import (
    CLAIM_STATUS_ORDER,
    ClaimEvidence,
    ClaimKind,
    ClaimLedgerEntry,
    ClaimRelation,
    ClaimStatus,
    ClaimType,
    Confidence,
    Reason,
    ResultRecordEvidence,
    SourceEvidence,
    Span,
)
from utux.schemas.event import NUMERIC_CHECK, EventStatus, EventType, NewEvent
from utux.schemas.project_config import ProjectConfig, load_project_config
from utux.schemas.result_record import ResultRecord
from utux.schemas.source_record import Redistribution
from utux.sources.cache import ContentCache, cache_directory
from utux.sources.calls import LoggedLiteratureSource
from utux.sources.store import read_source, record_for, write_source
from utux.verification.bibtex import BibEntry, parse_bibtex, reference_of
from utux.verification.claims import citation_keys
from utux.verification.document import UnitScan, text_units
from utux.verification.existence import (
    ROUTES,
    BibliographyCheck,
    ExistenceResult,
    check_bibliography,
    record_bibliography_check,
)
from utux.verification.numeric import CHECK as NUMERIC_VERSION
from utux.verification.numeric import NumericCheck, check_numbers, sentence_span
from utux.verification.record import (
    ACTOR,
    TRACE_DIRECTORY,
    TraceCall,
    TraceInputs,
    VerificationTrace,
    claim_hash,
    write_trace,
)
from utux.verification.support import (
    ROLES,
    Routing,
    RunCaller,
    Unchecked,
    VerificationRun,
    drop_statements,
    next_claim_number,
    past_reviews,
    read_ledger,
    reasons_text,
    resolve_routing,
    review_lines,
    unchecked,
    unchecked_lines,
    verify_units,
    write_ledger,
)
from utux.workspace.atomic import atomic_write_text
from utux.workspace.hashing import hash_bytes
from utux.workspace.layout import CONFIG_FILE, EVENT_LOG_FILE, RESULTS_FILE
from utux.workspace.model_calls import LoggedModelCaller
from utux.workspace.staleness import (
    detect_edits,
    files_in_doubt,
    sources_in_doubt,
    stale_artifacts,
)
from utux.workspace.writer import writing_command

REPORT_FILE = "verification.md"
PAPER_DIRECTORY = "paper"
RESULTS_TEXT = "results.md"
CONCLUSIONS_FILE = "conclusions.md"
REFERENCES_FILE = "references.bib"
COMMAND = "verify"
QUOTE_LIMIT = 200
"""The most characters of an evidence quote shown for a source that may not be redistributed."""
RE_ASK_FACTOR = 2
"""The upper bound assumes one re-ask per step, so twice the estimated calls."""
STEPS_PER_CLAIM = 4
"""S2 to S5: one call each per claim that reaches them."""

_ERROR_CODES = {
    "value_mismatch": Reason.VALUE_MISMATCH,
    "context_mismatch": Reason.CONTEXT_MISMATCH,
    "inconsistent_number": Reason.INCONSISTENT_NUMBER,
}
_UNDECIDED_CODES = {
    reason.value: reason
    for reason in (
        Reason.MODEL_NOT_ATTRIBUTED,
        Reason.DATASET_NOT_ATTRIBUTED,
        Reason.SPLIT_NOT_ATTRIBUTED,
        Reason.MEASURE_NOT_ATTRIBUTED,
        Reason.COMPARISON_NOT_CHECKED,
        Reason.NEGATED_NUMBER,
    )
}
"""What code could not decide about a number: its claim is unverified (M3-10)."""


class LiteratureService(Protocol):
    """A literature source as verify uses it: resolve and fetch by identifier."""

    def resolve(self, identifier: str) -> WorkMetadata:
        """The work's metadata."""
        ...

    def fetch(self, identifier: str) -> FetchedSource:
        """The work's metadata and text."""
        ...


def _now() -> datetime:
    return datetime.now(UTC)


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# The services of a real run ------------------------------------------------------------------


def verify_services(project: Path) -> tuple[RunCaller, Mapping[str, LiteratureService]]:
    """The logged model caller and the logged literature sources of a project.

    PubMed, through BioMCP, is used only when the project's pack defines
    BioMCP and the project has approved it (M2-07).
    """
    from utux.sources.arxiv import ArxivSource
    from utux.sources.crossref import CrossrefSource
    from utux.sources.openalex import OpenAlexSource
    from utux.sources.pubmed import PubMedSource
    from utux.tools.approval import approval_problem
    from utux.tools.servers import open_server, server_binding

    config = load_project_config(project / CONFIG_FILE)
    log = EventLog(project / EVENT_LOG_FILE)
    provider = profiles.provider_for_profile(
        config.profile, local_base_url=config.local_server.base_url
    )
    # No model cache (M3-04): the ledger already skips unchanged claims.
    caller = LoggedModelCaller(log, provider, config.data_policy, config.budget)
    cache = ContentCache(cache_directory())
    raw: dict[str, object] = {
        "crossref": CrossrefSource(contact_email=config.literature.contact_email),
        "openalex": OpenAlexSource(),
        "arxiv": ArxivSource(),
    }
    try:
        _, binding = server_binding(project, "biomcp")
    except ToolUnavailableError:
        binding = None
    if binding is not None and approval_problem(project, binding) is None:
        raw["pubmed"] = PubMedSource(open_server(project, "biomcp"))
    sources = {
        name: LoggedLiteratureSource(log, source, cache, policy=config.data_policy)  # type: ignore[arg-type]
        for name, source in raw.items()
    }
    return caller, sources


# The bibliography and its sources ----------------------------------------------------------


@dataclass(frozen=True)
class Bibliography:
    """The references, their existence check, and the sources stored for them."""

    entries: tuple[BibEntry, ...] = ()
    check: BibliographyCheck | None = None
    citations: Mapping[str, str] = field(default_factory=dict)
    failed: frozenset[str] = frozenset()
    not_fetched: tuple[str, ...] = ()
    metadata_only: tuple[str, ...] = ()

    @property
    def retracted(self) -> tuple[ExistenceResult, ...]:
        """The references to retracted works that exist as cited."""
        results = self.check.results if self.check is not None else ()
        return tuple(r for r in results if r.exists and r.retraction is RetractionStatus.RETRACTED)

    @property
    def retracted_sources(self) -> frozenset[str]:
        """The source ids of the retracted works cited."""
        return frozenset(self.citations[r.key] for r in self.retracted)


def _read_bibliography(path: Path, name: str) -> tuple[BibEntry, ...]:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise VerifyInputError(f"cannot read the bibliography {path}: {error}") from error
    return parse_bibtex(text, name)


def _fetch(
    project: Path,
    source_id: str,
    sources: Mapping[str, LiteratureService],
    retrieved_at: str,
) -> bool:
    """Fetch and store a source through its routes; whether it is stored."""
    try:
        read_source(project, source_id)
        return True
    except SourceStoreError:
        pass
    scheme = source_id.partition(":")[0]
    for name in ROUTES.get(scheme, ()):
        source = sources.get(name)
        if source is None:
            continue
        try:
            fetched = source.fetch(source_id)
        except (LiteratureNotFoundError, LiteratureSourceError):
            continue
        record, text = record_for(source_id, fetched, route=name, retrieved_at=retrieved_at)
        write_source(project, record, text)
        return True
    return False


def gather_sources(
    project: Path,
    entries: Sequence[BibEntry],
    sources: Mapping[str, LiteratureService],
    *,
    log: EventLog,
    clock: Callable[[], datetime] = _now,
) -> Bibliography:
    """Check every reference's existence, then fetch and store those that exist."""
    if not entries:
        return Bibliography()
    references = [reference_of(entry) for entry in entries]
    check = check_bibliography(references, sources)
    record_bibliography_check(log, check)
    citations: dict[str, str] = {}
    failed: set[str] = set()
    not_fetched: list[str] = []
    metadata_only: list[str] = []
    retrieved_at = _stamp(clock())
    for reference in references:
        source_id = reference.identifier or f"bibtex:{reference.key}"
        citations[reference.key] = source_id
        if reference.key in check.removed or reference.key in check.incomplete:
            failed.add(source_id)
            continue
        if not _fetch(project, source_id, sources, retrieved_at):
            failed.add(source_id)
            not_fetched.append(reference.key)
            continue
        if read_source(project, source_id).text is None:
            metadata_only.append(reference.key)
    return Bibliography(
        tuple(entries),
        check,
        citations,
        frozenset(failed),
        tuple(not_fetched),
        tuple(metadata_only),
    )


# The estimate ------------------------------------------------------------------------------


@dataclass(frozen=True)
class CostEstimate:
    """The model calls a run is expected to make, and their price from past calls.

    `usd` is None when a model's price is unknown: it has no past call with
    a known cost in the project.
    """

    calls: int
    per_model: Mapping[str, int]
    usd: Decimal | None
    unknown_models: tuple[str, ...]
    remaining_usd: Decimal

    @property
    def upper_calls(self) -> int:
        """The upper bound of the calls, assuming one re-ask per step: twice the estimate."""
        return RE_ASK_FACTOR * self.calls

    @property
    def upper_usd(self) -> Decimal | None:
        """The upper bound of the price, twice the estimate; None when a price is unknown.

        Printed beside the estimate, labelled as such; the budget check uses
        the estimate (maintainer, 2026-12-15).
        """
        return None if self.usd is None else RE_ASK_FACTOR * self.usd


def estimate_cost(project: Path, routing: Routing, *, units: int, claims: int) -> CostEstimate:
    """Estimate a run: S1 once per unit, S2 to S5 once each per claim, at past mean prices."""
    per_model: Counter[str] = Counter()
    per_model[routing.models["verifier_s1"]] += units
    for role in ROLES[1:]:
        per_model[routing.models[role]] += claims
    costs: dict[str, list[Decimal]] = {}
    for event in EventLog(project / EVENT_LOG_FILE):
        if event.type is EventType.MODEL_CALL and event.model and event.cost_usd is not None:
            costs.setdefault(event.model, []).append(usd(event.cost_usd))
    unknown = tuple(sorted(m for m, n in per_model.items() if n and m not in costs))
    total: Decimal | None = None
    if not unknown:
        total = Decimal(0)
        for model, calls in per_model.items():
            if calls:
                total += calls * sum(costs[model], Decimal(0)) / len(costs[model])
    report = project_cost_report(project)
    left = remaining(report.summary.total, usd(report.budget.total_usd))
    return CostEstimate(sum(per_model.values()), dict(per_model), total, unknown, left)


def _check_estimate(log: EventLog, estimate: CostEstimate, config: ProjectConfig) -> None:
    reason: str | None = None
    message = ""
    if estimate.unknown_models and not config.budget.allow_unknown_cost:
        reason = "unknown_cost"
        message = (
            f"utux verify did not start: the price of {', '.join(estimate.unknown_models)} is "
            "unknown, as the project has no past call of it with a known cost. Set "
            "budget.allow_unknown_cost to true in utux.yaml to go on without an estimate"
        )
    elif estimate.usd is not None and estimate.usd > estimate.remaining_usd:
        reason = "estimate_exceeds_budget"
        message = (
            f"utux verify did not start: it estimates {shown_usd(estimate.usd)} USD for "
            f"{estimate.calls} model calls, more than the {shown_usd(estimate.remaining_usd)} USD "
            "left of the budget. The estimate is the mean cost of past calls, not a price"
        )
    log.append(
        NewEvent(
            actor=ACTOR,
            type=EventType.COST_ESTIMATE,
            status=EventStatus.OK if reason is None else EventStatus.REFUSED,
            status_reason=reason,
            data={
                "command": COMMAND,
                "calls": estimate.calls,
                "estimated_cost_usd": None if estimate.usd is None else float(estimate.usd),
                "remaining_usd": float(estimate.remaining_usd),
                "unknown_models": " ".join(estimate.unknown_models) or None,
            },
        )
    )
    if reason is not None:
        raise CostEstimateError(message)


# Numbers into the ledger -------------------------------------------------------------------


def read_records(project: Path) -> list[ResultRecord]:
    """Every result record of the project, in order; empty when there is none."""
    path = project / RESULTS_FILE
    if not path.is_file():
        return []
    return [
        ResultRecord.from_json(line, RESULTS_FILE)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def written_relations(
    project: Path, text: str, records: Sequence[ResultRecord]
) -> dict[str, ClaimRelation]:
    """The sentences that code wrote from the records, in a text and in the project's own.

    Each is computed again from its records, so a relation backs a
    comparison only while the records still say so.
    """
    # Imported here: the relations use the numeric check of this package.
    from utux.core.relations import stated_relations

    found: dict[str, ClaimRelation] = {}
    for name in (CONCLUSIONS_FILE, RESULTS_TEXT):
        path = project / name
        if path.is_file():
            found |= stated_relations(path.read_text(encoding="utf-8"), records)
    return found | stated_relations(text, records)


def next_number(names: Sequence[str], pattern: str) -> int:
    """One more than the greatest number that a pattern reads from the names."""
    found = [int(m.group(1)) for n in names if (m := re.match(pattern, n))]
    return max(found, default=0) + 1


def next_check(project: Path, ledger: Mapping[str, ClaimLedgerEntry]) -> int:
    """The number of the next check of a claim, after those of the ledger and the traces."""
    traces = [p.stem for p in (project / TRACE_DIRECTORY).glob("C*/k-*.json")]
    checks = [e.check_id for e in ledger.values() if e.check_id] + traces
    return next_number(checks, r"^k-(\d+)$")


@dataclass(frozen=True)
class ClaimVerdictParts:
    """What a check of a result claim found, to compare with an earlier one."""

    status: ClaimStatus
    reasons: tuple[Reason, ...]
    evidence: tuple[ResultRecordEvidence, ...]


@dataclass(frozen=True)
class ScopeFinding:
    """How a claim goes beyond what the results are about, and how that was found.

    `steps` and `calls` go into the claim's trace.
    """

    reasons: tuple[Reason, ...] = ()
    calls: tuple[TraceCall, ...] = ()
    steps: Mapping[str, JsonValue] = field(default_factory=dict)


def _numeric_trace(
    project: Path,
    entry: ClaimLedgerEntry,
    check_id: str,
    checked_at: str,
    record_id: str,
    number: str,
    record: ResultRecord | None,
    scope: ScopeFinding,
) -> str:
    """Write the trace of one numeric verdict and return its path (M2 exit criterion 3).

    Its input is the result record, hashed as its line in `results.jsonl`,
    and its step is the rule's outcome. It holds a model call only when the
    ledger step checked the claim's scope (M3-10).
    """
    trace = VerificationTrace(
        schema_version=VerificationTrace.SCHEMA_VERSION,
        claim_id=entry.id,
        check_id=check_id,
        checked_at=checked_at,
        inputs=TraceInputs(
            protocol=NUMERIC_VERSION,
            claim_hash=entry.claim_hash,
            source_text_hashes=(
                {}
                if record is None
                else {record_id: hash_bytes(record.to_json_line().encode("utf-8"))}
            ),
            prompt_versions={},
            models={},
        ),
        calls=scope.calls,
        steps={
            **scope.steps,
            "numeric": {
                "record_id": record_id,
                "number": number,
                "outcome": entry.status.value,
                "findings": [r.value for r in entry.reasons],
            },
        },
        audit_sample=False,
    )
    return write_trace(project, trace)


SCOPE_REASONS = frozenset({Reason.OUTSIDE_SCOPE, Reason.SCOPE_NOT_CHECKED})
FOR_A_PERSON = SCOPE_REASONS | frozenset(_UNDECIDED_CODES.values())
"""The reasons for which a result claim waits for a person."""


def _kept(old: ClaimLedgerEntry, new: ClaimVerdictParts, scoped: bool) -> bool:
    """Whether an earlier verdict on the same claim stands.

    It does when the machine would say the same again; a person's review of
    it then stands too. A check that does not look at the scope does not
    lift what the ledger step found about it (M3-10).
    """
    if old.trace is None or old.evidence != new.evidence:
        return False
    machine = old.status if old.human is None else old.human.machine_status
    if (machine, old.reasons) == (new.status, new.reasons):
        return True
    return (
        not scoped
        and new.status is ClaimStatus.VERIFIED
        and bool(SCOPE_REASONS & set(old.reasons))
        and set(old.reasons) <= SCOPE_REASONS
    )


def check_result_claims(
    project: Path,
    file: str,
    text: str,
    check: NumericCheck,
    records: Sequence[ResultRecord],
    log: EventLog,
    checked_at: str,
    scope: Callable[[str, str], ScopeFinding] | None = None,
) -> list[ClaimLedgerEntry]:
    """Write the result claims of a file's marked numbers; return those of this file.

    Each new verdict gets its trace in `verification/`; an unchanged claim
    with a trace is kept as it is, with a person's review of it, and one
    without (from before traces) is checked again. `scope` says, for a
    sentence and the id of its record, how the claim goes beyond what the
    results are about; a claim that does is `unverified` and waits for a person.

    The same sentence with the same record in two files, as when code writes a
    relation into both `results.md` and `conclusions.md`, is one claim: the
    one that is in the ledger already (M3-10).
    """
    by_id = {r.id: r for r in records}
    # A record whose source file's current version is stale backs no verified
    # claim (ADR-0026, M3-05), whatever its value.
    stale_sources = {s.path for s in stale_artifacts(project)}
    # Nor does one that rests on a file an interrupted stage may have written.
    doubtful_sources = sources_in_doubt(project, [r.source for r in records])
    ledger = read_ledger(project)
    previous = {
        e.claim_hash: e
        for e in ledger.values()
        if e.type is ClaimType.RESULT and e.span.file == file
    }
    elsewhere = {
        e.claim_hash: e
        for e in ledger.values()
        if e.type is ClaimType.RESULT and e.span.file != file
    }
    next_claim = next_claim_number(project, ledger)
    check_number = next_check(project, ledger)
    by_start: dict[int, list[str]] = {}
    for finding in check.findings:
        if finding.code != "untraced_number":
            by_start.setdefault(finding.start, []).append(finding.code)
    numbers = [(m.start, m.record_id, m.number) for m in check.marked]
    numbers += [
        (f.start, str(f.record_id), str(f.found))
        for f in check.findings
        if f.code == "unknown_record"
    ]
    seen: Counter[tuple[int, int, str]] = Counter()
    entries: list[ClaimLedgerEntry] = []
    for start, record_id, number in sorted(numbers):
        span = sentence_span(text, start)
        sentence = text[span[0] : span[1]]
        claim_text = sentence.strip().removeprefix("- ")
        offset = span[0] + sentence.index(claim_text)
        occurrence = seen[(*span, record_id)]
        seen[(*span, record_id)] += 1
        hashed = claim_hash(claim_text, [record_id, number, str(occurrence)])
        codes = by_start.get(start, [])
        found = ScopeFinding()
        if "unknown_record" in codes:
            status, reasons, evidence = ClaimStatus.UNVERIFIED, [Reason.UNKNOWN_RECORD], []
        elif by_id[record_id].source in stale_sources | doubtful_sources:
            source = by_id[record_id].source
            status, reasons = ClaimStatus.UNVERIFIED, []
            if source in stale_sources:
                reasons.append(Reason.STALE_EVIDENCE)
            if source in doubtful_sources:
                reasons.append(Reason.EVIDENCE_IN_DOUBT)
            evidence = [ResultRecordEvidence(evidence_type="result_record", id=record_id)]
        elif any(code in _ERROR_CODES for code in codes):
            status = ClaimStatus.CONTRADICTED
            reasons = list(dict.fromkeys(_ERROR_CODES[c] for c in codes if c in _ERROR_CODES))
            evidence = [ResultRecordEvidence(evidence_type="result_record", id=record_id)]
        else:
            undecided = [_UNDECIDED_CODES[c] for c in codes if c in _UNDECIDED_CODES]
            shared = elsewhere.get(hashed)
            if scope is not None and not undecided and shared is None:
                found = scope(claim_text, record_id)
            reasons = [*dict.fromkeys(undecided), *found.reasons]
            status = ClaimStatus.UNVERIFIED if reasons else ClaimStatus.VERIFIED
            evidence = [ResultRecordEvidence(evidence_type="result_record", id=record_id)]
        confidence = Confidence.HIGH if status is ClaimStatus.VERIFIED else Confidence.LOW
        place = Span(file=file, start=offset, end=offset + len(claim_text))
        old = elsewhere.get(hashed)
        if old is None:
            old = previous.pop(hashed, None)
        else:
            place = old.span
        verdict = ClaimVerdictParts(status, tuple(reasons), tuple(evidence))
        looked = scope is not None and hashed not in elsewhere
        if old is not None and _kept(old, verdict, looked):
            kept = old.model_copy(update={"span": place})
            ledger[kept.id] = kept
            entries.append(kept)
            continue
        claim_id = old.id if old is not None else f"C{next_claim:03d}"
        if old is None:
            next_claim += 1
        check_id = f"k-{check_number:06d}"
        check_number += 1
        entry = ClaimLedgerEntry(
            schema_version=ClaimLedgerEntry.SCHEMA_VERSION,
            id=claim_id,
            type=ClaimType.RESULT,
            kind=ClaimKind.QUANTITATIVE,
            text=claim_text,
            span=place,
            status=status,
            confidence=confidence,
            needs_human=bool(FOR_A_PERSON & set(reasons)),
            reasons=tuple(reasons),
            evidence=tuple(evidence),
            verified_by=(NUMERIC_VERSION,),
            check_id=check_id,
            trace=None,
            claim_hash=hashed,
            checked_at=checked_at,
            human=None,
        )
        trace = _numeric_trace(
            project, entry, check_id, checked_at, record_id, number, by_id.get(record_id), found
        )
        entry = entry.model_copy(update={"trace": trace})
        ledger[claim_id] = entry
        entries.append(entry)
        log.append(
            NewEvent(
                actor=ACTOR,
                type=EventType.VERIFICATION_RESULT,
                status=EventStatus.OK,
                data={
                    "check": NUMERIC_CHECK,
                    "reference": claim_id,
                    "outcome": status.value,
                    "reasons": " ".join(r.value for r in reasons) or None,
                    "resolved_by": check_id,
                },
            )
        )
    # A number that is no longer in the file is no longer a claim.
    for gone in previous.values():
        ledger.pop(gone.id, None)
    write_ledger(project, ledger)
    return entries


# The report --------------------------------------------------------------------------------


@dataclass(frozen=True)
class VerifyResult:
    """What one `utux verify` did."""

    document: str | None
    run: VerificationRun | None
    numeric: tuple[NumericCheck, ...]
    estimate: CostEstimate | None
    bibliography: Bibliography
    counts: Mapping[ClaimStatus, int]
    waiting: tuple[ClaimLedgerEntry, ...]
    scans: tuple[UnitScan, ...]
    disabled: bool = False
    command: str = "utux verify"
    unchecked: tuple[Unchecked, ...] = ()
    departures: tuple[str, ...] = ()
    """Where the analyst says that the code departs from the plan."""

    @property
    def retracted(self) -> tuple[ExistenceResult, ...]:
        """The retracted works the bibliography cites."""
        return self.bibliography.retracted

    @property
    def blocked(self) -> bool:
        """Whether a number is not its record's value: the text is blocked (spec 8).

        It is what stops `utux run` (M3-10). Any other contradiction leaves
        its own claim `contradicted`, and the rest can be used.
        """
        return any(f.code == "value_mismatch" for c in self.numeric for f in c.findings)

    @property
    def contradicting(self) -> int:
        """How many numbers have their record's value and are given to something else."""
        return len(
            {
                (check.file, f.start)
                for check in self.numeric
                for f in check.findings
                if f.code in ("context_mismatch", "inconsistent_number")
            }
        )

    @property
    def incomplete(self) -> bool:
        """Whether a statement or claim of the project was not checked.

        It may be one of another file, or of an earlier run: what is not
        checked is said until it is (M3-10).
        """
        stopped = self.run is not None and self.run.result == "incomplete"
        return bool(self.unchecked) or stopped

    def result_lines(self) -> list[str]:
        """The result, what was not checked by name, and what the run did."""
        lines = []
        if self.blocked:
            lines.append("Result: blocked. A number is not the value of its result record.")
        if self.disabled or self.unchecked or (not self.incomplete and not self.blocked):
            lines += unchecked_lines(self.unchecked, disabled=self.disabled)
        elif self.incomplete:
            lines.append("Result: incomplete. Some text was not checked; see the run's record.")
        if self.run is not None:
            if self.run.stopped_by is not None:
                lines.append(f"The run stopped: {self.run.stopped_by}.")
            lines.append(self.run.summary_lines()[-1])
        return lines

    def number_lines(self) -> list[str]:
        """What the numbers of the text do to it, in words."""
        lines = []
        if self.blocked:
            lines.append("A number does not match its result record: the text is blocked.")
        if self.contradicting:
            what = (
                "1 number contradicts its result record: its claim is"
                if self.contradicting == 1
                else f"{self.contradicting} numbers contradict their result records: their "
                "claims are"
            )
            lines.append(f"{what} contradicted, and nothing may be written from that.")
        return lines


def claim_counts(ledger: Mapping[str, ClaimLedgerEntry]) -> dict[ClaimStatus, int]:
    """The number of claims of each status, in the order of RFC-001."""
    counts = Counter(entry.status for entry in ledger.values())
    return {status: counts.get(status, 0) for status in CLAIM_STATUS_ORDER}


def waiting_for_review(ledger: Mapping[str, ClaimLedgerEntry]) -> tuple[ClaimLedgerEntry, ...]:
    """The claims whose human review is pending: `needs_human` and no review yet."""
    return tuple(e for e in ledger.values() if e.needs_human and e.human is None)


def _quote(project: Path, evidence: SourceEvidence) -> str:
    quote = " ".join(evidence.quote.split())
    try:
        redistribution = read_source(project, evidence.source_id).record.redistribution
    except SourceStoreError:
        redistribution = Redistribution.NONE
    if redistribution is Redistribution.NONE and len(quote) > QUOTE_LIMIT:
        quote = quote[:QUOTE_LIMIT].rstrip() + " [...]"
    start, end = evidence.offsets
    return f'"{quote}" ({evidence.checked_text.value}, characters {start} to {end})'


_RETRACTION_SHOWN: Mapping[RetractionStatus, str] = {
    RetractionStatus.RETRACTED: (
        ", but the work is retracted; its claims are unverified (retracted_source) until a person "
        "accepts them with utux review"
    ),
    RetractionStatus.RETRACTION_NOTICE: "; it is a retraction notice",
    RetractionStatus.NOT_RETRACTED: "",
    RetractionStatus.NOT_KNOWN: "; retraction status not known",
}


def render_report(project: Path, result: VerifyResult, *, checked_at: str) -> str:
    """`verification.md`: what was checked, the verdicts, and the limits of the check."""
    ledger = read_ledger(project)
    lines = ["# Verification", ""]
    if result.disabled and result.command == "utux verify":
        lines += [
            "**Verification disabled.** `verification.enabled` is false in utux.yaml, so no",
            "claim was checked. The switch is recorded as a `setting_changed` event.",
            "",
        ]
        return "\n".join(lines)
    if result.disabled:
        lines += [f"**{DISABLED_LEAD}**{DISABLED_NOTICE.removeprefix(DISABLED_LEAD)}", ""]
    what = result.document or RESULTS_TEXT
    run = f" (run {result.run.run_id})" if result.run is not None else ""
    lines += [
        f"Checked {what} on {checked_at} with {result.command}{run}.",
        "",
        "Verified means supported by the text that was checked. It does not mean that the",
        "claim has been proven true.",
        "",
        "## Summary",
        "",
    ]
    for line in result.result_lines():
        # An indented line names one thing that was not checked.
        text = line.lstrip()
        lines.append(f"{line[: len(line) - len(text)]}- {text}")
    lines.append("- Claims: " + ", ".join(f"{s.value}: {n}" for s, n in result.counts.items()))
    lines.append(f"- Waiting for human review: {len(result.waiting)}")
    if result.retracted:
        names = ", ".join(f"`{r.key}`" for r in result.retracted)
        lines.append(f"- Retracted works cited: {names}")
    lines += [f"- {line}" for line in result.number_lines()]
    lines.append("")
    bibliography = result.bibliography
    if bibliography.check is not None:
        lines += ["## References", ""]
        for existence in bibliography.check.results:
            if existence.incomplete:
                state = "kept, not checked: existence_check_incomplete; its claims are unverified"
            elif existence.exists:
                state = (
                    f"exists ({existence.resolved_by}){_RETRACTION_SHOWN[existence.retraction]}"
                    f"{concerns_text(existence.concerns)}"
                )
            else:
                codes = " ".join(r.value for r in existence.reasons)
                state = f"removed: {codes}; its claims are unverified"
            lines.append(f"- `{existence.key}`: {state}")
        for key in bibliography.not_fetched:
            lines.append(f"- `{key}`: could not be fetched; its claims are unverified")
        for key in bibliography.metadata_only:
            lines.append(f"- `{key}`: metadata only, no text may be stored (no_text)")
        lines.append("")
    if result.departures:
        lines += [
            "## Departures from the plan",
            "",
            "The analyst reported these. No code checked them.",
            "",
            *(f"- {departure}" for departure in result.departures),
            "",
        ]
    literature = [e for e in ledger.values() if e.type is ClaimType.LITERATURE]
    if literature:
        lines += ["## Literature claims", ""]
        for entry in literature:
            lines.append(
                f"### {entry.id}: {entry.status.value}, confidence {entry.confidence.value}"
            )
            lines.append("")
            lines.append(f"> {entry.text}")
            lines.append("")
            lines.append(
                f"- In {entry.span.file}, characters {entry.span.start} to {entry.span.end}"
            )
            if reasons_text(entry):
                lines.append(f"- Reasons: {reasons_text(entry)}")
            if entry.needs_human and entry.human is None:
                lines.append("- Waiting for human review")
            if entry.human is not None:
                lines.append(
                    f"- Reviewed by {entry.human.reviewer}: {entry.human.decision.value} "
                    f"(the machine said {entry.human.machine_status.value})"
                )
            for evidence in entry.evidence:
                if isinstance(evidence, SourceEvidence):
                    lines.append(f"- `{evidence.source_id}`: {_quote(project, evidence)}")
            lines.append("")
    derived = [e for e in ledger.values() if e.type is ClaimType.DERIVED]
    if derived:
        lines += ["## Derived claims", ""]
        for entry in derived:
            reasons = f" ({reasons_text(entry)})" if reasons_text(entry) else ""
            parents = ", ".join(e.id for e in entry.evidence if isinstance(e, ClaimEvidence))
            lines.append(
                f"- {entry.id}: {entry.status.value}{reasons}, from {parents or 'no claim'}: "
                f"{entry.text}"
            )
        lines.append("")
    results = [e for e in ledger.values() if e.type is ClaimType.RESULT]
    warnings = [f for c in result.numeric for f in c.findings if f.code == "untraced_number"]
    if results or warnings:
        lines += ["## Numbers", ""]
        for entry in results:
            records = ", ".join(e.id for e in entry.evidence if isinstance(e, ResultRecordEvidence))
            reasons = f" ({reasons_text(entry)})" if reasons_text(entry) else ""
            lines.append(
                f"- {entry.id}: {entry.status.value}{reasons}, record {records or 'none'}: "
                f"{entry.text}"
            )
        if warnings:
            lines += ["", "Warnings, `untraced_number`: numbers with no record and no citation."]
            for warning in warnings:
                lines.append(f"- {warning.found} in {warning.file}, character {warning.start}")
        lines.append("")
    if result.waiting:
        lines += ["## Waiting for human review", ""]
        lines += [f"- {e.id}: {e.text}" for e in result.waiting]
        lines.append("")
    past = past_reviews(project)
    if past:
        lines += [
            "## Earlier reviews",
            "",
            "Reviews that no longer stand in the ledger. They are kept, and back nothing.",
            "",
            *(f"- {line}" for line in review_lines(ledger, past)),
            "",
        ]
    stored = []
    for source_id in set(bibliography.citations.values()) - bibliography.failed:
        try:
            stored.append(read_source(project, source_id).record)
        except SourceStoreError:
            continue
    abstracts = sum(
        1 for r in stored if r.stored_text is not None and r.stored_text.value == "abstract"
    )
    lines += [
        "## Limitations",
        "",
        f"- {abstracts} of {len(stored)} stored sources are abstracts only. An abstract can "
        "leave out conditions, limits and results that the full text states; a claim checked "
        "against an abstract has confidence at most medium (RFC-001).",
        "- Figure and table captions are not read by S1, nor are tables, headings and code. "
        "Numbers in them are checked only against their result records.",
        "- Each step that reads a claim or a source is a model, which can be wrong; the "
        "decision rules are fixed and deterministic (RFC-001).",
        "",
    ]
    return "\n".join(lines)


# The command -------------------------------------------------------------------------------


def _bring_in(project: Path, path: Path) -> str:
    """The document's path in the project; a file outside it is copied into `paper/`."""
    if not path.is_file():
        raise VerifyInputError(f"there is no file {path}")
    try:
        return path.resolve().relative_to(project.resolve()).as_posix()
    except ValueError:
        pass
    target = project / PAPER_DIRECTORY / path.name
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise VerifyInputError(f"cannot read {path}: {error}") from error
    atomic_write_text(target, text)
    return f"{PAPER_DIRECTORY}/{path.name}"


def verify_project(
    project: Path,
    caller: RunCaller,
    sources: Mapping[str, LiteratureService],
    *,
    document: Path | None = None,
    bib: Path | None = None,
    clock: Callable[[], datetime] = _now,
) -> VerifyResult:
    """Check a project's results.md, or a document against its bibliography, under the lock.

    Raises:
        BibTeXError: The bibliography has malformed entries. Nothing is checked.
        CostEstimateError: The estimate exceeds the budget, or a price is
            unknown and `budget.allow_unknown_cost` is false. No model was called.
        VerifyInputError: A file cannot be read, or the text to check is a
            file in doubt.
        ModelProviderConfigError, AssessorConfigError: The routing is not valid.
    """
    if (document is None) != (bib is None):
        raise VerifyInputError("--document and --bib go together")
    with writing_command(project, COMMAND):
        # First, so that a hand edit makes the evidence built after it stale.
        detect_edits(project)
        return _verify(project, caller, sources, document, bib, clock)


def _verify(
    project: Path,
    caller: RunCaller,
    sources: Mapping[str, LiteratureService],
    document: Path | None,
    bib: Path | None,
    clock: Callable[[], datetime],
) -> VerifyResult:
    config = load_project_config(project / CONFIG_FILE)
    log = EventLog(project / EVENT_LOG_FILE)
    checked_at = _stamp(clock())
    if not config.verification.enabled:
        result = VerifyResult(None, None, (), None, Bibliography(), {}, (), (), disabled=True)
        atomic_write_text(
            project / REPORT_FILE, render_report(project, result, checked_at=checked_at)
        )
        return result
    if document is not None and bib is not None:
        file = _bring_in(project, document)
        bib_file = _bring_in(project, bib)
        entries = _read_bibliography(project / bib_file, bib.name)
        cited_only = False
    else:
        file = RESULTS_TEXT
        references = project / REFERENCES_FILE
        entries = _read_bibliography(references, REFERENCES_FILE) if references.is_file() else ()
        cited_only = True
    for doubt in files_in_doubt(project):
        if doubt.path == file:
            raise VerifyInputError(f"{doubt}, and is not checked; {doubt.remedy(project)}")
    path = project / file
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    scan = text_units(text, file, cited_only=cited_only)
    routing = resolve_routing(config) if scan.units else None
    bibliography = gather_sources(project, entries, sources, log=log, clock=clock)
    estimate: CostEstimate | None = None
    if document is not None and routing is not None:
        usable = set(bibliography.citations) - {
            k for k, s in bibliography.citations.items() if s in bibliography.failed
        }
        claims = sum(
            len({key for key, _, _ in citation_keys(unit.text)} & usable) for unit in scan.units
        )
        estimate = estimate_cost(project, routing, units=len(scan.units), claims=claims)
        _check_estimate(log, estimate, config)
    run: VerificationRun | None = None
    if scan.units:
        run = verify_units(
            project,
            scan.units,
            bibliography.citations,
            caller,
            failed_references=bibliography.failed,
            retracted_sources=bibliography.retracted_sources,
            whole=True,
            clock=clock,
        )
    else:
        drop_statements(project, (file,))
    records = read_records(project)
    numeric = (
        check_numbers(text, file, records, written_relations(project, text, records))
        if text
        else None
    )
    if numeric is not None:
        check_result_claims(project, file, text, numeric, records, log, checked_at)
    ledger = read_ledger(project)
    result = VerifyResult(
        document=file if document is not None else None,
        run=run,
        numeric=(numeric,) if numeric is not None else (),
        estimate=estimate,
        bibliography=bibliography,
        counts=claim_counts(ledger),
        waiting=waiting_for_review(ledger),
        scans=(scan,),
        unchecked=unchecked(project),
    )
    atomic_write_text(project / REPORT_FILE, render_report(project, result, checked_at=checked_at))
    return result
