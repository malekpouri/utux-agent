"""M2-17: the estimate of `utux eval verify`, priced per model from past calls.

The pilot's step 2 was refused at an estimate that the run's models could not
reach. Each model is priced only from earlier calls of the same model id, a
model with no priced call is unknown, and the estimate shows the calls and the
cost of each model, so that a model the run should not use is visible.
Synthetic models, events and releases only.
"""

import json
from decimal import Decimal
from pathlib import Path

import pytest
from eval_fakes import DEV_SPECS, FakeProvider, write_release
from mcp_fakes import new_project
from test_support_check import _configure

from utux.errors import EvaluationRefusedError
from utux.evalkit.gold import GoldItem, GoldSplit, read_gold_release
from utux.evalkit.scoring import Configuration, estimate_evaluation, evaluate_release
from utux.events.log import EventLog
from utux.schemas.event import EventStatus, EventType, NewEvent

CHEAP = "synthetic/cheap"
DEAR = "synthetic/dear"
SECOND = "synthetic/second"
NEW = "synthetic/never-called"

ROLES = {
    "verifier_s1": CHEAP,
    "verifier_s2": CHEAP,
    "verifier_s3": CHEAP,
    "verifier_s4": CHEAP,
    "verifier_s5": SECOND,
}


def _past(out: Path, calls: list[tuple[str, float | None]], evaluation: str = "ev-0001") -> None:
    """Write earlier model calls, with their costs, as an earlier evaluation's run."""
    path = out / evaluation / "runs" / "full-r1" / "events.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    log = EventLog(path)
    for model, cost in calls:
        log.append(
            NewEvent(
                actor="agent:verifier-s3",
                type=EventType.MODEL_CALL,
                status=EventStatus.OK,
                model=model,
                cost_usd=cost,
                data={"provider": "synthetic", "is_external": True},
            )
        )


@pytest.fixture
def items(tmp_path: Path) -> list[GoldItem]:
    release, _ = write_release(tmp_path / "release", DEV_SPECS)
    return [item for item in read_gold_release(release) if item.split is GoldSplit.DEV]


def test_each_model_is_priced_only_from_its_own_past_calls(
    tmp_path: Path, items: list[GoldItem]
) -> None:
    out = tmp_path / "out"
    # The dear model was used in another earlier evaluation; this run does not use it.
    _past(out, [(CHEAP, 0.001), (CHEAP, 0.003), (SECOND, 0.002)])
    _past(out, [(DEAR, 0.5), (DEAR, 0.7), (CHEAP, 0.002)], evaluation="ev-0002")
    estimate = estimate_evaluation(out, items, ROLES, [Configuration.FULL], 1)
    # Four claims, full: S2, S3 and S4 on the cheap model (12 calls at its mean of
    # 0.002), S5 on the second model (4 calls at 0.002): 0.024 + 0.008 = 0.032 USD.
    assert estimate.per_model == {CHEAP: 12, SECOND: 4}
    assert estimate.unknown_models == ()
    assert estimate.usd == Decimal("0.032")


def test_the_estimate_gives_each_models_cost(tmp_path: Path, items: list[GoldItem]) -> None:
    out = tmp_path / "out"
    _past(out, [(CHEAP, 0.001), (CHEAP, 0.003), (SECOND, 0.002), (DEAR, 0.5)])
    estimate = estimate_evaluation(out, items, ROLES, [Configuration.FULL], 1)
    assert estimate.per_model_usd == {CHEAP: Decimal("0.024"), SECOND: Decimal("0.008")}
    assert estimate.past_calls == {CHEAP: 2, SECOND: 1}


def test_a_model_never_priced_is_unknown_even_when_others_are(
    tmp_path: Path, items: list[GoldItem]
) -> None:
    out = tmp_path / "out"
    # The new model has one earlier call, of unknown cost: it is still never priced.
    _past(out, [(CHEAP, 0.002), (SECOND, 0.002), (DEAR, 0.5), (NEW, None)])
    roles = {**ROLES, "verifier_s3": NEW}
    estimate = estimate_evaluation(out, items, roles, [Configuration.FULL], 1)
    assert estimate.unknown_models == (NEW,)
    assert estimate.usd is None
    # The known models keep their cost in the breakdown; the unknown one has none.
    assert estimate.per_model_usd == {CHEAP: Decimal("0.016"), SECOND: Decimal("0.008")}


def test_the_lines_show_the_calls_and_cost_of_each_model(
    tmp_path: Path, items: list[GoldItem]
) -> None:
    out = tmp_path / "out"
    _past(out, [(CHEAP, 0.001), (CHEAP, 0.003), (SECOND, 0.002)])
    roles = {**ROLES, "verifier_s4": NEW}
    lines = estimate_evaluation(out, items, roles, [Configuration.FULL], 1).lines()
    assert "  synthetic/cheap: 8 calls, about 0.016 USD (mean of 2 past calls)" in lines
    assert "  synthetic/never-called: 4 calls, unknown price (no past call with a cost)" in lines
    assert "  synthetic/second: 4 calls, about 0.008 USD (mean of 1 past call)" in lines
    # One line per model, sorted by model id, after the line with the total.
    breakdown = [line for line in lines if line.startswith("  ")]
    assert breakdown == sorted(breakdown)
    assert len(breakdown) == 3


