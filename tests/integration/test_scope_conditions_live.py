"""M2-11: a live test of S4 scope and conditions on synthetic pairs (rule 10).

The maintainer runs it before merge: `uv run pytest -m live
tests/integration/test_scope_conditions_live.py`. It needs
`OPENROUTER_API_KEY`; the model can be chosen with `UTUX_LIVE_SCOPE_MODEL`.
It costs a fraction of a cent. It checks that a real model's templates pass
the checks of S4 and that two plain overreaches raise their flags.
"""

import os

import pytest

from utux.interfaces.model_provider import ModelRequest, ModelResponse
from utux.providers.openai_compatible import openrouter
from utux.schemas.claim_ledger import AgreementLabel, ScopeFlag
from utux.verification.scope import assess_scope
from utux.verification.semantic import PairLabel

pytestmark = pytest.mark.live

PASSAGE = "In mice, synthetic drug D may lower blood pressure by 12 percent compared with placebo."


class _Direct:
    """Calls the provider and keeps each raw answer, which is synthetic, for a failure."""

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
        ("Synthetic drug D lowers blood pressure by 12 percent compared with placebo.",
         {ScopeFlag.OVERGENERALISATION, ScopeFlag.CERTAINTY_ESCALATION}),
        ("In mice, synthetic drug D may lower blood pressure by 30 percent compared with placebo.",
         {ScopeFlag.MAGNITUDE_MISMATCH}),
    ],
)  # fmt: skip
def test_a_real_models_templates_raise_the_plain_flags(
    claim: str, expected: set[ScopeFlag]
) -> None:
    pair = PairLabel(
        source_id="doi:10.0000/synthetic",
        passage_id="p-00000000-0",
        label=AgreementLabel.PARTIAL,
        sentence=PASSAGE,
        sentence_offsets=(0, len(PASSAGE)),
        rationale="Synthetic.",
    )
    model = os.environ.get("UTUX_LIVE_SCOPE_MODEL", "openai/gpt-4o-mini")
    caller = _Direct()
    try:
        result = assess_scope(
            claim, {(pair.source_id, pair.passage_id): PASSAGE}, [pair], caller, model=model
        )
        (scoped,) = result.pairs
        assert expected <= {entry.flag for entry in scoped.flags}, scoped
    except BaseException:
        # The texts are synthetic: print the model's raw answers to diagnose.
        for number, answer in enumerate(caller.answers, start=1):
            print(f"--- raw answer {number} ---\n{answer}")
        raise
