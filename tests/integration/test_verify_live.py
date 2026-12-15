"""M2-16: a live test of `utux verify --document` (rule 10).

The maintainer runs it before merge: `uv run pytest -m live
tests/integration/test_verify_live.py`. It needs `OPENROUTER_API_KEY` and
the network (OpenRouter, arXiv, OpenAlex). It costs about a cent.

The document is synthetic: two sentences written for this test. The two
references are real, open arXiv preprints, cited by their arXiv ids. The test
checks that the whole path works with real services: the references pass
the existence check, their abstracts are stored, every claim gets a ledger
entry with a valid status, and `verification.md` is written. It does not
check that the claims are verified: that is what the pilot measures.
"""

import os
from pathlib import Path

import pytest
from typer.testing import CliRunner

from utux.cli import app
from utux.schemas.claim_ledger import ClaimLedgerEntry
from utux.schemas.project_config import ProjectConfig
from utux.workspace.layout import CLAIM_LEDGER_FILE, CONFIG_FILE

pytestmark = pytest.mark.live

DOCUMENT = """# A synthetic note

The Transformer relies on attention alone and uses neither recurrence nor
convolutions [@vaswani2017].

Residual learning eased the training of networks far deeper than those used
before [@he2015].
"""
BIB = """@misc{vaswani2017,
  title = {Attention Is All You Need},
  author = {Vaswani, Ashish and Shazeer, Noam and Parmar, Niki},
  year = {2017},
  eprint = {1706.03762},
  archiveprefix = {arXiv},
}

@misc{he2015,
  title = {Deep Residual Learning for Image Recognition},
  author = {He, Kaiming and Zhang, Xiangyu and Ren, Shaoqing and Sun, Jian},
  year = {2015},
  eprint = {1512.03385},
  archiveprefix = {arXiv},
}
"""


@pytest.mark.skipif(
    not os.environ.get("OPENROUTER_API_KEY"), reason="OPENROUTER_API_KEY is not set"
)
def test_verify_a_document_with_real_services(tmp_path: Path) -> None:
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
    # The first run has no past calls, so every price is unknown.
    document["budget"]["allow_unknown_cost"] = True
    path.write_text(ProjectConfig.validate_document(document, "c").to_yaml(), encoding="utf-8")
    paper = tmp_path / "note.md"
    paper.write_text(DOCUMENT, encoding="utf-8")
    bib = tmp_path / "note.bib"
    bib.write_text(BIB, encoding="utf-8")
    result = runner.invoke(
        app, ["verify", str(project), "--document", str(paper), "--bib", str(bib)]
    )
    print(result.output)
    assert result.exit_code in (0, 1), result.output
    assert "removed" not in result.output.lower(), result.output
    entries = [
        ClaimLedgerEntry.from_json(line, "ledger")
        for line in (project / CLAIM_LEDGER_FILE).read_text(encoding="utf-8").splitlines()
    ]
    assert entries
    assert all(entry.span.file == "paper/note.md" for entry in entries)
    assert list((project / "sources").glob("*.txt"))
    assert (project / "verification.md").is_file()
