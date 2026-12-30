"""The state of the utux code that runs: its version, commit and changes (M3-09)."""

import subprocess
from pathlib import Path

import utux
from utux.schemas.run_record import CodeState

RUNNING_CODE = ("src/", "packs/")
"""Where an untracked file of the tree can be part of a run."""

_TIMEOUT_SECONDS = 30


def source_tree() -> Path:
    """The directory this package was loaded from: a checkout has `src/` and `packs/`."""
    return Path(utux.__file__).resolve().parents[2]


def _git(repository: Path, *arguments: str) -> str | None:
    try:
        done = subprocess.run(
            ["git", "-C", str(repository), *arguments],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            text=True,
            check=False,
            timeout=_TIMEOUT_SECONDS,
        )
    except (OSError, UnicodeDecodeError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def _changed_files(status: str) -> tuple[str, ...]:
    """The paths of `git status --porcelain -z` that differ from the commit."""
    entries = iter(status.split("\0"))
    changed = []
    for entry in entries:
        if not entry:
            continue
        state, path = entry[:2], entry[3:]
        if "R" in state or "C" in state:
            # The next entry is the old name.
            next(entries, None)
        if state != "??" or path.startswith(RUNNING_CODE):
            changed.append(path)
    return tuple(sorted(changed))


def code_state(repository: Path) -> CodeState:
    """The code of a checkout of utux.

    Without git, or when `repository` is not itself the top of a work tree, as
    for a package installed inside another project, the commit is not known.
    """
    unknown = CodeState(
        utux_version=utux.__version__, commit=None, tree_clean=None, changed_files=()
    )
    top = _git(repository, "rev-parse", "--show-toplevel")
    if top is None or Path(top.rstrip("\n")).resolve() != repository.resolve():
        return unknown
    commit = _git(repository, "rev-parse", "HEAD")
    status = _git(repository, "status", "--porcelain", "-z", "--untracked-files=all")
    if commit is None or status is None:
        return unknown
    changed = _changed_files(status)
    return CodeState(
        utux_version=utux.__version__,
        commit=commit.strip(),
        tree_clean=not changed,
        changed_files=changed,
    )
