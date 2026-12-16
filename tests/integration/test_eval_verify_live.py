"""M2-17: a live test of `utux eval verify` on a synthetic release (rule 10).

The maintainer runs it before merge: `uv run pytest -m live
tests/integration/test_eval_verify_live.py`. It needs `OPENROUTER_API_KEY`
and the network (OpenRouter). It makes about 44 model calls, a few cents.

The release is the synthetic one of the unit tests (`tests/unit/eval_fakes`):
four invented claims about "synthetic method A", with invented abstracts and
labels that are not annotation. No real gold item is read. The test checks
that every configuration runs end to end with real models on the dev split
and that the record is written; it does not check the scores.
"""

import json
import os
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from utux.cli import app
from utux.schemas.project_config import ProjectConfig
from utux.workspace.layout import CONFIG_FILE

# The synthetic release lives with the unit tests' helpers.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "unit"))
from eval_fakes import DEV_SPECS, write_release

pytestmark = pytest.mark.live


@pytest.mark.skipif(
    not os.environ.get("OPENROUTER_API_KEY"), reason="OPENROUTER_API_KEY is not set"
)
def test_eval_verify_on_a_synthetic_release(tmp_path: Path) -> None:
    runner = CliRunner()
    project = tmp_path / "project"
    created = runner.invoke(
        app, ["init", str(project), "--budget-usd", "1", "--data-policy", "external_allowed"]
    )
    assert created.exit_code == 0, created.output
    path = project / CONFIG_FILE
    document = ProjectConfig.from_yaml(path.read_text(encoding="utf-8")).model_dump(mode="json")
    document["models"]["tiers"] = {
        "light": os.environ.get("UTUX_LIVE_LIGHT_MODEL", "openai/gpt-4o-mini"),
        "standard": os.environ.get("UTUX_LIVE_STANDARD_MODEL", "openai/gpt-4.1-mini"),
        "strong": os.environ.get("UTUX_LIVE_STRONG_MODEL", "anthropic/claude-haiku-5.5"),
    }
    path.write_text(ProjectConfig.validate_document(document, "c").to_yaml(), encoding="utf-8")
    release, sources = write_release(tmp_path / "release", DEV_SPECS)
    out = tmp_path / "evaluations"
    arguments = ["eval", "verify", "--gold", str(release), "--sources", str(sources)]
    arguments += ["--split", "dev", "--project", str(project), "--out", str(out)]
    arguments += ["--budget-usd", "1", "--runs", "1", "--allow-unknown-cost"]
    result = runner.invoke(app, arguments)
    print(result.output)
    assert result.exit_code == 0, result.output
    for name in ("full", "single_model", "s1_s3", "same_model"):
        assert f"{name}, run 1: 4 claims" in result.output
    record = json.loads((out / "ev-0001" / "evaluation.json").read_text(encoding="utf-8"))
    assert set(record["configurations"]) == {"full", "single_model", "s1_s3", "same_model"}
    for configuration in record["configurations"].values():
        (run,) = configuration["runs"]
        assert run["metrics"]["claims"]["claims"] == 4
        assert run["cost"]["calls"] > 0
    assert (out / "ev-0001" / "runs" / "full-r1" / "predictions.jsonl").is_file()
