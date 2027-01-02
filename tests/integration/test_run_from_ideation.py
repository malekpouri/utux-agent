"""M3-09a: `utux run` through stages 1 to 5.

The four checks of M1 (`docs/plan/M1.md`) at the new stages: a killed run
resumes with the same results, a gate holds across commands, route backs stay
within their caps, and the log is complete while the run is in progress. The
models are scripted, the literature is a synthetic catalog, nothing is
executed and nothing reaches the network.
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
from literature_scripts import CLEAR, scripted_sources
from test_ideation_stage import _critique, _idea_gate_off, _ideas
from test_literature_stage import CLOSE_SAME, HYPOTHESIS, _critic
from typer.testing import CliRunner
from workflow_scripts import (
    CODE,
    METHOD,
    METRICS,
    QUESTION,
    Reply,
    configure_models,
    plan,
    sentences,
    services,
    switch_gates_off,
)

from utux.cli import app
from utux.core.approvals import answer_approval
from utux.core.services import services_for_run
from utux.core.workflow import WorkflowServices, resume_workflow, run_workflow
from utux.errors import RunPausedError
from utux.events.log import EventLog
from utux.executors.scripted import ScriptedRun
from utux.schemas.approval import ApprovalKind, Decision, load_approval_request
from utux.schemas.artifact_metadata import load_artifact_metadata
from utux.schemas.common import Stage
from utux.schemas.event import Event, EventStatus, EventType
from utux.schemas.literature_search import SEARCH_FILE
from utux.schemas.project_config import DataPolicy
from utux.schemas.run_record import CodeState, load_run_record
from utux.workspace.hashing import hash_file
from utux.workspace.project import init_project
from utux.workspace.validation import validate_project

CHILD = Path(__file__).resolve().parent / "workflow_child.py"
IDEA = (_ideas(), _critique())
ALL: tuple[Reply, ...] = (*IDEA, *CLEAR, METHOD, CODE)
NODES = [
    "ideation",
    "literature",
    "methodology",
    "implementation",
    "experiment",
    "analysis",
    "ledger",
    "manuscript",
]
PASSED = ScriptedRun(stdout=b"synthetic\n", files={"metrics.json": METRICS})
FAILED = ScriptedRun(exit_status=1, stderr=b"synthetic failure\n")
cli = importlib.import_module("utux.cli.app")


@pytest.fixture(autouse=True)
def git_identity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = tmp_path / "synthetic.gitconfig"
    config.write_text(
        "[user]\n\tname = Synthetic Person\n\temail = person@example.org\n", encoding="utf-8"
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


def _project(path: Path, *, budget_usd: float = 5) -> Path:
    project = init_project(path, budget_usd=budget_usd, data_policy=DataPolicy.LOCAL_ONLY)
    (project / "inputs" / "question.md").write_text(QUESTION, encoding="utf-8")
    (project / "inputs" / "data.md").write_text("The synthetic table.\n", encoding="utf-8")
    configure_models(project)
    _replace(
        project,
        "    standard: scripted/standard-model\n",
        "    standard: scripted/standard-model\n    strong: another/strong-model\n",
    )
    return project


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """A question, and every gate off."""
    project = _project(tmp_path / "p")
    switch_gates_off(project)
    _idea_gate_off(project)
    return project


def _replace(project: Path, old: str, new: str) -> None:
    config = project / "utux.yaml"
    text = config.read_text(encoding="utf-8")
    assert text.count(old) == 1, old
    config.write_text(text.replace(old, new), encoding="utf-8")


def _services(
    project: Path,
    replies: Sequence[Reply] = ALL,
    *,
    runs: Sequence[ScriptedRun] = (PASSED,),
    cost_usd: float = 0.0,
) -> WorkflowServices:
    found = services(project, replies, executions=runs, cost_usd=cost_usd)
    found.literature = scripted_sources()
    return found


def _events(project: Path, kind: EventType) -> list[Event]:
    return [e for e in EventLog(project / "events.jsonl") if e.type is kind]


def _ended(project: Path) -> list[object]:
    return [e.data["node"] for e in _events(project, EventType.STAGE_END)]


def _utux(monkeypatch: pytest.MonkeyPatch, *arguments: str) -> tuple[int, str]:
    monkeypatch.setattr(cli, "services_for_run", _services)
    result = CliRunner(env={"NO_COLOR": "1", "TERM": "dumb"}).invoke(app, list(arguments))
    return result.exit_code, result.output


# Where a run starts


def test_a_question_runs_through_stages_1_to_5(project: Path) -> None:
    outcome = run_workflow(project, _services(project))
    assert outcome.finished
    assert _ended(project) == NODES
    assert [r.id for r in outcome.results] == ["R0001"]
    (started,) = _events(project, EventType.RUN_STARTED)
    assert (started.data["entry_stage"], started.data["first_stage"]) == ("ideation", "ideation")
    assert validate_project(project).problems == ()


def test_an_edited_question_restarts_the_run_at_ideation(project: Path) -> None:
    run_workflow(project, _services(project), to_stage=Stage.METHODOLOGY)
    (project / "inputs" / "question.md").write_text(QUESTION + "Edited.\n", encoding="utf-8")
    assert resume_workflow(project, _services(project)).finished
    assert _ended(project) == [*NODES[:3], *NODES]


def test_a_hypothesis_starts_at_the_literature_review(project: Path) -> None:
    (project / "inputs" / "question.md").unlink()
    (project / "inputs" / "hypothesis.md").write_text(HYPOTHESIS, encoding="utf-8")
    run_workflow(project, _services(project, (_critic(), *CLEAR, METHOD, CODE)))
    assert _ended(project) == NODES[1:]


def test_the_command_starts_and_stops_at_the_new_stages(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = ("run", str(project))
    code, output = _utux(monkeypatch, *run, "--from", "ideation", "--to", "ideation")
    assert code == 0, output
    assert _ended(project) == NODES[:1]
    code, output = _utux(monkeypatch, *run, "--to", "literature")
    assert code == 0, output
    assert _ended(project) == NODES[:2]
    assert len(_events(project, EventType.RUN_STARTED)) == 1
    code, output = _utux(monkeypatch, *run, "--from", "literature")
    assert code == 0, output
    assert _ended(project) == [*NODES[:2], *NODES[1:]]


@pytest.mark.parametrize("option", ["--from", "--to"])
def test_a_stage_that_is_not_built_is_refused_by_name(
    project: Path, monkeypatch: pytest.MonkeyPatch, option: str
) -> None:
    code, output = _utux(monkeypatch, "run", str(project), option, "review")
    assert code == 1
    assert (
        "the stages ideation, literature, methodology, implementation, experiment and writing; "
        "review is not one of them" in " ".join(output.split())
    )
    assert _events(project, EventType.RUN_STARTED) == []


def test_a_login_name_that_is_no_id_stops_only_a_run_that_records_it(project: Path) -> None:
    # The name comes from the machine; a question alone records nobody.
    run_workflow(project, _services(project), to_stage=Stage.IDEATION, supplied_by="Jane Doe")
    assert _ended(project) == ["ideation"]


def test_a_real_run_has_the_literature_sources(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class NoDocker:
        def __init__(self, project: Path) -> None:
            pass

        def rootless(self) -> bool:
            return False

    monkeypatch.setattr("utux.core.services.DockerExecutor", NoDocker)
    monkeypatch.setattr(
        "utux.core.services.profiles.provider_for_profile",
        lambda profile, *, local_base_url: services(project).provider,
    )
    found = services_for_run(project)
    assert {name: s.name for name, s in found.literature.items()} == {
        name: name for name in ("openalex", "arxiv", "crossref")
    }
    assert found.literature_cache is not None


# What is said before the run


NOTICE = "Stage 2 will send search queries, written from your files, to OpenAlex and arXiv"


def _open(project: Path) -> None:
    """Allow external services; the scripted sources stand for them."""
    _replace(project, "data_policy: local_only", "data_policy: external_allowed")


def test_a_run_says_what_it_sends_and_costs_before_it_starts(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _open(project)
    code, output = _utux(monkeypatch, "run", str(project))
    assert code == 0, output
    lines = output.splitlines()
    (notice,) = [n for n, line in enumerate(lines) if line.startswith(NOTICE)]
    assert "Crossref" in lines[notice]
    (total,) = [n for n, line in enumerate(lines) if line.startswith("Estimate of ideation and")]
    # Ideator, critic, query writer, at most 5 judge calls and the review
    # (docs/run.md); no price before a first call.
    assert "at most" in lines[total]
    assert "unknown price for " in lines[total]
    (skip,) = [n for n, line in enumerate(lines) if "--from methodology" in line]
    assert f"utux run {project} --from methodology" in lines[skip]
    first_stage = next(n for n, line in enumerate(lines) if line.startswith("Estimate before"))
    assert max(notice, total, skip) < first_stage


def test_the_notice_leaves_out_what_the_run_leaves_out(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _open(project)
    _, output = _utux(monkeypatch, "run", str(project), "--to", "ideation")
    assert NOTICE not in output
    assert "Estimate of ideation:" in output
    _, output = _utux(monkeypatch, "run", str(project), "--from", "literature")
    assert NOTICE in output
    assert "Estimate of literature:" in output
    _, output = _utux(monkeypatch, "run", str(project), "--from", "methodology")
    assert NOTICE not in output
    assert "Estimate of" not in output


def test_under_local_only_nothing_is_said_to_be_sent(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def external(project: Path) -> WorkflowServices:
        found = _services(project, (*IDEA, METHOD, CODE))
        for source in found.literature.values():
            monkeypatch.setattr(type(source), "is_external", True)
        return found

    monkeypatch.setattr(cli, "services_for_run", external)
    result = CliRunner().invoke(app, ["run", str(project), "--to", "literature"])
    assert result.exit_code == 0, result.output
    assert NOTICE not in result.output
    assert "The data policy local_only allows no search" in result.output


# Check 1: a killed run resumes with the same results


def _child(project: Path, *where: str) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(
        [sys.executable, str(CHILD), str(project), "stages-1-to-5", *where],
        capture_output=True,
        text=True,
        check=False,
        env=dict(os.environ),
        timeout=120,
    )


def _made(project: Path) -> dict[str, str]:
    """The current content of each file, but for the times of the searches.

    A stage 2 that runs again a second later makes a new version of the search
    file, which `limits.json` then names; only that id may differ.
    """
    sidecars = [
        load_artifact_metadata(p) for p in sorted((project / ".utux" / "meta").glob("*.json"))
    ]
    # Methods states the times of its own run; `sentences` compares the manuscript.
    left_out = (SEARCH_FILE, "paper/manuscript.md")
    made = {s.path: s.content_hash for s in sidecars if s.path not in left_out}
    literature = (project / "literature.md").read_text(encoding="utf-8")
    text, times = re.subn(r"\d{4}-\d\d-\d\dT[\d:.]+Z", "TIME", literature)
    assert times
    limits = json.loads((project / "limits.json").read_text(encoding="utf-8"))
    assert re.fullmatch(r"search-v00[12]", limits.pop("search_artifact"))
    return made | {"literature.md": text, "limits.json": json.dumps(limits)}


@pytest.fixture(scope="module")
def whole(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The same run, not interrupted."""
    root = tmp_path_factory.mktemp("whole")
    with pytest.MonkeyPatch.context() as patch:
        git_identity.__wrapped__(root, patch)  # type: ignore[attr-defined]
        project = _project(root / "p")
        switch_gates_off(project)
        _idea_gate_off(project)
        done = _child(project)
    assert done.returncode == 0, done.stderr
    return project


