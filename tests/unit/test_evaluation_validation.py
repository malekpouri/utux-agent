"""M2-17: `utux validate` checks the evaluation files where they live in a project.

An evaluation directory given to `utux eval verify --out` may be the
project's `evaluations/` directory (when the project is not a git work
tree). Its files are then checked against their contracts: each
`ev-*/evaluation.json`, each line of `ev-*/runs/*/predictions.jsonl`, and
each line of `test-looks.jsonl` (maintainer, 2026-12-18). The fixtures are
synthetic.
"""

import json
import shutil
from pathlib import Path

from contract_checks import FIXTURES_ROOT, read_valid

from utux.workspace.layout import EVALUATIONS_DIRECTORY
from utux.workspace.validation import ValidationReport, validate_project

VALID_PROJECT = FIXTURES_ROOT / "projects" / "valid_full"
RECORD = "evaluations/ev-0001/evaluation.json"
PREDICTIONS = "evaluations/ev-0001/runs/full-r1/predictions.jsonl"
LOOKS = "evaluations/test-looks.jsonl"


def _line(contract: str, name: str, **changes: object) -> str:
    return json.dumps({**read_valid(contract, f"{name}.json"), **changes}) + "\n"


def _project(tmp_path: Path, *, split: str = "dev") -> Path:
    """The valid fixture project with one evaluation in `evaluations/`."""
    project = tmp_path / "p"
    shutil.copytree(VALID_PROJECT, project)
    record = read_valid("evaluation_record", f"{split}.json")
    record["evaluation_id"] = "ev-0001"
    (project / RECORD).parent.mkdir(parents=True)
    (project / RECORD).write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    if split == "dev":
        (project / PREDICTIONS).parent.mkdir(parents=True)
        (project / PREDICTIONS).write_text(
            _line("evaluation_prediction", "verified")
            + _line("evaluation_prediction", "sent_to_review"),
            encoding="utf-8",
        )
    else:
        (project / LOOKS).write_text(
            _line("test_look", "full_only", evaluation_id="ev-0001"), encoding="utf-8"
        )
    return project


def _found(report: ValidationReport) -> list[tuple[str, int | None, str, str]]:
    return [(p.file, p.line, p.field, p.code) for p in report.problems]


def test_the_directory_name() -> None:
    assert EVALUATIONS_DIRECTORY == "evaluations"


def test_a_valid_dev_evaluation_has_no_problems(tmp_path: Path) -> None:
    report = validate_project(_project(tmp_path))
    assert report.problems == ()
    # The eleven contract files of the fixture project, the record and the predictions.
    assert report.files_checked == 13


def test_a_valid_test_evaluation_has_no_problems(tmp_path: Path) -> None:
    report = validate_project(_project(tmp_path, split="test"))
    assert report.problems == ()
    assert report.files_checked == 13


def test_a_project_without_evaluations_is_unchanged(tmp_path: Path) -> None:
    project = tmp_path / "p"
    shutil.copytree(VALID_PROJECT, project)
    assert validate_project(project).files_checked == 11


def test_an_invalid_record_is_reported(tmp_path: Path) -> None:
    project = _project(tmp_path)
    record = json.loads((project / RECORD).read_text(encoding="utf-8"))
    record["split"] = "train"
    (project / RECORD).write_text(json.dumps(record), encoding="utf-8")
    assert _found(validate_project(project)) == [(RECORD, None, "split", "enum")]


def test_a_record_in_the_wrong_directory_is_reported(tmp_path: Path) -> None:
    project = _project(tmp_path)
    record = json.loads((project / RECORD).read_text(encoding="utf-8"))
    record["evaluation_id"] = "ev-0002"
    (project / RECORD).write_text(json.dumps(record), encoding="utf-8")
    assert _found(validate_project(project)) == [(RECORD, None, "evaluation_id", "name_mismatch")]


def test_every_invalid_prediction_line_is_reported(tmp_path: Path) -> None:
    project = _project(tmp_path)
    (project / PREDICTIONS).write_text(
        _line("evaluation_prediction", "verified")
        + _line("evaluation_prediction", "verified", status="probably_true")
        + _line("evaluation_prediction", "verified", schema_version=2),
        encoding="utf-8",
    )
    assert _found(validate_project(project)) == [
        (PREDICTIONS, 2, "status", "enum"),
        (PREDICTIONS, 3, "schema_version", "schema_version_newer"),
    ]


def test_an_invalid_test_look_line_is_reported(tmp_path: Path) -> None:
    project = _project(tmp_path, split="test")
    (project / LOOKS).write_text(
        _line("test_look", "full_only", evaluation_id="ev-0001", runs=1), encoding="utf-8"
    )
    assert _found(validate_project(project)) == [(LOOKS, 1, "runs", "literal_error")]


def test_predictions_of_a_test_evaluation_are_a_problem(tmp_path: Path) -> None:
    """A test look writes numbers only; per-claim predictions must never sit beside it."""
    project = _project(tmp_path, split="test")
    path = project / "evaluations" / "ev-0001" / "runs" / "full-r1" / "predictions.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text(_line("evaluation_prediction", "verified"), encoding="utf-8")
    assert _found(validate_project(project)) == [
        (
            "evaluations/ev-0001/runs/full-r1/predictions.jsonl",
            None,
            "<document>",
            "predictions_on_test",
        )
    ]


def test_the_event_logs_of_runs_are_not_read_as_the_project_log(tmp_path: Path) -> None:
    project = _project(tmp_path)
    log = project / "evaluations" / "ev-0001" / "runs" / "full-r1" / "events.jsonl"
    log.write_text('{"synthetic": "not the project log"}\n', encoding="utf-8")
    assert validate_project(project).problems == ()


# Traces of a dev run (2026-12-20) -----------------------------------------------------------------

TRACE = "evaluations/ev-0001/runs/full-r1/traces/G9101-c1.json"


def _trace(project: Path, **changes: object) -> None:
    path = project / TRACE
    path.parent.mkdir(parents=True, exist_ok=True)
    document = {**read_valid("evaluation_trace", "completed.json"), **changes}
    path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")


def test_a_valid_trace_has_no_problems(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _trace(project)
    assert validate_project(project).problems == ()


def test_an_invalid_trace_is_reported(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _trace(project, run=4)
    assert _found(validate_project(project)) == [(TRACE, None, "run", "less_than_equal")]


def test_a_trace_named_for_another_claim_is_reported(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _trace(project, claim_id="G9102-c1")
    assert _found(validate_project(project)) == [(TRACE, None, "claim_id", "name_mismatch")]


def test_traces_of_a_test_evaluation_are_a_problem(tmp_path: Path) -> None:
    """Traces hold source text and model outputs; they must never sit beside a test look."""
    project = _project(tmp_path, split="test")
    _trace(project)
    assert _found(validate_project(project)) == [(TRACE, None, "<document>", "traces_on_test")]
