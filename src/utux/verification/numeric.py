"""Numeric traceability and internal consistency (M2-15).

`check_numbers` reads a Markdown text, such as `results.md` or a
manuscript, with the project's result records, and returns findings. It
writes nothing; `utux verify` (M2-16) records the findings, as it does those
of S1 to S6. Every rule here is deterministic and works from fixed lists,
documented in `docs/numeric-traceability.md` (maintainer, 2026-12-01).

- **Marked numbers.** A computed number, a dataset statistic included,
  stands before the id of its result record, as in `0.95 [R0042]`. A
  marker attaches to the nearest number before it in the same clause, with
  at most three words and no other number between them; a marker with no
  such number, as in "see [R0042]", is not a finding. It must
  equal the record's value at the precision shown: they may differ by at
  most half a unit of its last decimal (`value_mismatch`). A marker naming
  no record is `unknown_record`.
- **Context.** A split, metric, dataset or model named in the sentence of a
  marked number must be the record's (`context_mismatch`, with the field).
  Splits and metrics are recognised from fixed lists; datasets and models
  are the names in the project's records. A percent sign needs a
  record in percent, and a record in percent needs the sign.
- **Attribution** (`utux.verification.attribution`, M3-10). Where a sentence
  names two or more models, datasets or splits, a fixed pattern must tie the
  number to the record's own. A count of folds won must name its side, and a
  spread must be called one. Where no pattern does, or a comparison or a
  negation is not backed, the number is not wrong, but not verified either.
- **Consistency.** The same marker with different numbers in text, tables
  and figure or table captions is `inconsistent_number`, unless the coarser
  number is a rounding of the finer (a tie either way). Only numbers that equal their
  record are compared; one that does not is already a `value_mismatch`.
- **Untraced numbers.** In a Methods or Results section, a number with
  neither a marker nor a citation in its sentence is `untraced_number`, a
  warning, not an error. Numbers from the literature are carried by their
  citation and checked by S4. Fixed exclusions: years, section, figure,
  table and similar numbers, ordinals, numeric citations, names with digits
  (`GPT-4`, `F1`), fold counts, headings, code and URLs. Configuration
  parameters have no marker in v1 and are warned about like any other
  number (ADR-0022 proposes one for v2).
"""

import dataclasses
import re
from collections.abc import Iterable, Mapping, Sequence
from decimal import Decimal
from pathlib import PurePosixPath
from typing import Literal

from utux.schemas.claim_ledger import ClaimRelation
from utux.schemas.result_record import ResultRecord
from utux.verification.attribution import Marked, attribute, model_count

CHECK = "numeric_check@2"

Code = Literal[
    "value_mismatch",
    "unknown_record",
    "context_mismatch",
    "inconsistent_number",
    "untraced_number",
    "model_not_attributed",
    "dataset_not_attributed",
    "split_not_attributed",
    "measure_not_attributed",
    "comparison_not_checked",
    "negated_number",
]
Severity = Literal["warning", "undecided", "error"]
Place = Literal["text", "table", "caption"]
Field = Literal["split", "metric", "dataset", "model", "unit", "measure"]

SEVERITY: dict[str, Severity] = {
    "value_mismatch": "error",
    "unknown_record": "error",
    "context_mismatch": "error",
    "inconsistent_number": "error",
    "untraced_number": "warning",
    "model_not_attributed": "undecided",
    "dataset_not_attributed": "undecided",
    "split_not_attributed": "undecided",
    "measure_not_attributed": "undecided",
    "comparison_not_checked": "undecided",
    "negated_number": "undecided",
}

SCOPED_SECTIONS = frozenset(
    {
        "method",
        "methods",
        "methodology",
        "materials and methods",
        "results",
        "results and discussion",
    }
)
"""Headings whose sections are scanned for untraced numbers."""

WHOLE_FILES = frozenset({"results.md", "method.md"})
"""Files that are a Results or Methods section as a whole."""

