"""The project's own claims: what the ledger step of a run does (M3-10).

Before anything is written, the claims a manuscript may use enter
`claims.jsonl` and are checked:

- **Literature claims:** the statements of `literature.md` that cite a work,
  by the six steps of RFC-001 against the whole stored text of each work
  (`utux.verification.support`). The passages the reviewer cited are not
  used: S2 searches the text itself. A gap is a claim of absence, which no
  abstract supports, so gaps are limits and not claims.
- **Result claims:** the marked numbers of `results.md` and
  `conclusions.md`, by numeric traceability.
- **Derived claims:** the relations that the analyst proposes and code
  decides (`utux.core.relations`), written to `conclusions.md`. One is
  verified only if every result claim it follows from is. A sentence of
  `results.md` without a number or a citation is a conclusion that no relation
  backs: it stays `unverified` for a person.

**The scope.** Code writes `limits.json` from the result records and the
literature search. Records of another execution back no claim here. A sentence
of `results.md` that names a population or a condition beyond the scope is
`outside_scope`. A sentence that code wrote from the records is inside, and so
is one whose every word is a name of the scope or on a fixed list of words
that restrict nothing. About any other, S4 fills the slots and relates them,
and code decides. With a narrower claim of the hypothesis check, every
sentence is compared with that too. A call that fails is made once more; a
check that fails leaves the claim `unverified`.
"""

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from utux.core.agents import DEPARTURES_HEADING, DONE_HEADING, NO_ANSWER, SCOPE_HEADING
from utux.core.literature import novelty_text
from utux.core.relations import (
    ROUNDING_NOTE,
    Refused,
    Related,
    rounding_note,
    scope_text,
    unique,
)
from utux.errors import (
    ModelProviderConfigError,
    ModelProviderError,
    OutputLimitError,
    ScopeAssessmentError,
)
from utux.events.log import EventLog
from utux.interfaces.tool_provider import JsonValue
from utux.providers.profiles import models_for
from utux.schemas.artifact_metadata import ArtifactMetadata, ArtifactState
from utux.schemas.claim_ledger import (
    AgreementLabel,
    ClaimEvidence,
    ClaimKind,
    ClaimLedgerEntry,
    ClaimRelation,
    ClaimStatus,
    ClaimType,
    Confidence,
    Reason,
    ResultRecordEvidence,
    Span,
)
from utux.schemas.claim_limits import ClaimLimits, Limit, LimitKind, ResultScope
from utux.schemas.event import RELATION_CHECK, EventStatus, EventType, NewEvent
from utux.schemas.literature_search import SEARCH_FILE, load_literature_search
from utux.schemas.project_config import ProjectConfig
from utux.schemas.result_record import ResultRecord
from utux.schemas.roles import VERIFIER_TIERS
from utux.verification.attribution import norm
from utux.verification.claims import ModelCaller, citation_keys, output_limit
from utux.verification.numeric import METRICS, sentence_spans, splits_outside
from utux.verification.record import (
    ACTOR,
    RecordingCaller,
    TraceInputs,
    VerificationTrace,
    claim_hash,
    write_trace,
)
from utux.verification.scope import RESTRICTION_SLOTS, SCOPE_PROMPT, Relation, Scope, assess_scope
from utux.verification.semantic import PairLabel
from utux.verification.support import (
    next_claim_number,
    read_ledger,
    reasons_text,
    review_lines,
    write_ledger,
)
from utux.verification.verify import CONCLUSIONS_FILE as CONCLUSIONS_FILE
from utux.verification.verify import ScopeFinding, next_check
from utux.workspace.staleness import current_versions, sidecars

RESULTS_TEXT = "results.md"
LITERATURE_TEXT = "literature.md"
CHECK = "relation_check@1"
FOLLOWS_HEADING = "What follows from the results"
GAPS_HEADING = "## Gaps in the works read"

