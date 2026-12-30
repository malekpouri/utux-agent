"""M3-04: re-running an unchanged step costs nothing (ADR-0025).

The model is scripted by role; nothing is executed.
"""

from pathlib import Path

import pytest
from workflow_scripts import (
    CODE,
    METHOD,
    QUESTION,
    RoleScriptedProvider,
    configure_models,
    services,
    switch_gates_off,
)

from utux.core.workflow import run_workflow
from utux.events.log import EventLog
from utux.schemas.common import Stage
from utux.schemas.event import Event, EventType
from utux.schemas.project_config import DataPolicy
from utux.workspace.project import init_project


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
    return project


def _calls(project: Path, run_id: str) -> list[Event]:
    return [
        e
        for e in EventLog(project / "events.jsonl")
        if e.type is EventType.MODEL_CALL and e.run_id == run_id
    ]


def test_the_second_run_of_unchanged_steps_is_served_from_the_cache(project: Path) -> None:
    first_services = services(project, cost_usd=0.01)
    first = run_workflow(project, first_services, from_stage=Stage.METHODOLOGY)
    assert all(e.data.get("cached") is None for e in _calls(project, first.run_id))
    second_services = services(project, (METHOD, CODE), cost_usd=0.01)
    second = run_workflow(project, second_services, from_stage=Stage.METHODOLOGY)
    by_actor = {e.actor: e for e in _calls(project, second.run_id)}
    # The methodologist and the implementer are asked exactly what they were asked before.
    for actor in ("agent:methodologist", "agent:implementer"):
        assert by_actor[actor].data["cached"] is True
        assert by_actor[actor].cost_usd == 0.0
    provider = second_services.provider
    assert isinstance(provider, RoleScriptedProvider)
    assert provider.of("methodologist") == []
    assert provider.of("implementer") == []
    assert (project / ".utux" / "cache").is_dir()


def test_an_answer_that_failed_its_check_is_asked_again_on_the_next_run(project: Path) -> None:
    import json

    from workflow_scripts import Raw

    from utux.errors import AgentOutputError

    bad = Raw("methodologist", json.dumps({"steps": []}))
    with pytest.raises(AgentOutputError):
        run_workflow(project, services(project, (bad, bad)), from_stage=Stage.METHODOLOGY)
    again = services(project)
    outcome = run_workflow(project, again, from_stage=Stage.METHODOLOGY)
    provider = again.provider
    assert isinstance(provider, RoleScriptedProvider)
    assert len(provider.of("methodologist")) == 1
    assert all(e.data.get("cached") is None for e in _calls(project, outcome.run_id))
