"""S2, evidence localisation (RFC-001, step S2; M2-09).

For one claim and the stored text of each cited source:

1. **Retrieval.** The text is split into passages by the shared splitter
   (`passages@1`), and BM25 ranks them against the claim on the standard
   library: the top `FULL_TEXT_K` passages of a full text, every passage of
   an abstract (RFC-001 section 8). A full text that is a table
   (`tables@1`) shows every passage, in text order, up to
   `TABLE_MAX_CHARACTERS`; a longer table keeps the top `FULL_TEXT_K` rows,
   after its caption and header row, which are always shown. No embedding
   model is used in M2.
2. **Selection.** A model sees the claim and the retrieved passages, as
   data, and returns a verbatim quote from each passage that bears on the
   claim.
3. **The check.** A quote is kept only if it is an exact substring of its
   passage after whitespace normalisation, and is then stored as the
   source's own text at its offsets. Other quotes, and quotes of a passage
   that was not shown, are discarded and counted by reason.

A source without stored text is listed as `no_text`. When no cited source
has text, the result is `no_text` and no model is called; when no quote
survives, it is `no_evidence_found` (RFC-001 S2, "Failure"). An answer that
is not the JSON asked for is asked once more; a second one raises
`EvidenceLocalisationError`.
"""

import json
import math
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from importlib.resources import files

from pydantic import BaseModel, ConfigDict, ValidationError

from utux.errors import EvidenceLocalisationError, OutputLimitError
from utux.interfaces.model_provider import Message, MessageRole, ModelRequest
from utux.schemas.claim_ledger import CheckedText, ExtractionQuality, Reason
from utux.schemas.common import NonEmptyText
from utux.sources.passages import SPLITTER_VERSION, Passage, split_passages
from utux.sources.store import StoredSource
from utux.sources.tables import TABLE_MAX_CHARACTERS, TABLES_VERSION, table_view
from utux.verification.claims import (
    MAX_OUTPUT_TOKENS,
    ModelCaller,
    Prompt,
    complete_text,
    excerpt_places,
    retry_reason,
)

EVIDENCE_PROMPT = "evidence-selection@2"
ACTOR = "agent:verifier-s2"
TIMEOUT_SECONDS = 120.0

FULL_TEXT_K = 8
"""Passages kept per full text; an abstract keeps all (RFC-001 section 8)."""

BM25_K1 = 1.5
BM25_B = 0.75
"""The common BM25 constants; working values, like k."""

STOP_WORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "has",
        "have",
        "in",
        "is",
        "it",
        "its",
        "of",
        "on",
        "or",
        "that",
        "the",
        "this",
        "to",
        "was",
        "were",
        "with",
    }
)
"""Words too common to rank by; a small fixed list."""

_WORD = re.compile(r"\w+")
_FENCE = re.compile(r"^```(?:json)?\s*\n(.*)\n```$", re.DOTALL)


def load_evidence_prompt() -> Prompt:
    """The prompt `EVIDENCE_PROMPT`, from the package."""
    text = files("utux.verification").joinpath(f"prompts/{EVIDENCE_PROMPT}.md").read_text("utf-8")
    return Prompt(EVIDENCE_PROMPT, text)


def tokens(text: str) -> list[str]:
    """The lower-case words and numbers of a text, without stop words."""
    return [word for word in _WORD.findall(text.lower()) if word not in STOP_WORDS]


def bm25_scores(query: Sequence[str], documents: Sequence[Sequence[str]]) -> list[float]:
    """The BM25 score of each document for a query, over these documents only.

    idf = ln((N - n + 0.5) / (n + 0.5) + 1), with k1 = 1.5 and b = 0.75.
    """
    count = len(documents)
    if count == 0:
        return []
    average = sum(len(d) for d in documents) / count or 1.0
    frequency = Counter(term for document in documents for term in set(document))
    scores = []
    for document in documents:
        terms = Counter(document)
        score = 0.0
        for term in set(query):
            tf = terms.get(term, 0)
            if not tf:
                continue
            n = frequency[term]
            idf = math.log((count - n + 0.5) / (n + 0.5) + 1)
            norm = tf + BM25_K1 * (1 - BM25_B + BM25_B * len(document) / average)
            score += idf * tf * (BM25_K1 + 1) / norm
        scores.append(score)
    return scores


def retrieval_settings() -> dict[str, str | int]:
    """What decides the passages shown: the splitter, k and the table view, as recorded."""
    return {
        "splitter": SPLITTER_VERSION,
        "full_text_k": FULL_TEXT_K,
        "tables": TABLES_VERSION,
        "table_max_characters": TABLE_MAX_CHARACTERS,
    }


