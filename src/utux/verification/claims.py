"""S1, atomic claim extraction (RFC-001, step S1; M2-08).

A model splits a text unit into atomic claims, each with its cited keys, a
kind and a verbatim excerpt of the unit. Code then checks the answer, as
RFC-001 S1 asks:

- **Every claim maps to a span of the input.** The span is where the
  excerpt is found in the unit, after whitespace normalisation. Of several
  places, the first at or after the previous claim's is taken whose
  sentence carries all the claim's citations, else the first at or after it.
  An excerpt that leaves out words of one sentence is placed from its first
  word to its last (M3-10); one with other words, or in another order, fails.
- **Every citation key exists.** A key the unit cites that the bibliography
  lacks refuses the unit before any call (`CitationKeyError`); a claim that
  cites a key the unit does not cite fails the check.
- **One reported number in a claim** (maintainer, 2027-01-01). A claim with
  more packs several facts together, and no single passage supports it
  (`reported_numbers`).
- **No citing sentence is left without a claim.** Sentences are those of
  the shared splitter (`passages@1`, as for an abstract).

An answer that fails a check is asked once more, with the problem named;
a second failure raises `ClaimExtractionError`, with both problems. A claim
without a citation inherits the work of its sentence, or of its list item,
when that cites exactly one (M3-10); else it gets `insufficient_evidence`
with `no_source` (RFC-001 S1, "Failure").

Citations are Pandoc citations: `[@key]`, `[@key1; @key2, p. 3]`, and
`@key` in the text. An address such as `x@example.org` is not a citation.
"""

import json
import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from importlib.resources import files
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from utux.errors import CitationKeyError, ClaimExtractionError, OutputLimitError
from utux.interfaces.model_provider import (
    FinishReason,
    Message,
    MessageRole,
    ModelRequest,
    ModelResponse,
)
from utux.schemas.claim_ledger import CheckedText, ClaimKind, ClaimStatus, Reason, Span
from utux.schemas.common import ClaimId, NonEmptyText
from utux.sources.passages import split_passages

CLAIM_PROMPT = "claim-extraction@3"
ACTOR = "agent:verifier-s1"
INVALID_STRUCTURED_OUTPUT = "invalid_structured_output"
TIMEOUT_SECONDS = 120.0

# A Pandoc citation key after `@`, not preceded by a letter, digit or `@`.
_LIST_MARK = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
_CITATION_GROUP = re.compile(r"\[[^\[\]]*@[^\[\]]*\]")
_KEY = re.compile(r"(?<![\w@])@([A-Za-z0-9_][\w:.#$%&\-+?<>~/]*[\w])")
_FENCE = re.compile(r"^```(?:json)?\s*\n(.*)\n```$", re.DOTALL)


class ModelCaller(Protocol):
    """What S1 needs to call a model; `LoggedModelCaller` is one."""

    def call(
        self,
        request: ModelRequest,
        *,
        actor: str,
        prompt_version: str | None,
        retry_reason: str | None = None,
    ) -> ModelResponse:
        """Make one model call."""
        ...


MAX_OUTPUT_TOKENS = 4096
"""The output limit of a request whose model has none in `models.output_limits` (2026-12-20).

Without a limit, a provider may hold credit for the model's largest answer on
every call. A reasoning model's reasoning counts towards the limit.
"""


def output_limit(model: str, limits: Mapping[str, int] | None) -> int:
    """The output limit of a model: its entry in `models.output_limits`, or `MAX_OUTPUT_TOKENS`.

    A reasoning model needs room for its reasoning and its answer, so a
    project may give it a larger limit (maintainer, 2026-12-27).
    """
    return (limits or {}).get(model, MAX_OUTPUT_TOKENS)


OUTPUT_LIMIT_REACHED = "output_limit_reached"
"""The failure reason of an answer cut off by the limit, distinct from an invalid answer."""


