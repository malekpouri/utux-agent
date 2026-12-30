"""Root command of the `utux` CLI."""

import dataclasses
import getpass
import json
from collections.abc import Mapping, Sequence
from decimal import Decimal
from functools import partial
from pathlib import Path
from typing import Annotated

import typer

from utux import __version__
from utux.budget.accounting import (
    CostReport,
    CostTotals,
    project_cost_report,
    remaining,
    shown_usd,
    usd,
)
from utux.cli.cache import cache_app
from utux.cli.evaluate import eval_app
from utux.cli.gold import gold_app
from utux.cli.mcp import mcp_app
from utux.core.approvals import answer_approval
from utux.core.entry import NOT_RUN, RunStart
from utux.core.services import services_for_run
from utux.core.status import ProjectStatus, RunState, project_status
from utux.core.workflow import (
    EarlyStages,
    ReplacedFile,
    StageEstimate,
    run_or_resume,
    run_stage,
)
from utux.errors import (
    ApprovalAnswerError,
    ArtifactAcceptError,
    ClaimReviewError,
    RunPausedError,
    RunRejectedError,
    SchemaExportError,
    UtuxError,
)
from utux.executors.image import DIGEST_FILE, build_image
from utux.schemas.approval import ApprovalKind, Decision, ExecutionLimits
from utux.schemas.artifact_metadata import ArtifactMetadata
from utux.schemas.claim_ledger import ClaimLedgerEntry, ClaimStatus
from utux.schemas.common import Tier
from utux.schemas.export import export_json_schemas
from utux.schemas.project_config import DataPolicy
from utux.schemas.run_record import RUN_RECORDS_DIRECTORY, RunRecord
from utux.workspace.layout import EVENT_LOG_FILE, UNRECORDED_DIRECTORY
from utux.workspace.model_calls import ping_model
from utux.workspace.project import init_project
from utux.workspace.staleness import files_in_doubt
from utux.workspace.unrecorded import KeptFile
from utux.workspace.validation import require_valid, validate_project
from utux.workspace.writer import LOCK_FILE, LockState, repair_project_log, unlock_project

app = typer.Typer(
    name="utux",
    help="utux Agent: reliable computational research, from idea to reviewed manuscript.",
    add_completion=False,
)
app.add_typer(gold_app, name="gold")
app.add_typer(mcp_app, name="mcp")
app.add_typer(cache_app, name="cache")
app.add_typer(eval_app, name="eval")


def _print_version(value: bool) -> None:
    if value:
        typer.echo(f"utux {__version__}")
        raise typer.Exit


@app.callback(invoke_without_command=True)
def root(
    ctx: typer.Context,
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            callback=_print_version,
            is_eager=True,
            help="Print the package version and exit.",
        ),
    ] = False,
) -> None:
    """Run the root command; print help when no subcommand is given."""
    if ctx.invoked_subcommand is None:
        typer.echo(ctx.get_help())


@app.command("init")
def init(
    directory: Annotated[
        Path, typer.Argument(help="Directory of the new project. Empty, or not yet there.")
    ],
    budget_usd: Annotated[
        float, typer.Option("--budget-usd", help="Total budget of the project in US dollars.")
    ],
    data_policy: Annotated[
        DataPolicy,
        typer.Option("--data-policy", help="What may be sent to external services."),
    ],
    profile: Annotated[
        str | None, typer.Option("--profile", help="Profile. Default: the schema's default.")
    ] = None,
    domain_pack: Annotated[
        str | None,
        typer.Option("--domain-pack", help="Domain pack. Default: the schema's default."),
    ] = None,
) -> None:
    """Create a new project in DIRECTORY."""
    try:
        project = init_project(
            directory,
            budget_usd=budget_usd,
            data_policy=data_policy,
            profile=profile,
            domain_pack=domain_pack,
        )
    except UtuxError as error:
        typer.echo(f"error: {error}", err=True)
        raise typer.Exit(code=1) from error
    typer.echo(f"Created project in {project}")


@app.command("validate")
def validate(
    directory: Annotated[
        Path, typer.Argument(help="The project directory. Default: the current directory.")
    ] = Path(),
    json_output: Annotated[
        bool, typer.Option("--json", help="Print a machine-readable JSON report.")
    ] = False,
) -> None:
    """Check every contract file of a project and report every problem."""
    report = validate_project(directory)
    if json_output:
        typer.echo(report.to_json(), nl=False)
    else:
        for problem in report.problems:
            typer.echo(problem.message)
        for warning in report.warnings:
            typer.echo(f"warning: {warning.message}")
        if report.newer_schema_version:
            typer.echo(
                "This project was written by a newer version of utux; upgrade utux to work with it."
            )
        if report.valid:
            count = len(report.warnings)
            warnings = f", {count} {'warning' if count == 1 else 'warnings'}" if count else ""
            typer.echo(
                f"The project is valid ({report.files_checked} contract files checked{warnings})."
            )
        else:
            count = len(report.problems)
            typer.echo(f"{count} {'problem' if count == 1 else 'problems'} found.")
    if not report.valid:
        raise typer.Exit(code=1)


