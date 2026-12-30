"""M2-16: the commands `utux verify`, `utux review` and the claim lines of `utux status`."""

import importlib
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

sys.path.insert(0, str(Path(__file__).resolve().parent))

from mcp_fakes import new_project
from test_support_check import ALL, MODELS, _Caller, _configure, _ledger
from test_verify import BIB, DOCUMENT, RESULTS, _budget, _past_call, _record, _sources, _work

from utux.cli import app
from utux.verification.claims import TextUnit
from utux.verification.support import verify_units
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


from utux.events.log import EventLog  # noqa: E402
from utux.schemas.event import EventStatus, EventType, NewEvent  # noqa: E402

VALID_RUN = Path(__file__).parents[1] / "fixtures" / "projects" / "valid_full" / "runs" / "r012"


def _manifest_for(project: Path, run_id: str) -> None:
    """Copy the valid fixture's run manifest, renamed, so that results.jsonl validates."""
    import json

    document = json.loads((VALID_RUN / "manifest.json").read_text(encoding="utf-8"))
    document["run_id"] = run_id
    target = project / "runs" / run_id / "manifest.json"
    target.parent.mkdir(parents=True)
    target.write_text(json.dumps(document), encoding="utf-8")
    EventLog(project / "events.jsonl").append(
        NewEvent(
            actor="system:utux",
            type=EventType.CODE_EXECUTION,
            status=EventStatus.OK,
            input_hash="sha256:" + "1" * 64,
            duration_ms=1000,
            data={
                "execution_run_id": run_id,
                "image_digest": document["container"]["image_digest"],
                "exit_status": 0,
                "stopped_by": None,
            },
        )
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
    # Beside the estimate, its upper bound, labelled as such (2026-12-15).
    assert "Upper bound, assuming one re-ask per step: 10 model calls (unknown price)" in (
        result.output
    )
    assert "Result: complete" in result.output
    assert "verification.md" in result.output
    assert [e.id for e in _ledger(project)] == ["C001"]


def test_verify_prints_the_upper_bound_with_its_price(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paper = tmp_path / "note.md"
    paper.write_text(DOCUMENT, encoding="utf-8")
    bib = tmp_path / "note.bib"
    bib.write_text(BIB, encoding="utf-8")
    for model in MODELS.values():
        _past_call(project, model, 0.1)
    _services(monkeypatch, _Caller(ALL), _work())
    result = runner.invoke(
        app, ["verify", str(project), "--document", str(paper), "--bib", str(bib)]
    )
    assert result.exit_code == 0, result.output
    assert "Estimated model calls: 5 (about 0.5 USD" in result.output
    upper = next(line for line in result.output.splitlines() if line.startswith("Upper bound"))
    assert upper == (
        "Upper bound, assuming one re-ask per step: 10 model calls, about 1 USD. "
        "The budget check uses the estimate."
    )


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
    # utux verify acts only on a valid project: the records' run needs its manifest.
    _manifest_for(project, "r001")
    _services(monkeypatch, _Caller([]))
    result = runner.invoke(app, ["verify", str(project)])
    # A contradicted number blocks the manuscript: the command says so and exits 1.
    assert result.exit_code == 1, result.output
    assert "1 contradicted" in result.output
    status = runner.invoke(app, ["status", str(project)])
    assert status.exit_code == 0, status.output
    assert "Claims: 1 verified, 1 contradicted" in status.output
    # The last verification: when it checked, how many claims, how many wait (2026-12-28).
    checked_at = max(e.checked_at for e in _ledger(project) if e.checked_at is not None)
    assert f"Last verification: {checked_at}, 2 claims, 0 waiting for review" in status.output
    assert "No workflow run yet." in status.output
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
    # The claim's text is S1's, as the ledger holds it.
    claim_text = contradicting[0]["claims"][0]["text"]
    assert f"  C001: {claim_text}" in status.output


@pytest.mark.parametrize("decision", ["probably", "unverified"])
def test_review_refuses_an_unknown_status(project: Path, decision: str) -> None:
    # The plan names four verdicts; unverified is the machine's, not a person's.
    result = runner.invoke(app, ["review", str(project), "C001", decision])
    assert result.exit_code == 2


def test_verify_is_incomplete_while_a_statement_of_another_file_is_unchecked(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run itself found nothing wrong, and the statement is still not checked (M3-10)."""
    statement = "Method A is synthetic [@doe2020]."
    (project / "literature.md").write_text(statement, encoding="utf-8")
    unit = TextUnit(file="literature.md", start=0, text=statement)
    citations = {"doe2020": "doi:10.0000/synthetic"}
    verify_units(project, [unit], citations, _Caller(["not json", "not json"]))
    (project / RESULTS_FILE).write_text(_record("R0001", 0.9512).to_json_line(), encoding="utf-8")
    (project / "results.md").write_text("The accuracy was 0.95 [R0001].", encoding="utf-8")
    _manifest_for(project, "r001")
    _services(monkeypatch, _Caller([]))
    result = runner.invoke(app, ["verify", str(project)])
    assert result.exit_code == 1, result.output
    assert "Result: incomplete" in result.output
    assert "Result: complete" not in result.output
    assert "Not checked: 1" in result.output
    assert statement in result.output
    assert "Result: incomplete" in (project / "verification.md").read_text(encoding="utf-8")
