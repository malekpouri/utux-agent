"""PR #48 review: the `utux gold` commands, thin over `utux.evalkit.annotation`.

The pool is the synthetic fixture of `tests/fixtures/annotation_pool`; the
claims and labels below stand in for the annotators and are synthetic.
"""

import json
import re
import shutil
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from utux.cli import app
from utux.evalkit.gold import read_gold_release
from utux.schemas.claim_ledger import CheckedText
from utux.sources.passages import split_passages
from utux.workspace.hashing import hash_file

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
POOL = FIXTURES / "annotation_pool" / "valid" / "synthetic_natural.json"
runner = CliRunner(env={"NO_COLOR": "1", "TERM": "dumb"})

CLAIMS = [
    {
        "span": [0, 47],
        "text": "Method A outperforms method B on dataset X.",
        "kind": "finding",
        "citations": ["doi:10.0000/synthetic"],
    },
    {"span": [48, 65], "text": "Method A is fast.", "kind": "method", "citations": []},
]


def _gold(*arguments: str) -> tuple[int, str]:
    result = runner.invoke(app, ["gold", *arguments])
    return result.exit_code, result.output


def _write(path: Path, document: object) -> Path:
    path.write_text(json.dumps(document, indent=2), encoding="utf-8")
    return path


def _batch(directory: Path, phase: str, annotator: str, *extra: str) -> dict[str, Any]:
    code, output = _gold(
        "batch",
        str(POOL),
        "--phase",
        phase,
        "--annotator",
        annotator,
        "--batch-id",
        "b01",
        "--out",
        str(directory),
        *extra,
    )
    assert code == 0, output
    path = directory / f"batch-b01-{annotator}-{phase}.json"
    assert str(path) in output
    loaded: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return loaded


def _work(batch: dict[str, Any], items: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "phase": batch["phase"],
        "batch_id": batch["batch_id"],
        "batch_hash": batch["batch_hash"],
        "annotator": batch["annotator"],
        "items": items,
    }


def _passage_id(index: int) -> str:
    """A passage id of the pool's source, from the shared splitter (M2-02)."""
    source = json.loads(POOL.read_text(encoding="utf-8"))["items"][0]["sources"][0]
    passages = split_passages(source["text"], CheckedText(source["checked_text"]))
    return passages[index].passage_id


def _labels(status: str) -> list[dict[str, Any]]:
    pair = {
        "source_id": "doi:10.0000/synthetic",
        "evidence_spans": [{"passage_id": _passage_id(1), "offsets": [20, 43]}],
        "agreement_label": "entails",
        "scope_flags": [],
        "note": None,
    }
    claims = [
        {
            "claim_id": "G0001-c1",
            "status": status,
            "expert_would_review": False,
            "note": None,
            "pairs": [pair],
        },
        {
            "claim_id": "G0001-c2",
            "status": "insufficient_evidence",
            "expert_would_review": False,
            "note": None,
            "pairs": [],
        },
    ]
    return [{"item_id": "G0001", "claims": claims, "flag": None, "minutes": None}]


@pytest.mark.parametrize(
    "command",
    ["pool-check", "batch", "import", "merge", "agreement", "split-report", "freeze"],
)
def test_every_gold_command_has_help(command: str) -> None:
    code, output = _gold(command, "--help")
    assert code == 0, output
    assert "Usage" in output


def test_pool_check_reports_a_valid_pool_and_refuses_an_invalid_one(tmp_path: Path) -> None:
    code, output = _gold("pool-check", str(POOL))
    assert code == 0, output
    assert "1 item" in output
    broken = json.loads(POOL.read_text(encoding="utf-8"))
    broken["items"].append(broken["items"][0])
    code, output = _gold("pool-check", str(_write(tmp_path / "pool.json", broken)))
    assert code == 1
    assert "duplicate_item_id" in output


