"""The two pinned Gemini models of gold tooling (maintainer, 2026-11-30; ADR-0019).

`gemini-3.8-flash` returned 503 for a day; `gemini-3.1-flash-lite` answered.
Only these two are allowed. Each has its own prices from the pricing page,
and the cap uses each model's higher price. The writer and the checker of a
run use the same model, recorded on every event and every item. No test
calls Gemini.
"""

import json
from datetime import date
from pathlib import Path

import pytest
from provider_fakes import SYNTHETIC_KEY, ScriptedTransport, response
from synthetic_gold_corpus import synthetic_corpus

from utux.errors import ContractValidationError
from utux.evalkit.gold import Confirmation, GoldItem, PerturbationRecord
from utux.evalkit.model_perturb import (
    CAP_PRICES,
    GEMINI_MODEL,
    GEMINI_MODELS,
    PRICE_RETRIEVED,
    THINKING_LEVELS,
    CappedCaller,
    CostCapReachedError,
    build_model_perturbations,
    cap_cost_usd,
    estimated_cost_usd,
    gemini_provider,
)
from utux.evalkit.perturb import PerturbationType, build_rule_perturbations
from utux.evalkit.sample import SampleSizes, sample_v0
from utux.events.log import EventLog
from utux.interfaces.model_provider import Message, MessageRole
from utux.providers.scripted import ScriptedModelProvider, ScriptedReply

LITE = "gemini-3.1-flash-lite"
TODAY = date(2026, 11, 30)


@pytest.fixture
def corpus(tmp_path: Path) -> tuple[tuple[GoldItem, ...], dict[str, str]]:
    return synthetic_corpus(tmp_path / "data")


def _ok(content: object) -> ScriptedReply:
    return ScriptedReply(content=json.dumps(content), tokens_in=100, tokens_out=20, cost_usd=None)


def _message() -> tuple[Message, ...]:
    return (Message(role=MessageRole.USER, content="Synthetic."),)


# 1. Two models only, each with its own prices ---------------------------------------


def test_only_the_two_pinned_models_are_allowed() -> None:
    assert GEMINI_MODELS == ("gemini-3.8-flash", LITE)
    assert GEMINI_MODEL == "gemini-3.8-flash"
    for call in (
        lambda: gemini_provider(model="gemini-2.5-flash"),
        lambda: estimated_cost_usd(1, 1, TODAY, "gemini-2.5-flash"),
        lambda: cap_cost_usd(1, 1, "gemini-2.5-flash"),
    ):
        with pytest.raises(ValueError, match=r"gemini-3\.8-flash, gemini-3\.1-flash-lite"):
            call()


def test_flash_lite_has_its_own_prices_from_the_pricing_page() -> None:
    # Gemini 3.1 Flash-Lite, paid tier, standard, per million tokens (pricing
    # page, read 2026-11-30): input $0.25 (text, image, video) and $0.50
    # (audio); output, thinking included, $1.50. No change by date.
    assert PRICE_RETRIEVED == "2026-11-30"
    assert estimated_cost_usd(1_000_000, 0, TODAY, LITE) == pytest.approx(0.25)
    assert estimated_cost_usd(0, 1_000_000, date(2027, 6, 1), LITE) == pytest.approx(1.50)
    # The cap uses the model's higher price: audio's input price.
    assert (CAP_PRICES[LITE].input_per_million, CAP_PRICES[LITE].output_per_million) == (0.50, 1.50)
    assert cap_cost_usd(1_000_000, 1_000_000, LITE) == pytest.approx(2.0)


def test_flash_keeps_its_prices_and_its_cap() -> None:
    assert estimated_cost_usd(1_000_000, 1_000_000, TODAY) == pytest.approx(4.5)
    assert cap_cost_usd(1_000_000, 1_000_000) == pytest.approx(9.0)
    assert cap_cost_usd(1_000_000, 1_000_000, "gemini-3.8-flash") == pytest.approx(9.0)


def test_the_caller_reserves_and_counts_at_its_models_cap_price(tmp_path: Path) -> None:
    provider = ScriptedModelProvider([_ok({"disagree": False})], name="gemini")
    caller = CappedCaller(
        EventLog(tmp_path / "events.jsonl"),
        provider,
        max_cost_usd=1.0,
        model=LITE,
        today=lambda: TODAY,
    )
    reserved = caller.reservation_usd(_message())
    assert reserved == pytest.approx(cap_cost_usd(len("Synthetic.") + 16, 2048, LITE))
    caller.call(_message(), "perturb-check@1")
    assert caller.spent_cap_usd == pytest.approx(cap_cost_usd(100, 20, LITE))
    (event,) = list(EventLog(tmp_path / "events.jsonl"))
    assert event.data["estimated_cost_usd"] == pytest.approx(
        estimated_cost_usd(100, 20, TODAY, LITE)
    )


def test_an_unknown_model_is_refused_by_the_caller(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match=r"gemini-2\.5-flash"):
        CappedCaller(
            EventLog(tmp_path / "events.jsonl"),
            ScriptedModelProvider([], name="gemini"),
            max_cost_usd=1.0,
            model="gemini-2.5-flash",
        )


# 4. Thinking: set only where the documentation says the model accepts it ------------


