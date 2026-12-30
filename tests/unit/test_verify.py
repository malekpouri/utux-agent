"""M2-16: `utux verify`, the review of a claim, and the status counts.

Scripted model answers (those of the M2-14 tests) and scripted literature
sources; every document, reference and record is synthetic. No network.
"""

import json
import sys
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from mcp_fakes import new_project
from test_support_check import (
    ALL,
    MODELS,
    SOURCE,
    TEXT,
    UNIT_TEXT,
    _Caller,
    _configure,
    _events,
    _ledger,
)

from utux.errors import ClaimReviewError, CostEstimateError
from utux.events.log import EventLog
from utux.interfaces.literature_source import FetchedSource, WorkMetadata
from utux.schemas.claim_ledger import CheckedText, ClaimStatus, ClaimType, Confidence
from utux.schemas.event import EventStatus, EventType, NewEvent
from utux.schemas.project_config import ProjectConfig
from utux.schemas.result_record import ResultRecord
from utux.schemas.source_record import Author, Redistribution, SourceVersion
from utux.sources.scripted import ScriptedLiteratureSource
from utux.sources.store import read_source, record_for, storage_terms
from utux.verification.record import VerificationTrace, trace_path
from utux.verification.review import review_claim
from utux.verification.support import past_reviews, read_ledger, resolve_routing, write_ledger
from utux.verification.verify import REPORT_FILE, estimate_cost, verify_project
from utux.workspace.hashing import hash_bytes
from utux.workspace.layout import CONFIG_FILE, EVENT_LOG_FILE, RESULTS_FILE

NOW = datetime(2026, 12, 15, 10, 0, tzinfo=UTC)
TITLE = "A synthetic study of method A"
BIB = (
    "@article{doe2020,\n"
    f"  title = {{{TITLE}}},\n"
    "  author = {Doe, Jane and Roe, Richard},\n"
    "  doi = {10.0000/synthetic-a},\n"
    "  year = {2020},\n"
    "}\n"
)
DOCUMENT = f"# A synthetic note\n\n{UNIT_TEXT}\n\nFigure 1: Accuracy of method A [@doe2020].\n"


def _clock() -> datetime:
    return NOW


def _work(text: str | None = TEXT, licence: str | None = None) -> FetchedSource:
    return FetchedSource(
        metadata=WorkMetadata(
            identifier=SOURCE,
            title=TITLE,
            authors=(Author(family="Doe", given="Jane"),),
            year=2020,
        ),
        text=text,
        checked_text=None if text is None else CheckedText.ABSTRACT,
        source_version=SourceVersion.INDEX_ABSTRACT,
        licence=licence,
        extraction_method=None if text is None else "crossref_jats_abstract",
    )


def _sources(*works: FetchedSource) -> dict[str, ScriptedLiteratureSource]:
    return {
        "crossref": ScriptedLiteratureSource(list(works), name="crossref"),
        "openalex": ScriptedLiteratureSource([], name="openalex"),
        "arxiv": ScriptedLiteratureSource([], name="arxiv"),
    }


def _budget(project: Path, **budget: Any) -> None:
    path = project / CONFIG_FILE
    document = ProjectConfig.from_yaml(path.read_text(encoding="utf-8")).model_dump(mode="json")
    document["budget"] = {**document["budget"], **budget}
    path.write_text(ProjectConfig.validate_document(document, "c").to_yaml(), encoding="utf-8")


@pytest.fixture
def project(tmp_path: Path) -> Path:
    project = new_project(tmp_path)
    _configure(project)
    _budget(project, allow_unknown_cost=True)
    return project


@pytest.fixture
def document(tmp_path: Path) -> tuple[Path, Path]:
    paper = tmp_path / "outside" / "note.md"
    paper.parent.mkdir()
    paper.write_text(DOCUMENT, encoding="utf-8")
    bib = tmp_path / "outside" / "note.bib"
    bib.write_text(BIB, encoding="utf-8")
    return paper, bib


def _past_call(project: Path, model: str, cost: float) -> None:
    EventLog(project / EVENT_LOG_FILE).append(
        NewEvent(
            actor="agent:verifier-s1",
            type=EventType.MODEL_CALL,
            status=EventStatus.OK,
            model=model,
            tokens_in=10,
            tokens_out=10,
            cost_usd=cost,
            prompt_version="synthetic@1",
            data={"provider": "scripted", "is_external": False},
        )
    )


# --document: the review-only mode ------------------------------------------------------------