def test_from_pool_to_frozen_release(tmp_path: Path) -> None:
    # Phase 1: two batches, the page beside them, two claim lists.
    first = _batch(tmp_path, "claim_extraction", "a03")
    second = _batch(tmp_path, "claim_extraction", "a07")
    assert (tmp_path / "annotation_page.html").is_file()
    item = {"item_id": "G0001", "claims": CLAIMS, "flag": None, "minutes": 5}
    work_a = _write(tmp_path / "work-a03-1.json", _work(first, [item]))
    work_b = _write(tmp_path / "work-a07-1.json", _work(second, [item]))
    batch_a = tmp_path / "batch-b01-a03-claim_extraction.json"
    batch_b = tmp_path / "batch-b01-a07-claim_extraction.json"
    code, output = _gold("import", str(batch_a), str(work_a))
    assert code == 0, output
    assert "1 item" in output
    code, output = _gold(
        "agreement", str(POOL), str(batch_a), str(work_a), str(batch_b), str(work_b)
    )
    assert code == 0, output
    assert "Claim extraction" in output
    references = tmp_path / "references.json"
    disagreements = tmp_path / "disagreements-1.json"
    code, output = _gold(
        "merge",
        str(POOL),
        str(batch_a),
        str(work_a),
        str(batch_b),
        str(work_b),
        "--out",
        str(references),
        "--disagreements",
        str(disagreements),
    )
    assert code == 0, output
    assert json.loads(disagreements.read_text(encoding="utf-8")) == []

    # Phase 2: batches with the reference claims, two label sets that differ once.
    third = _batch(tmp_path, "labelling", "a03", "--references", str(references))
    fourth = _batch(tmp_path, "labelling", "a07", "--references", str(references))
    labels_a = _write(tmp_path / "work-a03-2.json", _work(third, _labels("verified")))
    labels_b = _write(tmp_path / "work-a07-2.json", _work(fourth, _labels("partially_supported")))
    batch_c = tmp_path / "batch-b01-a03-labelling.json"
    batch_d = tmp_path / "batch-b01-a07-labelling.json"
    code, output = _gold(
        "agreement",
        str(POOL),
        str(batch_c),
        str(labels_a),
        str(batch_d),
        str(labels_b),
        "--references",
        str(references),
        "--json",
    )
    assert code == 0, output
    assert json.loads(output)["status"]["raw_agreement"] == 0.5
    items = tmp_path / "items.jsonl"
    disagreements = tmp_path / "disagreements-2.json"
    merge = [
        "merge",
        str(POOL),
        str(batch_c),
        str(labels_a),
        str(batch_d),
        str(labels_b),
        "--references",
        str(references),
        "--out",
        str(items),
        "--disagreements",
        str(disagreements),
    ]
    code, output = _gold(*merge)
    assert code == 0, output
    (left,) = json.loads(disagreements.read_text(encoding="utf-8"))
    assert (left["level"], left["target"]) == ("claim", "G0001-c1")
    assert items.read_text(encoding="utf-8") == ""

    # The adjudicator decides, and the merge makes the item, without a split.
    adjudication = _write(
        tmp_path / "adjudication.json",
        {
            "schema_version": 1,
            "phase": "labelling",
            "adjudicator": "a01",
            "claims": [
                {
                    "claim_id": "G0001-c1",
                    "status": "partially_supported",
                    "expert_would_review": True,
                    "reason": "Synthetic reason.",
                }
            ],
        },
    )
    code, output = _gold(*merge, "--adjudication", str(adjudication))
    assert code == 0, output
    (made,) = read_gold_release(items)
    assert made.split is None

    # The split report and the freeze set the split from the seed.
    code, output = _gold("split-report", str(items), "--seed", "7")
    assert code == 0, output
    assert "Items:" in output
    release = tmp_path / "release.jsonl"
    code, output = _gold("freeze", str(items), "--seed", "7", "--out", str(release))
    assert code == 0, output
    (frozen,) = read_gold_release(release)
    assert frozen.split is not None
    assert hash_file(release) in output


