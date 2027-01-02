"""The prompts and outputs of the three roles of stages 3 to 5 (M1-13).

A prompt is a versioned file of the pack, `<role>@<n>.md`, whose first line
is `# Role: <role>`; the highest version is used, and its name, such as
`methodologist@1`, is logged with every model call. Each role answers in
JSON, which is validated against its schema here; the workflow asks once
more with the problems if it fails (ADR-0007, RFC-001 section 2). An answer
that is exactly one fenced code block is read from inside the fence
(`unwrap_code_fence`).

- The methodologist returns numbered steps with a success criterion and the
  metrics each produces; `render_method` writes `method.md` from them, so the
  metric lines always have their exact form.
- The implementer returns the code of the step.
- The analyst returns a text that refers to every number by its result id,
  `[R0001]`, and contains no other digit and no number word (`NUMBER_WORDS`,
  and `per cent`), apart from zero to ten that state no amount, as in "the
  two models"; `render_results` puts each record's value, rounded as
  `utux.core.relations` says, and its unit, unless the unit is
  dimensionless such as `score`, before its reference, and `check_results`
  checks the finished `results.md` again. The analyst also says what was
  done, and proposes the relations that answer the project's question (M3-10);
  code writes the answer and its scope from the records.
  The check catches digits and these words; it is not a proof that no number
  was written, for example as "a dozen" or in another language.
"""

import re
from collections.abc import Iterable, Sequence, Set
from dataclasses import dataclass
from pathlib import Path
from string import Template
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from utux.core.relations import (
    Related,
    RelationProposal,
    relate,
    rounding_note,
    scope_text,
    shown_values,
    split_folds,
    value_text,
)
from utux.errors import AgentOutputError, AnswerRejectedError, PromptError
from utux.schemas.result_record import ResultRecord

PROMPTS_DIRECTORY = "packs/generic/prompts"
"""The prompts of the generic pack, relative to the repository."""

_PROMPT_FILE = re.compile(r"^(?P<role>[a-z]+(?:_[a-z]+)*)@(?P<version>[1-9][0-9]*)\.md$")
_REFERENCE = re.compile(r"\[(R[0-9]{3,})\]")
_DIGIT = re.compile(r"[0-9]")

NUMBER_WORDS = (
    "zero",
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
    "thirteen",
    "fourteen",
    "fifteen",
    "sixteen",
    "seventeen",
    "eighteen",
    "nineteen",
    "twenty",
    "thirty",
    "forty",
    "fifty",
    "sixty",
    "seventy",
    "eighty",
    "ninety",
    "hundred",
    "thousand",
    "million",
    "billion",
    "percent",
    "half",
    "twice",
    "double",
    "triple",
)
"""Common English number words, refused outside references as digits are."""

_NUMBER_WORD = re.compile(
    r"\b(?:" + "|".join(NUMBER_WORDS) + r"|per\s+cent)\b", flags=re.IGNORECASE
)


_FENCED = re.compile(r"\A```(?:json)?[ \t]*\n(.*?)\n?```\Z", flags=re.DOTALL)


def unwrap_code_fence(text: str) -> str:
    """The content of an answer that is exactly one fenced code block.

    Models often wrap their JSON in a Markdown fence. If the whole answer,
    after trimming whitespace, is one block fenced with ```json or ```, its
    content is returned. Anything else is returned unchanged, so that it is
    judged as it is: text before or after the block, more than one block, or
    a block of another language stays invalid JSON.
    """
    found = _FENCED.match(text.strip())
    if found is None or "```" in found.group(1):
        return text
    return found.group(1)


SMALL_NUMBER_WORDS = frozenset(NUMBER_WORDS[:11])
"""zero to ten: allowed as words, as in "the two models", unless they state an amount."""

# What makes a small number word an amount: a unit or a multiple after it.
_AMOUNT_AFTER = re.compile(
    r"-fold\b|\s+(?:per\s+cent|percent|percentage|times|fold|points?)\b", flags=re.IGNORECASE
)
_SENTENCE_END = re.compile(r"[.!?](?=\s|$)|\n")


def _number_at(masked: str) -> tuple[int, str] | None:
    """The first digit or refused number word of a text, and where it is.

    `masked` has its references, or the values that stand with their
    records, replaced by `#` of the same length, so positions match the text.
    """
    found: list[tuple[int, str]] = []
    digit = _DIGIT.search(masked)
    if digit is not None:
        found.append((digit.start(), digit.group(0)))
    for word in _NUMBER_WORD.finditer(masked):
        small = word.group(0).lower() in SMALL_NUMBER_WORDS
        if small and _AMOUNT_AFTER.match(masked, word.end()) is None:
            continue
        found.append((word.start(), word.group(0)))
        break
    return min(found) if found else None


def _sentence(text: str, position: int) -> str:
    """The sentence of a text that holds a position."""
    ends = [found.end() for found in _SENTENCE_END.finditer(text, 0, position)]
    start = ends[-1] if ends else 0
    end = _SENTENCE_END.search(text, position)
    stop = len(text) if end is None else (end.start() if end.group(0) == "\n" else end.end())
    return text[start:stop].strip()


