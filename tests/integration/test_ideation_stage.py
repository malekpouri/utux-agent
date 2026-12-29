"""M3-07: stage 1 in the graph, and the idea gate.

Until M3-09 `utux run` starts at the methodology, so these runs start at
stage 1 through the library. The model is scripted by role, nothing is
executed, and every idea is synthetic.
"""

import json
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from literature_scripts import CLEAR, scripted_sources
from typer.testing import CliRunner
from workflow_scripts import (
    CODE,
    METHOD,
    QUESTION,
    Raw,
    Reply,
    RoleScriptedProvider,
    configure_models,
    switch_gates_off,
)
from workflow_scripts import services as _scripted_services

from utux.cli import app
from utux.core.approvals import answer_approval
from utux.core.workflow import WorkflowServices, resume_workflow, run_workflow
from utux.errors import AgentOutputError, RunPausedError
from utux.events.log import EventLog
from utux.schemas.approval import Decision, load_approval_request
from utux.schemas.artifact_metadata import ArtifactMetadata, load_artifact_metadata
from utux.schemas.common import Stage
from utux.schemas.event import Event, EventType
from utux.schemas.project_config import DataPolicy
from utux.workspace.project import init_project
from utux.workspace.validation import validate_project


def _ideas(prefix: str = "Idea", packages: Sequence[str] = ("numpy",)) -> Raw:
    candidates = [
        {
            "title": f"{prefix} {letter}",
            "hypothesis": f"Synthetic hypothesis {letter}.",
            "approach": "Synthetic approach.",
            "data": "The synthetic table.",
            "packages": list(packages),
        }
        for letter in "ABC"
    ]
    return Raw("ideator", json.dumps({"candidates": candidates}))


def _critique(ranking: Sequence[str] = ("I2", "I1", "I3"), infeasible: Sequence[str] = ()) -> Raw:
    assessments = [
        {
            "id": name,
            "strengths": "Synthetic strength.",
            "weaknesses": "Synthetic weakness.",
            "feasible": name not in infeasible,
            "feasibility_reason": f"Synthetic feasibility of {name}.",
            "rank_reason": f"Synthetic rank reason of {name}.",
        }
        for name in ("I1", "I2", "I3")
    ]
    return Raw("idea_critic", json.dumps({"assessments": assessments, "ranking": list(ranking)}))