REFERENCE_WORDS = (
    "section",
    "sections",
    "sec.",
    "§",
    "chapter",
    "appendix",
    "figure",
    "figures",
    "fig.",
    "figs.",
    "table",
    "tables",
    "tab.",
    "equation",
    "equations",
    "eq.",
    "eqs.",
    "step",
    "steps",
    "stage",
    "algorithm",
    "line",
    "lines",
    "page",
    "pages",
    "p.",
    "pp.",
)
"""Words after which a number names a part of a document, not a quantity."""

METRICS: dict[str, tuple[str, ...]] = {
    "balanced accuracy": ("balanced accuracy",),
    "accuracy": ("accuracy",),
    "auc": ("roc auc", "auroc", "auc", "area under the roc curve"),
    "auprc": ("auprc", "pr auc", "average precision"),
    "macro f1": ("macro f1", "macro averaged f1"),
    "f1": ("f1 score", "f1", "f score"),
    "precision": ("precision",),
    "recall": ("recall", "sensitivity"),
    "specificity": ("specificity",),
    "rmse": ("rmse", "root mean squared error"),
    "mse": ("mse", "mean squared error"),
    "mae": ("mae", "mean absolute error"),
    "r2": ("r2", "r²", "r squared", "coefficient of determination"),
    "log loss": ("log loss", "cross entropy"),
    "perplexity": ("perplexity",),
    "bleu": ("bleu",),
}
"""The closed list of metric names, each with its spellings, after normalising."""

UNITS: dict[str, str] = {
    "%": "%",
    "percent": "%",
    "s": "s",
    "sec": "s",
    "seconds": "s",
    "ms": "ms",
    "min": "min",
    "minutes": "min",
    "h": "h",
    "hours": "h",
}
"""Unit tokens recognised between a number and its marker."""

DIMENSIONLESS = frozenset({"score", "ratio", "fraction", "dimensionless", "1"})

_SMALL = r"(?:\d+|two|three|four|five|six|seven|eight|nine|ten)"
_WORDS = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8}
_WORDS |= {"nine": 9, "ten": 10}
_SPLITS: tuple[tuple[str, str], ...] = (
    (rf"\b({_SMALL})[- ]fold\b", "cv"),
    (r"\bcross[- ]validat\w*", "cv"),
    (r"\bk[- ]fold\b", "cv"),
    (r"\b(?:test|testing) (?:split|set|data|fold)\b", "test"),
    (r"\bheld[- ]out\b|\bhold[- ]?out\b", "test"),
    (r"\b(?:validation|dev|development|val) (?:split|set|data)\b", "validation"),
    (r"\b(?:training|train) (?:split|set|data)\b", "train"),
)
"""The closed list of split and setting words, each with its split."""

_MARKER = re.compile(r"\[(R[0-9]{3,})\]")
_NUMBER = re.compile(r"(?<![\w.])(?<![A-Za-z]-)\d+(?:,\d{3})*(?:\.\d+)?(?!\.?\w)")
_SIGNED = re.compile(r"(?<![\w.])(?<![A-Za-z]-)[-\u2212]?\d+(?:,\d{3})*(?:\.\d+)?(?!\.?\w)")
_CLAUSE_END = re.compile(r"[;:!?|()\[\]]|,(?!\d)|\.(?!\d)")
_WORD = re.compile(r"%|[^\W\d_]+")
MAX_WORDS_BETWEEN = 3
"""A marker attaches to a number at most this many words before it."""
_NUMERIC_CITATION = re.compile(r"\[\d+(?:\s*[,\u2013-]\s*\d+)*\]")
_KEY = re.compile(r"(?<![\w@])@[A-Za-z0-9_][\w:.#$%&\-+?<>~/]*\w")
_CODE = re.compile(r"`[^`\n]*`")
_URL = re.compile(r"https?://\S+|\]\([^)\s]*\)")
_ORDINAL = re.compile(r"\d+(?:st|nd|rd|th)\b")
_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
_CAPTION = re.compile(r"^\s*(?:\*\*|_)?(?:figure|fig\.|table)\s+\d+[a-z]?[.:]", re.IGNORECASE)
_YEAR = re.compile(r"(?:19|20)\d\d")