def test_a_document_is_checked_end_to_end(project: Path, document: tuple[Path, Path]) -> None:
    paper, bib = document
    caller = _Caller(ALL)
    result = verify_project(
        project, caller, _sources(_work()), document=paper, bib=bib, clock=_clock
    )
    # The document and its bibliography are copied in, so the ledger's spans are project files.
    assert result.document == "paper/note.md"
    assert (project / "paper" / "note.md").read_text(encoding="utf-8") == DOCUMENT
    assert (project / "paper" / "note.bib").read_text(encoding="utf-8") == BIB
    (entry,) = _ledger(project)
    assert (entry.id, entry.status, entry.type) == (
        "C001",
        ClaimStatus.VERIFIED,
        ClaimType.LITERATURE,
    )
    assert entry.span.file == "paper/note.md"
    assert len(caller.calls) == 5
    # The fetched source is stored: an abstract from an API, for checking only.
    stored = read_source(project, SOURCE)
    assert stored.text == TEXT
    assert stored.record.storage_permitted is True
    assert stored.record.redistribution is Redistribution.NONE
    assert stored.record.extraction_quality is not None
    assert stored.record.extraction_quality.value == "clean"
    assert stored.record.retrieval_route == "crossref"
    assert result.run is not None
    assert result.run.result == "complete"


def test_the_report(project: Path, document: tuple[Path, Path]) -> None:
    paper, bib = document
    verify_project(project, _Caller(ALL), _sources(_work()), document=paper, bib=bib, clock=_clock)
    report = (project / REPORT_FILE).read_text(encoding="utf-8")
    assert "# Verification" in report
    assert "verified: 1" in report
    assert "C001" in report
    # Only the short quote and its offsets; never the stored text beyond it.
    assert "Method A reached 81.0 percent accuracy" in report
    assert "Method B reached 74.0 percent" not in report
    assert "abstract" in report.lower()
    assert "Figure and table captions are not read" in report
    assert "verified means supported by the text that was checked" in report.lower()


def test_the_estimate_is_logged_as_an_estimate(project: Path, document: tuple[Path, Path]) -> None:
    paper, bib = document
    result = verify_project(
        project, _Caller(ALL), _sources(_work()), document=paper, bib=bib, clock=_clock
    )
    assert result.estimate is not None
    # One unit for S1, one citation of a fetched source for S2 to S5.
    assert result.estimate.calls == 5
    # No past calls: every price is unknown, and allow_unknown_cost lets it go on.
    assert result.estimate.usd is None
    assert set(result.estimate.unknown_models) == set(MODELS.values())
    (event,) = _events(project, EventType.COST_ESTIMATE)
    assert event.status is EventStatus.OK
    assert event.data["estimated_cost_usd"] is None
    assert event.data["calls"] == 5
    assert event.cost_usd is None


def test_an_unknown_price_is_refused_without_allow_unknown_cost(
    project: Path, document: tuple[Path, Path]
) -> None:
    paper, bib = document
    _budget(project, allow_unknown_cost=False)
    caller = _Caller(ALL)
    with pytest.raises(CostEstimateError, match="openai/gpt-4o-mini"):
        verify_project(project, caller, _sources(_work()), document=paper, bib=bib, clock=_clock)
    assert caller.calls == []
    (event,) = _events(project, EventType.COST_ESTIMATE)
    assert (event.status, event.status_reason) == (EventStatus.REFUSED, "unknown_cost")
    assert _ledger(project) == []


def test_an_estimate_over_the_remaining_budget_is_refused(
    project: Path, document: tuple[Path, Path]
) -> None:
    paper, bib = document
    for model in MODELS.values():
        _past_call(project, model, 0.5)
    caller = _Caller(ALL)
    # 5 calls at 0.5 USD each is 2.5 USD; the budget is 1 USD, of which 1.5 is spent.
    with pytest.raises(CostEstimateError, match=r"2\.5"):
        verify_project(project, caller, _sources(_work()), document=paper, bib=bib, clock=_clock)
    assert caller.calls == []
    (event,) = _events(project, EventType.COST_ESTIMATE)
    assert (event.status, event.status_reason) == (EventStatus.REFUSED, "estimate_exceeds_budget")
    assert event.data["estimated_cost_usd"] == 2.5


