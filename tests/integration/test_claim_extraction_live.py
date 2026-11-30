"""M2-08: a live test of S1 claim extraction on a few synthetic text units (rule 10).

The maintainer runs it before merge: `uv run pytest -m live
tests/integration/test_claim_extraction_live.py`. It needs
`OPENROUTER_API_KEY`; the model can be chosen with
`UTUX_LIVE_CLAIMS_MODEL`. It costs a fraction of a cent. The texts are
synthetic; the test checks that a real model's answers pass the
deterministic checks of RFC-001 S1, not the quality of its claims.
"""

import os

import pytest

from utux.interfaces.model_provider import ModelRequest, ModelResponse
from utux.providers.openai_compatible import openrouter
from utux.schemas.claim_ledger import ClaimKind
from utux.verification.claims import TextUnit, extract_claims

pytestmark = pytest.mark.live

UNITS = [
    (
        "Synthetic method A is faster and more accurate than method B on dataset X [@doe2020].",
        {"doe2020"},
        2,
    ),
    (
        "Pretraining helps small synthetic models [@roe2021] but not large ones [@wu2019]. "
        "Benchmarks of this kind are widely used.",
        {"roe2021", "wu2019"},
        3,
    ),
]


class _Direct:
    """Calls the provider without a project; the live test has no event log."""

    def __init__(self) -> None:
        self._provider = openrouter()

    def call(self, request: ModelRequest, **options: object) -> ModelResponse:
        return self._provider.complete(request)


@pytest.mark.skipif(
    not os.environ.get("OPENROUTER_API_KEY"), reason="OPENROUTER_API_KEY is not set"
)
@pytest.mark.parametrize(("text", "keys", "at_least"), UNITS)
def test_a_real_model_passes_the_deterministic_checks(
    text: str, keys: set[str], at_least: int
) -> None:
    model = os.environ.get("UTUX_LIVE_CLAIMS_MODEL", "openai/gpt-4o-mini")
    result = extract_claims(
        TextUnit(file="literature.md", start=0, text=text), keys, _Direct(), model=model
    )
    assert len(result.claims) >= at_least
    for claim in result.claims:
        assert set(claim.cited_sources) <= keys
        assert isinstance(claim.kind, ClaimKind)
        assert 0 <= claim.span.start < claim.span.end <= len(text)
