"""M2-14: the support check end to end, S1 to S6, on scripted model answers.

A project with one stored synthetic source; the model calls go through the
logged caller, answered in order by a scripted provider. No network.
"""

import json
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from mcp_fakes import new_project

from utux.core.project_claims import claims_text
from utux.errors import AssessorConfigError, BudgetExhaustedError, ModelProviderConfigError
from utux.events.log import EventLog
from utux.interfaces.model_provider import ModelRequest, ModelResponse
from utux.providers.scripted import ScriptedModelProvider, ScriptedReply
from utux.schemas.claim_ledger import CheckedText, ClaimLedgerEntry, ClaimStatus, Confidence, Reason
from utux.schemas.common import Tier
from utux.schemas.event import EventType
from utux.schemas.project_config import ProjectConfig
from utux.schemas.source_record import SourceRecord
from utux.sources.passages import split_passages
from utux.sources.store import write_source
from utux.verification.claims import TextUnit
from utux.verification.review import review_claim
from utux.verification.support import (
    DEFAULT_TIERS,
    ROLES,
    VerificationRun,
    past_reviews,
    reasons_text,
    resolve_routing,
    unchecked,
    verify_units,
    write_ledger,
)
from utux.verification.verify import verify_project
from utux.workspace.hashing import hash_bytes
from utux.workspace.layout import CLAIM_LEDGER_FILE, CONFIG_FILE, EVENT_LOG_FILE

RECORDS = Path(__file__).resolve().parents[1] / "fixtures" / "source_record" / "valid"
SOURCE = "doi:10.0000/synthetic-a"
TEXT = (
    "We compare synthetic methods. Method A reached 81.0 percent accuracy on dataset X. "
    "Method B reached 74.0 percent."
)
PID = next(p for p in split_passages(TEXT, CheckedText.ABSTRACT) if "Method A" in p.text).passage_id
UNIT_TEXT = "Method A reached 81.0 percent accuracy on dataset X [@doe2020]."
CITATIONS = {"doe2020": SOURCE}
MODELS = {
    "light": "openai/gpt-4o-mini",
    "standard": "openai/gpt-4.1-mini",
    "strong": "anthropic/claude-haiku-5.5",
}


def _configure(project: Path, profile: str | None = None, **models: Any) -> None:
    path = project / CONFIG_FILE
    config = ProjectConfig.from_yaml(path.read_text(encoding="utf-8"))
    document = config.model_dump(mode="json")
    if profile is not None:
        document["profile"] = profile
    document["models"] = {"tiers": MODELS, "roles": {}, "families": {}, **models}
    path.write_text(ProjectConfig.validate_document(document, "c").to_yaml(), encoding="utf-8")


def _store(project: Path, text: str | None = TEXT, source_id: str = SOURCE) -> None:
    name = "abstract_from_index.json" if text is not None else "no_text_stored.json"
    record = SourceRecord.from_json((RECORDS / name).read_text(encoding="utf-8"), name)
    update: dict[str, object] = {"source_id": source_id}
    if text is not None:
        update["text_hash"] = hash_bytes(text.encode("utf-8"))
    write_source(project, record.model_copy(update=update), text)


@pytest.fixture
def project(tmp_path: Path) -> Path:
    project = new_project(tmp_path)
    _configure(project)
    _store(project)
    return project


def _unit(text: str = UNIT_TEXT, start: int = 0) -> TextUnit:
    return TextUnit(file="literature.md", start=start, text=text)


# The answers of S1 to S5, in the order the check asks -----------------------------------------