log_app = typer.Typer(help="Work with the event log of a project.")
app.add_typer(log_app, name="log")


@log_app.callback()
def log_root() -> None:
    """Work with the event log of a project."""


@log_app.command("repair")
def log_repair(
    directory: Annotated[
        Path, typer.Argument(help="The project directory. Default: the current directory.")
    ] = Path(),
) -> None:
    """Save an incomplete last line of the event log aside and record the repair."""
    try:
        repaired = repair_project_log(directory)
    except UtuxError as error:
        typer.echo(f"error: {error}", err=True)
        raise typer.Exit(code=1) from error
    repairs, changes, removed = repaired.repairs, repaired.changes, repaired.lock_removed
    if removed is not None:
        data = removed.data
        typer.echo(
            f"Removed {LOCK_FILE}, left by process {data['pid']} on {data['host']} "
            f"({data['command']}, since {data['started_at']}), which is no longer running; "
            f"recorded as {removed.event_id}."
        )
    for event in changes.events:
        typer.echo(f"Recorded the change of {event.data['key']} in utux.yaml as {event.event_id}.")
    if not repairs:
        typer.echo(f"nothing to repair: the last line of {EVENT_LOG_FILE} is complete")
        return
    for repair in repairs:
        if repair.interrupted:
            typer.echo(
                f"Completed an interrupted repair: recorded {repair.fragment_file} "
                f"({repair.fragment_bytes} bytes) as {repair.event.event_id}."
            )
        else:
            typer.echo(
                f"Saved the incomplete last line ({repair.fragment_bytes} bytes) "
                f"to {repair.fragment_file}."
            )
            typer.echo(f"The log now ends with {repair.event.event_id}, which records the repair.")


model_app = typer.Typer(help="Work with the models of a project.")
app.add_typer(model_app, name="model")


@model_app.callback()
def model_root() -> None:
    """Work with the models of a project."""


@model_app.command("ping")
def model_ping(
    directory: Annotated[
        Path, typer.Argument(help="The project directory. Default: the current directory.")
    ] = Path(),
    tier: Annotated[Tier, typer.Option("--tier", help="The tier whose model is asked.")] = (
        Tier.LIGHT
    ),
) -> None:
    """Send a fixed short prompt to the model of a tier and print tokens and cost."""
    try:
        ping = ping_model(directory, tier)
    except UtuxError as error:
        typer.echo(f"error: {error}", err=True)
        raise typer.Exit(code=1) from error
    usage = ping.response.usage
    cost = (
        "cost unknown: the provider reported none"
        if ping.response.cost_usd is None
        else f"cost {shown_usd(usd(ping.response.cost_usd))} USD"
    )
    typer.echo(
        f"{ping.response.model} answered through {ping.provider}: "
        f"{_count(usage.tokens_in, 'token')} in, {_count(usage.tokens_out, 'token')} out, {cost}"
    )


def _count(number: int, word: str) -> str:
    return f"{number} {word}" if number == 1 else f"{number} {word}s"


@app.command("cost")
def cost(
    directory: Annotated[
        Path, typer.Argument(help="The project directory. Default: the current directory.")
    ] = Path(),
    as_json: Annotated[bool, typer.Option("--json", help="Print the report as JSON.")] = False,
) -> None:
    """Print the cost of a project against its budget, per stage and per actor."""
    try:
        report = project_cost_report(directory)
    except UtuxError as error:
        typer.echo(f"error: {error}", err=True)
        raise typer.Exit(code=1) from error
    if as_json:
        typer.echo(json.dumps(report.to_json(), indent=2))
        return
    for line in _cost_lines(report):
        typer.echo(line)


OUTSIDE_A_RUN = "outside a run (utux verify, utux model ping)"
"""The label of calls without a stage: `utux verify` is not a workflow run (2026-12-28)."""


