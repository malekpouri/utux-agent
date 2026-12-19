"""M2-18: the report of one dev run, `utux eval report` (maintainer, 2026-12-19).

Synthetic releases only (`eval_fakes`); no real gold item is read. The run is
the full protocol on the four synthetic dev items of `test_gold_scoring`:

| Item | Reference | S3 | S5 | Status |
| --- | --- | --- | --- | --- |
| G9100 | verified | entails | entails | verified |
| G9101 | contradicted (contradicts) | entails | entails | verified |
| G9102 | insufficient_evidence (neutral) | neutral | neutral | insufficient_evidence |
| G9103 | verified (entails) | entails | contradicts | insufficient_evidence |

By hand: two wrong statuses, contradicted -> verified (G9101) and verified ->
insufficient_evidence (G9103); one S3 and S5 disagreement, entails ->
contradicts (G9103); no failure. Each synthetic abstract has three
sentences, so two passage boundaries, none after a single capital letter.
"""

import json
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import pytest
from eval_fakes import DEV_SPECS, TEST_SPECS, FakeProvider, Spec
from eval_fakes import write_release as _write_release
from mcp_fakes import new_project
from test_gold_scoring import NOW
from test_support_check import _configure
from typer.testing import CliRunner

from utux.cli import app
from utux.errors import EvaluationRefusedError, GoldSetError
from utux.evalkit.evaluation_record import Configuration
from utux.evalkit.gold import GoldSplit, read_gold_release
from utux.evalkit.report import (
    MAX_EXAMPLES,
    REPORT_FILE,
    single_capital_boundaries,
    write_dev_report,
)
from utux.evalkit.scoring import evaluate_release

runner = CliRunner()


@pytest.fixture
def project(tmp_path: Path) -> Path:
    project = new_project(tmp_path / "system")
    _configure(project)
    return project


def _evaluation(
    project: Path,
    tmp_path: Path,
    specs: tuple[Spec, ...] = DEV_SPECS + TEST_SPECS,
    configurations: tuple[Configuration, ...] = (Configuration.FULL,),
) -> tuple[Path, Path, Path]:
    """Run a synthetic dev evaluation; return its directory, the release and its sources."""
    release, sources = _write_release(tmp_path / "release", specs)
    result = evaluate_release(
        release,
        sources=sources,
        split=GoldSplit.DEV,
        project=project,
        provider=FakeProvider(list(specs)),
        out=tmp_path / "out",
        budget_usd=Decimal(1),
        configurations=configurations,
        runs=1,
        allow_unknown_cost=True,
        seed=7,
        replicates=20,
        clock=lambda: NOW,
    )
    return result.directory, release, sources


def _report(project: Path, tmp_path: Path, **options: object) -> str:
    directory, release, sources = _evaluation(project, tmp_path)
    path = write_dev_report(directory, gold=release, sources=sources, **options)  # type: ignore[arg-type]
    assert path == directory / REPORT_FILE
    return path.read_text(encoding="utf-8")


# What the report holds ---------------------------------------------------------------------------


def test_the_header_names_the_run_and_says_it_holds_ids_only(project: Path, tmp_path: Path) -> None:
    text = _report(project, tmp_path)
    assert text.startswith("# Dev report: ev-0001, run full-r1\n")
    assert "synthetic-release.jsonl" in text
    assert "support_check@1" in text
    assert "Item ids only" in text
    assert "Claims: 4 scored, 0 ambiguous left out." in text


def test_the_report_holds_no_claim_or_source_text(project: Path, tmp_path: Path) -> None:
    text = _report(project, tmp_path)
    for spec in DEV_SPECS:
        assert spec.claim not in text
        assert spec.key_sentence not in text
        assert spec.source_id not in text
        assert "synthetic dataset" not in text


def test_per_step_scores(project: Path, tmp_path: Path) -> None:
    text = _report(project, tmp_path)
    for heading in (
        "### S2: evidence",
        "### S3: agreement label",
        "### S4: scope flags",
        "### S5: independent assessment",
        "### S6: status",
    ):
        assert heading in text
    assert "| False-verified rate | 0.5 | 1/2 |" in text
    assert "| Review load | 0.25 | 1/4 |" in text
    assert "Kappa, S3 against S5:" in text