def _refusal(text: str, masked: str) -> str | None:
    """How a text writes a number out, naming the word and its sentence; None if it does not."""
    number = _number_at(masked)
    if number is None:
        return None
    position, word = number
    return f'{word!r} in "{_sentence(text, position)}"'


def _masked(text: str, parts: list[str]) -> str:
    for part in parts:
        text = text.replace(part, "#" * len(part))
    return text


@dataclass(frozen=True)
class Prompt:
    """One version of a role's prompt.

    Attributes:
        version: The logged prompt version, `<role>@<n>`.
        text: The prompt as written.
    """

    version: str
    text: str

    def fill(self, **values: str) -> str:
        """The prompt with its `$name` placeholders filled.

        Raises:
            PromptError: A placeholder has no value.
        """
        try:
            return Template(self.text).substitute(values)
        except KeyError as error:
            raise PromptError(f"the prompt {self.version} needs a value for {error}") from error


def load_prompt(directory: Path, role: str) -> Prompt:
    """The highest version of a role's prompt in a directory.

    Raises:
        PromptError: There is no prompt for the role, or its first line is
            not `# Role: <role>`.
    """
    versions = [
        (int(found.group("version")), path)
        for path in directory.glob(f"{role}@*.md")
        if (found := _PROMPT_FILE.match(path.name)) is not None and found.group("role") == role
    ]
    if not versions:
        raise PromptError(f"there is no prompt for the {role} in {directory}")
    version, path = max(versions)
    text = path.read_text(encoding="utf-8")
    if not text.startswith(f"# Role: {role}\n"):
        raise PromptError(f"{path.name} must start with the line '# Role: {role}'")
    return Prompt(version=f"{role}@{version}", text=text)


