"""The four checks on the finished text of a manuscript (M3-12; specification, section 8).

The parts of a manuscript are checked before they are put together. This module
reads the finished Markdown file again, line by line, and compares it with the
ledger, the result records and the references as they are now. So an error of a
writer, of the assembly or of an edit in between cannot pass.

1. **Citation existence.** Every work that a sentence cites is listed and was
   found in this run, and no other work is listed.
2. **Citation support.** Every sentence that states a claim is the ledger's text
   word for word, with its own sources, and the claim may still be used. The
   verdict of the support check is about that very text and those sources, so no
   model is asked again.
3. **Numbers.** Every number about our results is its record's value, in the
   sentences and in the table.
4. **Consistency.** A record has one value wherever it stands.

Every other line must be one that code wrote or a linking text that passed S1;
a line that nobody gave, or one that is missing, is a problem too.
"""

import re
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence, Set
from dataclasses import dataclass

from utux.core.manuscript import Assembly, results_table
from utux.core.relations import stated_relations
from utux.core.writers import reference_text
from utux.interfaces.writer import (
    DISABLED_NOTICE,
    RECORD_MARK,
    ClaimBlock,
    FigureBlock,
    Quotation,
    ResultsTable,
    claim_sentence,
    is_unchecked_sentence,
    supporting_sources,
    works_of,
)
from utux.schemas.claim_ledger import ClaimLedgerEntry, ClaimStatus, ClaimType
from utux.schemas.result_record import ResultRecord
from utux.verification.numeric import check_numbers

REFERENCES_HEADING = "## References"
_CLAIM = re.compile(r"^(?P<text>.*) <!-- (?P<claim>C\d+)(?P<records>(?: R\d+)*) -->$")
_ROW = re.compile(r"^\| (?P<cells>.*) <!-- (?P<record>R\d+) --> \|$")
_CITED = re.compile(r" \[(@[^\[\]\s;]+(?:; @[^\[\]\s;]+)*)\](?=\.$)")
_RULE = re.compile(r"^\|(?: --- \|)+$")


@dataclass(frozen=True)
class FinishedCheck:
    """What the four checks found.

    Attributes:
        problems: Each problem, which begins with the claim or the record, or
            quotes the line.
        works: How many works are cited.
        sentences: How many sentences state a claim.
        numbers: How many numbers were compared with their records.
    """

    problems: tuple[str, ...]
    works: int
    sentences: int
    numbers: int


def _plain(text: str) -> str:
    """A line as a reader sees it, without Markdown's marks."""
    return re.sub(r"\\([!-/:-@\[-`{-~])", r"\1", re.sub(r"(?<!\\)\*\*", "", text))


def _plain_line(line: str) -> str:
    # One backslash at the end of a line is a line break of a quotation.
    ending = len(line) - len(line.rstrip("\\"))
    return _plain(line[:-1] if ending % 2 else line)


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _row_cells(cells: str) -> tuple[str, ...]:
    return tuple(_plain(cell) for cell in re.split(r" (?<!\\)\| ", cells))


def _expected(given: Assembly, to_project: str) -> tuple[Counter[str], Counter[str]]:
    """The lines that code or linking text gave, and the claims, each with its count."""
    sections = given.sections
    lines = Counter([f"# {_one_line(sections.title)}"])
    if sections.notice is not None:
        lines[sections.notice] += 1
    claims: Counter[str] = Counter()
    drawn = {figure.id: figure for figure in given.figures}
    for section in sections.sections:
        lines[f"## {_one_line(section.heading)}"] += 1
        for block in (b for paragraph in section.paragraphs for b in paragraph):
            if isinstance(block, ClaimBlock):
                claims[block.claim_id] += 1
            elif isinstance(block, FigureBlock):
                figure = drawn[block.figure_id]
                lines[f"![{_one_line(figure.caption)}](<{to_project}{figure.path}>)"] += 1
            elif isinstance(block, ResultsTable):
                lines[_one_line(block.caption)] += 1
                lines[f"| {' | '.join(block.header)} |"] += 1
            elif isinstance(block, Quotation):
                for line in block.text.splitlines():
                    if line.strip():
                        lines[f"> {_one_line(line)}"] += 1
            else:
                lines[_one_line(block.text)] += 1
    return lines, claims


def _sentence_problem(
    found: re.Match[str],
    given: Assembly,
    claim: ClaimLedgerEntry | None,
    failed_sources: Set[str],
) -> str | None:
    """What is wrong with a sentence that states a claim, by checks 1 and 2."""
    name, text = found["claim"], found["text"]
    cited = _CITED.search(text)
    keys = [] if cited is None else [k.strip("@ ") for k in cited[1].split(";")]
    shown = _plain(_CITED.sub("", text))
    if claim is None:
        return f"{name}: it is not in the ledger: {shown!r}"
    unchecked = given.sections.notice == DISABLED_NOTICE and is_unchecked_sentence(claim)
    if claim.status is not ClaimStatus.VERIFIED and not unchecked:
        return f"{name}: its status is {claim.status.value}: {shown!r}"
    works = works_of(claim, given.works) if claim.type is ClaimType.LITERATURE else ()
    if claim.type is ClaimType.LITERATURE and not works:
        return f"{name}: no work in the references supports it: {shown!r}"
    sentence = claim_sentence(claim, works)
    wanted = _one_line(RECORD_MARK.sub("", sentence)) + "."
    if shown != wanted:
        return f"{name}: the manuscript says {shown!r}, and the ledger {wanted!r}"
    if keys != [work.key for work in works]:
        return (
            f"{name}: it cites {', '.join(keys) or 'nothing'}, and its sources are "
            f"{', '.join(w.key for w in works) or 'none'}: {shown!r}"
        )
    if found["records"].split() != list(dict.fromkeys(RECORD_MARK.findall(sentence))):
        return f"{name}: its marks are not those of its records: {shown!r}"
    gone = [s for s in supporting_sources(claim) if s in failed_sources]
    if gone:
        return f"{name}: the reference {', '.join(gone)} was not found in this run: {shown!r}"
    return None