S1 = {
    "claims": [
        {
            "text": "Synthetic method A reached 81.0 percent accuracy on dataset X.",
            "excerpt": "Method A reached 81.0 percent accuracy on dataset X",
            "citations": ["doe2020"],
            "kind": "finding",
        }
    ]
}
S2 = {
    "candidates": [
        {"source_id": SOURCE, "passage_id": PID, "quote": "Method A reached 81.0 percent accuracy"}
    ]
}
S3 = {
    "labels": [
        {
            "pair": "1",
            "label": "entails",
            "sentence": "Method A reached 81.0 percent accuracy on dataset X.",
            "rationale": "Synthetic.",
        }
    ]
}
_SLOTS = {
    "population": ["dataset x"],
    "method": "method a",
    "comparator": None,
    "outcome": ["accuracy"],
    "direction": "none",
    "magnitude": [{"value": 81.0, "unit": "%", "kind": "absolute", "shown": "81.0"}],
    "conditions": [],
    "certainty": "established",
    "study_type": "experimental",
    "causal": False,
}
S4 = {"claim": _SLOTS, "evidence": [{"pair": "1", **_SLOTS}]}
S5 = {
    "sources": [
        {
            "source_id": SOURCE,
            "label": "entails",
            "passage_id": PID,
            "quote": "Method A reached 81.0 percent accuracy",
        }
    ]
}
ALL = [S1, S2, S3, S4, S5]


class _Caller:
    """A logged-caller stand-in: scripted answers in order, the calls kept."""

    def __init__(self, answers: list[object], refuse_at: int | None = None) -> None:
        replies = [
            ScriptedReply(content=a if isinstance(a, str) else json.dumps(a)) for a in answers
        ]
        self.provider = ScriptedModelProvider(replies)
        self.calls: list[dict[str, object]] = []
        self.refuse_at = refuse_at

    def call(self, request: ModelRequest, **options: object) -> ModelResponse:
        if self.refuse_at is not None and len(self.calls) == self.refuse_at:
            raise BudgetExhaustedError("synthetic budget stop")
        self.calls.append({"request": request, **options})
        return self.provider.complete(request)


def _ledger(project: Path) -> list[ClaimLedgerEntry]:
    path = project / CLAIM_LEDGER_FILE
    if not path.exists():
        return []
    return [
        ClaimLedgerEntry.from_json(line, "ledger")
        for line in path.read_text(encoding="utf-8").splitlines()
    ]


def _events(project: Path, kind: EventType) -> list[Any]:
    return [e for e in EventLog(project / EVENT_LOG_FILE) if e.type is kind]


# Routing (maintainer, 2026-12-01) ----------------------------------------------------------------


def test_the_roles_and_default_tiers() -> None:
    assert ROLES == ("verifier_s1", "verifier_s2", "verifier_s3", "verifier_s4", "verifier_s5")
    assert DEFAULT_TIERS == {
        "verifier_s1": Tier.LIGHT,
        "verifier_s2": Tier.LIGHT,
        "verifier_s3": Tier.STANDARD,
        "verifier_s4": Tier.STANDARD,
        "verifier_s5": Tier.STRONG,
    }


def test_routing_resolves_each_role_to_its_tiers_model(project: Path) -> None:
    routing = resolve_routing(ProjectConfig.from_yaml((project / CONFIG_FILE).read_text()))
    assert routing.models == {
        "verifier_s1": MODELS["light"],
        "verifier_s2": MODELS["light"],
        "verifier_s3": MODELS["standard"],
        "verifier_s4": MODELS["standard"],
        "verifier_s5": MODELS["strong"],
    }
    assert (routing.independence.s3_family, routing.independence.s5_family) == (
        "openai",
        "anthropic",
    )


def test_a_role_can_be_routed_to_another_tier(project: Path) -> None:
    _configure(project, roles={"verifier_s1": "standard"})
    routing = resolve_routing(ProjectConfig.from_yaml((project / CONFIG_FILE).read_text()))
    assert routing.models["verifier_s1"] == MODELS["standard"]


def test_the_family_check_runs_on_the_resolved_models(project: Path) -> None:
    # S5 routed to the standard tier resolves to S3's model: one family.
    _configure(project, roles={"verifier_s5": "standard"})
    caller = _Caller([])
    with pytest.raises(AssessorConfigError, match="openai"):
        verify_units(project, [_unit()], CITATIONS, caller)
    assert caller.calls == []


def test_a_tier_without_a_model_is_refused(project: Path) -> None:
    # The `local` profile supplies no models; `default` would supply the
    # strong tier's (M3-02).
    _configure(project, "local", tiers={"light": MODELS["light"], "standard": MODELS["standard"]})
    with pytest.raises(ModelProviderConfigError, match="strong"):
        verify_units(project, [_unit()], CITATIONS, _Caller([]))