def test_freeze_refuses_a_release_with_problems_and_an_existing_file(tmp_path: Path) -> None:
    source = FIXTURES / "gold_release" / "synthetic_release.jsonl"
    lines = source.read_text(encoding="utf-8").splitlines(keepends=True)
    broken = tmp_path / "items.jsonl"
    broken.write_text(lines[0] + lines[0], encoding="utf-8")
    code, output = _gold("freeze", str(broken), "--seed", "1", "--out", str(tmp_path / "r.jsonl"))
    assert code == 1
    assert "duplicate_item_id" in output
    assert not (tmp_path / "r.jsonl").exists()
    good = tmp_path / "good.jsonl"
    shutil.copy(source, good)
    (tmp_path / "taken.jsonl").write_text("", encoding="utf-8")
    code, output = _gold("freeze", str(good), "--seed", "1", "--out", str(tmp_path / "taken.jsonl"))
    assert code == 1
    assert "exists" in output


def test_import_reports_every_problem_of_a_work_file(tmp_path: Path) -> None:
    batch = _batch(tmp_path, "claim_extraction", "a03")
    wrong = dict(CLAIMS[0], citations=["doi:10.0000/other"])
    work = _write(
        tmp_path / "work.json",
        _work(batch, [{"item_id": "G0001", "claims": [wrong], "flag": None, "minutes": None}]),
    )
    code, output = _gold("import", str(tmp_path / "batch-b01-a03-claim_extraction.json"), str(work))
    assert code == 1
    assert re.search(r"unknown_source", output)


# M0-15b: utux gold import-public, on a synthetic SciClaimEval release.


def test_import_public_writes_items_and_prints_counts_only(tmp_path: Path) -> None:
    data = tmp_path / "sciclaimeval" / "data"
    (data / "tables_json" / "dev").mkdir(parents=True)
    sample = {
        "claim_id": "val_tab_0001",
        "claim": "Synthetic model Alpha beats Beta.",
        "label": "Supported",
        "evi_type": "table",
        "use_context": "no",
        "context": "",
        "domain": "ml",
        "paper_id": "synthetic-paper",
        "license_name": "CC BY 4.0",
    }
    figure = dict(sample, claim_id="val_fig_0002", evi_type="figure")
    _write(data / "dev_task1_release.json", [sample, figure])
    _write(
        data / "tables_json" / "dev" / "val_tab_0001.json",
        {
            "table_caption": "Synthetic table.",
            "table_column_names": ["Model", "Score"],
            "table_content_values": [["Alpha", "2"], ["Beta", "1"]],
        },
    )
    out = tmp_path / "items" / "sciclaimeval"
    code, output = _gold(
        "import-public", "sciclaimeval", str(tmp_path / "sciclaimeval"), "--out", str(out)
    )
    assert code == 0, output
    assert len(read_gold_release(out / "items.jsonl")) == 1
    assert len(list((out / "sources").iterdir())) == 1
    counts = json.loads(output[output.index("{") :])
    assert counts["items"] == 1
    assert counts["dropped"] == {"dev": {"evidence_figure": 1}}
    assert "Alpha" not in output


def test_import_public_refuses_an_output_inside_a_git_work_tree(tmp_path: Path) -> None:
    (tmp_path / "repo" / ".git").mkdir(parents=True)
    data = tmp_path / "sciclaimeval" / "data"
    data.mkdir(parents=True)
    _write(data / "dev_task1_release.json", [])
    code, output = _gold(
        "import-public",
        "sciclaimeval",
        str(tmp_path / "sciclaimeval"),
        "--out",
        str(tmp_path / "repo" / "out"),
    )
    assert code == 1
    assert "git work tree" in output


# M0-15c: perturb, sample and audit on the synthetic corpus, counts only.


def _imported(tmp_path: Path) -> list[str]:
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "unit"))
    from synthetic_gold_corpus import _sciclaimeval, _scifact

    from utux.evalkit.gold import PublicDataset
    from utux.evalkit.public import import_public, write_public_import

    data = tmp_path / "data"
    out = []
    for dataset, make in (
        (PublicDataset.SCIFACT, _scifact),
        (PublicDataset.SCICLAIMEVAL, _sciclaimeval),
    ):
        directory = tmp_path / "items" / dataset.value
        write_public_import(directory, import_public(dataset, make(data)))
        out += ["--imported", str(directory)]
    return out


