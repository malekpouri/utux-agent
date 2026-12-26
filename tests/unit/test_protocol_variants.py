"""M2-17: the variants of S2 to S6 that the gold-set baselines use (RFC-002 section 8).

- `s1_s3`: S2 and S3 only, no scope check and no second assessor. The status
  comes from the S6 rules with S3's label in both places and no flags
  (maintainer, 2026-12-16).
- `same_model`: the full protocol with S3's model in S5, allowed only in the
  evaluation harness; the support check itself keeps refusing it.

The answers are synthetic.
"""

import json
from pathlib import Path
from typing import Any

import pytest
from test_support_check import MODELS, S2, S3, S4, S5, SOURCE, _Caller, project  # noqa: F401

from utux.errors import AssessorConfigError
from utux.schemas.claim_ledger import ClaimKind, ClaimStatus, SourceLabel
from utux.sources.store import read_source
from utux.verification.support import ProtocolVariant, run_protocol

CLAIM = "Synthetic method A reached 81.0 percent accuracy on dataset X."
ROLES = {
    "verifier_s2": MODELS["light"],
    "verifier_s3": MODELS["standard"],
    "verifier_s4": MODELS["standard"],
    "verifier_s5": MODELS["strong"],
}


def _run(directory: Path, answers: list[Any], variant: ProtocolVariant, **models: str) -> Any:
    caller = _Caller(answers)
    steps: dict[str, Any] = {}
    outcome = run_protocol(
        CLAIM,
        ClaimKind.FINDING,
        [read_source(directory, SOURCE)],
        caller,
        models={**ROLES, **models},
        families={},
        steps=steps,
        variant=variant,
    )
    return outcome, steps, caller


def test_s1_s3_asks_s2_and_s3_only(project: Path) -> None:  # noqa: F811
    outcome, steps, caller = _run(project, [S2, S3], ProtocolVariant.S1_S3)
    assert len(caller.calls) == 2
    assert [c["prompt_version"] for c in caller.calls] == [
        "evidence-selection@2",
        "semantic-agreement@2",
    ]
    assert "s4" not in steps
    assert "s5" not in steps
    assert outcome.primary == {SOURCE: SourceLabel.ENTAILS}
    assert outcome.secondary == {}
    assert outcome.flags == {}
    # S3's label in both places of the matrix: entails and entails is verified.
    assert outcome.verdict.status is ClaimStatus.VERIFIED


@pytest.mark.parametrize(
    ("label", "status"),
    [
        ("partial", ClaimStatus.PARTIALLY_SUPPORTED),
        ("neutral", ClaimStatus.INSUFFICIENT_EVIDENCE),
        ("contradicts", ClaimStatus.CONTRADICTED),
    ],
)
def test_s1_s3_takes_its_status_from_s3_alone(
    project: Path,  # noqa: F811
    label: str,
    status: ClaimStatus,
) -> None:
    s3 = json.loads(json.dumps(S3))
    s3["labels"][0]["label"] = label
    outcome, _, _ = _run(project, [S2, s3], ProtocolVariant.S1_S3)
    assert outcome.verdict.status is status


def test_same_model_runs_s5_on_s3s_model(project: Path) -> None:  # noqa: F811
    same = {"verifier_s5": MODELS["standard"]}
    outcome, steps, caller = _run(project, [S2, S3, S4, S5], ProtocolVariant.SAME_MODEL, **same)
    assert len(caller.calls) == 4
    assert caller.calls[3]["request"].model == MODELS["standard"]
    assert outcome.secondary == {SOURCE: SourceLabel.ENTAILS}
    assert outcome.verdict.status is ClaimStatus.VERIFIED
    assert "s5" in steps


def test_the_full_protocol_still_refuses_one_model_in_s3_and_s5(project: Path) -> None:  # noqa: F811
    same = {"verifier_s5": MODELS["standard"]}
    with pytest.raises(AssessorConfigError):
        _run(project, [S2, S3, S4, S5], ProtocolVariant.FULL, **same)
