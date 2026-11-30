"""The maintainer's Gemini trial (2026-11-30): 526 calls, all failed, no cost.

The run now stops after five consecutive failed calls; rate limits and
outages are retried with Retry-After or a jittered backoff, at most three
times; calls are paced; `--per-type N` caps attempts at 3N; and each failed
call's event records the HTTP status and the provider's error, with the key
and the prompt scrubbed. No test calls Gemini.
"""

import json
from datetime import date
from pathlib import Path

import pytest
from provider_fakes import SYNTHETIC_KEY, ScriptedTransport, response
from synthetic_gold_corpus import synthetic_corpus

from utux.errors import (
    ContractValidationError,
    ModelRateLimitError,
    ModelTimeoutError,
    ModelUnavailableError,
)
from utux.evalkit.gold import GoldItem
from utux.evalkit.model_perturb import (
    DEFAULT_REQUESTS_PER_MINUTE,
    MAX_CONSECUTIVE_FAILURES,
    MAX_RETRIES,
    RATE_LIMITS_SOURCE,
    CappedCaller,
    build_model_perturbations,
    gemini_provider,
)
from utux.evalkit.perturb import PerturbationType
from utux.events.log import EventLog
from utux.interfaces.model_provider import Message, MessageRole
from utux.providers.scripted import ScriptedFailure, ScriptedModelProvider, ScriptedReply
from utux.schemas.event import Event, EventStatus

TODAY = date(2026, 11, 30)
DIRECTION, CAUSAL, OVERGENERALISATION = (
    PerturbationType.DIRECTION,
    PerturbationType.CAUSAL,
    PerturbationType.OVERGENERALISATION,
)


@pytest.fixture
def corpus(tmp_path: Path) -> tuple[tuple[GoldItem, ...], dict[str, str]]:
    # Four parents, all verified and imported.
    return synthetic_corpus(tmp_path / "data")


def _ok(content: object) -> ScriptedReply:
    return ScriptedReply(content=json.dumps(content), tokens_in=100, tokens_out=20, cost_usd=None)


def _limited() -> ScriptedFailure:
    return ScriptedFailure(ModelRateLimitError("gemini: HTTP 429: synthetic", None))


def _caller(tmp_path: Path, provider: ScriptedModelProvider) -> CappedCaller:
    return CappedCaller(
        EventLog(tmp_path / "events.jsonl"), provider, max_cost_usd=5.0, today=lambda: TODAY
    )


# 1. Five consecutive failed calls stop the run ---------------------------------------


def test_the_run_stops_after_five_consecutive_failed_calls(
    tmp_path: Path, corpus: tuple[tuple[GoldItem, ...], dict[str, str]]
) -> None:
    items, texts = corpus
    provider = ScriptedModelProvider([_limited()] * 20, name="gemini")
    run = build_model_perturbations(
        items, texts, _caller(tmp_path, provider), seed=3, per_type=1, types=(DIRECTION, CAUSAL)
    )
    assert MAX_CONSECUTIVE_FAILURES == 5
    # Three attempts of direction, then two of causal: five failures in a row.
    assert len(provider.requests) == 5
    assert run.stopped_by == "consecutive_failures"
    assert run.stop_message is not None
    assert "5 consecutive failed calls" in run.stop_message
    assert "model_rate_limit" in run.stop_message
    summary = run.summary()
    assert summary["stopped_by"] == "consecutive_failures"
    assert summary["stop_reasons"] == {
        "direction": "attempts_exhausted",
        "causal": "consecutive_failures",
    }