def test_the_estimate_uses_the_mean_cost_per_model(project: Path) -> None:
    _past_call(project, MODELS["light"], 0.001)
    _past_call(project, MODELS["light"], 0.003)
    _past_call(project, MODELS["standard"], 0.01)
    _past_call(project, MODELS["strong"], 0.02)
    config = ProjectConfig.from_yaml((project / CONFIG_FILE).read_text(encoding="utf-8"))
    estimate = estimate_cost(project, resolve_routing(config), units=2, claims=3)
    # light (S1, S2): (2 + 3) x 0.002 = 0.010; standard (S3, S4): 6 x 0.01 = 0.06;
    # strong (S5): 3 x 0.02 = 0.06. In all 0.13.
    assert estimate.calls == 14
    assert estimate.usd == Decimal("0.13")
    assert estimate.unknown_models == ()
    # The upper bound assumes one re-ask per step: twice the estimate (2026-12-15).
    assert estimate.upper_calls == 28
    assert estimate.upper_usd == Decimal("0.26")


def test_the_upper_bound_of_an_unknown_price_is_unknown(project: Path) -> None:
    config = ProjectConfig.from_yaml((project / CONFIG_FILE).read_text(encoding="utf-8"))
    estimate = estimate_cost(project, resolve_routing(config), units=1, claims=1)
    assert (estimate.calls, estimate.upper_calls) == (5, 10)
    assert estimate.usd is None
    assert estimate.upper_usd is None


def test_the_budget_check_uses_the_estimate_not_the_upper_bound(
    project: Path, document: tuple[Path, Path]
) -> None:
    paper, bib = document
    # Past calls of 0.1 USD per model: 0.3 spent, 0.7 left. The estimate is
    # 5 x 0.1 = 0.5, within what is left; the upper bound, 1.0, is not.
    for model in MODELS.values():
        _past_call(project, model, 0.1)
    result = verify_project(
        project, _Caller(ALL), _sources(_work()), document=paper, bib=bib, clock=_clock
    )
    assert result.estimate is not None
    assert result.estimate.usd == Decimal("0.5")
    assert result.estimate.upper_usd == Decimal("1.0")
    (event,) = _events(project, EventType.COST_ESTIMATE)
    assert event.status is EventStatus.OK
    assert event.data["estimated_cost_usd"] == 0.5


def test_a_reference_that_fails_existence_leaves_its_claims_unverified(
    project: Path, tmp_path: Path
) -> None:
    paper = tmp_path / "paper.md"
    paper.write_text(DOCUMENT, encoding="utf-8")
    bib = tmp_path / "paper.bib"
    bib.write_text(BIB.replace(TITLE, "An entirely different synthetic title"), encoding="utf-8")
    caller = _Caller(ALL[:1])
    verify_project(project, caller, _sources(_work()), document=paper, bib=bib, clock=_clock)
    # Only S1: no model call for a claim whose reference failed.
    assert len(caller.calls) == 1
    (entry,) = _ledger(project)
    assert entry.status is ClaimStatus.UNVERIFIED
    report = (project / REPORT_FILE).read_text(encoding="utf-8")
    assert "doe2020" in report
    assert "title_mismatch" in report


def test_an_unresolvable_reference_leaves_its_claims_unverified(
    project: Path, document: tuple[Path, Path]
) -> None:
    from utux.errors import LiteratureUnavailableError
    from utux.sources.scripted import ScriptedWork

    paper, bib = document
    down = ScriptedWork(error=LiteratureUnavailableError("synthetic outage"))
    sources = {
        name: ScriptedLiteratureSource([], every_call=down, name=name)
        for name in ("crossref", "openalex", "arxiv")
    }
    caller = _Caller(ALL[:1])
    verify_project(project, caller, sources, document=paper, bib=bib, clock=_clock)
    assert len(caller.calls) == 1
    (entry,) = _ledger(project)
    assert entry.status is ClaimStatus.UNVERIFIED
    assert "existence_check_incomplete" in (project / REPORT_FILE).read_text(encoding="utf-8")


def test_a_malformed_bibliography_stops_before_any_call(project: Path, tmp_path: Path) -> None:
    from utux.errors import BibTeXError

    paper = tmp_path / "paper.md"
    paper.write_text(DOCUMENT, encoding="utf-8")
    bib = tmp_path / "paper.bib"
    bib.write_text("@article{broken,\n  title {no equals},\n}\n", encoding="utf-8")
    caller = _Caller(ALL)
    with pytest.raises(BibTeXError, match=r"paper\.bib:2"):
        verify_project(project, caller, _sources(_work()), document=paper, bib=bib, clock=_clock)
    assert caller.calls == []