@dataclasses.dataclass(frozen=True)
class NumericFinding:
    """One finding of the check, with the span of the number it is about."""

    code: Code
    severity: Severity
    file: str
    start: int
    end: int
    place: Place
    found: str | None
    expected: str | None = None
    record_id: str | None = None
    field: Field | None = None


@dataclasses.dataclass(frozen=True)
class MarkedNumber:
    """A number with its record's marker, and whether it equals the record's value."""

    record_id: str
    number: str
    start: int
    end: int
    place: Place
    matches: bool


@dataclasses.dataclass(frozen=True)
class NumericCheck:
    """The result of the check on one file."""

    file: str
    marked: tuple[MarkedNumber, ...]
    findings: tuple[NumericFinding, ...]
    check: str = CHECK


# Layout ------------------------------------------------------------------------------------


def _norm(text: str) -> str:
    return re.sub(r"[\s_\-]+", " ", text.lower()).strip()


def _blank(text: str, spans: Iterable[tuple[int, int]]) -> str:
    chars = list(text)
    for start, end in spans:
        for index in range(start, end):
            if chars[index] != "\n":
                chars[index] = " "
    return "".join(chars)


def _hidden(text: str) -> list[tuple[int, int]]:
    """Fenced code, headings, inline code and URLs: never scanned."""
    spans: list[tuple[int, int]] = []
    offset = 0
    fenced = False
    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        if stripped.startswith("```"):
            spans.append((offset, offset + len(line)))
            fenced = not fenced
        elif fenced or _HEADING.match(line):
            spans.append((offset, offset + len(line)))
        offset += len(line)
    spans += [m.span() for m in _CODE.finditer(text)]
    spans += [m.span() for m in _URL.finditer(text)]
    return spans


def _scoped(text: str, file: str) -> list[tuple[int, int]]:
    """The spans of the Methods and Results sections."""
    if PurePosixPath(file).name in WHOLE_FILES:
        return [(0, len(text))]
    spans: list[tuple[int, int]] = []
    level: int | None = None
    start = 0
    offset = 0
    for line in text.splitlines(keepends=True):
        heading = _HEADING.match(line)
        if heading:
            depth = len(heading.group(1))
            if level is not None and depth <= level:
                spans.append((start, offset))
                level = None
            name = _norm(re.sub(r"^[\d.]+\s*", "", heading.group(2)))
            if level is None and name in SCOPED_SECTIONS:
                level, start = depth, offset
        offset += len(line)
    if level is not None:
        spans.append((start, len(text)))
    return spans


def _sentences(text: str) -> list[tuple[int, int]]:
    """Sentences of paragraphs; each table row, caption, list item and heading alone."""
    spans: list[tuple[int, int]] = []
    block_start: int | None = None
    offset = 0

    def close(end: int) -> None:
        nonlocal block_start
        if block_start is None:
            return
        block = text[block_start:end]
        start = 0
        for m in re.finditer(r"(?<=[.!?])\s+(?=[A-Z(\[`*_])", block):
            spans.append((block_start + start, block_start + m.start()))
            start = m.end()
        spans.append((block_start + start, end))
        block_start = None

    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        alone = (
            stripped.startswith(("|", "#", "- ", "* ", "```"))
            or bool(re.match(r"\d+\. ", stripped))
            or bool(_CAPTION.match(line))
        )
        if not stripped or alone:
            close(offset)
            if alone:
                spans.append((offset, offset + len(line.rstrip("\n"))))
        elif block_start is None:
            block_start = offset
        offset += len(line)
    close(offset)
    return spans


def sentence_spans(text: str) -> list[tuple[int, int]]:
    """Every sentence of a text, as the check cuts them; a heading is one."""
    return _sentences(text)


def sentence_span(text: str, position: int) -> tuple[int, int]:
    """The span of the sentence, table row or caption that holds `position`.

    The sentence is the claim text of a marked number in the ledger (M2-16).
    """
    for start, end in _sentences(text):
        if start <= position < end:
            return start, end
    line_start = text.rfind("\n", 0, position) + 1
    line_end = text.find("\n", position)
    return line_start, len(text) if line_end < 0 else line_end