def test_the_s3_confusion_table(project: Path, tmp_path: Path) -> None:
    text = _report(project, tmp_path)
    s3 = text.split("### S3: agreement label")[1].split("### S4")[0]
    header = "| Reference \\ S3 | entails | partial | neutral | contradicts | conflicting | none |"
    assert header in s3
    assert "| entails | 2 | 0 | 0 | 0 | 0 | 0 |" in s3
    assert "| neutral | 0 | 0 | 1 | 0 | 0 | 0 |" in s3
    assert "| contradicts | 1 | 0 | 0 | 0 | 0 | 0 |" in s3


def test_the_status_confusion_table(project: Path, tmp_path: Path) -> None:
    text = _report(project, tmp_path)
    s6 = text.split("### S6: status")[1].split("## Error groups")[0]
    header = (
        "| Reference \\ predicted | verified | partially_supported | contradicted "
        "| insufficient_evidence | unverified |"
    )
    assert header in s6
    assert "| verified | 1 | 0 | 0 | 1 | 0 |" in s6
    assert "| contradicted | 1 | 0 | 0 | 0 | 0 |" in s6
    assert "| insufficient_evidence | 0 | 0 | 0 | 1 | 0 |" in s6


def test_the_error_groups(project: Path, tmp_path: Path) -> None:
    text = _report(project, tmp_path)
    groups = text.split("## Error groups")[1].split("## Passage boundaries")[0]
    wrong = groups.split("### Wrong status")[1].split("### Failures")[0]
    assert wrong.index("| contradicted → verified | 1 | G9101 |") < wrong.index(
        "| verified → insufficient_evidence | 1 | G9103 |"
    )
    assert "None." in groups.split("### Failures")[1].split("### S3 and S5 disagree")[0]
    assert "| entails → contradicts | 1 | G9103 |" in groups.split("### S3 and S5 disagree")[1]


def test_the_boundary_count_of_the_run(project: Path, tmp_path: Path) -> None:
    text = _report(project, tmp_path)
    section = text.split("## Passage boundaries after a single capital letter")[1]
    assert "| 4 | 8 | 0 | 0 |" in section


def test_a_step_failure_is_a_failure_group(project: Path, tmp_path: Path) -> None:
    specs = (Spec(0, "dev", "verified", "entails", s3_invalid=True), *DEV_SPECS[1:])
    directory, release, sources = _evaluation(project, tmp_path, specs)
    text = write_dev_report(directory, gold=release, sources=sources).read_text("utf-8")
    failures = text.split("### Failures")[1].split("### S3 and S5 disagree")[0]
    assert "| SemanticAgreementError | 1 | G9100 |" in failures
    assert "| verified → unverified | 1 | G9100 |" in text
    s3 = text.split("### S3: agreement label")[1].split("### S4")[0]
    assert "| entails | 1 | 0 | 0 | 0 | 0 | 1 |" in s3


def test_at_most_five_item_ids_per_group_lowest_first(project: Path, tmp_path: Path) -> None:
    # Six synthetic contradicted claims that every step reads as entailed, written in
    # reverse order, so that the lowest ids must be chosen, not the first ones.
    specs = tuple(Spec(n, "dev", "contradicted", "contradicts") for n in range(15, 9, -1))
    directory, release, sources = _evaluation(project, tmp_path, specs)
    text = write_dev_report(directory, gold=release, sources=sources).read_text("utf-8")
    assert MAX_EXAMPLES == 5
    assert "| contradicted → verified | 6 | G9110, G9111, G9112, G9113, G9114 |" in text
    assert "G9115" not in text.split("## Error groups")[1].split("## Passage boundaries")[0]


def test_a_configuration_without_s5(project: Path, tmp_path: Path) -> None:
    directory, release, sources = _evaluation(
        project, tmp_path, configurations=(Configuration.S1_S3,)
    )
    text = write_dev_report(directory, gold=release, sources=sources, run="s1_s3-r1").read_text(
        "utf-8"
    )
    assert text.startswith("# Dev report: ev-0001, run s1_s3-r1\n")
    s5 = text.split("### S5: independent assessment")[1].split("### S6")[0]
    assert "Not run in this configuration." in s5
    assert "Not run in this configuration." in text.split("### S3 and S5 disagree")[1]


