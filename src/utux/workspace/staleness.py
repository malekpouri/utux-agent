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
"""

import re
from datetime import UTC, datetime
from pathlib import Path

from utux.errors import ArtifactAcceptError
from utux.events.log import EventLog
from utux.schemas.approval import load_approval_request
from utux.schemas.artifact_metadata import ArtifactMetadata, ArtifactState
from utux.schemas.event import EventStatus, EventType, NewEvent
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


def mark_stale(project: Path, old_artifact_id: str) -> tuple[str, ...]:
    """Mark every artifact built from a version, directly or not, as stale.

    Each artifact newly marked gets one `artifact_stale` event naming the
    version that changed; one already stale is left as it is. A later version
    of the changed artifact's own path is its replacement, and is not marked.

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
    marked = tuple(sorted(a for a in reached if by_id[a].state is not ArtifactState.STALE))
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


def detect_edits(project: Path) -> tuple[str, ...]:
    """Record hand edits, as every command that writes to a project does first (ADR-0026).

    The files of open approval requests are left to the run that takes the
    answer. The caller holds the project lock. Return the new versions' ids.
    """
    return record_changed_artifacts(project, skip=open_request_paths(project))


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
            not exist, or it is not stale.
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
