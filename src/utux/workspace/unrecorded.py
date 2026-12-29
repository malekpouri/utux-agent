"""Content of a project file that no artifact version records (M3-06).

A stage replaces its files when it completes. What a stage wrote may be
replaced. Content that no sidecar records, such as a file a person added
while a run waited at a gate, exists nowhere else, and neither does a
person's version that git does not hold. Both are copied to
`.utux/unrecorded/<run id>/<path>`, which is not in git, before they are
replaced.
"""

from dataclasses import dataclass
from pathlib import Path

from utux.workspace.atomic import atomic_write_bytes, sync_directories
from utux.workspace.commits import committed
from utux.workspace.hashing import hash_file
from utux.workspace.layout import UNRECORDED_DIRECTORY
from utux.workspace.staleness import current_versions


@dataclass(frozen=True)
class KeptFile:
    """A copy made before a file was replaced.

    Attributes:
        path: The file, relative to the project.
        kept_path: Its copy, relative to the project.
        content_hash: The hash of both.
    """

    path: str
    kept_path: str
    content_hash: str


def is_unrecorded(project: Path, path: str) -> bool:
    """Whether a file exists and its content is not that of its current version."""
    target = project / path
    if not target.is_file():
        return False
    recorded = {s.path: s.content_hash for s in current_versions(project)}
    return recorded.get(path) != hash_file(target)


def _is_uncommitted_human(project: Path, path: str) -> bool:
    """Whether a file is a person's current version and git does not hold it."""
    made_by = {s.path: s.created_by for s in current_versions(project)}.get(path, "")
    return made_by.startswith("human:") and not committed(project, path)


def keep_unrecorded(project: Path, run_id: str, path: str, incoming: Path) -> KeptFile | None:
    """Copy a file that is about to be replaced, if its content would be lost.

    Nothing is lost if a stage's version records the content, if it is a
    person's version and the current commit holds it, or if the incoming file
    starts with it, as `results.jsonl` does, to which a run adds records. A
    copy never replaces another one: the name gains `.2`, `.3` and so on.

    Returns:
        The copy, or None if none was needed.
    """
    if not (project / path).is_file():
        return None
    if not is_unrecorded(project, path) and not _is_uncommitted_human(project, path):
        return None
    content = (project / path).read_bytes()
    if incoming.read_bytes().startswith(content):
        return None
    first = f"{UNRECORDED_DIRECTORY}/{run_id}/{path}"
    kept, number = first, 1
    while (project / kept).exists() and (project / kept).read_bytes() != content:
        number += 1
        kept = f"{first}.{number}"
    target = project / kept
    target.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_bytes(target, content)
    sync_directories([target], project)
    return KeptFile(path, kept, hash_file(target))
