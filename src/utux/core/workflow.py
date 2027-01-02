"""The workflow graph of stages 1 to 5 (milestones M1 and M3).

Six nodes run in order: `ideation`, `literature`, `methodology`,
`implementation`, `experiment` and `analysis`. The analysis belongs to stage 5,
experiment and analysis (specification, section 4), so its events and sidecars
name the stage `experiment`. Each node writes its outputs with sidecars, between a
`stage_start` and a `stage_end` event, and the stage is then committed
(ADR-0010).

A run is named by its `run_started` event: the event's id is the run id, and
the LangGraph thread id of its checkpoints. The graph state holds only ids,
relative paths, hashes and node names, never artifact text or model output;
texts are in the files, and the checkpoints are written with
`StrictCheckpointSerializer` to `.utux/checkpoints.sqlite`, after every node.

On resume, the files win: the input hashes each finished node recorded are
compared with the files, and the run restarts at the earliest node whose
inputs changed, recorded as a `run_restarted` event. A checkpoint that no
`run_started` event of the project's log matches is refused, and so is one
that cannot be read or that waits at a step this version does not have. A run
is finished only when its check said so, never because no next step is found.

LangGraph is used only in `utux.core`; this module is the one place that
builds the graph.
"""

import math
import os
import platform
import re
import shutil
import sqlite3
import time
from collections.abc import Callable, Iterator, Mapping, Sequence, Set
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from functools import partial
from pathlib import Path
from typing import Any, NoReturn, TypedDict

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, ValidationError

from utux.budget.accounting import project_cost_report, remaining, usd
from utux.core.agents import (
    METRIC_LINE,
    AnalysisOutput,
    CodeOutput,
    MethodPlan,
    Prompt,
    RelationsOutput,
    check_analysis_text,
    check_done,
    check_relations,
    check_results,
    departures_in,
    load_prompt,
    named_metrics,
    render_method,
    render_results,
    unwrap_code_fence,
)
from utux.core.checkpoints import StrictCheckpointSerializer
from utux.core.entry import DATA_FILE, HYPOTHESIS_FILE, QUESTION_FILE, RunStart, plan_start
from utux.core.findings import (
    FINDINGS as FINDINGS,
)
from utux.core.findings import (
    HARDCODED_METRIC,
    METHOD_DEPARTURE,
    METRIC_MISSING,
    NO_FINDING,
    REJECTED_AT_GATE,
    RUN_FAILED,
    one_line,
    route_text,
    written_literals,
)
from utux.core.ideation import (
    Critique,
    Ideas,
    Verdict,
    check_critique,
    check_feasible,
    judge,
    numbered,
    render_idea,
    tools_text,
)
from utux.core.literature import (
    BATCH,
    MAX_JUDGE_CALLS,
    SEARCHED,
    Citable,
    HypothesisCheck,
    Judgements,
    Queries,
    ReadWork,
    Review,
    answers_text,
    candidates,
    check_judgements,
    check_queries,
    check_review,
    citable,
    feasibility_of,
    fetch_work,
    in_bibliography,
    judgement_of,
    limit_text,
    match_reason,
    nearest,
    novelty_text,
    render_bibliography,
    render_literature,
    run_searches,
    work_text,
)
from utux.core.manuscript import (
    LinkingCheck,
    ManuscriptDraft,
    Refusal,
    assemble,
    choose_title,
    cited_works,
    linking_refusal,
    usable_claims,
)
from utux.core.manuscript_check import check_finished
from utux.core.methods import figures_of, methods_section
from utux.core.project_claims import (
    CONCLUSIONS_FILE,
    RESULTS_TEXT,
    ScopeChecker,
    build_limits,
    check_derived_claims,
    claims_text,
    execution_of_results,
    render_conclusions,
)
from utux.core.provenance import (
    bundled_datasets,
    input_dataset,
    reported_seeds,
    seeds_in_code,
)
from utux.core.relations import Refused, Related, relate, shown_values, stated_relations
from utux.core.writers import MarkdownWriter
from utux.core.writing import (
    Given,
    failed_references,
    linking_names,
    unknown_ids,
    with_manuscript,
    writer_request,
)
from utux.errors import (
    AgentOutputError,
    AnswerRejectedError,
    ApprovalMismatchError,
    BudgetExhaustedError,
    CheckpointDataError,
    CheckpointMismatchError,
    ClaimCheckError,
    ExecutorError,
    ExecutorUnavailableError,
    IdeaNotFeasibleError,
    ImageMismatchError,
    LiteratureSearchError,
    ManuscriptCheckError,
    MethodFormatError,
    MethodsError,
    ModelCallRefusedError,
    ModelProviderConfigError,
    NoRunToResumeError,
    OutputLimitError,
    RoleFailedError,
    RunPausedError,
    RunRefusedError,
    RunRejectedError,
    SourceStoreError,
)
from utux.events.log import EventLog
from utux.executors.docker import DEFAULT_LIMITS
from utux.executors.image import require_recorded_image
from utux.interfaces.executor import ExecutionStep, Executor, ResourceLimits, RunResult
from utux.interfaces.literature_source import FetchedSource, LiteratureSource, WorkMetadata
from utux.interfaces.model_provider import (
    Message,
    MessageRole,
    ModelProvider,
    ModelRequest,
    ModelResponse,
)
from utux.interfaces.writer import CitedWork
from utux.providers.profiles import models_for
from utux.schemas.approval import (
    ABOUT_A_FILE,
    ApprovalKind,
    ApprovalRequest,
    ApprovalResponse,
    Decision,
    ExecutionLimits,
    PlannedExecution,
    check_response_matches_request,
    load_approval_request,
    load_approval_response,
)
from utux.schemas.artifact_metadata import ArtifactMetadata, ArtifactState
from utux.schemas.claim_ledger import ClaimLedgerEntry, Reason
from utux.schemas.claim_limits import LIMITS_FILE, load_claim_limits
from utux.schemas.common import Scalar, Stage, Tier
from utux.schemas.event import Event, EventStatus, EventType, NewEvent
from utux.schemas.json_io import parse_json
from utux.schemas.literature_search import (
    CLOSE_MATCHES,
    LEFT_OUT,
    SEARCH_FILE,
    Feasibility,
    FoundWork,
    Judgement,
    LiteratureSearch,
    NotRead,
    SearchRun,
    assess,
    load_literature_search,
)
from utux.schemas.literature_search import Verdict as Novelty
from utux.schemas.project_config import (
    DataPolicy,
    Gate,
    OversightMode,
    ProjectConfig,
    load_project_config,
)
from utux.schemas.result_record import ResultRecord
from utux.schemas.roles import PIPELINE_TIERS, ROLE_TIERS, escalated_tier
from utux.schemas.run_manifest import (
    Container,
    GitState,
    Hardware,
    RunManifest,
    load_run_manifest,
)
from utux.schemas.run_record import RUN_RECORDS_DIRECTORY, CodeState, RoleModel, RunRecord
from utux.schemas.source_record import Concern
from utux.sources.cache import ContentCache
from utux.sources.calls import LoggedLiteratureSource
from utux.sources.passages import split_passages
from utux.sources.store import SOURCES_DIRECTORY, read_source, record_for, write_source
from utux.verification.bibtex import parse_bibtex
from utux.verification.claims import (
    OUTPUT_LIMIT_REACHED,
    TextUnit,
    citation_keys,
    complete_text,
    output_limit,
)
from utux.verification.document import text_units
from utux.verification.existence import (
    CHECK_NAME,
    BibliographyCheck,
    Reference,
    check_bibliography,
    record_bibliography_check,
)
from utux.verification.numeric import NumericCheck, check_numbers
from utux.verification.support import (
    VerificationRun,
    drop_statements,
    enter_unchecked,
    past_reviews,
    read_ledger,
    resolve_routing,
    unchecked,
    unchecked_lines,
    verify_units,
)
from utux.verification.verify import (
    REPORT_FILE,
    Bibliography,
    VerifyResult,
    check_result_claims,
    claim_counts,
    estimate_cost,
    gather_sources,
    read_records,
    render_report,
    waiting_for_review,
)
from utux.workspace import staleness
from utux.workspace.atomic import atomic_write_text, sync, sync_directories
from utux.workspace.commits import check_commits, commit_stage, head_commit
from utux.workspace.hashing import hash_file
from utux.workspace.layout import (
    CLAIM_LEDGER_FILE,
    CONFIG_FILE,
    EVENT_LOG_FILE,
    MANUSCRIPT_FILE,
    RESULTS_FILE,
    TRACES_DIRECTORY,
)
from utux.workspace.model_cache import ModelCache
from utux.workspace.model_calls import LoggedModelCaller
from utux.workspace.results import METRICS_FILE, manifest_outputs, record_run
from utux.workspace.source_tree import code_state, source_tree
from utux.workspace.unrecorded import KeptFile, is_unrecorded, keep_unrecorded
from utux.workspace.writer import writing_command

LEDGER_NODE = "ledger"
"""The claims of the project and their checks, before anything is written (M3-10)."""

MANUSCRIPT_NODE = "manuscript"
"""The manuscript, from claims, records and figures (M3-12)."""

NODES = (
    "ideation",
    "literature",
    "methodology",
    "implementation",
    "experiment",
    "analysis",
    LEDGER_NODE,
    MANUSCRIPT_NODE,
)
"""The nodes of the graph that run a stage, in order."""

NOVELTY_NODE = "novelty"
"""What the search showed decides where the run goes after the literature
review; not a stage, so it writes no stage events and makes no commit."""

CHECKPOINT_FILE = ".utux/checkpoints.sqlite"
"""The checkpoint database of a project."""

STAGE_OF = {
    "ideation": Stage.IDEATION,
    "literature": Stage.LITERATURE,
    "methodology": Stage.METHODOLOGY,
    "implementation": Stage.IMPLEMENTATION,
    "experiment": Stage.EXPERIMENT,
    "analysis": Stage.EXPERIMENT,
    LEDGER_NODE: Stage.WRITING,
    MANUSCRIPT_NODE: Stage.WRITING,
}

SYSTEM_ACTOR = "system:utux"
EDITED_BY = "human:unknown"
"""Who made a version that changed outside utux: a person, not known by name."""

_DEFAULT_TIMEOUT_SECONDS = 3600.0


@dataclass
class WorkflowServices:
    """What a run uses besides the project directory.

    Attributes:
        provider: The model provider; tests pass a scripted one.
        executor: The executor; tests pass the scripted one.
        image_digest: The image to run code in, the pack's recorded image.
        locked_packages: Reads the package versions from inside an image.
        rootless: Whether the executor runs rootless Docker.
        prompts: The directory of the pack's prompts.
        image_directory: The pack's image directory, whose recorded image
            the step must use; None leaves the check to the executor.
        start_shown: Called with where a new run starts, before it does;
            `utux run` prints it (M3-06).
        replacing_shown: Called when a run resumes, before any stage runs,
            with each unrecorded file the run is going to replace.
        file_kept_shown: Called with the copy of an unrecorded file, before
            a stage replaces the file.
        early_shown: Called before a run that starts at stage 1 or 2, with
            where its searches go and the estimate of these stages.
        record_shown: Called with the record of a run once it has started.
        route_shown: Called with a route back in words when it happens;
            `utux run` prints it.
        wait: Waits this many seconds, before failed searches are made once
            more; tests pass one that does not.
        claims_shown: Called with the claims of the project in words, once
            the ledger step has checked them.
        novelty_shown: Called with what the literature search showed, in
            words, once stage 2 has written its files;
        estimate_shown: Called with the estimate before a stage that asks a
            model; `utux run` prints it (M3-03).
        literature: The literature sources by name: `openalex` and `arxiv`
            are searched, and `crossref` resolves references (M3-08). A run
            that has the literature review needs one that is searched.
        literature_cache: Where fetched sources are kept, or None. Searches
            are never cached, so that a date is the date of its search.
        before_stage: Called with a node's name before it starts; tests use
            it to look at the log or to stop a run.
        inside_stage: Called with a node's name and `staged` once its outputs
            are in the staging area, and `moved` once they are in place; tests
            use it to stop a node halfway.
    """

    provider: ModelProvider
    executor: Executor
    image_digest: str
    locked_packages: Callable[[str], dict[str, str]]
    rootless: bool
    prompts: Path
    before_stage: Callable[[str], None] | None = None
    image_directory: Path | None = None
    inside_stage: Callable[[str, str], None] | None = None
    start_shown: Callable[[RunStart], None] | None = None
    replacing_shown: Callable[["ReplacedFile"], None] | None = None
    file_kept_shown: Callable[[KeptFile], None] | None = None
    early_shown: Callable[["EarlyStages"], None] | None = None
    record_shown: Callable[[RunRecord], None] | None = None
    route_shown: Callable[[str], None] | None = None
    wait: Callable[[float], None] = time.sleep
    novelty_shown: Callable[[str], None] | None = None
    claims_shown: Callable[[list[str]], None] | None = None
    estimate_shown: Callable[["StageEstimate"], None] | None = None
    literature: Mapping[str, LiteratureSource] = field(default_factory=dict)
    literature_cache: ContentCache | None = None


@dataclass(frozen=True)
class ReplacedFile:
    """A file with unrecorded content that a resumed run is going to replace.

    Attributes:
        path: The file.
        stage: The stage that replaces it.
        use_from: The stage to start a new run at to use the file instead,
            or None if no stage starts from it.
        in_doubt: Whether an interrupted stage may have written it, so that
            using it also needs `--supplied`.
    """

    path: str
    stage: Stage
    use_from: Stage | None
    in_doubt: bool


@dataclass(frozen=True)
class RunOutcome:
    """How a run ended.

    Attributes:
        run_id: The run, the id of its `run_started` event.
        commits: Whether stages were committed.
        results: The result records of the run.
        finished: Whether the run ended; False if it stopped after the stage
            `--to` named, and `utux run` continues it.
    """

    run_id: str
    commits: bool
    results: tuple[ResultRecord, ...]
    finished: bool = True


class StageRecord(TypedDict):
    """What a finished node recorded.

    Its inputs and outputs by path and hash, and the artifact versions it made.
    """

    inputs: dict[str, str]
    outputs: dict[str, str]
    artifacts: list[str]


class RunState(TypedDict, total=False):
    """The graph state. Only ids, relative paths, hashes and small enums.

    `route_to` and `finding` are set by the check after the analysis, or by
    a rejection at a gate: the node to go back to (or `end`) and the finding
    that sends the run there (or `none`). After a rejection, `feedback` is
    the id of the approval whose response holds the person's feedback.
    `novelty_route` is the node after the literature review: `ideation` for
    a generated idea that is not novel, else `methodology`.
    """

    stages: dict[str, StageRecord]
    experiment_run: str
    results: list[str]
    route_to: str
    finding: str
    feedback: str
    novelty_route: str


def _now() -> datetime:
    return datetime.now(UTC)


def _timestamp() -> str:
    return _now().strftime("%Y-%m-%dT%H:%M:%SZ")


def _hash_or_none(path: Path) -> str | None:
    return hash_file(path) if path.is_file() else None


# Sidecars


def _sidecars(project: Path) -> list[ArtifactMetadata]:
    found = []
    for path in sorted((project / ".utux" / "meta").glob("*.json")):
        text = path.read_text(encoding="utf-8")
        found.append(ArtifactMetadata.validate_document(parse_json(text, str(path)), str(path)))
    return found


def _version(artifact_id: str) -> int:
    return int(artifact_id.rsplit("-v", 1)[1])


def current_artifact(project: Path, path: str) -> ArtifactMetadata | None:
    """The current version of a path: its sidecar with the highest version."""
    versions = [s for s in _sidecars(project) if s.path == path]
    return max(versions, key=lambda s: _version(s.artifact_id)) if versions else None


STAGING_DIRECTORY = ".utux/staging"
"""Where a node writes its outputs and sidecars before it completes."""


class _Staging:
    """The staging area of one node: the project's paths below its own root.

    A node writes here; only when it completes are the files moved into the
    project, sidecars last (specification, section 7, "A stage stops
    halfway"). A node that starts again starts from an empty area.
    """

    def __init__(self, project: Path, node: str) -> None:
        self.project = project
        self.relative = f"{STAGING_DIRECTORY}/{node}"
        self.root = project / self.relative

    def clean(self) -> None:
        if self.root.exists():
            shutil.rmtree(self.root)

    def path(self, relative: str) -> Path:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def move_into_project(self, before_replace: Callable[[str, Path], None]) -> None:
        """Move the files into the project, sidecars last.

        `before_replace` is called with each file's path and its new content's
        file before the project's own file is replaced.
        """
        files = sorted(p for p in self.root.rglob("*") if p.is_file())
        sidecars = [p for p in files if p.relative_to(self.root).parts[:2] == (".utux", "meta")]
        # Forced to disk in this order, so that after a power loss too a
        # sidecar on disk means its file is, and `stage_end`, which is logged
        # after this, means both are.
        for group in ([p for p in files if p not in sidecars], sidecars):
            moved = []
            for path in group:
                target = self.project / path.relative_to(self.root)
                target.parent.mkdir(parents=True, exist_ok=True)
                if path not in sidecars:
                    before_replace(path.relative_to(self.root).as_posix(), path)
                sync(path)
                os.replace(path, target)
                moved.append(target)
            sync_directories(moved, self.project)
        shutil.rmtree(self.root)
        staging = self.project / STAGING_DIRECTORY
        if staging.is_dir() and not any(staging.iterdir()):
            staging.rmdir()