_MARKER = re.compile(r"\s*\[R[0-9]{3,}\]")
_METRICS_PATH = re.compile(r"^runs/(r[0-9]{3,})/outputs/")
_LETTER = re.compile(r"[^\W\d_]")
_SCOPE_SOURCE = "limits"


# Which results


def _current(project: Path, path: str) -> ArtifactMetadata | None:
    return next((s for s in current_versions(project) if s.path == path), None)


def execution_of_results(project: Path) -> str | None:
    """The execution run that the current `results.md` was built from, or None."""
    by_id = {s.artifact_id: s for s in sidecars(project)}
    current = _current(project, RESULTS_TEXT)
    waiting = [] if current is None else [current.artifact_id]
    seen: set[str] = set()
    while waiting:
        artifact = by_id.get(waiting.pop(0))
        if artifact is None or artifact.artifact_id in seen:
            continue
        seen.add(artifact.artifact_id)
        found = _METRICS_PATH.match(artifact.path)
        if found is not None:
            return found.group(1)
        # A hand-edited results.md names the version it replaced.
        waiting += artifact.input_artifacts
    return None


# The limits


def _gaps(literature: str) -> list[str]:
    """The gap table of `literature.md`: each topic with what the works read leave open."""
    if GAPS_HEADING not in literature:
        return []
    section = literature.split(GAPS_HEADING, 1)[1].split("\n## ", 1)[0]
    rows = [line for line in section.splitlines() if line.startswith("|")][2:]
    gaps = []
    for row in rows:
        cells = [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", row)[1:-1]]
        if len(cells) == 3:
            gaps.append(f"Left open by the works read, on {cells[0]}: {cells[2]}")
    return gaps


def build_limits(project: Path, records: Sequence[ResultRecord]) -> ClaimLimits:
    """The limits of the project's claims, from its records and its literature search."""
    found: list[tuple[LimitKind, str]] = []
    scope = None
    if records:
        scope = ResultScope(
            execution_run_id=records[0].run_id,
            datasets=unique([r.dataset for r in records]),
            splits=unique([r.split for r in records]),
            models=unique([r.model for r in records]),
            records=tuple(r.id for r in records),
        )
        found.append((LimitKind.SCOPE, scope_text(records)))
    supported, artifact = None, None
    if (project / SEARCH_FILE).is_file():
        search = load_literature_search(project / SEARCH_FILE)
        current = _current(project, SEARCH_FILE)
        artifact = None if current is None else current.artifact_id
        if search.feasibility is not None and search.feasibility.supported_claim is not None:
            supported = search.feasibility.supported_claim
            found.append((LimitKind.NARROWER, f"The data supports only: {supported}"))
        novelty = novelty_text(search)
        if current is not None and current.state is ArtifactState.STALE:
            novelty = f"The idea has changed since this search. {novelty}"
        found.append((LimitKind.NOVELTY, novelty))
        found += [
            (
                LimitKind.SEARCH_FAILED,
                f"The search of {s.source} for {s.query!r} failed ({s.reason}).",
            )
            for s in search.searches
            if s.outcome == "failed"
        ]
        found += [
            (
                LimitKind.CLOSE_WORK_NOT_READ,
                f"{w.title} ({w.identifiers[0]}) may be close by its title, and was not read.",
            )
            for w in search.works
            if w.may_be_close
        ]
    else:
        found.append((LimitKind.NOVELTY, "Novelty was not tested: no literature search was made."))
    literature = project / LITERATURE_TEXT
    if literature.is_file():
        found += [(LimitKind.GAP, gap) for gap in _gaps(literature.read_text(encoding="utf-8"))]
    return ClaimLimits(
        schema_version=ClaimLimits.SCHEMA_VERSION,
        scope=scope,
        supported_claim=supported,
        search_artifact=artifact,
        limits=tuple(
            Limit(id=f"L{number:03d}", kind=kind, text=" ".join(text.split()))
            for number, (kind, text) in enumerate(found, start=1)
        ),
    )


def render_conclusions(
    related: Sequence[Related],
    refused: Sequence[Refused],
    limits: ClaimLimits,
    records: Sequence[ResultRecord],
) -> str:
    """Write `conclusions.md`: the relations that hold, those refused, and the limits.

    `records` are those the relations were decided from.
    """
    note = rounding_note(related, records)
    parts = [
        "# Conclusions\n",
        "Written by utux from the result records and the literature search. The analyst "
        "proposed which records to relate; code decided what follows.\n",
        f"## {FOLLOWS_HEADING}\n",
        "".join(f"- {r.sentence}\n" for r in related) or "No relation was found.\n",
        *([f"{note}\n"] if note else []),
    ]
    if refused:
        parts += [
            "## Relations refused\n",
            "".join(f"- `{' '.join(r.records)}`: {r.reason}.\n" for r in refused),
        ]
    parts += ["## Limits\n", "".join(f"- {x.id} ({x.kind}): {x.text}\n" for x in limits.limits)]
    return "\n".join(parts)


# The scope of a claim

_PLAIN_WORDS = frozenset(
    {
        "a", "an", "the", "of", "on", "in", "at", "for", "from", "with", "by", "over",
        "under", "and", "but", "while", "whereas", "against", "to", "between", "both",
        "each", "per", "that", "this", "these", "those", "it", "its", "respectively", "was",
        "were", "is", "are", "be", "been", "had", "has", "have", "reached", "achieved",
        "scored", "obtained", "attained", "yielded", "gave", "showed", "measured",
        "recorded", "won", "tied", "tie", "ties", "mean", "means", "average", "averages",
        "median", "standard", "deviation", "deviations", "error", "errors", "std", "sd",
        "spread", "difference", "differences", "minus", "score", "scores", "value",
        "values", "metric", "metrics", "result", "results", "comparison", "compared",
        "more", "higher", "greater", "larger", "less", "lower", "smaller", "than",
        "accurate", "count", "counts", "number", "fold", "folds", "outer", "inner",
        "nested", "cross", "validated", "validation", "split", "splits", "dataset",
        "datasets", "data", "model", "models", "classifier", "classifiers",
    }
)  # fmt: skip
"""Words that name no population and no condition, in a sentence about a result."""


def _names_only_the_scope(claim: str, scope: ResultScope) -> bool:
    """Whether every word of a claim is a name of the scope or restricts nothing.

    Any other word, `all` and `always` among them, leaves the question to S4.
    """
    outside, text = splits_outside(_MARKER.sub(" ", claim), scope.splits)
    if outside:
        return False
    text = norm(text)
    parts = {p for m in scope.models for p in norm(m).split(" minus ")}
    spellings = {norm(s) for all_ in METRICS.values() for s in all_}
    names = {norm(n) for n in (*scope.datasets, *scope.splits, *scope.models)} | parts | spellings
    for name in sorted(names, key=len, reverse=True):
        text = re.sub(rf"(?<!\w){re.escape(name)}(?!\w)", " ", text)
    return set(re.findall(r"[^\W\d_]+", text)) <= _PLAIN_WORDS


def _claim(sentence: str) -> str:
    return " ".join(sentence.split()).removeprefix("- ")


@dataclass
class ScopeChecker:
    """Checks claims against the limits, with the scope step S4 of RFC-001.

    An answer for the same sentence and the same limits is taken from the
    trace of an earlier check.
    """

    project: Path
    config: ProjectConfig
    caller: ModelCaller
    limits: ClaimLimits
    written: Collection[str] = ()
    """The sentences that code wrote from the records."""
    _known: dict[tuple[str, tuple[str, ...]], ScopeFinding] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for entry in read_ledger(self.project).values():
            path = None if entry.trace is None else self.project / entry.trace
            if entry.type is ClaimType.LITERATURE or path is None or not path.is_file():
                continue
            trace = VerificationTrace.from_json(path.read_text(encoding="utf-8"), str(entry.trace))
            step = trace.steps.get("scope")
            if not isinstance(step, dict) or step.get("prompt") != SCOPE_PROMPT:
                continue
            passages, reasons = step["against"], step["reasons"]
            assert isinstance(passages, list)
            assert isinstance(reasons, list)
            found = tuple(Reason(str(r)) for r in reasons)
            if Reason.SCOPE_NOT_CHECKED not in found:
                key = (str(step["claim"]), tuple(str(p) for p in passages))
                self._known[key] = ScopeFinding(found, trace.calls, {"scope": step})

    def of_result(self, sentence: str, record_id: str) -> ScopeFinding:
        """The check of a sentence of `results.md` that carries a record's number."""
        own = self.of_record(sentence, record_id)
        if own.reasons:
            return own
        scope = self.limits.scope
        claim = _claim(sentence)
        inside = claim in self.written or (
            scope is not None and _names_only_the_scope(claim, scope)
        )
        return self.of_derived(sentence) if inside else self._ask(sentence, self._stated())

    def of_record(self, sentence: str, record_id: str) -> ScopeFinding:
        """Whether the record is one of those that the results are about."""
        scope = self.limits.scope
        inside = scope is not None and record_id in scope.records
        return ScopeFinding() if inside else ScopeFinding((Reason.OUTSIDE_SCOPE,))

    def of_derived(self, sentence: str) -> ScopeFinding:
        """The check of a sentence within the scope: only the narrower claim is left."""
        return self._ask(sentence, self._stated(LimitKind.NARROWER))

    def _stated(self, *kinds: LimitKind) -> list[str]:
        wanted = kinds or (LimitKind.SCOPE, LimitKind.NARROWER)
        return [x.text for x in self.limits.limits if x.kind in wanted]

    def _ask(self, sentence: str, against: Sequence[str]) -> ScopeFinding:
        if not against:
            return ScopeFinding()
        claim = _MARKER.sub("", _claim(sentence)).strip()
        key = (claim, tuple(against))
        if key not in self._known and not self.config.verification.enabled:
            # Only a model can compare them, and none is asked with verification off.
            return ScopeFinding((Reason.SCOPE_NOT_CHECKED,))
        if key not in self._known:
            self._known[key] = self._assess(claim, against)
        return self._known[key]

    def _assess(self, claim: str, against: Sequence[str]) -> ScopeFinding:
        own = models_for(self.config)
        tier = own.roles.get("verifier_s4", VERIFIER_TIERS["verifier_s4"])
        model = own.tiers.get(tier)
        if model is None:
            raise ModelProviderConfigError(
                f"no model is configured for the tier {tier.value} of the role verifier_s4 in "
                "utux.yaml (models.tiers)"
            )
        recorder = RecordingCaller(self.caller)
        passages = {(_SCOPE_SOURCE, str(n)): text for n, text in enumerate(against, start=1)}
        pairs = [
            PairLabel(
                source_id=source,
                passage_id=passage,
                label=AgreementLabel.PARTIAL,
                sentence=text,
                sentence_offsets=(0, len(text)),
                rationale="A limit of the project's claims.",
            )
            for (source, passage), text in passages.items()
        ]
        relations: list[JsonValue] = []

        def assess() -> Scope:
            return assess_scope(
                claim,
                passages,
                pairs,
                recorder,
                model=model,
                max_output_tokens=output_limit(model, own.output_limits),
            )

        try:
            try:
                scope = assess()
            except ModelProviderError:
                # A model that did not answer is asked once more.
                scope = assess()
        except (ScopeAssessmentError, OutputLimitError, ModelProviderError):
            reasons: tuple[Reason, ...] = (Reason.SCOPE_NOT_CHECKED,)
        else:
            outside = False
            for pair in scope.pairs:
                named = {s: pair.relations[s] for s in RESTRICTION_SLOTS if s in pair.relations}
                relations.append({s: r.value for s, r in named.items()})
                outside |= Relation.CLAIM_BROADER in named.values()
                outside |= named.get("population") is Relation.DIFFERENT
            reasons = (Reason.OUTSIDE_SCOPE,) if outside else ()
        step: dict[str, JsonValue] = {
            "prompt": SCOPE_PROMPT,
            "claim": claim,
            "against": list(against),
            "relations": relations,
            "reasons": [r.value for r in reasons],
        }
        return ScopeFinding(reasons, tuple(recorder.calls), {"scope": step})


# Derived claims


@dataclass(frozen=True)
class _Derived:
    text: str
    span: Span
    relation: ClaimRelation | None
    parents: tuple[ClaimLedgerEntry, ...]
    finding: ScopeFinding


def _from_relations(
    text: str,
    related: Sequence[Related],
    results: Sequence[ClaimLedgerEntry],
    checker: ScopeChecker,
) -> list[_Derived]:
    found = []
    for relation in related:
        start = text.index(relation.sentence)
        end = start + len(relation.sentence)
        parents = tuple(e for e in results if e.span.start < end and e.span.end > start)
        found.append(
            _Derived(
                relation.sentence,
                Span(file=CONCLUSIONS_FILE, start=start, end=end),
                ClaimRelation(kind=relation.kind, records=relation.records),
                parents,
                checker.of_derived(relation.sentence),
            )
        )
    return found


def _without_relation(text: str) -> list[_Derived]:
    """The sentences of `results.md` that conclude something and carry no evidence."""
    found = []
    section = ""
    for start, end in sentence_spans(text):
        sentence = text[start:end].strip()
        if sentence.startswith("#"):
            section = sentence.lstrip("#").strip()
            continue
        if section in (DONE_HEADING, DEPARTURES_HEADING, SCOPE_HEADING):
            continue
        if sentence in NO_ANSWER or sentence == ROUNDING_NOTE:
            continue
        if _MARKER.search(sentence) or citation_keys(sentence) or not _LETTER.search(sentence):
            continue
        offset = start + len(text[start:end]) - len(text[start:end].lstrip())
        span = Span(file=RESULTS_TEXT, start=offset, end=offset + len(sentence))
        found.append(_Derived(sentence, span, None, (), ScopeFinding()))
    return found


def _verdict(claim: _Derived) -> tuple[ClaimStatus, Confidence, tuple[Reason, ...]]:
    """The fixed rule: verified only if every parent is and the scope check found nothing."""
    if claim.relation is None:
        return ClaimStatus.UNVERIFIED, Confidence.LOW, (Reason.NO_RELATION,)
    held = {
        e.id
        for p in claim.parents
        if p.status is ClaimStatus.VERIFIED
        for e in p.evidence
        if isinstance(e, ResultRecordEvidence)
    }
    reasons = list(claim.finding.reasons)
    all_verified = all(p.status is ClaimStatus.VERIFIED for p in claim.parents)
    if not all_verified or not set(claim.relation.records) <= held:
        reasons.insert(0, Reason.PARENT_NOT_VERIFIED)
    if reasons:
        return ClaimStatus.UNVERIFIED, Confidence.LOW, tuple(reasons)
    order = (Confidence.LOW, Confidence.MEDIUM, Confidence.HIGH)
    lowest = min((p.confidence for p in claim.parents), key=order.index)
    return ClaimStatus.VERIFIED, lowest, ()


def check_derived_claims(
    project: Path,
    *,
    results_text: str,
    conclusions: str,
    related: Sequence[Related],
    result_claims: Sequence[ClaimLedgerEntry],
    checker: ScopeChecker,
    log: EventLog,
    checked_at: str,
) -> list[ClaimLedgerEntry]:
    """Write the derived claims of the project's results; return them.

    An unchanged claim whose verdict the rule gives again keeps its entry,
    with a person's review of it. Claims no longer stated leave the ledger.
    """
    ledger = read_ledger(project)
    previous = {
        e.claim_hash: e
        for e in ledger.values()
        if e.type is ClaimType.DERIVED and e.span.file in (CONCLUSIONS_FILE, RESULTS_TEXT)
    }
    claims = _from_relations(conclusions, related, result_claims, checker)
    claims += _without_relation(results_text)
    number = next_claim_number(project, ledger)
    check = next_check(project, ledger)
    entries: dict[str, ClaimLedgerEntry] = {}
    for claim in claims:
        relation = claim.relation
        about = () if relation is None else (relation.kind.value, *relation.records)
        hashed = claim_hash(claim.text, [claim.span.file, *about])
        if hashed in entries:
            continue
        status, confidence, reasons = _verdict(claim)
        evidence = tuple(ClaimEvidence(evidence_type="claim", id=p.id) for p in claim.parents)
        old = previous.pop(hashed, None)
        if old is not None and old.trace is not None:
            machine = old.status if old.human is None else old.human.machine_status
            if (machine, old.reasons, old.evidence) == (status, reasons, evidence):
                entries[hashed] = old.model_copy(update={"span": claim.span})
                ledger[old.id] = entries[hashed]
                continue
        claim_id = old.id if old is not None else f"C{number:03d}"
        number += old is None
        check_id = f"k-{check:06d}"
        check += 1
        steps: dict[str, JsonValue] = {
            **claim.finding.steps,
            "relation": {
                "kind": None if relation is None else relation.kind.value,
                "records": [] if relation is None else list(relation.records),
                "parents": {p.id: p.status.value for p in claim.parents},
                "outcome": status.value,
            },
        }
        trace = VerificationTrace(
            schema_version=VerificationTrace.SCHEMA_VERSION,
            claim_id=claim_id,
            check_id=check_id,
            checked_at=checked_at,
            inputs=TraceInputs(
                protocol=CHECK,
                claim_hash=hashed,
                source_text_hashes={},
                prompt_versions={},
                models={},
            ),
            calls=claim.finding.calls,
            steps=steps,
            audit_sample=False,
        )
        entry = ClaimLedgerEntry(
            schema_version=ClaimLedgerEntry.SCHEMA_VERSION,
            id=claim_id,
            type=ClaimType.DERIVED,
            kind=ClaimKind.FINDING,
            text=claim.text,
            span=claim.span,
            status=status,
            confidence=confidence,
            needs_human=status is not ClaimStatus.VERIFIED,
            reasons=reasons,
            evidence=evidence,
            verified_by=(CHECK,),
            check_id=check_id,
            trace=write_trace(project, trace),
            claim_hash=hashed,
            checked_at=checked_at,
            human=None,
            relation=relation,
        )
        entries[hashed] = entry
        ledger[claim_id] = entry
        log.append(
            NewEvent(
                actor=ACTOR,
                type=EventType.VERIFICATION_RESULT,
                status=EventStatus.OK,
                data={
                    "check": RELATION_CHECK,
                    "reference": claim_id,
                    "outcome": status.value,
                    "reasons": " ".join(r.value for r in reasons) or None,
                    "resolved_by": check_id,
                },
            )
        )
    for gone in previous.values():
        ledger.pop(gone.id, None)
    write_ledger(project, ledger)
    return list(entries.values())


def claims_text(
    ledger: Mapping[str, ClaimLedgerEntry], past: Sequence[ClaimLedgerEntry] = ()
) -> list[str]:
    """The claims in words: how many of each type are verified, and each that is not.

    `past` are the reviewed claims that the ledger no longer holds.
    """
    lines = []
    for kind in ClaimType:
        own = [e for e in ledger.values() if e.type is kind]
        verified = sum(e.status is ClaimStatus.VERIFIED for e in own)
        lines.append(f"Claims of type {kind.value}: {len(own)}, {verified} verified")
    for entry in ledger.values():
        if entry.status is ClaimStatus.VERIFIED or entry.human is not None:
            continue
        why = f"{entry.status.value}: {reasons_text(entry)}"
        lines.append(f"Not verified: {entry.id} ({why}): {entry.text}")
    lines += [f"Earlier review: {line}" for line in review_lines(ledger, past)]
    return lines
