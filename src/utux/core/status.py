"""What `utux status` reports (M1-14).

Everything is read from the project's files: the event log, the approval
requests and responses, the run manifests, the checkpoint and the lock.
Nothing is written and the project lock is not taken, so the status can be
read while a run holds it.
"""

import re
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING

from utux.budget.accounting import CostReport, project_cost_report
from utux.core.findings import AFTER_ANALYSIS, METHOD_DEPARTURE, REJECTED_AT_GATE, route_text
from utux.core.literature import novelty_text
from utux.core.workflow import (
    APPROVALS_DIRECTORY,
    CHECKPOINT_FILE,
    END_ROUTE,
    LEDGER_NODE,
    checkpointed_state,
    current_artifact,
)
from utux.errors import NoRunToResumeError
from utux.events.log import EventLog
from utux.schemas.approval import (
    ABOUT_A_FILE,
    ApprovalRequest,
    Decision,
    load_approval_request,
)
from utux.schemas.artifact_metadata import ArtifactMetadata, ArtifactState
from utux.schemas.claim_ledger import CLAIM_STATUS_ORDER, ClaimLedgerEntry, ClaimStatus
from utux.schemas.common import LimitKind, Stage
from utux.schemas.event import Event, EventStatus, EventType, event_number
from utux.schemas.literature_search import SEARCH_FILE, load_literature_search
from utux.schemas.run_manifest import load_run_manifest
from utux.workspace.layout import EVENT_LOG_FILE
from utux.workspace.staleness import Doubt, files_in_doubt, stale_artifacts
from utux.workspace.writer import LockState, read_lock

if TYPE_CHECKING:
    from utux.verification.support import Unchecked

_RUN_DIRECTORY = re.compile(r"^r([0-9]+)$")

KILLED_EXIT_STATUS = 137
"""128 + 9: the process was killed with SIGKILL."""


class RunState(StrEnum):
    """Where the last run is."""

    RUNNING = "running"
    PAUSED = "paused"
    ANSWERED = "answered"
    STOPPED = "stopped"
    UNFINISHED = "unfinished"
    FINISHED = "finished"


@dataclass(frozen=True)
class PendingApproval:
    """A request the run has not yet acted on.

    Attributes:
        approval_id: The request.
        request: Its content.
        answered: Whether a response is written; the run takes it when it
            resumes.
    """

    approval_id: str
    request: ApprovalRequest
    answered: bool


@dataclass(frozen=True)
class RunStatus:
    """The last run of the project.

    Attributes:
        run_id: The run, the id of its `run_started` event.
        mode: Its oversight mode.
        commits: Whether its stages are committed.
        state: Where it is.
        waiting_for: The request a paused or stopped run is about.
        node: The node that started last, or None.
        stage: That node's stage.
        node_finished: Whether that node finished.
        last_error: The reason of an `error` event that is the run's last
            event, or None.
        last_error_trace: The trace that error event names: the raw text
            of the answer that was not valid, kept in `.utux/traces/`.
        route_backs: The run's route backs in words, in order; one that is
            over ends with what resolved it.
    """

    run_id: str
    mode: str
    commits: bool
    state: RunState
    waiting_for: str | None
    node: str | None
    stage: Stage | None
    node_finished: bool
    last_error: str | None
    last_error_trace: str | None = None
    route_backs: tuple[str, ...] = ()


@dataclass(frozen=True)
class LastExecution:
    """The last execution run of the project, from its manifest.

    Attributes:
        run_id: The execution run, `rNNN`.
        exit_status: Its exit status, or None.
        stopped_by: The limit that stopped it, as Docker reported it, or None.
    """

    run_id: str
    exit_status: int | None
    stopped_by: LimitKind | None

    def note(self) -> str | None:
        """A note for a person on how the run ended, or None.

        Exit status 137 without a reported limit is often the memory limit,
        but only Docker's report names a limit; the note does not.
        """
        if self.exit_status == KILLED_EXIT_STATUS and self.stopped_by is None:
            return (
                "exit status 137 means the process was killed; this is often the memory "
                "limit, but Docker did not report a limit, so none is recorded"
            )
        return None