def test_both_models_accept_thinking_level_and_get_low(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The thinking page (read 2026-11-30): gemini-3.1-flash-lite "On
    # (minimal)", levels "minimal, low, medium, high"; gemini-3.8-flash "On
    # (medium)", levels "low, medium, high".
    assert THINKING_LEVELS == {"gemini-3.8-flash": "low", LITE: "low"}
    monkeypatch.setenv("GEMINI_API_KEY", SYNTHETIC_KEY)
    transport = ScriptedTransport(response(200, "gemini_completion.json"))
    caller = CappedCaller(
        EventLog(tmp_path / "events.jsonl"),
        gemini_provider(transport=transport, model=LITE),
        max_cost_usd=1.0,
        model=LITE,
        today=lambda: TODAY,
    )
    caller.call(_message(), "perturb-check@1")
    ((request, _),) = transport.calls
    body = json.loads(request.body)
    assert body["model"] == LITE
    assert body["extra_body"] == {"google": {"thinking_config": {"thinking_level": "low"}}}


# 2 and 3. The model on every event and every item; writer and checker the same ---------


def test_every_event_records_the_writer_and_checker_model(tmp_path: Path) -> None:
    provider = ScriptedModelProvider([_ok({"disagree": False})], name="gemini")
    caller = CappedCaller(
        EventLog(tmp_path / "events.jsonl"),
        provider,
        max_cost_usd=0.02,
        model=LITE,
        today=lambda: TODAY,
    )
    caller.call(_message(), "perturb-check@1")
    with pytest.raises(CostCapReachedError):
        caller.call((Message(role=MessageRole.USER, content="x" * 100_000),), "perturb-check@1")
    events = list(EventLog(tmp_path / "events.jsonl"))
    assert len(events) == 2
    for event in events:
        assert (event.data["writer_model"], event.data["checker_model"]) == (LITE, LITE)
        assert event.model == LITE


def test_a_run_writes_and_checks_with_one_model_and_records_it_on_the_item(
    tmp_path: Path, corpus: tuple[tuple[GoldItem, ...], dict[str, str]]
) -> None:
    items, texts = corpus
    provider = ScriptedModelProvider(
        [_ok({"claim": "Alpha falls short of an accuracy of 81.0."}), _ok({"disagree": False})],
        name="gemini",
    )
    caller = CappedCaller(
        EventLog(tmp_path / "events.jsonl"),
        provider,
        max_cost_usd=1.0,
        model=LITE,
        today=lambda: TODAY,
    )
    run = build_model_perturbations(
        items, texts, caller, seed=3, per_type=1, types=(PerturbationType.DIRECTION,)
    )
    (child,) = run.items
    assert isinstance(child.hidden, PerturbationRecord)
    assert (child.hidden.writer_model, child.hidden.checker_model) == (LITE, LITE)
    # The writer's call and the checker's call ask for the same model.
    assert [request.model for request in provider.requests] == [LITE, LITE]


def test_rule_made_items_name_no_model(corpus: tuple[tuple[GoldItem, ...], dict[str, str]]) -> None:
    items, texts = corpus
    for child in build_rule_perturbations(items, texts, seed=7).items:
        assert isinstance(child.hidden, PerturbationRecord)
        assert (child.hidden.writer_model, child.hidden.checker_model) == (None, None)


def _record(**change: object) -> dict[str, object]:
    return {
        "target_error": "direction_mismatch",
        "secondary_errors": [],
        "error_class": "single_error",
        "confirmation": "model_check",
        "confirmed_by": None,
        "source_item": "G10000001",
        "writer_model": LITE,
        "checker_model": LITE,
        **change,
    }


def test_a_model_checked_record_names_its_models() -> None:
    PerturbationRecord.model_validate(_record())
    for change in ({"writer_model": None}, {"checker_model": None}):
        with pytest.raises(ValueError, match="model_required"):
            PerturbationRecord.model_validate(_record(**change))


def test_a_deterministic_record_names_no_model() -> None:
    with pytest.raises(ValueError, match="model_not_allowed"):
        PerturbationRecord.model_validate(_record(confirmation="deterministic"))
    PerturbationRecord.model_validate(
        _record(confirmation="deterministic", writer_model=None, checker_model=None)
    )


def test_a_record_written_before_the_models_were_recorded_still_reads() -> None:
    old = {k: v for k, v in _record(confirmation="deterministic").items() if "model" not in k}
    record = PerturbationRecord.model_validate(old)
    assert (record.writer_model, record.checker_model) == (None, None)


def test_the_sample_reports_counts_per_model(
    corpus: tuple[tuple[GoldItem, ...], dict[str, str]],
) -> None:
    items, texts = corpus
    rules = build_rule_perturbations(items, texts, seed=7).items
    written = []
    for child in rules:
        assert isinstance(child.hidden, PerturbationRecord)
        hidden = child.hidden.model_copy(
            update={
                "confirmation": Confirmation.MODEL_CHECK,
                "writer_model": LITE,
                "checker_model": LITE,
            }
        )
        written.append(child.model_copy(update={"hidden": hidden}))
    sizes = SampleSizes(scifact_per_status=1, sciclaimeval_ml_per_status=1, perturbations=3)
    report = sample_v0(items, written, sizes, seed=11, dev_share=0.3).report()
    models: dict[str, int] = {}
    for counts in report["by_split"].values():  # type: ignore[attr-defined]
        for model, count in counts["model"].items():
            models[model] = models.get(model, 0) + count
    assert set(models) == {"imported", LITE}
    assert models["imported"] == 5


def test_an_event_model_field_must_be_text(tmp_path: Path) -> None:
    from utux.schemas.event import Event

    provider = ScriptedModelProvider([_ok({"disagree": False})], name="gemini")
    CappedCaller(
        EventLog(tmp_path / "events.jsonl"), provider, max_cost_usd=1.0, today=lambda: TODAY
    ).call(_message(), "perturb-check@1")
    document = json.loads((tmp_path / "events.jsonl").read_text().splitlines()[0])
    with pytest.raises(ContractValidationError):
        Event.validate_document({**document, "data": {**document["data"], "writer_model": ""}}, "s")