def test_sample_then_rule_perturbations_then_the_v0_sample(tmp_path: Path) -> None:
    imported = _imported(tmp_path)
    sizes = ["--scifact-per-status", "1", "--sciclaimeval-per-status", "1", "--perturbations", "3"]
    code, output = _gold("sample", *imported, *sizes, "--seed", "11", "--out", str(tmp_path / "s"))
    assert code == 0, output
    parents = tmp_path / "s" / "parents.jsonl"
    assert len(read_gold_release(parents)) == 5
    code, output = _gold(
        "perturb",
        *imported,
        "--parents",
        str(parents),
        "--method",
        "rules",
        "--seed",
        "7",
        "--out",
        str(tmp_path / "p"),
    )
    assert code == 0, output
    assert "Drug" not in output
    assert "Alpha" not in output
    rules = tmp_path / "p" / "perturbed-rules.jsonl"
    code, output = _gold(
        "sample",
        *imported,
        *sizes,
        "--perturbed",
        str(rules),
        "--seed",
        "11",
        "--out",
        str(tmp_path / "v0"),
    )
    assert code == 0, output
    release = read_gold_release(tmp_path / "v0" / "v0.jsonl")
    assert all(item.split is not None for item in release)
    assert (tmp_path / "v0" / "sample-record.json").is_file()
    assert any((tmp_path / "v0" / "sources").iterdir())
    assert "Drug" not in output
    assert "Alpha" not in output


def test_gemini_perturbations_refuse_to_start_without_the_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    imported = _imported(tmp_path)
    code, output = _gold(
        "perturb",
        *imported,
        "--method",
        "gemini",
        "--max-cost-usd",
        "1",
        "--out",
        str(tmp_path / "g"),
    )
    assert code == 1
    assert "GEMINI_API_KEY" in output


def test_gemini_perturbations_need_a_cost_cap(tmp_path: Path) -> None:
    imported = _imported(tmp_path)
    code, output = _gold("perturb", *imported, "--method", "gemini", "--out", str(tmp_path / "g"))
    assert code != 0
    assert "max-cost-usd" in output