def _cost_lines(report: CostReport) -> list[str]:
    total = report.summary.total
    limit = usd(report.budget.total_usd)
    left = (
        "exhausted"
        if total.known_cost_usd >= limit
        else f"{shown_usd(remaining(total, limit))} USD left"
    )
    lines = [
        f"Known cost: {shown_usd(total.known_cost_usd)} USD of a budget of {shown_usd(limit)} USD "
        f"({left})",
        f"Calls: {total.calls} made, {total.refused_calls} refused",
    ]
    if total.local_unbilled_calls:
        lines.append(f"Local, not billed: {_count(total.local_unbilled_calls, 'call')}")
    if total.failed_unbilled_calls:
        lines.append(
            f"Failed, not billed: {_count(total.failed_unbilled_calls, 'call')} "
            "(assumed: the provider rejected them)"
        )
    if total.unknown_cost_calls:
        lines.append(
            f"Unknown cost: {_count(total.unknown_cost_calls, 'call')} to an external provider "
            "reported no cost"
        )
        lines.append(
            "The budget cannot be fully enforced while calls of unknown cost exist: "
            "only the known cost is compared with the budget."
        )
    lines += ["", "Per stage:"]
    stages = report.stages()
    lines += [
        f"  {OUTSIDE_A_RUN if stage is None else stage.value}: {_totals(totals, stage_limit)}"
        for stage, totals, stage_limit in stages
    ] or ["  no calls"]
    lines += ["", "Per actor:"]
    lines += [f"  {actor}: {_totals(totals, None)}" for actor, totals in report.actors()] or [
        "  no calls"
    ]
    return lines


def _totals(totals: CostTotals, limit: Decimal | None) -> str:
    parts = [f"{shown_usd(totals.known_cost_usd)} USD"]
    if limit is not None:
        parts[0] += f" of a budget of {shown_usd(limit)} USD"
        if totals.known_cost_usd >= limit:
            parts.append("exhausted")
    parts.append(_count(totals.calls, "call"))
    if totals.local_unbilled_calls:
        parts.append(f"{totals.local_unbilled_calls} local, not billed")
    if totals.failed_unbilled_calls:
        parts.append(f"{totals.failed_unbilled_calls} failed, not billed")
    if totals.unknown_cost_calls:
        parts.append(f"{totals.unknown_cost_calls} of unknown cost")
    if totals.refused_calls:
        parts.append(f"{totals.refused_calls} refused")
    return ", ".join(parts)


schema_app = typer.Typer(help="Work with the schemas of the file contracts.")
app.add_typer(schema_app, name="schema")


@schema_app.callback()
def schema_root() -> None:
    """Work with the schemas of the file contracts."""


@schema_app.command("export")
def schema_export(
    directory: Annotated[
        Path, typer.Argument(help="Directory to write the JSON Schema files into.")
    ],
) -> None:
    """Write one JSON Schema file per file contract into DIRECTORY."""
    try:
        written = export_json_schemas(directory)
    except SchemaExportError as error:
        typer.echo(f"error: {error}", err=True)
        raise typer.Exit(code=1) from error
    for path in written:
        typer.echo(str(path))


def main() -> None:
    """Entry point of the `utux` console script."""
    app()


image_app = typer.Typer(help="Build the container image of a pack.")
app.add_typer(image_app, name="image")


@image_app.callback()
def image_root() -> None:
    """Build the container image of a pack."""


@image_app.command("build")
def image_build(
    directory: Annotated[
        Path,
        typer.Argument(help="The pack's image directory. Default: packs/generic/image."),
    ] = Path("packs/generic/image"),
    docker: Annotated[str, typer.Option("--docker", help="The docker command.")] = "docker",
) -> None:
    """Build a pack's image and record its id in digest.txt beside the Dockerfile."""
    try:
        image_id = build_image(directory, docker=docker)
    except UtuxError as error:
        typer.echo(f"error: {error}", err=True)
        raise typer.Exit(code=1) from error
    typer.echo(f"Built {image_id}")
    typer.echo(f"Recorded it in {directory / DIGEST_FILE}; commit that file.")


# Runs (M1-14). Each command refuses a project that fails utux validate.


def _fail(error: UtuxError, hint: str | None = None) -> typer.Exit:
    typer.echo(f"error: {error}", err=True)
    if hint is not None:
        typer.echo(hint, err=True)
    return typer.Exit(code=1)


PAUSED_EXIT_STATUS = 3
"""The exit status of `utux run` when the run paused for an approval."""


def _spend(directory: Path) -> str:
    return _cost_lines(project_cost_report(directory))[0]


