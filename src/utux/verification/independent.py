"""S5, independent assessment (RFC-001, step S5; ADR-0021; M2-12).

A model of another family than S3's gives its own source-level label for
each cited source, with a verbatim quote, and S2's quote check is applied
again.

- **Blind.** S5 takes only the claim and the cited sources. It runs the
  same keyword retrieval as S2 (`retrieve`) itself, and never receives the
  quotes, labels, rationales or flags of S2 to S4.
- **Another family.** The family of a model (ADR-0021) is its declared one
  in `models.families`, else the vendor prefix of a `vendor/model` id, with
  a fixed table merging a vendor's spellings. An id with neither, or two
  models of one family, are refused before any call (`AssessorConfigError`).
  The same-model baseline of M2-17 is the exception: it runs, and the
  result records it. The result records both families and how each was
  determined.
- **Tables.** A source that is a table (`tables@1`) is shown as S2 shows
  it: every passage up to `TABLE_MAX_CHARACTERS`, else its caption and
  header row and the top-k rows (`independent-assessment@2`).
- **Checked quotes.** A source's quote must be an exact substring of the
  named passage after whitespace normalisation. A quote that fails is
  discarded with that source's label, and counted: the source then has no
  second label, so it cannot be `verified`.
- **Unavailable.** If the model cannot be reached, or its answer is not
  valid twice, the result is unavailable with
  `second_assessor_unavailable`, and the claim cannot become `verified`
  (RFC-001 S5, "Failure"). S5 does not raise for it, so S6 always receives
  the reason. The result keeps the cause for the trace (`AssessorFailure`):
  the error type, the HTTP status and the provider's code and message, with
  any key in the environment scrubbed and the text cut to 200 characters.

The prefix rule sees the vendor, not the base model: a fine-tune or a
distill published by another vendor should have its family declared.
"""

import json
import os
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from importlib.resources import files

from pydantic import BaseModel, ConfigDict, ValidationError

from utux.errors import AssessorConfigError, ModelProviderError, OutputLimitError
from utux.interfaces.model_provider import Message, MessageRole, ModelRequest
from utux.schemas.claim_ledger import Reason, SourceLabel
from utux.schemas.common import NonEmptyText
from utux.sources.passages import Passage
from utux.sources.store import StoredSource
from utux.verification.claims import (
    MAX_OUTPUT_TOKENS,
    OUTPUT_LIMIT_REACHED,
    ModelCaller,
    Prompt,
    complete_text,
    excerpt_places,
    retry_reason,
)
from utux.verification.evidence import retrieve

INDEPENDENT_PROMPT = "independent-assessment@2"
ACTOR = "agent:verifier-s5"
TIMEOUT_SECONDS = 120.0

VENDOR_FAMILIES: Mapping[str, str] = {
    "meta-llama": "meta",
    "meta": "meta",
    "mistralai": "mistral",
    "mistral": "mistral",
    "x-ai": "xai",
    "xai": "xai",
}
"""Spellings of one vendor's prefix, merged; any other prefix is its own family."""

_PREFIX = re.compile(r"^([a-z0-9][a-z0-9._-]*)/\S+$")
_FENCE = re.compile(r"^```(?:json)?\s*\n(.*)\n```$", re.DOTALL)


class FamilySource(StrEnum):
    """How a model's family was determined."""

    DECLARED = "declared"
    PREFIX = "prefix"


def model_family(model: str, declared: Mapping[str, str]) -> tuple[str, FamilySource] | None:
    """A model's family and how it was found: declared first, else the vendor prefix."""
    if model in declared:
        return declared[model], FamilySource.DECLARED
    found = _PREFIX.match(model)
    if found is None:
        return None
    prefix = found.group(1)
    return VENDOR_FAMILIES.get(prefix, prefix), FamilySource.PREFIX


@dataclass(frozen=True)
class Independence:
    """The families of S3's and S5's models, how each was found, and the baseline."""

    s3_model: str
    s3_family: str
    s3_family_source: FamilySource
    s5_model: str
    s5_family: str
    s5_family_source: FamilySource
    same_model_baseline: bool


def check_independence(
    s3_model: str,
    s5_model: str,
    declared: Mapping[str, str],
    *,
    same_model_baseline: bool = False,
) -> Independence:
    """The two families, or a refusal when they are equal or one is unknown.

    Raises:
        AssessorConfigError: A family is unknown, or both are one family
            outside the same-model baseline.
    """
    families = []
    for model in (s3_model, s5_model):
        found = model_family(model, declared)
        if found is None:
            raise AssessorConfigError(
                f"the family of {model} is unknown: it has no vendor prefix and none is declared "
                "under models.families in utux.yaml (ADR-0021)"
            )
        families.append(found)
    (s3_family, s3_source), (s5_family, s5_source) = families
    if s3_family == s5_family and not same_model_baseline:
        raise AssessorConfigError(
            f"S3 ({s3_model}) and S5 ({s5_model}) are both of the family {s3_family}; S5 needs "
            "another family (RFC-001 S5, ADR-0021)"
        )
    return Independence(
        s3_model, s3_family, s3_source, s5_model, s5_family, s5_source, same_model_baseline
    )


def load_independent_prompt() -> Prompt:
    """The prompt `INDEPENDENT_PROMPT`, from the package."""
    text = files("utux.verification").joinpath(f"prompts/{INDEPENDENT_PROMPT}.md")
    return Prompt(INDEPENDENT_PROMPT, text.read_text("utf-8"))