def test_a_successful_call_resets_the_count_of_failures(
    tmp_path: Path, corpus: tuple[tuple[GoldItem, ...], dict[str, str]]
) -> None:
    items, texts = corpus
    script = [_limited()] * 4 + [_ok({"claim": "Alpha causes 81.0."}), _ok({"disagree": False})]
    script += [_limited()] * 3
    provider = ScriptedModelProvider(script, name="gemini")
    run = build_model_perturbations(
        items,
        texts,
        _caller(tmp_path, provider),
        seed=3,
        per_type=1,
        types=(DIRECTION, CAUSAL, OVERGENERALISATION),
    )
    assert len(provider.requests) == 9
    assert run.stopped_by is None
    assert len(run.items) == 1
    assert run.summary()["stop_reasons"] == {
        "direction": "attempts_exhausted",
        "causal": "per_type_reached",
        "overgeneralisation": "attempts_exhausted",
    }


# 4. --per-type N caps attempts at 3N, and the summary says why each type stopped --------


def test_per_type_caps_attempts_at_three_times_n(
    tmp_path: Path, corpus: tuple[tuple[GoldItem, ...], dict[str, str]]
) -> None:
    items, texts = corpus
    provider = ScriptedModelProvider([_ok({"not_applicable": True})] * 10, name="gemini")
    run = build_model_perturbations(
        items, texts, _caller(tmp_path, provider), seed=3, per_type=1, types=(DIRECTION,)
    )
    assert len(provider.requests) == 3
    summary = run.summary()
    assert summary["attempts"] == {"direction": 3}
    assert summary["stop_reasons"] == {"direction": "attempts_exhausted"}


def test_a_type_that_runs_out_of_parents_says_so(
    tmp_path: Path, corpus: tuple[tuple[GoldItem, ...], dict[str, str]]
) -> None:
    items, texts = corpus
    provider = ScriptedModelProvider([_ok({"not_applicable": True})] * 10, name="gemini")
    run = build_model_perturbations(
        items, texts, _caller(tmp_path, provider), seed=3, per_type=2, types=(DIRECTION,)
    )
    # Six attempts are allowed, but there are only four parents.
    assert len(provider.requests) == 4
    assert run.summary()["stop_reasons"] == {"direction": "parents_exhausted"}


def test_a_parent_skipped_before_any_call_is_not_an_attempt(
    tmp_path: Path, corpus: tuple[tuple[GoldItem, ...], dict[str, str]]
) -> None:
    items, texts = corpus
    provider = ScriptedModelProvider([], name="gemini")
    run = build_model_perturbations(
        items,
        texts,
        _caller(tmp_path, provider),
        seed=3,
        per_type=1,
        types=(PerturbationType.HEDGE_REMOVAL,),
        parents=[i.item_id for i in items if i.item_id != "G10000001"],
    )
    # No parent left has a hedge: nothing is sent and no attempt is counted.
    assert len(provider.requests) == 0
    assert run.summary()["attempts"] == {"hedge_removal": 0}
    assert run.summary()["stop_reasons"] == {"hedge_removal": "parents_exhausted"}


def test_the_cap_still_stops_the_run_and_says_so(
    tmp_path: Path, corpus: tuple[tuple[GoldItem, ...], dict[str, str]]
) -> None:
    items, texts = corpus
    provider = ScriptedModelProvider([], name="gemini")
    caller = CappedCaller(
        EventLog(tmp_path / "events.jsonl"), provider, max_cost_usd=0.001, today=lambda: TODAY
    )
    run = build_model_perturbations(items, texts, caller, seed=3, per_type=1, types=(DIRECTION,))
    assert (run.stopped_by, run.stopped_by_cap) == ("cost_cap", True)
    assert run.summary()["stop_reasons"] == {"direction": "cost_cap"}


# 2. Retries: Retry-After when given, else a jittered exponential backoff ---------------