# One claim, end to end -------------------------------------------------------------------------


def test_one_claim_runs_s1_to_s6_and_is_recorded(project: Path) -> None:
    caller = _Caller(ALL)
    run = verify_units(project, [_unit()], CITATIONS, caller)
    # Each step with its role's model and its prompt version.
    assert [c["request"].model for c in caller.calls] == [  # type: ignore[attr-defined]
        MODELS["light"], MODELS["light"], MODELS["standard"], MODELS["standard"], MODELS["strong"],
    ]  # fmt: skip
    assert [c["actor"] for c in caller.calls] == [f"agent:verifier-s{n}" for n in range(1, 6)]
    assert all(c["run_id"] == run.run_id for c in caller.calls)
    (entry,) = _ledger(project)
    assert (entry.id, entry.status) == ("C001", ClaimStatus.VERIFIED)
    assert entry.trace is not None
    trace = json.loads((project / entry.trace).read_text(encoding="utf-8"))
    assert [c["actor"] for c in trace["calls"]] == [f"agent:verifier-s{n}" for n in range(1, 6)]
    assert trace["steps"]["s5"]["independence"]["s5_family_source"] == "prefix"
    (event,) = _events(project, EventType.VERIFICATION_RESULT)
    assert (event.data["reference"], event.data["outcome"]) == ("C001", "verified")
    assert (run.result, run.units_not_checked, run.claims) == ("complete", (), ("C001",))
    # The run's record keeps both families and how each was found.
    record = VerificationRun.from_json((project / run.path).read_text(encoding="utf-8"), "run")
    assert record.independence["s3_family"] == "openai"
    assert record.routing["verifier_s5"] == {"tier": "strong", "model": MODELS["strong"]}


def test_without_stored_text_it_stops_after_s2(project: Path) -> None:
    _store(project, None, "doi:10.0000/no-text")
    caller = _Caller([S1])
    run = verify_units(project, [_unit()], {"doe2020": "doi:10.0000/no-text"}, caller)
    assert len(caller.calls) == 1
    (entry,) = _ledger(project)
    assert (entry.status, entry.reasons) == (ClaimStatus.INSUFFICIENT_EVIDENCE, (Reason.NO_TEXT,))
    assert run.result == "complete"


def test_a_claim_without_a_citation_is_no_source_and_checks_nothing(project: Path) -> None:
    uncited = {
        "claims": [
            {
                "text": "Synthetic benchmarks are widely used.",
                "excerpt": "Synthetic benchmarks are widely used.",
                "citations": [],
                "kind": "background",
            }
        ]
    }
    caller = _Caller([uncited])
    verify_units(project, [_unit("Synthetic benchmarks are widely used.")], CITATIONS, caller)
    assert len(caller.calls) == 1
    (entry,) = _ledger(project)
    assert (entry.status, entry.reasons) == (ClaimStatus.INSUFFICIENT_EVIDENCE, (Reason.NO_SOURCE,))


# The cache and re-verification (RFC-001 section 7) ---------------------------------------------


def test_an_unchanged_claim_is_never_checked_twice(project: Path) -> None:
    verify_units(project, [_unit()], CITATIONS, _Caller(ALL))
    second = _Caller([S1])
    run = verify_units(project, [_unit()], CITATIONS, second)
    assert len(second.calls) == 1  # only S1
    (entry,) = _ledger(project)
    assert entry.check_id == "k-000001"
    assert run.claims_cached == ("C001",)
    assert len(_events(project, EventType.VERIFICATION_RESULT)) == 1


def test_a_changed_source_text_checks_the_claim_again(project: Path) -> None:
    verify_units(project, [_unit()], CITATIONS, _Caller(ALL))
    changed = TEXT + " The code is public."
    _store(project, changed)
    # Passage ids follow the text's hash, so the answers name the new ones.
    new = next(
        p for p in split_passages(changed, CheckedText.ABSTRACT) if "Method A" in p.text
    ).passage_id
    answers = json.loads(json.dumps(ALL).replace(PID, new))
    second = _Caller(answers)
    verify_units(project, [_unit()], CITATIONS, second)
    assert len(second.calls) == 5
    (entry,) = _ledger(project)
    assert (entry.id, entry.check_id) == ("C001", "k-000002")