def _place(text: str, position: int) -> Place:
    line_start = text.rfind("\n", 0, position) + 1
    line = text[line_start : text.find("\n", position) if "\n" in text[position:] else len(text)]
    if line.lstrip().startswith("|"):
        return "table"
    return "caption" if _CAPTION.match(line) else "text"


def _within(position: int, spans: Sequence[tuple[int, int]]) -> tuple[int, int] | None:
    return next(((s, e) for s, e in spans if s <= position < e), None)


# Values ------------------------------------------------------------------------------------


def _decimal(number: str) -> Decimal:
    return Decimal(number.replace(",", "").replace("\N{MINUS SIGN}", "-"))


def _equal_at_precision(shown: str, value: float) -> bool:
    number = _decimal(shown)
    exponent = number.as_tuple().exponent
    decimals = -exponent if isinstance(exponent, int) and exponent < 0 else 0
    half = Decimal(5) * Decimal(10) ** -(decimals + 1)
    return abs(Decimal(repr(value)) - number) <= half


def _same_at_coarser(first: str, second: str) -> bool:
    """Whether the coarser number is a rounding of the finer, a tie either way."""
    a, b = _decimal(first), _decimal(second)
    coarser, finer = (a, b) if int(a.as_tuple().exponent) >= int(b.as_tuple().exponent) else (b, a)
    exponent = int(coarser.as_tuple().exponent)
    return abs(finer - coarser) <= Decimal(5) * Decimal(10) ** (exponent - 1)


# Context -----------------------------------------------------------------------------------


def splits_outside(text: str, splits: Iterable[str]) -> tuple[bool, str]:
    """Whether a text names a split that is not among `splits`, and the text without split words.

    A split the fixed list does not know is not compared.
    """
    known = [own for s in splits if (own := _record_split(s)) is not None]
    outside = any(
        not any(kind == own and (n is None or count is None or n == count) for own, count in known)
        for kind, n in _splits_named(text)
    )
    lowered = text.lower()
    for pattern, _ in _SPLITS:
        lowered = re.sub(pattern, " ", lowered)
    return outside, lowered


def _splits_named(sentence: str) -> list[tuple[str, int | None]]:
    found: list[tuple[str, int | None]] = []
    lowered = sentence.lower()
    for pattern, split in _SPLITS:
        for m in re.finditer(pattern, lowered):
            folds = None
            if m.groups() and m.group(1):
                word = m.group(1)
                folds = int(word) if word.isdigit() else _WORDS[word]
            found.append((split, folds))
    # "10-fold cross-validation" names one split, with its count.
    if any(kind == "cv" and folds for kind, folds in found):
        found = [(kind, folds) for kind, folds in found if kind != "cv" or folds]
    return found


def _record_split(split: str) -> tuple[str, int | None] | None:
    name = _norm(split)
    if m := re.fullmatch(r"cv ?(\d+)?|(\d+) ?fold(?: cv)?|cross validation", name):
        digits = m.group(1) or m.group(2) if m.groups() else None
        return "cv", int(digits) if digits else None
    table = {
        "test": "test",
        "held out": "test",
        "holdout": "test",
        "validation": "validation",
        "val": "validation",
        "dev": "validation",
        "train": "train",
        "training": "train",
    }
    return (table[name], None) if name in table else None


def _split_label(split: tuple[str, int | None]) -> str:
    kind, folds = split
    return f"cv{folds}" if kind == "cv" and folds else kind


def _metrics_in(text: str) -> list[str]:
    remaining = f" {_norm(text)} "
    found: list[str] = []
    spellings = sorted(
        ((spelling, name) for name, all_ in METRICS.items() for spelling in all_),
        key=lambda pair: -len(pair[0]),
    )
    for spelling, name in spellings:
        pattern = rf"(?<![\w]){re.escape(spelling)}(?![\w])"
        if re.search(pattern, remaining):
            found.append(name)
            remaining = re.sub(pattern, " ", remaining)
    return found