def test_a_refusal_over_the_budget_names_each_models_calls_and_cost(tmp_path: Path) -> None:
    project = new_project(tmp_path / "system")
    _configure(
        project,
        tiers={"light": CHEAP, "standard": DEAR, "strong": SECOND},
        families={CHEAP: "first", DEAR: "first", SECOND: "second"},
    )
    release = write_release(tmp_path / "release", DEV_SPECS)
    out = tmp_path / "out"
    _past(out, [(CHEAP, 0.001), (DEAR, 0.5), (SECOND, 0.002)])
    provider = FakeProvider(list(DEV_SPECS))
    with pytest.raises(EvaluationRefusedError) as refused:
        evaluate_release(
            release[0],
            sources=release[1],
            split=GoldSplit.DEV,
            project=project,
            out=out,
            budget_usd=Decimal(1),
            configurations=(Configuration.FULL,),
            runs=1,
            allow_unknown_cost=False,
            test_look=False,
            repository=None,
        )
    message = str(refused.value)
    assert "more than the budget of 1 USD" in message
    assert "synthetic/dear: 8 calls, about 4 USD" in message
    assert "synthetic/cheap: 4 calls, about 0.004 USD" in message
    assert "synthetic/second: 4 calls, about 0.008 USD" in message
    assert provider.requests == []


# Pricing from another directory: --price-from (maintainer, 2026-12-27) -------------------------


def test_the_estimate_may_be_priced_from_another_directory(
    tmp_path: Path, items: list[GoldItem]
) -> None:
    """A new directory, such as one for test looks, has no past calls of its own."""
    out = tmp_path / "looks"
    pilot = tmp_path / "pilot"
    _past(pilot, [(CHEAP, 0.001), (CHEAP, 0.003), (SECOND, 0.002)])
    alone = estimate_evaluation(out, items, ROLES, [Configuration.FULL], 1)
    assert alone.unknown_models == (CHEAP, SECOND)
    assert alone.priced_from == (str(out.resolve()),)
    estimate = estimate_evaluation(out, items, ROLES, [Configuration.FULL], 1, price_from=pilot)
    assert estimate.unknown_models == ()
    assert estimate.usd == Decimal("0.032")
    assert estimate.priced_from == (str(out.resolve()), str(pilot.resolve()))
    assert estimate.to_json()["priced_from"] == [str(out.resolve()), str(pilot.resolve())]
    assert f"Priced from past calls in: {out.resolve()}, {pilot.resolve()}" in estimate.lines()


def test_past_calls_of_both_directories_count(tmp_path: Path, items: list[GoldItem]) -> None:
    out = tmp_path / "looks"
    pilot = tmp_path / "pilot"
    _past(out, [(CHEAP, 0.001)])
    _past(pilot, [(CHEAP, 0.003), (SECOND, 0.002)])
    estimate = estimate_evaluation(out, items, ROLES, [Configuration.FULL], 1, price_from=pilot)
    assert estimate.past_calls == {CHEAP: 2, SECOND: 1}
    assert estimate.usd == Decimal("0.032")


def _evaluate_dev(tmp_path: Path, **options: object) -> Path:
    project = tmp_path / "system" / "project"
    release = (tmp_path / "release" / "synthetic-release.jsonl", tmp_path / "release" / "sources")
    if not project.exists():
        # Created once per test: a test may evaluate twice.
        project = new_project(tmp_path / "system")
        _configure(
            project,
            tiers={"light": CHEAP, "standard": CHEAP, "strong": SECOND},
            families={CHEAP: "first", SECOND: "second"},
        )
        release = write_release(tmp_path / "release", DEV_SPECS)
    settings: dict[str, object] = {
        "split": GoldSplit.DEV,
        "project": project,
        "out": tmp_path / "looks",
        "budget_usd": Decimal(1),
        "configurations": (Configuration.FULL,),
        "runs": 1,
        "allow_unknown_cost": False,
        "test_look": False,
        "repository": None,
        "provider": FakeProvider(list(DEV_SPECS)),
        **options,
    }
    result = evaluate_release(release[0], sources=release[1], **settings)  # type: ignore[arg-type]
    return result.directory


def test_price_from_keeps_the_budget_check_without_allow_unknown_cost(tmp_path: Path) -> None:
    pilot = tmp_path / "pilot"
    _past(pilot, [(CHEAP, 0.001), (SECOND, 0.002)])
    with pytest.raises(EvaluationRefusedError, match="more than the budget"):
        _evaluate_dev(tmp_path, price_from=pilot, budget_usd=Decimal("0.001"))
    assert not (tmp_path / "looks").exists()
    directory = _evaluate_dev(tmp_path, price_from=pilot)
    record = json.loads((directory / "evaluation.json").read_text(encoding="utf-8"))
    looks = str((tmp_path / "looks").resolve())
    assert record["estimate"]["priced_from"] == [looks, str(pilot.resolve())]
    assert record["estimate"]["unknown_models"] == []


def test_the_unknown_price_refusal_names_price_from(tmp_path: Path) -> None:
    with pytest.raises(EvaluationRefusedError, match="--price-from"):
        _evaluate_dev(tmp_path)


def test_price_from_must_be_an_existing_directory(tmp_path: Path) -> None:
    with pytest.raises(EvaluationRefusedError, match="--price-from"):
        _evaluate_dev(tmp_path, price_from=tmp_path / "missing")
    assert not (tmp_path / "looks").exists()
