"""M3-10: the project's claim ledger, the first step of the writing stage.

The models are scripted, the literature is a synthetic catalog, and nothing is
executed or reaches the network. The kill and resume test kills a real child
process with SIGKILL.
"""

import importlib
import json
import os
import re
import signal
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

import pytest
from literature_scripts import scripted_sources
from test_run_from_ideation import ALL, _project, _services, git_identity  # noqa: F401
from typer.testing import CliRunner
from workflow_scripts import CODE, METHOD, Raw, RoleScriptedProvider, services, switch_gates_off

from utux.cli import app
from utux.core.approvals import answer_approval
from utux.core.status import project_status
from utux.core.workflow import WorkflowServices, resume_workflow, run_workflow
from utux.errors import (
    AssessorConfigError,
    ClaimCheckError,
    ClaimReviewError,
    RunPausedError,
    RunRefusedError,
)
from utux.events.log import EventLog
from utux.executors.scripted import ScriptedRun
from utux.interfaces.writer import is_unchecked_sentence, supporting_sources
from utux.schemas.approval import Decision
from utux.schemas.artifact_metadata import ArtifactState, load_artifact_metadata
from utux.schemas.claim_ledger import ClaimLedgerEntry, ClaimStatus, ClaimType, Reason
from utux.schemas.claim_limits import LimitKind, load_claim_limits
from utux.schemas.common import Stage
from utux.schemas.event import Event, EventType
from utux.verification.claims import TextUnit
from utux.verification.review import review_claim
from utux.verification.support import enter_unchecked, read_ledger
from utux.verification.verify import verify_project
from utux.workspace.validation import require_valid, validate_project

CHILD = Path(__file__).resolve().parent / "workflow_child.py"
cli = importlib.import_module("utux.cli.app")


def _entry(model: str, value: float, dataset: str = "synthetic_line") -> dict[str, object]:
    return {
        "metric": "r2",
        "value": value,
        "unit": "score",
        "dataset": dataset,
        "model": model,
        "split": "test",
        "tolerance": 0.005,
    }


def _run(*entries: dict[str, object]) -> ScriptedRun:
    text = json.dumps({"schema_version": 1, "entries": list(entries)})
    return ScriptedRun(stdout=b"synthetic\n", files={"metrics.json": text.encode()})


TWO = _run(_entry("linear", 0.97), _entry("constant", 0.12))
COMPARE = {"relation": "compare", "records": ["R0001", "R0002"]}


def _relations(*proposals: dict[str, object]) -> Raw:
    return Raw("analyst_relations", json.dumps({"relations": list(proposals)}))


NO_NUMBER = "The score of linear was [R0001]. The line is the right model."


def _findings(text: str) -> Raw:
    return Raw(
        "analyst", json.dumps({"done": "Two fits.", "text": text, "answer": [], "departures": []})
    )


@pytest.fixture
def project(tmp_path: Path) -> Path:
    project = _project(tmp_path / "p")
    switch_gates_off(project)
    config = project / "utux.yaml"
    text = config.read_text(encoding="utf-8")
    config.write_text(text.replace("    idea: null\n", "    idea: false\n"), encoding="utf-8")
    return project


def _from_method(
    project: Path, *replies: Raw, runs: Sequence[ScriptedRun] = (TWO,)
) -> WorkflowServices:
    return services(project, (METHOD, CODE, *replies), executions=runs)


def _provider(found: WorkflowServices) -> RoleScriptedProvider:
    assert isinstance(found.provider, RoleScriptedProvider)
    return found.provider


def _of(project: Path, kind: ClaimType) -> list[ClaimLedgerEntry]:
    return [e for e in read_ledger(project).values() if e.type is kind]


def _events(project: Path, kind: EventType) -> list[Event]:
    return [e for e in EventLog(project / "events.jsonl") if e.type is kind]


# The three types of claim


def test_the_claims_are_entered_and_checked_before_any_writing(project: Path) -> None:
    ran = _services(project, (*ALL, _relations(COMPARE)), runs=(TWO,))
    outcome = run_workflow(project, ran)
    assert outcome.finished
    literature = _of(project, ClaimType.LITERATURE)
    assert literature
    assert {e.status for e in literature} == {ClaimStatus.VERIFIED}
    assert {e.span.file for e in literature} == {"literature.md"}
    results = _of(project, ClaimType.RESULT)
    assert {e.span.file for e in results} == {"results.md", "conclusions.md"}
    assert {e.status for e in results} == {ClaimStatus.VERIFIED}
    (derived,) = _of(project, ClaimType.DERIVED)
    assert derived.status is ClaimStatus.VERIFIED
    assert derived.relation is not None
    assert (derived.relation.kind.value, derived.relation.records) == (
        "greater",
        ("R0001", "R0002"),
    )
    parents = {str(e.id) for e in derived.evidence}  # type: ignore[union-attr]
    assert parents == {e.id for e in results if e.span.file == "conclusions.md"}
    conclusions = (project / "conclusions.md").read_text(encoding="utf-8")
    assert conclusions[derived.span.start : derived.span.end] == derived.text
    assert validate_project(project).problems == ()


