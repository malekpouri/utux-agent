"""M1-12: routing back to an earlier stage, and the retry cap.

Two deterministic checks run after the analysis, as a stand-in for a
reviewer: the run's exit status is zero, and every metric `method.md` names
has a result record. The model and executor are scripted; nothing runs.
"""

import json
from pathlib import Path
from typing import Any

import pytest
from workflow_scripts import (
    CODE,
    IMAGE,
    METHOD,
    METRICS,
    QUESTION,
    RoleScriptedProvider,
    configure_models,
    plan,
    rendered,
    services,
    switch_gates_off,
)

from utux.core.status import project_status
from utux.core.workflow import (
    DEFAULT_RETRY_CAP,
    WorkflowServices,
    named_metrics,
    resume_workflow,
    run_workflow,
)
from utux.errors import MethodFormatError, RunPausedError, RunRejectedError
from utux.events.log import EventLog
from utux.executors.scripted import ScriptedRun
from utux.schemas.approval import ApprovalKind, load_approval_request
from utux.schemas.common import Stage
from utux.schemas.event import Event, EventStatus, EventType
from utux.schemas.project_config import DataPolicy
from utux.workspace.project import init_project
from utux.workspace.validation import validate_project

METHOD_NAMING_ACCURACY = plan("Fit a line", ("accuracy",))
METHOD_NAMING_R2 = plan("Fit a line, second version", ("r2",))
CODE_FIXED = "print('synthetic experiment, fixed')\n"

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
    return project


def _services(
    project: Path, replies: tuple[Any, ...], runs: list[ScriptedRun]
) -> tuple[WorkflowServices, RoleScriptedProvider]:
    run_services = services(project, replies, executions=runs)
    provider = run_services.provider
    assert isinstance(provider, RoleScriptedProvider)
    return run_services, provider


def _reporting(value: float) -> ScriptedRun:
    """A passing run whose one metric, r2, has this value."""
    metrics = json.loads(METRICS)
    metrics["entries"][0]["value"] = value
    return ScriptedRun(stdout=b"synthetic\n", files={"metrics.json": json.dumps(metrics).encode()})


def _events(project: Path, kind: EventType) -> list[Event]:
    return [e for e in EventLog(project / "events.jsonl") if e.type is kind]


def _answer(project: Path, approval_id: str, decision: str) -> None:
    request = load_approval_request(project / "approvals" / f"{approval_id}.request.json")
    response: dict[str, Any] = {
        "schema_version": 1,
        "approval_id": approval_id,
        "kind": request.kind.value,
        "artifact_id": request.artifact_id,
        "content_hash": request.content_hash,
        "decision": decision,
        "answered_by": "human:alex",
        "answered_at": "2026-11-21T12:00:00Z",
        "feedback": "Synthetic feedback." if decision == "reject" else None,
        "edited_artifact_id": None,
        "edited_content_hash": None,
    }
    (project / "approvals" / f"{approval_id}.response.json").write_text(
        json.dumps(response), encoding="utf-8"
    )


def test_a_passing_run_is_not_routed_back(project: Path) -> None:
    switch_gates_off(project)
    services, _ = _services(project, (METHOD, CODE), [PASSED])
    run_workflow(project, services, from_stage=Stage.METHODOLOGY)
    assert _events(project, EventType.ROUTE_BACK) == []


def test_a_failed_run_routes_back_to_implementation_with_the_finding(project: Path) -> None:
    switch_gates_off(project)
    services, provider = _services(project, (METHOD, CODE, CODE_FIXED), [FAILED, PASSED])
    outcome = run_workflow(project, services, from_stage=Stage.METHODOLOGY)
    (route,) = _events(project, EventType.ROUTE_BACK)
    assert route.status is EventStatus.OK
    assert route.run_id == outcome.run_id
    assert route.data == {
        "from_stage": "experiment",
        "to_stage": "implementation",
        "finding": "run_failed",
        "attempt": 1,
        "cap": DEFAULT_RETRY_CAP,
        "evidence": "run r001 ended with exit status 1",
    }
    # The finding is passed to the stage as input.
    assert "run_failed" in provider.of("implementer")[1].messages[-1].content
    assert (project / "code" / "main.py").read_text(encoding="utf-8") == CODE_FIXED
    assert [r.run_id for r in outcome.results] == ["r002"]
    assert validate_project(project).problems == ()


