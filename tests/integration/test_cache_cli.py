"""M2-03: `utux cache clear`. The cache directory is a temporary one."""

from pathlib import Path

import pytest
from typer.testing import CliRunner

from utux.cli import app
from utux.sources.cache import ContentCache

runner = CliRunner(env={"NO_COLOR": "1", "TERM": "dumb"})


def test_cache_clear_empties_the_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UTUX_CACHE_DIR", str(tmp_path))
    ContentCache(tmp_path).put_text(b"Synthetic text.")
    result = runner.invoke(app, ["cache", "clear"])
    assert result.exit_code == 0, result.output
    assert "1 entry" in result.output
    assert str(tmp_path) in result.output
    help_result = runner.invoke(app, ["cache", "clear", "--help"])
    assert help_result.exit_code == 0


def test_cache_clear_project_empties_the_project_cache_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """M3-04: `--project DIR` clears the model answers of one project (ADR-0025)."""
    from utux.workspace.layout import MODEL_CACHE_DIRECTORY

    machine = tmp_path / "machine"
    monkeypatch.setenv("UTUX_CACHE_DIR", str(machine))
    ContentCache(machine).put_text(b"Synthetic text.")
    project = tmp_path / "p"
    ContentCache(project / MODEL_CACHE_DIRECTORY).put_response("synthetic", b"Synthetic answer.")
    result = runner.invoke(app, ["cache", "clear", "--project", str(project)])
    assert result.exit_code == 0, result.output
    assert "2 entries" in result.output
    assert str(project / MODEL_CACHE_DIRECTORY) in result.output
    assert not [p for p in (project / MODEL_CACHE_DIRECTORY).rglob("*") if p.is_file()]
    # The machine-wide cache is left as it was.
    assert [p for p in machine.rglob("*") if p.is_file() and p.name != ".lock"]