@dataclass(frozen=True)
class ProjectStatus:
    """What `utux status` shows.

    Attributes:
        run: The last run, or None if there is none.
        pending: Requests the runs have not acted on, by id.
        last_execution: The last execution run, or None.
        cost: Spend against the budget.
        lock: The project lock.
        claims: The number of claims in the ledger of each status, in the
            order of RFC-001 (M2-16).
        waiting: The claims waiting for a person's review: `needs_human`,
            not yet reviewed (M2-16).
        last_checked_at: When the last `utux verify` checked a claim: the
            latest `checked_at` of the ledger, or None without a claim.
        stale: The current artifact versions that are stale (M3-05).
        in_doubt: The files an interrupted stage may have written (M3-06).
        novelty: What the last literature search showed, in words, with the
            idea version it was made for; None without one (M3-08).
        unchecked: The statements and claims that a check could not settle,
            each with its reason (M3-10).
    """

    run: RunStatus | None
    pending: tuple[PendingApproval, ...]
    last_execution: LastExecution | None
    cost: CostReport
    lock: LockState
    claims: Mapping[ClaimStatus, int] = field(default_factory=dict)
    waiting: tuple[ClaimLedgerEntry, ...] = ()
    last_checked_at: str | None = None
    stale: tuple[ArtifactMetadata, ...] = ()
    in_doubt: tuple[Doubt, ...] = ()
    novelty: str | None = None
    unchecked: "tuple[Unchecked, ...]" = ()


def _pending(project: Path, events: list[Event]) -> tuple[PendingApproval, ...]:
    taken = {str(e.data["approval_id"]) for e in events if e.type is EventType.APPROVAL_ANSWERED}
    pending = []
    for path in sorted((project / APPROVALS_DIRECTORY).glob("a-*.request.json")):
        approval_id = path.name.removesuffix(".request.json")
        if approval_id in taken:
            continue
        answered = (path.parent / f"{approval_id}.response.json").is_file()
        pending.append(PendingApproval(approval_id, load_approval_request(path), answered))
    return tuple(pending)


def _novelty(project: Path) -> str | None:
    if not (project / SEARCH_FILE).is_file():
        return None
    search = load_literature_search(project / SEARCH_FILE)
    current = current_artifact(project, SEARCH_FILE)
    old = current is not None and current.state is ArtifactState.STALE
    stale = ", which has changed since" if old else ""
    return f"{search.idea_artifact}{stale}: {novelty_text(search)}"


def _last_execution(project: Path) -> LastExecution | None:
    runs = [
        (int(found.group(1)), path)
        for path in (project / "runs").glob("r*")
        if (found := _RUN_DIRECTORY.match(path.name)) and (path / "manifest.json").is_file()
    ]
    if not runs:
        return None
    _, path = max(runs)
    manifest = load_run_manifest(path / "manifest.json")
    return LastExecution(manifest.run_id, manifest.exit_status, manifest.stopped_by)


def _route(project: Path, run_id: str) -> object:
    """Where the check after the analysis sent the run, or None before it."""
    if not (project / CHECKPOINT_FILE).is_file():
        return None
    try:
        values, _ = checkpointed_state(project, run_id)
    except NoRunToResumeError:
        return None
    return values.get("route_to")


def _finished(project: Path, run_id: str) -> bool:
    return _route(project, run_id) == END_ROUTE


def _passed(project: Path, run_id: str) -> bool:
    """Whether the check after the analysis found nothing, so that the run went on or ended."""
    return _route(project, run_id) in (LEDGER_NODE, END_ROUTE)


def _route_backs(own: list[Event], finished: bool) -> tuple[str, ...]:
    """The route backs of a run in words, each with what resolved it, if anything did."""
    lines = []
    for position, event in enumerate(own):
        if event.type is not EventType.ROUTE_BACK:
            continue
        refused = event.status is EventStatus.REFUSED
        text = route_text(event.data, refused=refused)
        resolved = None if refused else _resolution(event, own[position + 1 :], finished)
        lines.append(text if resolved is None else f"{text}. Resolved: {resolved}")
    return tuple(lines)


def _resolution(route: Event, later: list[Event], finished: bool) -> str | None:
    """What ended a route back, from the events after it, or None while nothing did."""
    finding = route.data.get("finding")
    if finding in AFTER_ANALYSIS or finding == METHOD_DEPARTURE:
        # The run ends only when the check after the analysis finds nothing,
        # and what it checked is the last execution.
        runs = [
            str(e.data["execution_run_id"])
            for e in later
            if e.type is EventType.CODE_EXECUTION and e.status is EventStatus.OK
        ]
        if not finished or not runs:
            return None
        if finding == METHOD_DEPARTURE:
            # It does not stop the run, so the last execution may still depart.
            return f"run {runs[-1]} is used; results.md lists any departure that remains"
        return f"run {runs[-1]} passed the check"
    if finding == REJECTED_AT_GATE:
        # The gate of the stage that ran again asked about its new version.
        asked = {
            str(e.data["approval_id"])
            for e in later
            if e.type is EventType.APPROVAL_REQUESTED
            and e.data.get("gate") is not None
            and e.stage is not None
            and e.stage.value == route.data.get("to_stage")
        }
        for e in later:
            if (
                e.type is EventType.APPROVAL_ANSWERED
                and str(e.data["approval_id"]) in asked
                and e.data["decision"] != Decision.REJECT.value
            ):
                return f"{e.data['approval_id']} was approved"
    if route.data.get("to_stage") == Stage.IDEATION.value and any(
        e.type is EventType.STAGE_START and e.stage is Stage.METHODOLOGY for e in later
    ):
        return "the run went on past the literature review"
    return None


