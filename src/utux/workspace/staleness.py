"""Stale artifacts, and their re-acceptance by a person (task M3-05, ADR-0026).

An artifact becomes `stale` when a version it was built from, directly or
not, has been replaced: a file edited by hand, or a version a person saved at
a gate. A stale result backs no verified claim until its stage is re-run or a
person re-accepts it with `utux accept`, which is logged.

- `record_changed_artifacts`: every artifact whose file no longer matches its
  current sidecar becomes a new version made by `human:unknown`, and what was
  built from the old version is marked stale. A run does this when it starts.
- `mark_stale`: one `artifact_stale` event per artifact marked.
- `accept_artifact`: one stale version back to `valid`, under the project
  lock, with an `artifact_reaccepted` event naming the person. Nothing built
  from it changes.
- `files_in_doubt`: files that differ from their current version, or have
  none, while the stage that owns them has started and not ended (M3-06). A
  stage moves its files before their sidecars, so it may have written them;
  they are not recorded as edits.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from utux.errors import ArtifactAcceptError
from utux.events.log import EventLog
from utux.schemas.approval import load_approval_request
from utux.schemas.artifact_metadata import ArtifactMetadata, ArtifactState
from utux.schemas.common import Stage
from utux.schemas.event import Event, EventStatus, EventType, NewEvent
from utux.schemas.json_io import parse_json
from utux.workspace.atomic import atomic_write_text
from utux.workspace.hashing import hash_file
from utux.workspace.layout import EVENT_LOG_FILE, hash_project_directory
from utux.workspace.writer import writing_command

META_DIRECTORY = ".utux/meta"
EDITED_BY = "human:unknown"
"""The maker of a version edited outside utux: who edited it is not known."""
SYSTEM_ACTOR = "system:utux"
_PERSON = re.compile(r"^[a-z0-9][a-z0-9_.-]*$")


def is_person_id(person: str) -> bool:
    """Whether a text can be the id in `human:<id>`."""
    return _PERSON.match(person) is not None


def sidecars(project: Path) -> list[ArtifactMetadata]:
    """Every sidecar of the project, in file-name order."""
    found = []
    for path in sorted((project / META_DIRECTORY).glob("*.json")):
        text = path.read_text(encoding="utf-8")
        found.append(ArtifactMetadata.validate_document(parse_json(text, str(path)), str(path)))
    return found


def _version(artifact_id: str) -> int:
    return int(artifact_id.rsplit("-v", 1)[1])


def current_versions(project: Path) -> list[ArtifactMetadata]:
    """The current version of every path: its sidecar with the highest version."""
    current: dict[str, ArtifactMetadata] = {}
    for sidecar in sidecars(project):
        held = current.get(sidecar.path)
        if held is None or _version(sidecar.artifact_id) > _version(held.artifact_id):
            current[sidecar.path] = sidecar
    return [current[path] for path in sorted(current)]


def _write(project: Path, sidecar: ArtifactMetadata) -> None:
    target = project / META_DIRECTORY / f"{sidecar.artifact_id}.json"
    atomic_write_text(target, sidecar.to_json())


def mark_stale(
    project: Path, old_artifact_id: str, *, keep: frozenset[str] = frozenset()
) -> tuple[str, ...]:
    """Mark every artifact built from a version, directly or not, as stale.

    Each artifact newly marked gets one `artifact_stale` event naming the
    version that changed; one already stale is left as it is. A later version
    of the changed artifact's own path is its replacement, and is not marked.
    The ids in `keep` are not marked.

    Returns:
        The ids newly marked, sorted.
    """
    by_id = {s.artifact_id: s for s in sidecars(project)}
    # A later version of the same path replaces the old one, though it names
    # it as its input; it is not built from it, so it is not stale.
    replaced = by_id[old_artifact_id].path if old_artifact_id in by_id else None
    reached: set[str] = set()
    frontier = {old_artifact_id}
    while frontier:
        found = {
            sidecar.artifact_id
            for sidecar in by_id.values()
            if frontier & set(sidecar.input_artifacts)
            and sidecar.artifact_id not in reached
            and sidecar.path != replaced
        }
        reached |= found
        frontier = found
    marked = tuple(sorted(a for a in reached - keep if by_id[a].state is not ArtifactState.STALE))
    log = EventLog(project / EVENT_LOG_FILE)
    for artifact_id in marked:
        sidecar = by_id[artifact_id]
        _write(project, sidecar.model_copy(update={"state": ArtifactState.STALE}))
        log.append(
            NewEvent(
                actor=SYSTEM_ACTOR,
                type=EventType.ARTIFACT_STALE,
                status=EventStatus.OK,
                stage=sidecar.stage,
                data={
                    "artifact_id": artifact_id,
                    "path": sidecar.path,
                    "changed": old_artifact_id,
                },
            )
        )
    return marked


def mark_current_stale(project: Path, path: str, changed: str) -> tuple[str, ...]:
    """Mark the current version of a path as stale, because a file without versions changed.

    The claim ledger has no versions of its own, and a manuscript is written
    from it (M3-12). `changed` is the path of the file that changed.

    Returns:
        The id newly marked, or nothing.
    """
    for sidecar in current_versions(project):
        if sidecar.path == path and sidecar.state is not ArtifactState.STALE:
            _write(project, sidecar.model_copy(update={"state": ArtifactState.STALE}))
            EventLog(project / EVENT_LOG_FILE).append(
                NewEvent(
                    actor=SYSTEM_ACTOR,
                    type=EventType.ARTIFACT_STALE,
                    status=EventStatus.OK,
                    stage=sidecar.stage,
                    data={"artifact_id": sidecar.artifact_id, "path": path, "changed": changed},
                )
            )
            return (sidecar.artifact_id,)
    return ()


def mark_replaced(project: Path, path: str) -> tuple[str, ...]:
    """Mark as stale what was built from an earlier version of a path (M3-10).

    A stage that writes a new version, such as new code after a route back,
    leaves the results of the old one behind. A result a person re-accepted
    stays as it is.

    Returns:
        The ids newly marked, sorted.
    """
    versions = sorted((s for s in sidecars(project) if s.path == path), key=lambda s: s.artifact_id)
    accepted = frozenset(
        str(event.data["artifact_id"])
        for event in EventLog(project / EVENT_LOG_FILE)
        if event.type is EventType.ARTIFACT_REACCEPTED
    )
    latest = max((_version(s.artifact_id) for s in versions), default=0)
    marked: list[str] = []
    for old in versions:
        if _version(old.artifact_id) < latest:
            marked += mark_stale(project, old.artifact_id, keep=accepted)
    return tuple(sorted(marked))


def _actual_hash(project: Path, path: str) -> str | None:
    target = project / path
    if target.is_dir():
        return hash_project_directory(target)
    if target.is_file():
        return hash_file(target)
    return None


def _timestamp() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _record_edit(project: Path, current: ArtifactMetadata, content_hash: str) -> str:
    """Record a path's changed content as a new version by `human:unknown`; return its id.

    What was built from the version it replaces is marked stale.
    """
    name = current.artifact_id.rsplit("-v", 1)[0]
    taken = [
        _version(s.artifact_id) for s in sidecars(project) if s.artifact_id.startswith(name + "-v")
    ]
    artifact_id = f"{name}-v{max(taken, default=0) + 1:03d}"
    _write(
        project,
        ArtifactMetadata(
            schema_version=ArtifactMetadata.SCHEMA_VERSION,
            artifact_id=artifact_id,
            path=current.path,
            stage=current.stage,
            created_by=EDITED_BY,
            created_at=_timestamp(),
            input_artifacts=(current.artifact_id,),
            content_hash=content_hash,
            state=ArtifactState.VALID,
        ),
    )
    mark_stale(project, current.artifact_id)
    return artifact_id


def record_changed_artifacts(
    project: Path, *, skip: frozenset[str] = frozenset()
) -> tuple[str, ...]:
    """Record every artifact changed since its current version; return the new ids.

    A missing file is not a change: a file kept out of git is missing from a
    fresh clone, and `utux validate` reports it. Paths in `skip` are left as
    they are. The caller holds the project lock.
    """
    recorded = []
    for current in current_versions(project):
        if current.path in skip:
            continue
        actual = _actual_hash(project, current.path)
        if actual is not None and actual != current.content_hash:
            recorded.append(_record_edit(project, current, actual))
    return tuple(recorded)


APPROVALS_DIRECTORY = "approvals"


def open_request_paths(project: Path) -> frozenset[str]:
    """The files of approval requests that no run has taken an answer to yet.

    A request is open until its `approval_answered` event: before it is
    answered, and after `utux approve` wrote the answer but before the run
    took it. Its file may be changed on purpose, as the edit a person saves
    at a gate, which the answer names.
    """
    taken = {
        str(event.data.get("approval_id"))
        for event in EventLog(project / EVENT_LOG_FILE)
        if event.type is EventType.APPROVAL_ANSWERED
    }
    paths = set()
    for path in sorted((project / APPROVALS_DIRECTORY).glob("a-*.request.json")):
        if path.name.removesuffix(".request.json") in taken:
            continue
        request = load_approval_request(path)
        if request.path is not None:
            paths.add(request.path)
    return frozenset(paths)


SUPPLIABLE = {
    "idea.md": Stage.IDEATION,
    "literature.md": Stage.LITERATURE,
    "method.md": Stage.METHODOLOGY,
    "code/main.py": Stage.IMPLEMENTATION,
}
"""The files a person may supply in place of a stage, with the stage, in order.
Each is written by the one node of its stage, which has the stage's name."""