def _record_artifact(
    project: Path,
    staging: _Staging | None,
    name: str,
    path: str,
    stage: Stage,
    created_by: str,
    inputs: tuple[str, ...],
) -> str:
    """Record a version of an artifact and return its id.

    The content is read from the staging area if the node wrote it there.
    If the current version of the path already has this content, these
    inputs and this maker, it is that version: a node run again after a
    crash makes no second, identical version.
    """
    root = project if staging is None else staging.root
    content_hash = hash_file(root / path)
    current = current_artifact(project, path)
    if (
        current is not None
        and current.content_hash == content_hash
        and current.input_artifacts == inputs
        and current.created_by == created_by
        and current.state is ArtifactState.VALID
    ):
        return current.artifact_id
    taken = [
        _version(s.artifact_id) for s in _sidecars(project) if s.artifact_id.startswith(name + "-v")
    ]
    artifact_id = f"{name}-v{max(taken, default=0) + 1:03d}"
    sidecar = ArtifactMetadata(
        schema_version=ArtifactMetadata.SCHEMA_VERSION,
        artifact_id=artifact_id,
        path=path,
        stage=stage,
        created_by=created_by,
        created_at=_timestamp(),
        input_artifacts=inputs,
        content_hash=content_hash,
        state=ArtifactState.VALID,
    )
    target = root / ".utux" / "meta" / f"{artifact_id}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(target, sidecar.to_json())
    return artifact_id


def _current_id(project: Path, path: str) -> tuple[str, ...]:
    current = current_artifact(project, path)
    return () if current is None else (current.artifact_id,)


# The inputs of each node, as they are now


IDEA_FILE = "idea.md"
LITERATURE_FILE = "literature.md"
REFERENCES_FILE = "references.bib"


def _current_idea(project: Path) -> str | None:
    """The file that holds the project's idea: `idea.md`, `inputs/hypothesis.md` or neither.

    A person's hypothesis is the idea until an idea is built from this very
    version of it, or a person supplies or edits `idea.md`. So an older
    generated idea never takes the place of a hypothesis written after it.
    """
    generated = (project / IDEA_FILE).is_file()
    if not (project / HYPOTHESIS_FILE).is_file():
        return IDEA_FILE if generated else None
    if not generated:
        return HYPOTHESIS_FILE
    idea = current_artifact(project, IDEA_FILE)
    if idea is None or idea.created_by.startswith("human:"):
        return IDEA_FILE
    hypothesis = current_artifact(project, HYPOTHESIS_FILE)
    built = hypothesis is not None and hypothesis.artifact_id in idea.input_artifacts
    return IDEA_FILE if built else HYPOTHESIS_FILE


def _record_hypothesis(project: Path, actor: str) -> None:
    """Record `inputs/hypothesis.md` as an artifact, made by the person (M3-08).

    Approvals and staleness speak of a version. A changed file is a new
    version, made by a person not known by name.
    """
    path = project / HYPOTHESIS_FILE
    if not path.is_file():
        return
    current = current_artifact(project, HYPOTHESIS_FILE)
    if current is None:
        _record_artifact(project, None, "hypothesis", HYPOTHESIS_FILE, Stage.IDEATION, actor, ())
    elif hash_file(path) != current.content_hash:
        _record_artifact(
            project,
            None,
            "hypothesis",
            HYPOTHESIS_FILE,
            Stage.IDEATION,
            EDITED_BY,
            (current.artifact_id,),
        )
        mark_stale(project, current.artifact_id)


def _person_files(project: Path) -> list[str]:
    return sorted(
        path.relative_to(project).as_posix() for path in (project / "inputs").glob("*.md")
    )


def _question_files(project: Path) -> list[str]:
    """What the methodology reads: the person's files, the idea and the literature review."""
    literature = [LITERATURE_FILE] if (project / LITERATURE_FILE).is_file() else []
    return _idea_files(project) + literature


def _idea_files(project: Path) -> list[str]:
    """The person's files, and `idea.md` when it is the idea."""
    return _person_files(project) + ([IDEA_FILE] if _current_idea(project) == IDEA_FILE else [])


def _current_inputs(project: Path, node: str, state: RunState) -> dict[str, str | None]:
    if node == "ideation":
        paths = _person_files(project)
    elif node == "literature":
        paths = _idea_files(project)
    elif node == "methodology":
        paths = _question_files(project)
    elif node == "implementation":
        paths = ["method.md"]
    elif node == "experiment":
        paths = ["code/main.py"]
    elif node == LEDGER_NODE:
        paths = _ledger_files(project)
    elif node == MANUSCRIPT_NODE:
        paths = _manuscript_files(project)
    else:
        run = state.get("experiment_run")
        paths = [] if run is None else [f"runs/{run}/manifest.json"]
    return {path: _hash_or_none(project / path) for path in paths}


# The nodes


@dataclass
class _Context:
    project: Path
    services: WorkflowServices
    config: ProjectConfig
    log: EventLog
    caller: LoggedModelCaller
    run_id: str
    commits: bool


def _with_finding(context: _Context, state: RunState, node: str, inputs: str) -> str:
    """Add why the run came back to this node, if it did: a finding or a person's feedback."""
    if state.get("route_to") != node:
        return inputs
    finding = state.get("finding", NO_FINDING)
    if finding == REJECTED_AT_GATE and state.get("feedback"):
        response = _response(context.project, state["feedback"])
        request = load_approval_request(_request_path(context.project, state["feedback"]))
        if response is not None and request.kind is ApprovalKind.IDEA_FINDING:
            found = str(request.question).removesuffix(answers_text(str(request.path))).rstrip()
            return (
                f"{inputs}\n\nA person rejected the idea in {request.path} after this finding:"
                f"\n\n{found}\n\nTheir feedback:\n\n{response.feedback}"
            )
        if response is not None and response.feedback is not None:
            return (
                inputs
                + "\n\nA person rejected the previous version of this stage's output with "
                + "this feedback:\n\n"
                + response.feedback
            )
    if finding == Novelty.CLOSE_SAME_DATA:
        search = load_literature_search(context.project / SEARCH_FILE)
        return (
            f"{inputs}\n\nThe previous chosen idea was sent back to this stage, because it is not "
            f"novel. Propose ideas that these works do not cover:\n\n{match_reason(search)}"
        )
    if finding != NO_FINDING:
        back = _routes_to(context, STAGE_OF[node])
        evidence = back[-1].data.get("evidence") if back else None
        asked = (
            inputs
            + "\n\nThe previous attempt was sent back to this stage with the finding: "
            + f"{finding}."
        )
        if evidence is not None:
            asked += f"\n\nThe evidence: {evidence}."
        code = context.project / "code" / "main.py"
        # A person may have removed it since; the method is enough to write it again.
        if node == "implementation" and code.is_file():
            previous = code.read_text(encoding="utf-8")
            asked += f"\n\nThe code of the previous attempt:\n\n{previous}"
        return asked
    return inputs


def _routes_to(context: _Context, stage: Stage) -> list[Event]:
    """This run's route backs to a stage that were made, in order."""
    return [
        event
        for event in context.log
        if event.type is EventType.ROUTE_BACK
        and event.run_id == context.run_id
        and event.status is EventStatus.OK
        and event.data.get("to_stage") == stage.value
    ]


_ROLES_OF = {
    "ideation": ("ideator", "idea_critic"),
    "literature": ("idea_critic", "query_writer", "literature_reviewer"),
    "methodology": ("methodologist",),
    "implementation": ("implementer",),
    "analysis": ("analyst",),
    LEDGER_NODE: ("analyst",),
    MANUSCRIPT_NODE: ("writer",),
}
"""The roles a node asks, in order. In the ideation, the critic is asked about
each valid answer of the ideator."""


def _expected_calls(context: _Context, node: str) -> list[tuple[str, int]]:
    """The roles a node is going to ask, each with the most valid answers it needs."""
    roles = _ROLES_OF.get(node, ())
    if node == LEDGER_NODE:
        # One record has no relation to propose.
        return [("analyst", 1)] if len(_current_records(context.project)) > 1 else []
    if node == MANUSCRIPT_NODE:
        # Without a usable claim there is nothing to arrange.
        return [("writer", 1)] if _writing_parts(context).given.claims else []
    if node != "literature":
        return [(role, 1) for role in roles]
    calls = [("idea_critic", 1)] if _current_idea(context.project) == HYPOTHESIS_FILE else []
    if _may_search(context):
        calls += [("query_writer", 1), ("literature_reviewer", MAX_JUDGE_CALLS + 1)]
    return calls


INVALID_STRUCTURED_OUTPUT = "invalid_structured_output"


@dataclass(frozen=True)
class StageEstimate:
    """The model calls a stage is expected to make, before it starts (M3-03).

    `calls` is the answers the stage needs, all at the start tier: one, or
    for the literature review the most it can need. `upper_calls` asks twice
    for each at every tier from the start to `strong`, the most the stage's
    role can be asked with its re-ask and its escalations (ADR-0025). Prices are the
    mean cost of the model's past calls in the project; None when a model
    has no past call of known cost, never zero.
    """

    stage: Stage
    role: str
    model: str
    calls: int
    upper_calls: int
    usd: Decimal | None
    upper_usd: Decimal | None
    unknown_models: tuple[str, ...]
    remaining_usd: Decimal


@dataclass(frozen=True)
class EarlyStages:
    """What a run that starts at stage 1 or 2 does there, before it starts (M3-09).

    `searched` and `resolved` name the sources that get the search queries and
    those asked only about the works found; both are empty when the run stops
    before the review, or the data policy allows no search (`local_only`).
    The numbers are as in `StageEstimate`, over every role of `stages`, for
    one pass: a route back to ideation adds another.
    """

    stages: tuple[Stage, ...]
    searched: tuple[str, ...]
    resolved: tuple[str, ...]
    local_only: bool
    calls: int
    upper_calls: int
    usd: Decimal | None
    upper_usd: Decimal | None
    unknown_models: tuple[str, ...]


def _early_stages(context: _Context, first: Stage, to_stage: Stage | None) -> EarlyStages | None:
    """What the run does in stages 1 and 2, or None when it starts after them."""
    last = Stage.IDEATION if to_stage is Stage.IDEATION else Stage.LITERATURE
    nodes = [
        node
        for node in ("ideation", "literature")
        if RUN_STAGES.index(first) <= RUN_STAGES.index(STAGE_OF[node]) <= RUN_STAGES.index(last)
    ]
    if not nodes:
        return None
    estimates = [
        _estimate(context, node, role, calls)
        for node in nodes
        for role, calls in _expected_calls(context, node)
        # The idea of this run is then a generated one, which stage 1 checks.
        if not (node == "literature" and role == "idea_critic" and "ideation" in nodes)
    ]
    review = "literature" in nodes
    searching = review and _may_search(context)
    sources = context.services.literature
    known = [e.usd for e in estimates if e.usd is not None]
    bounds = [e.upper_usd for e in estimates if e.upper_usd is not None]
    return EarlyStages(
        stages=tuple(STAGE_OF[node] for node in nodes),
        searched=tuple(n for n in SEARCHED if n in sources) if searching else (),
        resolved=tuple(sorted(set(sources) - set(SEARCHED))) if searching else (),
        local_only=review and not searching,
        calls=sum(e.calls for e in estimates),
        upper_calls=sum(e.upper_calls for e in estimates),
        usd=sum(known, Decimal(0)) if len(known) == len(estimates) else None,
        upper_usd=sum(bounds, Decimal(0)) if len(bounds) == len(estimates) else None,
        unknown_models=tuple(sorted({m for e in estimates for m in e.unknown_models})),
    )


def _mean_costs(context: _Context) -> dict[str, Decimal]:
    costs: dict[str, list[Decimal]] = {}
    for event in context.log:
        if event.type is EventType.MODEL_CALL and event.model and event.cost_usd is not None:
            costs.setdefault(event.model, []).append(usd(event.cost_usd))
    return {model: sum(found, Decimal(0)) / len(found) for model, found in costs.items()}


def _tiers(context: _Context, node: str, role: str) -> list[Tier]:
    """The tiers a role may be asked at, from its start."""
    tiers = [_start(context, node, role).tier]
    while (up := escalated_tier(role, tiers[-1])) is not None:
        tiers.append(up)
    return tiers


def _estimate(context: _Context, node: str, role: str, calls: int) -> StageEstimate:
    tiers = _tiers(context, node, role)
    rounds = calls
    if node == "ideation":
        # Asked again for each answer the role before it gives, one per tier.
        roles = _ROLES_OF[node]
        rounds = math.prod(len(_tiers(context, node, r)) for r in roles[: roles.index(role)])
    models = [_model_of(context, role, tier) for tier in tiers]
    means = _mean_costs(context)
    unknown = tuple(sorted({m for m in models if m not in means}))
    report = project_cost_report(context.project)
    return StageEstimate(
        stage=STAGE_OF[node],
        role=role,
        model=models[0],
        calls=calls,
        upper_calls=rounds * RE_ASKS_PER_TIER * len(tiers),
        usd=None if models[0] not in means else calls * means[models[0]],
        upper_usd=None
        if unknown
        else sum((rounds * RE_ASKS_PER_TIER * means[m] for m in models), Decimal(0)),
        unknown_models=unknown,
        remaining_usd=remaining(report.summary.total, usd(report.budget.total_usd)),
    )


RE_ASKS_PER_TIER = 2
"""An answer and its one re-ask, at each tier a role may reach."""


def _log_estimate(context: _Context, node: str, role: str, calls: int) -> None:
    estimate = _estimate(context, node, role, calls)
    context.log.append(
        NewEvent(
            actor=SYSTEM_ACTOR,
            type=EventType.COST_ESTIMATE,
            status=EventStatus.OK,
            run_id=context.run_id,
            stage=estimate.stage,
            data={
                "command": "run",
                "calls": estimate.calls,
                "estimated_cost_usd": None if estimate.usd is None else float(estimate.usd),
                "upper_calls": estimate.upper_calls,
                "upper_cost_usd": None if estimate.upper_usd is None else float(estimate.upper_usd),
                "remaining_usd": float(estimate.remaining_usd),
                "unknown_models": " ".join(estimate.unknown_models) or None,
            },
        )
    )
    if context.services.estimate_shown is not None:
        context.services.estimate_shown(estimate)


def _model_of(context: _Context, role: str, tier: Tier) -> str:
    model = models_for(context.config).tiers.get(tier)
    if model is None:
        raise ModelProviderConfigError(
            f"no model is configured for the tier {tier.value} of the role {role} in "
            f"{CONFIG_FILE} (models.tiers)"
        )
    return model


def _base_tier(context: _Context, role: str) -> Tier:
    """The role's tier: `models.roles`, else the registry's default (M3-03)."""
    return models_for(context.config).roles.get(role, ROLE_TIERS[role])


def _check_routes(context: _Context, stage: Stage) -> list[str]:
    """The findings of this run's route backs to a stage from the check, in order.

    A person's rejection at a gate is a route back too, but not a rejection
    by a check, so it does not escalate (ADR-0025).
    """
    return [
        str(event.data.get("finding"))
        for event in _routes_to(context, stage)
        if event.data.get("finding") != REJECTED_AT_GATE
    ]


@dataclass(frozen=True)
class _Start:
    tier: Tier
    escalated_from: Tier | None
    reason: str | None


def _start(context: _Context, node: str, role: str) -> _Start:
    """Where a node's role starts: one tier up per route back from the check, up to strong."""
    tier, below, reason = _base_tier(context, role), None, None
    for finding in _check_routes(context, STAGE_OF[node]):
        up = escalated_tier(role, tier)
        if up is None:
            break
        tier, below, reason = up, tier, finding
    return _Start(tier, below, reason)


def _call(
    context: _Context,
    node: str,
    role: str,
    prompt: Prompt,
    inputs: str,
    tier: Tier,
    retry_reason: str | None,
    escalated_from: Tier | None,
) -> ModelResponse:
    model = _model_of(context, role, tier)
    try:
        response = context.caller.call(
            ModelRequest(
                model=model,
                messages=(
                    Message(role=MessageRole.SYSTEM, content=prompt.fill()),
                    Message(role=MessageRole.USER, content=inputs),
                ),
                timeout_seconds=300.0,
                temperature=0.0,
                max_output_tokens=_output_limit(context, model),
            ),
            actor=f"agent:{role}",
            prompt_version=prompt.version,
            stage=STAGE_OF[node],
            run_id=context.run_id,
            retry_reason=retry_reason,
            escalated_from=escalated_from,
        )
    except BudgetExhaustedError as error:
        _pause_for_budget(context, node, error)
    return response


def _output_limit(context: _Context, model: str) -> int:
    """The limit of every request to a model, so that a provider holds no more credit for it."""
    return output_limit(model, models_for(context.config).output_limits)