def complete_text(response: ModelResponse) -> str:
    """The text of an answer that was not cut off.

    A step asks once more after a cut-off answer, as after an invalid one
    (RFC-001 section 2), and fails with this error if the second is cut off.

    Raises:
        OutputLimitError: The answer stopped for its length, whether or not
            its text happens to be valid.
    """
    if response.finish_reason is FinishReason.LENGTH:
        raise OutputLimitError(
            f"the answer was cut off by the output limit, after "
            f"{response.usage.tokens_out} output tokens"
        )
    return response.content


def retry_reason(attempt: int, cut_off: OutputLimitError | None) -> str | None:
    """Why a step's request is repeated: a cut-off answer or an invalid one; None at first."""
    if attempt == 0:
        return None
    return INVALID_STRUCTURED_OUTPUT if cut_off is None else OUTPUT_LIMIT_REACHED


@dataclass(frozen=True)
class TextUnit:
    """A sentence or paragraph of a document, where it starts in its file, in code points."""

    file: str
    start: int
    text: str


@dataclass(frozen=True)
class Prompt:
    """A versioned prompt of S1."""

    version: str
    text: str


def load_claim_prompt() -> Prompt:
    """The prompt `CLAIM_PROMPT`, from the package."""
    text = files("utux.verification").joinpath(f"prompts/{CLAIM_PROMPT}.md").read_text("utf-8")
    return Prompt(CLAIM_PROMPT, text)


