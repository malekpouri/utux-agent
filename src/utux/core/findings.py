"""What sends a run back to an earlier stage, and how a person is told (M1-12, M3-09a)."""

import ast
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from utux.schemas.literature_search import Verdict

RUN_FAILED = "run_failed"
METRIC_MISSING = "metric_missing"
METHOD_DEPARTURE = "method_departure"
NO_FINDING = "none"
REJECTED_AT_GATE = "rejected_at_gate"
HARDCODED_METRIC = "hardcoded_metric"
FINDINGS = (
    RUN_FAILED,
    HARDCODED_METRIC,
    METRIC_MISSING,
    METHOD_DEPARTURE,
    REJECTED_AT_GATE,
    Verdict.CLOSE_SAME_DATA.value,
    NO_FINDING,
)

AFTER_ANALYSIS = frozenset({RUN_FAILED, HARDCODED_METRIC, METRIC_MISSING})
"""The findings of the check after the analysis, about an execution."""

FINDING_TEXT = {
    RUN_FAILED: "the code did not run to its end",
    HARDCODED_METRIC: "a metric's value seems to be written into the code, not computed by it",
    METRIC_MISSING: "a metric that method.md names was not reported",
    METHOD_DEPARTURE: "the analyst reported that the code departs from method.md",
    REJECTED_AT_GATE: "a person rejected the file at its gate",
    Verdict.CLOSE_SAME_DATA.value: "a published work is close to the idea, on the same data",
}
"""Each finding in words."""

MIN_DIGITS = 3
"""The significant digits from which a number in the code can be a written metric."""

EVIDENCE_LENGTH = 600
"""The most characters of a route back's evidence that are shown and recorded."""


@dataclass(frozen=True)
class WrittenLiteral:
    """A number in the code that equals a metric's value.

    Attributes:
        line: Its line, from 1.
        text: The number as it stands in the code.
        as_value: Whether the code gives it as a metric's `value`.
    """

    line: int
    text: str
    as_value: bool

    def __str__(self) -> str:
        """Where it is and what it does, for the evidence of a route back."""
        said = "gives the value" if self.as_value else "has the number"
        return f"code/main.py line {self.line} {said} {self.text}"


def written_literals(code: str, value: float) -> tuple[WrittenLiteral, ...]:
    """The numbers in the code that are this metric's value, written in instead of computed.

    A number counts in two cases:

    - it is given as a metric's value, as `"value": 0.97`, `value=0.97` or
      `row["value"] = 0.97`, whatever its digits, and is the value recorded;
    - it has at least `MIN_DIGITS` significant digits, and the value rounded
      to the number's own precision is the number.

    So counts, seeds, fold numbers, grid values and confidence levels do not
    count. Known misses: a short value that reaches the metric through a
    variable or an argument by position, and a value built from parts or read
    from a file. They are for the reviewer (M3-13) and the negative control
    (M4). The code is parsed, never run; code that does not parse has no
    numbers.
    """
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return ()
    values = {id(node) for node in _given_as_value(tree)}
    negated = {
        id(node.operand)
        for node in ast.walk(tree)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub)
    }
    found = []
    for node in ast.walk(tree):
        if id(node) in negated:
            continue  # Read with its sign, as the operation above it.
        number = _number(code, node)
        if number is None:
            continue
        text, written = number
        as_value = id(node) in values and float(written) == value
        if as_value or (_digits(written) >= MIN_DIGITS and _rounds_to(value, written)):
            found.append(WrittenLiteral(getattr(node, "lineno", 1), text, as_value))
    return tuple(sorted(found, key=lambda f: (f.line, f.text)))


def _given_as_value(tree: ast.AST) -> Iterator[ast.expr]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            for key, given in zip(node.keys, node.values, strict=True):
                if isinstance(key, ast.Constant) and key.value == "value":
                    yield given
        elif isinstance(node, ast.keyword) and node.arg == "value":
            yield node.value
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if (
                    isinstance(target, ast.Subscript)
                    and isinstance(target.slice, ast.Constant)
                    and target.slice.value == "value"
                ):
                    yield node.value


def _number(code: str, node: ast.AST) -> tuple[str, Decimal] | None:
    """A number literal with its sign, as written and as a decimal; None for anything else."""
    sign, constant = "", node
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        sign, constant = "-", node.operand
    if not isinstance(constant, ast.Constant):
        return None
    # bool is an int, but True and False are not numbers written into code.
    if not isinstance(constant.value, int | float) or isinstance(constant.value, bool):
        return None
    text = ast.get_source_segment(code, constant) or repr(constant.value)
    try:
        written = Decimal(text)
    except InvalidOperation:  # Such as 0x10: its own text is no decimal.
        written = Decimal(repr(constant.value))
    return sign + text, -written if sign else written


def _digits(number: Decimal) -> int:
    """The significant digits; the zeros that end a whole number, 100 or 10.0, do not count."""
    if number == 0 or not number.is_finite():
        return 0
    if number == number.to_integral_value():
        number = number.normalize()
    return len(number.as_tuple().digits)


def _rounds_to(value: float, written: Decimal) -> bool:
    exponent = written.as_tuple().exponent
    assert isinstance(exponent, int)
    return abs(Decimal(repr(value)) - written) * 2 <= Decimal(1).scaleb(exponent)


def one_line(text: str, limit: int = EVIDENCE_LENGTH) -> str:
    """Text from a file, a model or a person on one line, printable and not endless."""
    line = "".join(c for c in " ".join(text.split()) if c.isprintable())
    return line if len(line) <= limit else line[: limit - 3].rstrip() + "..."


def route_text(data: Mapping[str, object], *, refused: bool) -> str:
    """The data of a `route_back` event in words, on one line, for a person."""
    way = f"from {data.get('from_stage')} to {data.get('to_stage')}"
    finding = str(data.get("finding"))
    why = FINDING_TEXT.get(finding, finding)
    evidence = data.get("evidence")
    # Events before M3-09 have none.
    shown = "not recorded" if evidence is None else one_line(str(evidence))
    if refused:
        return (
            f"No route back {way}: the limit of {data.get('cap')} is reached. "
            f"What was found: {why}. Evidence: {shown}"
        )
    return (
        f"Route back {way} ({data.get('attempt')} of at most {data.get('cap')}): {why}. "
        f"Evidence: {shown}"
    )