def _ask[T: BaseModel](
    context: _Context,
    node: str,
    role: str,
    inputs: str,
    output: type[T],
    check: Callable[[T], None] | None = None,
    prompt_name: str | None = None,
) -> T:
    """Ask a role for its JSON answer, validate it, and ask again if it fails.

    An answer that is not valid, or that the output limit cut off, is asked
    once more at the same tier; the two have different reasons. A
    rejection by the role's check is asked again one tier up, and at
    `strong` it stands (ADR-0025, M3-03). The start tier is one up per route
    back from the check after the experiment. The check may itself ask
    another role; if that one fails, the stage fails with its error. The
    prompt is the role's own, unless `prompt_name` names another.

    Raises:
        RoleFailedError: The answer is still not valid, or still rejected
            at the last tier. An `error` event records it, with the code of
            the last problem.
    """
    prompt = load_prompt(context.services.prompts, prompt_name or role)
    start = _start(context, node, role)
    tier, escalated_from, retry_reason = start.tier, start.escalated_from, start.reason
    problem = ""
    code = INVALID_STRUCTURED_OUTPUT
    asked = inputs
    invalid_at_tier = 0
    while True:
        response = _call(context, node, role, prompt, asked, tier, retry_reason, escalated_from)
        call = context.caller.last_event
        given = context.caller.last_answer()
        try:
            answer = output.model_validate_json(unwrap_code_fence(complete_text(response)))
            if check is not None:
                check(answer)
            # Only an answer that passed its checks is kept in the cache.
            context.caller.keep_last(given)
            return answer
        except RoleFailedError:
            raise
        except OutputLimitError as error:
            problem, code = str(error), OUTPUT_LIMIT_REACHED
        except ValidationError as error:
            problem = "; ".join(
                f"{'.'.join(str(p) for p in e['loc']) or 'answer'}: {e['msg']}"
                for e in error.errors()
            )
            code = INVALID_STRUCTURED_OUTPUT
        except AnswerRejectedError as error:
            problem, code = str(error), error.code
        except AgentOutputError as error:
            problem, code = str(error), INVALID_STRUCTURED_OUTPUT
        trace = _keep_trace(context, call, response.content)
        asked = (
            inputs
            + "\n\nYour previous answer was not valid: "
            + problem
            + "\nAnswer again with a single JSON object and nothing else"
            + (", and make it shorter." if code == OUTPUT_LIMIT_REACHED else ".")
        )
        if code in (INVALID_STRUCTURED_OUTPUT, OUTPUT_LIMIT_REACHED):
            invalid_at_tier += 1
            if invalid_at_tier > 1:
                break
            retry_reason, escalated_from = code, None
            continue
        up = escalated_tier(role, tier)
        if up is None:
            break
        tier, escalated_from, retry_reason, invalid_at_tier = up, tier, code, 0
    context.log.append(
        NewEvent(
            actor=SYSTEM_ACTOR,
            type=EventType.ERROR,
            status=EventStatus.ERROR,
            status_reason=code,
            run_id=context.run_id,
            stage=STAGE_OF[node],
            data={"trace": trace},
        )
    )
    if code == OUTPUT_LIMIT_REACHED:
        model = _model_of(context, role, tier)
        problem += (
            f"; the limit is {_output_limit(context, model)}, and "
            f"models.output_limits.{model} in {CONFIG_FILE} can raise it"
        )
    raise RoleFailedError(
        f"the {role}'s answer was not valid, so the {node} stage failed: {problem}"
    )


def _keep_trace(context: _Context, call: Event | None, content: str) -> str | None:
    """Keep the raw text of an answer that was not valid; return its path.

    The file is `.utux/traces/<event id of the call>.txt`. Traces stay on
    the machine: git ignores them and a stage commit never adds them.
    """
    if call is None:
        return None
    path = f"{TRACES_DIRECTORY}/{call.event_id}.txt"
    (context.project / TRACES_DIRECTORY).mkdir(parents=True, exist_ok=True)
    atomic_write_text(context.project / path, content)
    return path


def _texts(project: Path, paths: list[str]) -> str:
    return "\n\n".join(
        f"{path}:\n\n" + (project / path).read_text(encoding="utf-8") for path in paths
    )


def _limits_text(limits: ExecutionLimits) -> str:
    return (
        f"{limits.cpus:g} CPU, {limits.memory_mb} MB of memory, {limits.gpus} GPU, "
        f"{limits.disk_mb} MB of disk, {limits.timeout_seconds:g} seconds"
    )


def _ideation(
    context: _Context, state: RunState, staging: _Staging
) -> tuple[StageRecord, RunState]:
    project, services = context.project, context.services
    files = _person_files(project)
    inputs = {p: hash_file(project / p) for p in files}
    packages = services.locked_packages(services.image_digest)
    limits = planned_execution(context.config, services.image_digest).limits
    given = (
        "The person's files:\n\n"
        + _texts(project, files)
        + "\n\n"
        + tools_text(packages, _limits_text(limits))
    )
    if state.get("route_to") == "ideation" and _current_idea(project) == IDEA_FILE:
        # The feedback speaks about these ideas.
        given += "\n\nThe previous ideas, which were sent back:\n\n" + _texts(project, ["idea.md"])
    asked = _with_finding(context, state, "ideation", given)
    # Each verdict with the model that proposed and the one that judged.
    verdicts: list[tuple[Verdict, str | None, str | None]] = []

    def answered_by() -> str | None:
        call = context.caller.last_event
        return None if call is None else call.model

    def criticise(ideas: Ideas) -> None:
        proposed_by = answered_by()
        critique = _ask(
            context,
            "ideation",
            "idea_critic",
            f"{asked}\n\nThe candidates:\n\n{numbered(ideas, packages)}",
            Critique,
            check=lambda answer: check_critique(answer, ideas),
        )
        verdict = judge(ideas, critique, packages)
        check_feasible(verdict)
        verdicts.append((verdict, proposed_by, answered_by()))

    _ask(context, "ideation", "ideator", asked, Ideas, check=criticise)
    verdict, proposed_by, judged_by = verdicts[-1]
    atomic_write_text(
        staging.path("idea.md"),
        render_idea(verdict, proposed_by if proposed_by == judged_by else None),
    )
    artifact = _record_artifact(
        project,
        staging,
        "idea",
        IDEA_FILE,
        Stage.IDEATION,
        "agent:ideator",
        _current_id(project, HYPOTHESIS_FILE),
    )
    return {
        "inputs": inputs,
        "outputs": {"idea.md": hash_file(staging.path("idea.md"))},
        "artifacts": [artifact],
    }, {}


def _methodology(
    context: _Context, state: RunState, staging: _Staging
) -> tuple[StageRecord, RunState]:
    project = context.project
    inputs = {p: hash_file(project / p) for p in _question_files(project)}
    idea = _current_idea(project)
    asked = _with_finding(
        context,
        state,
        "methodology",
        "The research question and the data description:\n\n"
        + _texts(project, _question_files(project))
        + ("\n\nDesign the method for the chosen idea of idea.md." if idea == IDEA_FILE else "")
        + _limit_of(project, idea),
    )
    plan = _ask(context, "methodology", "methodologist", asked, MethodPlan)
    atomic_write_text(staging.path("method.md"), render_method(plan))
    artifact = _record_artifact(
        project,
        staging,
        "method",
        "method.md",
        Stage.METHODOLOGY,
        "agent:methodologist",
        (*(() if idea is None else _current_id(project, idea)), *_literature_id(project)),
    )
    return {
        "inputs": inputs,
        "outputs": {"method.md": hash_file(staging.path("method.md"))},
        "artifacts": [artifact],
    }, {}


def _limit_of(project: Path, idea: str | None) -> str:
    """The limit stage 2 found for this version of the idea, for the methodologist."""
    if idea is None or not (project / SEARCH_FILE).is_file():
        return ""
    search = load_literature_search(project / SEARCH_FILE)
    if search.feasibility is None or (search.idea_artifact,) != _current_id(project, idea):
        return ""
    limit = limit_text(search.feasibility)
    return f"\n\n{limit}" if limit else ""


def _literature_id(project: Path) -> tuple[str, ...]:
    return _current_id(project, LITERATURE_FILE) if (project / LITERATURE_FILE).is_file() else ()


# The literature review (stage 2, M3-08)


class _RunSource:
    """A literature source as a run uses it: searched afresh, fetched through the cache."""

    def __init__(self, context: _Context, source: LiteratureSource) -> None:
        def logged(cache: ContentCache | None) -> LoggedLiteratureSource:
            return LoggedLiteratureSource(
                context.log, source, cache, policy=context.config.data_policy
            )

        self._run_id = context.run_id
        self._fresh = logged(None)
        self._cached = logged(context.services.literature_cache)

    def search(self, query: str, limit: int) -> tuple[WorkMetadata, ...]:
        return self._fresh.search(query, limit, run_id=self._run_id, stage=Stage.LITERATURE)

    def fetch(self, identifier: str) -> FetchedSource:
        return self._cached.fetch(identifier, run_id=self._run_id, stage=Stage.LITERATURE)

    def resolve(self, identifier: str) -> WorkMetadata:
        return self._cached.resolve(identifier, run_id=self._run_id, stage=Stage.LITERATURE)


def _may_search(context: _Context) -> bool:
    """Whether the data policy lets the run search any source."""
    local_only = context.config.data_policy is DataPolicy.LOCAL_ONLY
    return any(
        name in SEARCHED and not (local_only and source.is_external)
        for name, source in context.services.literature.items()
    )


def _log_error(context: _Context, stage: Stage, reason: str) -> None:
    context.log.append(
        NewEvent(
            actor=SYSTEM_ACTOR,
            type=EventType.ERROR,
            status=EventStatus.ERROR,
            status_reason=reason,
            run_id=context.run_id,
            stage=stage,
            data={"trace": None},
        )
    )


IDEA_NOT_FEASIBLE = "idea_not_feasible"
NOT_FEASIBLE = "not_feasible"
NARROWER_DATA = "narrower_data"
SEARCH_FAILED = "literature_search_failed"


def _check_hypothesis(context: _Context, files: str) -> Feasibility:
    """Check that a person's hypothesis can be tested here, before any search.

    If not, `guided` mode asks the person, and `auto` mode stops. If the data
    supports only a narrower claim, `guided` mode asks too, and `auto` mode
    goes on; the limit is stated in `literature.md` and to the methodologist.

    Raises:
        IdeaNotFeasibleError: It cannot be tested here, in `auto` mode.
        RunPausedError: It cannot, or only a narrower claim can be tested, and
            the person has not approved this version.
    """
    project, services = context.project, context.services
    packages = services.locked_packages(services.image_digest)
    limits = planned_execution(context.config, services.image_digest).limits
    described = (project / DATA_FILE).is_file()
    asked = f"{files}\n\n{tools_text(packages, _limits_text(limits))}"
    if not described:
        asked += f"\n\nThere is no {DATA_FILE}, so the data is not described."
    answer = _ask(
        context,
        "literature",
        "idea_critic",
        asked,
        HypothesisCheck,
        prompt_name="hypothesis_critic",
    )
    found = feasibility_of(answer, packages, data_described=described)
    auto = context.config.oversight.mode is OversightMode.AUTO
    limit = limit_text(found)
    if found.feasible:
        if limit and not auto:
            text = f"{limit}\n\nWhy: {found.data_reason}"
            _pass_idea_finding(context, HYPOTHESIS_FILE, NARROWER_DATA, text)
        return found
    text = f"The hypothesis in {HYPOTHESIS_FILE} cannot be tested here: {found.reason}"
    if limit:
        text += f" {limit}"
    if auto:
        _log_error(context, Stage.LITERATURE, IDEA_NOT_FEASIBLE)
        raise IdeaNotFeasibleError(
            f"{text} No search was made. Change the hypothesis or the project, or run in guided "
            "mode to decide yourself"
        )
    _pass_idea_finding(context, HYPOTHESIS_FILE, NOT_FEASIBLE, text)
    return found


def _read_works(
    context: _Context,
    staging: _Staging,
    groups: Sequence[Sequence[tuple[str, WorkMetadata]]],
    sources: Mapping[str, _RunSource],
) -> tuple[list[ReadWork | NotRead | None], dict[str, WorkMetadata], list[tuple[Concern, ...]]]:
    """Fetch every work found and put its text into the staging area.

    A text already stored stays as it is, since checked claims quote it.

    Returns:
        For each group, the work read, why it was not read, or None when it
        turned out to be a work read already; the metadata of those read; and
        for each group its concerns.
    """
    entries: list[ReadWork | NotRead | None] = []
    concerns: list[tuple[Concern, ...]] = []
    (staging.root / SOURCES_DIRECTORY).mkdir(parents=True, exist_ok=True)
    ids: set[str] = set()
    metadata: dict[str, WorkMetadata] = {}
    for group in groups:
        fetched = fetch_work(group, sources)
        concerns.append(fetched.concerns)
        if fetched.source is None or fetched.route is None:
            entries.append(fetched.not_read)
            continue
        work = fetched.source.metadata
        if work.identifier in ids:
            entries.append(None)
            continue
        try:
            stored = read_source(context.project, work.identifier)
        except SourceStoreError:
            stored = None
        if stored is not None and stored.text is not None:
            record, text = stored.record, stored.text
        else:
            record, new = record_for(
                work.identifier, fetched.source, route=fetched.route, retrieved_at=_timestamp()
            )
            if new is None:
                # Its licence does not let utux store the text, so nothing can cite it.
                entries.append(NotRead.NO_ABSTRACT)
                continue
            text = new
            write_source(staging.root, record, text)
        assert record.stored_text is not None
        ids.add(work.identifier)
        name = f"W{len(ids)}"
        passages = split_passages(text, record.stored_text)
        entries.append(ReadWork(name, work.identifier, work.title, work.year, passages))
        metadata[name] = work
    return entries, metadata, concerns


def _found_work(
    group: Sequence[tuple[str, WorkMetadata]],
    source_id: str | None,
    judgement: Judgement | None,
    not_read: NotRead | None,
    concerns: tuple[Concern, ...],
    may_be_close: bool | None = None,
) -> FoundWork:
    first = group[0][1]
    return FoundWork(
        identifiers=tuple(work.identifier for _, work in group),
        title=first.title,
        year=first.year,
        source_id=source_id,
        not_read_reason=not_read,
        judgement=judgement,
        may_be_close=may_be_close,
        concerns=concerns,
    )


def _judge_works(
    context: _Context, idea: str, works: Sequence[ReadWork], unread: Mapping[str, str]
) -> tuple[dict[str, Judgement], frozenset[str]]:
    """Ask the literature reviewer what each work read shares with the idea.

    Args:
        context: The run.
        idea: The idea and the person's files.
        works: The works read.
        unread: The titles of the works not read, by a name such as `U1`.
            They go with the first batch.

    Returns:
        The judgements by the work's name, and the names of the works not
        read that may be close by title.
    """
    judged: dict[str, Judgement] = {}
    marked: set[str] = set()
    for first in range(0, len(works) or min(1, len(unread)), BATCH):
        batch = works[first : first + BATCH]
        titles = unread if first == 0 else {}
        parts = [idea]
        if batch:
            parts += ["The works:", *(work_text(w) for w in batch)]
        if titles:
            listed = "\n".join(f"{name}: {title}" for name, title in titles.items())
            parts += ["Works found but not read, by title only:", listed]
        answer = _ask(
            context,
            "literature",
            "literature_reviewer",
            "\n\n".join(parts),
            Judgements,
            check=partial(check_judgements, works=batch, titles=tuple(titles)),
            prompt_name="literature_judge",
        )
        judged |= {w.id: judgement_of(w, batch) for w in answer.works}
        marked.update(answer.titles)
    return judged, frozenset(marked)


def _record_provenance(
    context: _Context, staging: _Staging, works: Sequence[ReadWork], found_from: tuple[str, ...]
) -> None:
    """Record in every source read the versions it was found from (ADR-0026).

    A source stored because a person's bibliography cites it does not rest
    on a search, and stays as it is.
    """
    for work in works:
        try:
            stored = read_source(staging.root, work.source_id)
        except SourceStoreError:
            stored = read_source(context.project, work.source_id)
            if not stored.record.found_from:
                continue
        record = stored.record.model_copy(update={"found_from": found_from})
        write_source(staging.root, record, stored.text)