def known_metrics(text: str) -> tuple[str, ...]:
    """The metrics of the fixed list that a text names, such as a record's metric."""
    return tuple(_metrics_in(text))


def _names_in(sentence: str, names: Iterable[str]) -> list[str]:
    normalised = f" {_norm(sentence)} "
    return [n for n in names if re.search(rf"(?<![\w]){re.escape(_norm(n))}(?![\w])", normalised)]


def _context(
    sentence: str, record: ResultRecord, records: Sequence[ResultRecord]
) -> list[tuple[Field, str, str]]:
    """Each field the sentence names wrongly: (field, expected, found)."""
    problems: list[tuple[Field, str, str]] = []
    if record.split is not None and (own := _record_split(record.split)) is not None:
        named = _splits_named(sentence)
        # Several splits, datasets or models are for `attribute` to tell apart.
        if len(set(named)) == 1 and not any(
            kind == own[0] and (folds is None or own[1] is None or folds == own[1])
            for kind, folds in named
        ):
            problems.append(("split", record.split, _split_label(named[0])))
    named_metrics = _metrics_in(sentence)
    own_metrics = _metrics_in(record.metric)
    if named_metrics and own_metrics and not set(named_metrics) & set(own_metrics):
        problems.append(("metric", record.metric, named_metrics[0]))
    named_names = _names_in(sentence, sorted({r.dataset for r in records}))
    if len(named_names) == 1 and record.dataset not in named_names:
        problems.append(("dataset", record.dataset, named_names[0]))
    return problems


# The check ---------------------------------------------------------------------------------


def _attached(
    visible: str, marker: int, excluded: Sequence[tuple[int, int]]
) -> tuple[int, int, str, str | None] | None:
    """The number a marker attaches to: start, end, the number and its unit token.

    The nearest number before the marker in the same clause, with at most
    three words and no other number between them (maintainer, 2026-12-01).
    A unit right after the number counts as one of the words. Years and
    the excluded numbers (section numbers, citations and the like) are not
    numbers here.
    """
    ends = [m.end() for m in _CLAUSE_END.finditer(visible, 0, marker)]
    clause = ends[-1] if ends else 0
    numbers = [
        m
        for m in _SIGNED.finditer(visible, clause, marker)
        if _within(m.start(), excluded) is None and not _YEAR.fullmatch(m.group(0))
    ]
    if not numbers:
        return None
    number = numbers[-1]
    words = _WORD.findall(visible[number.end() : marker])
    if len(words) > MAX_WORDS_BETWEEN:
        return None
    unit = words[0] if words and words[0].lower() in UNITS else None
    return number.start(), number.end(), number.group(0), unit