class SourceAssessment(BaseModel):
    """S5's label of one source, with its checked quote (RFC-001 S5, "Output")."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_id: NonEmptyText
    label: SourceLabel
    passage_id: NonEmptyText
    offsets: tuple[int, int]
    quote: NonEmptyText


FAILURE_CHARACTERS = 200


@dataclass(frozen=True)
class AssessorFailure:
    """Why S5 was unavailable, for the trace: never a key, at most 200 characters of text.

    `kind` is `model_error` (the call failed), `output_limit_reached` (the
    answer was cut off by the output limit) or `invalid_answer` (the answer
    was not valid twice).
    """

    kind: str
    error_type: str | None = None
    http_status: int | None = None
    provider_code: str | None = None
    provider_message: str | None = None


def redact_secrets(text: str) -> str:
    """The text with the value of every `*_API_KEY`, `*_TOKEN` or `*_SECRET` variable redacted."""
    for name, value in os.environ.items():
        if value.strip() and name.endswith(("_API_KEY", "_TOKEN", "_SECRET")):
            text = text.replace(value.strip(), "[redacted]")
    return text


def scrub_provider_text(text: str | None) -> str | None:
    """A provider's text without the value of any key in the environment, cut short."""
    if text is None:
        return None
    text = " ".join(redact_secrets(text).split())
    return text[:FAILURE_CHARACTERS]


@dataclass(frozen=True)
class IndependentAssessment:
    """S5's labels, what it discarded, and whether it was unavailable."""

    independence: Independence
    sources: tuple[SourceAssessment, ...] = ()
    discarded: Mapping[str, int] = field(default_factory=dict)
    unavailable: bool = False
    reason: Reason | None = None
    failure: AssessorFailure | None = None


class _Entry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_id: str
    label: SourceLabel
    passage_id: str
    quote: str


class _Answer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sources: list[_Entry]


def _parse(content: str) -> _Answer | None:
    text = content.strip()
    fenced = _FENCE.match(text)
    if fenced is not None:
        text = fenced.group(1)
    try:
        return _Answer.model_validate(json.loads(text))
    except (ValueError, ValidationError):
        return None


def assess_independently(
    claim: str,
    sources: Sequence[StoredSource],
    caller: ModelCaller,
    *,
    model: str,
    s3_model: str,
    families: Mapping[str, str],
    same_model_baseline: bool = False,
    max_output_tokens: int = MAX_OUTPUT_TOKENS,
) -> IndependentAssessment:
    """S5's own label and quote for each cited source with stored text.

    Raises:
        AssessorConfigError: S5's model is not shown to be of another
            family than S3's; nothing is sent.
    """
    independence = check_independence(
        s3_model, model, families, same_model_baseline=same_model_baseline
    )
    shown: dict[str, tuple[Passage, ...]] = {}
    texts: dict[str, str] = {}
    for source in sources:
        if source.text is None or source.record.stored_text is None:
            continue
        shown[source.record.source_id] = retrieve(claim, source.text, source.record.stored_text)
        texts[source.record.source_id] = source.text
    if not shown:
        return IndependentAssessment(independence)
    prompt = load_independent_prompt()
    blocks = [f"<claim>\n{claim}\n</claim>"]
    for source_id, passages in shown.items():
        lines = "\n".join(f"[{p.passage_id}] {' '.join(p.text.split())}" for p in passages)
        blocks.append(f'<source id="{source_id}">\n{lines}\n</source>')
    asked = "\n\n".join(blocks)
    answer: _Answer | None = None
    failure = AssessorFailure(kind="invalid_answer")
    cut_off: OutputLimitError | None = None
    for attempt in range(2):
        user = (
            asked
            if attempt == 0
            else asked
            + "\n\nYour previous answer was not valid JSON of the form asked for. "
            + "Answer again with a single JSON object and nothing else."
        )
        try:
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
        except ModelProviderError as error:
            failure = AssessorFailure(
                kind="model_error",
                error_type=type(error).__name__,
                http_status=error.http_status,
                provider_code=scrub_provider_text(error.provider_code),
                provider_message=scrub_provider_text(error.provider_message),
            )
            break
        try:
            text = complete_text(response)
        except OutputLimitError as error:
            cut_off = error
            failure = AssessorFailure(kind=OUTPUT_LIMIT_REACHED, error_type=type(error).__name__)
            continue
        cut_off = None
        failure = AssessorFailure(kind="invalid_answer")
        answer = _parse(text)
        if answer is not None:
            break
    if answer is None:
        return IndependentAssessment(
            independence,
            unavailable=True,
            reason=Reason.SECOND_ASSESSOR_UNAVAILABLE,
            failure=failure,
        )
    discarded: Counter[str] = Counter()
    kept: dict[str, SourceAssessment] = {}
    for entry in answer.sources:
        passage = next(
            (p for p in shown.get(entry.source_id, ()) if p.passage_id == entry.passage_id), None
        )
        if passage is None:
            discarded["unknown_passage"] += 1
            continue
        places = excerpt_places(passage.text, entry.quote)
        if not places:
            discarded["quote_not_found"] += 1
            continue
        if entry.source_id in kept:
            discarded["second_label"] += 1
            continue
        start, end = (passage.offsets[0] + places[0][0], passage.offsets[0] + places[0][1])
        kept[entry.source_id] = SourceAssessment(
            source_id=entry.source_id,
            label=entry.label,
            passage_id=entry.passage_id,
            offsets=(start, end),
            quote=texts[entry.source_id][start:end],
        )
    return IndependentAssessment(
        independence, sources=tuple(kept.values()), discarded=dict(sorted(discarded.items()))
    )
