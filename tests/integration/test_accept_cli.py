"""M3-05: `utux accept`, and stale artifacts in `utux status` and `utux validate`.

The artifacts and the person `jane` are synthetic.
"""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from utux.cli import app
from utux.schemas.project_config import DataPolicy
from utux.workspace.hashing import hash_file
from utux.workspace.project import init_project
from utux.workspace.staleness import mark_stale
from utux.workspace.validation import validate_project

runner = CliRunner(env={"NO_COLOR": "1", "TERM": "dumb"})


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    config = tmp_path / "synthetic.gitconfig"
    config.write_text(
        "[user]\n\tname = Synthetic Person\n\temail = person@example.org\n", encoding="utf-8"
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    project = init_project(
        tmp_path / "p",
        budget_usd=1,
        data_policy=DataPolicy.LOCAL_ONLY,
        clock=lambda: datetime(2026, 12, 28, 9, 0, tzinfo=UTC),
    )
    meta = project / ".utux" / "meta"
    for name, path, inputs in (
        ("method-v001", "method.md", []),
        ("code-v001", "code/main.py", ["method-v001"]),
    ):
        (project / path).write_text(f"synthetic {name}\n", encoding="utf-8")
        sidecar = {
            "artifact_id": name,
            "path": path,
            "stage": "methodology" if name.startswith("method") else "implementation",
            "schema_version": 1,
            "created_by": "system:utux",
            "created_at": "2026-12-28T09:00:00Z",
            "input_artifacts": inputs,
            "content_hash": hash_file(project / path),
            "state": "valid",
        }
        (meta / f"{name}.json").write_text(json.dumps(sidecar), encoding="utf-8")
    mark_stale(project, "method-v001")
    return project


def test_status_lists_the_stale_artifacts(project: Path) -> None:
    result = runner.invoke(app, ["status", str(project)])
    assert result.exit_code == 0, result.output
    assert "Stale artifacts: 1" in result.output
    assert "  code-v001: code/main.py (re-run its stage, or utux accept code-v001)" in result.output


def test_validate_warns_about_each_stale_artifact(project: Path) -> None:
    report = validate_project(project)
    assert report.valid is True
    assert [(w.file, w.code) for w in report.warnings] == [
        (".utux/meta/code-v001.json", "stale_artifact")
    ]
    result = runner.invoke(app, ["validate", str(project)])
    assert result.exit_code == 0, result.output
    assert "warning: .utux/meta/code-v001.json: state: code-v001 (code/main.py)" in result.output
    assert "utux accept code-v001" in result.output


def test_accept_re_accepts_a_stale_artifact(project: Path) -> None:
    result = runner.invoke(app, ["accept", "code-v001", str(project), "--by", "jane"])
    assert result.exit_code == 0, result.output
    assert "code-v001 (code/main.py) is valid again, accepted by human:jane." in result.output
    status = runner.invoke(app, ["status", str(project)])
    assert "Stale artifacts: none" in status.output
    assert validate_project(project).warnings == ()


def test_accept_of_an_artifact_that_is_not_stale_fails(project: Path) -> None:
    result = runner.invoke(app, ["accept", "method-v001", str(project), "--by", "jane"])
    assert result.exit_code == 1
    assert "not stale" in result.output