_STAGES = tuple(Stage)


def _owner(path: str, stage: Stage) -> str:
    """The node that writes a path: the experiment stage has two."""
    if stage is Stage.EXPERIMENT:
        return "analysis" if path == "results.md" else "experiment"
    if stage is Stage.WRITING:
        return "manuscript" if path.startswith("paper/") else "ledger"
    return stage.value


@dataclass(frozen=True)
class Doubt:
    """A file that an interrupted stage may have written.

    Attributes:
        path: The file, relative to the project.
        stage: The stage that owns it, which started and did not end.
        run_id: The run of that stage.
    """

    path: str
    stage: Stage
    run_id: str

    def __str__(self) -> str:
        return (
            f"{self.path} is in doubt: the {self.stage.value} stage of run {self.run_id} "
            "started and did not end, so it may have written the file"
        )

    def remedy(self, project: Path) -> str:
        """What a person can do about it."""
        finish = f"finish the last run with utux run {project}"
        if self.path not in SUPPLIABLE:
            return finish
        return f"if it is yours, utux run {project} --supplied {self.path}; if not, {finish}"


def open_nodes(events: Iterable[Event]) -> dict[str, str]:
    """The nodes whose last start, in any run, has no end, each with its run.

    A node logs its start before it writes and its end after its files and
    sidecars are in place. Two later events also settle its file: a run that
    started after its stage, since a run checks the files it reads before it
    starts, and a person's confirmation with `--supplied`.
    """
    found: dict[str, tuple[Stage, str]] = {}
    for event in events:
        if event.type is EventType.STAGE_START and event.stage is not None:
            found[str(event.data["node"])] = (event.stage, str(event.run_id))
        elif event.type is EventType.STAGE_END:
            found.pop(str(event.data["node"]), None)
        elif event.type is EventType.FILE_SUPPLIED:
            found.pop(str(event.data["open_stage"]), None)
        elif event.type is EventType.RUN_STARTED and event.status is EventStatus.OK:
            first = event.data.get("first_stage")
            if first is not None:
                before = _STAGES[: _STAGES.index(Stage(str(first)))]
                found = {n: held for n, held in found.items() if held[0] not in before}
    return {node: run for node, (_, run) in found.items()}