def _lines_problems(
    found: Counter[str], expected: Counter[str], what: str, missing: str
) -> list[str]:
    extra = [f"{what}: {line!r}" for line in (found - expected).elements()]
    return extra + [f"{missing}: {line!r}" for line in (expected - found).elements()]


def check_finished(
    text: str,
    given: Assembly,
    *,
    ledger: Mapping[str, ClaimLedgerEntry],
    records: Sequence[ResultRecord],
    failed_sources: Set[str],
    to_project: str = "",
) -> FinishedCheck:
    """Check the finished text of `manuscript.md`.

    Args:
        text: The file, as it was written.
        given: What the writer was given.
        ledger: The claims, by id, as they are now.
        records: The result records of the execution, as they are now.
        failed_sources: The works that were not found in this run.
        to_project: As `MarkdownWriter` was given it.
    """
    lines, claims = _expected(given, to_project)
    body, _, listed = text.partition(f"\n{REFERENCES_HEADING}\n")
    table = results_table(records)
    cells = {} if table is None else {row.record_id: row.cells for row in table.rows}
    problems: list[str] = []
    seen_lines: Counter[str] = Counter()
    seen_claims: Counter[str] = Counter()
    rows: dict[str, tuple[str, ...]] = {}
    cited: dict[str, None] = {}
    for line in body.splitlines():
        if not line.strip() or line == ">" or _RULE.match(line):
            continue
        sentence, row = _CLAIM.match(line), _ROW.match(line)
        if row is not None:
            name = row["record"]
            held = _row_cells(row["cells"])
            if name in rows or held != cells.get(name):
                problems.append(
                    f"{name}: the table says {' | '.join(held)!r}, and its record "
                    f"{' | '.join(cells.get(name, ('nothing',)))!r}"
                )
            rows[name] = held
        elif sentence is not None:
            name = sentence["claim"]
            seen_claims[name] += 1
            problem = _sentence_problem(sentence, given, ledger.get(name), failed_sources)
            problems += [] if problem is None else [problem]
            keys = _CITED.search(sentence["text"])
            cited |= dict.fromkeys(k.strip("@ ") for k in keys[1].split(";")) if keys else {}
        else:
            seen_lines[_plain_line(line)] += 1
    problems += _lines_problems(
        seen_lines, lines, "a line that no part of the manuscript gave", "a line is missing"
    )
    problems += _lines_problems(seen_claims, claims, "a claim too many", "a claim is missing")
    problems += [f"{name}: its row is missing" for name in cells if table and name not in rows]
    works = {work.key: work for work in given.works}
    references = Counter(_plain(line) for line in listed.splitlines() if line.strip())
    wanted = Counter(reference_text(works[key]) for key in cited if key in works)
    problems += _lines_problems(
        references, wanted, "a reference that no sentence cites", "a reference is missing"
    )
    counted, wrong = _number_problems(seen_claims, ledger, records, rows, problems)
    return FinishedCheck(
        problems=(*problems, *wrong),
        works=len(cited),
        sentences=seen_claims.total(),
        numbers=counted,
    )


def _number_problems(
    seen: Counter[str],
    ledger: Mapping[str, ClaimLedgerEntry],
    records: Sequence[ResultRecord],
    rows: Mapping[str, tuple[str, ...]],
    known: Sequence[str],
) -> tuple[int, list[str]]:
    """Checks 3 and 4, on the sentences about our results and the table."""
    problems: list[str] = []
    shown: defaultdict[str, set[str]] = defaultdict(set)
    counted = len(rows)
    for name, times in seen.items():
        claim = ledger.get(name)
        if claim is None or claim.type is ClaimType.LITERATURE:
            continue
        relations = stated_relations(claim.text, records)
        check = check_numbers(claim.text, "results.md", records, relations, scope=records)
        counted += times * len(check.marked)
        for marked in check.marked:
            shown[marked.record_id].add(marked.number)
        problems += [
            f"{name}: {f.code}, {f.found} for {f.record_id}"
            + (f", and its record has {f.expected}" if f.expected else "")
            + f": {claim.text!r}"
            for f in check.findings
            if f.severity != "warning"
        ]
    for record_id, row in rows.items():
        shown[record_id].add(row[-2] if len(row) > 1 else "")
    told = " ".join([*known, *problems])
    problems += [
        f"{record_id}: it is shown as {' and as '.join(sorted(values))}"
        for record_id, values in shown.items()
        if len(values) > 1 and record_id not in told
    ]
    return counted, problems