ALL = ("I1", "I2", "I3")


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    config = tmp_path / "synthetic.gitconfig"
    config.write_text(
        "[user]\n\tname = Synthetic Person\n\temail = person@example.org\n", encoding="utf-8"
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    project = init_project(tmp_path / "p", budget_usd=5, data_policy=DataPolicy.LOCAL_ONLY)
    (project / "inputs" / "question.md").write_text(QUESTION, encoding="utf-8")
    (project / "inputs" / "data.md").write_text("The synthetic table.\n", encoding="utf-8")
    configure_models(project)
    config_file = project / "utux.yaml"
    text = config_file.read_text(encoding="utf-8")
    config_file.write_text(
        text.replace(
            "    standard: scripted/standard-model\n",
            "    light: scripted/light-model\n    standard: scripted/standard-model\n"
            "    strong: scripted/strong-model\n",
        ),
        encoding="utf-8",
    )
    switch_gates_off(project)
    return project


def _idea_gate_off(project: Path) -> None:
    config = project / "utux.yaml"
    text = config.read_text(encoding="utf-8")
    assert "    idea: null\n" in text
    config.write_text(text.replace("    idea: null\n", "    idea: false\n"), encoding="utf-8")


def services(project: Path, replies: Sequence[Reply] = (METHOD, CODE)) -> WorkflowServices:
    """Scripted services with a stage 2 that finds no close match (M3-08)."""
    found = _scripted_services(project, (*replies, *CLEAR))
    found.literature = scripted_sources()
    return found


def _run(project: Path, *replies: Reply, to: Stage | None = None) -> WorkflowServices:
    run_services = services(project, (*replies, METHOD, CODE))
    run_workflow(project, run_services, from_stage=Stage.IDEATION, to_stage=to)
    return run_services


def _provider(run_services: WorkflowServices) -> RoleScriptedProvider:
    assert isinstance(run_services.provider, RoleScriptedProvider)
    return run_services.provider


def _events(project: Path, kind: EventType) -> list[Event]:
    return [e for e in EventLog(project / "events.jsonl") if e.type is kind]


def _sidecar(project: Path, artifact_id: str) -> ArtifactMetadata:
    return load_artifact_metadata(project / ".utux" / "meta" / f"{artifact_id}.json")


def _idea(project: Path) -> str:
    return (project / "idea.md").read_text(encoding="utf-8")


# The stage


def test_stage_1_writes_the_idea_and_the_method_is_built_from_it(project: Path) -> None:
    _idea_gate_off(project)
    run_services = _run(project, _ideas(), _critique())
    assert "## Chosen idea: Idea B (I2)" in _idea(project)
    idea = _sidecar(project, "idea-v001")
    assert (idea.stage, idea.created_by) == (Stage.IDEATION, "agent:ideator")
    assert _sidecar(project, "method-v001").input_artifacts == ("idea-v001", "literature-v001")
    (asked,) = _provider(run_services).of("methodologist")
    assert "Idea B (I2)" in asked.messages[-1].content
    data = _events(project, EventType.RUN_STARTED)[-1].data
    assert (data["entry_stage"], data["first_stage"]) == ("ideation", "ideation")
    nodes = [e.data["node"] for e in _events(project, EventType.STAGE_START)]
    assert nodes == [
        "ideation",
        "literature",
        "methodology",
        "implementation",
        "experiment",
        "analysis",
    ]
    assert validate_project(project).problems == ()


def test_both_roles_see_the_inputs_and_the_critic_the_limits(project: Path) -> None:
    _idea_gate_off(project)
    run_services = _run(project, _ideas(), _critique(), to=Stage.IDEATION)
    for role in ("ideator", "idea_critic"):
        (request,) = _provider(run_services).of(role)
        text = request.messages[-1].content
        assert QUESTION.strip() in text
        assert "The synthetic table." in text
        # The pack's tools: its packages and the limits of a run.
        assert "numpy" in text
        assert "no network" in text


def test_the_stage_shows_an_estimate_for_each_role(project: Path) -> None:
    _idea_gate_off(project)
    run_services = services(project, (_ideas(), _critique()))
    shown: list[Any] = []
    run_services.estimate_shown = shown.append
    run_workflow(project, run_services, from_stage=Stage.IDEATION, to_stage=Stage.IDEATION)
    # standard and strong for the ideator, two answers each; the critic, at
    # strong, may be asked for each of the ideator's two accepted answers.
    assert [(e.role, e.calls, e.upper_calls) for e in shown] == [
        ("ideator", 1, 4),
        ("idea_critic", 1, 4),
    ]


def test_a_candidate_that_needs_a_package_the_image_lacks_is_listed_as_infeasible(
    project: Path,
) -> None:
    _idea_gate_off(project)
    body = json.loads(_ideas().text)
    body["candidates"][1]["packages"] = ["torch"]
    _run(project, Raw("ideator", json.dumps(body)), _critique(), to=Stage.IDEATION)
    assert "## Chosen idea: Idea A (I1)" in _idea(project)
    after = _idea(project).split("## Candidates that are not feasible", 1)[1]
    assert "Idea B (I2)" in after
    assert "It needs torch, which the pack's image does not have." in after


def test_no_feasible_idea_is_asked_again_one_tier_up_with_the_reasons(project: Path) -> None:
    _idea_gate_off(project)
    run_services = _run(project, _ideas(), _critique(infeasible=ALL), _ideas("Second"), _critique())
    first, second = _provider(run_services).of("ideator")
    assert (first.model, second.model) == ("scripted/standard-model", "scripted/strong-model")
    assert "Synthetic feasibility of I1." in second.messages[-1].content
    calls = [e for e in _events(project, EventType.MODEL_CALL) if e.actor == "agent:ideator"]
    assert [(e.escalated_from, e.retry_reason) for e in calls] == [
        (None, None),
        ("standard", "no_feasible_idea"),
    ]
    assert "## Chosen idea: Second B (I2)" in _idea(project)
    # One tier up is the critic's own model, and idea.md says so.
    shared = "The ideator and the idea critic used the same model, scripted/strong-model"
    assert shared in _idea(project)


def test_idea_md_says_nothing_of_models_when_the_two_roles_used_different_ones(
    project: Path,
) -> None:
    _idea_gate_off(project)
    _run(project, _ideas(), _critique(), to=Stage.IDEATION)
    assert "same model" not in _idea(project)


def test_a_shared_model_is_named_from_the_cache_too(project: Path) -> None:
    _idea_gate_off(project)
    config = project / "utux.yaml"
    text = config.read_text(encoding="utf-8")
    config.write_text(text.replace("scripted/strong-model", "scripted/standard-model"), "utf-8")
    _run(project, _ideas(), _critique(), to=Stage.IDEATION)
    first = _idea(project)
    assert "used the same model, scripted/standard-model" in first
    run_workflow(project, services(project, ()), from_stage=Stage.IDEATION, to_stage=Stage.IDEATION)
    assert _idea(project) == first


def test_no_feasible_idea_at_strong_fails_the_stage_and_keeps_no_answer(project: Path) -> None:
    _idea_gate_off(project)
    with pytest.raises(AgentOutputError, match=r"Synthetic feasibility of I1\."):
        _run(
            project,
            _ideas(),
            _critique(infeasible=ALL),
            _ideas("Second"),
            _critique(infeasible=ALL),
        )
    assert not (project / "idea.md").exists()
    (error,) = _events(project, EventType.ERROR)
    assert error.status_reason == "no_feasible_idea"
    # The rejected candidates are not in the cache, so the run can go on with new ones.
    resume_workflow(project, services(project, (_ideas("Third"), _critique(), METHOD, CODE)))
    assert "## Chosen idea: Third B (I2)" in _idea(project)


def test_an_invalid_critique_is_the_critics_failure_not_the_ideators(project: Path) -> None:
    _idea_gate_off(project)
    bad = Raw("idea_critic", "not JSON")
    run_services = services(project, (_ideas(), bad, bad))
    with pytest.raises(AgentOutputError, match="idea_critic"):
        run_workflow(project, run_services, from_stage=Stage.IDEATION)
    assert len(_provider(run_services).of("ideator")) == 1
    assert len(_events(project, EventType.ERROR)) == 1


def test_a_stage_run_again_asks_no_model(project: Path) -> None:
    _idea_gate_off(project)
    _run(project, _ideas(), _critique(), to=Stage.IDEATION)
    again = services(project, ())
    run_workflow(project, again, from_stage=Stage.IDEATION, to_stage=Stage.IDEATION)
    assert _provider(again).requests == []


# The idea gate


def _paused(project: Path) -> str:
    with pytest.raises(RunPausedError) as paused:
        _run(project, _ideas(), _critique())
    request = load_approval_request(
        project / "approvals" / f"{paused.value.approval_id}.request.json"
    )
    assert (request.gate, request.path, request.artifact_id) == ("idea", "idea.md", "idea-v001")
    assert not (project / "method.md").exists()
    return paused.value.approval_id


def test_guided_mode_pauses_at_the_idea_gate_and_approve_continues(project: Path) -> None:
    approval_id = _paused(project)
    answer_approval(project, approval_id, Decision.APPROVE, person="jane")
    assert resume_workflow(project, services(project)).finished
    assert _sidecar(project, "method-v001").input_artifacts == ("idea-v001", "literature-v001")


def test_a_rejected_idea_goes_back_to_stage_1_with_the_feedback(project: Path) -> None:
    approval_id = _paused(project)
    feedback = "Synthetic feedback: prefer idea C."
    answer_approval(project, approval_id, Decision.REJECT, person="jane", feedback=feedback)
    again = services(project, (_ideas("Second"), _critique(("I3", "I2", "I1"))))
    with pytest.raises(RunPausedError):
        resume_workflow(project, again)
    (route,) = _events(project, EventType.ROUTE_BACK)
    assert (route.data["to_stage"], route.data["finding"]) == ("ideation", "rejected_at_gate")
    for role in ("ideator", "idea_critic"):
        (request,) = _provider(again).of(role)
        # The feedback speaks about the rejected ideas, so both see them.
        assert feedback in request.messages[-1].content
        assert "## Chosen idea: Idea B (I2)" in request.messages[-1].content
    assert "## Chosen idea: Second C (I3)" in _idea(project)
    assert _sidecar(project, "idea-v002").stage is Stage.IDEATION


def test_an_edited_idea_is_the_persons_and_is_what_the_method_reads(project: Path) -> None:
    approval_id = _paused(project)
    (project / "idea.md").write_text("Synthetic idea, edited at the gate.\n", encoding="utf-8")
    answer_approval(project, approval_id, Decision.EDIT, person="jane")
    after = services(project)
    resume_workflow(project, after)
    assert _sidecar(project, "idea-v002").created_by == "human:jane"
    (asked,) = _provider(after).of("methodologist")
    assert "Synthetic idea, edited at the gate." in asked.messages[-1].content
    assert _sidecar(project, "method-v001").input_artifacts == ("idea-v002", "literature-v001")


def test_auto_mode_goes_on_without_the_gate(project: Path) -> None:
    config = project / "utux.yaml"
    text = config.read_text(encoding="utf-8")
    assert "  mode: guided\n" in text
    config.write_text(text.replace("  mode: guided\n", "  mode: auto\n"), encoding="utf-8")
    _run(project, _ideas(), _critique())
    assert _events(project, EventType.APPROVAL_REQUESTED) == []
    assert (project / "results.md").is_file()


def test_a_supplied_idea_passes_the_same_gate(project: Path) -> None:
    (project / "idea.md").write_text("Synthetic idea of a person.\n", encoding="utf-8")
    with pytest.raises(RunPausedError) as paused:
        run_workflow(project, services(project), supplied_by="jane")
    request = load_approval_request(
        project / "approvals" / f"{paused.value.approval_id}.request.json"
    )
    assert (request.gate, request.artifact_id) == ("idea", "idea-v001")


def test_a_run_without_an_idea_has_no_idea_gate(project: Path) -> None:
    # Until M3-09 a question starts at the methodology.
    assert run_workflow(project, services(project)).finished
    assert _events(project, EventType.APPROVAL_REQUESTED) == []


# Crashes, and the command line


def test_a_half_moved_idea_is_in_doubt_and_the_resumed_run_writes_it_again(project: Path) -> None:
    _idea_gate_off(project)
    replace = os.replace

    def dying(source: Any, target: Any) -> None:
        if Path(target).name == "idea-v001.json" and "staging" not in str(target):
            raise OSError("a synthetic crash")
        replace(source, target)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("utux.core.workflow.os.replace", dying)
        with pytest.raises(OSError, match="synthetic crash"):
            _run(project, _ideas(), _critique())
    assert [w.code for w in validate_project(project).warnings] == ["file_in_doubt"]
    resume_workflow(project, services(project))
    assert _sidecar(project, "idea-v001").created_by == "agent:ideator"


def test_the_command_line_does_not_start_at_ideation_yet(project: Path) -> None:
    result = CliRunner().invoke(app, ["run", str(project), "--from", "ideation"])
    assert result.exit_code == 1
    assert "methodology, implementation and experiment" in result.output