def test_a_missing_metric_routes_back_to_methodology(project: Path) -> None:
    switch_gates_off(project)
    replies = (METHOD_NAMING_ACCURACY, CODE, METHOD_NAMING_R2, CODE)
    services, provider = _services(project, replies, [PASSED, PASSED])
    outcome = run_workflow(project, services, from_stage=Stage.METHODOLOGY)
    (route,) = _events(project, EventType.ROUTE_BACK)
    assert (route.data["to_stage"], route.data["finding"]) == ("methodology", "metric_missing")
    assert "metric_missing" in provider.of("methodologist")[1].messages[-1].content
    assert (
        route.data["evidence"] == "method.md names accuracy, and run r001 reported no such metric"
    )
    assert (project / "method.md").read_text(encoding="utf-8") == rendered(
        "Fit a line, second version", ("r2",)
    )
    assert [r.metric for r in outcome.results] == ["r2"]


def test_check_3_the_retry_cap_stops_the_loop_and_pauses(project: Path) -> None:
    switch_gates_off(project)
    replies = (METHOD,) + (CODE,) * (DEFAULT_RETRY_CAP + 1)
    services, _ = _services(project, replies, [FAILED] * (DEFAULT_RETRY_CAP + 1))
    with pytest.raises(RunPausedError) as caught:
        run_workflow(project, services, from_stage=Stage.METHODOLOGY)
    routes = _events(project, EventType.ROUTE_BACK)
    assert [(e.status, e.data["attempt"]) for e in routes] == [
        *[(EventStatus.OK, n) for n in range(1, DEFAULT_RETRY_CAP + 1)],
        (EventStatus.REFUSED, DEFAULT_RETRY_CAP + 1),
    ]
    refused = routes[-1]
    assert refused.status_reason == "retry_limit"
    request = load_approval_request(
        project / "approvals" / f"{caught.value.approval_id}.request.json"
    )
    assert request.kind is ApprovalKind.RETRY_LIMIT
    assert request.refused_event_id == refused.event_id
    assert request.stage is not None
    assert request.stage.value == "experiment"
    assert validate_project(project).problems == ()


def test_approving_the_retry_limit_allows_one_more_route_back(project: Path) -> None:
    switch_gates_off(project)
    replies = (METHOD,) + (CODE,) * (DEFAULT_RETRY_CAP + 1)
    services, _ = _services(project, replies, [FAILED] * (DEFAULT_RETRY_CAP + 1))
    with pytest.raises(RunPausedError) as caught:
        run_workflow(project, services, from_stage=Stage.METHODOLOGY)
    _answer(project, caught.value.approval_id, "approve")
    services, _ = _services(project, (CODE_FIXED,), [PASSED])
    outcome = resume_workflow(project, services)
    resumed = _events(project, EventType.ROUTE_BACK)[-1]
    assert resumed.status is EventStatus.OK
    assert (resumed.data["attempt"], resumed.data["cap"]) == (
        DEFAULT_RETRY_CAP + 1,
        DEFAULT_RETRY_CAP + 1,
    )
    assert outcome.results


def test_rejecting_the_retry_limit_stops_the_run(project: Path) -> None:
    switch_gates_off(project)
    replies = (METHOD,) + (CODE,) * (DEFAULT_RETRY_CAP + 1)
    services, _ = _services(project, replies, [FAILED] * (DEFAULT_RETRY_CAP + 1))
    with pytest.raises(RunPausedError) as caught:
        run_workflow(project, services, from_stage=Stage.METHODOLOGY)
    _answer(project, caught.value.approval_id, "reject")
    services, _ = _services(project, (), [])
    with pytest.raises(RunRejectedError):
        resume_workflow(project, services)


# The execution an experiment-plan approval covers (M1-12 review)


def _edit_config(project: Path, old: str, new: str) -> None:
    config = project / "utux.yaml"
    text = config.read_text(encoding="utf-8")
    assert text.count(old) == 1, old
    config.write_text(text.replace(old, new), encoding="utf-8")


def _with_image(services: WorkflowServices, digest: str) -> WorkflowServices:
    services.image_digest = digest
    return services


def _plan_approved(project: Path) -> str:
    _edit_config(project, "    method: null\n", "    method: false\n")
    services, _ = _services(project, (METHOD, CODE), [PASSED])
    with pytest.raises(RunPausedError) as first:
        run_workflow(project, services, from_stage=Stage.METHODOLOGY)
    _answer(project, first.value.approval_id, "approve")
    return first.value.approval_id


