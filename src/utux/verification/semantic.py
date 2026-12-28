"""S3, semantic agreement (RFC-001, step S3, as amended on 1 Dec 2026; M2-10).

Each passage that S2 found evidence in is one claim-passage pair. A model
sees the claim and every pair, each passage with one passage of context on
either side, as data, and labels each pair `entails`, `partial`, `neutral`
or `contradicts`, with the sentence of the passage that justifies the label
and a short rationale.

Code checks the answer: every pair is labelled once, and its sentence is
in the passage itself, after whitespace normalisation, not in its context.
The sentence is then stored as the source's own text at its offsets. An
answer that fails a check is asked once more; a second failure raises
`SemanticAgreementError`.

A passage of a table (`tables@1`) is shown with the table's caption and
header row, and with its whole row when the passage is only part of one
(`semantic-agreement@2`). These are context too: the sentence must still be
in the passage itself.

The source-level label is a pure function of its pair labels
(`source_label`). A supporting passage, `entails` or `partial`, beside a
contradicting one makes the source `conflicting`. Otherwise the strongest
label wins: `entails` over `partial`, and both and `contradicts` over
`neutral`.
"""

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from importlib.resources import files

from pydantic import BaseModel, ConfigDict, ValidationError

from utux.errors import OutputLimitError, SemanticAgreementError
from utux.interfaces.model_provider import Message, MessageRole, ModelRequest
from utux.schemas.claim_ledger import AgreementLabel, SourceLabel
from utux.schemas.common import NonEmptyText
from utux.sources.passages import Passage, split_passages
from utux.sources.store import StoredSource
from utux.sources.tables import table_view
from utux.verification.claims import (
    MAX_OUTPUT_TOKENS,
    ModelCaller,
    Prompt,
    complete_text,
    excerpt_places,
    retry_reason,
)
from utux.verification.evidence import EvidenceCandidate

AGREEMENT_PROMPT = "semantic-agreement@2"
ACTOR = "agent:verifier-s3"
TIMEOUT_SECONDS = 120.0

_FENCE = re.compile(r"^```(?:json)?\s*\n(.*)\n```$", re.DOTALL)
_SUPPORT = frozenset({AgreementLabel.ENTAILS, AgreementLabel.PARTIAL})


def load_agreement_prompt() -> Prompt:
    """The prompt `AGREEMENT_PROMPT`, from the package."""
    text = files("utux.verification").joinpath(f"prompts/{AGREEMENT_PROMPT}.md").read_text("utf-8")
    return Prompt(AGREEMENT_PROMPT, text)


def source_label(labels: Iterable[AgreementLabel]) -> SourceLabel:
    """The label of a source from the labels of its pairs (RFC-001 S3, amended).

    Raises:
        ValueError: There is no pair.
    """
    found = set(labels)
    if not found:
        raise ValueError("a source with no pair has no label")
    if found & _SUPPORT and AgreementLabel.CONTRADICTS in found:
        return SourceLabel.CONFLICTING
    for label in (AgreementLabel.ENTAILS, AgreementLabel.PARTIAL, AgreementLabel.CONTRADICTS):
        if label in found:
            return SourceLabel(label.value)
    return SourceLabel.NEUTRAL


class PairLabel(BaseModel):
    """The label of one claim-passage pair, with its justifying sentence (RFC-001 S3)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_id: NonEmptyText
    passage_id: NonEmptyText
    label: AgreementLabel
    sentence: NonEmptyText
    sentence_offsets: tuple[int, int]
    rationale: str


@dataclass(frozen=True)
class Agreement:
    """The labels of a claim's pairs, and the label of each source that has pairs."""

    pairs: tuple[PairLabel, ...]
    sources: Mapping[str, SourceLabel] = field(default_factory=dict)


class _Entry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pair: str
    label: AgreementLabel
    sentence: str
    rationale: str = ""


class _Answer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    labels: list[_Entry]


@dataclass(frozen=True)
class _Pair:
    source_id: str
    passage: Passage
    before: Passage | None
    after: Passage | None
    caption: str | None = None
    header: str | None = None
    row: str | None = None
    """The table's caption and header row, and the whole row of a fragment (`tables@1`)."""


def _pairs(candidates: Sequence[EvidenceCandidate], sources: Sequence[StoredSource]) -> list[_Pair]:
    texts = {s.record.source_id: s for s in sources}
    pairs: list[_Pair] = []
    seen: set[tuple[str, str]] = set()
    for candidate in candidates:
        key = (candidate.source_id, candidate.passage_id)
        if key in seen:
            continue
        seen.add(key)
        stored = texts.get(candidate.source_id)
        if stored is None or stored.text is None or stored.record.stored_text is None:
            raise ValueError(f"{candidate.source_id} has no stored text for its candidate")
        passages = split_passages(stored.text, stored.record.stored_text)
        index = next(
            (i for i, p in enumerate(passages) if p.passage_id == candidate.passage_id), None
        )
        if index is None:
            raise ValueError(f"{candidate.passage_id} is not a passage of {candidate.source_id}")
        passage = passages[index]
        caption = header = row = None
        view = table_view(stored.text, stored.record.stored_text)
        if view is not None:
            text = stored.text
            caption = None if view.caption is None else text[view.caption[0] : view.caption[1]]
            header = text[view.header[0] : view.header[1]]
            paragraph = view.paragraph_of(passage.offsets)
            if paragraph is not None and paragraph != passage.offsets:
                row = text[paragraph[0] : paragraph[1]]
        pairs.append(
            _Pair(
                source_id=candidate.source_id,
                passage=passage,
                before=passages[index - 1] if index > 0 else None,
                after=passages[index + 1] if index + 1 < len(passages) else None,
                caption=caption,
                header=header,
                row=row,
            )
        )
    return pairs