class _Output(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


Text = Annotated[str, Field(min_length=1, strict=True)]
MetricName = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$", strict=True)]


class Step(_Output):
    """One step of a method."""

    title: Text
    description: Text
    success_criterion: Text
    metrics: Annotated[tuple[MetricName, ...], Field(min_length=1)]


class MethodPlan(_Output):
    """The methodologist's answer: at least one step."""

    steps: Annotated[tuple[Step, ...], Field(min_length=1)]


class CodeOutput(_Output):
    """The implementer's answer: the code of the step."""

    code: Text


class AnalysisOutput(_Output):
    """The analyst's answer on a run.

    Attributes:
        done: What was done, in words, without any number written as digits.
        text: The findings, with numbers by result id.
        answer: The relations between records that answer the project's
            question; code decides what each one says (`utux.core.relations`).
        departures: Where the code does not do what the method says, in words.
    """

    done: Text
    text: Text
    answer: Annotated[tuple[RelationProposal, ...], Field(max_length=4)]
    departures: Annotated[tuple[Text, ...], Field(max_length=10)]


class RelationsOutput(_Output):
    """The analyst's proposals of what follows from the records (M3-10)."""

    relations: Annotated[tuple[RelationProposal, ...], Field(max_length=10)]


def render_method(plan: MethodPlan) -> str:
    """Write `method.md` from a plan: numbered steps, each with its metric lines."""
    parts = ["# Method\n"]
    for number, step in enumerate(plan.steps, start=1):
        metrics = "".join(f"- metric: {metric}\n" for metric in step.metrics)
        parts.append(
            f"\n## Step {number}: {step.title}\n\n{step.description}\n\n"
            f"Success criterion: {step.success_criterion}\n\n{metrics}"
        )
    return "".join(parts)


UNKNOWN_REFERENCE = "unknown_reference"
NUMBER_WITHOUT_REFERENCE = "number_without_reference"
"""The codes of the analysis check's rejections, logged as `retry_reason` (M3-03)."""


METRIC_LINE = re.compile(r"^- metric: ([A-Za-z0-9][A-Za-z0-9_.-]*)$")
"""The form of a line of `method.md` that names a metric."""


def named_metrics(method: str) -> set[str]:
    """The metrics a method names.

    A metric is named on a line of exactly this form: `- metric: <name>`,
    the hyphen at the start of the line, one space on each side of
    `metric:`, and a name of letters, digits, `_`, `.` and `-` that starts
    with a letter or digit, with nothing after it.
    """
    return {
        found.group(1)
        for line in method.splitlines()
        if (found := METRIC_LINE.fullmatch(line)) is not None
    }


def check_analysis_text(text: str, record_ids: set[str]) -> None:
    """Refuse an analysis that has a number without a result id.

    Every reference must be a record of the run, and no digit may appear
    outside a reference, nor a number word. Zero to ten are allowed as
    words, as in "the two models", unless the next word is percent, per
    cent, percentage, times, fold, point or points, or the word is joined to
    fold with a hyphen (five-fold).

    Raises:
        AnswerRejectedError: An unknown reference, or a digit outside one.
    """
    unknown = sorted(set(_REFERENCE.findall(text)) - record_ids)
    if unknown:
        raise AnswerRejectedError(
            UNKNOWN_REFERENCE,
            f"the analysis refers to {', '.join(unknown)}, not a record of the run",
        )
    refusal = _refusal(text, _REFERENCE.sub(lambda found: "#" * len(found.group(0)), text))
    if refusal is not None:
        raise AnswerRejectedError(
            NUMBER_WITHOUT_REFERENCE,
            f"the analysis writes a number out: {refusal}. Every number must be a reference "
            "such as [R0001]; words for zero to ten are allowed, but not before percent, "
            "times, fold or points",
        )


FOLD_COUNT_MISMATCH = "fold_count_mismatch"
_FOLDS_NAMED = re.compile(
    r"\b(" + "|".join(NUMBER_WORDS[:11]) + r")\s+((?:[a-z-]+\s+){0,2})folds\b", flags=re.IGNORECASE
)


def check_relations(proposals: Iterable[RelationProposal], record_ids: Set[str]) -> None:
    """Refuse a proposal that names a record the run does not have.

    Raises:
        AnswerRejectedError: An unknown record.
    """
    unknown = sorted({i for p in proposals for i in p.records} - record_ids)
    if unknown:
        raise AnswerRejectedError(
            UNKNOWN_REFERENCE,
            f"a relation names {', '.join(unknown)}, not a record of the run",
        )


def check_done(text: str, records: Sequence[ResultRecord]) -> None:
    """Refuse an account of what was done that writes a number out or miscounts the folds.

    A count of folds, other than inner folds, must be that of the records'
    split, such as cv5.

    Raises:
        AnswerRejectedError: As above.
    """
    check_analysis_text(text, set())
    counts = {n for r in records if (n := split_folds(r.split)) is not None}
    for found in _FOLDS_NAMED.finditer(text):
        named = NUMBER_WORDS.index(found.group(1).lower())
        if counts and "inner" not in found.group(2).lower() and named not in counts:
            raise AnswerRejectedError(
                FOLD_COUNT_MISMATCH,
                f"it says {found.group(0)!r}, and the records are of "
                f"{', '.join(str(n) for n in sorted(counts))} folds",
            )


NO_ANSWER = (
    "No relation between the records was stated as an answer; the findings above stand alone."
)
"""What `results.md` says when no proposed relation holds."""
DONE_HEADING = "What was done"
SCOPE_HEADING = "Scope"
DEPARTURES_HEADING = "Departures from the plan"
DEPARTURES_NOTE = "The analyst reported these. No code checked them."


def departures_in(results: str) -> tuple[str, ...]:
    """The departures from the plan that a `results.md` lists."""
    _, found, rest = f"\n{results}".partition(f"\n## {DEPARTURES_HEADING}\n")
    section = rest.partition("\n## ")[0] if found else ""
    lines = (line.strip() for line in section.splitlines())
    return tuple(line.removeprefix("- ") for line in lines if line.startswith("- "))


def render_results(output: AnalysisOutput, records: list[ResultRecord]) -> str:
    """Write `results.md`: what was done, the findings, the answer and its scope.

    Each reference is preceded by its record's value and unit. The answer
    and the scope are written by code from the records.
    """
    by_id = {record.id: record for record in records}
    shown = shown_values(records)
    body = _REFERENCE.sub(lambda found: value_text(by_id[found.group(1)], shown), output.text)
    related = [relate(p, records, shown) for p in output.answer]
    held = [r for r in related if isinstance(r, Related)]
    answers = list(dict.fromkeys(r.sentence for r in held))
    note = rounding_note(held, records)
    parts = [
        "# Results",
        f"## {DONE_HEADING}",
        output.done.strip(),
        *(
            [
                f"## {DEPARTURES_HEADING}",
                DEPARTURES_NOTE,
                "\n".join(f"- {' '.join(d.split())}" for d in output.departures),
            ]
            if output.departures
            else []
        ),
        "## Findings",
        body.strip(),
        "## Answer to the question",
        *(answers or [NO_ANSWER]),
        *([note] if note else []),
    ]
    if records:
        parts += [f"## {SCOPE_HEADING}", scope_text(records)]
    return "\n\n".join(parts) + "\n"


def check_results(text: str, records: list[ResultRecord]) -> None:
    """Refuse a `results.md` that holds a number without its result record.

    Every number must stand as `<value> <unit> [<id>]` with the value and
    unit of that record; once those and the records' own names, such as the
    split cv5, are taken out, no digit may remain.

    Raises:
        AgentOutputError: A number without its record.
    """
    shown = shown_values(records)
    masked = _masked(text, [value_text(record, shown) for record in records])
    names = {
        form
        for r in records
        for name in (r.dataset, r.model, r.split, r.metric, r.run_id)
        if name is not None
        for form in (name, " ".join(re.split(r"[_\s]+", name)))
    }
    for name in sorted(names, key=len, reverse=True):
        masked = re.sub(
            rf"(?<!\w){re.escape(name)}(?!\w)", lambda found: "#" * len(found.group(0)), masked
        )
    refusal = _refusal(text, masked)
    if refusal is not None:
        raise AgentOutputError(
            f"results.md holds a number without its result record: {refusal}. Every "
            "number must be a record's value followed by its id"
        )