@app.command("run")
def run(
    directory: Annotated[
        Path, typer.Argument(help="The project directory. Default: the current directory.")
    ] = Path(),
    from_stage: Annotated[
        str | None,
        typer.Option(
            "--from",
            help="Start a new run at this stage: ideation, literature, methodology, "
            "implementation, experiment or writing.",
        ),
    ] = None,
    to_stage: Annotated[
        str | None,
        typer.Option("--to", help="Stop after this stage; a later utux run continues."),
    ] = None,
    by: Annotated[
        str | None,
        typer.Option(
            "--by",
            help="Your id, recorded as human:<id> on files you supplied by hand. "
            "Default: your login name.",
        ),
    ] = None,
    supplied: Annotated[
        list[str] | None,
        typer.Option(
            "--supplied",
            metavar="PATH",
            help="Confirm that this file is yours, when an interrupted stage may have written "
            "it, and start a new run. Repeat it for each file.",
        ),
    ] = None,
) -> None:
    """Resume the last run if it is unfinished, else start a new one."""
    try:
        require_valid(directory, "run")
        start = None if from_stage is None else run_stage(from_stage, "--from")
        stop = None if to_stage is None else run_stage(to_stage, "--to")
        services = dataclasses.replace(
            services_for_run(directory),
            start_shown=_show_start,
            early_shown=partial(_show_early, directory),
            record_shown=_show_record,
            replacing_shown=partial(_show_replacing, directory),
            file_kept_shown=_show_kept,
            novelty_shown=_show_novelty,
            claims_shown=partial(_show_claims, directory),
            route_shown=typer.echo,
            estimate_shown=_show_stage_estimate,
        )
        outcome = run_or_resume(
            directory,
            services,
            from_stage=start,
            to_stage=stop,
            supplied=tuple(supplied or ()),
            supplied_by=_login_name() if by is None else by,
        )
    except RunPausedError as paused:
        typer.echo(f"Run paused: {paused}.")
        typer.echo(
            f"Answer it with: utux approve {directory} {paused.approval_id} "
            "approve|reject|edit [--feedback TEXT]"
        )
        typer.echo(_spend(directory))
        raise typer.Exit(code=PAUSED_EXIT_STATUS) from None
    except RunRejectedError as error:
        raise _fail(error, f"Start a new run with: utux run {directory} --from STAGE") from error
    except UtuxError as error:
        raise _fail(error) from error
    if outcome.finished:
        records = _count(len(outcome.results), "result record")
        typer.echo(f"Run {outcome.run_id} finished, with {records}.")
    else:
        typer.echo(
            f"Run {outcome.run_id} stopped after {to_stage}, as --to asked; "
            f"utux run {directory} continues it."
        )
    typer.echo(_spend(directory))


def _login_name() -> str | None:
    """The login name, or None if it cannot be read; a run asks for --by if it needs one."""
    try:
        return getpass.getuser()
    except (OSError, KeyError):
        return None


def _show_claims(directory: Path, lines: list[str]) -> None:
    if not lines:
        typer.echo("Verification is off in utux.yaml: no claim was checked.")
        return
    for line in lines:
        typer.echo(line)
    typer.echo(
        f"See verification.md and conclusions.md. Accept or change a claim with: "
        f"utux review {directory} CLAIM STATUS"
    )


def _show_start(start: RunStart) -> None:
    entry = "none, as --from was given" if start.entry_stage is None else start.entry_stage.value
    typer.echo(f"First stage: {start.first_stage.value} (entry stage: {entry}).")
    for stage in start.skipped:
        if stage in NOT_RUN:
            typer.echo(f"Not run: {stage.value}: {NOT_RUN[stage]}.")
        else:
            typer.echo(f"Not run: {stage.value}: its current files are used.")
    for file in start.supplied:
        typer.echo(f"Recorded as {start.actor}: {file.path} ({file.artifact_id})")
    for path in start.unattributed:
        typer.echo(
            f"Not recorded as yours: {path}; an interrupted stage may have written it, and "
            f"this run replaces it, after copying it to {UNRECORDED_DIRECTORY}/."
        )


_SOURCE_NAMES = {"openalex": "OpenAlex", "arxiv": "arXiv", "crossref": "Crossref"}


def _show_early(directory: Path, early: EarlyStages) -> None:
    """Where the searches of stages 1 and 2 go, what they may cost, and how to skip them."""
    if early.searched:
        searched = " and ".join(_SOURCE_NAMES.get(n, n) for n in early.searched)
        line = f"Stage 2 will send search queries, written from your files, to {searched}"
        if early.resolved:
            resolved = " and ".join(_SOURCE_NAMES.get(n, n) for n in early.resolved)
            line += f", and ask {resolved} about the works found, by DOI"
        typer.echo(f"{line}.")
    elif early.local_only:
        typer.echo("The data policy local_only allows no search: novelty will not be checked.")
    names = " and ".join(stage.value for stage in early.stages)
    typer.echo(
        f"Estimate of {names}: up to {_count(early.calls, 'model call')}, at most "
        f"{early.upper_calls} with re-asks and escalations "
        f"({_price(early.usd, early.upper_usd, early.unknown_models)}). This is an estimate."
    )
    typer.echo(f"To skip stages 1 and 2, run: utux run {directory} --from methodology")


