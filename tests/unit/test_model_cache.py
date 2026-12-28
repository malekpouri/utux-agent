"""M3-04: the per-project model response cache (ADR-0025).

Every provider here is the scripted fake; no test reaches the network. The
secret below is synthetic.
"""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from utux.errors import CacheError, ModelCallRefusedError, ModelTimeoutError
from utux.events.log import EventLog
from utux.interfaces.model_provider import (
    FinishReason,
    Message,
    MessageRole,
    ModelRequest,
    ModelResponse,
)
from utux.providers.scripted import ScriptedFailure, ScriptedModelProvider, ScriptedReply
from utux.schemas.common import Stage
from utux.schemas.event import Event, EventStatus, EventType
from utux.schemas.project_config import Budget, DataPolicy
from utux.workspace.layout import MODEL_CACHE_DIRECTORY
from utux.workspace.model_cache import ModelCache, cache_key
from utux.workspace.model_calls import LoggedModelCaller

FIXED = datetime(2026, 12, 28, 9, 30, 0, tzinfo=UTC)
SYNTHETIC_SECRET = "synthetic-secret-value-0123456789"


def _request(**changes: Any) -> ModelRequest:
    fields: dict[str, Any] = {
        "model": "synthetic/model",
        "messages": (
            Message(role=MessageRole.SYSTEM, content="Synthetic system text."),
            Message(role=MessageRole.USER, content="Synthetic question."),
        ),
        "timeout_seconds": 30.0,
        "temperature": 0.0,
        "max_output_tokens": 16,
    }
    return ModelRequest(**{**fields, **changes})


def _caller(
    project: Path, provider: ScriptedModelProvider, *, total_usd: float = 100.0
) -> tuple[LoggedModelCaller, EventLog]:
    log = EventLog(project / "events.jsonl", clock=lambda: FIXED)
    caller = LoggedModelCaller(
        log,
        provider,
        DataPolicy.EXTERNAL_ALLOWED,
        Budget(total_usd=total_usd),
        cache=ModelCache(project),
    )
    return caller, log


def _call(
    caller: LoggedModelCaller, request: ModelRequest | None = None, *, keep: bool = True
) -> ModelResponse:
    """A call whose answer its caller accepts, as a valid answer is, unless `keep` is false."""
    response = caller.call(
        request or _request(),
        actor="agent:methodologist",
        prompt_version="methodologist@3",
        stage=Stage.METHODOLOGY,
    )
    if keep:
        caller.keep_last()
    return response


def _calls(log: EventLog) -> list[Event]:
    return [e for e in log if e.type is EventType.MODEL_CALL]


# The key


_BASE = ("scripted", "methodologist@3", _request())


def _changed(field: str) -> tuple[str, str, ModelRequest]:
    provider, version, request = _BASE
    if field == "provider":
        return "other-provider", version, request
    if field == "prompt_version":
        return provider, "methodologist@4", request
    changes: dict[str, Any] = {
        "model": {"model": "synthetic/other-model"},
        "messages": {
            "messages": (
                Message(role=MessageRole.SYSTEM, content="Synthetic system text."),
                Message(role=MessageRole.USER, content="Synthetic question, changed."),
            )
        },
        "timeout_seconds": {"timeout_seconds": 60.0},
        "temperature": {"temperature": 0.5},
        "max_output_tokens": {"max_output_tokens": 32},
    }[field]
    return provider, version, _request(**changes)


REQUEST_FIELDS = ("model", "messages", "timeout_seconds", "temperature", "max_output_tokens")


def test_the_key_test_covers_every_parameter_of_a_request() -> None:
    # A parameter added to ModelRequest must be added here, and to the key.
    assert set(ModelRequest.model_fields) == set(REQUEST_FIELDS)


@pytest.mark.parametrize("field", [*REQUEST_FIELDS, "prompt_version", "provider"])
def test_the_key_changes_with_each_part_of_the_request(field: str) -> None:
    provider, version, request = _BASE
    assert cache_key(request, version, provider) != cache_key(*reversed(_changed(field)))


def test_the_key_changes_with_the_role_of_a_message() -> None:
    provider, version, request = _BASE
    swapped = _request(
        messages=(
            Message(role=MessageRole.USER, content="Synthetic system text."),
            Message(role=MessageRole.USER, content="Synthetic question."),
        )
    )
    assert cache_key(request, version, provider) != cache_key(swapped, version, provider)