def test_a_statement_is_checked_against_the_whole_text_of_its_work(project: Path) -> None:
    ran = _services(project)
    run_workflow(project, ran)
    steps = _provider(ran).steps.asked
    assert {"s1", "s2", "s3", "s5"} <= set(steps)
    asked = [
        r.messages[-1].content
        for r in _provider(ran).requests
        if '<source id="' in r.messages[-1].content
    ]
    # S2 is shown every passage of the abstract, not only the one the reviewer cited.
    assert all("least squares method" in a and "one synthetic table" in a for a in asked)


def test_the_calls_belong_to_the_run_and_its_writing_stage(project: Path) -> None:
    outcome = run_workflow(project, _services(project))
    calls = [e for e in _events(project, EventType.MODEL_CALL) if "verifier" in e.actor]
    assert calls
    assert {(e.run_id, e.stage) for e in calls} == {(outcome.run_id, Stage.WRITING)}


def test_a_run_whose_statements_could_not_be_checked_is_refused_at_its_start(project: Path) -> None:
    config = project / "utux.yaml"
    text = config.read_text(encoding="utf-8")
    config.write_text(text.replace("another/strong", "scripted/strong"), encoding="utf-8")
    ran = _services(project)
    with pytest.raises(AssessorConfigError, match="scripted"):
        run_workflow(project, ran)
    assert _provider(ran).requests == []


# The limits


def test_the_limits_come_from_the_records_and_the_search(project: Path) -> None:
    run_workflow(project, _services(project, runs=(TWO,)))
    limits = load_claim_limits(project / "limits.json")
    assert limits.scope is not None
    assert limits.scope.execution_run_id == "r001"
    assert limits.scope.datasets == ("synthetic_line",)
    assert limits.scope.models == ("linear", "constant")
    assert limits.search_artifact == "search-v001"
    (novelty,) = [x for x in limits.limits if x.kind is LimitKind.NOVELTY]
    literature = (project / "literature.md").read_text(encoding="utf-8")
    assert novelty.text in " ".join(literature.split())
    gaps = [x.text for x in limits.limits if x.kind is LimitKind.GAP]
    assert len(gaps) == literature.split("## Gaps")[1].split("\n## ")[0].count("\n| ") - 2


def test_without_a_search_novelty_is_said_not_to_be_tested(project: Path) -> None:
    run_workflow(project, _from_method(project), from_stage=Stage.METHODOLOGY)
    limits = load_claim_limits(project / "limits.json")
    assert [x.kind.value for x in limits.limits] == ["scope", "novelty"]
    assert "was not tested" in limits.limits[1].text


def test_a_finding_beyond_the_scope_is_not_verified(project: Path) -> None:
    ran = _from_method(project, _findings("On every table on Earth, linear reached [R0001]."))
    _provider(ran).steps.broader = ("every table",)
    run_workflow(project, ran, from_stage=Stage.METHODOLOGY)
    (claim,) = [e for e in _of(project, ClaimType.RESULT) if e.span.file == "results.md"]
    assert (claim.status, claim.reasons) == (ClaimStatus.UNVERIFIED, (Reason.OUTSIDE_SCOPE,))
    assert claim.review_pending
    # utux verify looks at numbers only, and does not lift what this step found.
    verify_project(project, _NoCaller(), {})
    assert read_ledger(project)[claim.id] == claim


def test_a_scope_check_that_fails_verifies_nothing(project: Path) -> None:
    ran = _from_method(project)
    _provider(ran).steps.invalid_scope = True
    run_workflow(project, ran, from_stage=Stage.METHODOLOGY)
    (claim,) = [e for e in _of(project, ClaimType.RESULT) if e.span.file == "results.md"]
    assert (claim.status, claim.reasons) == (ClaimStatus.UNVERIFIED, (Reason.SCOPE_NOT_CHECKED,))


