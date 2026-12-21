"""The protocol's output limit, and answers cut off by it (maintainer, 2026-12-20).

Every request of S1 to S5 and of the single-model baseline asks for at most
`MAX_OUTPUT_TOKENS`. An answer that stops for its length has its own failure
reason, `output_limit_reached`, and is not asked again. All answers here are
synthetic.
"""

import json
from decimal import Decimal
from pathlib import Path

import pytest
from eval_fakes import FakeProvider, Spec
from mcp_fakes import new_project
from test_gold_scoring import _evaluate, _write_release
from test_support_check import ALL, CITATIONS, _Caller, _configure, _ledger, _unit, project

from utux.evalkit.evaluation_record import (
    Configuration,
    load_evaluation_record,
)
from utux.interfaces.model_provider import FinishReason, ModelRequest, ModelResponse
from utux.schemas.claim_ledger import ClaimStatus
from utux.verification.support import verify_units

__all__ = ["project"]


class CutOffProvider(FakeProvider):
    """Cuts off every answer of one step, keeping every request it was sent."""

    def __init__(self, specs: tuple[Spec, ...], step: str | None, *, whole: bool = False) -> None:
        super().__init__(list(specs))
        self.step = step
        self.whole = whole
        self.sent: list[ModelRequest] = []

    def complete(self, request: ModelRequest) -> ModelResponse:
        self.sent.append(request)
        answer = super().complete(request)
        if self.requests[-1][0] != self.step:
            return answer
        content = answer.content if self.whole else answer.content[:12]
        return answer.model_copy(update={"content": content, "finish_reason": FinishReason.LENGTH})


SPECS = (Spec(80, "dev", "verified", "entails"),)


@pytest.fixture
def system(tmp_path: Path) -> Path:
    made = new_project(tmp_path / "system")
    _configure(made)
    return made


def _predictions(directory: Path, run: str = "full-r1") -> list[dict[str, object]]:
    path = directory / "runs" / run / "predictions.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_the_limit_is_4096_tokens() -> None:
    from utux.verification.claims import MAX_OUTPUT_TOKENS, OUTPUT_LIMIT_REACHED

    assert MAX_OUTPUT_TOKENS == 4096
    assert OUTPUT_LIMIT_REACHED == "output_limit_reached"


def test_every_evaluation_request_sets_the_limit_and_the_logs_record_it(
    system: Path, tmp_path: Path
) -> None:
    """S2 to S5 and the baseline: 5 requests, 5 events, and the evaluation record."""
    release = _write_release(tmp_path / "release", SPECS)
    provider = CutOffProvider(SPECS, None)
    result = _evaluate(
        system,
        release,
        tmp_path / "out",
        provider,
        configurations=(Configuration.FULL, Configuration.SINGLE_MODEL),
        budget_usd=Decimal(1),
    )
    assert [step for step, _ in provider.requests] == ["s2", "s3", "s4", "s5", "baseline"]
    assert [r.max_output_tokens for r in provider.sent] == [4096] * 5
    logged = [
        json.loads(line)["data"]["max_output_tokens"]
        for path in sorted(result.directory.glob("runs/*/events.jsonl"))
        for line in path.read_text(encoding="utf-8").splitlines()
        if json.loads(line)["type"] == "model_call"
    ]
    assert logged == [4096] * 5
    record = load_evaluation_record(result.directory / "evaluation.json")
    assert record.max_output_tokens == 4096


def test_every_request_of_the_support_check_sets_the_limit(project: Path) -> None:
    """S1 to S5 under `utux verify`."""
    caller = _Caller(ALL)
    verify_units(project, [_unit()], CITATIONS, caller)
    limits = [c["request"].max_output_tokens for c in caller.calls]  # type: ignore[attr-defined]
    assert limits == [4096] * 5


