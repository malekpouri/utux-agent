"""M2-10: a live test of S3 semantic agreement on synthetic pairs (rule 10).

The maintainer runs it before merge: `uv run pytest -m live
tests/integration/test_semantic_agreement_live.py`. It needs
`OPENROUTER_API_KEY`; the model can be chosen with
`UTUX_LIVE_AGREEMENT_MODEL`. It costs a fraction of a cent. It checks that
a real model's labels pass the checks of S3, and that two plain cases get
their obvious labels.
"""

import os
from pathlib import Path

import pytest

from utux.interfaces.model_provider import ModelRequest, ModelResponse
from utux.providers.openai_compatible import openrouter
from utux.schemas.claim_ledger import AgreementLabel, CheckedText, ExtractionQuality
from utux.schemas.source_record import SourceRecord
from utux.sources.passages import split_passages
from utux.sources.store import StoredSource
from utux.verification.evidence import EvidenceCandidate
from utux.verification.semantic import assess_agreement

pytestmark = pytest.mark.live

RECORD = Path(__file__).resolve().parents[1] / "fixtures" / "source_record" / "valid"
TEXT = (
    "We compare two synthetic methods on dataset X. Method A reached 81.0 percent accuracy. "
    "Method B reached 74.0 percent accuracy. The code is released under an open licence."
)


class _Direct:
    def __init__(self) -> None:
        self._provider = openrouter()

    def call(self, request: ModelRequest, **options: object) -> ModelResponse:
        return self._provider.complete(request)


@pytest.mark.skipif(
    not os.environ.get("OPENROUTER_API_KEY"), reason="OPENROUTER_API_KEY is not set"
)
@pytest.mark.parametrize(
    ("claim", "expected"),
    [
        ("Synthetic method A reached 81.0 percent accuracy on dataset X.", AgreementLabel.ENTAILS),
        (
            "Synthetic method A reached 95.0 percent accuracy on dataset X.",
            AgreementLabel.CONTRADICTS,
        ),
    ],
)
def test_a_real_model_labels_two_plain_pairs(claim: str, expected: AgreementLabel) -> None:
    record = SourceRecord.from_json(
        (RECORD / "abstract_from_index.json").read_text(encoding="utf-8"), "record"
    )
    passage = split_passages(TEXT, CheckedText.ABSTRACT)[1]
    candidate = EvidenceCandidate(
        source_id=record.source_id,
        passage_id=passage.passage_id,
        offsets=passage.offsets,
        quote=passage.text,
        checked_text=CheckedText.ABSTRACT,
        extraction_quality=ExtractionQuality.CLEAN,
    )
    model = os.environ.get("UTUX_LIVE_AGREEMENT_MODEL", "openai/gpt-4o-mini")
    result = assess_agreement(
        claim, [candidate], [StoredSource(record=record, text=TEXT)], _Direct(), model=model
    )
    (pair,) = result.pairs
    assert pair.label is expected
    start, end = pair.sentence_offsets
    assert TEXT[start:end] == pair.sentence
