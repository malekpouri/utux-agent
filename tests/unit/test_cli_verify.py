"""M2-16: the commands `utux verify`, `utux review` and the claim lines of `utux status`."""

import importlib
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

sys.path.insert(0, str(Path(__file__).resolve().parent))

from mcp_fakes import new_project
from test_support_check import ALL, UNIT_TEXT, _Caller, _configure, _ledger
from test_verify import BIB, DOCUMENT, RESULTS, _budget, _record, _sources, _work

from utux.cli import app
from utux.workspace.layout import RESULTS_FILE

verify_module = importlib.import_module("utux.verification.verify")
runner = CliRunner(env={"NO_COLOR": "1", "TERM": "dumb", "COLUMNS": "200"})


@pytest.fixture
def project(tmp_path: Path) -> Path:
    project = new_project(tmp_path)
    _configure(project)
    _budget(project, allow_unknown_cost=True)
    return project


def _services(monkeypatch: pytest.MonkeyPatch, caller: _Caller, *works: object) -> None:
    monkeypatch.setattr(
        verify_module, "verify_services", lambda project: (caller, _sources(*works))
    )


def test_verify_a_document(project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    paper = tmp_path / "note.md"
    paper.write_text(DOCUMENT, encoding="utf-8")
    bib = tmp_path / "note.bib"
    bib.write_text(BIB, encoding="utf-8")
    _services(monkeypatch, _Caller(ALL), _work())
    result = runner.invoke(
        app, ["verify", str(project), "--document", str(paper), "--bib", str(bib)]
    )
    assert result.exit_code == 0, result.output
    assert "Estimated model calls: 5" in result.output
    assert "Result: complete" in result.output
    assert "verification.md" in result.output
    assert [e.id for e in _ledger(project)] == ["C001"]


def test_document_and_bib_go_together(project: Path, tmp_path: Path) -> None:
    paper = tmp_path / "note.md"
    paper.write_text(DOCUMENT, encoding="utf-8")
    result = runner.invoke(app, ["verify", str(project), "--document", str(paper)])
    assert result.exit_code == 2
    assert "--bib" in result.output


def test_verify_results_review_and_status(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (project / RESULTS_FILE).write_text(
        _record("R0001", 0.9512).to_json_line() + _record("R0002", 0.9131).to_json_line(),
        encoding="utf-8",
    )
    (project / "results.md").write_text(RESULTS, encoding="utf-8")
    _services(monkeypatch, _Caller([]))
    result = runner.invoke(app, ["verify", str(project)])
    # A contradicted number blocks the manuscript: the command says so and exits 1.
    assert result.exit_code == 1, result.output
    assert "1 contradicted" in result.output
    status = runner.invoke(app, ["status", str(project)])
    assert status.exit_code == 0, status.output
    assert "Claims: 1 verified, 1 contradicted" in status.output
    wrong = next(e for e in _ledger(project) if e.status.value == "contradicted")
    review = runner.invoke(
        app,
        ["review", str(project), wrong.id, "verified", "--note", "Synthetic note.", "--by", "jane"],
    )
    assert review.exit_code == 0, review.output
    assert f"{wrong.id}: verified by human:jane" in review.output
    status = runner.invoke(app, ["status", str(project)])
    assert "Claims: 2 verified" in status.output


def test_status_lists_claims_waiting_for_review(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    paper = tmp_path / "note.md"
    paper.write_text(DOCUMENT, encoding="utf-8")
    bib = tmp_path / "note.bib"
    bib.write_text(BIB, encoding="utf-8")
    # S5 contradicts where S3 entails: insufficient evidence, to a human.
    contradicting = json.loads(json.dumps(ALL))
    contradicting[4]["sources"][0]["label"] = "contradicts"
    _services(monkeypatch, _Caller(contradicting), _work())
    runner.invoke(app, ["verify", str(project), "--document", str(paper), "--bib", str(bib)])
    status = runner.invoke(app, ["status", str(project)])
    assert "Waiting for human review: 1" in status.output
    assert f"  C001: {UNIT_TEXT[:40]}" in status.output


def test_review_refuses_an_unknown_status(project: Path) -> None:
    result = runner.invoke(app, ["review", str(project), "C001", "probably"])
    assert result.exit_code == 2