# Units not checked (maintainer, 2026-12-01) -------------------------------------------------------


def test_a_unit_s1_cannot_read_is_not_checked_and_the_run_is_incomplete(project: Path) -> None:
    caller = _Caller(["not json", "still not json", *ALL])
    run = verify_units(project, [_unit(), _unit(start=100)], CITATIONS, caller)
    assert run.result == "incomplete"
    (failed,) = run.units_not_checked
    assert (failed.start, failed.reason) == (0, "claim_extraction_failed")
    (error,) = _events(project, EventType.ERROR)
    assert error.status_reason == "claim_extraction_failed"
    lines = run.summary_lines()
    assert lines[0] == "1 text unit was not checked."
    assert any("incomplete" in line for line in lines)
    assert not any("fully verified" in line for line in lines)
    assert [e.id for e in _ledger(project)] == ["C001"]


def test_a_step_that_fails_leaves_its_claim_unverified_and_the_run_incomplete(
    project: Path,
) -> None:
    # S3 answers invalidly twice.
    caller = _Caller([S1, S2, "not json", "still not json"])
    run = verify_units(project, [_unit()], CITATIONS, caller)
    (entry,) = _ledger(project)
    assert entry.status is ClaimStatus.UNVERIFIED
    assert run.result == "incomplete"
    assert run.claims_not_checked[0].claim_id == "C001"
    assert "1 claim was not checked." in run.summary_lines()


def test_a_budget_stop_leaves_no_partial_entry_and_stops_the_run(project: Path) -> None:
    caller = _Caller(ALL * 2, refuse_at=3)
    run = verify_units(project, [_unit(), _unit(start=100)], CITATIONS, caller)
    assert _ledger(project) == []
    assert not (project / "verification" / "C001").exists()
    assert run.stopped_by == "budget_exhausted"
    assert [u.reason for u in run.units_not_checked] == ["budget_exhausted", "budget_exhausted"]
    assert run.summary_lines()[0] == "2 text units were not checked."


def test_a_crash_in_the_middle_leaves_no_partial_ledger_entry(project: Path) -> None:
    class _Crash(_Caller):
        def call(self, request: ModelRequest, **options: object) -> ModelResponse:
            if len(self.calls) == 4:
                raise RuntimeError("synthetic crash")
            return super().call(request, **options)

    with pytest.raises(RuntimeError):
        verify_units(project, [_unit()], CITATIONS, _Crash(ALL))
    assert _ledger(project) == []
    assert not (project / "verification" / "C001").exists()
    # The next run starts clean and checks the claim.
    verify_units(project, [_unit()], CITATIONS, _Caller(ALL))
    assert [e.status for e in _ledger(project)] == [ClaimStatus.VERIFIED]


FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "verification_run"


@pytest.mark.parametrize("path", sorted((FIXTURES / "valid").glob("*.json")), ids=lambda p: p.name)
def test_valid_run_records_round_trip(path: Path) -> None:
    run = VerificationRun.from_json(path.read_text(encoding="utf-8"), path.name)
    assert json.loads(run.to_json()) == json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "path", sorted((FIXTURES / "invalid").glob("*.json")), ids=lambda p: p.name
)
def test_invalid_run_records_are_refused(path: Path) -> None:
    from utux.errors import ContractValidationError

    with pytest.raises(ContractValidationError):
        VerificationRun.from_json(path.read_text(encoding="utf-8"), path.name)


def test_a_verifier_step_asks_again_at_its_own_tier_and_never_escalates(project: Path) -> None:
    """M3-03 (maintainer, 2026-12-28): S1 to S5 keep RFC-001's same-tier re-ask (ADR-0025)."""
    caller = _Caller([S1, S2, "not json", S3, S4, S5])
    verify_units(project, [_unit()], CITATIONS, caller)
    models = [c["request"].model for c in caller.calls]  # type: ignore[attr-defined]
    assert models == [
        MODELS["light"],
        MODELS["light"],
        MODELS["standard"],
        MODELS["standard"],
        MODELS["standard"],
        MODELS["strong"],
    ]
    assert all(c.get("escalated_from") is None for c in caller.calls)


