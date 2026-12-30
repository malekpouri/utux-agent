"""M3-09a: the record of what a run runs with (rule 2 of the M3 plan)."""

import json
import subprocess
from pathlib import Path

import pytest
from contract_checks import Row, check_invalid, check_round_trip, check_table, valid_paths

from utux.errors import ContractValidationError
from utux.events.log import EventLog
from utux.schemas.event import EventStatus, EventType, NewEvent
from utux.schemas.project_config import DataPolicy
from utux.schemas.run_record import RunRecord, load_run_record
from utux.workspace.hashing import hash_file
from utux.workspace.project import init_project
from utux.workspace.source_tree import code_state
from utux.workspace.validation import validate_project

CONTRACT = "run_record"
INVALID: list[Row] = [
    ("clean_tree_with_changes.json", "code.tree_clean", "does_not_follow"),
    ("commit_abbreviated.json", "code.commit", "string_pattern_mismatch"),
    ("commit_without_tree_state.json", "code.tree_clean", "required_with_commit"),
    ("model_without_limit.json", "output_limits", "output_limit_missing"),
    ("prompt_of_another_name.json", "prompts.ideator", "does_not_follow"),
    ("role_model_not_of_its_tier.json", "roles.ideator.model", "does_not_follow"),
    ("run_id_malformed.json", "run_id", "string_pattern_mismatch"),
    ("unknown_key.json", "started_by", "unknown_key"),
]


def test_the_invalid_table_is_complete() -> None:
    check_table(CONTRACT, INVALID)


@pytest.mark.parametrize("row", INVALID, ids=lambda row: row[0])
def test_invalid(row: Row) -> None:
    check_invalid(CONTRACT, load_run_record, row)


@pytest.mark.parametrize("path", valid_paths(CONTRACT), ids=lambda path: path.name)
def test_round_trip(path: Path) -> None:
    check_round_trip(RunRecord, load_run_record, path)


# The code that runs


def _git(repository: Path, *arguments: str) -> str:
    identity = ("-c", "user.name=Synthetic Person", "-c", "user.email=person@example.org")
    done = subprocess.run(
        ["git", "-C", str(repository), *identity, *arguments],
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


@pytest.fixture
def repository(tmp_path: Path) -> Path:
    root = tmp_path / "tree"
    for name in ("src/a.py", "packs/generic/prompts/ideator@1.md", "notes.txt"):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("synthetic\n", encoding="utf-8")
    _git(tmp_path, "init", "-q", str(root))
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "--no-gpg-sign", "-m", "synthetic")
    return root


def test_a_clean_tree_is_its_commit(repository: Path) -> None:
    state = code_state(repository)
    assert state.commit == _git(repository, "rev-parse", "HEAD")
    assert (state.tree_clean, state.changed_files) == (True, ())


def test_a_changed_tree_names_what_changed(repository: Path) -> None:
    (repository / "notes.txt").write_text("changed\n", encoding="utf-8")
    # Untracked code and prompts can run; an untracked note cannot.
    (repository / "src" / "new file.py").write_text("synthetic\n", encoding="utf-8")
    (repository / "packs" / "generic" / "prompts" / "ideator@2.md").write_text("x", "utf-8")
    (repository / "untracked.txt").write_text("synthetic\n", encoding="utf-8")
    _git(repository, "mv", "src/a.py", "src/b.py")
    state = code_state(repository)
    assert state.tree_clean is False
    assert state.changed_files == (
        "notes.txt",
        "packs/generic/prompts/ideator@2.md",
        "src/b.py",
        "src/new file.py",
    )


def test_another_repository_around_the_code_is_not_its_commit(repository: Path) -> None:
    # As for a package installed in a virtual environment inside a project.
    inside = repository / "venv" / "lib"
    inside.mkdir(parents=True)
    state = code_state(inside)
    assert (state.commit, state.tree_clean, state.changed_files) == (None, None, ())


# In a project


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    config = tmp_path / "synthetic.gitconfig"
    config.write_text(
        "[user]\n\tname = Synthetic Person\n\temail = person@example.org\n", encoding="utf-8"
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    return init_project(tmp_path / "p", budget_usd=5, data_policy=DataPolicy.LOCAL_ONLY)


def _started(project: Path, **changed: object) -> Path:
    """A run's record and the event that names it, as a run writes them."""
    document = json.loads(valid_paths(CONTRACT)[0].read_text(encoding="utf-8"))

    def build(event_id: str) -> NewEvent:
        path = project / ".utux" / "run-records" / f"{event_id}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(document | {"run_id": event_id}), encoding="utf-8")
        data = {
            "mode": "guided",
            "commits": False,
            "commit_check_reason": None,
            "record_hash": hash_file(path),
            "code_commit": document["code"]["commit"],
            "code_clean": False,
        }
        return NewEvent.model_validate(
            {
                "actor": "system:utux",
                "type": EventType.RUN_STARTED,
                "status": EventStatus.OK,
                "data": data | changed,
            }
        )

    event = EventLog(project / "events.jsonl").append_with(build)
    return project / ".utux" / "run-records" / f"{event.event_id}.json"


def _codes(project: Path) -> list[str]:
    return [p.code for p in validate_project(project).problems]


def test_validate_accepts_a_run_with_its_record(project: Path) -> None:
    _started(project)
    report = validate_project(project)
    assert (report.problems, report.warnings) == ((), ())


def test_validate_reports_a_changed_a_missing_and_a_misnamed_record(project: Path) -> None:
    path = _started(project)
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("synthetic/standard-model", "synthetic/other"), encoding="utf-8")
    assert _codes(project) == ["record_hash_mismatch"]
    path.rename(path.with_name("e-000999.json"))
    problems = validate_project(project).problems
    assert {p.code for p in problems} == {"missing_file", "name_mismatch"}
    path.with_name("e-000999.json").unlink()
    path.write_text("{}", encoding="utf-8")
    assert "missing" in _codes(project)


def test_a_record_no_run_names_is_a_warning(project: Path) -> None:
    # A crash after the record and before the event leaves one behind; the
    # project must stay usable.
    path = project / ".utux" / "run-records" / "e-000999.json"
    path.parent.mkdir(parents=True)
    document = json.loads(valid_paths(CONTRACT)[0].read_text(encoding="utf-8"))
    path.write_text(json.dumps(document | {"run_id": "e-000999"}), encoding="utf-8")
    report = validate_project(project)
    assert report.problems == ()
    assert [w.code for w in report.warnings] == ["unnamed_run_record"]


def test_a_run_from_before_the_records_needs_none(project: Path) -> None:
    EventLog(project / "events.jsonl").append(
        NewEvent(
            actor="system:utux",
            type=EventType.RUN_STARTED,
            status=EventStatus.OK,
            data={"mode": "guided", "commits": False, "commit_check_reason": None},
        )
    )
    assert _codes(project) == []


@pytest.mark.parametrize(
    ("key", "value"), [("record_hash", "abc"), ("code_commit", "0123456"), ("code_clean", "no")]
)
def test_the_event_refuses_a_malformed_reference(project: Path, key: str, value: str) -> None:
    with pytest.raises(ContractValidationError, match=key):
        _started(project, **{key: value})


def test_the_log_stores_nothing_when_the_event_cannot_be_built(project: Path) -> None:
    before = (project / "events.jsonl").read_bytes()

    def failing(event_id: str) -> NewEvent:
        raise OSError(f"synthetic: no record for {event_id}")

    with pytest.raises(OSError, match="synthetic"):
        EventLog(project / "events.jsonl").append_with(failing)
    assert (project / "events.jsonl").read_bytes() == before