def check_numbers(
    text: str,
    file: str,
    records: Sequence[ResultRecord],
    relations: Mapping[str, ClaimRelation] | None = None,
    *,
    scope: Sequence[ResultRecord] | None = None,
) -> NumericCheck:
    """Check every number of a Markdown text against the project's result records.

    Args:
        text: The text, such as `results.md` or a manuscript.
        file: Its path in the project; `results.md` and `method.md` are
            scanned whole, other files by their Methods and Results sections.
        records: The project's result records.
        relations: The sentences that code wrote from the records, with the
            relation each states (`utux.core.relations.stated_relations`).
        scope: The records of the current execution; all of them if not
            given. With two or more models among these and the records that
            the text cites, every number must be tied to its own model.
    """
    by_id = {record.id: record for record in records}
    hidden = _hidden(text)
    visible = _blank(text, hidden)
    sentences = _sentences(text)
    findings: list[NumericFinding] = []
    marked: list[MarkedNumber] = []
    taken: list[tuple[int, int]] = []
    placed: dict[tuple[int, int], list[tuple[int, int, str, ResultRecord]]] = {}

    def finding(code: Code, start: int, end: int, found: str | None, **extra: str | None) -> None:
        findings.append(
            NumericFinding(
                code=code,
                severity=SEVERITY[code],
                file=file,
                start=start,
                end=end,
                place=_place(text, start),
                found=found,
                **extra,  # type: ignore[arg-type]
            )
        )

    base: list[tuple[int, int]] = []
    base += [m.span() for m in _NUMERIC_CITATION.finditer(visible)]
    base += [m.span() for m in _KEY.finditer(visible)]
    base += [m.span() for m in _ORDINAL.finditer(visible)]
    lowered = visible.lower()
    for word in REFERENCE_WORDS:
        pattern = rf"(?<![\w]){re.escape(word)}\s+\d+[a-z]?(?:\.\d+)*"
        base += [m.span() for m in re.finditer(pattern, lowered)]
    for pattern, _split in _SPLITS:
        base += [m.span() for m in re.finditer(pattern, lowered)]

    for marker in _MARKER.finditer(visible):
        record_id = marker.group(1)
        taken.append(marker.span())
        attached = _attached(visible, marker.start(), base)
        if attached is None:
            continue
        start, end, number, unit = attached
        taken.append((start, marker.start()))
        record = by_id.get(record_id)
        if record is None:
            finding("unknown_record", start, end, number, record_id=record_id)
            continue
        token = UNITS[unit.lower()] if unit else None
        own_unit = record.unit if record.unit not in DIMENSIONLESS else None
        own_token = UNITS.get(own_unit.lower(), own_unit) if own_unit else None
        matches = True
        if (token == "%") != (own_token == "%") or (
            token is not None and own_token is not None and token != own_token
        ):
            matches = False
            finding(
                "context_mismatch",
                start,
                end,
                token,
                expected=record.unit,
                record_id=record_id,
                field="unit",
            )
        elif not _equal_at_precision(number, record.value):
            matches = False
            finding(
                "value_mismatch",
                start,
                end,
                number,
                expected=repr(record.value),
                record_id=record_id,
            )
        sentence = _within(start, sentences)
        if sentence is not None:
            placed.setdefault(sentence, []).append((start, marker.end(), number, record))
            for field, expected, found in _context(text[slice(*sentence)], record, records):
                finding(
                    "context_mismatch",
                    start,
                    end,
                    found,
                    expected=expected,
                    record_id=record_id,
                    field=field,
                )
        marked.append(MarkedNumber(record_id, number, start, end, _place(text, start), matches))

    of_text = [record for numbers in placed.values() for _, _, _, record in numbers]
    several = model_count([*(records if scope is None else scope), *of_text]) > 1
    split_of = {r.id: None if r.split is None else _record_split(r.split) for r in records}
    for (begin, stop), numbers in placed.items():
        problems = attribute(
            text[begin:stop],
            [Marked(start - begin, end - begin, record) for start, end, _, record in numbers],
            records,
            relations or {},
            splits=_SPLITS,
            folds=_WORDS,
            split_of=split_of,
            several_models=several,
        )
        for (start, _, number, record), own in zip(numbers, problems, strict=True):
            for problem in own:
                finding(
                    problem.code,
                    start,
                    start + len(number),
                    problem.found,
                    expected=problem.expected,
                    record_id=record.id,
                    field=problem.kind,
                )

    first: dict[str, MarkedNumber] = {}
    for item in marked:
        if not item.matches:
            continue
        earlier = first.setdefault(item.record_id, item)
        if earlier is not item and not _same_at_coarser(earlier.number, item.number):
            finding(
                "inconsistent_number",
                item.start,
                item.end,
                item.number,
                expected=earlier.number,
                record_id=item.record_id,
            )

    excluded = list(taken) + base
    cited = [s for s in sentences if _KEY.search(visible[slice(*s)])]
    sections = _scoped(text, file)
    for candidate in _NUMBER.finditer(visible):
        start, end = candidate.span()
        value = candidate.group(0)
        if _within(start, sections) is None or _within(start, excluded) is not None:
            continue
        if _YEAR.fullmatch(value) or _within(start, cited) is not None:
            continue
        finding("untraced_number", start, end, value)

    findings.sort(key=lambda f: (f.start, f.code))
    return NumericCheck(file=file, marked=tuple(marked), findings=tuple(findings))
