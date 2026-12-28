"""Where a run starts: the entry modes, and files a person supplies (M3-06).

**The entry stage** is what the project's files ask for (specification,
section 3). `inputs/question.md` and `inputs/data.md` start at ideation and
`inputs/hypothesis.md`, alone or with them, at the literature review. A file
of a stage that a person supplied by hand, such as `method.md`, starts the
run at the stage after the one that owns it; the latest such file in stage
order wins, whatever the files' times.

**The first stage** is the one that runs first: the `--from` of the person,
else the entry stage, else, while stages 1 and 2 are not built (M3-09), the
methodology.

**Supplied files.** A stage's file without a sidecar was not recorded by a
stage. It is the person's, unless an interrupted stage may have left it: a
stage moves its files into place before their sidecars. So a file is never
attributed when the last run is not finished, or when the stage that owns it
started and did not end.

This module decides; `utux.core.workflow` records.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from utux.errors import RunRefusedError
from utux.schemas.artifact_metadata import ArtifactMetadata
from utux.schemas.common import Stage
from utux.schemas.event import Event, EventStatus, EventType
from utux.workspace.staleness import EDITED_BY, is_person_id, sidecars

QUESTION_FILE = "inputs/question.md"
HYPOTHESIS_FILE = "inputs/hypothesis.md"
DATA_FILE = "inputs/data.md"

STAGES = tuple(Stage)
"""The six stages, in order."""

NOT_BUILT = (Stage.IDEATION, Stage.LITERATURE)
"""The stages before the first one a run has, until M3-09."""

NOT_RUN = {
    Stage.IDEATION: (
        "no candidate ideas are compared, and feasibility against the data is not checked"
    ),
    Stage.LITERATURE: "novelty is not tested",
}
"""What a run goes without when a stage that is not built is skipped."""


@dataclass(frozen=True)
class StageFile:
    """A file a person may supply in place of a stage.

    Attributes:
        path: Where it is in the project.
        name: The name of its artifact versions.
        stage: The stage that owns it.
    """

    path: str
    name: str
    stage: Stage


STAGE_FILES = (
    StageFile("idea.md", "idea", Stage.IDEATION),
    StageFile("literature.md", "literature", Stage.LITERATURE),
    StageFile("method.md", "method", Stage.METHODOLOGY),
    StageFile("code/main.py", "code", Stage.IMPLEMENTATION),
)
"""The files a person may supply, in stage order."""

_NEEDS = {
    Stage.IMPLEMENTATION: ("method.md",),
    Stage.EXPERIMENT: ("method.md", "code/main.py"),
}
"""The files a run needs from the stages before its first one."""


@dataclass(frozen=True)
class RunStart:
    """Where a new run starts, shown before it does.

    Attributes:
        entry_stage: The stage the project's files ask for, or None when
            they name none and `--from` was given.
        first_stage: The stage that runs first.
        skipped: The stages from the entry stage up to the first, not run.
        supplied: The files recorded as the person's, in stage order.
        unattributed: Files without a sidecar that an interrupted stage may
            have left. The run writes them again, so they are not recorded.
        actor: `human:<id>` of the supplied files, or None without any.
    """

    entry_stage: Stage | None
    first_stage: Stage
    skipped: tuple[Stage, ...]
    supplied: tuple[StageFile, ...]
    unattributed: tuple[str, ...]
    actor: str | None


def _versions(project: Path) -> dict[str, list[ArtifactMetadata]]:
    found: dict[str, list[ArtifactMetadata]] = {}
    for sidecar in sidecars(project):
        found.setdefault(sidecar.path, []).append(sidecar)
    return found


def _stage_open(events: Sequence[Event], stage: Stage) -> bool:
    """Whether the stage's last start, in any run, has no end after it."""
    is_open = False
    for event in events:
        if event.stage is stage and event.type is EventType.STAGE_START:
            is_open = True
        elif event.stage is stage and event.type is EventType.STAGE_END:
            is_open = False
    return is_open