_CHANGED_FILES_SHOWN = 5
"""How many changed files are printed; the run record names them all."""


def _show_record(record: RunRecord) -> None:
    code = record.code
    if code.commit is None:
        state = "not from a git checkout"
    elif code.tree_clean:
        state = f"commit {code.commit[:12]}, clean"
    else:
        shown = ", ".join(code.changed_files[:_CHANGED_FILES_SHOWN])
        more = len(code.changed_files) - _CHANGED_FILES_SHOWN
        rest = f" and {more} more" if more > 0 else ""
        state = f"commit {code.commit[:12]}, not clean: {shown}{rest} changed"
    typer.echo(
        f"Code: utux {code.utux_version}, {state}. "
        f"Recorded in {RUN_RECORDS_DIRECTORY}/{record.run_id}.json."
    )


def _show_replacing(directory: Path, file: ReplacedFile) -> None:
    line = (
        f"{file.path} has no record of its content, and the {file.stage.value} stage of this "
        f"run will replace it, after copying it to {UNRECORDED_DIRECTORY}/."
    )
    if file.use_from is not None:
        confirm = f" --supplied {file.path}" if file.in_doubt else ""
        line += (
            " To use your file instead, stop this command and run: "
            f"utux run {directory} --from {file.use_from.value}{confirm}"
        )
    typer.echo(line)


def _show_doubts(directory: Path) -> None:
    """One line for each file in doubt, which the command left as it is."""
    for doubt in files_in_doubt(directory):
        typer.echo(f"Not recorded: {doubt}; {doubt.remedy(directory)}.")


def _show_kept(file: KeptFile) -> None:
    typer.echo(f"Kept: {file.path} as {file.kept_path} ({file.content_hash})")


def _show_novelty(text: str) -> None:
    typer.echo(f"Novelty: {text}")


def _price(usd: Decimal | None, upper_usd: Decimal | None, unknown: tuple[str, ...]) -> str:
    if usd is None or upper_usd is None:
        return "unknown price for " + ", ".join(unknown)
    return (
        f"about {shown_usd(usd)} USD, at most {shown_usd(upper_usd)} USD, "
        "from the mean cost of past calls"
    )


def _show_stage_estimate(estimate: StageEstimate) -> None:
    price = _price(estimate.usd, estimate.upper_usd, estimate.unknown_models)
    typer.echo(
        f"Estimate before {estimate.stage.value} ({estimate.role}): "
        f"{_count(estimate.calls, 'model call')}, at most "
        f"{estimate.upper_calls} with re-asks and escalations, starting on {estimate.model} "
        f"({price}). This is an estimate."
    )


def _approve_arguments(arguments: list[str]) -> tuple[Path, str, Decision]:
    if len(arguments) == 2:
        directory, (approval_id, decision) = Path(), arguments
    elif len(arguments) == 3:
        directory, approval_id, decision = Path(arguments[0]), arguments[1], arguments[2]
    else:
        raise typer.BadParameter(
            "give the approval id and the decision, after the project directory if it is "
            "not the current one"
        )
    try:
        return directory, approval_id, Decision(decision)
    except ValueError:
        raise typer.BadParameter(
            f"{decision!r} is not a decision; give approve, reject or edit"
        ) from None


@app.command("approve")
def approve(
    arguments: Annotated[
        list[str],
        typer.Argument(
            metavar="[DIR] APPROVAL_ID approve|reject|edit",
            help="The project directory (default: the current one), the request and the decision.",
            show_default=False,
        ),
    ],
    feedback: Annotated[
        str | None, typer.Option("--feedback", help="Your remarks; required for reject.")
    ] = None,
    by: Annotated[
        str | None,
        typer.Option("--by", help="Your id, recorded as human:<id>. Default: your login name."),
    ] = None,
) -> None:
    """Answer an approval request: approve, reject (with feedback) or edit.

    For edit, save your change to the file first; the answer names the saved
    file as the next version, which the run takes when it resumes.
    """
    directory, approval_id, decision = _approve_arguments(arguments)
    try:
        require_valid(directory, "approve")
        person = by
        if person is None:
            try:
                person = getpass.getuser()
            except (OSError, KeyError) as error:
                raise ApprovalAnswerError(
                    "your login name cannot be read; give your id with --by"
                ) from error
        answer = answer_approval(directory, approval_id, decision, person=person, feedback=feedback)
    except UtuxError as error:
        raise _fail(error) from error
    response = answer.response
    typer.echo(f"Wrote {answer.path}: {response.decision.value} by {response.answered_by}.")
    typer.echo(
        f"Recorded you as {response.answered_by}. This id stays in the project and is shared "
        "through git; set it with --by."
    )
    if response.edited_artifact_id is not None:
        typer.echo(
            f"It names your saved file as {response.edited_artifact_id} "
            f"({response.edited_content_hash})."
        )
    typer.echo(f"utux run {directory} takes the answer and continues the run.")
    _show_doubts(directory)


