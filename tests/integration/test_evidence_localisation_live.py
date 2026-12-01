"""M2-09: a live test of S2 evidence localisation on a synthetic source (rule 10).

The maintainer runs it before merge: `uv run pytest -m live
tests/integration/test_evidence_localisation_live.py`. It needs
`OPENROUTER_API_KEY`; the model can be chosen with
`UTUX_LIVE_EVIDENCE_MODEL`. It costs a fraction of a cent. It checks that a
real model's quotes survive the deterministic check of RFC-001 S2, not
their quality.
"""

import os
from pathlib import Path

import pytest

from utux.interfaces.model_provider import ModelRequest, ModelResponse
from utux.providers.openai_compatible import openrouter
from utux.schemas.source_record import SourceRecord
from utux.sources.store import StoredSource
from utux.verification.evidence import localise_evidence

pytestmark = pytest.mark.live

RECORD = Path(__file__).resolve().parents[1] / "fixtures" / "source_record" / "valid"
TEXT = (
    "We compare two synthetic methods on dataset X. Method A reached 81.0 percent accuracy, "
    "and method B reached 74.0 percent. Training took three hours for each method. "
    "The code and data are released under an open licence."
)


class _Direct:
    def __init__(self) -> None:
        self._provider = openrouter()

    def call(self, request: ModelRequest, **options: object) -> ModelResponse:
        return self._provider.complete(request)


@pytest.mark.skipif(
    not os.environ.get("OPENROUTER_API_KEY"), reason="OPENROUTER_API_KEY is not set"
)
def test_a_real_models_quotes_pass_the_check() -> None:
    record = SourceRecord.from_json(
        (RECORD / "abstract_from_index.json").read_text(encoding="utf-8"), "record"
    )
    model = os.environ.get("UTUX_LIVE_EVIDENCE_MODEL", "openai/gpt-4o-mini")
    result = localise_evidence(
        "Synthetic method A reached 81.0 percent accuracy on dataset X.",
        [StoredSource(record=record, text=TEXT)],
        _Direct(),
        model=model,
    )
    assert result.candidates, f"no candidate survived; discarded: {result.discarded}"
    for candidate in result.candidates:
        start, end = candidate.offsets
        assert TEXT[start:end] == candidate.quote