def test_the_request_records_the_execution_it_approves(project: Path) -> None:
    approval_id = _plan_approved(project)
    request = load_approval_request(project / "approvals" / f"{approval_id}.request.json")
    assert request.execution is not None
    assert request.execution.image_digest == IMAGE
    assert request.execution.command == ("python", "code/main.py")
    assert request.execution.read_only_paths == ("code", "inputs")
    assert request.execution.limits.timeout_seconds == 3600.0
    services, _ = _services(project, (), [PASSED])
    resume_workflow(project, services)
    manifest = json.loads((project / "runs" / "r001" / "manifest.json").read_text("utf-8"))
    assert manifest["command"] == list(request.execution.command)
    assert manifest["container"]["image_digest"] == request.execution.image_digest


@pytest.mark.parametrize(
    "change",
    ["limits", "image"],
)
def test_a_different_execution_asks_again_before_it_runs(project: Path, change: str) -> None:
    first = _plan_approved(project)
    services, _ = _services(project, (), [PASSED])
    if change == "limits":
        _edit_config(project, "  memory_mb: null\n", "  memory_mb: 1024\n")
    else:
        # A rebuilt image: the same pack, another image id.
        services = _with_image(services, "sha256:" + "b" * 64)
    with pytest.raises(RunPausedError) as second:
        resume_workflow(project, services)
    assert second.value.approval_id != first
    request = load_approval_request(
        project / "approvals" / f"{second.value.approval_id}.request.json"
    )
    assert request.gate is not None
    assert request.gate.value == "experiment_plan"
    assert not (project / "runs" / "r001").exists()
    _answer(project, second.value.approval_id, "approve")
    services, _ = _services(project, (), [PASSED])
    if change == "image":
        services = _with_image(services, "sha256:" + "b" * 64)
    assert resume_workflow(project, services).results


def test_a_change_that_does_not_touch_the_execution_keeps_the_approval(project: Path) -> None:
    _plan_approved(project)
    _edit_config(project, "  draft: true\n", "  draft: false\n")
    services, _ = _services(project, (), [PASSED])
    assert resume_workflow(project, services).results


# The retry cap from utux.yaml


def test_the_retry_cap_comes_from_utux_yaml(project: Path) -> None:
    switch_gates_off(project)
    _edit_config(project, "  retry_cap: 2\n", "  retry_cap: 1\n")
    services, _ = _services(project, (METHOD, CODE, CODE), [FAILED, FAILED])
    with pytest.raises(RunPausedError):
        run_workflow(project, services, from_stage=Stage.METHODOLOGY)
    routes = _events(project, EventType.ROUTE_BACK)
    assert [(e.status, e.data["attempt"], e.data["cap"]) for e in routes] == [
        (EventStatus.OK, 1, 1),
        (EventStatus.REFUSED, 2, 1),
    ]


# Metric lines in method.md


@pytest.mark.parametrize(
    "method",
    [
        "# Method\n\nNo metric named.\n",
        "# Method\n\n- metric:\n",
        "# Method\n\n- Metric: r2\n",
        "# Method\n\n-  metric: r2\n",
        "# Method\n\n- metric: r2 and accuracy\n",
    ],
)
def test_a_method_without_a_valid_metric_line_stops_at_the_method_gate(
    project: Path, method: str
) -> None:
    # The methodologist's plan always renders valid metric lines; a person can
    # still edit method.md by hand before the implementation starts.
    switch_gates_off(project)

    def stop(node: str) -> None:
        if node == "implementation":
            raise RuntimeError("synthetic stop")

    first, _ = _services(project, (METHOD, CODE), [PASSED])
    first.before_stage = stop
    with pytest.raises(RuntimeError):
        run_workflow(project, first, from_stage=Stage.METHODOLOGY)
    (project / "method.md").write_text(method, encoding="utf-8")
    again, _ = _services(project, (CODE,), [PASSED])
    with pytest.raises(MethodFormatError, match="metric"):
        resume_workflow(project, again)
    nodes = [e.data["node"] for e in _events(project, EventType.STAGE_START)]
    assert nodes == ["methodology"]