def test_the_key_of_the_same_request_is_the_same() -> None:
    provider, version, request = _BASE
    assert cache_key(request, version, provider) == cache_key(_request(), version, provider)


def test_the_key_holds_a_null_prompt_version_apart_from_a_text_one() -> None:
    _, _, request = _BASE
    assert cache_key(request, None, "scripted") != cache_key(request, "None", "scripted")


# Hits and misses


def test_an_unchanged_call_is_a_hit_logged_with_zero_cost(tmp_path: Path) -> None:
    provider = ScriptedModelProvider([ScriptedReply(content="Synthetic answer.", cost_usd=0.25)])
    caller, log = _caller(tmp_path, provider)
    first = _call(caller)
    second = _call(caller)
    assert len(provider.requests) == 1
    assert second.content == first.content == "Synthetic answer."
    assert second.cost_usd == 0.0
    miss, hit = _calls(log)
    assert (miss.cost_usd, miss.data.get("cached")) == (0.25, None)
    assert hit.status is EventStatus.OK
    assert hit.cost_usd == 0.0
    assert hit.data["cached"] is True
    assert (hit.tokens_in, hit.tokens_out) == (0, 0)
    assert (hit.input_hash, hit.output_hash) == (miss.input_hash, miss.output_hash)
    assert hit.model == miss.model
    assert hit.prompt_version == "methodologist@3"
    assert caller.last_event == hit


def test_an_answer_its_caller_did_not_accept_is_not_kept(tmp_path: Path) -> None:
    # An answer the role's check rejects is not a successful answer (ADR-0025).
    provider = ScriptedModelProvider([ScriptedReply(content="not json"), ScriptedReply("{}")])
    caller, _ = _caller(tmp_path, provider)
    _call(caller, keep=False)
    assert _call(caller).content == "{}"
    assert len(provider.requests) == 2


def test_keeping_a_hit_changes_nothing(tmp_path: Path) -> None:
    provider = ScriptedModelProvider([ScriptedReply(content="Synthetic answer.")])
    caller, _ = _caller(tmp_path, provider)
    _call(caller)
    _call(caller)
    assert ModelCache(tmp_path).clear() == 2


def test_a_changed_request_asks_the_model(tmp_path: Path) -> None:
    provider = ScriptedModelProvider([ScriptedReply(content="one"), ScriptedReply(content="two")])
    caller, log = _caller(tmp_path, provider)
    _call(caller)
    assert _call(caller, _request(temperature=0.5)).content == "two"
    assert len(provider.requests) == 2
    assert all(e.data.get("cached") is None for e in _calls(log))


def test_a_cut_off_answer_is_not_kept(tmp_path: Path) -> None:
    provider = ScriptedModelProvider(
        [
            ScriptedReply(content="Synthetic cut", finish_reason=FinishReason.LENGTH),
            ScriptedReply(content="Synthetic whole answer."),
        ]
    )
    caller, _ = _caller(tmp_path, provider)
    _call(caller)
    assert _call(caller).content == "Synthetic whole answer."
    assert len(provider.requests) == 2


def test_a_filtered_answer_is_not_kept(tmp_path: Path) -> None:
    provider = ScriptedModelProvider(
        [
            ScriptedReply(content="", finish_reason=FinishReason.CONTENT_FILTER),
            ScriptedReply(content="Synthetic answer."),
        ]
    )
    caller, _ = _caller(tmp_path, provider)
    _call(caller)
    _call(caller)
    assert len(provider.requests) == 2


def test_a_failed_call_is_not_kept(tmp_path: Path) -> None:
    provider = ScriptedModelProvider(
        [ScriptedFailure(ModelTimeoutError("synthetic timeout")), ScriptedReply(content="ok")]
    )
    caller, _ = _caller(tmp_path, provider)
    with pytest.raises(ModelTimeoutError):
        _call(caller)
    assert _call(caller).content == "ok"
    assert len(provider.requests) == 2


def test_a_hit_is_served_when_the_budget_is_spent(tmp_path: Path) -> None:
    # The budget limits spending; a hit spends nothing.
    provider = ScriptedModelProvider([ScriptedReply(content="Synthetic answer.", cost_usd=1.0)])
    caller, log = _caller(tmp_path, provider, total_usd=1.0)
    _call(caller)
    assert _call(caller).content == "Synthetic answer."
    assert _calls(log)[-1].data["cached"] is True