def test_existence_items_search_titles_and_write_items(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The command makes network calls through OpenAlex; here a synthetic
    # search stands in for it.
    from utux.cli import gold as gold_cli
    from utux.interfaces.literature_source import WorkMetadata
    from utux.schemas.source_record import Author

    class _Search:
        name = "openalex"
        is_external = True

        def search(self, query: str, limit: int) -> tuple[WorkMetadata, ...]:
            number = abs(hash(query)) % 1000
            return (
                WorkMetadata(
                    identifier=f"doi:10.0000/synthetic-{number}",
                    title=query,
                    authors=(Author(display_name=f"Ann Synthetic{number}"),),
                    year=2010 + number % 10,
                ),
            )

    monkeypatch.setattr(gold_cli, "_openalex_search", lambda log: _Search())
    imported = _imported(tmp_path)
    code, output = _gold("sample", *imported, "--scifact-per-status", "1",
                         "--sciclaimeval-per-status", "1", "--seed", "11",
                         "--out", str(tmp_path / "s"))  # fmt: skip
    assert code == 0, output
    code, output = _gold(
        "existence-items", "--scifact", str(tmp_path / "data" / "scifact"),
        "--release", str(tmp_path / "s" / "parents.jsonl"), "--seed", "4",
        "--out", str(tmp_path / "e"),
    )  # fmt: skip
    assert code == 0, output
    from utux.evalkit.existence_items import ExistenceItem

    lines = (tmp_path / "e" / "existence-items.jsonl").read_text().splitlines()
    items = [ExistenceItem.from_json(line) for line in lines]
    assert items
    assert any(not item.expected_exists for item in items)
    assert "Synthetic" not in output


# The maintainer's Gemini trial (2026-11-30) ----------------------------------------


def _gold_result(*arguments: str):  # type: ignore[no-untyped-def]
    return runner.invoke(app, ["gold", *arguments])


def _assert_one_line_error(result, *expected: str) -> None:  # type: ignore[no-untyped-def]
    assert result.exit_code == 1, result.output
    # Typed and printed: an exit, never an exception with a traceback.
    assert isinstance(result.exception, SystemExit), result.exception
    lines = result.stderr.strip().splitlines()
    assert len(lines) == 1, result.stderr
    assert lines[0].startswith("error: ")
    for text in expected:
        assert text in lines[0]
    assert "Traceback" not in result.output


def test_sample_refuses_a_perturbed_file_with_no_items(tmp_path: Path) -> None:
    imported = _imported(tmp_path)
    sizes = ["--scifact-per-status", "1", "--sciclaimeval-per-status", "1", "--perturbations", "3"]
    empty = tmp_path / "perturbed-gemini.jsonl"
    empty.write_text("", encoding="utf-8")
    common = [*imported, *sizes, "--perturbed", str(empty), "--seed", "11"]
    result = _gold_result("sample", *common, "--out", str(tmp_path / "v0"))
    _assert_one_line_error(result, str(empty), "no items", "--allow-empty")
    assert not (tmp_path / "v0" / "v0.jsonl").exists()
    code, output = _gold("sample", *common, "--allow-empty", "--out", str(tmp_path / "v0"))
    assert code == 0, output
    assert (tmp_path / "v0" / "v0.jsonl").is_file()


def _missing_file_cases(tmp: Path) -> list[list[str]]:
    gone = str(tmp / "missing.json")
    out = str(tmp / "out")
    four = [gone, gone, gone, gone]
    return [
        ["pool-check", gone],
        ["batch", gone, "--phase", "claim_extraction", "--annotator", "a03",
         "--batch-id", "b01", "--out", out],
        ["import", gone, gone],
        ["merge", gone, *four, "--out", out, "--disagreements", out],
        ["agreement", gone, *four],
        ["split-report", gone, "--seed", "1"],
        ["freeze", gone, "--seed", "1", "--out", str(tmp / "release.jsonl")],
        ["import-public", "scifact", gone, "--out", out],
        ["perturb", "--imported", gone, "--method", "rules", "--out", out],
        ["sample", "--imported", gone, "--seed", "1", "--out", out],
        ["audit", "export", "--release", gone, "--seed", "1", "--out", out],
        ["audit", "score", "--release", gone, "--key", gone, "--sheet", gone,
         "--annotator", "a01", "--out", str(tmp / "scored.jsonl")],
        ["existence-items", "--scifact", gone, "--release", gone, "--seed", "1", "--out", out],
    ]  # fmt: skip


@pytest.mark.parametrize("case", range(13))
def test_every_gold_command_reports_a_missing_file_in_one_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: int
) -> None:
    monkeypatch.chdir(tmp_path)
    arguments = _missing_file_cases(tmp_path)[case]
    _assert_one_line_error(_gold_result(*arguments), "missing.json")


def test_audit_score_reports_a_missing_key_file_in_one_line(tmp_path: Path) -> None:
    release = tmp_path / "v0.jsonl"
    release.write_text("", encoding="utf-8")
    sheet = tmp_path / "audit-sheet.csv"
    sheet.write_text("row,claim,evidence,status\n", encoding="utf-8")
    result = _gold_result(
        "audit", "score", "--release", str(release), "--key", str(tmp_path / "audit-key.json"),
        "--sheet", str(sheet), "--annotator", "a01", "--out", str(tmp_path / "scored.jsonl"),
    )  # fmt: skip
    _assert_one_line_error(result, "audit-key.json")


@pytest.mark.parametrize("content", ["not json", "[1, 2]", '{"r01": 5}'])
def test_audit_score_reports_a_key_file_that_is_not_a_key_in_one_line(
    tmp_path: Path, content: str
) -> None:
    release = tmp_path / "v0.jsonl"
    release.write_text("", encoding="utf-8")
    key = tmp_path / "audit-key.json"
    key.write_text(content, encoding="utf-8")
    sheet = tmp_path / "audit-sheet.csv"
    sheet.write_text("row,claim,evidence,status\n", encoding="utf-8")
    result = _gold_result(
        "audit", "score", "--release", str(release), "--key", str(key),
        "--sheet", str(sheet), "--annotator", "a01", "--out", str(tmp_path / "scored.jsonl"),
    )  # fmt: skip
    _assert_one_line_error(result, "audit-key.json")


