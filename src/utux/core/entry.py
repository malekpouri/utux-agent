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
stage. It is the person's, unless it is in doubt: an interrupted stage may
have left it (`utux.workspace.staleness.files_in_doubt`). It is then the
person's only if they confirm it by name with `--supplied`, which is logged
with the reason for the doubt. A file in doubt over an older version is
confirmed the same way, as a version built from that one.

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
from utux.workspace.staleness import (
    EDITED_BY,
    SUPPLIABLE,
    Doubt,
    files_in_doubt,
    is_person_id,
    sidecars,
)

QUESTION_FILE = "inputs/question.md"
HYPOTHESIS_FILE = "inputs/hypothesis.md"
DATA_FILE = "inputs/data.md"

STAGES = tuple(Stage)
"""The six stages, in order."""

NOT_IN_RUN = (Stage.IDEATION, Stage.LITERATURE)
"""The stages an inferred entry skips until M3-09, when they join `utux run`."""

NOT_RUN = {
    Stage.IDEATION: (
        "no candidate ideas are compared, and feasibility against the data is not checked"
    ),
    Stage.LITERATURE: "novelty is not tested",
}
"""What a run goes without when a stage that is not built is skipped."""


_NEEDS = {
    Stage.IMPLEMENTATION: ("method.md",),
    Stage.EXPERIMENT: ("method.md", "code/main.py"),
}
"""The files a run needs from the stages before its first one."""


@dataclass(frozen=True)
class SuppliedFile:
    """A file the run records as the person's.

    Attributes:
        path: Where it is in the project.
        stage: The stage that owns it.
        artifact_id: The version it is recorded as.
        replaces: The version before it, or None for the first.
    """

    path: str
    stage: Stage
    artifact_id: str
    replaces: str | None


@dataclass(frozen=True)
class RunStart:
    """Where a new run starts, shown before it does.

    Attributes:
        entry_stage: The stage the project's files ask for, or None when
            they name none and `--from` was given.
        first_stage: The stage that runs first.
        skipped: The stages from the entry stage up to the first, not run.
        supplied: The files recorded as the person's, in stage order.
        unattributed: Files in doubt, which an interrupted stage may have
            left. The run writes them again, so they are not recorded.
        confirmed: The supplied files that were in doubt and that the person
            confirmed with `--supplied`.
        actor: `human:<id>` of the supplied files, or None without any.
    """

    entry_stage: Stage | None
    first_stage: Stage
    skipped: tuple[Stage, ...]
    supplied: tuple[SuppliedFile, ...]
    unattributed: tuple[str, ...]
    confirmed: tuple[Doubt, ...]
    actor: str | None


def _versions(project: Path) -> dict[str, list[ArtifactMetadata]]:
    found: dict[str, list[ArtifactMetadata]] = {}
    for sidecar in sidecars(project):
        found.setdefault(sidecar.path, []).append(sidecar)
    return found


def _check_supplied(project: Path, paths: Sequence[str], doubts: Sequence[Doubt]) -> None:
    """Refuse a `--supplied` path that is not a file in doubt."""
    for path in paths:
        if path not in SUPPLIABLE:
            raise RunRefusedError(
                f"--supplied {path}: it takes one of the files {', '.join(SUPPLIABLE)}"
            )
        if not (project / path).is_file():
            raise RunRefusedError(f"--supplied {path}: the file does not exist")
        if path not in {doubt.path for doubt in doubts}:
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


def _actor(person: str | None, files: Sequence[SuppliedFile]) -> str:
    names = ", ".join(f.path for f in files)
    if person is None:
        raise RunRefusedError(f"{names} is to be recorded as yours: give your id with --by")
    actor = f"human:{person}"
    if not is_person_id(person) or actor == EDITED_BY:
        raise RunRefusedError(
            f"{names} cannot be recorded as supplied by {person!r}: give your own id of "
            "lower-case letters, digits, _, . and -, with --by"
        )
    return actor


def _supplied_file(
    path: str, versions: Sequence[ArtifactMetadata], *, stage: Stage
) -> SuppliedFile:
    """The version a supplied file is recorded as, after the ones it has."""
    if not versions:
        return SuppliedFile(path, stage, f"{Path(path).parts[0].removesuffix('.md')}-v001", None)
    latest = max(versions, key=lambda s: _number(s.artifact_id))
    name = latest.artifact_id.rsplit("-v", 1)[0]
    return SuppliedFile(
        path, stage, f"{name}-v{_number(latest.artifact_id) + 1:03d}", latest.artifact_id
    )


def _number(artifact_id: str) -> int:
    return int(artifact_id.rsplit("-v", 1)[1])


def _still_supplied(
    path: str, versions: Sequence[ArtifactMetadata], events: Sequence[Event]
) -> bool:
    """Whether a person supplied a recorded file and no stage has written it since."""
    latest = max((s for s in versions), key=lambda s: _number(s.artifact_id))
    if all(s.created_by.startswith("human:") for s in versions):
        return True
    confirmed = {
        e.data["content_hash"]
        for e in events
        if e.type is EventType.FILE_SUPPLIED and e.data["path"] == path
    }
    return latest.created_by.startswith("human:") and latest.content_hash in confirmed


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
    doubts = [d for d in files_in_doubt(project) if d.path in SUPPLIABLE]
    _check_supplied(project, supplied, doubts)
    confirmed = tuple(d for d in doubts if d.path in supplied)
    unsafe = [d for d in doubts if d not in confirmed]
    in_doubt = {d.path for d in unsafe}
    persons: list[SuppliedFile] = []
    # The stages of files that decide the entry: supplied now, or in an
    # earlier run and written by no stage since.
    by_hand: list[Stage] = []
    for path, stage in SUPPLIABLE.items():
        if not (project / path).is_file() or path in in_doubt:
            continue
        recorded = versions.get(path, [])
        if not recorded or path in supplied:
            persons.append(_supplied_file(path, recorded, stage=stage))
            by_hand.append(stage)
        elif _still_supplied(path, recorded, events):
            by_hand.append(stage)

    entry = _entry_of_inputs(project)
    if by_hand:
        entry = STAGES[STAGES.index(by_hand[-1]) + 1]
    first = from_stage
    if first is None:
        first = Stage.METHODOLOGY if entry is None or entry in NOT_IN_RUN else entry
    position = STAGES.index(first)
    # Without --from an unsafe file could decide the entry, so any is refused;
    # with it, only one the run would read rather than write again.
    refused = [d for d in unsafe if from_stage is None or STAGES.index(d.stage) < position]
    if refused:
        doubt = refused[0]
        chosen = "" if from_stage is None else f"--from {from_stage.value} "
        raise RunRefusedError(
            f"{doubt}. If the file is yours, run: utux run {project} {chosen}"
            f"--supplied {doubt.path}. If not, remove it, run from {doubt.stage.value} with "
            "--from, or finish the last run with utux run: the last two replace the file, "
            f"after copying it to {UNRECORDED_DIRECTORY}/<run id>/{doubt.path}"
        )
    if entry is None and from_stage in (None, *NOT_IN_RUN, Stage.METHODOLOGY):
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
        unattributed=tuple(d.path for d in unsafe),
        confirmed=confirmed,
        actor=_actor(person, persons) if persons else None,
    )
