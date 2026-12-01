"""M2-12: a live test of S5 independent assessment on a synthetic source (rule 10).

The maintainer runs it before merge: `uv run pytest -m live
tests/integration/test_independent_assessment_live.py`. It needs
`OPENROUTER_API_KEY`. S5's model is `UTUX_LIVE_S5_MODEL` (default
`anthropic/claude-haiku-5.5`); S3's, against which the family is checked,
is `UTUX_LIVE_S3_MODEL` (default `openai/gpt-4o-mini`). Both defaults are
in OpenRouter's list of models (`GET https://openrouter.ai/api/v1/models`,
read 2026-12-01); `anthropic/claude-3.5-haiku` no longer is. It costs a
fraction of a cent. When it fails, it prints the model's raw answers, which
are synthetic, and the cause of an unavailable assessor.
"""

import os
from pathlib import Path

import pytest

from utux.interfaces.model_provider import ModelRequest, ModelResponse
from utux.providers.openai_compatible import openrouter
from utux.schemas.claim_ledger import SourceLabel
from utux.schemas.source_record import SourceRecord
from utux.sources.store import StoredSource
from utux.verification.independent import assess_independently

pytestmark = pytest.mark.live

RECORD = Path(__file__).resolve().parents[1] / "fixtures" / "source_record" / "valid"
TEXT = (
    "We compare two synthetic methods on dataset X. Method A reached 81.0 percent accuracy. "
    "Method B reached 74.0 percent accuracy. The code is released under an open licence."
)


class _Direct:
    def __init__(self) -> None:
        self._provider = openrouter()
        self.answers: list[str] = []

    def call(self, request: ModelRequest, **options: object) -> ModelResponse:
        response = self._provider.complete(request)
        self.answers.append(response.content)
        return response


@pytest.mark.skipif(
    not os.environ.get("OPENROUTER_API_KEY"), reason="OPENROUTER_API_KEY is not set"
)
@pytest.mark.parametrize(
    ("claim", "expected"),
    [
        ("Synthetic method A reached 81.0 percent accuracy on dataset X.", SourceLabel.ENTAILS),
        ("Synthetic method A reached 95.0 percent accuracy on dataset X.", SourceLabel.CONTRADICTS),
    ],
)
def test_a_real_model_assesses_two_plain_claims(claim: str, expected: SourceLabel) -> None:
    record = SourceRecord.from_json(
        (RECORD / "abstract_from_index.json").read_text(encoding="utf-8"), "record"
    )
    caller = _Direct()
    result = None
    try:
        result = assess_independently(
            claim,
            [StoredSource(record=record, text=TEXT)],
            caller,
            model=os.environ.get("UTUX_LIVE_S5_MODEL", "anthropic/claude-haiku-5.5"),
            s3_model=os.environ.get("UTUX_LIVE_S3_MODEL", "openai/gpt-4o-mini"),
            families={},
        )
        assert not result.unavailable, result
        (source,) = result.sources
        assert source.label is expected
        start, end = source.offsets
        assert TEXT[start:end] == source.quote
    except BaseException:
        for number, answer in enumerate(caller.answers, start=1):
            print(f"--- raw answer {number} ---\n{answer}")
        if result is not None and result.failure is not None:
            print(f"--- why the assessor was unavailable ---\n{result.failure}")
        raise
