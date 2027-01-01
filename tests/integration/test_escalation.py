"""M3-03: tier escalation of the pipeline roles, and the estimate before a stage.

ADR-0025: an answer that is not valid is asked again at the same tier; a
rejection by a deterministic check repeats the call one tier up, and at
`strong` the rejection stands. A route back from the check after the
experiment reruns its stage one tier up; a person's rejection at a gate
does not escalate. The model is scripted by role; nothing is executed.
"""

import dataclasses
import json
from pathlib import Path

import pytest
from workflow_scripts import (
    CODE,
    METHOD,
    METRICS,
    QUESTION,
    Raw,
    configure_models,
    services,
    switch_gates_off,
)

from utux.core.workflow import StageEstimate, run_workflow
from utux.errors import AgentOutputError
from utux.events.log import EventLog
from utux.executors.scripted import ScriptedRun
from utux.schemas.common import Stage
from utux.schemas.event import Event, EventStatus, EventType
from utux.schemas.project_config import DataPolicy
from utux.workspace.project import init_project

STANDARD = "scripted/standard-model"
STRONG = "another/strong-model"
BARE = Raw(
    "analyst",
    json.dumps(
        {"done": "A fit.", "text": "The line fits with r2 0.97.", "answer": [], "departures": []}
    ),
)
FAILED = ScriptedRun(exit_status=1, stderr=b"synthetic failure\n")
PASSED = ScriptedRun(stdout=b"synthetic\n", files={"metrics.json": METRICS})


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
    path = project / "utux.yaml"
    text = path.read_text(encoding="utf-8")
    old = f"  tiers:\n    standard: {STANDARD}\n"
    assert text.count(old) == 1
    path.write_text(text.replace(old, old + f"    strong: {STRONG}\n"), encoding="utf-8")
    switch_gates_off(project)
    return project


def _calls(project: Path, actor: str) -> list[Event]:
    return [
        e
        for e in EventLog(project / "events.jsonl")
        if e.type is EventType.MODEL_CALL and e.actor == f"agent:{actor}"
    ]


def test_the_methodologist_starts_at_strong(project: Path) -> None:
    run_workflow(project, services(project), from_stage=Stage.METHODOLOGY)
    assert [e.model for e in _calls(project, "methodologist")] == [STRONG]
    assert [e.model for e in _calls(project, "implementer")] == [STANDARD]
    assert [e.model for e in _calls(project, "analyst")] == [STANDARD]


def test_a_rejected_answer_is_asked_again_one_tier_up(project: Path) -> None:
    run_workflow(project, services(project, (METHOD, CODE, BARE)), from_stage=Stage.METHODOLOGY)
    calls = _calls(project, "analyst")
    assert [e.model for e in calls] == [STANDARD, STRONG]
    assert [e.escalated_from for e in calls] == [None, "standard"]
    assert [e.retry_reason for e in calls] == [None, "number_without_reference"]
    assert (project / "results.md").exists()


def test_at_strong_the_rejection_stands(project: Path) -> None:
    with pytest.raises(AgentOutputError, match="analyst"):
        run_workflow(
            project, services(project, (METHOD, CODE, BARE, BARE)), from_stage=Stage.METHODOLOGY
        )
    assert [e.model for e in _calls(project, "analyst")] == [STANDARD, STRONG]
    (error,) = [e for e in EventLog(project / "events.jsonl") if e.type is EventType.ERROR]
    assert (error.status, error.status_reason) == (EventStatus.ERROR, "number_without_reference")
    assert not (project / "results.md").exists()


def test_an_answer_that_is_not_valid_is_asked_again_at_the_same_tier(project: Path) -> None:
    run_workflow(
        project,
        services(project, (METHOD, CODE, Raw("analyst", "not json"))),
        from_stage=Stage.METHODOLOGY,
    )
    calls = _calls(project, "analyst")
    assert [e.model for e in calls] == [STANDARD, STANDARD]
    assert [e.escalated_from for e in calls] == [None, None]
    assert [e.retry_reason for e in calls] == [None, "invalid_structured_output"]


def test_a_route_back_from_the_check_reruns_the_stage_one_tier_up(project: Path) -> None:
    fixed = "print('synthetic experiment, fixed')\n"
    run_workflow(
        project,
        services(project, (METHOD, CODE, fixed), executions=[FAILED, PASSED]),
        from_stage=Stage.METHODOLOGY,
    )
    calls = _calls(project, "implementer")
    assert [e.model for e in calls] == [STANDARD, STRONG]
    assert [e.escalated_from for e in calls] == [None, "standard"]
    assert [e.retry_reason for e in calls] == [None, "run_failed"]


def test_estimates_before_each_stage_count_the_escalations(project: Path) -> None:
    shown: list[StageEstimate] = []
    run_services = dataclasses.replace(services(project), estimate_shown=shown.append)
    run_workflow(project, run_services, from_stage=Stage.METHODOLOGY)
    # One call each; the upper bound asks twice at every tier from the start to strong.
    assert [(e.stage.value, e.role, e.model, e.calls, e.upper_calls) for e in shown] == [
        ("methodology", "methodologist", STRONG, 1, 2),
        ("implementation", "implementer", STANDARD, 1, 4),
        ("experiment", "analyst", STANDARD, 1, 4),
    ]
    estimates = [e for e in EventLog(project / "events.jsonl") if e.type is EventType.COST_ESTIMATE]
    assert [e.data["command"] for e in estimates] == ["run", "run", "run"]
    assert [e.stage.value if e.stage else None for e in estimates] == [
        "methodology",
        "implementation",
        "experiment",
    ]
    assert [(e.data["calls"], e.data["upper_calls"]) for e in estimates] == [
        (1, 2),
        (1, 4),
        (1, 4),
    ]
    assert all(e.status is EventStatus.OK for e in estimates)
    # No past call has a known cost: the price is unknown, not zero.
    assert estimates[0].data["estimated_cost_usd"] is None
    assert estimates[0].data["unknown_models"] == STRONG