# Nothing that was not checked is silent (M3-10) --------------------------------------------------


def _write(project: Path, *statements: str) -> list[TextUnit]:
    text = "".join(f"{s}\n" for s in statements)
    (project / "literature.md").write_text(text, encoding="utf-8")
    return [_unit(s, text.index(s)) for s in statements]


OTHER_TEXT = "Method B reached 74.0 percent accuracy on dataset X [@doe2020]."
INVENTED = {"claims": [{**S1["claims"][0], "excerpt": "Method C reached 99.0 percent"}]}


def test_a_statement_s1_cannot_read_is_named_with_its_problems(project: Path) -> None:
    units = _write(project, UNIT_TEXT, OTHER_TEXT)
    run = verify_units(project, units, CITATIONS, _Caller([*ALL, "not json", INVENTED]))
    (failed,) = run.units_not_checked
    assert failed.text == OTHER_TEXT
    first, second = failed.problems
    assert first == "the answer is not a JSON object"
    assert "Method C reached 99.0 percent" in second
    (left,) = unchecked(project)
    assert (left.file, left.text, left.reason, left.problems) == (
        "literature.md", OTHER_TEXT, "claim_extraction_failed", (first, second),
    )  # fmt: skip
    # The record is a file of the project, and nothing of the statement is in the ledger.
    record = VerificationRun.from_json((project / run.path).read_text(encoding="utf-8"), "run")
    assert record.units_not_checked == run.units_not_checked
    assert [e.id for e in _ledger(project)] == ["C001"]


def test_a_statement_is_unchecked_until_a_run_reads_it_or_it_is_gone(project: Path) -> None:
    units = _write(project, UNIT_TEXT)
    verify_units(project, units, CITATIONS, _Caller(["not json", "not json"]))
    assert len(unchecked(project)) == 1
    # A run on another file says nothing of this one.
    other = TextUnit(file="results.md", start=0, text=UNIT_TEXT)
    (project / "results.md").write_text(UNIT_TEXT, encoding="utf-8")
    verify_units(project, [other], CITATIONS, _Caller(ALL))
    assert len(unchecked(project)) == 1
    verify_units(project, units, CITATIONS, _Caller([S1]))
    assert unchecked(project) == ()
    verify_units(project, units, CITATIONS, _Caller(["not json", "not json"]))
    _write(project, OTHER_TEXT)
    assert unchecked(project) == ()


def test_an_earlier_verdict_goes_when_its_statement_can_no_longer_be_read(project: Path) -> None:
    units = _write(project, UNIT_TEXT)
    verify_units(project, units, CITATIONS, _Caller(ALL))
    assert [e.status for e in _ledger(project)] == [ClaimStatus.VERIFIED]
    verify_units(project, units, CITATIONS, _Caller(["not json", "not json"]))
    assert _ledger(project) == []


def test_a_claim_whose_step_failed_says_so_and_is_checked_again(project: Path) -> None:
    units = _write(project, UNIT_TEXT)
    verify_units(project, units, CITATIONS, _Caller([S1, S2, "not json", "not json"]))
    (entry,) = _ledger(project)
    assert (entry.status, entry.reasons) == (ClaimStatus.UNVERIFIED, (Reason.CHECK_FAILED,))
    (left,) = unchecked(project)
    assert (left.claim_id, left.reason) == ("C001", "s3: SemanticAgreementError")
    # It has no verdict to keep, so the next run checks it, and is complete only then.
    run = verify_units(project, units, CITATIONS, _Caller(ALL))
    assert (run.result, run.claims_cached) == ("complete", ())
    assert [e.status for e in _ledger(project)] == [ClaimStatus.VERIFIED]
    assert unchecked(project) == ()


