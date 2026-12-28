"""M2-20: the README's "Checking a document" example, run as written.

The commands, the edit of `utux.yaml`, the Markdown document and the BibTeX
entry are read from the README, so the test fails when the page and the
tool drift apart. The example cites a real paper, "Array programming with
NumPy" (Nature, 2020, CC BY 4.0; DOI and licence checked on OpenAlex on
2026-12-20). The test reaches no network and calls no model: the literature
source and the model are scripted, and the source text they give is a
synthetic stand-in written for this test, not the paper's text.
"""

import importlib
import json
import re
import shlex
from pathlib import Path

import pytest
from typer.testing import CliRunner

from utux.cli import app
from utux.interfaces.literature_source import FetchedSource, WorkMetadata
from utux.interfaces.model_provider import ModelRequest, ModelResponse
from utux.providers.scripted import ScriptedModelProvider, ScriptedReply
from utux.schemas.claim_ledger import CheckedText, ClaimLedgerEntry
from utux.schemas.source_record import Author, SourceVersion
from utux.sources.passages import split_passages
from utux.sources.scripted import ScriptedLiteratureSource
from utux.workspace.layout import CLAIM_LEDGER_FILE

ROOT = Path(__file__).resolve().parents[2]
README = ROOT / "README.md"
verify_module = importlib.import_module("utux.verification.verify")
runner = CliRunner(env={"NO_COLOR": "1", "TERM": "dumb", "COLUMNS": "200"})

SOURCE = "doi:10.1038/s41586-020-2649-2"
SYNTHETIC_TEXT = (
    "Synthetic stand-in text for the README test, not the paper's abstract. "
    "In this synthetic text, NumPy is the primary array programming library for the Python "
    "language. The synthetic text ends here."
)
"""What the scripted source returns as the abstract: synthetic, written for this test."""
KEY = "NumPy is the primary array programming library for the Python language"


@pytest.fixture(autouse=True)
def git_identity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = tmp_path / "synthetic.gitconfig"
    config.write_text(
        "[user]\n\tname = Synthetic Person\n\temail = person@example.org\n", encoding="utf-8"
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


def _section() -> str:
    text = README.read_text(encoding="utf-8")
    match = re.search(r"^## Checking a document\n(.*?)(?=^## |\Z)", text, re.MULTILINE | re.DOTALL)
    assert match is not None, "the README has no 'Checking a document' section"
    return match.group(1)


def _blocks(section: str, language: str) -> list[str]:
    return re.findall(rf"^```{language}\n(.*?)^```", section, re.MULTILINE | re.DOTALL)


def _utux(block: str) -> list[list[str]]:
    commands = [words for line in block.splitlines() if (words := shlex.split(line))]
    assert all(words[:3] == ["uv", "run", "utux"] for words in commands), commands
    return [words[3:] for words in commands]


class _Caller:
    """A stand-in for the logged model caller: scripted answers, in the order the check asks."""

    def __init__(self, answers: list[object]) -> None:
        self.provider = ScriptedModelProvider(
            [ScriptedReply(content=json.dumps(a)) for a in answers]
        )
        self.calls = 0
        self.models: list[str] = []

    def call(self, request: ModelRequest, **options: object) -> ModelResponse:
        self.calls += 1
        self.models.append(request.model)
        return self.provider.complete(request)


def _answers(document: str) -> list[object]:
    passage = next(
        p for p in split_passages(SYNTHETIC_TEXT, CheckedText.ABSTRACT) if KEY in p.text
    ).passage_id
    slots = {
        "population": [],
        "method": "numpy",
        "comparator": None,
        "outcome": ["array programming library for python"],
        "direction": "none",
        "magnitude": [],
        "conditions": [],
        "certainty": "established",
        "study_type": "other",
        "causal": False,
    }
    return [
        {
            "claims": [
                {
                    "text": KEY + ".",
                    "excerpt": KEY,
                    "citations": ["harris2020"],
                    "kind": "finding",
                }
            ]
        },
        {"candidates": [{"source_id": SOURCE, "passage_id": passage, "quote": KEY}]},
        {"labels": [{"pair": "1", "label": "entails", "sentence": KEY, "rationale": "Synthetic."}]},
        {"claim": slots, "evidence": [{"pair": "1", **slots}]},
        {
            "sources": [
                {"source_id": SOURCE, "label": "entails", "passage_id": passage, "quote": KEY}
            ]
        },
    ]


def _work() -> FetchedSource:
    return FetchedSource(
        metadata=WorkMetadata(
            identifier=SOURCE,
            title="Array programming with NumPy",
            authors=(Author(family="Harris", given="Charles R."),),
            year=2020,
        ),
        text=SYNTHETIC_TEXT,
        checked_text=CheckedText.ABSTRACT,
        source_version=SourceVersion.INDEX_ABSTRACT,
        licence=None,
        extraction_method="crossref_jats_abstract",
    )


def test_the_readme_document_example_works_as_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    section = _section()
    bash = _blocks(section, "bash")
    yaml = _blocks(section, "yaml")
    (markdown,) = _blocks(section, "markdown")
    (bibtex,) = _blocks(section, "bibtex")
    assert len(bash) == 2, "expected the init command, then verify and status"
    # One edit: unknown prices. The models come from the `default` profile (M3-02).
    assert len(yaml) == 2, "expected one edit: a text to replace and its replacement"
    assert "10.1038/s41586-020-2649-2" in bibtex
    assert "@harris2020" in markdown
    monkeypatch.chdir(tmp_path)
    (tmp_path / "example.md").write_text(markdown, encoding="utf-8")
    (tmp_path / "example.bib").write_text(bibtex, encoding="utf-8")
    (init,) = _utux(bash[0])
    result = runner.invoke(app, init)
    assert result.exit_code == 0, result.output
    project = tmp_path / init[1]
    config = project / "utux.yaml"
    text = config.read_text(encoding="utf-8")
    for before, after in zip(yaml[::2], yaml[1::2], strict=True):
        assert text.count(before) == 1, before
        text = text.replace(before, after)
    config.write_text(text, encoding="utf-8")
    caller = _Caller(_answers(markdown))
    sources = {
        "crossref": ScriptedLiteratureSource([_work()], name="crossref"),
        "openalex": ScriptedLiteratureSource([], name="openalex"),
        "arxiv": ScriptedLiteratureSource([], name="arxiv"),
    }
    monkeypatch.setattr(verify_module, "verify_services", lambda project: (caller, sources))
    verify, status = _utux(bash[1])
    result = runner.invoke(app, verify)
    assert result.exit_code == 0, result.output
    assert "Result: complete" in result.output
    assert caller.calls == 5
    # S1 and S2 light, S3 and S4 standard, S5 strong: the default profile's models.
    assert caller.models == [
        "openai/gpt-4o-mini",
        "openai/gpt-4o-mini",
        "openai/gpt-6.2-sol",
        "openai/gpt-6.2-sol",
        "anthropic/claude-sonnet-5.6",
    ]
    (entry,) = [
        ClaimLedgerEntry.from_json(line, "ledger")
        for line in (project / CLAIM_LEDGER_FILE).read_text(encoding="utf-8").splitlines()
    ]
    assert entry.status.value == "verified"
    assert (project / "verification.md").is_file()
    result = runner.invoke(app, status)
    assert result.exit_code == 0, result.output