def test_the_data_policy_is_applied_before_the_cache(tmp_path: Path) -> None:
    provider = ScriptedModelProvider([ScriptedReply(content="Synthetic answer.")])
    caller, log = _caller(tmp_path, provider)
    _call(caller)
    strict = LoggedModelCaller(
        log, provider, DataPolicy.LOCAL_ONLY, Budget(total_usd=100.0), cache=ModelCache(tmp_path)
    )
    # A stored answer is not served to a project that may not call this provider.
    with pytest.raises(ModelCallRefusedError):
        _call(strict)
    assert _calls(log)[-1].status is EventStatus.REFUSED
    assert len(provider.requests) == 1


def test_the_cache_is_in_the_project(tmp_path: Path) -> None:
    caller, _ = _caller(tmp_path, ScriptedModelProvider([ScriptedReply(content="x")]))
    _call(caller)
    assert any(p.is_file() for p in (tmp_path / MODEL_CACHE_DIRECTORY).rglob("*"))


def test_a_stored_answer_that_is_not_a_response_is_a_miss(tmp_path: Path) -> None:
    provider = ScriptedModelProvider([ScriptedReply(content="one"), ScriptedReply(content="two")])
    caller, _ = _caller(tmp_path, provider)
    _call(caller)
    for path in (tmp_path / MODEL_CACHE_DIRECTORY / "responses").rglob("*"):
        if path.is_file():
            path.write_bytes(json.dumps({"not": "a response"}).encode())
    # The content no longer matches its hash: removed, and asked again.
    assert _call(caller).content == "two"


# Keys


def test_the_cache_never_holds_keys(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SYNTHETIC_API_KEY", SYNTHETIC_SECRET)
    provider = ScriptedModelProvider([ScriptedReply(content=f"echo {SYNTHETIC_SECRET}")])
    caller, log = _caller(tmp_path, provider)
    with pytest.raises(CacheError) as raised:
        _call(caller)
    assert "SYNTHETIC_API_KEY" in str(raised.value)
    assert SYNTHETIC_SECRET not in str(raised.value)
    stored = [p for p in (tmp_path / MODEL_CACHE_DIRECTORY).rglob("*") if p.is_file()]
    assert all(SYNTHETIC_SECRET.encode() not in p.read_bytes() for p in stored)
    assert not [p for p in stored if "responses" in p.parts]
    # The call itself was made and logged before the answer was refused by the cache.
    (call,) = _calls(log)
    assert call.status is EventStatus.OK


def test_clear_removes_every_entry(tmp_path: Path) -> None:
    provider = ScriptedModelProvider([ScriptedReply(content="one"), ScriptedReply(content="two")])
    caller, _ = _caller(tmp_path, provider)
    _call(caller)
    assert ModelCache(tmp_path).clear() == 2
    assert _call(caller).content == "two"


def test_a_caller_without_a_cache_always_asks(tmp_path: Path) -> None:
    provider = ScriptedModelProvider([ScriptedReply(content="one"), ScriptedReply(content="two")])
    log = EventLog(tmp_path / "events.jsonl", clock=lambda: FIXED)
    caller = LoggedModelCaller(log, provider, DataPolicy.EXTERNAL_ALLOWED, Budget(total_usd=100))
    _call(caller)  # keep_last does nothing without a cache
    assert _call(caller).content == "two"
    assert not (tmp_path / MODEL_CACHE_DIRECTORY).exists()


def test_utux_verify_does_not_use_the_model_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from utux.providers import profiles
    from utux.verification import verify
    from utux.workspace.project import init_project

    config = tmp_path / "synthetic.gitconfig"
    config.write_text(
        "[user]\n\tname = Synthetic Person\n\temail = person@example.org\n", encoding="utf-8"
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    project = init_project(tmp_path / "p", budget_usd=1, data_policy=DataPolicy.LOCAL_ONLY)
    monkeypatch.setattr(profiles, "provider_for_profile", lambda *a, **k: ScriptedModelProvider([]))
    caller, _ = verify.verify_services(project)
    # M3-04: the ledger already skips unchanged claims; the steps do not accept answers.
    assert isinstance(caller, LoggedModelCaller)
    assert caller.cache is None
