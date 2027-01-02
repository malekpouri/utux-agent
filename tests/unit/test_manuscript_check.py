"""M3-12: the four checks on the finished text of a manuscript. All texts are synthetic.

Each test changes the finished file, as an error in a writer or an edit would,
and the check must name the sentence or the cell.
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "conformance"))

from test_manuscript import BOTH, LINK, _assemble, _with_abstract
from test_relations import _folds
from writer_suite import WORK, literature, not_checked, unverified

from utux.core.manuscript import Assembly, ManuscriptDraft
from utux.core.manuscript_check import check_finished
from utux.core.writers import MarkdownWriter
from utux.interfaces.writer import CodeText, Quotation
from utux.schemas.claim_ledger import ClaimLedgerEntry

METHODS = (
    (CodeText(text="Planned procedure.", source="method.md"),),
    (Quotation(text="# Plan\n\n1. Use 5 folds.\n- metric: accuracy_mean", source="method.md"),),
)
LEDGER = [literature(), *BOTH]


def _draft() -> ManuscriptDraft:
    document = _with_abstract({"claim": "C005"}).model_dump()
    document["sections"][2]["paragraphs"][0].append({"text": LINK})
    return ManuscriptDraft.model_validate(document)


def _whole(ledger: list[ClaimLedgerEntry] = LEDGER, **changed: object) -> tuple[str, Assembly]:
    found = _assemble(_draft(), ledger, methods=METHODS, **changed)
    rendered = MarkdownWriter().render(found.claims, found.sections, found.figures, found.works)
    return rendered.files[0].text, found


def _problems(text: str, found: Assembly, **changed: object) -> list[str]:
    given: dict[str, object] = {
        "ledger": {c.id: c for c in LEDGER},
        "records": _folds(),
        "failed_sources": frozenset(),
    }
    return list(check_finished(text, found, **(given | changed)).problems)  # type: ignore[arg-type]


def _line(text: str, part: str) -> str:
    return next(line for line in text.splitlines() if part in line)


def test_a_manuscript_as_it_is_written_passes_all_four() -> None:
    text, found = _whole()
    checked = check_finished(
        text,
        found,
        ledger={c.id: c for c in LEDGER},
        records=_folds(),
        failed_sources=frozenset(),
    )
    assert checked.problems == ()
    assert checked.works == 1
    # C005 stands in the abstract and the results, and C002 with it.
    assert checked.sentences == 5
    assert checked.numbers > 5


def test_a_changed_number_names_its_sentence() -> None:
    text, found = _whole()
    line = _line(text, "<!-- C002 ")
    changed = text.replace(line, line.replace("0.9", "0.8", 1), 1)
    assert changed != text
    (problem,) = _problems(changed, found)
    assert problem.startswith("C002: ")
    assert "0.8" in problem


def test_a_changed_word_names_its_sentence() -> None:
    text, found = _whole()
    changed = text.replace("reported that", "proved that", 1)
    (problem,) = _problems(changed, found)
    assert problem.startswith("C001: ")
    assert "proved that" in problem


def test_a_citation_of_another_work_or_none_is_found() -> None:
    text, found = _whole()
    for new in ("[@other2020]", ""):
        problems = _problems(text.replace(f"[@{WORK.key}]", new, 1), found)
        assert any(p.startswith("C001: ") for p in problems)


def test_a_sentence_without_its_mark_is_no_part_of_the_manuscript() -> None:
    text, found = _whole()
    line = _line(text, "<!-- C001 ")
    (problem, *_) = _problems(text.replace(line, line.split(" <!--")[0], 1), found)
    assert "reported that" in problem


@pytest.mark.parametrize("added", ["Trees are always worse.", "## New findings", "> 6 folds."])
def test_a_line_that_nobody_gave_is_found(added: str) -> None:
    text, found = _whole()
    (problem,) = _problems(text.replace("\n## Results", f"\n{added}\n\n## Results", 1), found)
    assert added in problem


def test_a_line_that_is_missing_is_found() -> None:
    text, found = _whole()
    line = _line(text, "<!-- C002 ")
    (problem,) = _problems(text.replace(line + "\n", "", 1), found)
    assert "C002" in problem


def test_a_cell_that_is_not_its_record_is_found() -> None:
    text, found = _whole()
    row = _line(text, "<!-- R0001 -->")
    wrong = row.replace("0.9", "0.8", 1)
    assert wrong != row
    (problem,) = _problems(text.replace(row, wrong, 1), found)
    assert problem.startswith("R0001: ")


def test_a_record_that_changed_since_is_found_in_every_place() -> None:
    text, found = _whole()
    first, *rest = _folds()
    records = [first.model_copy(update={"value": first.value - 0.1}), *rest]
    problems = _problems(text, found, records=records)
    assert any(p.startswith("C002: ") for p in problems)
    assert any(p.startswith("R0001: ") for p in problems)


def test_a_claim_whose_status_changed_since_is_found() -> None:
    text, found = _whole()
    ledger = {c.id: c for c in LEDGER} | {"C001": unverified("C001")}
    (problem,) = _problems(text, found, ledger=ledger)
    assert problem.startswith("C001: ")
    assert "unverified" in problem


def test_a_reference_that_fails_now_is_found() -> None:
    text, found = _whole()
    (problem,) = _problems(text, found, failed_sources=frozenset({WORK.source_id}))
    assert problem.startswith("C001: ")
    assert WORK.source_id in problem


def test_a_work_listed_and_not_cited_is_found() -> None:
    text, found = _whole()
    added = text.rstrip() + "\n- other2020: Other (2020). Synthetic.\n"
    (problem,) = _problems(added, found)
    assert "other2020" in problem


def test_an_unchecked_sentence_passes_only_under_the_notice() -> None:
    # The sentence of the review stands in C001's place.
    entry = not_checked("C001")
    text, found = _whole([entry, *BOTH], verification_disabled=True)
    ledger = {c.id: c for c in [entry, *BOTH]}
    assert _problems(text, found, ledger=ledger) == []
    notice = _line(text, "**Verification disabled.**")
    problems = _problems(text.replace(notice + "\n\n", "", 1), found, ledger=ledger)
    assert any("Verification disabled." in p for p in problems)
