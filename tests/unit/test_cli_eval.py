"""M2-17: `utux eval verify`, thin over `utux.evalkit.scoring`. Synthetic releases only."""

import importlib
from pathlib import Path

import pytest
from eval_fakes import DEV_SPECS, KIND_SPECS, TEST_SPECS, FakeProvider, Spec, write_release
from mcp_fakes import new_project
from test_gold_scoring import FailingProvider, _repository
from test_support_check import _configure
from typer.testing import CliRunner

from utux.cli import app
from utux.evalkit.scoring import LOCK_TAG
from utux.schemas.claim_ledger import CheckedText
from utux.schemas.source_record import SourceVersion

scoring = importlib.import_module("utux.evalkit.scoring")
runner = CliRunner()


@pytest.fixture
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    project = new_project(tmp_path / "system")
    _configure(project)
    release, sources = write_release(tmp_path / "release")
    provider = FakeProvider(list(DEV_SPECS + TEST_SPECS))
    monkeypatch.setattr(scoring, "evaluation_provider", lambda config: provider)
    monkeypatch.setattr(scoring, "default_repository", lambda: tmp_path / "no-repository")
    return [
        "eval", "verify", "--gold", str(release), "--sources", str(sources),
        "--project", str(project), "--out", str(tmp_path / "out"), "--budget-usd", "1",
    ]  # fmt: skip


def test_a_dev_run(setup: list[str]) -> None:
    result = runner.invoke(
        app, [*setup, "--split", "dev", "--config", "full", "--runs", "1", "--allow-unknown-cost"]
    )
    assert result.exit_code == 0, result.output
    assert "Estimated model calls: 16" in result.output
    assert "Upper bound, assuming one re-ask per step: 32 model calls" in result.output
    assert "full, run 1" in result.output
    assert "False-verified rate: 0.5 (1/2)" in result.output
    assert "Review flag against expert_would_review:" in result.output
    assert "evaluation.json" in result.output


def test_every_configuration_by_default(setup: list[str]) -> None:
    result = runner.invoke(app, [*setup, "--split", "dev", "--runs", "1", "--allow-unknown-cost"])
    assert result.exit_code == 0, result.output
    for name in ("full", "single_model", "s1_s3", "same_model"):
        assert f"{name}, run 1" in result.output
    assert "McNemar, full against single_model" in result.output


def test_an_unknown_configuration_exits_2(setup: list[str]) -> None:
    result = runner.invoke(app, [*setup, "--split", "dev", "--config", "two_steps"])
    assert result.exit_code == 2


def test_a_test_run_needs_test_look(setup: list[str]) -> None:
    result = runner.invoke(app, [*setup, "--split", "test", "--allow-unknown-cost"])
    assert result.exit_code == 1
    assert "--test-look" in result.output


def test_no_test_look_before_the_lock(
    setup: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = _repository(tmp_path / "repo", None, tag=False)
    monkeypatch.setattr(scoring, "default_repository", lambda: repository)
    result = runner.invoke(app, [*setup, "--split", "test", "--test-look", "--allow-unknown-cost"])
    assert result.exit_code == 1
    assert LOCK_TAG in result.output
    assert not (tmp_path / "out").exists()


def test_a_bad_source_is_one_line_with_no_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pilot step 1's fault, put back by hand: exit 1 with one line naming the source."""
    monkeypatch.setitem(
        scoring.SOURCE_VERSION_OF_TEXT, CheckedText.FULL_TEXT, SourceVersion.INDEX_ABSTRACT
    )
    project = new_project(tmp_path / "system")
    _configure(project)
    release, sources = write_release(tmp_path / "release", KIND_SPECS)
    provider = FakeProvider(list(KIND_SPECS))
    monkeypatch.setattr(scoring, "evaluation_provider", lambda config: provider)
    monkeypatch.setattr(scoring, "default_repository", lambda: tmp_path / "no-repository")
    result = runner.invoke(
        app,
        [
            "eval", "verify", "--gold", str(release), "--sources", str(sources),
            "--project", str(project), "--out", str(tmp_path / "out"), "--budget-usd", "1",
            "--split", "dev", "--config", "full", "--runs", "1", "--allow-unknown-cost",
        ],
    )  # fmt: skip
    assert result.exit_code == 1
    assert result.exception is None or isinstance(result.exception, SystemExit)
    lines = [line for line in result.output.splitlines() if line.strip()]
    assert len(lines) == 1, result.output
    assert lines[0].startswith("error: ")
    assert "synthetic:eval-table-g9107" in lines[0]
    assert provider.requests == []


def test_a_stopped_evaluation_is_one_line_with_no_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every call refused: exit 1 after five calls, one line, no metrics printed."""
    project = new_project(tmp_path / "system")
    _configure(project)
    specs = tuple(Spec(n, "dev", "verified", "entails") for n in range(30, 37))
    release, sources = write_release(tmp_path / "release", specs)
    provider = FailingProvider(specs, frozenset(s.item_id for s in specs))
    monkeypatch.setattr(scoring, "evaluation_provider", lambda config: provider)
    monkeypatch.setattr(scoring, "default_repository", lambda: tmp_path / "no-repository")
    result = runner.invoke(
        app,
        [
            "eval", "verify", "--gold", str(release), "--sources", str(sources),
            "--project", str(project), "--out", str(tmp_path / "out"), "--budget-usd", "1",
            "--split", "dev", "--config", "full", "--runs", "1", "--allow-unknown-cost",
        ],
    )  # fmt: skip
    assert result.exit_code == 1
    assert result.exception is None or isinstance(result.exception, SystemExit)
    errors = [line for line in result.output.splitlines() if line.startswith("error: ")]
    assert len(errors) == 1, result.output
    assert "5 consecutive failed model calls" in errors[0]
    assert "False-verified rate" not in result.output
    assert len(provider.requests) == 5


def test_price_from_is_passed_on(setup: list[str], tmp_path: Path) -> None:
    result = runner.invoke(
        app, [*setup, "--split", "dev", "--runs", "1", "--price-from", str(tmp_path / "missing")]
    )
    assert result.exit_code == 1
    assert "--price-from" in result.output