@pytest.mark.parametrize(
    ("node", "moment"),
    [
        ("ideation", "before"),
        ("ideation", "staged"),
        ("ideation", "moved"),
        ("literature", "before"),
        ("literature", "staged"),
        ("literature", "moved"),
        ("methodology", "before"),
    ],
)
def test_check_1_a_run_killed_in_stage_1_or_2_resumes_with_the_same_results(
    project: Path, whole: Path, node: str, moment: str
) -> None:
    first = _child(project, node, moment)
    assert first.returncode == -signal.SIGKILL, first.stderr
    assert _ended(project) == NODES[: NODES.index(node)]
    (project / ".utux" / "lock").unlink()
    resumed = _child(project)
    assert resumed.returncode == 0, resumed.stderr
    assert _ended(project) == NODES
    assert len(_events(project, EventType.RUN_STARTED)) == 1
    assert _made(project) == _made(whole)
    assert sentences(project) == sentences(whole)
    results = [(p / "results.jsonl").read_text(encoding="utf-8") for p in (project, whole)]
    values = [[json.loads(line)["value"] for line in text.splitlines()] for text in results]
    assert values[0] == values[1] == [0.97]
    assert validate_project(project).problems == ()


# Check 2: the gates, each answered between two commands


def test_check_2_every_gate_holds_until_it_is_answered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path / "guided")
    gates = []
    for number in (1, 2, 3):
        approval_id = f"a-{number:06d}"
        code, output = _utux(monkeypatch, "run", str(project))
        assert code == 3, output
        assert approval_id in output
        gates.append(
            load_approval_request(project / "approvals" / f"{approval_id}.request.json").path
        )
        code, output = _utux(
            monkeypatch, "approve", str(project), approval_id, "approve", "--by", "jane"
        )
        assert code == 0, output
    assert gates == ["idea.md", "method.md", "code/main.py"]
    code, output = _utux(monkeypatch, "run", str(project))
    assert code == 0, output
    assert _ended(project) == NODES