def test_gemini_run_stops_after_consecutive_failures_with_a_clear_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from utux.cli import gold as gold_cli
    from utux.errors import ModelRateLimitError
    from utux.providers.scripted import ScriptedFailure, ScriptedModelProvider

    monkeypatch.setenv("GEMINI_API_KEY", "synthetic-not-a-key")
    failure = ScriptedFailure(ModelRateLimitError("gemini: HTTP 429: synthetic", None))
    provider = ScriptedModelProvider([failure] * 50, name="gemini")
    monkeypatch.setattr(gold_cli, "gemini_provider", lambda **_: provider)
    imported = _imported(tmp_path)
    result = _gold_result(
        "perturb", *imported, "--method", "gemini", "--max-cost-usd", "1", "--per-type", "2",
        "--requests-per-minute", "60000", "--out", str(tmp_path / "g"),
    )  # fmt: skip
    assert result.exit_code == 1, result.output
    assert len(provider.requests) == 5
    assert "5 consecutive failed calls" in result.stderr
    assert '"stopped_by": "consecutive_failures"' in result.stdout
    # What was made is still written, so the run can be read.
    assert (tmp_path / "g" / "perturbed-gemini.jsonl").is_file()


def test_perturb_has_a_requests_per_minute_option() -> None:
    code, output = _gold("perturb", "--help")
    assert code == 0
    assert "--requests-per-minute" in output


def test_a_missing_file_found_late_is_still_one_line(tmp_path: Path) -> None:
    # The release reads, but the SciFact directory it then needs is missing.
    release = tmp_path / "parents.jsonl"
    release.write_text("", encoding="utf-8")
    result = _gold_result(
        "existence-items", "--scifact", str(tmp_path / "no-scifact"), "--release", str(release),
        "--seed", "1", "--out", str(tmp_path / "e"),
    )  # fmt: skip
    _assert_one_line_error(result, "corpus.jsonl")


def test_perturb_allows_only_the_two_pinned_models(tmp_path: Path) -> None:
    imported = _imported(tmp_path)
    result = _gold_result(
        "perturb", *imported, "--method", "gemini", "--max-cost-usd", "1",
        "--model", "gemini-2.5-flash", "--out", str(tmp_path / "g"),
    )  # fmt: skip
    assert result.exit_code == 2
    # The refusal is boxed and wrapped to the terminal's width.
    assert "gemini-3.1-flash-lite" in re.sub(r"[\s\u2502]+", "", result.output)
    from utux.cli import gold as gold_cli

    # The help wraps the choices mid-word, so the choices are read directly.
    assert [m.value for m in gold_cli.GeminiModel] == ["gemini-3.8-flash", "gemini-3.1-flash-lite"]


