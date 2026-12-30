"""The output limit of the pipeline's calls, and answers cut off by it (maintainer, 2026-12-29).

Every call of a pipeline role asks for at most its model's limit,
`models.output_limits`, or else 4,096 tokens: without a limit OpenRouter
holds credit for the model's largest answer. An answer that stops for its
length has its own reason, `output_limit_reached`. The model is scripted.
"""

import json
from pathlib import Path

import pytest
from literature_scripts import CLEAR, scripted_sources
from test_ideation_stage import _critique, _idea_gate_off, _ideas
from workflow_scripts import (
    CODE,
    METHOD,
    QUESTION,
    Raw,
    RoleScriptedProvider,
    configure_models,
    services,
    switch_gates_off,
)

from utux.core.workflow import run_workflow
from utux.errors import AgentOutputError
from utux.events.log import EventLog
from utux.interfaces.model_provider import FinishReason
from utux.schemas.common import Stage
from utux.schemas.event import Event, EventType
from utux.schemas.project_config import DataPolicy
from utux.workspace.project import init_project

CUT = FinishReason.LENGTH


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
    configure_models(project)
    switch_gates_off(project)
    _idea_gate_off(project)
    file = project / "utux.yaml"
    text = file.read_text(encoding="utf-8")
    tiers = "    standard: scripted/standard-model\n"
    assert text.count(tiers) == 1
    limits = "  output_limits: {}\n"
    assert text.count(limits) == 1
    text = text.replace(
        tiers, f"    light: scripted/light-model\n{tiers}    strong: scripted/strong-model\n"
    )
    text = text.replace(limits, "  output_limits:\n    scripted/strong-model: 9000\n")
    file.write_text(text, encoding="utf-8")
    return project


def _calls(project: Path, role: str) -> list[Event]:
    log = EventLog(project / "events.jsonl")
    return [e for e in log if e.type is EventType.MODEL_CALL and e.actor == f"agent:{role}"]


def _provider(run_services: object) -> RoleScriptedProvider:
    provider = run_services.provider  # type: ignore[attr-defined]
    assert isinstance(provider, RoleScriptedProvider)
    return provider


def test_every_role_asks_for_at_most_its_models_limit(project: Path) -> None:
    run_services = services(project, (_ideas(), _critique(), *CLEAR, METHOD, CODE))
    run_services.literature = scripted_sources()
    run_workflow(project, run_services, from_stage=Stage.IDEATION)
    limits = {
        "scripted/light-model": 4096,
        "scripted/standard-model": 4096,
        "scripted/strong-model": 9000,
    }
    requests = _provider(run_services).requests
    assert [r.max_output_tokens for r in requests] == [limits[r.model] for r in requests]
    asked = {
        role: _calls(project, role)[0].data["max_output_tokens"]
        for role in (
            "ideator",
            "idea_critic",
            "query_writer",
            "literature_reviewer",
            "methodologist",
            "implementer",
            "analyst",
        )
    }
    assert asked == {
        "ideator": 4096,
        "idea_critic": 9000,
        "query_writer": 4096,
        "literature_reviewer": 4096,
        "methodologist": 9000,
        "implementer": 4096,
        "analyst": 4096,
    }


def test_a_cut_off_answer_is_asked_once_more_with_its_own_reason(project: Path) -> None:
    run_services = services(project, (Raw("methodologist", '{"steps": [', CUT), METHOD, CODE))
    assert run_workflow(project, run_services, from_stage=Stage.METHODOLOGY).finished
    first, second = _calls(project, "methodologist")
    assert (first.retry_reason, second.retry_reason) == (None, "output_limit_reached")
    # As after an invalid answer, the same tier.
    assert second.escalated_from is None
    text = _provider(run_services).of("methodologist")[1].messages[-1].content
    assert "cut off by the output limit" in text
    assert "shorter" in text
    trace = project / ".utux" / "traces" / f"{first.event_id}.txt"
    assert trace.read_text(encoding="utf-8") == '{"steps": ['


def test_a_second_cut_off_answer_fails_the_stage_and_names_the_setting(project: Path) -> None:
    cut = Raw("methodologist", "", CUT)
    with pytest.raises(AgentOutputError) as caught:
        run_workflow(project, services(project, (cut, cut)), from_stage=Stage.METHODOLOGY)
    message = str(caught.value)
    assert "cut off by the output limit" in message
    assert "9000" in message
    assert "models.output_limits.scripted/strong-model" in message
    (error,) = [e for e in EventLog(project / "events.jsonl") if e.type is EventType.ERROR]
    assert error.status_reason == "output_limit_reached"
    assert not (project / "method.md").exists()


def test_an_answer_that_was_cut_off_is_not_used_even_if_it_is_valid(project: Path) -> None:
    valid = Raw("methodologist", json.dumps(METHOD), CUT)
    run_workflow(project, services(project, (valid, METHOD, CODE)), from_stage=Stage.METHODOLOGY)
    assert [e.retry_reason for e in _calls(project, "methodologist")] == [
        None,
        "output_limit_reached",
    ]


@pytest.mark.parametrize("cut_first", [True, False])
def test_a_cut_off_and_an_invalid_answer_are_two_failures_named_by_the_last(
    project: Path, cut_first: bool
) -> None:
    replies = [Raw("methodologist", "{", CUT), Raw("methodologist", "not JSON")]
    if not cut_first:
        replies.reverse()
    with pytest.raises(AgentOutputError):
        run_workflow(project, services(project, tuple(replies)), from_stage=Stage.METHODOLOGY)
    reasons = ["output_limit_reached", "invalid_structured_output"]
    first, last = reasons if cut_first else reversed(reasons)
    assert [e.retry_reason for e in _calls(project, "methodologist")] == [None, first]
    (error,) = [e for e in EventLog(project / "events.jsonl") if e.type is EventType.ERROR]
    assert error.status_reason == last


def test_a_cut_off_critique_is_the_critics_failure(project: Path) -> None:
    cut = Raw("idea_critic", "{", CUT)
    with pytest.raises(AgentOutputError, match="idea_critic"):
        run_workflow(
            project,
            services(project, (_ideas(), cut, cut)),
            from_stage=Stage.IDEATION,
            to_stage=Stage.IDEATION,
        )
    assert len(_calls(project, "ideator")) == 1