# Check 3: route backs, within the retry cap and the budget

ACCURACY = plan("Fit a line, naming accuracy", ("accuracy",))
ROUTES = {
    "ideation": ((*IDEA, *CLOSE_SAME), (PASSED,), (_ideas("Second"), _critique(), *CLEAR)),
    "methodology": ((*IDEA, *CLEAR, ACCURACY, CODE), (PASSED, PASSED), (METHOD, CODE)),
    "implementation": ((*IDEA, *CLEAR, METHOD, CODE), (FAILED, PASSED), (CODE + "# again\n",)),
}
"""For each stage a check sends a run back to: the first answers, the
executions, and the answers after the route back."""


@pytest.mark.parametrize("stage", ROUTES)
def test_check_3_a_run_from_ideation_is_routed_back_to_each_earlier_stage(
    project: Path, stage: str
) -> None:
    first, runs, again = ROUTES[stage]
    assert run_workflow(project, _services(project, (*first, *again, METHOD, CODE), runs=runs))
    (route,) = _events(project, EventType.ROUTE_BACK)
    assert (route.status, route.data["to_stage"]) == (EventStatus.OK, stage)
    assert _ended(project).count(stage) == 2
    assert (project / "results.md").is_file()
    assert validate_project(project).problems == ()


@pytest.mark.parametrize("stage", ROUTES)
def test_check_3_each_loop_stops_at_its_retry_cap_and_goes_on_if_approved(
    project: Path, stage: str
) -> None:
    _replace(project, "  retry_cap: 2\n", "  retry_cap: 0\n")
    first, runs, again = ROUTES[stage]
    with pytest.raises(RunPausedError) as paused:
        run_workflow(project, _services(project, first, runs=runs))
    approval_id = paused.value.approval_id
    request = load_approval_request(project / "approvals" / f"{approval_id}.request.json")
    assert request.kind is ApprovalKind.RETRY_LIMIT
    assert _ended(project).count(stage) == 1
    answer_approval(project, approval_id, Decision.APPROVE, person="jane")
    assert resume_workflow(project, _services(project, (*again, METHOD, CODE))).finished
    assert _ended(project).count(stage) == 2