def last_run(events: Sequence[Event]) -> str | None:
    """The id of the last run that started, or None."""
    started = [
        e.event_id for e in events if e.type is EventType.RUN_STARTED and e.status is EventStatus.OK
    ]
    return started[-1] if started else None


def _entry_of_inputs(project: Path) -> Stage | None:
    if (project / HYPOTHESIS_FILE).is_file():
        # The idea exists; a question or data beside it is context.
        return Stage.LITERATURE
    if (project / QUESTION_FILE).is_file() or (project / DATA_FILE).is_file():
        return Stage.IDEATION
    return None


def _actor(person: str | None, files: Sequence[StageFile]) -> str:
    names = ", ".join(f.path for f in files)
    if person is None:
        raise RunRefusedError(
            f"{names} has no record, so it is recorded as yours: give your id with --by"
        )
    actor = f"human:{person}"
    if not is_person_id(person) or actor == EDITED_BY:
        raise RunRefusedError(
            f"{names} cannot be recorded as supplied by {person!r}: give your own id of "
            "lower-case letters, digits, _, . and -, with --by"
        )
    return actor


def plan_start(
    project: Path,
    events: Sequence[Event],
    *,
    from_stage: Stage | None,
    last_run_finished: bool,
    person: str | None,
) -> RunStart:
    """Decide where a new run starts and which files it records as a person's.

    Args:
        project: The project directory.
        events: The project's events.
        from_stage: The stage given with `--from`, which wins, or None.
        last_run_finished: Whether the last run finished; True without one.
        person: The id for supplied files, needed only if there are any.

    Raises:
        RunRefusedError: There is nothing to start from; a file the run
            would read may have been left by an interrupted stage; a file a
            stage needs is missing; or the person's id is missing or cannot
            be recorded. Nothing is written.
    """
    versions = _versions(project)
    supplied: list[StageFile] = []
    unsafe: list[StageFile] = []
    # Files that decide the entry: supplied now, or in an earlier run and
    # written by no stage since.
    by_hand: list[StageFile] = []
    for file in STAGE_FILES:
        if not (project / file.path).is_file():
            continue
        recorded = versions.get(file.path, [])
        if recorded:
            if all(s.created_by.startswith("human:") for s in recorded):
                by_hand.append(file)
        elif not last_run_finished or _stage_open(events, file.stage):
            unsafe.append(file)
        else:
            supplied.append(file)
            by_hand.append(file)

    entry = _entry_of_inputs(project)
    if by_hand:
        entry = STAGES[STAGES.index(by_hand[-1].stage) + 1]
    first = from_stage
    if first is None:
        first = Stage.METHODOLOGY if entry is None or entry in NOT_BUILT else entry
    position = STAGES.index(first)
    # Without --from an unsafe file could decide the entry, so any is refused;
    # with it, only one the run would read rather than write again.
    refused = [f for f in unsafe if from_stage is None or STAGES.index(f.stage) < position]
    if refused:
        file = refused[0]
        again = "" if file.stage in NOT_BUILT else f"run from {file.stage.value} with --from, "
        raise RunRefusedError(
            f"{file.path} has no record, and the last run was interrupted or is not finished, "
            "so a stage may have written it and it is not recorded as yours; remove it, "
            f"{again}or finish the last run with utux run"
        )
    if entry is None and from_stage in (None, Stage.METHODOLOGY):
        raise RunRefusedError(
            f"there is nothing to start from: write {QUESTION_FILE}, {HYPOTHESIS_FILE} or "
            f"{DATA_FILE}, or supply a stage's file such as method.md"
        )
    for path in _NEEDS.get(first, ()):
        if not (project / path).is_file():
            raise RunRefusedError(
                f"the run would start at the {first.value} stage, which needs {path}, and "
                "there is none; supply it, or run from an earlier stage with --from"
            )
    skipped: tuple[Stage, ...] = ()
    if entry is not None:
        skipped = STAGES[STAGES.index(entry) : position]
    return RunStart(
        entry_stage=entry,
        first_stage=first,
        skipped=skipped,
        supplied=tuple(supplied),
        unattributed=tuple(f.path for f in unsafe),
        actor=_actor(person, supplied) if supplied else None,
    )