def _literature(
    context: _Context, state: RunState, staging: _Staging
) -> tuple[StageRecord, RunState]:
    """Stage 2: search for the idea, judge the works found and write the review (M3-08)."""
    project = context.project
    idea_path = _current_idea(project)
    if idea_path is None:
        raise RunRefusedError(NO_IDEA)
    idea = current_artifact(project, idea_path)
    assert idea is not None
    inputs = {p: hash_file(project / p) for p in _idea_files(project)}
    files = "The person's files and the idea:\n\n" + _texts(project, _idea_files(project))
    feasibility = None
    if idea_path == HYPOTHESIS_FILE:
        feasibility = _check_hypothesis(context, files)
        asked = f"{files}\n\nThe idea is the hypothesis in {HYPOTHESIS_FILE}."
    else:
        asked = f"{files}\n\nThe idea is the chosen idea of {IDEA_FILE}, not its other candidates."

    sources = {name: _RunSource(context, s) for name, s in context.services.literature.items()}
    searches: tuple[SearchRun, ...] = ()
    works: list[FoundWork] = []
    read: list[ReadWork] = []
    metadata: dict[str, WorkMetadata] = {}
    judged: dict[str, Judgement] = {}
    if _may_search(context):
        queries = _ask(
            context, "literature", "query_writer", asked, Queries, check=check_queries
        ).queries
        found = run_searches(queries, sources, wait=context.services.wait)
        searches = found.searches
        if all(s.outcome == "failed" for s in searches):
            _log_error(context, Stage.LITERATURE, SEARCH_FAILED)
            reasons = ", ".join(sorted({f"{s.source}: {s.reason}" for s in searches}))
            raise LiteratureSearchError(
                f"every search failed ({reasons}), so nothing can be said about the idea; run "
                "utux run again to search again"
            )
        entries, metadata, concerns = _read_works(context, staging, found.works, sources)
        read = [e for e in entries if isinstance(e, ReadWork)]
        unread: dict[str, str] = {}
        names: dict[int, str] = {}
        for index, (group, entry) in enumerate(zip(found.works, entries, strict=True)):
            title = group[0][1].title
            if isinstance(entry, NotRead) and entry not in LEFT_OUT and title is not None:
                names[index] = f"U{len(names) + 1}"
                year = group[0][1].year
                unread[names[index]] = " ".join(title.split()) + (f" ({year})" if year else "")
        judged, marked = _judge_works(context, asked, read, unread)
        for index, (group, entry) in enumerate(zip(found.works, entries, strict=True)):
            if isinstance(entry, ReadWork):
                works.append(
                    _found_work(group, entry.source_id, judged[entry.name], None, concerns[index])
                )
            elif entry is not None:
                close = names[index] in marked if index in names else None
                works.append(_found_work(group, None, None, entry, concerns[index], close))
    verdict, score = assess(searches, works)
    search = LiteratureSearch(
        schema_version=LiteratureSearch.SCHEMA_VERSION,
        idea_path=idea_path,
        idea_artifact=idea.artifact_id,
        feasibility=feasibility,
        searches=searches,
        works=tuple(works),
        score=score,
        verdict=verdict,
    )
    atomic_write_text(staging.path(SEARCH_FILE), search.to_json())
    search_id = _record_artifact(
        project,
        staging,
        "search",
        SEARCH_FILE,
        Stage.LITERATURE,
        "agent:literature_reviewer",
        (idea.artifact_id,),
    )
    built_from = (idea.artifact_id, search_id)
    _record_provenance(context, staging, read, built_from)

    def check(references: Sequence[Reference]) -> BibliographyCheck:
        checked = check_bibliography(references, sources)
        record_bibliography_check(context.log, checked, run_id=context.run_id)
        return checked

    offered: tuple[Citable, ...] = citable(candidates(read, judged), metadata, check)
    usable = [w.work for w in offered if w.exists]
    review = None
    if usable:
        review = _ask(
            context,
            "literature",
            "literature_reviewer",
            f"{asked}\n\nThe works:\n\n" + "\n\n".join(work_text(w) for w in usable),
            Review,
            check=partial(check_review, works=usable),
            prompt_name="literature_review",
        )
    atomic_write_text(staging.path(LITERATURE_FILE), render_literature(search, offered, review))
    atomic_write_text(
        staging.path(REFERENCES_FILE),
        render_bibliography(in_bibliography(search, offered, review)),
    )
    artifacts = [
        search_id,
        *(
            _record_artifact(
                project,
                staging,
                name,
                path,
                Stage.LITERATURE,
                "agent:literature_reviewer",
                built_from,
            )
            for name, path in (("literature", LITERATURE_FILE), ("references", REFERENCES_FILE))
        ),
    ]
    return {
        "inputs": inputs,
        "outputs": {
            path: hash_file(staging.path(path))
            for path in (SEARCH_FILE, LITERATURE_FILE, REFERENCES_FILE)
        },
        "artifacts": artifacts,
    }, {}


NO_IDEA = (
    f"the literature review needs an idea, and there is none: write {HYPOTHESIS_FILE}, supply "
    f"{IDEA_FILE}, or start at the ideation"
)


def _novelty(context: _Context) -> Callable[[RunState], RunState]:
    """Decide where the run goes with what the search showed (maintainer, 2026-12-29).

    A generated idea that is not novel, with a close match on the same data,
    goes back to stage 1. With other or unstated data, and for a person's
    idea with any close match, `guided` mode asks the person, and `auto`
    mode goes on: `literature.md` and `utux status` say what was found.
    """

    def run_novelty(state: RunState) -> RunState:
        # A run that started after stage 2 has nothing to decide here.
        if "literature" not in state.get("stages", {}):
            return {"novelty_route": "methodology"}
        search = load_literature_search(context.project / SEARCH_FILE)
        if search.verdict not in CLOSE_MATCHES:
            return {"novelty_route": "methodology"}
        idea = current_artifact(context.project, search.idea_path)
        assert idea is not None
        generated = search.idea_path == IDEA_FILE and not idea.created_by.startswith("human:")
        finding = search.verdict.value
        if generated and search.verdict is Novelty.CLOSE_SAME_DATA:
            close = [work for work, judged in nearest(search) if judged.close]
            evidence = "; ".join(f"{work.title} ({work.source_id})" for work in close)
            _route_back(context, Stage.LITERATURE, Stage.IDEATION, finding, evidence)
            return {
                "stages": {},
                "novelty_route": "ideation",
                "route_to": "ideation",
                "finding": finding,
            }
        if context.config.oversight.mode is OversightMode.GUIDED:
            _pass_idea_finding(context, search.idea_path, finding, match_reason(search))
        return {"novelty_route": "methodology"}

    return run_novelty


def _implementation(
    context: _Context, state: RunState, staging: _Staging
) -> tuple[StageRecord, RunState]:
    project = context.project
    inputs = {"method.md": hash_file(project / "method.md")}
    method = (project / "method.md").read_text(encoding="utf-8")
    asked = _with_finding(context, state, "implementation", "The method:\n\n" + method)
    code = _ask(context, "implementation", "implementer", asked, CodeOutput)
    atomic_write_text(staging.path("code/main.py"), code.code)
    artifact = _record_artifact(
        project,
        staging,
        "code",
        "code/main.py",
        Stage.IMPLEMENTATION,
        "agent:implementer",
        _current_id(project, "method.md"),
    )
    return {
        "inputs": inputs,
        "outputs": {"code/main.py": hash_file(staging.path("code/main.py"))},
        "artifacts": [artifact],
    }, {}


def _next_run_id(project: Path) -> str:
    taken = [
        int(path.name[1:])
        for path in (project / "runs").glob("r*")
        if path.is_dir() and path.name[1:].isdigit()
    ]
    return f"r{max(taken, default=0) + 1:03d}"


def _hardware() -> Hardware:
    try:
        memory = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") // (1024 * 1024)
    except (ValueError, OSError):
        memory = 1
    return Hardware(
        cpu=platform.machine() or "unknown",
        cpu_count=os.cpu_count() or 1,
        memory_mb=max(memory, 1),
        gpu=None,
        cuda_version=None,
        driver_version=None,
    )


def planned_execution(
    config: ProjectConfig, image_digest: str, defaults: ResourceLimits = DEFAULT_LIMITS
) -> PlannedExecution:
    """The execution the experiment runs: what its approval covers.

    The experiment builds its step from this record, and the experiment-plan
    gate compares it with the record its request approved. Every limit is
    the one that applies: the value of `utux.yaml`, else the executor's
    default, and no GPU when neither sets one (findings of M1-16). So an
    approval names what will actually apply.
    """
    resources = config.resources
    return PlannedExecution(
        image_digest=image_digest,
        command=("python", "code/main.py"),
        read_only_paths=("code", "inputs"),
        limits=ExecutionLimits(
            cpus=resources.cpus or defaults.cpus,
            memory_mb=resources.memory_mb or defaults.memory_mb,
            gpus=resources.gpus if resources.gpus is not None else (defaults.gpus or 0),
            disk_mb=resources.disk_mb or defaults.disk_mb,
            max_processes=resources.max_processes or defaults.max_processes,
            output_mb=resources.output_mb or defaults.output_mb,
            timeout_seconds=float(resources.wall_clock_seconds or _DEFAULT_TIMEOUT_SECONDS),
        ),
    )


def _experiment(
    context: _Context, state: RunState, staging: _Staging
) -> tuple[StageRecord, RunState]:
    project = context.project
    services = context.services
    inputs = {"code/main.py": hash_file(project / "code/main.py")}
    run = _next_run_id(project)
    planned = planned_execution(context.config, services.image_digest)
    limits = planned.limits
    step = ExecutionStep(
        run_id=run,
        command=planned.command,
        image_digest=planned.image_digest,
        read_only_paths=planned.read_only_paths,
        # The container writes into the staging area; the outputs are moved
        # to runs/<run>/outputs when the node completes.
        output_directory=f"{staging.relative}/runs/{run}/outputs",
        limits=ResourceLimits(
            cpus=limits.cpus,
            memory_mb=limits.memory_mb,
            gpus=limits.gpus,
            disk_mb=limits.disk_mb,
            max_processes=limits.max_processes,
            output_mb=limits.output_mb,
        ),
        timeout_seconds=limits.timeout_seconds,
        # The code writes its metrics.json here (the implementer's prompt says so).
        environment={"UTUX_OUTPUT_DIR": f"{staging.relative}/runs/{run}/outputs"},
    )
    code_hash = inputs["code/main.py"]
    # Read before the step, so they are of the files that it is given.
    data = input_dataset(project)
    try:
        if services.image_directory is not None:
            require_recorded_image(services.image_directory, step.image_digest)
        result = services.executor.run(step)
    except ExecutorUnavailableError:
        _log_execution(context, run, step.image_digest, code_hash, None, EXECUTOR_UNAVAILABLE)
        raise
    except ImageMismatchError:
        _log_execution(context, run, step.image_digest, code_hash, None, IMAGE_MISMATCH)
        raise
    except ExecutorError:
        # Any other refusal or failure of the executor: a step it cannot run
        # as asked, or a container that would not start.
        _log_execution(context, run, step.image_digest, code_hash, None, EXECUTOR_ERROR)
        raise
    metrics_file = staging.path(f"runs/{run}/outputs/{METRICS_FILE}")
    _log_execution(
        context,
        run,
        step.image_digest,
        code_hash,
        result,
        None,
        hash_file(metrics_file) if metrics_file.is_file() else None,
    )
    final = step.model_copy(update={"output_directory": f"runs/{run}/outputs"})
    commit, dirty = head_commit(project)
    packages = services.locked_packages(services.image_digest)
    seeds = reported_seeds(metrics_file.parent)
    manifest = RunManifest(
        schema_version=RunManifest.SCHEMA_VERSION,
        run_id=run,
        command=step.command,
        parameters={},
        config_files=(),
        git=GitState(commit=commit, dirty=dirty),
        container=Container(
            image_digest=services.image_digest,
            locked_packages=packages,
            rootless=services.rootless,
        ),
        datasets=(*([data] if data else []), *bundled_datasets(project, packages)),
        seeds=seeds,
        seeds_in_code=() if seeds else seeds_in_code(project),
        hardware=_hardware(),
        models=(),
        external_services=(),
        outputs=manifest_outputs(final, result),
        started_at=result.started_at,
        ended_at=result.ended_at,
        exit_status=result.exit_status,
        stopped_by=result.stopped_by,
    )
    recording = record_run(project, final, result, manifest, root=staging.root)
    manifest_path = f"runs/{run}/manifest.json"
    outputs = {manifest_path: hash_file(staging.path(manifest_path))}
    outputs |= {ref.path: ref.hash for ref in manifest.outputs}
    artifacts: list[str] = []
    metrics = f"{final.output_directory}/{METRICS_FILE}"
    if metrics in outputs:
        artifacts.append(
            _record_artifact(
                project,
                staging,
                "metrics",
                metrics,
                Stage.EXPERIMENT,
                SYSTEM_ACTOR,
                _current_id(project, "code/main.py"),
            )
        )
    record: StageRecord = {"inputs": inputs, "outputs": outputs, "artifacts": artifacts}
    return record, {"experiment_run": run, "results": [r.id for r in recording.records]}


EXECUTOR_UNAVAILABLE = "executor_unavailable"
IMAGE_MISMATCH = "image_mismatch"
EXECUTOR_ERROR = "executor_error"
NONZERO_EXIT = "nonzero_exit"


def _milliseconds(started: str, ended: str) -> int:
    def moment(text: str) -> datetime:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))

    return max(0, round((moment(ended) - moment(started)).total_seconds() * 1000))


def _log_execution(
    context: _Context,
    run: str,
    image_digest: str,
    code_hash: str,
    result: RunResult | None,
    refused: str | None,
    metrics_hash: str | None = None,
) -> None:
    """Append the `code_execution` event of an execution run (M1-15b).

    `result` is None for a run that could not start; `refused` is then its
    reason. Otherwise the status is `ok` for exit status 0 with no limit,
    and `error` with `limit_<kind>` or `nonzero_exit`.
    """
    if result is None:
        status, reason = EventStatus.ERROR, refused
    elif result.stopped_by is not None:
        status, reason = EventStatus.ERROR, f"limit_{result.stopped_by.value}"
    elif result.exit_status != 0:
        status, reason = EventStatus.ERROR, NONZERO_EXIT
    else:
        status, reason = EventStatus.OK, None
    context.log.append(
        NewEvent(
            actor=SYSTEM_ACTOR,
            type=EventType.CODE_EXECUTION,
            status=status,
            status_reason=reason,
            run_id=context.run_id,
            stage=Stage.EXPERIMENT,
            input_hash=code_hash,
            output_hash=metrics_hash,
            duration_ms=(
                None if result is None else _milliseconds(result.started_at, result.ended_at)
            ),
            data={
                "execution_run_id": run,
                "image_digest": image_digest,
                "exit_status": None if result is None else result.exit_status,
                "stopped_by": (
                    None if result is None or result.stopped_by is None else result.stopped_by.value
                ),
            },
        )
    )


def _read_records(project: Path, ids: list[str]) -> list[ResultRecord]:
    text = (project / RESULTS_FILE).read_text(encoding="utf-8")
    records = [ResultRecord.from_json(line) for line in text.split("\n") if line]
    wanted = set(ids)
    return [record for record in records if record.id in wanted]


def _analysis(
    context: _Context, state: RunState, staging: _Staging
) -> tuple[StageRecord, RunState]:
    project = context.project
    run = state.get("experiment_run", "")
    manifest = f"runs/{run}/manifest.json"
    inputs = {manifest: hash_file(project / manifest)}
    records = _read_records(project, state.get("results", []))
    asked = (
        f"The result records of run {run}:\n\n{_listing(records)}"
        if records
        else f"Run {run} has no result records."
    )
    asked += "\n\n" + _texts(project, [*_asked_files(project), "method.md", "code/main.py"])
    ids = {r.id for r in records}

    def check(answer: AnalysisOutput) -> None:
        check_done(answer.done, records)
        check_analysis_text(answer.text, ids)
        check_relations(answer.answer, ids)
        for departure in answer.departures:
            check_analysis_text(departure, set())

    output = _ask(
        context,
        "analysis",
        "analyst",
        asked,
        AnalysisOutput,
        check=check,
    )
    text = render_results(output, records)
    # Checked again as written: no number in results.md without its record.
    check_results(text, records)
    atomic_write_text(staging.path("results.md"), text)
    metrics = f"runs/{run}/outputs/{METRICS_FILE}"
    artifact = _record_artifact(
        project,
        staging,
        "results",
        "results.md",
        Stage.EXPERIMENT,
        "agent:analyst",
        _current_id(project, metrics),
    )
    return {
        "inputs": inputs,
        "outputs": {"results.md": hash_file(staging.path("results.md"))},
        "artifacts": [artifact],
    }, {}


def _listing(records: Sequence[ResultRecord]) -> str:
    return "\n".join(
        f"- {r.id}: {r.metric} on {r.dataset}"
        + (f", split {r.split}" if r.split else "")
        + (f", model {r.model}" if r.model else "")
        + f": {r.value!r} {r.unit}"
        for r in records
    )


def _asked_files(project: Path) -> list[str]:
    """The files that hold what the project asks, as the person or stage 1 wrote it."""
    found = [f for f in (QUESTION_FILE, HYPOTHESIS_FILE) if (project / f).is_file()]
    if not found and (project / IDEA_FILE).is_file():
        found = [IDEA_FILE]
    return found


# The ledger step (M3-10)


def _ledger_files(project: Path) -> list[str]:
    paths = (RESULTS_TEXT, LITERATURE_FILE, REFERENCES_FILE, SEARCH_FILE)
    return [p for p in paths if (project / p).is_file()]


def _current_records(project: Path) -> list[ResultRecord]:
    """The records of the execution that `results.md` was built from."""
    run = execution_of_results(project)
    if run is None or not (project / RESULTS_FILE).is_file():
        return []
    return [r for r in read_records(project) if r.run_id == run]


class _ClaimCaller:
    """The run's caller as the verification steps use it: calls of the writing stage.

    The support check ends quietly when a call is refused; the refusal is
    kept, so that the run can pause for the budget.
    """

    def __init__(self, context: _Context) -> None:
        self._context = context
        self.refused: ModelCallRefusedError | None = None

    def call(
        self,
        request: ModelRequest,
        *,
        actor: str,
        prompt_version: str | None,
        run_id: str | None = None,
        retry_reason: str | None = None,
    ) -> ModelResponse:
        try:
            return self._context.caller.call(
                request,
                actor=actor,
                prompt_version=prompt_version,
                stage=Stage.WRITING,
                run_id=self._context.run_id,
                retry_reason=retry_reason,
            )
        except ModelCallRefusedError as error:
            self.refused = error
            raise