def _limits(limits: ExecutionLimits) -> str:
    def limit(name: str, value: float | None, unit: str = "") -> str:
        return f"{name} not set" if value is None else f"{name} {value:g}{unit}"

    return ", ".join(
        [
            limit("cpus", limits.cpus),
            limit("memory", limits.memory_mb, " MB"),
            limit("gpus", limits.gpus),
            limit("disk", limits.disk_mb, " MB"),
            limit("processes", limits.max_processes),
            limit("output", limits.output_mb, " MB"),
            limit("timeout", limits.timeout_seconds, " s"),
        ]
    )


_STATE_TEXT = {
    RunState.RUNNING: "running",
    RunState.PAUSED: "paused at {waiting}, waiting for an answer",
    RunState.ANSWERED: "paused at {waiting}, which is answered; utux run continues",
    RunState.STOPPED: (
        "stopped: {waiting} was rejected; start a new run with utux run --from STAGE"
    ),
    RunState.UNFINISHED: "not finished; utux run continues it",
    RunState.FINISHED: "finished",
}


def _lock_line(lock: LockState) -> str:
    holder = lock.holder
    if not lock.exists:
        return "Lock: not held"
    if holder is None:
        return f"Lock: {LOCK_FILE} exists but cannot be read"
    if lock.running is None:
        return f"Lock: held by {holder.describe()}; that host cannot be checked from here"
    if not lock.running:
        return (
            f"Lock: left by {holder.describe()}, which is no longer running; check the "
            "project with utux validate, then remove the lock with utux unlock"
        )
    if holder.command == "run":
        return f"Lock: held by the run, {holder.describe()}"
    return f"Lock: held by {holder.describe()}"


def _status_lines(status: ProjectStatus) -> list[str]:
    run = status.run
    if run is None:
        lines = ["No workflow run yet."]
    else:
        commits = "on" if run.commits else "off"
        state = _STATE_TEXT[run.state].format(waiting=run.waiting_for)
        if run.last_error is not None:
            trace = "" if run.last_error_trace is None else f"; trace {run.last_error_trace}"
            state += f" (its last event is an error: {run.last_error}{trace})"
        lines = [f"Run {run.run_id} ({run.mode} mode, commits {commits}): {state}"]
        if run.node is None or run.stage is None:
            lines.append("Stage: none started")
        else:
            ended = "finished" if run.node_finished else "started, not finished"
            lines.append(f"Stage: {run.stage.value} (node {run.node}, {ended})")
        lines += run.route_backs
    lines.append("Pending approvals:" if status.pending else "Pending approvals: none")
    for pending in status.pending:
        request = pending.request
        answered = " (answered; taken when the run resumes)" if pending.answered else ""
        if request.kind is ApprovalKind.ARTIFACT:
            assert request.gate is not None
            lines.append(
                f"  {pending.approval_id}: {request.gate.value} gate, {request.path} "
                f"({request.artifact_id}, {request.content_hash}){answered}"
            )
        elif request.kind is ApprovalKind.IDEA_FINDING:
            lines.append(
                f"  {pending.approval_id}: idea finding {request.finding}, {request.path} "
                f"({request.artifact_id}, {request.content_hash}){answered}"
            )
            lines += [f"    {line}" for line in str(request.question).splitlines() if line]
        else:
            stage = request.stage.value if request.stage is not None else "none"
            lines.append(
                f"  {pending.approval_id}: {request.kind.value}, stage {stage}, refused event "
                f"{request.refused_event_id}{answered}"
            )
        # The route backs are above, with the run.
        lines += [f"    {n}" for n in (request.note or "").splitlines() if n and n not in lines]
        if request.execution is not None:
            execution = request.execution
            lines += [
                f"    command: {' '.join(execution.command)}",
                f"    image: {execution.image_digest}",
                f"    read-only paths: {', '.join(execution.read_only_paths) or 'none'}",
                f"    limits: {_limits(execution.limits)}",
            ]
    last = status.last_execution
    if last is not None:
        ended = "no exit status" if last.exit_status is None else f"exit status {last.exit_status}"
        stopped = "" if last.stopped_by is None else f", stopped by {last.stopped_by.value}"
        lines.append(f"Last execution: {last.run_id}, {ended}{stopped}")
        note = last.note()
        if note is not None:
            lines.append(f"  Note: {note}.")
    if status.novelty is not None:
        lines.append(f"Novelty of {status.novelty}")
    lines += _stale_lines(status.stale)
    lines += [f"Warning: {doubt}." for doubt in status.in_doubt]
    lines.append(_last_verification_line(status))
    lines += _claim_lines(status.claims, status.waiting)
    lines.append(_cost_lines(status.cost)[0])
    lines.append(_lock_line(status.lock))
    return lines