@pytest.mark.parametrize("step", ["s2", "s3", "s4", "s5"])
def test_a_cut_off_answer_has_its_own_failure_reason(
    system: Path, tmp_path: Path, step: str
) -> None:
    """The claim is unverified for `output_limit_reached`; the step is not asked again."""
    release = _write_release(tmp_path / "release", SPECS)
    provider = CutOffProvider(SPECS, step)
    result = _evaluate(system, release, tmp_path / "out", provider)
    (prediction,) = _predictions(result.directory)
    assert prediction["status"] == "unverified"
    assert prediction["failure_reason"] == "output_limit_reached"
    assert [s for s, _ in provider.requests].count(step) == 1


def test_a_cut_off_baseline_answer_has_the_same_reason(system: Path, tmp_path: Path) -> None:
    release = _write_release(tmp_path / "release", SPECS)
    provider = CutOffProvider(SPECS, "baseline")
    result = _evaluate(
        system,
        release,
        tmp_path / "out",
        provider,
        configurations=(Configuration.SINGLE_MODEL,),
    )
    (prediction,) = _predictions(result.directory, "single_model-r1")
    assert prediction["failure_reason"] == "output_limit_reached"
    assert len(provider.requests) == 1


def test_an_answer_that_parses_but_was_cut_off_is_not_used(system: Path, tmp_path: Path) -> None:
    """The finish reason decides, not whether the text happens to be valid."""
    release = _write_release(tmp_path / "release", SPECS)
    result = _evaluate(system, release, tmp_path / "out", CutOffProvider(SPECS, "s3", whole=True))
    (prediction,) = _predictions(result.directory)
    assert prediction["failure_reason"] == "output_limit_reached"


def test_an_invalid_answer_keeps_its_own_reason(system: Path, tmp_path: Path) -> None:
    specs = (Spec(81, "dev", "verified", "entails", s4_invalid=True),)
    release = _write_release(tmp_path / "release", specs)
    result = _evaluate(system, release, tmp_path / "out", CutOffProvider(specs, None))
    (prediction,) = _predictions(result.directory)
    assert prediction["failure_reason"] == "ScopeAssessmentError"


def test_cut_off_answers_do_not_count_as_failed_calls(system: Path, tmp_path: Path) -> None:
    """The provider answered, so six in a row do not stop the evaluation."""
    specs = tuple(Spec(n, "dev", "verified", "entails") for n in range(82, 88))
    release = _write_release(tmp_path / "release", specs)
    result = _evaluate(system, release, tmp_path / "out", CutOffProvider(specs, "s2"))
    reasons = [p["failure_reason"] for p in _predictions(result.directory)]
    assert reasons == ["output_limit_reached"] * 6


class _CutOffCaller(_Caller):
    """The support check's scripted caller, with the answer of one call cut off."""

    def __init__(self, answers: list[object], cut: int) -> None:
        super().__init__(answers)
        self.cut = cut

    def call(self, request: ModelRequest, **options: object) -> ModelResponse:
        answer = super().call(request, **options)
        if len(self.calls) - 1 != self.cut:
            return answer
        return answer.model_copy(update={"finish_reason": FinishReason.LENGTH})


def test_the_support_check_names_a_cut_off_step(project: Path) -> None:
    """S3's answer is cut off: the claim is unverified, and the run names the error."""
    run = verify_units(project, [_unit()], CITATIONS, _CutOffCaller(ALL, 2))
    (failure,) = run.claims_not_checked
    assert (failure.step, failure.error_type) == ("s3", "OutputLimitError")
    (entry,) = _ledger(project)
    assert entry.status is ClaimStatus.UNVERIFIED


def test_the_support_check_names_a_cut_off_extraction(project: Path) -> None:
    """S1's answer is cut off: the unit fails for the limit, not for invalid claims."""
    run = verify_units(project, [_unit()], CITATIONS, _CutOffCaller(ALL, 0))
    (failure,) = run.units_not_checked
    assert failure.reason == "output_limit_reached"