def test_the_metric_line_form_is_exact() -> None:
    method = "- metric: r2\n- metric: auc_macro\n- metric: top-1.accuracy\nText - metric: x\n"
    assert named_metrics(method) == {"r2", "auc_macro", "top-1.accuracy"}


# A metric value written into the code (PR #37 review)


def test_a_metric_value_hard_coded_in_the_code_routes_back_to_implementation(
    project: Path,
) -> None:
    switch_gates_off(project)
    # The scripted metrics report r2 = 0.97.
    hard_coded = "import json, os\nprint(json.dumps({'metric': 'r2', 'value': 0.97}))\n"
    run_services, provider = _services(project, (METHOD, hard_coded, CODE_FIXED), [PASSED, PASSED])
    outcome = run_workflow(project, run_services, from_stage=Stage.METHODOLOGY)
    (route,) = _events(project, EventType.ROUTE_BACK)
    assert (route.data["to_stage"], route.data["finding"]) == ("implementation", "hardcoded_metric")
    evidence = "r2 (R0001) is 0.97, and code/main.py line 2 gives the value 0.97"
    assert route.data["evidence"] == evidence
    # The implementer gets the evidence and its own code, to change as little as it can.
    asked = provider.of("implementer")[1].messages
    assert "hardcoded_metric" in asked[-1].content
    assert evidence in asked[-1].content
    assert hard_coded in asked[-1].content
    assert "smallest change" in asked[0].content
    assert "hardcoded_metric" not in provider.of("implementer")[0].messages[-1].content
    assert [r.run_id for r in outcome.results] == ["r002"]


def test_a_route_back_goes_on_when_the_code_was_removed(project: Path) -> None:
    switch_gates_off(project)
    run_services, provider = _services(project, (METHOD, CODE, CODE_FIXED), [FAILED, PASSED])

    def remove(node: str) -> None:
        if node == "implementation":
            (project / "code" / "main.py").unlink(missing_ok=True)

    run_services.before_stage = remove
    run_workflow(project, run_services, from_stage=Stage.METHODOLOGY)
    assert "previous attempt" in provider.of("implementer")[1].messages[-1].content
    assert (project / "code" / "main.py").read_text(encoding="utf-8") == CODE_FIXED


def test_a_rounded_value_written_into_the_code_routes_back(project: Path) -> None:
    switch_gates_off(project)
    run_services, _ = _services(
        project,
        (METHOD, "r2 = 0.9737\n", CODE_FIXED),
        [_reporting(0.9736686849868033), PASSED],
    )
    run_workflow(project, run_services, from_stage=Stage.METHODOLOGY)
    (route,) = _events(project, EventType.ROUTE_BACK)
    assert route.data["finding"] == "hardcoded_metric"
    assert route.data["evidence"] == (
        "r2 (R0001) is 0.9736686849868033, and code/main.py line 1 has the number 0.9737"
    )


def test_ordinary_constants_do_not_route_back(project: Path) -> None:
    switch_gates_off(project)
    code = "folds = 5\nseed = 0\nties = [n for n in () if n > 0]\n"
    run_services, _ = _services(project, (METHOD, code), [_reporting(5)])
    run_workflow(project, run_services, from_stage=Stage.METHODOLOGY)
    assert _events(project, EventType.ROUTE_BACK) == []


# The person is told about a route back


def test_a_route_back_is_shown_when_it_happens_and_in_the_next_request(project: Path) -> None:
    shown: list[str] = []
    run_services, _ = _services(project, (METHOD, CODE, CODE_FIXED), [FAILED])
    run_services.route_shown = shown.append
    with pytest.raises(RunPausedError) as method_gate:
        run_workflow(project, run_services, from_stage=Stage.METHODOLOGY)
    _answer(project, method_gate.value.approval_id, "approve")
    with pytest.raises(RunPausedError) as plan_gate:
        resume_workflow(project, run_services)
    first = load_approval_request(
        project / "approvals" / f"{plan_gate.value.approval_id}.request.json"
    )
    assert (first.note, shown) == (None, [])
    _answer(project, plan_gate.value.approval_id, "approve")
    with pytest.raises(RunPausedError) as again:
        resume_workflow(project, run_services)
    (text,) = shown
    assert "from experiment to implementation (1 of at most 2)" in text
    assert "run r001 ended with exit status 1" in text
    path = project / "approvals" / f"{again.value.approval_id}.request.json"
    assert load_approval_request(path).note == text
    assert text in str(again.value)
    status = project_status(project)
    assert status.run is not None
    assert status.run.route_backs == (text,)
    # Asking again, with nothing answered, says it again.
    with pytest.raises(RunPausedError, match="exit status 1"):
        resume_workflow(project, run_services)
    # Once a request has told it, later requests do not repeat it.
    _answer(project, again.value.approval_id, "reject")
    replies, _ = _services(project, (CODE,), [])
    with pytest.raises(RunPausedError) as last:
        resume_workflow(project, replies)
    note = load_approval_request(
        project / "approvals" / f"{last.value.approval_id}.request.json"
    ).note
    assert note is not None
    assert "exit status 1" not in note
    assert "Synthetic feedback." in note