def _relations(
    context: _Context, records: Sequence[ResultRecord]
) -> tuple[list[Related], list[Refused]]:
    """The relations the analyst proposes, as code decides them, each sentence once."""
    if len(records) < 2:
        return [], []
    ids = {r.id for r in records}
    output = _ask(
        context,
        LEDGER_NODE,
        "analyst",
        f"The result records of run {records[0].run_id}:\n\n{_listing(records)}\n\n"
        + _texts(context.project, _asked_files(context.project)),
        RelationsOutput,
        check=lambda answer: check_relations(answer.relations, ids),
        prompt_name="analyst_relations",
    )
    shown = shown_values(records)
    decided = [relate(p, records, shown) for p in output.relations]
    related = {r.sentence: r for r in decided if isinstance(r, Related)}
    refused = {r.records: r for r in decided if isinstance(r, Refused)}
    return list(related.values()), list(refused.values())


def _show_check_estimate(context: _Context, units: Sequence[TextUnit]) -> None:
    """Log and show what the support check of the literature statements is expected to cost."""
    routing = resolve_routing(context.config)
    claims = sum(len({key for key, _, _ in citation_keys(u.text)}) for u in units)
    found = estimate_cost(context.project, routing, units=len(units), claims=claims)
    context.log.append(
        NewEvent(
            actor=SYSTEM_ACTOR,
            type=EventType.COST_ESTIMATE,
            status=EventStatus.OK,
            run_id=context.run_id,
            stage=Stage.WRITING,
            data={
                "command": "run",
                "calls": found.calls,
                "estimated_cost_usd": None if found.usd is None else float(found.usd),
                "upper_calls": found.upper_calls,
                "upper_cost_usd": None if found.upper_usd is None else float(found.upper_usd),
                "remaining_usd": float(found.remaining_usd),
                "unknown_models": " ".join(found.unknown_models) or None,
            },
        )
    )
    if context.services.estimate_shown is not None:
        context.services.estimate_shown(
            StageEstimate(
                stage=Stage.WRITING,
                role="support check",
                model=", ".join(sorted(found.per_model)),
                calls=found.calls,
                upper_calls=found.upper_calls,
                usd=found.usd,
                upper_usd=found.upper_usd,
                unknown_models=found.unknown_models,
                remaining_usd=found.remaining_usd,
            )
        )


def _ledger(context: _Context, state: RunState, staging: _Staging) -> tuple[StageRecord, RunState]:
    """Enter the project's claims in the ledger and check them, before any writing."""
    try:
        return _ledger_step(context, staging)
    except BudgetExhaustedError as error:
        _pause_for_budget(context, LEDGER_NODE, error)


def _ledger_step(context: _Context, staging: _Staging) -> tuple[StageRecord, RunState]:
    project, log = context.project, context.log
    checked_at = _timestamp()
    inputs = {path: hash_file(project / path) for path in _ledger_files(project)}
    # The results of code that was replaced back no claim (ADR-0026, M3-10).
    staleness.mark_replaced(project, "code/main.py")
    records = _current_records(project)
    limits = build_limits(project, records)
    caller = _ClaimCaller(context)
    enabled = context.config.verification.enabled
    every = read_records(project) if (project / RESULTS_FILE).is_file() else []
    results = (project / RESULTS_TEXT).read_text(encoding="utf-8")
    numeric = check_numbers(
        results, RESULTS_TEXT, every, stated_relations(results, every), scope=records
    )
    wrong = [f for f in numeric.findings if f.code == "value_mismatch"]

    def report(
        run: VerificationRun | None = None,
        bibliography: Bibliography | None = None,
        checks: tuple[NumericCheck, ...] = (numeric,),
    ) -> None:
        ledger = read_ledger(project)
        result = VerifyResult(
            document=" and ".join(p for p in (LITERATURE_FILE, RESULTS_TEXT) if p in inputs),
            run=run,
            numeric=checks,
            estimate=None,
            bibliography=bibliography or Bibliography(),
            counts=claim_counts(ledger),
            waiting=waiting_for_review(ledger),
            scans=(),
            disabled=not enabled,
            command="utux run",
            unchecked=unchecked(project),
            departures=departures_in(results),
        )
        text = render_report(project, result, checked_at=checked_at)
        atomic_write_text(project / REPORT_FILE, text)

    if wrong:
        check_result_claims(project, RESULTS_TEXT, results, numeric, every, log, checked_at)
        report()
        first = wrong[0]
        raise ClaimCheckError(
            f"{RESULTS_TEXT} says {first.found} for {first.record_id}, and its record has "
            f"{first.expected}. Nothing is written from it: correct {RESULTS_TEXT} and "
            "continue the run, or run the experiment stage again"
        )
    related, refused = _relations(context, records)
    conclusions = render_conclusions(related, refused, limits, records)
    # A comparison in results.md may rest on a relation of either file.
    relations = stated_relations(conclusions, every) | stated_relations(results, every)
    checker = ScopeChecker(project, context.config, caller, limits, relations.keys())
    numeric = check_numbers(results, RESULTS_TEXT, every, relations, scope=records)
    drawn = check_numbers(conclusions, CONCLUSIONS_FILE, every, relations, scope=records)
    checks = (numeric, drawn)
    own = check_result_claims(
        project,
        CONCLUSIONS_FILE,
        conclusions,
        drawn,
        every,
        log,
        checked_at,
        checker.of_record,
    )
    # After the conclusions: a sentence that stands in both is one claim.
    check_result_claims(
        project, RESULTS_TEXT, results, numeric, every, log, checked_at, checker.of_result
    )
    check_derived_claims(
        project,
        results_text=results,
        conclusions=conclusions,
        related=related,
        result_claims=own,
        checker=checker,
        log=log,
        checked_at=checked_at,
    )
    run, bibliography = _check_statements(context, caller)
    report(run, bibliography, checks)
    if context.services.claims_shown is not None:
        shown = [
            *unchecked_lines(unchecked(project), disabled=not enabled),
            *claims_text(read_ledger(project), past_reviews(project)),
        ]
        context.services.claims_shown(shown)
    atomic_write_text(staging.path(LIMITS_FILE), limits.to_json())
    atomic_write_text(staging.path(CONCLUSIONS_FILE), conclusions)
    built_from = tuple(i for path in inputs for i in _current_id(project, path))
    artifacts = [
        _record_artifact(project, staging, name, path, Stage.WRITING, SYSTEM_ACTOR, built_from)
        for name, path in (("limits", LIMITS_FILE), ("conclusions", CONCLUSIONS_FILE))
    ]
    outputs = {p: hash_file(staging.path(p)) for p in (LIMITS_FILE, CONCLUSIONS_FILE)}
    record: StageRecord = {"inputs": inputs, "outputs": outputs, "artifacts": artifacts}
    return record, {}


# The manuscript (M3-12)


def _manuscript_files(project: Path) -> list[str]:
    paths = (
        *_ledger_files(project),
        CLAIM_LEDGER_FILE,
        LIMITS_FILE,
        CONCLUSIONS_FILE,
        "method.md",
        "code/main.py",
    )
    return [p for p in paths if (project / p).is_file()]


@dataclass(frozen=True)
class _WritingParts:
    """What a manuscript is built from, read from the project's files."""

    ledger: dict[str, ClaimLedgerEntry]
    records: list[ResultRecord]
    works: dict[str, CitedWork]
    failed: frozenset[str]
    given: Given


def _references_in_run(context: _Context) -> dict[str, bool]:
    """Each reference that this run's ledger step looked up, and whether it was found.

    The events are read, so that the references are not fetched a second time
    and a resumed run sees what the ledger step saw.
    """
    found: dict[str, bool] = {}
    inside = False
    for event in context.log:
        node = event.data.get("node")
        if event.type is EventType.STAGE_START:
            inside = node == LEDGER_NODE and event.run_id == context.run_id
            if inside:
                found = {}
        elif event.type is EventType.STAGE_END:
            inside = False
        elif inside and event.data.get("check") == CHECK_NAME:
            found[str(event.data["reference"])] = event.data.get("outcome") == "exists"
    return found


def _is_stored(project: Path, source_id: str) -> bool:
    try:
        read_source(project, source_id)
    except SourceStoreError:
        return False
    return True


def _writing_parts(context: _Context) -> _WritingParts:
    project = context.project
    ledger = read_ledger(project)
    records = _current_records(project)
    limits = load_claim_limits(project / LIMITS_FILE)
    references = project / REFERENCES_FILE
    entries = (
        parse_bibtex(references.read_text(encoding="utf-8"), REFERENCES_FILE)
        if references.is_file()
        else ()
    )
    citations = {e.key: e.identifier or f"bibtex:{e.key}" for e in entries}
    stored = frozenset(s for s in citations.values() if _is_stored(project, s))
    failed = failed_references(citations, _references_in_run(context), stored)
    works = cited_works(entries, citations, failed)
    claims = usable_claims(
        tuple(ledger.values()),
        records,
        limits,
        works,
        verification_disabled=not context.config.verification.enabled,
    )
    run = execution_of_results(project)
    figures = () if run is None else figures_of(project, run)
    return _WritingParts(ledger, records, works, failed, Given(claims, limits, figures))


def _title(project: Path, records: Sequence[ResultRecord]) -> str:
    """The title, by `choose_title`, from the person's question or the chosen idea."""
    question = project / QUESTION_FILE
    said = None
    if question.is_file():
        lines = question.read_text(encoding="utf-8").splitlines()
        said = " ".join(line for line in lines if not line.startswith("#"))
    idea = None
    if _current_idea(project) == IDEA_FILE:
        found = _CHOSEN_IDEA.search((project / IDEA_FILE).read_text(encoding="utf-8"))
        idea = None if found is None else found.group(1)
    return choose_title(said, idea, records)


def _draft(context: _Context, parts: _WritingParts) -> ManuscriptDraft:
    """The order the writer proposes; an id it was not given is asked about once."""
    if not parts.given.claims:
        return ManuscriptDraft()
    rejected = False

    def check(draft: ManuscriptDraft) -> None:
        nonlocal rejected
        unknown = unknown_ids(draft, parts.given)
        if unknown and not rejected:
            rejected = True
            raise AnswerRejectedError(
                "unknown_id", f"these ids were not given to you: {', '.join(unknown)}"
            )

    return _ask(
        context,
        MANUSCRIPT_NODE,
        "writer",
        writer_request(
            parts.given,
            tuple(parts.works.values()),
            linking=context.config.verification.enabled,
        ),
        ManuscriptDraft,
        check=check,
    )


def _linking(context: _Context, records: Sequence[ResultRecord]) -> LinkingCheck:
    """Decides a linking text: the fixed filter, then S1."""
    caller, names = _ClaimCaller(context), linking_names(records)

    def decide(text: str) -> tuple[Refusal, str] | None:
        model = resolve_routing(context.config).models["verifier_s1"]
        limit = _output_limit(context, model)
        return linking_refusal(text, names, caller, model=model, max_output_tokens=limit)

    return decide


def _manuscript(
    context: _Context, state: RunState, staging: _Staging
) -> tuple[StageRecord, RunState]:
    """Write the manuscript from checked parts, and keep it only if the finished text passes."""
    try:
        return _manuscript_step(context, staging)
    except BudgetExhaustedError as error:
        _pause_for_budget(context, MANUSCRIPT_NODE, error)


def _manuscript_step(context: _Context, staging: _Staging) -> tuple[StageRecord, RunState]:
    project = context.project
    inputs = {path: hash_file(project / path) for path in _manuscript_files(project)}
    parts = _writing_parts(context)
    run = execution_of_results(project)
    if run is None:
        raise MethodsError(
            f"no execution is recorded for {RESULTS_TEXT}, so Methods cannot be written; run the "
            "experiment stage"
        )
    disabled = not context.config.verification.enabled
    left = [u for u in unchecked(project) if u.reason != Reason.VERIFICATION_DISABLED.value]
    found = assemble(
        _draft(context, parts),
        title=_title(project, parts.records),
        ledger=tuple(parts.ledger.values()),
        records=parts.records,
        limits=parts.given.limits,
        works=parts.works,
        figures=parts.given.figures,
        linking=_linking(context, parts.records),
        unchecked=len(left),
        methods=methods_section(project, run, parts.records),
        verification_disabled=disabled,
    )
    rendered = MarkdownWriter(_TO_PROJECT).render(
        found.claims, found.sections, found.figures, found.works
    )
    text = rendered.files[0].text
    checked = check_finished(
        text,
        found,
        ledger=read_ledger(project),
        records=_current_records(project),
        failed_sources=parts.failed,
        to_project=_TO_PROJECT,
    )
    report = (project / REPORT_FILE).read_text(encoding="utf-8")
    atomic_write_text(
        project / REPORT_FILE, with_manuscript(report, MANUSCRIPT_FILE, found, checked)
    )
    if checked.problems:
        raise ManuscriptCheckError(
            f"the finished manuscript failed a check and was not written: {checked.problems[0]} "
            f"({len(checked.problems)} in all; see {REPORT_FILE})"
        )
    atomic_write_text(staging.path(MANUSCRIPT_FILE), text)
    built_from = tuple(i for path in inputs for i in _current_id(project, path))
    artifact = _record_artifact(
        project, staging, "manuscript", MANUSCRIPT_FILE, Stage.WRITING, SYSTEM_ACTOR, built_from
    )
    record: StageRecord = {
        "inputs": inputs,
        "outputs": {MANUSCRIPT_FILE: hash_file(staging.path(MANUSCRIPT_FILE))},
        "artifacts": [artifact],
    }
    return record, {"route_to": END_ROUTE}


_TO_PROJECT = "../"
"""From the manuscript's directory to the project's."""


def _check_statements(
    context: _Context, caller: _ClaimCaller
) -> tuple[VerificationRun | None, Bibliography | None]:
    """Check the cited statements of `literature.md` and `results.md` against their works."""
    project = context.project
    units = [
        unit
        for path in (LITERATURE_FILE, RESULTS_TEXT)
        if (project / path).is_file()
        for unit in text_units(
            (project / path).read_text(encoding="utf-8"), path, cited_only=True
        ).units
    ]
    if not units:
        drop_statements(project, (LITERATURE_FILE, RESULTS_TEXT))
        return None, None
    enabled = context.config.verification.enabled
    if enabled:
        _show_check_estimate(context, units)
    references = project / REFERENCES_FILE
    entries = (
        parse_bibtex(references.read_text(encoding="utf-8"), REFERENCES_FILE)
        if references.is_file()
        else ()
    )
    bibliography = gather_sources(project, entries, context.services.literature, log=context.log)
    if not enabled:
        enter_unchecked(
            project,
            units,
            bibliography.citations,
            failed_references=bibliography.failed,
            retracted_sources=bibliography.retracted_sources,
            files=(LITERATURE_FILE, RESULTS_TEXT),
        )
        return None, bibliography
    run = verify_units(
        project,
        units,
        bibliography.citations,
        caller,
        failed_references=bibliography.failed,
        retracted_sources=bibliography.retracted_sources,
        whole=True,
    )
    if isinstance(caller.refused, BudgetExhaustedError):
        # The claims checked so far are in the ledger, and are not checked again.
        raise caller.refused
    return run, bibliography


_BODIES: dict[str, Callable[[_Context, RunState, _Staging], tuple[StageRecord, RunState]]] = {
    "ideation": _ideation,
    "literature": _literature,
    "methodology": _methodology,
    "implementation": _implementation,
    "experiment": _experiment,
    "analysis": _analysis,
    LEDGER_NODE: _ledger,
    MANUSCRIPT_NODE: _manuscript,
}


def _keep_unrecorded(context: _Context, stage: Stage, path: str, incoming: Path) -> None:
    """Copy a file no version records before a stage replaces it, and log it (M3-06)."""
    if Path(path).parent == Path(SOURCES_DIRECTORY):
        # A stored source has no sidecar, and utux wrote it: nothing is lost.
        return
    kept = keep_unrecorded(context.project, context.run_id, path, incoming)
    if kept is None:
        return
    context.log.append(
        NewEvent(
            actor=SYSTEM_ACTOR,
            type=EventType.FILE_KEPT,
            status=EventStatus.OK,
            run_id=context.run_id,
            stage=stage,
            data={
                "path": kept.path,
                "content_hash": kept.content_hash,
                "kept_path": kept.kept_path,
            },
        )
    )
    if context.services.file_kept_shown is not None:
        context.services.file_kept_shown(kept)