def _run(
    project: Path, events: list[Event], pending: tuple[PendingApproval, ...], lock: LockState
) -> RunStatus | None:
    started = [e for e in events if e.type is EventType.RUN_STARTED and e.status is EventStatus.OK]
    if not started:
        return None
    run = started[-1]
    own = [e for e in events if e.run_id == run.event_id]
    starts = [e for e in own if e.type is EventType.STAGE_START]
    node = str(starts[-1].data["node"]) if starts else None
    node_finished = bool(starts) and any(
        e.type is EventType.STAGE_END
        and e.data["node"] == node
        and event_number(e.event_id) > event_number(starts[-1].event_id)
        for e in own
    )
    asked = {str(e.data["approval_id"]) for e in own if e.type is EventType.APPROVAL_REQUESTED}
    mine = [p for p in pending if p.approval_id in asked]
    rejected = [
        str(e.data["approval_id"])
        for e in own
        if e.type is EventType.APPROVAL_ANSWERED and e.data["decision"] == Decision.REJECT.value
    ]
    unbound_rejected = [
        approval_id
        for approval_id in rejected
        if (project / APPROVALS_DIRECTORY / f"{approval_id}.request.json").is_file()
        and load_approval_request(
            project / APPROVALS_DIRECTORY / f"{approval_id}.request.json"
        ).kind
        not in ABOUT_A_FILE
    ]
    holder = lock.holder
    waiting_for: str | None = None
    if lock.running and holder is not None and holder.command == "run":
        state = RunState.RUNNING
    elif [p for p in mine if not p.answered]:
        state, waiting_for = RunState.PAUSED, next(p.approval_id for p in mine if not p.answered)
    elif mine:
        state, waiting_for = RunState.ANSWERED, mine[0].approval_id
    elif unbound_rejected:
        state, waiting_for = RunState.STOPPED, unbound_rejected[-1]
    elif _finished(project, run.event_id):
        state = RunState.FINISHED
    else:
        state = RunState.UNFINISHED
    last = own[-1] if own else None
    failed = last is not None and last.type is EventType.ERROR and state is RunState.UNFINISHED
    last_error = last.status_reason if failed and last is not None else None
    trace = last.data.get("trace") if failed and last is not None else None
    return RunStatus(
        run_id=run.event_id,
        mode=str(run.data["mode"]),
        commits=bool(run.data["commits"]),
        state=state,
        waiting_for=waiting_for,
        node=node,
        stage=starts[-1].stage if starts else None,
        node_finished=node_finished,
        last_error=last_error,
        last_error_trace=None if trace is None else str(trace),
        route_backs=_route_backs(own, _passed(project, run.event_id)),
    )


def project_status(project: Path) -> ProjectStatus:
    """Read the status of a project. Nothing is written.

    Raises:
        ContractValidationError: A file it reads is not valid.
        EventLogCorruptError: The event log cannot be read.
    """
    events = list(EventLog(project / EVENT_LOG_FILE))
    lock = read_lock(project)
    pending = _pending(project, events)
    # Imported here: the verification package imports the workflow, which this module serves.
    from utux.verification.support import read_ledger, unchecked

    ledger = read_ledger(project)
    counts = Counter(entry.status for entry in ledger.values())
    return ProjectStatus(
        run=_run(project, events, pending, lock),
        pending=pending,
        last_execution=_last_execution(project),
        cost=project_cost_report(project),
        lock=lock,
        claims={status: counts[status] for status in CLAIM_STATUS_ORDER if counts[status]},
        waiting=tuple(e for e in ledger.values() if e.needs_human and e.human is None),
        # Timestamps are UTC with a Z suffix, so the latest is the greatest text.
        stale=stale_artifacts(project),
        in_doubt=files_in_doubt(project),
        novelty=_novelty(project),
        unchecked=unchecked(project),
        last_checked_at=max(
            (e.checked_at for e in ledger.values() if e.checked_at is not None), default=None
        ),
    )