def test_a_claim_of_a_failed_reference_says_so(project: Path) -> None:
    verify_units(project, [_unit()], CITATIONS, _Caller([S1]), failed_references={SOURCE})
    (entry,) = _ledger(project)
    assert (entry.status, entry.reasons) == (ClaimStatus.UNVERIFIED, (Reason.REFERENCE_FAILED,))


def test_a_claim_supported_only_in_part_says_so(project: Path) -> None:
    partial = {"labels": [{**S3["labels"][0], "label": "partial"}]}
    verify_units(project, [_unit()], CITATIONS, _Caller([S1, S2, partial, S4, S5]))
    (entry,) = _ledger(project)
    assert entry.status is ClaimStatus.PARTIALLY_SUPPORTED
    assert entry.reasons == (Reason.PARTIAL_SUPPORT,)


@pytest.mark.parametrize(
    ("status", "shown"),
    [
        (ClaimStatus.PARTIALLY_SUPPORTED, "partial_support"),
        (ClaimStatus.CONTRADICTED, "its source says otherwise"),
        (ClaimStatus.UNVERIFIED, "no reason was recorded"),
    ],
)
def test_an_entry_without_reasons_never_reads_as_a_contradiction_unless_it_is_one(
    project: Path, status: ClaimStatus, shown: str
) -> None:
    """An entry of a run before `partial_support` existed has none, and is kept (M3-10)."""
    verify_units(project, [_unit()], CITATIONS, _Caller(ALL))
    (entry,) = _ledger(project)
    old = entry.model_copy(update={"status": status, "reasons": (), "confidence": Confidence.LOW})
    assert reasons_text(old) == shown
    (line,) = [x for x in claims_text({old.id: old}) if x.startswith("Not verified")]
    assert f"({status.value}: {shown})" in line
    write_ledger(project, {old.id: old})
    result = verify_project(project, _Caller([]), {})
    report = (project / "verification.md").read_text(encoding="utf-8")
    assert result.counts[status] == 1
    assert f"- Reasons: {shown}" in report


# A statement that is read again (M3-10) ----------------------------------------------------------

REWORDED = {"claims": [{**S1["claims"][0], "text": "Method A's accuracy on dataset X is 81.0%."}]}
AGAIN = [S2, S3, S4, S5]


def _texts(project: Path) -> dict[str, str]:
    return {e.id: e.text for e in _ledger(project)}


@pytest.mark.parametrize("file", ["literature.md", "results.md"])
def test_the_claims_of_the_last_reading_replace_the_earlier_ones(project: Path, file: str) -> None:
    (project / file).write_text(UNIT_TEXT, encoding="utf-8")
    units = [TextUnit(file=file, start=0, text=UNIT_TEXT)]
    verify_units(project, units, CITATIONS, _Caller(ALL))
    verify_units(project, units, CITATIONS, _Caller([REWORDED, *AGAIN]))
    assert _texts(project) == {"C002": REWORDED["claims"][0]["text"]}
    assert past_reviews(project) == ()


def test_a_statement_that_moved_replaces_its_own_claims_and_no_others(project: Path) -> None:
    units = _write(project, UNIT_TEXT, OTHER_TEXT)
    other = {
        "claims": [
            {
                **S1["claims"][0],
                "text": "Method B reached 74.0 percent.",
                "excerpt": "Method B reached 74.0 percent accuracy",
            }
        ]
    }
    verify_units(project, units, CITATIONS, _Caller([*ALL, other, *AGAIN]))
    # The two change places, so each old span lies on the other statement.
    units = _write(project, OTHER_TEXT, UNIT_TEXT)
    verify_units(project, units[1:], CITATIONS, _Caller([REWORDED, *AGAIN]))
    assert _texts(project) == {
        "C002": "Method B reached 74.0 percent.",
        "C003": REWORDED["claims"][0]["text"],
    }
    # With all of the file checked, a statement that left it takes its claims along.
    units = _write(project, UNIT_TEXT)
    verify_units(project, units, CITATIONS, _Caller([REWORDED]), whole=True)
    assert set(_texts(project)) == {"C003"}


def _reviewed(project: Path) -> tuple[list[TextUnit], ClaimLedgerEntry]:
    units = _write(project, UNIT_TEXT)
    verify_units(project, units, CITATIONS, _Caller(ALL))
    return units, review_claim(
        project, "C001", ClaimStatus.PARTIALLY_SUPPORTED, note="A synthetic note.", person="alex"
    )