WAITING_TEXT_LENGTH = 80
"""The most characters of a claim's text shown in a list of claims."""


def _stale_lines(stale: Sequence[ArtifactMetadata]) -> list[str]:
    if not stale:
        return ["Stale artifacts: none"]
    return [f"Stale artifacts: {len(stale)}"] + [
        f"  {s.artifact_id}: {s.path} (re-run its stage, or utux accept {s.artifact_id})"
        for s in stale
    ]


def _last_verification_line(status: ProjectStatus) -> str:
    if status.last_checked_at is None:
        return "Last verification: none"
    claims = _count(sum(status.claims.values()), "claim")
    return (
        f"Last verification: {status.last_checked_at}, {claims}, "
        f"{len(status.waiting)} waiting for review"
    )


def _claim_lines(
    counts: Mapping[ClaimStatus, int], waiting: Sequence[ClaimLedgerEntry]
) -> list[str]:
    shown = [f"{n} {status.value}" for status, n in counts.items() if n]
    lines = [f"Claims: {', '.join(shown) or 'none'}"]
    lines.append(f"Waiting for human review: {len(waiting)}")
    for entry in waiting:
        text = " ".join(entry.text.split())
        if len(text) > WAITING_TEXT_LENGTH:
            text = text[:WAITING_TEXT_LENGTH].rstrip() + " [...]"
        lines.append(f"  {entry.id}: {text}")
    return lines


@app.command("status")
def status(
    directory: Annotated[
        Path, typer.Argument(help="The project directory. Default: the current directory.")
    ] = Path(),
) -> None:
    """Show the last run, pending approvals, spend against budget and the lock."""
    try:
        require_valid(directory, "status")
        report = project_status(directory)
    except UtuxError as error:
        raise _fail(error) from error
    for line in _status_lines(report):
        typer.echo(line)


@app.command("accept")
def accept(
    artifact_id: Annotated[str, typer.Argument(help="The stale artifact version, e.g. code-v001.")],
    directory: Annotated[
        Path, typer.Argument(help="The project directory. Default: the current directory.")
    ] = Path(),
    by: Annotated[
        str | None,
        typer.Option("--by", help="Your id, recorded as human:<id>. Default: your login name."),
    ] = None,
) -> None:
    """Re-accept one stale artifact version as a person; nothing built from it changes."""
    from utux.workspace.staleness import accept_artifact

    try:
        require_valid(directory, "accept")
        person = by
        if person is None:
            try:
                person = getpass.getuser()
            except (OSError, KeyError) as error:
                raise ArtifactAcceptError(
                    "your login name cannot be read; give your id with --by"
                ) from error
        accepted = accept_artifact(directory, artifact_id, person=person)
    except UtuxError as error:
        raise _fail(error) from error
    typer.echo(
        f"{accepted.artifact_id} ({accepted.path}) is valid again, accepted by human:{person}. "
        "What was built from it is unchanged."
    )
    _show_doubts(directory)


@app.command("unlock")
def unlock(
    directory: Annotated[
        Path, typer.Argument(help="The project directory. Default: the current directory.")
    ] = Path(),
) -> None:
    """Remove a project lock left by a process on this host that is no longer running."""
    try:
        require_valid(directory, "unlock")
        event = unlock_project(directory)
    except UtuxError as error:
        raise _fail(error) from error
    data = event.data
    typer.echo(
        f"Removed {LOCK_FILE}, left by process {data['pid']} on {data['host']} "
        f"({data['command']}, since {data['started_at']}); recorded as {event.event_id}."
    )