def test_perturb_runs_writer_and_checker_on_the_chosen_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from utux.cli import gold as gold_cli
    from utux.providers.scripted import ScriptedModelProvider, ScriptedReply

    monkeypatch.setenv("GEMINI_API_KEY", "synthetic-not-a-key")
    reply = ScriptedReply(content=json.dumps({"not_applicable": True}), cost_usd=None)
    provider = ScriptedModelProvider([reply] * 200, name="gemini")
    asked: list[str] = []

    def fake(**options: object) -> ScriptedModelProvider:
        asked.append(str(options["model"]))
        return provider

    monkeypatch.setattr(gold_cli, "gemini_provider", fake)
    imported = _imported(tmp_path)
    result = _gold_result(
        "perturb", *imported, "--method", "gemini", "--max-cost-usd", "1", "--per-type", "1",
        "--model", "gemini-3.1-flash-lite", "--requests-per-minute", "60000",
        "--out", str(tmp_path / "g"),
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    assert asked == ["gemini-3.1-flash-lite"]
    assert {r.model for r in provider.requests} == {"gemini-3.1-flash-lite"}
    events = (tmp_path / "g" / "events.jsonl").read_text().splitlines()
    assert events
    for line in events:
        data = json.loads(line)["data"]
        assert data["writer_model"] == data["checker_model"] == "gemini-3.1-flash-lite"


def test_perturb_defaults_to_the_gold_v0_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Gold v0 is built with gemini-3.1-flash-lite, so a run without --model
    # cannot mix in another model (maintainer, 2026-11-30).
    from utux.cli import gold as gold_cli
    from utux.providers.scripted import ScriptedModelProvider, ScriptedReply

    monkeypatch.setenv("GEMINI_API_KEY", "synthetic-not-a-key")
    reply = ScriptedReply(content=json.dumps({"not_applicable": True}), cost_usd=None)
    provider = ScriptedModelProvider([reply] * 200, name="gemini")
    asked: list[str] = []

    def fake(**options: object) -> ScriptedModelProvider:
        asked.append(str(options["model"]))
        return provider

    monkeypatch.setattr(gold_cli, "gemini_provider", fake)
    imported = _imported(tmp_path)
    result = _gold_result(
        "perturb", *imported, "--method", "gemini", "--max-cost-usd", "1", "--per-type", "1",
        "--requests-per-minute", "60000", "--out", str(tmp_path / "g"),
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    assert asked == ["gemini-3.1-flash-lite"]
    assert {r.model for r in provider.requests} == {"gemini-3.1-flash-lite"}


def test_audit_report_prints_the_breakdown_and_changes_no_file(tmp_path: Path) -> None:
    # A synthetic release, key and filled sheet; the command only reads them.
    imported = _imported(tmp_path)
    sizes = ["--scifact-per-status", "1", "--sciclaimeval-per-status", "1", "--perturbations", "3"]
    code, output = _gold("sample", *imported, *sizes, "--seed", "11", "--out", str(tmp_path / "s"))
    assert code == 0, output
    release = tmp_path / "s" / "parents.jsonl"
    items = read_gold_release(release)
    key = {f"r{n:02d}": item.item_id for n, item in enumerate(items, start=1)}
    (tmp_path / "audit").mkdir()
    key_file = _write(tmp_path / "audit" / "audit-key.json", key)
    lines = ["row,claim,evidence,status"]
    lines += [f"{row},Synthetic claim.,Synthetic evidence.,verified" for row in key]
    sheet = tmp_path / "audit" / "audit-sheet.csv"
    sheet.write_text("\n".join(lines) + "\n", encoding="utf-8")
    before = {p: hash_file(p) for p in sorted(tmp_path.rglob("*")) if p.is_file()}
    result = _gold_result(
        "audit", "report", "--release", str(release), "--key", str(key_file),
        "--sheet", str(sheet),
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    after = {p: hash_file(p) for p in sorted(tmp_path.rglob("*")) if p.is_file()}
    assert after == before
    assert "Synthetic claim" not in result.output
    assert "Synthetic evidence" not in result.output
    normalised = [" ".join(line.split()) for line in result.output.splitlines()]
    first = items[0]
    assert (
        f"r01 public {first.provenance.dataset.value if first.provenance else ''} "
        f"{first.claims[0].status.value} verified "
        f"{'agree' if first.claims[0].status.value == 'verified' else 'disagree'}"
    ) in normalised
    assert any(line.startswith("all ") for line in normalised)


def test_audit_report_reports_a_missing_sheet_in_one_line(tmp_path: Path) -> None:
    release = tmp_path / "v0.jsonl"
    release.write_text("", encoding="utf-8")
    key = _write(tmp_path / "audit-key.json", {})
    result = _gold_result(
        "audit", "report", "--release", str(release), "--key", str(key),
        "--sheet", str(tmp_path / "missing.csv"),
    )  # fmt: skip
    _assert_one_line_error(result, "missing.csv")


def test_audit_export_takes_types_and_leaves_out_the_first_audits_items(tmp_path: Path) -> None:
    imported = _imported(tmp_path)
    sizes = ["--scifact-per-status", "1", "--sciclaimeval-per-status", "1", "--perturbations", "20"]
    code, output = _gold("sample", *imported, *sizes, "--seed", "1", "--out", str(tmp_path / "s"))
    assert code == 0, output
    parents = tmp_path / "s" / "parents.jsonl"
    code, output = _gold(
        "perturb", *imported, "--parents", str(parents), "--method", "rules", "--seed", "7",
        "--out", str(tmp_path / "p"),
    )  # fmt: skip
    assert code == 0, output
    code, output = _gold(
        "sample", *imported, *sizes, "--perturbed", str(tmp_path / "p" / "perturbed-rules.jsonl"),
        "--seed", "1", "--out", str(tmp_path / "v0"),
    )  # fmt: skip
    assert code == 0, output
    release = tmp_path / "v0" / "v0.jsonl"
    number = sorted(i.item_id for i in read_gold_release(release) if i.item_id.startswith("G32"))
    # Seed 1 draws both parents with a number change; the first audit had one.
    assert len(number) == 2
    first = _write(tmp_path / "first-key.json", {"r01": number[0]})
    result = _gold_result(
        "audit", "export", "--release", str(release), "--seed", "3", "--out", str(tmp_path / "a2"),
        "--exclude-key", str(first), "--types", "number_change", "--per-type", "1",
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    key = json.loads((tmp_path / "a2" / "audit-key.json").read_text(encoding="utf-8"))
    assert list(key.values()) == [number[1]]
    # Asking for more than is left is refused in one line.
    result = _gold_result(
        "audit", "export", "--release", str(release), "--seed", "3", "--out", str(tmp_path / "a3"),
        "--exclude-key", str(first), "--types", "number_change", "--per-type", "2",
    )  # fmt: skip
    _assert_one_line_error(result, "number_change")


def test_audit_export_refuses_an_unknown_type(tmp_path: Path) -> None:
    release = tmp_path / "v0.jsonl"
    release.write_text("", encoding="utf-8")
    result = _gold_result(
        "audit", "export", "--release", str(release), "--seed", "3", "--out", str(tmp_path / "a"),
        "--types", "overreach",
    )  # fmt: skip
    assert result.exit_code == 2


def _audit_release(tmp_path: Path) -> Path:
    """A synthetic sample with rule perturbations, enough for a typed audit draw."""
    imported = _imported(tmp_path)
    sizes = ["--scifact-per-status", "1", "--sciclaimeval-per-status", "1", "--perturbations", "20"]
    code, output = _gold("sample", *imported, *sizes, "--seed", "1", "--out", str(tmp_path / "s"))
    assert code == 0, output
    code, output = _gold(
        "perturb", *imported, "--parents", str(tmp_path / "s" / "parents.jsonl"),
        "--method", "rules", "--seed", "7", "--out", str(tmp_path / "p"),
    )  # fmt: skip
    assert code == 0, output
    code, output = _gold(
        "sample", *imported, *sizes, "--perturbed", str(tmp_path / "p" / "perturbed-rules.jsonl"),
        "--seed", "1", "--out", str(tmp_path / "v0"),
    )  # fmt: skip
    assert code == 0, output
    return tmp_path / "v0" / "v0.jsonl"


@pytest.mark.parametrize("existing", ["audit-sheet.csv", "audit-key.json"])
def test_audit_export_refuses_to_overwrite_a_sheet_or_key(tmp_path: Path, existing: str) -> None:
    # The maintainer once re-exported and refilled a sheet by accident (2026-11-30).
    release = _audit_release(tmp_path)
    out = tmp_path / "audit"
    out.mkdir()
    (out / existing).write_text("a filled synthetic file\n", encoding="utf-8")
    arguments = [
        "audit", "export", "--release", str(release), "--seed", "3", "--out", str(out),
        "--types", "number_change", "--per-type", "1",
    ]  # fmt: skip
    result = _gold_result(*arguments)
    _assert_one_line_error(result, existing, "--force")
    assert (out / existing).read_text(encoding="utf-8") == "a filled synthetic file\n"
    assert sorted(p.name for p in out.iterdir()) == [existing]
    result = _gold_result(*arguments, "--force")
    assert result.exit_code == 0, result.output
    assert (out / existing).read_text(encoding="utf-8") != "a filled synthetic file\n"