def test_the_narrower_claim_holds_for_derived_claims_too(project: Path) -> None:
    from test_literature_stage import HYPOTHESIS, _critic

    (project / "inputs" / "hypothesis.md").write_text(HYPOTHESIS, encoding="utf-8")
    config = project / "utux.yaml"
    text = config.read_text(encoding="utf-8")
    config.write_text(text.replace("mode: guided", "mode: auto"), encoding="utf-8")
    critic = _critic(data="narrower", supported_claim="Whether one line fits this one table.")
    ran = _services(project, (critic, *ALL[2:], _relations(COMPARE)), runs=(TWO,))
    _provider(ran).steps.broader = ("was greater than",)
    run_workflow(project, ran, from_stage=Stage.LITERATURE)
    limits = load_claim_limits(project / "limits.json")
    assert limits.supported_claim == "Whether one line fits this one table."
    (derived,) = _of(project, ClaimType.DERIVED)
    assert (derived.status, derived.reasons) == (ClaimStatus.UNVERIFIED, (Reason.OUTSIDE_SCOPE,))


# Derived claims


def test_a_refused_relation_is_named_and_makes_no_claim(project: Path) -> None:
    two = _run(_entry("linear", 0.97), _entry("constant", 0.12, dataset="other_table"))
    ran = _from_method(project, _relations(COMPARE), runs=(two,))
    run_workflow(project, ran, from_stage=Stage.METHODOLOGY)
    assert _of(project, ClaimType.DERIVED) == []
    conclusions = (project / "conclusions.md").read_text(encoding="utf-8")
    assert "- `R0001 R0002`: the records differ in their dataset." in conclusions


def test_a_conclusion_without_a_number_waits_for_a_person(project: Path) -> None:
    ran = _from_method(project, _findings(NO_NUMBER))
    run_workflow(project, ran, from_stage=Stage.METHODOLOGY)
    (claim,) = _of(project, ClaimType.DERIVED)
    assert claim.text == "The line is the right model."
    assert (claim.status, claim.reasons) == (ClaimStatus.UNVERIFIED, (Reason.NO_RELATION,))
    assert claim in project_status(project).waiting


def test_one_record_asks_for_no_relation(project: Path) -> None:
    ran = _from_method(project, runs=(_run(_entry("linear", 0.97)),))
    run_workflow(project, ran, from_stage=Stage.METHODOLOGY)
    assert _provider(ran).of("analyst_relations") == []


# Results that were replaced


def test_the_results_of_replaced_code_are_stale_and_back_no_claim(project: Path) -> None:
    fixed = "print('synthetic experiment, fixed')\n"
    failed = ScriptedRun(
        exit_status=1, stderr=b"synthetic\n", files={"metrics.json": TWO.files["metrics.json"]}
    )
    ran = services(project, (METHOD, CODE, fixed), executions=(failed, TWO))
    run_workflow(project, ran, from_stage=Stage.METHODOLOGY)
    meta = project / ".utux" / "meta"
    states = {n: load_artifact_metadata(meta / f"metrics-{n}.json").state for n in ("v001", "v002")}
    assert states == {"v001": ArtifactState.STALE, "v002": ArtifactState.VALID}
    limits = load_claim_limits(project / "limits.json")
    assert limits.scope is not None
    assert (limits.scope.execution_run_id, limits.scope.records) == ("r002", ("R0003", "R0004"))
    # A sentence that cites the replaced run's record is not verified.
    results = project / "results.md"
    text = results.read_text(encoding="utf-8")
    results.write_text(text.replace("[R0003]", "[R0001]"), encoding="utf-8")
    run_workflow(project, services(project, ()), from_stage=Stage.WRITING)
    (claim,) = [e for e in _of(project, ClaimType.RESULT) if e.span.file == "results.md"]
    assert (claim.status, claim.reasons) == (ClaimStatus.UNVERIFIED, (Reason.STALE_EVIDENCE,))


# From the writing stage, and what stops a run


def test_a_finished_project_enters_at_the_writing_stage(project: Path) -> None:
    run_workflow(
        project, _from_method(project), from_stage=Stage.METHODOLOGY, to_stage=Stage.EXPERIMENT
    )
    assert read_ledger(project) == {}
    ran = services(project, (_relations(COMPARE),))
    outcome = run_workflow(project, ran, from_stage=Stage.WRITING)
    assert outcome.finished
    assert [r.id for r in outcome.results] == ["R0001", "R0002"]
    (derived,) = _of(project, ClaimType.DERIVED)
    assert derived.status is ClaimStatus.VERIFIED
    status = project_status(project)
    assert status.run is not None
    assert (status.run.state.value, status.run.node) == ("finished", "manuscript")