def test_the_retry_limit_request_says_what_was_found(project: Path) -> None:
    switch_gates_off(project)
    replies = (METHOD,) + (CODE,) * (DEFAULT_RETRY_CAP + 1)
    services, _ = _services(project, replies, [FAILED] * (DEFAULT_RETRY_CAP + 1))
    with pytest.raises(RunPausedError) as caught:
        run_workflow(project, services, from_stage=Stage.METHODOLOGY)
    note = load_approval_request(
        project / "approvals" / f"{caught.value.approval_id}.request.json"
    ).note
    assert note is not None
    assert "No route back from experiment to implementation" in note.splitlines()[-1]
    assert "run r003 ended with exit status 1" in note.splitlines()[-1]


def test_a_computed_value_is_not_a_finding(project: Path) -> None:
    switch_gates_off(project)
    computed = "import json\nresiduals = [0.01, 0.02]\nr2 = 1 - sum(residuals)\n"
    run_services, _ = _services(project, (METHOD, computed), [PASSED])
    run_workflow(project, run_services, from_stage=Stage.METHODOLOGY)
    assert _events(project, EventType.ROUTE_BACK) == []


# A route back that is over


def _route_lines(project: Path) -> tuple[str, ...]:
    run = project_status(project).run
    assert run is not None
    return run.route_backs


def test_status_marks_a_route_back_as_resolved_by_the_run_that_passed(project: Path) -> None:
    switch_gates_off(project)
    run_services, _ = _services(project, (METHOD, CODE, CODE_FIXED), [FAILED, PASSED])
    run_workflow(project, run_services, from_stage=Stage.METHODOLOGY)
    (line,) = _route_lines(project)
    assert line.startswith("Route back from experiment to implementation (1 of at most 2)")
    assert line.endswith("Resolved: run r002 passed the check")


def test_every_route_back_before_the_passing_run_is_resolved(project: Path) -> None:
    switch_gates_off(project)
    run_services, _ = _services(project, (METHOD, CODE, CODE_FIXED, CODE), [FAILED, FAILED, PASSED])
    run_workflow(project, run_services, from_stage=Stage.METHODOLOGY)
    lines = _route_lines(project)
    assert len(lines) == 2
    assert all(line.endswith("Resolved: run r003 passed the check") for line in lines)


def test_a_route_back_is_not_resolved_before_the_check_passes(project: Path) -> None:
    switch_gates_off(project)
    replies = (METHOD,) + (CODE,) * (DEFAULT_RETRY_CAP + 1)
    run_services, _ = _services(project, replies, [FAILED] * (DEFAULT_RETRY_CAP + 1))
    with pytest.raises(RunPausedError):
        run_workflow(project, run_services, from_stage=Stage.METHODOLOGY)
    lines = _route_lines(project)
    assert len(lines) == DEFAULT_RETRY_CAP + 1
    assert not any("Resolved" in line for line in lines)


def test_a_rejection_is_resolved_by_the_approval_of_the_next_version(project: Path) -> None:
    run_services, _ = _services(project, (METHOD, METHOD_NAMING_R2, CODE), [])
    with pytest.raises(RunPausedError) as first:
        run_workflow(project, run_services, from_stage=Stage.METHODOLOGY)
    _answer(project, first.value.approval_id, "reject")
    with pytest.raises(RunPausedError) as second:
        resume_workflow(project, run_services)
    assert "Resolved" not in _route_lines(project)[0]
    _answer(project, second.value.approval_id, "approve")
    with pytest.raises(RunPausedError):
        resume_workflow(project, run_services)
    (line,) = _route_lines(project)
    assert line.endswith(f"Resolved: {second.value.approval_id} was approved")
