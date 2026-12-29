"""M3-07: a live test of stage 1 on a synthetic question (rule 7 of M3).

The maintainer runs it before merge: `uv run pytest -m live
tests/integration/test_ideation_live.py -s`. It needs `OPENROUTER_API_KEY`
and runs the default models of the ideator's and the critic's tiers; other
models can be chosen with `UTUX_LIVE_STANDARD_MODEL` and
`UTUX_LIVE_STRONG_MODEL`. It makes two calls, or up to eight with every
re-ask and escalation, under a budget of 1 USD. It uses no Docker. The question
and the data are synthetic; the test checks that real answers pass the schema
and the deterministic checks, not that the ideas are good. With `-s` it prints
the cost and `idea.md`, for the maintainer to read.
"""

import os
from pathlib import Path

import pytest

from utux.core.workflow import WorkflowServices, run_workflow
from utux.events.log import EventLog
from utux.executors.scripted import ScriptedExecutor
from utux.providers.openai_compatible import openrouter
from utux.providers.profiles import PROFILE_MODELS
from utux.schemas.common import Stage, Tier
from utux.schemas.event import EventType
from utux.schemas.project_config import DataPolicy
from utux.workspace.project import init_project
from utux.workspace.validation import validate_project

pytestmark = pytest.mark.live

PACK = Path(__file__).parents[2] / "packs" / "generic"
QUESTION = (
    "# Question\n\nIn the synthetic table, does adding the second feature predict the target "
    "better than the first feature alone?\n"
)
DATA = (
    "# Data\n\n`inputs/table.csv`: 400 synthetic rows with the numeric columns `x1`, `x2` and "
    "`y`, the target. There are no missing values. No other data can be used.\n"
)


def _packages(digest: str) -> dict[str, str]:
    """The pack's direct requirements, read without Docker."""
    lines = (PACK / "image" / "requirements.in").read_text(encoding="utf-8").splitlines()
    return dict(line.split("==", 1) for line in lines if "==" in line)


@pytest.mark.skipif(
    not os.environ.get("OPENROUTER_API_KEY"), reason="OPENROUTER_API_KEY is not set"
)
def test_real_models_propose_and_choose_a_feasible_idea(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    git = tmp_path / "synthetic.gitconfig"
    git.write_text(
        "[user]\n\tname = Synthetic Person\n\temail = person@example.org\n", encoding="utf-8"
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(git))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    project = init_project(tmp_path / "p", budget_usd=1, data_policy=DataPolicy.EXTERNAL_ALLOWED)
    (project / "inputs" / "question.md").write_text(QUESTION, encoding="utf-8")
    (project / "inputs" / "data.md").write_text(DATA, encoding="utf-8")
    config = project / "utux.yaml"
    text = config.read_text(encoding="utf-8")
    assert text.count("  tiers: {}\n") == 1
    defaults = PROFILE_MODELS["default"].tiers
    standard = os.environ.get("UTUX_LIVE_STANDARD_MODEL", defaults[Tier.STANDARD])
    strong = os.environ.get("UTUX_LIVE_STRONG_MODEL", defaults[Tier.STRONG])
    config.write_text(
        text.replace(
            "  tiers: {}\n", f"  tiers:\n    standard: {standard}\n    strong: {strong}\n"
        ),
        encoding="utf-8",
    )
    services = WorkflowServices(
        provider=openrouter(),
        executor=ScriptedExecutor(project, []),
        image_digest="sha256:" + "a" * 64,
        locked_packages=_packages,
        rootless=False,
        prompts=PACK / "prompts",
    )
    outcome = run_workflow(project, services, from_stage=Stage.IDEATION, to_stage=Stage.IDEATION)
    assert not outcome.finished
    idea = (project / "idea.md").read_text(encoding="utf-8")
    calls = [e for e in EventLog(project / "events.jsonl") if e.type is EventType.MODEL_CALL]
    for call in calls:
        print(call.actor, call.model, call.status, call.retry_reason, call.cost_usd)
    print(idea)
    assert idea.startswith("# Idea\n\n## Chosen idea: ")
    assert {call.actor for call in calls} == {"agent:ideator", "agent:idea_critic"}
    assert validate_project(project).problems == ()