def test_to_experiment_stops_before_the_ledger_and_the_next_run_goes_on(project: Path) -> None:
    outcome = run_workflow(
        project, _from_method(project), from_stage=Stage.METHODOLOGY, to_stage=Stage.EXPERIMENT
    )
    assert not outcome.finished
    assert not (project / "limits.json").exists()
    assert resume_workflow(project, services(project, ())).finished
    assert (project / "limits.json").is_file()


def test_writing_needs_results(project: Path) -> None:
    with pytest.raises(RunRefusedError, match=r"results\.md"):
        run_workflow(project, services(project, ()), from_stage=Stage.WRITING)


def test_a_number_that_contradicts_its_record_stops_the_run(project: Path) -> None:
    run_workflow(
        project, _from_method(project), from_stage=Stage.METHODOLOGY, to_stage=Stage.EXPERIMENT
    )
    results = project / "results.md"
    right = results.read_text(encoding="utf-8")
    results.write_text(right.replace("0.97 [R0001]", "0.98 [R0001]"), encoding="utf-8")
    ran = services(project, ())
    with pytest.raises(ClaimCheckError, match=r"results\.md says 0\.98 for R0001"):
        resume_workflow(project, ran)
    assert _provider(ran).requests == []
    (claim,) = _of(project, ClaimType.RESULT)
    assert claim.status is ClaimStatus.CONTRADICTED
    assert "the text is blocked" in (project / "verification.md").read_text(encoding="utf-8")
    results.write_text(right, encoding="utf-8")
    assert resume_workflow(project, services(project, ())).finished


def _switch_off(project: Path, mode: str = "guided", allowed: bool = False) -> None:
    config = project / "utux.yaml"
    text = config.read_text(encoding="utf-8")
    text = re.sub(r"(verification:\n  enabled: )true", r"\1false", text)
    if allowed:
        old = "allow_disabled_in_auto: false"
        assert text.count(old) == 1
        text = text.replace(old, "allow_disabled_in_auto: true")
    config.write_text(text.replace("mode: guided", f"mode: {mode}"), encoding="utf-8")


def test_with_verification_off_the_free_checks_run_and_the_review_is_not_checked(
    project: Path,
) -> None:
    # Changed by the maintainer on 2027-01-01: before, nothing was checked at all.
    _switch_off(project)
    run_workflow(project, _services(project, (*ALL, _relations(COMPARE)), runs=(TWO,)))
    literature = _of(project, ClaimType.LITERATURE)
    assert literature
    for claim in literature:
        assert claim.status is ClaimStatus.UNVERIFIED
        assert claim.reasons == (Reason.VERIFICATION_DISABLED,)
        assert claim.evidence
        assert "@" not in claim.text
        assert (claim.check_id, claim.trace, claim.verified_by) == (None, None, ())
    # The sentences that code writes from the records need no model. Whether the
    # analyst's own sentence stays within the scope does, so it backs nothing.
    written = [e for e in _of(project, ClaimType.RESULT) if e.span.file == "conclusions.md"]
    assert {e.status for e in written} == {ClaimStatus.VERIFIED}
    (own,) = [e for e in _of(project, ClaimType.RESULT) if e.span.file == "results.md"]
    assert own.reasons == (Reason.SCOPE_NOT_CHECKED,)
    assert {e.status for e in _of(project, ClaimType.DERIVED)} == {ClaimStatus.VERIFIED}
    actors = {e.actor for e in _events(project, EventType.MODEL_CALL)}
    assert not any("verifier" in actor for actor in actors)
    report = (project / "verification.md").read_text(encoding="utf-8")
    assert "**Verification disabled.**" in report
    assert "## References" in report
    assert "Every statement and claim was checked" not in report
    assert validate_project(project).problems == ()


def test_switched_on_again_the_unchecked_sentences_are_checked(project: Path) -> None:
    config = (project / "utux.yaml").read_text(encoding="utf-8")
    _switch_off(project)
    run_workflow(project, _services(project, (*ALL, _relations(COMPARE)), runs=(TWO,)))
    (project / "utux.yaml").write_text(config, encoding="utf-8")
    again = _services(project, (*ALL, _relations(COMPARE)), runs=())
    run_workflow(project, again, from_stage=Stage.WRITING)
    assert {e.status for e in _of(project, ClaimType.LITERATURE)} == {ClaimStatus.VERIFIED}