def files_in_doubt(project: Path) -> tuple[Doubt, ...]:
    """The files that an interrupted stage may have written, by stage and path."""
    nodes = open_nodes(EventLog(project / EVENT_LOG_FILE))
    if not nodes:
        return ()
    current = {s.path: s for s in current_versions(project)}
    owned = {**SUPPLIABLE, "results.md": Stage.EXPERIMENT}
    # No stage writes a person's input files.
    owned |= {p: s.stage for p, s in current.items() if not p.startswith("inputs/")}
    found = []
    for path, stage in owned.items():
        run = nodes.get(_owner(path, stage))
        actual = None if run is None else _actual_hash(project, path)
        if run is None or actual is None:
            continue
        if path not in current or current[path].content_hash != actual:
            found.append(Doubt(path, stage, run))
    return tuple(sorted(found, key=lambda d: (_STAGES.index(d.stage), d.path)))


def sources_in_doubt(project: Path, sources: Iterable[str]) -> frozenset[str]:
    """The files among `sources` that are in doubt, or were built from one that is.

    The files are the sources of result records, which the experiment writes.
    One without a sidecar is in doubt while the experiment is open: its
    records may come from the interrupted stage.
    """
    doubtful = {d.path for d in files_in_doubt(project)}
    experiment_open = "experiment" in open_nodes(EventLog(project / EVENT_LOG_FILE))
    by_id = {s.artifact_id: s for s in sidecars(project)}
    current = {s.path: s for s in current_versions(project)}

    def rests_on_doubt(path: str) -> bool:
        if path not in current:
            return path in doubtful or experiment_open
        reached: set[str] = set()
        frontier = [current[path].artifact_id]
        while frontier:
            artifact_id = frontier.pop()
            if artifact_id in reached or artifact_id not in by_id:
                continue
            reached.add(artifact_id)
            if by_id[artifact_id].path in doubtful:
                return True
            frontier += by_id[artifact_id].input_artifacts
        return False

    return frozenset(path for path in set(sources) if rests_on_doubt(path))