def retrieve(claim: str, text: str, kind: CheckedText) -> tuple[Passage, ...]:
    """The passages of a stored text shown to S2 and S5 for a claim.

    A full text keeps its top `FULL_TEXT_K` by BM25, ties in text order; an
    abstract keeps every passage, ranked. A table (`tables@1`) within
    `TABLE_MAX_CHARACTERS` keeps every passage in text order; a longer one
    keeps its caption and header row first, then its top `FULL_TEXT_K` rows.
    """
    passages = split_passages(text, kind)
    scores = bm25_scores(tokens(claim), [tokens(p.text) for p in passages])
    ranked = sorted(range(len(passages)), key=lambda i: (-scores[i], i))
    view = table_view(text, kind)
    if view is not None:
        if len(text) <= TABLE_MAX_CHARACTERS:
            return passages
        lead = [i for i, p in enumerate(passages) if p.offsets[1] <= view.header[1]]
        rows = [i for i in ranked if passages[i].offsets[0] >= view.header[1]][:FULL_TEXT_K]
        return tuple(passages[i] for i in [*lead, *rows])
    if kind is CheckedText.FULL_TEXT:
        ranked = ranked[:FULL_TEXT_K]
    return tuple(passages[i] for i in ranked)


class EvidenceCandidate(BaseModel):
    """A checked quote of S2 (RFC-001 S2, "Output")."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_id: NonEmptyText
    passage_id: NonEmptyText
    offsets: tuple[int, int]
    quote: NonEmptyText
    checked_text: CheckedText
    extraction_quality: ExtractionQuality


@dataclass(frozen=True)
class Localisation:
    """The candidates of one claim, what was discarded, and the failure reason if any."""

    candidates: tuple[EvidenceCandidate, ...]
    no_text: tuple[str, ...]
    discarded: dict[str, int] = field(default_factory=dict)
    reason: Reason | None = None


class _Pick(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_id: str
    passage_id: str
    quote: str


class _Answer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidates: list[_Pick]


def _parse(content: str) -> _Answer | str:
    """The answer, or the problem with it."""
    text = content.strip()
    fenced = _FENCE.match(text)
    if fenced is not None:
        text = fenced.group(1)
    try:
        document = json.loads(text)
    except ValueError:
        return "the answer is not a JSON object"
    if not isinstance(document, dict):
        return "the answer is not a JSON object"
    try:
        return _Answer.model_validate(document)
    except ValidationError as error:
        return "; ".join(
            f"{'.'.join(str(p) for p in e['loc']) or 'answer'}: {e['msg']}"
            for e in error.errors(include_url=False)
        )


def _ask(
    claim: str,
    shown: dict[str, tuple[Passage, ...]],
    caller: ModelCaller,
    model: str,
    max_output_tokens: int,
) -> _Answer:
    prompt = load_evidence_prompt()
    blocks = [f"<claim>\n{claim}\n</claim>"]
    for source_id, passages in shown.items():
        lines = "\n".join(f"[{p.passage_id}] {' '.join(p.text.split())}" for p in passages)
        blocks.append(f'<source id="{source_id}">\n{lines}\n</source>')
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
        parsed = _parse(text)
        if isinstance(parsed, _Answer):
            return parsed
        problem = parsed
    if cut_off is not None:
        raise cut_off
    raise EvidenceLocalisationError(
        f"the choice of evidence was not a valid answer twice: {problem}"
    )


def localise_evidence(
    claim: str,
    sources: Sequence[StoredSource],
    caller: ModelCaller,
    *,
    model: str,
    max_output_tokens: int = MAX_OUTPUT_TOKENS,
) -> Localisation:
    """The checked evidence of one claim in the stored texts of its cited sources.

    Raises:
        EvidenceLocalisationError: The model's answer was not valid twice.
        ModelProviderError: The call failed, as the caller raises it.
        OutputLimitError: The second answer was cut off by the output limit.
    """
    with_text = [s for s in sources if s.text is not None and s.record.stored_text is not None]
    no_text = tuple(s.record.source_id for s in sources if s not in with_text)
    if not with_text:
        return Localisation(candidates=(), no_text=no_text, reason=Reason.NO_TEXT)
    shown: dict[str, tuple[Passage, ...]] = {}
    for source in with_text:
        assert source.text is not None and source.record.stored_text is not None  # noqa: PT018
        shown[source.record.source_id] = retrieve(claim, source.text, source.record.stored_text)
    answer = _ask(claim, shown, caller, model, max_output_tokens)
    records = {s.record.source_id: s for s in with_text}
    discarded: Counter[str] = Counter()
    candidates: dict[tuple[str, str, int, int], EvidenceCandidate] = {}
    for pick in answer.candidates:
        passage = next(
            (p for p in shown.get(pick.source_id, ()) if p.passage_id == pick.passage_id), None
        )
        if passage is None:
            discarded["unknown_passage"] += 1
            continue
        places = excerpt_places(passage.text, pick.quote)
        if not places:
            discarded["quote_not_found"] += 1
            continue
        start = passage.offsets[0] + places[0][0]
        end = passage.offsets[0] + places[0][1]
        source = records[pick.source_id]
        assert source.text is not None and source.record.stored_text is not None  # noqa: PT018
        quality = source.record.extraction_quality
        assert quality is not None
        key = (pick.source_id, pick.passage_id, start, end)
        candidates.setdefault(
            key,
            EvidenceCandidate(
                source_id=pick.source_id,
                passage_id=pick.passage_id,
                offsets=(start, end),
                quote=source.text[start:end],
                checked_text=source.record.stored_text,
                extraction_quality=quality,
            ),
        )
    found = tuple(candidates.values())
    return Localisation(
        candidates=found,
        no_text=no_text,
        discarded=dict(sorted(discarded.items())),
        reason=None if found else Reason.NO_EVIDENCE_FOUND,
    )