# The project's results.md --------------------------------------------------------------------


def _record(rid: str, value: float, split: str = "cv5") -> ResultRecord:
    return ResultRecord(
        schema_version=1,
        id=rid,
        metric="accuracy",
        value=value,
        unit="score",
        dataset="breast_cancer",
        model="logistic_regression",
        split=split,
        run_id="r001",
        source="runs/r001/outputs/metrics.json",
        tolerance=0.005,
    )


RESULTS = (
    "# Results\n\n"
    "Under 5-fold cross-validation, logistic regression reached 0.95 [R0001].\n\n"
    "On the test split, logistic regression reached 0.91 [R0002].\n\n"
    "Another model reached 0.88 overall.\n"
)


@pytest.fixture
def results_project(project: Path) -> Path:
    records = [_record("R0001", 0.9512), _record("R0002", 0.9131)]
    (project / RESULTS_FILE).write_text(
        "".join(r.to_json_line() for r in records), encoding="utf-8"
    )
    (project / "results.md").write_text(RESULTS, encoding="utf-8")
    return project


def test_results_md_numbers_become_result_claims(results_project: Path) -> None:
    caller = _Caller([])
    result = verify_project(results_project, caller, _sources(), clock=_clock)
    assert caller.calls == []
    assert result.estimate is None
    entries = {e.text: e for e in _ledger(results_project)}
    right = entries["Under 5-fold cross-validation, logistic regression reached 0.95 [R0001]."]
    assert (right.type, right.status, right.confidence) == (
        ClaimType.RESULT,
        ClaimStatus.VERIFIED,
        Confidence.HIGH,
    )
    assert right.verified_by == ("numeric_check@2",)
    assert [e.model_dump(mode="json") for e in right.evidence] == [
        {"evidence_type": "result_record", "id": "R0001"}
    ]
    # The M1-16 finding: "test split" for a cv5 record. Found by rule, so
    # contradicted; confidence stays low (spec section 8, RFC-001 section 6).
    wrong = entries["On the test split, logistic regression reached 0.91 [R0002]."]
    assert (wrong.status, wrong.confidence) == (ClaimStatus.CONTRADICTED, Confidence.LOW)
    assert [r.value for r in wrong.reasons] == ["context_mismatch"]
    assert wrong.span.file == "results.md"
    checks = _events(results_project, EventType.VERIFICATION_RESULT)
    assert {e.data["check"] for e in checks} == {"numeric_traceability"}
    report = (results_project / REPORT_FILE).read_text(encoding="utf-8")
    assert "untraced_number" in report
    assert "0.88" in report


def test_an_unknown_record_is_unverified(results_project: Path) -> None:
    (results_project / "results.md").write_text("# Results\n\nIt reached 0.95 [R0009].\n")
    verify_project(results_project, _Caller([]), _sources(), clock=_clock)
    (entry,) = _ledger(results_project)
    assert (entry.status, entry.confidence) == (ClaimStatus.UNVERIFIED, Confidence.LOW)
    assert [r.value for r in entry.reasons] == ["unknown_record"]


def test_a_second_run_keeps_unchanged_result_claims(results_project: Path) -> None:
    verify_project(results_project, _Caller([]), _sources(), clock=_clock)
    first = {e.id: e for e in _ledger(results_project)}
    verify_project(results_project, _Caller([]), _sources(), clock=_clock)
    second = {e.id: e for e in _ledger(results_project)}
    assert first == second


