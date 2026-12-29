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
stage moves its files into place before their sidecars. Such a file is in
doubt while the last start of the stage that owns it, in any run, has no end,
since a stage logs its start before it writes and its end after the move. It
is then the person's only if they confirm it by name with `--supplied`, which
is logged with the reason for the doubt.

This module decides; `utux.core.workflow` records.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from utux.errors import RunRefusedError
from utux.schemas.artifact_metadata import ArtifactMetadata
from utux.schemas.common import Stage
from utux.schemas.event import Event, EventType
from utux.workspace.layout import UNRECORDED_DIRECTORY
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
class Doubt:
    """Why a file may not be the person's: a stage that started and did not end.

    Attributes:
        file: The file.
        run_id: The run of the open stage, the one that owns the file.
    """

    file: StageFile
    run_id: str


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
        confirmed: The supplied files that were in doubt and that the person
            confirmed with `--supplied`.
        actor: `human:<id>` of the supplied files, or None without any.
    """

    entry_stage: Stage | None
    first_stage: Stage
    skipped: tuple[Stage, ...]
    supplied: tuple[StageFile, ...]
    unattributed: tuple[str, ...]
    confirmed: tuple[Doubt, ...]
    actor: str | None


def _versions(project: Path) -> dict[str, list[ArtifactMetadata]]:
    found: dict[str, list[ArtifactMetadata]] = {}
    for sidecar in sidecars(project):
        found.setdefault(sidecar.path, []).append(sidecar)
    return found


def open_run(events: Sequence[Event], stage: Stage) -> str | None:
    """The run of the stage's last start, in any run, if it has no end; else None."""
    run: str | None = None
    for event in events:
        if event.stage is stage and event.type is EventType.STAGE_START:
            run = event.run_id
        elif event.stage is stage and event.type is EventType.STAGE_END:
            run = None
    return run


def files_in_doubt(project: Path, events: Sequence[Event]) -> tuple[Doubt, ...]:
    """The files without a sidecar that an interrupted stage may have written."""
    recorded = {s.path for s in sidecars(project)}
    return tuple(
        Doubt(file, run)
        for file in STAGE_FILES
        if file.path not in recorded
        and (project / file.path).is_file()
        and (run := open_run(events, file.stage)) is not None
    )


def _check_supplied(project: Path, paths: Sequence[str], doubts: Sequence[Doubt]) -> None:
    """Refuse a `--supplied` path that is not a file in doubt."""
    names = [file.path for file in STAGE_FILES]
    for path in paths:
        if path not in names:
            raise RunRefusedError(
                f"--supplied {path}: it takes one of the files {', '.join(names)}"
            )
        if not (project / path).is_file():
            raise RunRefusedError(f"--supplied {path}: the file does not exist")
        if path not in {doubt.file.path for doubt in doubts}:
            raise RunRefusedError(
                f"--supplied {path}: the file is not in doubt; run without --supplied, and it "
                "is recorded as yours if it has no record, or as an edit if it changed"
            )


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
    supplied: Sequence[str],
    person: str | None,
) -> RunStart:
    """Decide where a new run starts and which files it records as a person's.

    Args:
        project: The project directory.
        events: The project's events.
        from_stage: The stage given with `--from`, which wins, or None.
        supplied: The paths the person confirmed with `--supplied`.
        person: The id for supplied files, needed only if there are any.

    Raises:
        RunRefusedError: There is nothing to start from; a file the run
            would read may have been left by an interrupted stage; a file a
            stage needs is missing; a path of `supplied` is not a file in
            doubt; or the person's id is missing or cannot
            be recorded. Nothing is written.
    """
    versions = _versions(project)
    doubts = files_in_doubt(project, events)
    _check_supplied(project, supplied, doubts)
    confirmed = tuple(d for d in doubts if d.file.path in supplied)
    unsafe = [d for d in doubts if d not in confirmed]
    in_doubt = {d.file.path for d in unsafe}
    persons: list[StageFile] = []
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
        elif file.path not in in_doubt:
            persons.append(file)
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
    refused = [d for d in unsafe if from_stage is None or STAGES.index(d.file.stage) < position]
    if refused:
        file = refused[0].file
        raise RunRefusedError(
            f"{file.path} has no record, and the {file.stage.value} stage of run "
            f"{refused[0].run_id} started and did not end, so it may have written the file. If "
            f"the file is yours, add --supplied {file.path}; if not, remove it. Or run from "
            f"{file.stage.value} with --from, or finish the last run with utux run: both "
            f"replace the file, after copying it to {UNRECORDED_DIRECTORY}/<run id>/{file.path}"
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
        supplied=tuple(persons),
        unattributed=tuple(d.file.path for d in unsafe),
        confirmed=confirmed,
        actor=_actor(person, persons) if persons else None,
    )