def _node(context: _Context, node: str) -> Callable[[RunState], RunState]:
    def run_node(state: RunState) -> RunState:
        if context.services.before_stage is not None:
            context.services.before_stage(node)
        if node in ("ideation", "literature"):
            _record_hypothesis(context.project, EDITED_BY)
        if node == "implementation":
            check_method((context.project / "method.md").read_text(encoding="utf-8"))
        if node in GATE_BEFORE:
            gate, path = GATE_BEFORE[node]
            # A run started after stage 1, with --from, may have no idea to approve.
            wanted = gate is not Gate.IDEA or _current_idea(context.project) == path
            if wanted and context.config.oversight.gate_enabled(gate):
                _pass_gate(context, gate, path)
        stage = STAGE_OF[node]
        for role, calls in _expected_calls(context, node):
            _log_estimate(context, node, role, calls)
        context.log.append(
            NewEvent(
                actor=SYSTEM_ACTOR,
                type=EventType.STAGE_START,
                status=EventStatus.OK,
                run_id=context.run_id,
                stage=stage,
                data={"node": node},
            )
        )
        staging = _Staging(context.project, node)
        # A node that runs again after a crash starts from an empty area.
        staging.clean()
        record, updates = _BODIES[node](context, state, staging)
        if context.services.inside_stage is not None:
            context.services.inside_stage(node, "staged")
        staging.move_into_project(partial(_keep_unrecorded, context, stage))
        if context.services.inside_stage is not None:
            context.services.inside_stage(node, "moved")
        context.log.append(
            NewEvent(
                actor=SYSTEM_ACTOR,
                type=EventType.STAGE_END,
                status=EventStatus.OK,
                run_id=context.run_id,
                stage=stage,
                data={"node": node},
                artifacts=tuple(record["artifacts"]),
            )
        )
        if context.commits:
            commit_stage(context.project, f"utux: {node} ({context.run_id})")
        if node == "literature" and context.services.novelty_shown is not None:
            search = load_literature_search(context.project / SEARCH_FILE)
            context.services.novelty_shown(novelty_text(search))
        stages = dict(state.get("stages", {}))
        stages[node] = record
        result: RunState = {"stages": stages}
        result.update(updates)
        return result

    return run_node


# The check after the analysis, and routing back (M1-12)

CHECK_NODE = "check"
"""The deterministic check after the analysis; not a stage, so it writes no
stage events and makes no commit."""

DEFAULT_RETRY_CAP = 2
"""The default of `workflow.retry_cap`: how many times a run may be routed
back to one stage before it pauses."""

END_ROUTE = "end"
ROUTES = (*NODES, END_ROUTE)

_ROUTE_FOR = {
    RUN_FAILED: "implementation",
    HARDCODED_METRIC: "implementation",
    METRIC_MISSING: "methodology",
    METHOD_DEPARTURE: "implementation",
}
_LOOKS_LIKE_METRIC_LINE = re.compile(r"^\s*[-*+]?\s*metric\b", flags=re.IGNORECASE)


def check_method(method: str) -> None:
    """Refuse a method that names no metric, or whose metric line is malformed.

    Raises:
        MethodFormatError: No line names a metric, or a line looks like a
            metric line but is not of the exact form.
    """
    for number, line in enumerate(method.splitlines(), start=1):
        if _LOOKS_LIKE_METRIC_LINE.match(line) and METRIC_LINE.fullmatch(line) is None:
            raise MethodFormatError(
                f"method.md, line {number}: {line!r} is not a metric line of the form "
                "'- metric: <name>'; correct method.md and run utux run again"
            )
    if not named_metrics(method):
        raise MethodFormatError(
            "method.md names no metric; add a line '- metric: <name>' for each metric "
            "the method's success criteria use, and run utux run again"
        )


def _finding(context: _Context, state: RunState) -> tuple[str, str]:
    """What the check after the analysis found, and the evidence for it."""
    project = context.project
    run = state.get("experiment_run", "")
    manifest = load_run_manifest(project / "runs" / run / "manifest.json")
    if manifest.stopped_by is not None:
        return RUN_FAILED, f"run {run} was stopped by its {manifest.stopped_by.value} limit"
    if manifest.exit_status != 0:
        return RUN_FAILED, f"run {run} ended with exit status {manifest.exit_status}"
    records = _read_records(project, state.get("results", []))
    code = (project / "code" / "main.py").read_text(encoding="utf-8")
    written = [
        f"{record.metric} ({record.id}) is {record.value!r}, and " + ", ".join(map(str, literals))
        for record in records
        if (literals := written_literals(code, record.value))
    ]
    if written:
        return HARDCODED_METRIC, "; ".join(written)
    method = (project / "method.md").read_text(encoding="utf-8")
    missing = sorted(named_metrics(method) - {record.metric for record in records})
    if missing:
        return METRIC_MISSING, (
            f"method.md names {', '.join(missing)}, and run {run} reported no such metric"
        )
    departures = departures_in((project / RESULTS_TEXT).read_text(encoding="utf-8"))
    if departures:
        return METHOD_DEPARTURE, "; ".join(departures)
    return NO_FINDING, ""


def _routes_so_far(context: _Context, to_stage: str) -> tuple[int, int]:
    """The route backs to a stage in this run, and the approved raises of its cap."""
    routes = 0
    refused: set[str] = set()
    for event in context.log:
        if event.type is not EventType.ROUTE_BACK or event.run_id != context.run_id:
            continue
        if event.data.get("to_stage") != to_stage:
            continue
        if event.status is EventStatus.OK:
            routes += 1
        else:
            refused.add(event.event_id)
    answered = _answered(context)
    raises = sum(
        1
        for approval_id, request in _requests_of_run(context)
        if request.kind is ApprovalKind.RETRY_LIMIT
        and request.refused_event_id in refused
        and answered.get(approval_id) == Decision.APPROVE.value
    )
    return routes, raises


def _route_back(
    context: _Context, from_stage: Stage, to_stage: Stage, finding: str, evidence: str
) -> None:
    """Record a route back to a stage, within its retry cap, or pause the run."""
    routes, raises = _routes_so_far(context, to_stage.value)
    attempt, cap = routes + 1, context.config.workflow.retry_cap + raises
    refused = attempt > cap
    event = context.log.append(
        NewEvent(
            actor=SYSTEM_ACTOR,
            type=EventType.ROUTE_BACK,
            status=EventStatus.REFUSED if refused else EventStatus.OK,
            status_reason=RETRY_LIMIT if refused else None,
            run_id=context.run_id,
            stage=from_stage,
            data={
                "from_stage": from_stage.value,
                "to_stage": to_stage.value,
                "finding": finding,
                "attempt": attempt,
                "cap": cap,
                "evidence": one_line(evidence),
            },
        )
    )
    if not refused and context.services.route_shown is not None:
        context.services.route_shown(route_text(event.data, refused=False))
    if refused:
        _ask_for_approval(
            context, from_stage, kind=ApprovalKind.RETRY_LIMIT, refused_event_id=event.event_id
        )


def _check(context: _Context) -> Callable[[RunState], RunState]:
    def run_check(state: RunState) -> RunState:
        finding, evidence = _finding(context, state)
        if finding == METHOD_DEPARTURE:
            routes, raises = _routes_so_far(context, Stage.IMPLEMENTATION.value)
            if routes >= context.config.workflow.retry_cap + raises:
                # It is listed in results.md, and a person decides at the gate.
                finding = NO_FINDING
        if finding == NO_FINDING:
            return {"route_to": LEDGER_NODE, "finding": NO_FINDING}
        to = _ROUTE_FOR[finding]
        _route_back(context, Stage.EXPERIMENT, STAGE_OF[to], finding, evidence)
        return {"route_to": to, "finding": finding}

    return run_check


RETRY_LIMIT = "retry_limit"


# Gates and pauses (M1-11, ADR-0011)

GATE_BEFORE: dict[str, tuple[Gate, str]] = {
    "literature": (Gate.IDEA, "idea.md"),
    "methodology": (Gate.IDEA, "idea.md"),
    "implementation": (Gate.METHOD, "method.md"),
    "experiment": (Gate.EXPERIMENT_PLAN, "code/main.py"),
}
"""The gate checked before a node starts, and the file it approves.

The idea gate approves `idea.md`, if it is the idea, before the literature
review, and before the methodology in a run without the review.
The method gate approves `method.md` before the implementation. The
experiment-plan gate approves the code the experiment will run, before it
runs.
"""

APPROVALS_DIRECTORY = "approvals"


def _next_approval_id(project: Path) -> str:
    taken = [
        int(path.name.split(".")[0][2:])
        for path in (project / APPROVALS_DIRECTORY).glob("a-*.request.json")
    ]
    return f"a-{max(taken, default=0) + 1:06d}"


def _request_path(project: Path, approval_id: str) -> Path:
    return project / APPROVALS_DIRECTORY / f"{approval_id}.request.json"


def _response(project: Path, approval_id: str) -> ApprovalResponse | None:
    path = project / APPROVALS_DIRECTORY / f"{approval_id}.response.json"
    return load_approval_response(path) if path.is_file() else None


def _requests_of_run(context: _Context) -> list[tuple[str, ApprovalRequest]]:
    """The requests of this run, in the order they were made."""
    ids = [
        str(event.data["approval_id"])
        for event in context.log
        if event.type is EventType.APPROVAL_REQUESTED and event.run_id == context.run_id
    ]
    return [(i, load_approval_request(_request_path(context.project, i))) for i in ids]


def _answered(context: _Context) -> dict[str, str]:
    """The decisions recorded for this run, by approval id."""
    return {
        str(event.data["approval_id"]): str(event.data["decision"])
        for event in context.log
        if event.type is EventType.APPROVAL_ANSWERED and event.run_id == context.run_id
    }


def _ask_for_approval(
    context: _Context,
    stage: Stage,
    *,
    kind: ApprovalKind,
    gate: Gate | None = None,
    artifact: ArtifactMetadata | None = None,
    refused_event_id: str | None = None,
    execution: PlannedExecution | None = None,
    finding: str | None = None,
    question: str | None = None,
) -> NoReturn:
    """Write a request and its event, then pause the run."""
    approval_id = _next_approval_id(context.project)
    request = ApprovalRequest(
        schema_version=ApprovalRequest.SCHEMA_VERSION,
        approval_id=approval_id,
        kind=kind,
        gate=gate,
        artifact_id=None if artifact is None else artifact.artifact_id,
        content_hash=None if artifact is None else artifact.content_hash,
        path=None if artifact is None else artifact.path,
        stage=None if kind is ApprovalKind.ARTIFACT else stage,
        refused_event_id=refused_event_id,
        execution=execution,
        finding=finding,
        question=question,
        note=_note(context, gate),
        requested_by=SYSTEM_ACTOR,
        requested_at=_timestamp(),
    )
    atomic_write_text(_request_path(context.project, approval_id), request.to_json())
    context.log.append(
        NewEvent(
            actor=SYSTEM_ACTOR,
            type=EventType.APPROVAL_REQUESTED,
            status=EventStatus.OK,
            run_id=context.run_id,
            stage=stage,
            data={
                "approval_id": approval_id,
                "kind": kind.value,
                "gate": None if gate is None else gate.value,
            },
            artifacts=() if artifact is None else (artifact.artifact_id,),
        )
    )
    raise _paused(approval_id, question=question, note=request.note)


def _note(context: _Context, gate: Gate | None) -> str | None:
    """What a person should know before answering: route backs, and the idea beside the question.

    The route backs are those since the last request, so that each is told once;
    one about the budget does not count, since it says nothing of the files.
    """
    routes: list[str] = []
    for event in context.log:
        if event.run_id != context.run_id:
            continue
        if event.type is EventType.ROUTE_BACK:
            routes.append(route_text(event.data, refused=event.status is EventStatus.REFUSED))
        elif (
            event.type is EventType.APPROVAL_REQUESTED
            and event.data.get("kind") != ApprovalKind.BUDGET_EXHAUSTED.value
        ):
            routes.clear()
    lines = routes + (_idea_beside_question(context.project) if gate is Gate.IDEA else [])
    return "\n".join(lines) or None


_CHOSEN_IDEA = re.compile(r"^## Chosen idea: (.+)$", flags=re.MULTILINE)


def _idea_beside_question(project: Path) -> list[str]:
    """The person's question and the chosen idea's title, so that a changed question is seen."""
    lines = []
    question = project / "inputs" / "question.md"
    if question.is_file():
        text = question.read_text(encoding="utf-8")
        said = " ".join(line for line in text.splitlines() if not line.startswith("#"))
        if said.strip():
            lines.append(f"Your question: {one_line(said)}")
    # An idea a person supplied may have no such line; the gate then names only the file.
    chosen = _CHOSEN_IDEA.search((project / IDEA_FILE).read_text(encoding="utf-8"))
    if chosen is not None:
        lines.append(f"The chosen idea: {one_line(chosen.group(1))}")
    return lines


def _paused(
    approval_id: str,
    detail: str = "",
    question: str | None = None,
    note: str | None = None,
) -> RunPausedError:
    path = f"{APPROVALS_DIRECTORY}/{approval_id}.request.json"
    more = "".join(f".\n\n{text.removesuffix('.')}" for text in (note, question) if text)
    return RunPausedError(
        f"the run waits for an answer to {approval_id} ({path}){detail}; answer it, then run "
        f"utux run again{more}",
        approval_id,
    )


def _pass_gate(context: _Context, gate: Gate, path: str) -> None:
    """Continue if the current version of the file is approved, else pause."""
    current = current_artifact(context.project, path)
    if current is None:
        raise RunRefusedError(f"there is no version of {path} for the {gate.value} gate")
    # The execution the experiment would run now; an experiment-plan
    # approval covers only the execution its request recorded.
    planned = (
        planned_execution(context.config, context.services.image_digest)
        if gate is Gate.EXPERIMENT_PLAN
        else None
    )
    if gate is Gate.IDEA and _accepted_at_finding(context, current.artifact_id):
        return
    answered = _answered(context)
    for approval_id, request in reversed(_requests_of_run(context)):
        if request.kind is not ApprovalKind.ARTIFACT or request.gate is not gate:
            continue
        if request.execution != planned:
            break
        decision = answered.get(approval_id)
        if decision is None:
            if request.artifact_id == current.artifact_id:
                raise _paused(approval_id, note=request.note)
            break
        if decision == Decision.REJECT.value:
            # A rejected version is never approved, even if the stage gave the
            # same output again: the gate asks anew.
            break
        response = _response(context.project, approval_id)
        approved = {request.artifact_id}
        if response is not None and response.edited_artifact_id is not None:
            approved.add(response.edited_artifact_id)
        if current.artifact_id in approved:
            return
        break
    _ask_for_approval(
        context,
        current.stage,
        kind=ApprovalKind.ARTIFACT,
        gate=gate,
        artifact=current,
        execution=planned,
    )


def _accepted_at_finding(context: _Context, artifact_id: str) -> bool:
    """Whether the person kept this version, or made it, when stage 2 asked about the idea."""
    answered = _answered(context)
    for approval_id, request in _requests_of_run(context):
        if request.kind is not ApprovalKind.IDEA_FINDING:
            continue
        if answered.get(approval_id) == Decision.APPROVE.value:
            accepted = request.artifact_id
        elif answered.get(approval_id) == Decision.EDIT.value:
            response = _response(context.project, approval_id)
            accepted = None if response is None else response.edited_artifact_id
        else:
            continue
        if accepted == artifact_id:
            return True
    return False


def _pass_idea_finding(context: _Context, path: str, finding: str, text: str) -> None:
    """Continue if a person keeps this version of the idea in spite of a finding, else ask.

    An approval holds for the version and the finding it names, in every run
    of the project (maintainer, 2026-12-29).
    """
    current = current_artifact(context.project, path)
    assert current is not None
    mine = {approval_id for approval_id, _ in _requests_of_run(context)}
    decisions = {
        str(event.data["approval_id"]): event.data["decision"]
        for event in context.log
        if event.type is EventType.APPROVAL_ANSWERED
    }
    for file in sorted((context.project / APPROVALS_DIRECTORY).glob("a-*.request.json")):
        request = load_approval_request(file)
        about = (request.kind, request.artifact_id, request.content_hash, request.finding)
        if about != (
            ApprovalKind.IDEA_FINDING,
            current.artifact_id,
            current.content_hash,
            finding,
        ):
            continue
        decision = decisions.get(request.approval_id)
        if decision == Decision.APPROVE.value:
            return
        if decision is None and request.approval_id in mine:
            raise _paused(request.approval_id, question=request.question, note=request.note)
    _ask_for_approval(
        context,
        Stage.LITERATURE,
        kind=ApprovalKind.IDEA_FINDING,
        artifact=current,
        finding=finding,
        question=f"{text}\n\n{answers_text(path)}",
    )


def _pause_for_budget(context: _Context, node: str, error: BudgetExhaustedError) -> NoReturn:
    _ask_for_approval(
        context,
        STAGE_OF[node],
        kind=ApprovalKind.BUDGET_EXHAUSTED,
        refused_event_id=error.refused_event_id,
    )


def _budget_raised_after(context: _Context, approval_id: str, stage: Stage | None) -> bool:
    """Whether a setting_changed event for the budget follows the request."""
    keys = {"budget.total_usd"} | ({f"budget.per_stage_usd.{stage.value}"} if stage else set())
    seen_request = False
    for event in context.log:
        if (
            event.type is EventType.APPROVAL_REQUESTED
            and event.data.get("approval_id") == approval_id
        ):
            seen_request = True
        elif (
            seen_request
            and event.type is EventType.SETTING_CHANGED
            and event.data.get("key") in keys
        ):
            return True
    return False


def mark_stale(project: Path, old_artifact_id: str) -> tuple[str, ...]:
    """Mark every artifact built from a version, directly or not, as stale, with events.

    Returns:
        The ids newly marked, sorted.
    """
    return staleness.mark_stale(project, old_artifact_id)