def test_a_stopped_run_does_not_suggest_to_skip_stages_1_and_2(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _replace(project, "  retry_cap: 2\n", "  retry_cap: 0\n")
    with pytest.raises(RunPausedError) as paused:
        run_workflow(project, _services(project, (*IDEA, *CLOSE_SAME)))
    answer_approval(
        project, paused.value.approval_id, Decision.REJECT, person="jane", feedback="Synthetic."
    )
    code, output = _utux(monkeypatch, "run", str(project))
    assert code == 1
    _, status = _utux(monkeypatch, "status", str(project))
    for said in (status, output):
        assert "--from STAGE" in said
        assert "--from methodology" not in said


@pytest.mark.parametrize(
    ("budget", "stage", "ended"),
    [
        # Two calls in ideation, three in the review: the budget runs out in
        # the first stage, in the second, and in ideation after a route back.
        (0.5, "ideation", []),
        (2.5, "literature", ["ideation"]),
        (4.5, "ideation", ["ideation", "literature"]),
    ],
)
def test_check_3_the_budget_stops_a_run_in_stage_1_and_2_and_after_a_route_back(
    tmp_path: Path, budget: float, stage: str, ended: list[str]
) -> None:
    project = _project(tmp_path / "b", budget_usd=budget)
    switch_gates_off(project)
    _idea_gate_off(project)
    second = (_ideas("Second"), _critique(), *CLEAR, METHOD, CODE)
    replies = (*IDEA, *CLOSE_SAME, *second)
    with pytest.raises(RunPausedError) as paused:
        run_workflow(project, _services(project, replies, cost_usd=1))
    approval_id = paused.value.approval_id
    request = load_approval_request(project / "approvals" / f"{approval_id}.request.json")
    assert (request.kind, request.stage) == (ApprovalKind.BUDGET_EXHAUSTED, Stage(stage))
    assert _ended(project) == ended
    answer_approval(project, approval_id, Decision.APPROVE, person="jane")
    _replace(project, f"total_usd: {budget}", "total_usd: 100")
    # The accepted answers come from the project's model cache. The ideator's
    # is accepted once the critic has answered, so the first case asks it again.
    used = {0.5: 0, 2.5: 3, 4.5: 5}[budget]
    assert resume_workflow(project, _services(project, replies[used:], cost_usd=1)).finished
    assert validate_project(project).problems == ()


# Check 4: the log while the run is in progress


def test_check_4_the_log_is_complete_while_the_run_is_in_progress(project: Path) -> None:
    seen: dict[str, list[Event]] = {}
    run_services = _services(project)
    run_services.before_stage = lambda node: seen.setdefault(
        node, list(EventLog(project / "events.jsonl"))
    )
    run_workflow(project, run_services)
    assert list(seen) == NODES
    before_literature, before_method = seen["literature"], seen["methodology"]
    calls = [e.actor for e in before_literature if e.type is EventType.MODEL_CALL]
    assert calls == ["agent:ideator", "agent:idea_critic"]
    assert [e.data["node"] for e in before_literature if e.type is EventType.STAGE_END] == [
        "ideation"
    ]
    assert {
        (e.data["source"], e.data["operation"])
        for e in before_method
        if e.type is EventType.LITERATURE_CALL
    } >= {("openalex", "search"), ("arxiv", "search"), ("openalex", "fetch")}
    assert all(e.run_id for e in before_method if e.type is EventType.LITERATURE_CALL)


# The run record (rule 2 of the M3 plan)

STATE = CodeState(
    utux_version="0.0.0",
    commit="0123456789abcdef0123456789abcdef01234567",
    tree_clean=False,
    changed_files=("packs/generic/image/digest.txt",),
)


def test_a_run_records_what_it_runs_with_and_says_when_the_tree_is_changed(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("utux.core.workflow.code_state", lambda repository: STATE)
    code, output = _utux(monkeypatch, "run", str(project), "--to", "ideation")
    assert code == 0, output
    (started,) = _events(project, EventType.RUN_STARTED)
    path = project / ".utux" / "run-records" / f"{started.event_id}.json"
    record = load_run_record(path)
    assert record.run_id == started.event_id
    assert record.code == STATE
    assert record.provider == "scripted"
    # The highest version of each prompt of the pack, and each role's model.
    assert record.prompts["ideator"] == "ideator@1"
    assert record.prompts["hypothesis_critic"] == "hypothesis_critic@2"
    assert record.roles["ideator"].model == "scripted/standard-model"
    assert record.roles["idea_critic"].model == "another/strong-model"
    assert record.output_limits["another/strong-model"] == 4096
    assert started.data["record_hash"] == hash_file(path)
    assert started.data["code_commit"] == STATE.commit
    assert started.data["code_clean"] is False
    said = " ".join(output.split())
    assert "packs/generic/image/digest.txt" in said
    assert "not clean" in said
    # It is committed with the run's stages.
    tracked = subprocess.run(
        ["git", "-C", str(project), "ls-files", ".utux/run-records"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert path.name in tracked.stdout


def test_a_resumed_run_names_the_code_it_goes_on_with(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_workflow(project, _services(project), to_stage=Stage.IDEATION)
    other = STATE.model_copy(update={"commit": "f" * 40, "tree_clean": True, "changed_files": ()})
    monkeypatch.setattr("utux.core.workflow.code_state", lambda repository: other)
    assert resume_workflow(project, _services(project, (*CLEAR, METHOD, CODE))).finished
    (resumed,) = _events(project, EventType.RUN_RESUMED)
    assert (resumed.data["code_commit"], resumed.data["code_clean"]) == ("f" * 40, True)
    assert len(list((project / ".utux" / "run-records").iterdir())) == 1


def test_a_refused_run_leaves_no_record(project: Path) -> None:
    (project / "inputs" / "question.md").unlink()
    (project / "inputs" / "data.md").unlink()
    code = CliRunner().invoke(app, ["run", str(project)]).exit_code
    assert code == 1
    assert not (project / ".utux" / "run-records").exists()


# What the person is told at the idea gate (M3-09a)


def test_the_idea_gate_shows_the_question_beside_the_chosen_idea(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path / "guided")
    code, output = _utux(monkeypatch, "run", str(project))
    assert code == 3
    idea = (project / "idea.md").read_text(encoding="utf-8").splitlines()
    (title,) = [line for line in idea if line.startswith("## Chosen idea: ")]
    asked = f"Your question: {' '.join(QUESTION.split())}"
    chosen = f"The chosen idea: {title.removeprefix('## Chosen idea: ')}"
    _, status = _utux(monkeypatch, "status", str(project))
    for said in (output, status):
        assert asked in said
        assert chosen in said
    request = load_approval_request(project / "approvals" / "a-000001.request.json")
    assert request.note == f"{asked}\n{chosen}"


def test_a_route_back_to_ideation_is_printed_and_shown_by_status(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    replies = (*IDEA, *CLOSE_SAME, *IDEA, *CLEAR, METHOD, CODE)
    monkeypatch.setattr(cli, "services_for_run", lambda p: _services(p, replies))
    runner = CliRunner(env={"NO_COLOR": "1", "TERM": "dumb"})
    ran = runner.invoke(app, ["run", str(project)])
    assert ran.exit_code == 0, ran.output
    status = runner.invoke(app, ["status", str(project)])
    for said in (ran.output, status.output):
        assert "Route back from literature to ideation (1 of at most 2)" in said
        assert "doi:10.0000/w1" in said
    assert "Resolved: the run went on past the literature review" in status.output
    assert "Resolved" not in ran.output