def test_every_result_claim_has_its_trace_and_event(results_project: Path) -> None:
    """M2 exit criterion 3 for numbers (maintainer, 2026-12-28): ledger entry, trace, event."""
    (results_project / "results.md").write_text(
        RESULTS + "\nIt also reached 0.95 [R0009].\n", encoding="utf-8"
    )
    verify_project(results_project, _Caller([]), _sources(), clock=_clock)
    entries = [e for e in _ledger(results_project) if e.type is ClaimType.RESULT]
    assert len(entries) == 3
    records = {
        r.id: r
        for r in (
            ResultRecord.from_json(line, RESULTS_FILE)
            for line in (results_project / RESULTS_FILE).read_text().splitlines()
        )
    }
    events = _events(results_project, EventType.VERIFICATION_RESULT)
    for entry in entries:
        assert entry.check_id is not None
        assert entry.trace == trace_path(entry.id, entry.check_id)
        trace = VerificationTrace.from_json(
            (results_project / entry.trace).read_text(encoding="utf-8"), entry.trace
        )
        assert (trace.claim_id, trace.check_id) == (entry.id, entry.check_id)
        assert trace.inputs.protocol == "numeric_check@2"
        assert trace.inputs.claim_hash == entry.claim_hash
        assert (trace.inputs.prompt_versions, trace.inputs.models, trace.calls) == ({}, {}, ())
        assert trace.audit_sample is False
        step = trace.steps["numeric"]
        assert isinstance(step, dict)
        record_id = step["record_id"]
        assert isinstance(record_id, str)
        if record_id in records:
            assert trace.inputs.source_text_hashes == {
                record_id: hash_bytes(records[record_id].to_json_line().encode("utf-8"))
            }
        else:
            assert trace.inputs.source_text_hashes == {}
        assert step["outcome"] == entry.status.value
        assert step["findings"] == [r.value for r in entry.reasons]
        (event,) = [e for e in events if e.data["reference"] == entry.id]
        assert event.data["resolved_by"] == entry.check_id


def test_a_result_claim_without_a_trace_is_checked_again(results_project: Path) -> None:
    verify_project(results_project, _Caller([]), _sources(), clock=_clock)
    ledger = read_ledger(results_project)
    write_ledger(
        results_project,
        {cid: e.model_copy(update={"trace": None}) for cid, e in ledger.items()},
    )
    verify_project(results_project, _Caller([]), _sources(), clock=_clock)
    for entry in _ledger(results_project):
        assert entry.trace is not None
        assert (results_project / entry.trace).is_file()


def test_results_md_with_a_cited_paragraph_goes_to_s1(results_project: Path) -> None:
    (results_project / "references.bib").write_text(BIB, encoding="utf-8")
    (results_project / "results.md").write_text(
        f"# Results\n\n{UNIT_TEXT}\n\nIt reached 0.95 [R0001].\n", encoding="utf-8"
    )
    caller = _Caller(ALL)
    verify_project(results_project, caller, _sources(_work()), clock=_clock)
    assert len(caller.calls) == 5
    types = sorted(e.type.value for e in _ledger(results_project))
    assert types == ["literature", "result"]


# Storing a fetched source (maintainer, 2026-12-15) -------------------------------------------


@pytest.mark.parametrize(
    ("checked", "licence", "terms"),
    [
        (CheckedText.ABSTRACT, None, (True, Redistribution.NONE)),
        (CheckedText.ABSTRACT, "All rights reserved", (True, Redistribution.NONE)),
        (CheckedText.ABSTRACT, "CC BY 4.0", (True, Redistribution.ABSTRACT)),
        (CheckedText.FULL_TEXT, None, (False, Redistribution.NONE)),
        (
            CheckedText.FULL_TEXT,
            "https://creativecommons.org/licenses/by/4.0/",
            (True, Redistribution.FULL_TEXT),
        ),
        (CheckedText.FULL_TEXT, "CC0", (True, Redistribution.FULL_TEXT)),
        (CheckedText.FULL_TEXT, "public domain", (True, Redistribution.FULL_TEXT)),
        (CheckedText.FULL_TEXT, "CC BY-NC-ND 4.0", (True, Redistribution.FULL_TEXT)),
    ],
)
def test_storage_terms(
    checked: CheckedText, licence: str | None, terms: tuple[bool, Redistribution]
) -> None:
    assert storage_terms(checked, licence) == terms


def test_a_full_text_that_may_not_be_stored_gives_a_metadata_record() -> None:
    work = _work().model_copy(update={"checked_text": CheckedText.FULL_TEXT})
    record, text = record_for(SOURCE, work, route="crossref", retrieved_at="2026-12-15T10:00:00Z")
    assert text is None
    assert (record.stored_text, record.text_hash, record.storage_permitted) == (None, None, False)
    assert record.url == "https://doi.org/10.0000/synthetic-a"
    assert record.title == TITLE


# utux review --------------------------------------------------------------------------------