def _take_edit(context: _Context, request: ApprovalRequest, response: ApprovalResponse) -> None:
    """Record the version a person saved at a gate, and mark what was built before it."""
    assert request.path is not None
    assert request.artifact_id is not None
    edited = context.project / request.path
    actual = _hash_or_none(edited)
    if actual is None or actual != response.edited_content_hash:
        raise ApprovalMismatchError(
            f"{request.path} has the hash {actual}, not the {response.edited_content_hash} "
            f"that the answer to {request.approval_id} names; save the edited file and "
            "answer again"
        )
    old = current_artifact(context.project, request.path)
    assert old is not None
    name, version = str(response.edited_artifact_id).rsplit("-v", 1)
    if name != old.artifact_id.rsplit("-v", 1)[0] or int(version) <= _version(old.artifact_id):
        raise ApprovalMismatchError(
            f"the answer to {request.approval_id} names {response.edited_artifact_id}, which "
            f"is not a later version of {old.artifact_id}"
        )
    sidecar = ArtifactMetadata(
        schema_version=ArtifactMetadata.SCHEMA_VERSION,
        artifact_id=str(response.edited_artifact_id),
        path=request.path,
        stage=old.stage,
        created_by=response.answered_by,
        created_at=response.answered_at,
        input_artifacts=(request.artifact_id,),
        content_hash=actual,
        state=ArtifactState.VALID,
    )
    target = context.project / ".utux" / "meta" / f"{response.edited_artifact_id}.json"
    atomic_write_text(target, sidecar.to_json())
    mark_stale(context.project, request.artifact_id)


def _apply_answers(context: _Context) -> None:
    """Take the answers written since the run paused, and act on them.

    Raises:
        ApprovalMismatchError: An edit does not match its file.
        RunPausedError: A budget pause is approved but the budget was not
            raised after the request.
        RunRejectedError: A request of the run was rejected.
    """
    answered = _answered(context)
    for approval_id, request in _requests_of_run(context):
        if approval_id in answered:
            continue
        response = _response(context.project, approval_id)
        if response is None:
            continue
        check_response_matches_request(request, response, f"{approval_id}.response.json")
        if response.decision is Decision.EDIT:
            _take_edit(context, request, response)
        if (
            request.kind is ApprovalKind.BUDGET_EXHAUSTED
            and response.decision is Decision.APPROVE
            and not _budget_raised_after(context, approval_id, request.stage)
        ):
            raise _paused(
                approval_id,
                ": it is approved, but the budget was not raised; raise budget.total_usd "
                "or the stage's budget in utux.yaml first",
            )
        context.log.append(
            NewEvent(
                actor=response.answered_by,
                type=EventType.APPROVAL_ANSWERED,
                status=EventStatus.OK,
                run_id=context.run_id,
                stage=request.stage,
                data={
                    "approval_id": approval_id,
                    "decision": response.decision.value,
                    "feedback": response.feedback,
                },
            )
        )
        answered[approval_id] = response.decision.value
    # A rejected file sends the run back to the stage that made it (see
    # _rejection); a rejected budget or retry pause stops the run.
    unbound = {
        approval_id
        for approval_id, request in _requests_of_run(context)
        if request.kind not in ABOUT_A_FILE
    }
    rejected = [
        i for i, decision in answered.items() if decision == Decision.REJECT.value and i in unbound
    ]
    if rejected:
        raise RunRejectedError(
            f"{rejected[-1]} was rejected, so the run stops; see its feedback in "
            f"{APPROVALS_DIRECTORY}/{rejected[-1]}.response.json"
        )


# The graph and its checkpoints


@contextmanager
def _saver(project: Path) -> Iterator[SqliteSaver]:
    connection = sqlite3.connect(project / CHECKPOINT_FILE, check_same_thread=False)
    with closing(connection):
        yield SqliteSaver(connection, serde=StrictCheckpointSerializer())


def _graph(context: _Context, saver: SqliteSaver) -> Any:
    graph: StateGraph[RunState, None, RunState, RunState] = StateGraph(RunState)
    for node in NODES:
        graph.add_node(node, _node(context, node))  # type: ignore[call-overload]
    graph.add_edge(START, NODES[0])
    graph.add_edge(MANUSCRIPT_NODE, END)
    graph.add_node(NOVELTY_NODE, _novelty(context))  # type: ignore[call-overload]
    for node in NODES[1:]:
        if node not in ("methodology", LEDGER_NODE):
            graph.add_edge(NODES[NODES.index(node) - 1], node)
    graph.add_edge("literature", NOVELTY_NODE)
    graph.add_conditional_edges(
        NOVELTY_NODE,
        lambda state: state["novelty_route"],
        {"ideation": "ideation", "methodology": "methodology"},
    )
    graph.add_node(CHECK_NODE, _check(context))  # type: ignore[call-overload]
    graph.add_edge("analysis", CHECK_NODE)
    graph.add_conditional_edges(
        CHECK_NODE,
        lambda state: state["route_to"],
        {n: n for n in ("implementation", "methodology", LEDGER_NODE)},
    )
    return graph.compile(checkpointer=saver)


def _enter(app: Any, run_id: str, node: str, updates: RunState) -> None:
    """Put a run's state just before a node, so that it runs next."""
    position = NODES.index(node)
    before = NODES[position - 1] if position else START
    if node == "methodology":
        before, updates = NOVELTY_NODE, {**updates, "novelty_route": node}
    if node == LEDGER_NODE:
        before, updates = CHECK_NODE, {**updates, "route_to": node}
    app.update_state(_thread(run_id), updates, as_node=before)


def _thread(run_id: str) -> RunnableConfig:
    return {"configurable": {"thread_id": run_id}}


def _context(project: Path, services: WorkflowServices, run_id: str, commits: bool) -> _Context:
    config = load_project_config(project / CONFIG_FILE)
    log = EventLog(project / EVENT_LOG_FILE)
    caller = LoggedModelCaller(
        log, services.provider, config.data_policy, config.budget, cache=ModelCache(project)
    )
    return _Context(project, services, config, log, caller, run_id, commits)


def _initial(project: Path, first: Stage) -> RunState:
    """The state a run starts with; one that starts at the writing has its results already."""
    records = _current_records(project) if first is Stage.WRITING else []
    return {"stages": {}, "results": [r.id for r in records]}


def _outcome(
    project: Path, run_id: str, commits: bool, state: RunState, finished: bool
) -> RunOutcome:
    records = tuple(_read_records(project, state.get("results", [])))
    return RunOutcome(run_id=run_id, commits=commits, results=records, finished=finished)


# Where a run starts and stops (utux run --from and --to)

RUN_STAGES = (
    Stage.IDEATION,
    Stage.LITERATURE,
    Stage.METHODOLOGY,
    Stage.IMPLEMENTATION,
    Stage.EXPERIMENT,
    Stage.WRITING,
)
"""The stages `utux run` has, in order. Writing has the claim ledger and the manuscript."""

_FIRST_NODE = {
    Stage.IDEATION: "ideation",
    Stage.LITERATURE: "literature",
    Stage.METHODOLOGY: "methodology",
    Stage.IMPLEMENTATION: "implementation",
    Stage.EXPERIMENT: "experiment",
    Stage.WRITING: LEDGER_NODE,
}
# The node after which a run stops for --to; None runs to the end, check included.
_LAST_NODE: dict[Stage, str | None] = {
    Stage.IDEATION: "ideation",
    Stage.LITERATURE: "literature",
    Stage.METHODOLOGY: "methodology",
    Stage.IMPLEMENTATION: "implementation",
    Stage.EXPERIMENT: "analysis",
    Stage.WRITING: None,
}
# The files a node reads that an earlier node of the run would have made.
_FROM_INPUTS: dict[str, tuple[str, ...]] = {
    "ideation": (),
    "literature": (),
    "methodology": (),
    "implementation": ("method.md",),
    "experiment": ("method.md", "code/main.py"),
    LEDGER_NODE: ("results.md",),
}


def run_stage(name: str, option: str) -> Stage:
    """The stage a `--from` or `--to` option names.

    Raises:
        RunRefusedError: It is not a stage a run has.
    """
    names = ", ".join(s.value for s in RUN_STAGES[:-1]) + f" and {RUN_STAGES[-1].value}"
    try:
        stage = Stage(name)
    except ValueError:
        stage = None
    if stage not in RUN_STAGES:
        raise RunRefusedError(
            f"{option} {name}: a run has the stages {names}; {name} is not one of them"
        )
    assert stage is not None
    return stage


def _check_stages(from_stage: Stage, to_stage: Stage | None) -> None:
    for stage, option in ((from_stage, "--from"), (to_stage, "--to")):
        if stage is not None:
            run_stage(stage.value, option)
    order = RUN_STAGES
    if to_stage is not None and order.index(to_stage) < order.index(from_stage):
        raise RunRefusedError(
            f"--to {to_stage.value} comes before --from {from_stage.value}; a run goes "
            "forward from the stage it starts at"
        )


def _interrupt(to_stage: Stage | None) -> dict[str, list[str]]:
    """Where `--to` stops the run; after stage 2, once its finding is acted on."""
    if to_stage is Stage.LITERATURE:
        return {"interrupt_before": ["methodology"]}
    if to_stage is Stage.EXPERIMENT:
        # Once the check after the analysis is acted on.
        return {"interrupt_before": [LEDGER_NODE]}
    last = None if to_stage is None else _LAST_NODE[to_stage]
    return {} if last is None else {"interrupt_after": [last]}


def _check_from_inputs(project: Path, node: str, supplied: Set[str]) -> None:
    """Refuse to start at a node whose inputs have no usable version, recorded or supplied."""
    doubts = {d.path: d for d in staleness.files_in_doubt(project)}
    for path in _FROM_INPUTS[node]:
        if path in supplied:
            continue
        if node == LEDGER_NODE and path in doubts:
            raise RunRefusedError(f"{doubts[path]}; {doubts[path].remedy(project)}")
        current = current_artifact(project, path)
        if current is None or not (project / path).is_file():
            raise RunRefusedError(
                f"--from {STAGE_OF[node].value} needs a recorded version of {path}, and there "
                "is none; run from an earlier stage"
            )
        if current.state is ArtifactState.STALE:
            raise RunRefusedError(
                f"--from {STAGE_OF[node].value}: {path} ({current.artifact_id}) is stale, built "
                "from an earlier version of its input; run from an earlier stage"
            )


def _record_input_edits(project: Path, node: str) -> None:
    """Record an input changed by hand since its version, as files win on resume."""
    for path in _FROM_INPUTS[node]:
        current = current_artifact(project, path)
        assert current is not None
        if hash_file(project / path) != current.content_hash:
            name = current.artifact_id.rsplit("-v", 1)[0]
            _record_artifact(
                project, None, name, path, current.stage, EDITED_BY, (current.artifact_id,)
            )
            mark_stale(project, current.artifact_id)


def _check_literature(
    project: Path,
    services: WorkflowServices,
    start: RunStart,
    to_stage: Stage | None,
    person: str | None,
) -> None:
    """Refuse a run with the literature review that has no idea or no source to search."""
    if start.first_stage not in (Stage.IDEATION, Stage.LITERATURE):
        return
    # Only a hypothesis is recorded under the id, which may be the login name.
    records = (project / HYPOTHESIS_FILE).is_file()
    if records and person is not None and not staleness.is_person_id(person):
        raise RunRefusedError(
            f"{HYPOTHESIS_FILE} cannot be recorded as made by {person!r}: give your own id of "
            "lower-case letters, digits, _, . and -, with --by"
        )
    if to_stage is Stage.IDEATION:
        return
    if start.first_stage is Stage.LITERATURE and _current_idea(project) is None:
        raise RunRefusedError(NO_IDEA)
    if not set(SEARCHED) & set(services.literature):
        raise RunRefusedError(
            f"the literature review needs a source to search, one of {', '.join(SEARCHED)}"
        )


def _check_switch(config: ProjectConfig) -> None:
    """Refuse a run that no person watches and that checks no statement, unless allowed.

    Raises:
        RunRefusedError: Auto mode, verification off, and not allowed.
    """
    if config.refuses_auto_run:
        raise RunRefusedError(
            "verification is off in auto mode, so no person and no check would read the "
            "statements from the literature; set verification.enabled to true, or "
            "verification.allow_disabled_in_auto to true to run without it"
        )


def _check_verifiers(project: Path, start: RunStart, to_stage: Stage | None) -> None:
    """Refuse a run whose statements could not be checked at its end, before it costs anything.

    Raises:
        AssessorConfigError: S3 and S5 share a family (ADR-0021).
        ModelProviderConfigError: A step of the support check has no model.
    """
    config = load_project_config(project / CONFIG_FILE)
    if not config.verification.enabled or to_stage not in (None, Stage.WRITING):
        return
    early = start.first_stage in (Stage.IDEATION, Stage.LITERATURE)
    if early or (project / LITERATURE_FILE).is_file():
        resolve_routing(config)


def _plan_start(
    project: Path,
    services: WorkflowServices,
    from_stage: Stage | None,
    to_stage: Stage | None,
    supplied: tuple[str, ...],
    person: str | None,
) -> RunStart:
    """Where the run starts, once every file it needs is known to be usable."""
    _check_switch(load_project_config(project / CONFIG_FILE))
    start = plan_start(
        project,
        list(EventLog(project / EVENT_LOG_FILE)),
        from_stage=from_stage,
        supplied=supplied,
        person=person,
    )
    _check_stages(start.first_stage, to_stage)
    _check_literature(project, services, start, to_stage, person)
    _check_verifiers(project, start, to_stage)
    node = _FIRST_NODE[start.first_stage]
    _check_from_inputs(project, node, {f.path for f in start.supplied})
    if node == "experiment":
        # No node before the experiment reads the method, so a supplied one
        # that names no metric would leave the metric check nothing to check.
        check_method((project / "method.md").read_text(encoding="utf-8"))
    return start


def _record_supplied(project: Path, start: RunStart) -> None:
    """Record each supplied file as the person's.

    It is built from the version it replaces, if any; else that is not known.

    A file that was in doubt first gets the event of its confirmation.
    """
    for doubt in start.confirmed:
        assert start.actor is not None
        EventLog(project / EVENT_LOG_FILE).append(
            NewEvent(
                actor=start.actor,
                type=EventType.FILE_SUPPLIED,
                status=EventStatus.OK,
                stage=doubt.stage,
                data={
                    "path": doubt.path,
                    "content_hash": hash_file(project / doubt.path),
                    "open_stage": doubt.stage.value,
                    "open_run": doubt.run_id,
                },
            )
        )
    for file in start.supplied:
        assert start.actor is not None
        name = file.artifact_id.rsplit("-v", 1)[0]
        inputs = () if file.replaces is None else (file.replaces,)
        _record_artifact(project, None, name, file.path, file.stage, start.actor, inputs)
        if file.replaces is not None:
            # What was built from the replaced version is stale (ADR-0026).
            mark_stale(project, file.replaces)


def _run_record(
    project_config: ProjectConfig, services: WorkflowServices, run_id: str, code: CodeState
) -> RunRecord:
    """What the run is going to run with."""
    models = models_for(project_config)
    names = {p.name.partition("@")[0] for p in services.prompts.glob("*@*.md")}
    return RunRecord(
        schema_version=RunRecord.SCHEMA_VERSION,
        run_id=run_id,
        code=code,
        profile=project_config.profile,
        provider=services.provider.name,
        image_digest=services.image_digest,
        prompts={n: load_prompt(services.prompts, n).version for n in sorted(names)},
        roles={
            role: RoleModel(tier=tier, model=models.tiers.get(tier))
            for role in PIPELINE_TIERS
            for tier in (models.roles.get(role, PIPELINE_TIERS[role]),)
        },
        tiers=models.tiers,
        output_limits={
            model: output_limit(model, models.output_limits)
            for model in sorted(set(models.tiers.values()))
        },
    )


def _start_recorded(
    project: Path,
    services: WorkflowServices,
    config: ProjectConfig,
    log: EventLog,
    data: dict[str, Scalar],
) -> str:
    """Write the run's record and the `run_started` event that names it; the run's id.

    The record comes first, so that an event never names a missing file.
    """
    code = code_state(source_tree())
    written: list[RunRecord] = []

    def start(run_id: str) -> NewEvent:
        record = _run_record(config, services, run_id, code)
        path = project / RUN_RECORDS_DIRECTORY / f"{run_id}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(path, record.to_json())
        written.append(record)
        return NewEvent(
            actor=SYSTEM_ACTOR,
            type=EventType.RUN_STARTED,
            status=EventStatus.OK,
            data={**data, "record_hash": hash_file(path), **_code_data(code)},
        )

    run_id = log.append_with(start).event_id
    if services.record_shown is not None:
        services.record_shown(written[0])
    return run_id


def _code_data(code: CodeState) -> dict[str, Scalar]:
    return {"code_commit": code.commit, "code_clean": code.tree_clean}