def test_a_number_that_contradicts_its_record_stops_the_run_without_verification_too(
    project: Path,
) -> None:
    _switch_off(project)
    run_workflow(
        project, _from_method(project), from_stage=Stage.METHODOLOGY, to_stage=Stage.EXPERIMENT
    )
    results = project / "results.md"
    right = results.read_text(encoding="utf-8")
    results.write_text(right.replace("0.97 [R0001]", "0.98 [R0001]"), encoding="utf-8")
    with pytest.raises(ClaimCheckError):
        resume_workflow(project, services(project, ()))


def test_auto_mode_without_verification_is_refused_before_any_call(project: Path) -> None:
    _switch_off(project, "auto")
    ran = _from_method(project)
    with pytest.raises(RunRefusedError, match="allow_disabled_in_auto"):
        run_workflow(project, ran, from_stage=Stage.METHODOLOGY)
    assert _provider(ran).requests == []


def test_auto_mode_without_verification_runs_when_utux_yaml_allows_it(project: Path) -> None:
    _switch_off(project, "auto", allowed=True)
    assert run_workflow(project, _from_method(project), from_stage=Stage.METHODOLOGY).finished


def test_a_resumed_run_is_refused_too(project: Path) -> None:
    run_workflow(
        project, _from_method(project), from_stage=Stage.METHODOLOGY, to_stage=Stage.EXPERIMENT
    )
    _switch_off(project, "auto")
    with pytest.raises(RunRefusedError, match="allow_disabled_in_auto"):
        resume_workflow(project, services(project, ()))


def test_validate_warns_and_every_other_command_still_works(project: Path) -> None:
    _switch_off(project, "auto")
    report = validate_project(project)
    assert report.valid
    assert [w.code for w in report.warnings] == ["verification_disabled_in_auto"]
    require_valid(project, "review")
    _switch_off(project, "auto", allowed=True)
    assert validate_project(project).warnings == ()


def _unit(text: str) -> TextUnit:
    return TextUnit(file="literature.md", start=10, text=text)


def _enter(project: Path, text: str, **changed: object) -> list[ClaimLedgerEntry]:
    given: dict[str, object] = {"failed_references": (), "retracted_sources": ()}
    citations = {"a2020": "doi:10.0000/a", "b2021": "doi:10.0000/b"}
    enter_unchecked(
        project,
        [_unit(text)],
        citations,
        files=("literature.md",),
        **(given | changed),  # type: ignore[arg-type]
    )
    return _of(project, ClaimType.LITERATURE)