@app.command("verify")
def verify(
    directory: Annotated[
        Path, typer.Argument(help="The project directory. Default: the current directory.")
    ] = Path(),
    document: Annotated[
        Path | None,
        typer.Option("--document", help="A Markdown document to check; needs --bib."),
    ] = None,
    bib: Annotated[
        Path | None,
        typer.Option("--bib", help="The BibTeX bibliography of --document."),
    ] = None,
) -> None:
    """Check the claims and numbers of results.md, or of a document, and write verification.md.

    Exits 1 when a claim is contradicted or the check is incomplete.
    """
    if (document is None) != (bib is None):
        raise typer.BadParameter("--document and --bib go together; give both or neither")
    from utux.verification import verify as verifying

    try:
        require_valid(directory, "verify")
        caller, sources = verifying.verify_services(directory)
        result = verifying.verify_project(directory, caller, sources, document=document, bib=bib)
    except UtuxError as error:
        raise _fail(error) from error
    if result.disabled:
        typer.echo("Verification is disabled in utux.yaml; no claim was checked.")
        typer.echo(f"Wrote {directory / verifying.REPORT_FILE}.")
        return
    estimate = result.estimate
    if estimate is not None:
        price = (
            "unknown price for " + ", ".join(estimate.unknown_models)
            if estimate.usd is None
            else f"about {shown_usd(estimate.usd)} USD from the mean cost of past calls"
        )
        typer.echo(f"Estimated model calls: {estimate.calls} ({price}). This is an estimate.")
        upper = (
            " (unknown price)"
            if estimate.upper_usd is None
            else f", about {shown_usd(estimate.upper_usd)} USD"
        )
        typer.echo(
            f"Upper bound, assuming one re-ask per step: {estimate.upper_calls} model calls"
            f"{upper}. The budget check uses the estimate."
        )
    if result.run is not None:
        for line in result.run.summary_lines():
            typer.echo(line)
    else:
        typer.echo("Result: complete" if not result.blocked else "Result: blocked")
    shown = [f"{n} {status.value}" for status, n in result.counts.items() if n]
    typer.echo(f"Claims: {', '.join(shown) or 'none'}")
    typer.echo(f"Waiting for human review: {len(result.waiting)}")
    if result.retracted:
        typer.echo(f"Retracted works cited: {', '.join(r.key for r in result.retracted)}")
    if result.blocked:
        typer.echo("A number does not match its result record: the text is blocked.")
    typer.echo(f"Wrote {directory / verifying.REPORT_FILE}.")
    contradicted = result.counts.get(ClaimStatus.CONTRADICTED, 0)
    incomplete = result.run is not None and result.run.result == "incomplete"
    if contradicted or incomplete or result.blocked:
        raise typer.Exit(code=1)


@app.command("review")
def review(
    arguments: Annotated[
        list[str],
        typer.Argument(
            metavar="[DIR] CLAIM_ID STATUS",
            help="The project directory (default: the current one), the claim and your verdict.",
            show_default=False,
        ),
    ],
    note: Annotated[str | None, typer.Option("--note", help="Your remarks.")] = None,
    by: Annotated[
        str | None,
        typer.Option("--by", help="Your id, recorded as human:<id>. Default: your login name."),
    ] = None,
) -> None:
    """Set a claim's final status as a person; the machine's verdict is kept beside it."""
    if len(arguments) == 2:
        directory, claim_id, decision = Path(), arguments[0], arguments[1]
    elif len(arguments) == 3:
        directory, claim_id, decision = Path(arguments[0]), arguments[1], arguments[2]
    else:
        raise typer.BadParameter("give [DIR] CLAIM_ID STATUS")
    # The verdicts the plan names (M2-16); `unverified` is what the machine
    # says when it could not check, not a person's verdict.
    verdicts = {s.value: s for s in ClaimStatus if s is not ClaimStatus.UNVERIFIED}
    if decision not in verdicts:
        raise typer.BadParameter(
            f"{decision!r} is not a verdict; give one of {', '.join(verdicts)}"
        )
    status = verdicts[decision]
    from utux.verification.review import review_claim

    try:
        require_valid(directory, "review")
        person = by
        if person is None:
            try:
                person = getpass.getuser()
            except (OSError, KeyError) as error:
                raise ClaimReviewError(
                    "your login name cannot be read; give your id with --by"
                ) from error
        entry = review_claim(directory, claim_id, status, note=note, person=person)
    except UtuxError as error:
        raise _fail(error) from error
    assert entry.human is not None
    typer.echo(
        f"{entry.id}: {entry.status.value} by {entry.human.reviewer} "
        f"(the machine said {entry.human.machine_status.value}, "
        f"confidence {entry.confidence.value})."
    )
    typer.echo(
        f"Recorded you as {entry.human.reviewer}. This id stays in the project and is shared "
        "through git; set it with --by."
    )
    _show_doubts(directory)
