"""Content of a project file that no artifact version records (M3-06).

A stage replaces its files when it completes. Content that a sidecar records
may be replaced; content that none does, such as a file a person added while
a run waited at a gate, exists nowhere else. It is copied to
`.utux/unrecorded/<run id>/<path>`, which is not in git, before it is
replaced.
"""

from dataclasses import dataclass
from pathlib import Path

from utux.workspace.atomic import atomic_write_bytes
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


def keep_unrecorded(project: Path, run_id: str, path: str, incoming: Path) -> KeptFile | None:
    """Copy a file that is about to be replaced, if its content would be lost.

    Nothing is lost if a version records the content, or if the incoming file
    starts with it, as `results.jsonl` does, to which a run adds records. A
    copy never replaces another one: the name gains `.2`, `.3` and so on.

    Returns:
        The copy, or None if none was needed.
    """
    if not is_unrecorded(project, path):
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
    return KeptFile(path, kept, hash_file(target))