def _table_blocks(pair: _Pair) -> tuple[list[str], list[str]]:
    """The table blocks shown before and after a pair's passage; none outside a table."""
    if pair.header is None:
        return [], []
    before = [
        _text_block("table_caption", pair.caption),
        _text_block("column_headers", pair.header),
    ]
    after = [] if pair.row is None else [_text_block("row", pair.row)]
    return before, after


def _text_block(tag: str, text: str | None) -> str:
    shown = " ".join(text.split()) if text is not None else "(none)"
    return f"<{tag}>\n{shown}\n</{tag}>"


def _block(tag: str, passage: Passage | None) -> str:
    text = " ".join(passage.text.split()) if passage is not None else "(none)"
    return f"<{tag}>\n{text}\n</{tag}>"


class _Problem(Exception):  # noqa: N818 - an internal signal with the problem text
    pass


def _check(pairs: list[_Pair], content: str) -> list[PairLabel]:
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
        answer = _Answer.model_validate(document)
    except ValidationError as error:
        raise _Problem(
            "; ".join(
                f"{'.'.join(str(p) for p in e['loc']) or 'answer'}: {e['msg']}"
                for e in error.errors(include_url=False)
            )
        ) from None
    entries: dict[int, _Entry] = {}
    for entry in answer.labels:
        number = int(entry.pair) if entry.pair.strip().isdigit() else 0
        if not 1 <= number <= len(pairs):
            raise _Problem(f"there is no pair {entry.pair}")
        if number in entries:
            raise _Problem(f"pair {number} is labelled twice")
        entries[number] = entry
    labels: list[PairLabel] = []
    for number, pair in enumerate(pairs, start=1):
        given = entries.get(number)
        if given is None:
            raise _Problem(f"pair {number} has no label")
        places = excerpt_places(pair.passage.text, given.sentence)
        if not places:
            raise _Problem(f"the sentence given for pair {number} is not in passage {number}")
        start = pair.passage.offsets[0] + places[0][0]
        end = pair.passage.offsets[0] + places[0][1]
        local = (start - pair.passage.offsets[0], end - pair.passage.offsets[0])
        labels.append(
            PairLabel(
                source_id=pair.source_id,
                passage_id=pair.passage.passage_id,
                label=given.label,
                sentence=pair.passage.text[local[0] : local[1]],
                sentence_offsets=(start, end),
                rationale=" ".join(given.rationale.split()),
            )
        )
    return labels


def assess_agreement(
    claim: str,
    candidates: Sequence[EvidenceCandidate],
    sources: Sequence[StoredSource],
    caller: ModelCaller,
    *,
    model: str,
    max_output_tokens: int = MAX_OUTPUT_TOKENS,
) -> Agreement:
    """Label each passage S2 found for a claim, and each source from its pairs.

    Raises:
        SemanticAgreementError: The model's labels failed the checks twice.
        ValueError: A candidate's source or passage is not among `sources`.
        ModelProviderError: The call failed, as the caller raises it.
        OutputLimitError: The second answer was cut off by the output limit.
    """
    pairs = _pairs(candidates, sources)
    if not pairs:
        return Agreement(pairs=())
    prompt = load_agreement_prompt()
    blocks = [f"<claim>\n{claim}\n</claim>"]
    for number, pair in enumerate(pairs, start=1):
        table_before, table_after = _table_blocks(pair)
        blocks.append(
            f'<pair number="{number}" source="{pair.source_id}">\n'
            + "\n".join(
                (
                    *table_before,
                    _block("context_before", pair.before),
                    _block("passage", pair.passage),
                    _block("context_after", pair.after),
                    *table_after,
                )
            )
            + "\n</pair>"
        )
    asked = "\n\n".join(blocks)
    problem = ""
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
            continue
        cut_off = None
        try:
            labels = _check(pairs, text)
        except _Problem as error:
            problem = str(error)
            continue
        by_source: dict[str, list[AgreementLabel]] = {}
        for label in labels:
            by_source.setdefault(label.source_id, []).append(label.label)
        return Agreement(
            pairs=tuple(labels),
            sources={source: source_label(found) for source, found in by_source.items()},
        )
    if cut_off is not None:
        raise cut_off
    raise SemanticAgreementError(
        f"the labels of the claim's passages failed the checks of RFC-001 S3 twice: {problem}"
    )
