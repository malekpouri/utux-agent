"""The single-model baseline of RFC-002 section 8: one model, one prompt (M2-17).

"Is this claim supported by this source?" One call per claim-source pair, on
S3's model, under `baseline-single@1`. The model gives one agreement label
(`entails`, `partial`, `neutral` or `contradicts`) and the sentence that
justifies it; code checks that the sentence is in the source. A fixed table,
`BASELINE_STATUS`, turns the label into a status. A model never names a
status (maintainer, 2026-12-16).

The baseline exists only for scoring on the gold set. Its statuses never
reach a claim ledger.
"""

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from importlib.resources import files

from pydantic import BaseModel, ConfigDict, ValidationError

from utux.errors import BaselineAnswerError, OutputLimitError
from utux.interfaces.model_provider import Message, MessageRole, ModelRequest
from utux.schemas.claim_ledger import AgreementLabel, ClaimStatus
from utux.verification.claims import (
    MAX_OUTPUT_TOKENS,
    ModelCaller,
    Prompt,
    complete_text,
    excerpt_places,
    retry_reason,
)

BASELINE_PROMPT = "baseline-single@1"
ACTOR = "agent:baseline-single"
TIMEOUT_SECONDS = 120.0

BASELINE_STATUS: Mapping[AgreementLabel, ClaimStatus] = {
    AgreementLabel.ENTAILS: ClaimStatus.VERIFIED,
    AgreementLabel.PARTIAL: ClaimStatus.PARTIALLY_SUPPORTED,
    AgreementLabel.CONTRADICTS: ClaimStatus.CONTRADICTED,
    AgreementLabel.NEUTRAL: ClaimStatus.INSUFFICIENT_EVIDENCE,
}
"""The fixed table from the baseline's label to a status: the diagonal of RFC-001's matrix."""

_FENCE = re.compile(r"^```(?:json)?\s*\n(.*)\n```$", re.DOTALL)


def load_baseline_prompt() -> Prompt:
    """The prompt `BASELINE_PROMPT`, from the package."""
    text = files("utux.evalkit").joinpath(f"prompts/{BASELINE_PROMPT}.md").read_text("utf-8")
    return Prompt(BASELINE_PROMPT, text)


@dataclass(frozen=True)
class BaselineLabel:
    """The baseline's label for one claim and source, and the sentence it rests on."""

    label: AgreementLabel
    sentence: str
    rationale: str


class _Answer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: AgreementLabel
    sentence: str
    rationale: str = ""


class _Problem(Exception):  # noqa: N818 - an internal signal with the problem text
    pass


def _check(source: str, content: str) -> BaselineLabel:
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
    places = excerpt_places(source, answer.sentence) if answer.sentence.strip() else []
    if not places:
        raise _Problem("the sentence is not in the source")
    start, end = places[0]
    return BaselineLabel(answer.label, source[start:end], " ".join(answer.rationale.split()))


def label_claim(
    claim: str,
    source: str,
    caller: ModelCaller,
    *,
    model: str,
    max_output_tokens: int = MAX_OUTPUT_TOKENS,
) -> BaselineLabel:
    """Ask one model for one label of a claim against a source's text.

    Raises:
        BaselineAnswerError: The answer failed the checks twice.
        ModelProviderError: The call failed, as the caller raises it.
        OutputLimitError: The second answer was cut off by the output limit.
    """
    prompt = load_baseline_prompt()
    asked = f"<claim>\n{claim}\n</claim>\n\n<source>\n{source}\n</source>"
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
            return _check(source, text)
        except _Problem as error:
            problem = str(error)
    if cut_off is not None:
        raise cut_off
    raise BaselineAnswerError(
        f"the single-model baseline's answer failed the checks twice: {problem}"
    )