class ExtractedClaim(BaseModel):
    """A claim of S1: its id, text, span, cited sources and kind (RFC-001 S1, "Output")."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    claim_id: ClaimId
    text: NonEmptyText
    span: Span
    cited_sources: tuple[NonEmptyText, ...]
    kind: ClaimKind


@dataclass(frozen=True)
class NoSourceVerdict:
    """A claim without a citation: `insufficient_evidence` with `no_source`."""

    claim_id: str
    status: ClaimStatus = ClaimStatus.INSUFFICIENT_EVIDENCE
    reasons: tuple[Reason, ...] = (Reason.NO_SOURCE,)


@dataclass(frozen=True)
class Extraction:
    """The claims of a text unit, and the verdicts of those without a citation."""

    claims: tuple[ExtractedClaim, ...]
    no_source: tuple[NoSourceVerdict, ...]


class _Claim(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: NonEmptyText
    excerpt: NonEmptyText
    citations: list[NonEmptyText] = Field(default_factory=list)
    kind: ClaimKind


class _Answer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    claims: list[_Claim]


class _Problem(Exception):  # noqa: N818 - an internal signal with the problem text
    pass


def citation_keys(text: str) -> tuple[tuple[str, int, int], ...]:
    """The Pandoc citation keys of a text, each with the span of its `@key`."""
    return tuple((m.group(1), m.start(), m.end()) for m in _KEY.finditer(text))


_NUMBER = r"[~<>\u2264\u2265]?\s?[-\u2212+]?\d+(?:,\d{3})*(?:\.\d+)?(?:\s?%)?"
_SPREAD = (
    rf"{_NUMBER}(?:\s?(?:\u00b1|\+/-)\s?{_NUMBER})?"
    r"(?:\s?[\u00d7x]\s?10\s?\^?\s?[-\u2212]?\d+)?"
)
# An interval belongs to the value before it.
_INTERVAL = re.compile(
    rf"[\s,;(\[]*\d+\s?%?\s(?:ci|confidence interval|credible interval)\b[:,\s]*(?:of |from )?"
    rf"[(\[]?{_NUMBER}(?:\s?(?:,|to|-|\u2013)\s?{_NUMBER})?[)\]]*",
    re.IGNORECASE,
)
# One fact with two figures: a range, a change, and a share.
_PAIR = (
    rf"between\s{_SPREAD}\sand\s{_SPREAD}|from\s{_SPREAD}\sto\s{_SPREAD}|"
    rf"{_SPREAD}\s?\u2013\s?{_SPREAD}|{_SPREAD}\s(?:out\s)?(?:of|to)\s(?:the\s)?{_SPREAD}"
)
_REPORTED = re.compile(rf"(?<![\w.^-])(?:{_PAIR}|{_SPREAD})(?![\w^]|-\w|[.,]\d)", re.IGNORECASE)
# A setting: after a preposition, with the thing that is counted or its unit.
_SETTING_BEFORE = re.compile(
    r"(?:\b(?:thresholds?|cut-?offs?|levels?|alpha|doses?)\s(?:of\s|=\s?|at\s)?|"
    r"\b(?:on|in|among|after|within|for|over|at|using)\s(?:the\s|a\s|an\s|only\s|all\s)?)$",
    re.IGNORECASE,
)
_SETTING_WORD = re.compile(r"\b(?:thresholds?|cut-?offs?|levels?|alpha|doses?)\b", re.IGNORECASE)


def reported_numbers(text: str) -> tuple[str, ...]:
    """The numbers a claim reports, in order.

    A value with its spread or interval is one number, and so are a range, a
    change from one value to another and a share such as "4 of 5". What is
    part of a name ("10-fold"), a year, and a setting ("on 569 samples", "at
    10 mg", "a threshold of 0.95") is not counted. The patterns count too few
    rather than too many: a claim refused twice costs its whole statement.
    """
    plain = _INTERVAL.sub(" ", text)
    found = []
    for match in _REPORTED.finditer(plain):
        number = match.group().strip()
        before, after = plain[: match.start()], plain[match.end() :]
        if re.fullmatch(r"(?:19|20)\d\d", number):
            continue
        setting = _SETTING_BEFORE.search(before)
        share = re.search(r"\bof\b", number) is not None
        if setting is not None and "%" not in number and not share:
            counted = re.match(r"\s[^\W\d_]", after)
            if counted is not None or _SETTING_WORD.search(setting.group()):
                continue
        found.append(number)
    return tuple(found)


def _normalised(text: str) -> tuple[str, list[int]]:
    """The text with each run of whitespace as one space, and each character's origin."""
    out: list[str] = []
    origin: list[int] = []
    for index, character in enumerate(text):
        if character.isspace():
            if out and out[-1] == " ":
                continue
            out.append(" ")
        else:
            out.append(character)
        origin.append(index)
    return "".join(out), origin


def excerpt_places(text: str, excerpt: str) -> list[tuple[int, int]]:
    """Every span of an excerpt in a text, after whitespace normalisation of both."""
    haystack, origin = _normalised(text)
    needle = " ".join(excerpt.split())
    if not needle:
        return []
    return [
        (origin[m.start()], origin[m.start() + len(needle) - 1] + 1)
        for m in re.finditer(re.escape(needle), haystack)
    ]


_WORDS = re.compile(r"\d+(?:[.,]\d+)*|[^\W\d_]+|[%<>=\u00b1\u2212]")
_LIST_ITEM = re.compile(r"\s*(?:[-*+]|\d+[.)])\s")


def _gapped_places(
    text: str, excerpt: str, sentences: list[tuple[int, int, set[str]]]
) -> list[tuple[int, int]]:
    """The places of an excerpt that leaves out words of one sentence.

    Its words must all be in the sentence, in their order. So nothing that
    the text does not say, and no other order, finds a place.
    """
    wanted = [m.group().lower() for m in _WORDS.finditer(excerpt)]
    places = []
    for begin, end, _ in sentences:
        # A citation marker holds no words of the statement.
        body = _CITATION_GROUP.sub(lambda m: " " * len(m.group()), text[begin:end])
        spans: list[tuple[int, int]] = []
        for m in _WORDS.finditer(body):
            if len(spans) < len(wanted) and m.group().lower() == wanted[len(spans)]:
                spans.append(m.span())
        if wanted and len(spans) == len(wanted):
            places.append((begin + spans[0][0], begin + spans[-1][1]))
    return places


def _inherited(
    unit: TextUnit, span: tuple[int, int], sentences: list[tuple[int, int, set[str]]]
) -> tuple[str, ...]:
    """The work a claim without a citation rests on, when only one is possible.

    It is the one work that its sentence cites, or else that its list item
    does: a list item is one statement. A sentence of a paragraph takes
    nothing from the sentences around it.
    """
    own = set().union(*(k for b, e, k in sentences if b < span[1] and e > span[0]))
    if not own and _LIST_ITEM.match(unit.text):
        own = set().union(*(k for _, _, k in sentences))
    return tuple(own) if len(own) == 1 else ()


def _place(
    places: list[tuple[int, int]],
    previous: int,
    sentences: list[tuple[int, int, set[str]]],
    cited: set[str],
) -> tuple[int, int]:
    """The place of a claim's excerpt among several.

    It is the first at or after the previous claim's start whose sentence
    carries all the claim's citations, else the first at or after it.
    """
    later = [p for p in places if p[0] >= previous] or places
    for place in later:
        keys = set().union(*(k for b, e, k in sentences if b <= place[0] < e))
        if cited <= keys:
            return place
    return later[0]


def _cited_sentences(text: str) -> list[tuple[int, int, set[str]]]:
    """Each sentence of a unit, with the citation keys in it.

    Citations that follow a full stop belong to the sentence before them:
    alone they state nothing, and no claim could be made of them.
    """
    markers = citation_keys(text)
    sentences: list[tuple[int, int, set[str]]] = []
    for begin, end in (p.offsets for p in split_passages(text, CheckedText.ABSTRACT)):
        keys = {key for key, at, _ in markers if begin <= at < end}
        if keys and sentences and not re.search(r"\w", _CITATION_GROUP.sub("", text[begin:end])):
            start, _, before = sentences.pop()
            sentences.append((start, end, before | keys))
        else:
            sentences.append((begin, end, keys))
    return sentences


def cited_sentences(unit: TextUnit) -> list[tuple[int, int, str, tuple[str, ...]]]:
    """Each sentence of a unit that cites a work: its span in the file, its words and its keys.

    The words are as they stand, without the list mark and the bracketed
    citations. A key that is part of the sentence, as in "@doe2020 found", stays.
    """
    found = []
    for begin, end, keys in _cited_sentences(unit.text):
        if not keys:
            continue
        words = _LIST_MARK.sub("", unit.text[begin:end])
        text = " ".join(_CITATION_GROUP.sub(" ", words).split())
        text = re.sub(r"\s+(?=[.,;:!?)])", "", text)
        ordered = tuple(k for k, _, _ in citation_keys(unit.text[begin:end]) if k in keys)
        if re.search(r"\w", text):
            span = (unit.start + begin, unit.start + end)
            found.append((*span, text, ordered or tuple(sorted(keys))))
    return found


def _check(unit: TextUnit, cited: set[str], answer: _Answer, first: int) -> Extraction:
    sentences = _cited_sentences(unit.text)
    claims: list[ExtractedClaim] = []
    previous = 0
    for number, claim in enumerate(answer.claims, start=first):
        places = excerpt_places(unit.text, claim.excerpt) or _gapped_places(
            unit.text, claim.excerpt, sentences
        )
        if not places:
            raise _Problem(
                f"claim {number - first + 1}: its excerpt is not in the text unit: "
                f'"{" ".join(claim.excerpt.split())}"'
            )
        numbers = reported_numbers(claim.text)
        if len(numbers) > 1:
            raise _Problem(
                f"claim {number - first + 1} holds {len(numbers)} reported numbers "
                f"({', '.join(numbers)}); give each its own claim, and leave the values out of "
                "a comparison or a p-value"
            )
        unknown = sorted(set(claim.citations) - cited)
        if unknown:
            raise _Problem(
                f"claim {number - first + 1} cites {', '.join(unknown)}, which the text unit "
                "does not cite"
            )
        span = _place(places, previous, sentences, set(claim.citations))
        previous = span[0]
        claims.append(
            ExtractedClaim(
                claim_id=f"C{number:03d}",
                text=" ".join(claim.text.split()),
                span=Span(file=unit.file, start=unit.start + span[0], end=unit.start + span[1]),
                cited_sources=tuple(dict.fromkeys(claim.citations))
                or _inherited(unit, span, sentences),
                kind=claim.kind,
            )
        )
    for index, (begin, end, keys) in enumerate(sentences, start=1):
        if not keys:
            continue
        local = [(c.span.start - unit.start, c.span.end - unit.start) for c in claims]
        if not any(s < end and e > begin for s, e in local):
            raise _Problem(f"sentence {index} carries a citation but gives no claim")
    return Extraction(
        claims=tuple(claims),
        no_source=tuple(NoSourceVerdict(c.claim_id) for c in claims if not c.cited_sources),
    )


def _parse(content: str) -> _Answer:
    text = content.strip()
    fenced = _FENCE.match(text)
    if fenced is not None:
        text = fenced.group(1)
    try:
        document = json.loads(text)
    except ValueError:
        raise _Problem("the answer is not a JSON object") from None
    if not isinstance(document, dict):
        raise _Problem("the answer is not a JSON object")
    try:
        return _Answer.model_validate(document)
    except ValidationError as error:
        raise _Problem(
            "; ".join(
                f"{'.'.join(str(p) for p in e['loc']) or 'answer'}: {e['msg']}"
                for e in error.errors(include_url=False)
            )
        ) from None


def extract_claims(
    unit: TextUnit,
    bibliography: Collection[str],
    caller: ModelCaller,
    *,
    model: str,
    first_number: int = 1,
    max_output_tokens: int = MAX_OUTPUT_TOKENS,
) -> Extraction:
    """The atomic claims of a text unit, checked by the rules of RFC-001 S1.

    Claims are numbered from `first_number`: `C001`, `C002` and so on.

    Raises:
        CitationKeyError: The unit cites a key the bibliography lacks;
            nothing is sent.
        ClaimExtractionError: The model's answer failed the checks twice.
        ModelProviderError: The call failed, as the caller raises it.
        OutputLimitError: The second answer was cut off by the output limit.
    """
    keys = list(dict.fromkeys(key for key, _, _ in citation_keys(unit.text)))
    missing = [key for key in keys if key not in set(bibliography)]
    if missing:
        raise CitationKeyError(
            f"{unit.file}: the text cites {', '.join(missing)}, which the bibliography does not "
            "have; nothing was checked"
        )
    prompt = load_claim_prompt()
    asked = (
        f"<text_unit>\n{unit.text}\n</text_unit>\n\n"
        f"Citation keys in the text unit: {', '.join(keys) if keys else 'none'}"
    )
    problem = ""
    problems: list[str] = []
    cut_off: OutputLimitError | None = None
    for attempt in range(2):
        user = (
            asked
            if attempt == 0
            else asked
            + "\n\nYour previous answer was not valid: "
            + problem
            + "\nAnswer again with a single JSON object and nothing else."
        )
        response = caller.call(
            ModelRequest(
                model=model,
                messages=(
                    Message(role=MessageRole.SYSTEM, content=prompt.text),
                    Message(role=MessageRole.USER, content=user),
                ),
                timeout_seconds=TIMEOUT_SECONDS,
                temperature=0.0,
                max_output_tokens=max_output_tokens,
            ),
            actor=ACTOR,
            prompt_version=prompt.version,
            retry_reason=retry_reason(attempt, cut_off),
        )
        try:
            text = complete_text(response)
        except OutputLimitError as error:
            problem, cut_off = str(error), error
            problems.append(problem)
            continue
        cut_off = None
        try:
            return _check(unit, set(keys), _parse(text), first_number)
        except _Problem as error:
            problem = str(error)
            problems.append(problem)
    if cut_off is not None:
        raise cut_off
    raise ClaimExtractionError(
        f"{unit.file}: the claims of the text unit failed the checks of RFC-001 S1 twice: "
        f"{problem}",
        tuple(problems),
    )