def test_a_review_is_kept_with_its_old_wording_and_not_moved_to_the_new(project: Path) -> None:
    units, entry = _reviewed(project)
    verify_units(project, units, CITATIONS, _Caller([REWORDED, *AGAIN]))
    (now,) = _ledger(project)
    assert (now.id, now.human, now.status) == ("C002", None, ClaimStatus.VERIFIED)
    assert past_reviews(project) == (entry,)
    lines = claims_text({now.id: now}, past_reviews(project))
    (line,) = [x for x in lines if "human:alex" in x]
    assert "C001" in line
    assert "no longer in the text" in line
    assert entry.text in line
    (project / "literature.md").write_text(UNIT_TEXT, encoding="utf-8")
    verify_project(project, _Caller([]), {})
    report = (project / "verification.md").read_text(encoding="utf-8")
    kept = report.split("## Earlier reviews")[1]
    assert "no longer in the text" in kept
    assert entry.text in kept
    assert "A synthetic note." in kept


def test_a_review_outlives_every_way_its_claim_can_go(project: Path) -> None:
    units, entry = _reviewed(project)
    # The statement cannot be read.
    verify_units(project, units, CITATIONS, _Caller(["not json", "not json"]))
    assert _ledger(project) == []
    assert past_reviews(project) == (entry,)
    # A number used once names one claim: the next claim is not C001 again.
    verify_units(project, units, CITATIONS, _Caller([REWORDED, *AGAIN]))
    assert set(_texts(project)) == {"C002"}
    # An empty ledger, and one written twice, keep it once.
    write_ledger(project, {})
    write_ledger(project, {})
    assert past_reviews(project) == (entry,)


def test_a_review_of_a_claim_that_is_checked_again_is_kept(project: Path) -> None:
    units, entry = _reviewed(project)
    _store(project, TEXT + " A synthetic erratum.")
    verify_units(project, units, CITATIONS, _Caller(ALL))
    (now,) = _ledger(project)
    assert (now.id, now.human) == ("C001", None)
    assert past_reviews(project) == (entry,)
    (line,) = [x for x in claims_text({now.id: now}, past_reviews(project)) if "human:alex" in x]
    assert "checked again" in line
    assert "no longer in the text" not in line


def test_a_review_stands_again_when_its_wording_comes_back_unchanged(project: Path) -> None:
    units, entry = _reviewed(project)
    verify_units(project, units, CITATIONS, _Caller([REWORDED, *AGAIN]))
    run = verify_units(project, units, CITATIONS, _Caller([S1]))
    assert run.claims_cached == ("C001",)
    assert _ledger(project) == [entry]
    assert past_reviews(project) == ()
    # Not when the source's text has changed since.
    verify_units(project, units, CITATIONS, _Caller([REWORDED, *AGAIN]))
    _store(project, TEXT + " A synthetic erratum.")
    verify_units(project, units, CITATIONS, _Caller(ALL))
    assert [e.human for e in _ledger(project)] == [None]
    assert past_reviews(project) == (entry,)


def test_the_first_of_two_reviews_is_kept_too(project: Path) -> None:
    _, entry = _reviewed(project)
    now = review_claim(project, "C001", ClaimStatus.VERIFIED, note=None, person="jane")
    assert past_reviews(project) == (entry,)
    (line,) = [x for x in claims_text({now.id: now}, past_reviews(project)) if "human:alex" in x]
    assert "replaced by a later review" in line


def test_a_verdict_of_the_earlier_protocol_is_checked_again_and_its_review_is_kept(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # M3-20: the rule for omitted details changed what S4's answer means.
    monkeypatch.setattr("utux.verification.support.CHECK", "support_check@1")
    units, entry = _reviewed(project)
    monkeypatch.undo()
    run = verify_units(project, units, CITATIONS, _Caller(ALL))
    assert run.claims_cached == ()
    assert [e.human for e in _ledger(project)] == [None]
    assert past_reviews(project) == (entry,)
