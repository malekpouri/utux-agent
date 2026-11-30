"""The breakdown of the maintainer's audit (2026-11-30): counts and statuses, no text.

The example is synthetic and worked out by hand. Six rows, in order:

| row | item | origin | type | constructed | annotator | agree |
| --- | --- | --- | --- | --- | --- | --- |
| r01 | G10000001 | public | scifact | verified | verified | yes |
| r02 | G10000003 | public | scifact | contradicted | insufficient_evidence | no |
| r03 | G20000001 | public | sciclaimeval | verified | verified | yes |
| r04 | G3210000001 | perturbed | number_change | contradicted | contradicted | yes |
| r05 | G3220000001 | perturbed | number_change | contradicted | partially_supported | no |
| r06 | G3420000001 | perturbed | metric_swap | partially_supported | verified | no |
"""

import csv
import io
from pathlib import Path

import pytest
from synthetic_gold_corpus import synthetic_corpus

from utux.errors import GoldSetError
from utux.evalkit.audit import AUDIT_COLUMNS, audit_breakdown
from utux.evalkit.gold import Confirmation, GoldItem, PerturbationRecord
from utux.evalkit.perturb import build_rule_perturbations

KEY = {
    "r01": "G10000001",
    "r02": "G10000003",
    "r03": "G20000001",
    "r04": "G3210000001",
    "r05": "G3220000001",
    "r06": "G3420000001",
}
ANSWERS = {
    "r01": "verified",
    "r02": "insufficient_evidence",
    "r03": "verified",
    "r04": "contradicted",
    "r05": "partially_supported",
    "r06": "verified",
}
CLAIM_TEXT = "Synthetic claim text that must not be printed."


def _items(tmp_path: Path) -> tuple[GoldItem, ...]:
    items, texts = synthetic_corpus(tmp_path)
    children = []
    for child in build_rule_perturbations(items, texts, seed=7).items:
        assert isinstance(child.hidden, PerturbationRecord)
        hidden = child.hidden.model_copy(
            update={
                "confirmation": Confirmation.MODEL_CHECK,
                "writer_model": "gemini-3.1-flash-lite",
                "checker_model": "gemini-3.1-flash-lite",
            }
        )
        children.append(child.model_copy(update={"hidden": hidden}))
    return (*items, *children)


def sheet(answers: dict[str, str]) -> str:
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=list(AUDIT_COLUMNS), lineterminator="\n")
    writer.writeheader()
    for row, status in answers.items():
        writer.writerow(
            {"row": row, "claim": CLAIM_TEXT, "evidence": "Synthetic.", "status": status}
        )
    return out.getvalue()


def test_one_row_per_sheet_row_with_origin_type_and_both_statuses(tmp_path: Path) -> None:
    report = audit_breakdown(_items(tmp_path), KEY, sheet(ANSWERS))
    assert [
        (r.row, r.origin, r.kind, r.constructed, r.annotator, r.agrees) for r in report.rows
    ] == [
        ("r01", "public", "scifact", "verified", "verified", True),
        ("r02", "public", "scifact", "contradicted", "insufficient_evidence", False),
        ("r03", "public", "sciclaimeval", "verified", "verified", True),
        ("r04", "perturbed", "number_change", "contradicted", "contradicted", True),
        ("r05", "perturbed", "number_change", "contradicted", "partially_supported", False),
        ("r06", "perturbed", "metric_swap", "partially_supported", "verified", False),
    ]


def test_agreement_per_type_and_per_origin(tmp_path: Path) -> None:
    report = audit_breakdown(_items(tmp_path), KEY, sheet(ANSWERS))
    # (agreed, rows)
    assert report.by_kind() == {
        "metric_swap": (0, 1),
        "number_change": (1, 2),
        "sciclaimeval": (1, 1),
        "scifact": (1, 2),
    }
    assert report.by_origin() == {"perturbed": (1, 3), "public": (2, 3)}
    assert report.agreed == 3


def test_the_confusion_matrix_has_constructed_rows_and_annotator_columns(tmp_path: Path) -> None:
    report = audit_breakdown(_items(tmp_path), KEY, sheet(ANSWERS))
    assert report.STATUSES == (
        "verified",
        "partially_supported",
        "contradicted",
        "insufficient_evidence",
    )
    assert report.confusion() == [
        [2, 0, 0, 0],
        [1, 0, 0, 0],
        [0, 1, 1, 1],
        [0, 0, 0, 0],
    ]


def test_the_printed_lines_hold_no_claim_or_evidence_text(tmp_path: Path) -> None:
    lines = audit_breakdown(_items(tmp_path), KEY, sheet(ANSWERS)).lines()
    text = "\n".join(lines)
    assert CLAIM_TEXT not in text
    assert "Synthetic." not in text
    assert "Drug" not in text
    normalised = [" ".join(line.split()) for line in lines]
    assert "r02 public scifact contradicted insufficient_evidence disagree" in normalised
    assert "r04 perturbed number_change contradicted contradicted agree" in normalised
    assert "number_change 1/2" in normalised
    assert "public 2/3" in normalised
    assert "all 3/6" in normalised
    assert "contradicted 0 1 1 1" in normalised


def test_a_key_that_names_an_item_not_in_the_release_is_refused(tmp_path: Path) -> None:
    key = {**KEY, "r06": "G3999999999"}
    with pytest.raises(GoldSetError, match="G3999999999"):
        audit_breakdown(_items(tmp_path), key, sheet(ANSWERS))


def test_a_sheet_that_does_not_match_the_key_is_refused(tmp_path: Path) -> None:
    answers = {k: v for k, v in ANSWERS.items() if k != "r06"}
    with pytest.raises(GoldSetError, match="rows do not match"):
        audit_breakdown(_items(tmp_path), KEY, sheet(answers))