def run_workflow(
    project: Path,
    services: WorkflowServices,
    *,
    from_stage: Stage | None = None,
    to_stage: Stage | None = None,
    supplied: tuple[str, ...] = (),
    supplied_by: str | None = None,
) -> RunOutcome:
    """Start a new run, under the project lock.

    The run starts with the test commit of ADR-0010 and a `run_started`
    event. If the check fails, `auto` mode refuses to start and `guided` mode
    runs without commits.

    Args:
        project: The project directory.
        services: What the run uses.
        from_stage: The stage to start at; None starts where the project's
            files ask (`utux.core.entry`). A later stage than methodology
            starts from the current versions of the files the earlier stages
            made; one changed by hand is first recorded as a new version.
        to_stage: The stage after which the run stops, unfinished; None
            runs to the end.
        supplied: Paths of files in doubt, which an interrupted stage may
            have written, that the person confirms as their own.
        supplied_by: The id of the person, needed when a stage's file was
            supplied by hand; it is recorded as made by `human:<id>`.

    Raises:
        RunRefusedError: `auto` mode, and commits fail; or the stages cannot
            be run: not stages of a run, `to_stage` before `from_stage`, or a
            file `from_stage` needs has no usable version; or as
            `utux.core.entry.plan_start`. No run starts.
        MethodFormatError: The run starts at the experiment, and `method.md`
            names no metric. No run starts.
        ProjectLockedError: Another command holds the project lock.
    """
    if from_stage is not None:
        _check_stages(from_stage, to_stage)
    # Refused before anything is written, setting changes included, if it can
    # be known already; decided again below, under the lock.
    _plan_start(project, services, from_stage, to_stage, supplied, supplied_by)
    with writing_command(project, "run"):
        # Files win (ADR-0026): what changed by hand is a new version, and what
        # was built from the old one is stale. Then the inputs are checked again.
        staleness.detect_edits(project)
        if from_stage is Stage.WRITING:
            # So that results of code that was replaced are refused below.
            staleness.mark_replaced(project, "code/main.py")
        planned = _plan_start(project, services, from_stage, to_stage, supplied, supplied_by)
        start = _FIRST_NODE[planned.first_stage]
        config = load_project_config(project / CONFIG_FILE)
        log = EventLog(project / EVENT_LOG_FILE)
        check = check_commits(project)
        mode = config.oversight.mode
        data: dict[str, Scalar] = {
            "mode": mode.value,
            "commits": check.ok,
            "commit_check_reason": check.reason,
            "entry_stage": None if planned.entry_stage is None else planned.entry_stage.value,
            "first_stage": planned.first_stage.value,
        }
        if not check.ok and mode is OversightMode.AUTO:
            log.append(
                NewEvent(
                    actor=SYSTEM_ACTOR,
                    type=EventType.RUN_STARTED,
                    status=EventStatus.REFUSED,
                    status_reason=check.reason,
                    data=data,
                )
            )
            raise RunRefusedError(
                f"the test commit failed ({check.reason}); in auto mode a run does not start "
                "without commits. Fix git commit signing, or run in guided mode"
            )
        if services.start_shown is not None:
            services.start_shown(planned)
        if services.early_shown is not None:
            # Before the run has an id, and before any call.
            early = _early_stages(
                _context(project, services, "", check.ok), planned.first_stage, to_stage
            )
            if early is not None:
                services.early_shown(early)
        _record_supplied(project, planned)
        if planned.first_stage in (Stage.IDEATION, Stage.LITERATURE):
            _record_hypothesis(
                project, EDITED_BY if supplied_by is None else f"human:{supplied_by}"
            )
        run_id = _start_recorded(project, services, config, log, data)
        if planned.supplied and check.ok:
            # Kept in git first, since a stage of the run may replace them.
            commit_stage(project, f"utux: supplied files ({run_id})")
        context = _context(project, services, run_id, check.ok)
        with _saver(project) as saver:
            app = _graph(context, saver)
            initial = _initial(project, planned.first_stage)
            interrupt = _interrupt(to_stage)
            if start == NODES[0]:
                final = app.invoke(initial, _thread(run_id), **interrupt, durability="sync")
            else:
                _record_input_edits(project, start)
                _enter(app, run_id, start, initial)
                final = app.invoke(None, _thread(run_id), **interrupt, durability="sync")
            finished = not app.get_state(_thread(run_id)).next
        return _outcome(project, run_id, check.ok, final, finished)


@contextmanager
def _readable() -> Iterator[None]:
    """Report a checkpoint database that cannot be read, as a typed error."""
    try:
        yield
    except (sqlite3.DatabaseError, CheckpointDataError, KeyError, ValueError) as error:
        detail = " ".join(str(error).split())
        raise CheckpointMismatchError(
            f"{CHECKPOINT_FILE} cannot be read ({type(error).__name__}: {detail}), so its run "
            "cannot be resumed. Move the file aside to start a new run"
        ) from error


def _next_node(
    project: Path, app: Any, started: Event, state: RunState, snapshot: Any
) -> str | None:
    """The node an unfinished run continues at, or None when the run is finished.

    LangGraph names no next step in three cases: the run ended; it stopped
    after its first checkpoint, before its first step; or it waits at a step
    that this graph does not have. Only the first is a finished run.

    Raises:
        RunRefusedError: The run waits at a step this version does not have.
    """
    known = {*NODES, NOVELTY_NODE, CHECK_NODE}
    if snapshot.next and snapshot.next[0] in known:
        return str(snapshot.next[0])
    if not snapshot.next:
        # Before the check existed (M1-12), a run ended with its analysis.
        ended = state.get("route_to", END_ROUTE if "analysis" in state.get("stages", {}) else None)
        if ended == END_ROUTE:
            return None
        if (snapshot.metadata or {}).get("source") == "input":
            # Before M3-06 every run started at the methodology.
            first = Stage(str(started.data.get("first_stage", Stage.METHODOLOGY.value)))
            _enter(app, started.event_id, _FIRST_NODE[first], _initial(project, first))
            return _FIRST_NODE[first]
    raise RunRefusedError(
        f"run {started.event_id} was left unfinished by another version of utux, at a step this "
        "version does not have. Continue it with that version, or start a new run with: "
        f"utux run {project} --from STAGE"
    )


def checkpointed_state(project: Path, run_id: str) -> tuple[dict[str, Any], Any]:
    """The checkpointed state of a run, and the serializer that read it."""
    with _readable(), _saver(project) as saver:
        checkpoint = saver.get_tuple(_thread(run_id))
        if checkpoint is None:
            raise NoRunToResumeError(f"there is no checkpoint of run {run_id}")
        return dict(checkpoint.checkpoint["channel_values"]), saver.serde


def _threads(project: Path) -> list[str]:
    with _readable(), closing(sqlite3.connect(project / CHECKPOINT_FILE)) as connection:
        rows = connection.execute("select distinct thread_id from checkpoints").fetchall()
    return [str(row[0]) for row in rows]


def resume_workflow(
    project: Path, services: WorkflowServices, *, to_stage: Stage | None = None
) -> RunOutcome:
    """Resume the last unfinished run from its checkpoint, under the project lock.

    `to_stage` stops the run after that stage, unfinished, as in
    `run_workflow`; a run already past it is refused.

    The files win: if an input that a finished node recorded has changed,
    the run restarts at the earliest such node, and a `run_restarted` event
    records it. A file that a finished node wrote and that changed is
    recorded as a new version made by a person (`human:unknown`).

    Raises:
        NoRunToResumeError: There is no checkpoint, or the run is finished.
        RunRefusedError: `to_stage` is not a stage of a run, the run is
            past it, or the run waits at a step of another version of utux.
            Nothing is written.
        CheckpointMismatchError: No `run_started` event matches the
            checkpoint, or it cannot be read. Nothing is written.
        ProjectLockedError: Another command holds the project lock, or a
            crashed run left it behind.
    """
    if to_stage is not None:
        run_stage(to_stage.value, "--to")
    with writing_command(project, "run"):
        if not (project / CHECKPOINT_FILE).is_file():
            raise NoRunToResumeError(f"there is no {CHECKPOINT_FILE} to resume from")
        threads = _threads(project)
        log = EventLog(project / EVENT_LOG_FILE)
        started = {
            event.event_id: event
            for event in log
            if event.type is EventType.RUN_STARTED and event.status is EventStatus.OK
        }
        matching = [thread for thread in threads if thread in started]
        if not threads:
            raise NoRunToResumeError(f"{CHECKPOINT_FILE} holds no run")
        if not matching:
            raise CheckpointMismatchError(
                f"{CHECKPOINT_FILE} holds run {', '.join(sorted(threads))}, but no run_started "
                f"event in {EVENT_LOG_FILE} matches it, so it is not a run of this project; "
                "utux does not resume from it. Move the file aside to start a new run"
            )
        run_id = max(matching, key=lambda thread: int(thread.removeprefix("e-")))
        commits = bool(started[run_id].data["commits"])
        context = _context(project, services, run_id, commits)
        _check_switch(context.config)
        with _saver(project) as saver:
            app = _graph(context, saver)
            with _readable():
                snapshot = app.get_state(_thread(run_id))
            state: RunState = snapshot.values
            upcoming = _next_node(project, app, started[run_id], state, snapshot)
            if upcoming is None:
                raise NoRunToResumeError(f"run {run_id} is finished; there is nothing to resume")
            last = None if to_stage is None else _LAST_NODE[to_stage]
            # The finding of stage 2 belongs to it, until the run goes on.
            at_node = "literature" if upcoming == NOVELTY_NODE else upcoming
            # The check after the analysis belongs to the experiment in the same way.
            at_node = "analysis" if upcoming == CHECK_NODE else at_node
            if last is not None and NODES.index(at_node) > NODES.index(last):
                at = STAGE_OF[at_node]
                raise RunRefusedError(
                    f"run {run_id} is at the {at.value} stage, past --to {to_stage}; continue "
                    "it without --to, or start a new run with --from"
                )
            log.append(
                NewEvent(
                    actor=SYSTEM_ACTOR,
                    type=EventType.RUN_RESUMED,
                    status=EventStatus.OK,
                    run_id=run_id,
                    # Another version than the one that started it, perhaps.
                    data=_code_data(code_state(source_tree())),
                )
            )
            # Answers first, so that an edit at a gate is recorded as the
            # person's version, not as an edit outside utux.
            _apply_answers(context)
            _record_edits(project, state)
            if current_artifact(project, HYPOTHESIS_FILE) is not None:
                _record_hypothesis(project, EDITED_BY)
            rejection = _rejection(context)
            restart = None if rejection is not None else _restart_point(project, state)
            following = "methodology" if upcoming == NOVELTY_NODE else upcoming
            next_position = NODES.index(LEDGER_NODE if upcoming == CHECK_NODE else following)
            if rejection is not None:
                approval_id, node, from_stage = rejection
                position = next_position = NODES.index(node)
                answer = _response(project, approval_id)
                feedback = None if answer is None else answer.feedback
                _route_back(
                    context,
                    from_stage,
                    STAGE_OF[node],
                    REJECTED_AT_GATE,
                    f"{approval_id} was rejected with the feedback: {feedback}",
                )
                kept = {n: state["stages"][n] for n in NODES[:position] if n in state["stages"]}
                _enter(
                    app,
                    run_id,
                    node,
                    {
                        "stages": kept,
                        "route_to": node,
                        "finding": REJECTED_AT_GATE,
                        "feedback": approval_id,
                    },
                )
            if restart is not None:
                position, node, path, expected, actual = restart
                next_position = position
                log.append(
                    NewEvent(
                        actor=SYSTEM_ACTOR,
                        type=EventType.RUN_RESTARTED,
                        status=EventStatus.OK,
                        run_id=run_id,
                        stage=STAGE_OF[node],
                        data={
                            "changed_path": path,
                            "expected_hash": expected,
                            "actual_hash": actual,
                        },
                    )
                )
                kept = {n: state["stages"][n] for n in NODES[:position] if n in state["stages"]}
                _enter(app, run_id, node, {"stages": kept})
            _show_replacing(context, next_position)
            final = app.invoke(None, _thread(run_id), **_interrupt(to_stage), durability="sync")
            finished = not app.get_state(_thread(run_id)).next
        return _outcome(project, run_id, commits, final, finished)


def run_or_resume(
    project: Path,
    services: WorkflowServices,
    *,
    from_stage: Stage | None = None,
    to_stage: Stage | None = None,
    supplied: tuple[str, ...] = (),
    supplied_by: str | None = None,
) -> RunOutcome:
    """What `utux run` does: resume the last run if it is unfinished, else start one.

    With `from_stage`, a new run starts at that stage, whatever the state of
    the last run; an unfinished one is left as it is. With `supplied` a new
    run starts too.

    Raises:
        As `run_workflow` and `resume_workflow`.
    """
    if from_stage is not None or supplied:
        return run_workflow(
            project,
            services,
            from_stage=from_stage,
            to_stage=to_stage,
            supplied=supplied,
            supplied_by=supplied_by,
        )
    try:
        return resume_workflow(project, services, to_stage=to_stage)
    except NoRunToResumeError:
        return run_workflow(project, services, to_stage=to_stage, supplied_by=supplied_by)


_PRODUCER = {
    Gate.IDEA: "ideation",
    Gate.METHOD: "methodology",
    Gate.EXPERIMENT_PLAN: "implementation",
}
"""The node that makes the file a gate approves."""


def _rejection(context: _Context) -> tuple[str, str, Stage] | None:
    """The rejection the run has not yet acted on, the node to go to, and from which stage.

    A rejection at a gate is acted on by running the node again, after which
    the gate asks anew; so it waits as long as it is the latest request of
    its gate. The rejection of an idea after a finding of stage 2 waits until
    an ideation that started after the answer has ended.
    """
    answered = _answered(context)
    latest: dict[Gate, str] = {}
    for approval_id, request in _requests_of_run(context):
        if request.kind is ApprovalKind.ARTIFACT and request.gate is not None:
            latest[request.gate] = approval_id
    for gate, approval_id in latest.items():
        if answered.get(approval_id) == Decision.REJECT.value and gate in _PRODUCER:
            node = _PRODUCER[gate]
            return approval_id, node, STAGE_OF[node]
    findings = {i for i, r in _requests_of_run(context) if r.kind is ApprovalKind.IDEA_FINDING}
    waiting: str | None = None
    for event in context.log:
        if event.run_id != context.run_id:
            continue
        if event.type is EventType.STAGE_END and event.data["node"] == "ideation":
            waiting = None
        elif (
            event.type is EventType.APPROVAL_ANSWERED
            and event.data["approval_id"] in findings
            and event.data["decision"] == Decision.REJECT.value
        ):
            waiting = str(event.data["approval_id"])
    return None if waiting is None else (waiting, "ideation", Stage.LITERATURE)


def _record_edits(project: Path, state: RunState) -> None:
    """Record a new version of every output of a finished node that changed.

    A file in doubt is left alone: after a route back, a second pass of the
    node may have half-moved it, and that node runs again.
    """
    in_doubt = {d.path for d in staleness.files_in_doubt(project)}
    for record in state.get("stages", {}).values():
        for path, recorded in record["outputs"].items():
            current = current_artifact(project, path)
            actual = _hash_or_none(project / path)
            if current is None or actual is None or actual == current.content_hash:
                continue
            if path in in_doubt:
                continue
            if actual == recorded:
                continue
            name = current.artifact_id.rsplit("-v", 1)[0]
            _record_artifact(
                project, None, name, path, current.stage, EDITED_BY, (current.artifact_id,)
            )
            # What was built from the replaced version is stale (ADR-0026).
            mark_stale(project, current.artifact_id)


_REPLACES = {
    "ideation": "idea.md",
    "literature": "literature.md",
    "methodology": "method.md",
    "implementation": "code/main.py",
    "analysis": "results.md",
    MANUSCRIPT_NODE: MANUSCRIPT_FILE,
}
"""The file each node replaces; the experiment writes a new directory."""


def _show_replacing(context: _Context, position: int) -> None:
    """Tell the person which unrecorded files the nodes from `position` on replace."""
    show = context.services.replacing_shown
    if show is None:
        return
    in_doubt = {d.path for d in staleness.files_in_doubt(context.project)}
    for node in NODES[position:]:
        path = _REPLACES.get(node)
        if path is None or not is_unrecorded(context.project, path):
            continue
        # The next node that `utux run --from` can name.
        after = (n for n in NODES[NODES.index(node) + 1 :] if STAGE_OF[n] in RUN_STAGES)
        following = next(after, None) if path in staleness.SUPPLIABLE else None
        show(
            ReplacedFile(
                path=path,
                stage=STAGE_OF[node],
                use_from=None if following is None else STAGE_OF[following],
                in_doubt=path in in_doubt,
            )
        )


def _restart_point(
    project: Path, state: RunState
) -> tuple[int, str, str, str | None, str | None] | None:
    """The earliest finished node whose inputs changed, and the first change.

    A file in doubt is not a change to restart from: the interrupted node that
    owns it is the one the run continues with, and it writes the file again.
    """
    in_doubt = {d.path for d in staleness.files_in_doubt(project)}
    stages = state.get("stages", {})
    seen = False
    for position, node in enumerate(NODES):
        record = stages.get(node)
        if record is None:
            # A run started --from a later node has no record of the nodes before it.
            if seen:
                return None
            continue
        seen = True
        now = _current_inputs(project, node, state)
        for path in sorted(set(record["inputs"]) | set(now)):
            expected = record["inputs"].get(path)
            actual = now.get(path)
            if expected != actual and path not in in_doubt:
                return position, node, path, expected, actual
    return None