class _Clock:
    """A fake monotonic clock that advances only when the code sleeps."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def _limited_body() -> dict[str, object]:
    return {"error": {"code": 429, "message": "synthetic quota", "status": "RESOURCE_EXHAUSTED"}}


def _gemini(transport: ScriptedTransport, clock: _Clock, jitter: float = 0.5) -> object:
    return gemini_provider(
        transport=transport, sleep=clock.sleep, clock=clock, jitter=lambda: jitter
    )


def _ask(tmp_path: Path, provider: object, clock: _Clock, **options: object) -> CappedCaller:
    return CappedCaller(
        EventLog(tmp_path / "events.jsonl"),
        provider,  # type: ignore[arg-type]
        max_cost_usd=1.0,
        today=lambda: TODAY,
        clock=clock,
        sleep=clock.sleep,
        **options,  # type: ignore[arg-type]
    )


SYNTHETIC_PROMPT = "Synthetic prompt: rewrite the claim that Alpha reaches 81.0 on SynthImg."


def _message() -> tuple[Message, ...]:
    return (Message(role=MessageRole.USER, content=SYNTHETIC_PROMPT),)


def test_a_rate_limit_honours_retry_after(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", SYNTHETIC_KEY)
    clock = _Clock()
    transport = ScriptedTransport(
        [
            response(429, _limited_body(), {"Retry-After": "7"}),
            response(200, "gemini_completion.json"),
        ]
    )
    caller = _ask(tmp_path, _gemini(transport, clock), clock)
    caller.call(_message(), "perturb-check@1")
    assert clock.sleeps == [7.0]


def test_an_outage_honours_retry_after(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", SYNTHETIC_KEY)
    clock = _Clock()
    transport = ScriptedTransport(
        [
            response(503, {"error": {"code": 503, "message": "x"}}, {"Retry-After": "3"}),
            response(200, "gemini_completion.json"),
        ]
    )
    caller = _ask(tmp_path, _gemini(transport, clock), clock)
    caller.call(_message(), "perturb-check@1")
    assert clock.sleeps == [3.0]


def test_without_retry_after_the_backoff_doubles_with_jitter_three_retries_at_most(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", SYNTHETIC_KEY)
    clock = _Clock()
    transport = ScriptedTransport(response(429, _limited_body()))
    caller = _ask(tmp_path, _gemini(transport, clock, jitter=0.5), clock)
    with pytest.raises(ModelRateLimitError):
        caller.call(_message(), "perturb-check@1")
    assert MAX_RETRIES == 3
    # One call and three retries; base waits 5, 10 and 20 seconds, each scaled
    # by 0.5 + 0.5 * jitter, here 0.75.
    assert len(transport.calls) == 4
    assert clock.sleeps == pytest.approx([3.75, 7.5, 15.0])


def test_the_jitter_spreads_the_waits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", SYNTHETIC_KEY)
    waits = []
    for jitter in (0.0, 1.0):
        clock = _Clock()
        transport = ScriptedTransport(
            [
                response(503, {"error": {"code": 503, "message": "x"}}),
                response(200, "gemini_completion.json"),
            ]
        )
        _ask(tmp_path, _gemini(transport, clock, jitter=jitter), clock).call(
            _message(), "perturb-check@1"
        )
        waits += clock.sleeps
    assert waits == pytest.approx([2.5, 5.0])


def test_a_timeout_is_not_retried(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", SYNTHETIC_KEY)
    clock = _Clock()
    transport = ScriptedTransport(TimeoutError())
    with pytest.raises(ModelTimeoutError):
        _ask(tmp_path, _gemini(transport, clock), clock).call(_message(), "perturb-check@1")
    assert len(transport.calls) == 1


def test_calls_are_paced_by_requests_per_minute(tmp_path: Path) -> None:
    clock = _Clock()
    provider = ScriptedModelProvider([_ok({"disagree": False})] * 3, name="gemini")
    caller = _ask(tmp_path, provider, clock, requests_per_minute=20.0)
    for _ in range(3):
        caller.call(_message(), "perturb-check@1")
    # Three seconds apart at 20 a minute; the first call does not wait.
    assert clock.sleeps == pytest.approx([3.0, 3.0])


def test_the_default_pace_is_the_documented_one() -> None:
    # The rate limits page (read 2026-11-30) gives no figure for
    # gemini-3.8-flash; the lowest paid-tier figure it gives is Tier 1's 8
    # requests per minute, the default.
    assert (DEFAULT_REQUESTS_PER_MINUTE, RATE_LIMITS_SOURCE) == (
        8.0,
        "https://aistudio.google.com/docs/rate-limits",
    )


def test_the_pace_must_be_positive(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="requests per minute"):
        _ask(tmp_path, ScriptedModelProvider([], name="gemini"), _Clock(), requests_per_minute=0.0)


# 3. A failed call's event: HTTP status and the provider's error, scrubbed -------------


def test_a_failed_call_records_the_status_and_the_providers_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", SYNTHETIC_KEY)
    clock = _Clock()
    transport = ScriptedTransport(response(429, _limited_body()))
    caller = _ask(tmp_path, _gemini(transport, clock), clock)
    with pytest.raises(ModelRateLimitError):
        caller.call(_message(), "perturb-check@1")
    (event,) = list(EventLog(tmp_path / "events.jsonl"))
    assert (event.status, event.status_reason) == (EventStatus.ERROR, "model_rate_limit")
    assert event.data["http_status"] == 429
    assert event.data["provider_error_code"] == "RESOURCE_EXHAUSTED"
    assert event.data["provider_error_message"] == "synthetic quota"


def test_an_error_given_as_a_list_is_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", SYNTHETIC_KEY)
    clock = _Clock()
    body = json.dumps([_limited_body()]).encode()
    transport = ScriptedTransport(response(429, body))
    caller = _ask(tmp_path, _gemini(transport, clock), clock)
    with pytest.raises(ModelRateLimitError):
        caller.call(_message(), "perturb-check@1")
    (event,) = list(EventLog(tmp_path / "events.jsonl"))
    assert event.data["provider_error_code"] == "RESOURCE_EXHAUSTED"
    assert event.data["provider_error_message"] == "synthetic quota"


def test_the_key_and_the_prompt_never_reach_the_event(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", SYNTHETIC_KEY)
    clock = _Clock()
    echo = f"key {SYNTHETIC_KEY} refused for the request: {SYNTHETIC_PROMPT}"
    transport = ScriptedTransport(
        response(503, {"error": {"code": 503, "message": echo, "status": SYNTHETIC_KEY}})
    )
    caller = _ask(tmp_path, _gemini(transport, clock), clock)
    with pytest.raises(ModelUnavailableError) as caught:
        caller.call(_message(), "perturb-check@1")
    log = (tmp_path / "events.jsonl").read_text(encoding="utf-8")
    assert SYNTHETIC_KEY not in log
    assert "Alpha reaches 81.0" not in log
    assert SYNTHETIC_KEY not in str(caught.value)
    (event,) = list(EventLog(tmp_path / "events.jsonl"))
    assert event.data["http_status"] == 503
    assert event.data["provider_error_message"] is not None


def test_a_successful_call_writes_no_error_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", SYNTHETIC_KEY)
    clock = _Clock()
    transport = ScriptedTransport(response(200, "gemini_completion.json"))
    _ask(tmp_path, _gemini(transport, clock), clock).call(_message(), "perturb-check@1")
    (event,) = list(EventLog(tmp_path / "events.jsonl"))
    assert "http_status" not in event.data


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("http_status", "429"),
        ("http_status", True),
        ("provider_error_code", ""),
        ("provider_error_message", 5),
    ],
)
def test_the_error_fields_are_checked(tmp_path: Path, key: str, value: object) -> None:
    clock = _Clock()
    provider = ScriptedModelProvider([_limited()], name="gemini")
    with pytest.raises(ModelRateLimitError):
        _ask(tmp_path, provider, clock).call(_message(), "perturb-check@1")
    document = json.loads((tmp_path / "events.jsonl").read_text().splitlines()[0])
    for valid in (None, 429 if key == "http_status" else "TEXT"):
        Event.validate_document({**document, "data": {**document["data"], key: valid}}, "s")
    with pytest.raises(ContractValidationError):
        Event.validate_document({**document, "data": {**document["data"], key: value}}, "s")