def test_a_review_keeps_the_machine_verdict(results_project: Path) -> None:
    verify_project(results_project, _Caller([]), _sources(), clock=_clock)
    wrong = next(e for e in _ledger(results_project) if e.status is ClaimStatus.CONTRADICTED)
    entry = review_claim(
        results_project,
        wrong.id,
        ClaimStatus.VERIFIED,
        note="The record's split is the one meant.",
        person="jane",
        clock=_clock,
    )
    assert entry.status is ClaimStatus.VERIFIED
    # A person's decision never raises the confidence the machine gave.
    assert entry.confidence is Confidence.LOW
    assert entry.human is not None
    assert (entry.human.machine_status, entry.human.machine_confidence) == (
        ClaimStatus.CONTRADICTED,
        Confidence.LOW,
    )
    assert entry.human.reviewer == "human:jane"
    assert "human:jane" in entry.verified_by
    stored = next(e for e in _ledger(results_project) if e.id == wrong.id)
    assert stored == entry
    event = _events(results_project, EventType.VERIFICATION_RESULT)[-1]
    assert event.actor == "human:jane"
    assert (event.data["check"], event.data["reference"], event.data["outcome"]) == (
        "human_review",
        wrong.id,
        "verified",
    )
    # A second review replaces the decision, and the machine verdict stays the first one.
    again = review_claim(
        results_project, wrong.id, ClaimStatus.CONTRADICTED, note=None, person="ann", clock=_clock
    )
    assert again.human is not None
    assert again.human.machine_status is ClaimStatus.CONTRADICTED
    assert again.confidence is Confidence.LOW
    assert "human:jane" not in again.verified_by
    assert "human:ann" in again.verified_by


def test_a_review_of_a_matching_decision_keeps_the_confidence(results_project: Path) -> None:
    verify_project(results_project, _Caller([]), _sources(), clock=_clock)
    right = next(e for e in _ledger(results_project) if e.status is ClaimStatus.VERIFIED)
    entry = review_claim(
        results_project, right.id, ClaimStatus.VERIFIED, note=None, person="jane", clock=_clock
    )
    assert entry.confidence is Confidence.HIGH


def test_a_review_of_a_result_claim_is_kept_when_its_sentence_changes(
    results_project: Path,
) -> None:
    verify_project(results_project, _Caller([]), _sources(), clock=_clock)
    last = _ledger(results_project)[-1]
    entry = review_claim(
        results_project, last.id, ClaimStatus.VERIFIED, note="Read.", person="jane", clock=_clock
    )
    before = {e.id for e in _ledger(results_project)}
    path = results_project / "results.md"
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace(entry.text, f"In short, {entry.text}"), encoding="utf-8")
    verify_project(results_project, _Caller([]), _sources(), clock=_clock)
    assert past_reviews(results_project) == (entry,)
    (new,) = [e for e in _ledger(results_project) if e.id not in before]
    assert new.human is None
    # The id of the reviewed claim is not used again.
    assert int(new.id[1:]) > int(entry.id[1:])


def test_a_review_of_an_unknown_claim_is_refused(results_project: Path) -> None:
    with pytest.raises(ClaimReviewError, match="C999"):
        review_claim(
            results_project, "C999", ClaimStatus.VERIFIED, note=None, person="jane", clock=_clock
        )


def test_a_number_backed_by_a_stale_record_is_unverified(results_project: Path) -> None:
    """M3-05 (ADR-0026): stale evidence backs no verified claim."""
    from utux.workspace.hashing import hash_file

    metrics = results_project / "runs" / "r001" / "outputs" / "metrics.json"
    metrics.parent.mkdir(parents=True, exist_ok=True)
    metrics.write_text('{"accuracy": 0.9512}\n', encoding="utf-8")
    sidecar = {
        "artifact_id": "metrics-v001",
        "path": "runs/r001/outputs/metrics.json",
        "stage": "experiment",
        "schema_version": 1,
        "created_by": "system:utux",
        "created_at": "2026-12-28T09:00:00Z",
        "input_artifacts": [],
        "content_hash": hash_file(metrics),
        "state": "stale",
    }
    meta = results_project / ".utux" / "meta"
    meta.mkdir(parents=True, exist_ok=True)
    (meta / "metrics-v001.json").write_text(json.dumps(sidecar), encoding="utf-8")
    verify_project(results_project, _Caller([]), _sources(), clock=_clock)
    entries = {e.text: e for e in _ledger(results_project)}
    right = entries["Under 5-fold cross-validation, logistic regression reached 0.95 [R0001]."]
    assert right.status is ClaimStatus.UNVERIFIED
    assert [r.value for r in right.reasons] == ["stale_evidence"]
    assert [e.model_dump(mode="json") for e in right.evidence] == [
        {"evidence_type": "result_record", "id": "R0001"}
    ]
    report = (results_project / "verification.md").read_text(encoding="utf-8")
    assert "stale_evidence" in report