# Passage boundaries after a single capital letter ----------------------------------------------


@dataclass(frozen=True)
class InitialSpec(Spec):
    """A synthetic abstract whose first sentence ends with an author's initial."""

    @property
    def source_text(self) -> str:
        """The key sentence follows "J.", so the splitter cuts after the initial."""
        return (
            f"We study synthetic dataset {self.item_id} with J. {self.key_sentence} "
            "Further synthetic work is planned."
        )


def test_single_capital_boundaries(tmp_path: Path) -> None:
    """Two texts, each with one boundary after "J."; only G9120's touches its reference."""
    specs = (
        InitialSpec(20, "dev", "verified", "entails"),
        InitialSpec(21, "dev", "insufficient_evidence", "neutral", with_span=False),
    )
    release, sources = _write_release(tmp_path / "release", specs)
    items = list(read_gold_release(release))
    texts = {
        pair.text_hash: (sources / f"{pair.text_hash.removeprefix('sha256:')}.txt").read_text(
            encoding="utf-8"
        )
        for item in items
        for claim in item.claims
        for pair in claim.pairs
    }
    count = single_capital_boundaries(items, texts)
    assert (count.texts, count.boundaries, count.single_capital, count.at_reference) == (
        2,
        4,
        2,
        1,
    )
    assert count.item_ids == ("G9120",)


# Refusals ----------------------------------------------------------------------------------------


def test_a_test_evaluation_is_refused(tmp_path: Path) -> None:
    directory = tmp_path / "out" / "ev-0001"
    directory.mkdir(parents=True)
    record = json.loads(
        (
            Path(__file__).parents[1] / "fixtures" / "evaluation_record" / "valid" / "test.json"
        ).read_text(encoding="utf-8")
    )
    record["evaluation_id"] = "ev-0001"
    (directory / "evaluation.json").write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(EvaluationRefusedError, match="dev"):
        write_dev_report(directory, gold=tmp_path / "missing.jsonl", sources=tmp_path)
    assert not (directory / REPORT_FILE).exists()


def test_another_release_is_refused(project: Path, tmp_path: Path) -> None:
    directory, _, sources = _evaluation(project, tmp_path)
    other, _ = _write_release(tmp_path / "other", DEV_SPECS, gold_version="0.2")
    with pytest.raises(GoldSetError, match="content hash"):
        write_dev_report(directory, gold=other, sources=sources)


def test_an_unknown_run_is_refused(project: Path, tmp_path: Path) -> None:
    directory, release, sources = _evaluation(project, tmp_path)
    with pytest.raises(EvaluationRefusedError, match="full-r2"):
        write_dev_report(directory, gold=release, sources=sources, run="full-r2")


# The command -------------------------------------------------------------------------------------


def test_the_command_prints_the_path_only(project: Path, tmp_path: Path) -> None:
    directory, release, sources = _evaluation(project, tmp_path)
    result = runner.invoke(
        app,
        ["eval", "report", "--evaluation", str(directory), "--gold", str(release),
         "--sources", str(sources)],
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    assert result.output == f"Wrote {directory / REPORT_FILE}\n"


def test_the_command_reports_a_refusal(project: Path, tmp_path: Path) -> None:
    directory, release, sources = _evaluation(project, tmp_path)
    result = runner.invoke(
        app,
        ["eval", "report", "--evaluation", str(directory), "--gold", str(release),
         "--sources", str(sources), "--run", "full-r9"],
    )  # fmt: skip
    assert result.exit_code == 1
    assert "full-r9" in result.output


def test_no_reference_row_is_unverified(project: Path, tmp_path: Path) -> None:
    """A reference status is one of the four scientific ones; unverified is a column only."""
    text = _report(project, tmp_path)
    s6 = text.split("### S6: status")[1].split("## Error groups")[0]
    assert "| unverified | 0 | 0 | 0 | 0 | 0 |" not in s6