def unusable_versions(project: Path, artifact_ids: Iterable[str]) -> tuple[bool, bool]:
    """Whether one of the versions is stale, and whether one has no sidecar.

    A stage moves its files before their sidecars, so a version without one
    may come from a stage that stopped halfway.
    """
    states = {s.artifact_id: s.state for s in sidecars(project)}
    found = [states.get(artifact_id) for artifact_id in artifact_ids]
    return ArtifactState.STALE in found, None in found


def detect_edits(project: Path) -> tuple[str, ...]:
    """Record hand edits, as every command that writes to a project does first (ADR-0026).

    The files of open approval requests are left to the run that takes the
    answer, and files in doubt are left alone (M3-06). The caller holds the
    project lock. Return the new versions' ids.
    """
    doubtful = frozenset(doubt.path for doubt in files_in_doubt(project))
    return record_changed_artifacts(project, skip=open_request_paths(project) | doubtful)


def stale_artifacts(project: Path) -> tuple[ArtifactMetadata, ...]:
    """The current versions that are stale, by path.

    A stale version a later one replaced is kept as a record and not listed.
    """
    return tuple(s for s in current_versions(project) if s.state is ArtifactState.STALE)


def accept_artifact(project: Path, artifact_id: str, *, person: str) -> ArtifactMetadata:
    """Re-accept one stale artifact version as a person, under the project lock.

    Its sidecar's state becomes `valid`, and an `artifact_reaccepted` event
    names the person as `human:<person>` and the version. Nothing built from
    it changes.

    Raises:
        ArtifactAcceptError: The id is not a person's id, the artifact does
            not exist, its file is in doubt, or it is not stale.
        ProjectLockedError: Another command holds the project lock.
    """
    if not is_person_id(person):
        raise ArtifactAcceptError(
            f"{person!r} is not an id: use lower-case letters, digits, '.', '_' and '-'"
        )
    with writing_command(project, "accept"):
        detect_edits(project)
        by_id = {s.artifact_id: s for s in sidecars(project)}
        sidecar = by_id.get(artifact_id)
        if sidecar is None:
            raise ArtifactAcceptError(f"{artifact_id} is not an artifact of the project")
        for doubt in files_in_doubt(project):
            if doubt.path == sidecar.path:
                raise ArtifactAcceptError(
                    f"{artifact_id} is not accepted: {doubt}; {doubt.remedy(project)}"
                )
        if sidecar.state is not ArtifactState.STALE:
            raise ArtifactAcceptError(f"{artifact_id} is not stale; there is nothing to accept")
        accepted = sidecar.model_copy(update={"state": ArtifactState.VALID})
        _write(project, accepted)
        EventLog(project / EVENT_LOG_FILE).append(
            NewEvent(
                actor=f"human:{person}",
                type=EventType.ARTIFACT_REACCEPTED,
                status=EventStatus.OK,
                stage=sidecar.stage,
                data={"artifact_id": artifact_id, "path": sidecar.path},
            )
        )
    return accepted