@pytest.fixture
def stored(project: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A project whose two synthetic sources rest on no stale search."""
    monkeypatch.setattr("utux.verification.support._unusable_sources", _only_retracted)
    return project


def _only_retracted(
    project: Path, cited: set[str], failed: set[str], retracted: tuple[str, ...]
) -> tuple[Reason, ...]:
    return (Reason.RETRACTED_SOURCE,) if cited & set(retracted) else ()


def test_a_cited_sentence_is_entered_as_it_stands(stored: Path) -> None:
    text = "- Trees overfit small tables [@a2020; @b2021]. This one cites nothing. Two [@a2020]."
    first, second = _enter(stored, text)
    assert (first.text, second.text) == ("Trees overfit small tables.", "Two.")
    assert supporting_sources(first) == ("doi:10.0000/a", "doi:10.0000/b")
    assert text[first.span.start - 10 : first.span.end - 10].strip().endswith("@b2021].")
    # The same sentence keeps its id, and one that is gone is dropped.
    (again,) = _enter(stored, "Two [@a2020].")
    assert again.id == second.id


def test_a_failed_or_retracted_reference_keeps_its_sentence_out(stored: Path) -> None:
    (failed,) = _enter(stored, "One [@a2020; @b2021].", failed_references=("doi:10.0000/a",))
    assert failed.reasons == (Reason.REFERENCE_FAILED,)
    (gone,) = _enter(stored, "One [@a2020].", retracted_sources=("doi:10.0000/a",))
    assert gone.reasons == (Reason.RETRACTED_SOURCE,)
    (unknown,) = _enter(stored, "One [@nobody].")
    assert unknown.reasons == (Reason.REFERENCE_FAILED,)
    for entry in (failed, gone, unknown):
        assert not is_unchecked_sentence(entry)


def test_a_person_cannot_accept_a_sentence_that_no_check_has_read(stored: Path) -> None:
    (entry,) = _enter(stored, "One [@a2020].")
    with pytest.raises(ClaimReviewError, match="never checked"):
        review_claim(stored, entry.id, ClaimStatus.VERIFIED, note=None, person="alex")
    assert read_ledger(stored)[entry.id] == entry


# Departures from the plan (maintainer, 2027-01-01)


def _departing(record: str, *departures: str) -> Raw:
    text = f"The score of linear was [{record}]."
    answer: dict[str, object] = {"done": "Two fits.", "text": text, "answer": []}
    return Raw("analyst", json.dumps(answer | {"departures": list(departures)}))


def test_a_reported_departure_goes_back_to_the_implementation(project: Path) -> None:
    gone = services(
        project,
        (METHOD, CODE, _departing("R0001", "No scaling was applied."), CODE, _departing("R0003")),
        executions=(TWO, TWO),
    )
    assert run_workflow(project, gone, from_stage=Stage.METHODOLOGY).finished
    (route,) = _events(project, EventType.ROUTE_BACK)
    assert route.data["finding"] == "method_departure"
    assert route.data["to_stage"] == "implementation"
    assert "No scaling was applied." in str(route.data["evidence"])
    assert "Departures" not in (project / "results.md").read_text(encoding="utf-8")


def test_a_departure_that_remains_is_kept_for_the_person_and_does_not_pause(
    project: Path,
) -> None:
    # Each execution has its own records.
    first, second, third = (
        _departing(record, "No scaling was applied.") for record in ("R0001", "R0003", "R0005")
    )
    replies = (METHOD, CODE, first, CODE, second, CODE, third)
    ran = services(project, replies, executions=(TWO, TWO, TWO))
    assert run_workflow(project, ran, from_stage=Stage.METHODOLOGY).finished
    assert len(_events(project, EventType.ROUTE_BACK)) == 2
    assert "- No scaling was applied." in (project / "results.md").read_text(encoding="utf-8")
    assert all("scaling" not in e.text for e in read_ledger(project).values())
    assert "- No scaling was applied." in (project / "verification.md").read_text(encoding="utf-8")


def test_a_spent_budget_pauses_the_step_and_no_claim_is_checked_twice(tmp_path: Path) -> None:
    project = _project(tmp_path / "p", budget_usd=0.0105)
    switch_gates_off(project)
    config = project / "utux.yaml"
    text = config.read_text(encoding="utf-8").replace("    idea: null\n", "    idea: false\n")
    config.write_text(text, encoding="utf-8")
    with pytest.raises(RunPausedError) as paused:
        run_workflow(project, _services(project, cost_usd=0.001))
    assert _events(project, EventType.STAGE_START)[-1].data["node"] == "ledger"
    before = {e.id: e.check_id for e in _of(project, ClaimType.LITERATURE)}
    config.write_text(config.read_text(encoding="utf-8").replace("0.0105", "1.0"), encoding="utf-8")
    answer_approval(
        project, paused.value.approval_id, Decision.APPROVE, feedback=None, person="alex"
    )
    assert resume_workflow(project, _services(project, cost_usd=0.001)).finished
    after = {e.id: e.check_id for e in _of(project, ClaimType.LITERATURE)}
    assert before.items() <= after.items()


# A person's review


class _NoCaller:
    def call(self, *arguments: object, **options: object) -> object:
        raise AssertionError("no model is asked")


def test_a_persons_review_stands_while_the_check_says_the_same(project: Path) -> None:
    ran = _from_method(project, _findings("On every table on Earth, linear reached [R0001]."))
    _provider(ran).steps.broader = ("every table",)
    run_workflow(project, ran, from_stage=Stage.METHODOLOGY)
    (claim,) = [e for e in _of(project, ClaimType.RESULT) if e.span.file == "results.md"]
    review_claim(project, claim.id, ClaimStatus.VERIFIED, note=None, person="alex")
    again = services(project, ())
    run_workflow(project, again, from_stage=Stage.WRITING)
    kept = read_ledger(project)[claim.id]
    assert kept.human is not None
    assert kept.status is ClaimStatus.VERIFIED
    # The scope of an unchanged sentence is not asked again.
    assert "s4" not in _provider(again).steps.asked


# The command


def test_the_command_lists_each_claim_that_is_not_verified(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    findings = _findings(NO_NUMBER)
    monkeypatch.setattr(cli, "services_for_run", lambda path: _from_method(path, findings))
    result = CliRunner(env={"NO_COLOR": "1", "TERM": "dumb"}).invoke(
        app, ["run", str(project), "--from", "methodology"]
    )
    assert result.exit_code == 0, result.output
    said = " ".join(result.output.split())
    assert "Claims of type result: 1, 1 verified" in said
    assert "(unverified: no_relation): The line is the right model." in said
    assert f"utux review {project} CLAIM STATUS" in said


# Nothing that was not checked is silent


def _said(project: Path, *arguments: str) -> str:
    result = CliRunner(env={"NO_COLOR": "1", "TERM": "dumb"}).invoke(
        app, [arguments[0], str(project), *arguments[1:]]
    )
    assert result.exit_code == 0, result.output
    return " ".join(result.output.split())


def test_a_statement_that_could_not_be_read_is_named_everywhere_and_backs_nothing(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_workflow(project, _services(project))
    before = _of(project, ClaimType.LITERATURE)
    assert before
    assert "Result: complete" in _said(project, "status")
    lost = before[0].text

    def unreadable(path: Path) -> WorkflowServices:
        ran = _services(path, ())
        _provider(ran).steps.unreadable = (lost,)
        return ran

    monkeypatch.setattr(cli, "services_for_run", unreadable)
    said = _said(project, "run", "--from", "writing")
    report = " ".join((project / "verification.md").read_text(encoding="utf-8").split())
    for text in (said, _said(project, "status"), report):
        assert "Result: incomplete" in text
        assert "Not checked: 1" in text
        assert "claim_extraction_failed" in text
        assert lost in text
        assert "Invented words" in text
    # The writer takes its claims from the ledger, and nothing of the statement is there.
    assert lost not in {e.text for e in read_ledger(project).values()}
    # Once it can be read, it is checked, and nothing is left to say.
    run_workflow(project, _services(project, ()), from_stage=Stage.WRITING)
    assert lost in {e.text for e in _of(project, ClaimType.LITERATURE)}
    assert project_status(project).unchecked == ()
    assert "Not checked" not in (project / "verification.md").read_text(encoding="utf-8")


def test_a_scope_check_that_failed_makes_the_result_incomplete(project: Path) -> None:
    ran = _from_method(project)
    _provider(ran).steps.invalid_scope = True
    run_workflow(project, ran, from_stage=Stage.METHODOLOGY)
    (left,) = project_status(project).unchecked
    assert left.reason == "scope_not_checked"
    report = (project / "verification.md").read_text(encoding="utf-8")
    assert "Result: incomplete" in report
    assert "Not checked: 1" in report


def test_a_statement_split_another_way_replaces_its_earlier_claims(project: Path) -> None:
    run_workflow(project, _services(project))
    before = _of(project, ClaimType.LITERATURE)
    ran = _services(project, ())
    _provider(ran).steps.reworded = True
    run_workflow(project, ran, from_stage=Stage.WRITING)
    after = _of(project, ClaimType.LITERATURE)
    assert before
    assert [e.text for e in after] == [f"In other words: {e.text}" for e in before]
    assert not {e.id for e in after} & {e.id for e in before}


# What the scope step is asked


def test_a_failed_scope_call_is_made_once_more(project: Path) -> None:
    ran = _from_method(project)
    _provider(ran).steps.scope_outages = 1
    run_workflow(project, ran, from_stage=Stage.METHODOLOGY)
    assert {e.status for e in _of(project, ClaimType.RESULT)} == {ClaimStatus.VERIFIED}
    assert _provider(ran).steps.asked.count("s4") == 2


def test_two_failed_scope_calls_leave_the_claim_unchecked(project: Path) -> None:
    ran = _from_method(project)
    _provider(ran).steps.scope_outages = 9
    run_workflow(project, ran, from_stage=Stage.METHODOLOGY)
    (claim,) = _of(project, ClaimType.RESULT)
    assert claim.reasons == (Reason.SCOPE_NOT_CHECKED,)
    assert _provider(ran).steps.asked.count("s4") == 2


def test_a_sentence_of_only_the_scopes_names_is_inside_without_a_call(project: Path) -> None:
    inside = (
        "On synthetic_line, the mean score on the test split was [R0001] for linear and [R0002] "
    )
    ran = _from_method(project, _findings(f"{inside}for constant."))
    _provider(ran).steps.broader = ("synthetic_line",)
    run_workflow(project, ran, from_stage=Stage.METHODOLOGY)
    claims = _of(project, ClaimType.RESULT)
    assert len(claims) == 2
    assert all(e.text.startswith("On synthetic_line") for e in claims)
    assert {e.status for e in claims} == {ClaimStatus.VERIFIED}
    assert _provider(ran).steps.scoped == []


@pytest.mark.parametrize(
    "text",
    [
        "On all data, the score of linear was [R0001].",
        "On patients, the score of linear was [R0001].",
        "On other_line, the score of linear was [R0001].",
        "The score of linear was [R0001] on every occasion.",
    ],
)
def test_a_sentence_with_any_other_word_is_asked_about(project: Path, text: str) -> None:
    ran = _from_method(project, _findings(text))
    run_workflow(project, ran, from_stage=Stage.METHODOLOGY)
    (claim,) = _of(project, ClaimType.RESULT)
    assert claim.text.startswith(text.split("[")[0])
    assert len(_provider(ran).steps.scoped) == 1


def test_a_sentence_code_wrote_is_one_claim_and_is_not_asked_about(project: Path) -> None:
    answer = {
        "done": "Two fits.",
        "text": "The score of linear was [R0001].",
        "answer": [COMPARE],
        "departures": [],
    }
    ran = _from_method(project, Raw("analyst", json.dumps(answer)), _relations(COMPARE))
    _provider(ran).steps.broader = ("was greater than",)
    run_workflow(project, ran, from_stage=Stage.METHODOLOGY)
    (derived,) = _of(project, ClaimType.DERIVED)
    assert derived.text in (project / "results.md").read_text(encoding="utf-8")
    assert derived.text in (project / "conclusions.md").read_text(encoding="utf-8")
    results = _of(project, ClaimType.RESULT)
    # One claim for each of its two numbers, and one for the other sentence.
    assert [e.text for e in results].count(derived.text) == 2
    assert len(results) == 3
    assert {e.status for e in (*results, derived)} == {ClaimStatus.VERIFIED}
    assert _provider(ran).steps.scoped == []
    # A second check changes nothing.
    run_workflow(project, services(project, (_relations(COMPARE),)), from_stage=Stage.WRITING)
    assert [e.id for e in _of(project, ClaimType.RESULT)] == [e.id for e in results]


# A number and its model


def test_an_inverted_result_is_contradicted_and_the_report_says_what_the_run_did(
    project: Path,
) -> None:
    ran = _from_method(
        project, _findings("The score was [R0001] for constant and [R0002] for linear.")
    )
    assert run_workflow(project, ran, from_stage=Stage.METHODOLOGY).finished
    claims = _of(project, ClaimType.RESULT)
    assert len(claims) == 2
    assert {(e.status, e.reasons) for e in claims} == {
        (ClaimStatus.CONTRADICTED, (Reason.CONTEXT_MISMATCH,))
    }
    report = (project / "verification.md").read_text(encoding="utf-8")
    assert "blocked" not in report
    assert "2 numbers contradict their result records" in report


def test_a_number_no_pattern_ties_waits_for_a_person(project: Path) -> None:
    ran = _from_method(project, _findings("The linear and constant fits gave [R0001]."))
    run_workflow(project, ran, from_stage=Stage.METHODOLOGY)
    (claim,) = _of(project, ClaimType.RESULT)
    assert claim.text.startswith("The linear and constant fits")
    assert (claim.status, claim.reasons) == (
        ClaimStatus.UNVERIFIED,
        (Reason.MODEL_NOT_ATTRIBUTED,),
    )
    assert claim.review_pending
    assert _provider(ran).steps.scoped == []


# Kill and resume (check 1 of M1)


@pytest.mark.parametrize("moment", ["before", "staged", "moved"])
def test_a_run_killed_in_the_ledger_step_resumes_with_the_same_claims(
    project: Path, tmp_path: Path, moment: str
) -> None:
    def child(directory: Path, *where: str) -> int:
        arguments = [sys.executable, str(CHILD), str(directory), "stages-1-to-5", *where]
        return subprocess.run(
            arguments, env=dict(os.environ), capture_output=True, check=False, timeout=60
        ).returncode

    assert child(project, "ledger", moment) == -signal.SIGKILL
    status = project_status(project)
    assert status.run is not None
    assert status.run.state.value != "finished"
    if (project / ".utux" / "lock").exists():
        (project / ".utux" / "lock").unlink()
    assert child(project) == 0

    whole = _project(tmp_path / "whole")
    (whole / "utux.yaml").write_text(
        (project / "utux.yaml").read_text(encoding="utf-8"), encoding="utf-8"
    )
    run_workflow(whole, _services(whole))

    def claims(directory: Path) -> list[tuple[str, str, str]]:
        return [(e.type.value, e.text, e.status.value) for e in read_ledger(directory).values()]

    assert claims(project) == claims(whole)
    versions = [p.name for p in (project / ".utux" / "meta").glob("conclusions-*.json")]
    assert versions == ["conclusions-v001.json"]
    assert validate_project(project).problems == ()
    assert scripted_sources()
