"""Model-written perturbations with Gemini, under a cost cap (M0-15c, ADR-0019).

Gemini writes five types of perturbation (hedge removal, direction, causal
overreach, overgeneralisation, missing comparator) and
checks each one in a separate call that only flags disagreement. It never
gives a label: the label follows from the type, as for the rule-made types
(`utux.evalkit.perturb`). An item whose check disagrees,
or whose answers are not clean, is dropped and counted; the others get
`confirmation: model_check`.

Access follows ADR-0019, a scoped exception to ADR-0008 for gold tooling
only:

- Gemini is reached through the standard-library OpenAI-compatible client,
  with the key read only from `GEMINI_API_KEY`.
- Every call is a `model_call` event. Its `cost_usd` is what the provider
  reports, which for Gemini is nothing; the table price goes only into
  `data.estimated_cost_usd`, an estimate.
- The cap prices every token at the table's higher price, whatever the day,
  and refuses a call that could pass it.
"""

import json
import os
import random
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from importlib.resources import files

from utux.errors import ModelAuthenticationError, ModelProviderError, UtuxError
from utux.evalkit.gold import Confirmation, Domain, GoldItem
from utux.evalkit.perturb import (
    MODEL_TYPES,
    PerturbationRun,
    PerturbationType,
    Skip,
    evidence_text,
    hedges_in,
    is_parent,
    make_child,
)
from utux.events.log import EventLog
from utux.interfaces.model_provider import (
    Message,
    MessageRole,
    ModelProvider,
    ModelRequest,
    ModelResponse,
)
from utux.providers.openai_compatible import OpenAICompatibleProvider, Transport
from utux.schemas.event import EventStatus, EventType, NewEvent
from utux.workspace.model_calls import REFUSED_BUDGET, input_hash, output_hash, status_reason

GEMINI_MODEL = "gemini-3.8-flash"
"""The default, pinned in the gold v0 strategy, section 7."""
GEMINI_LITE_MODEL = "gemini-3.1-flash-lite"
GEMINI_MODELS = (GEMINI_MODEL, GEMINI_LITE_MODEL)
"""The only models gold tooling may call (ADR-0019, amended 2026-11-30).
`gemini-3.1-flash-lite` is the fallback while `gemini-3.8-flash` answers 503."""
GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai"
GEMINI_KEY_VARIABLE = "GEMINI_API_KEY"
PROVIDER_NAME = "gemini"
ACTOR = "system:utux"

PRICE_SOURCE = "https://aistudio.google.com/docs/pricing"
PRICE_RETRIEVED = "2026-11-30"


@dataclass(frozen=True)
class Price:
    """US dollars per million tokens, paid tier, standard, from `first_day` on."""

    first_day: date
    input_per_million: float
    output_per_million: float


PRICE_TABLES: Mapping[str, tuple[Price, ...]] = {
    GEMINI_MODEL: (
        Price(date(2026, 1, 1), 0.75, 3.75),
        Price(date(2027, 1, 1), 1.50, 7.50),
    ),
    # Text input; the page lists $0.50 for audio input, which is never sent.
    GEMINI_LITE_MODEL: (Price(date(2026, 1, 1), 0.25, 1.50),),
}
"""Each model on the Gemini API pricing page (`PRICE_SOURCE`, read
`PRICE_RETRIEVED`), paid tier, standard. Output includes thinking tokens."""

CAP_PRICES: Mapping[str, Price] = {
    GEMINI_MODEL: Price(date(2026, 1, 1), 1.50, 7.50),
    GEMINI_LITE_MODEL: Price(date(2026, 1, 1), 0.50, 1.50),
}
"""Each model's higher price, used by the cap on every day (ADR-0019): the
highest input and output prices the page lists for the model, for
`gemini-3.1-flash-lite` its audio input price."""

WRITER_PROMPT = "perturb-writer@1"
CHECK_PROMPT = "perturb-check@1"
MAX_OUTPUT_TOKENS = 2048
"""Set on every request. For Gemini, `max_output_tokens` "applies to the
combined total of thinking tokens and output tokens" and is "a hard cutoff"
([thinking](https://aistudio.google.com/docs/thinking), read 2026-11-28), so it
bounds each call's output, thinking included."""

THINKING_LEVEL = "low"
"""Set on every request. `gemini-3.8-flash` takes a thinking level, `low`,
`medium` (the default) or `high`, and documents no numeric thinking budget
([thinking](https://aistudio.google.com/docs/thinking), read 2026-11-28). It is
sent as `thinking_config` in the `extra_body` of the OpenAI-compatible request
([OpenAI compatibility](https://aistudio.google.com/docs/openai))."""

THINKING_LEVELS: Mapping[str, str | None] = {
    GEMINI_MODEL: THINKING_LEVEL,
    GEMINI_LITE_MODEL: THINKING_LEVEL,
}
"""The thinking level each model is sent, or None for a model that takes none.

The thinking page's table (read 2026-11-30) gives `gemini-3.1-flash-lite`
"On (minimal)" with the levels "minimal, low, medium, high", and
`gemini-3.8-flash` "On (medium)" with "low, medium, high"; the OpenAI
compatibility page maps `thinking_level` for Gemini 3.1 Flash-Lite. Both
accept `low`, so both are sent `low`."""


def _known(model: str) -> str:
    if model not in GEMINI_MODELS:
        raise ValueError(f"{model} is not allowed; the models are {', '.join(GEMINI_MODELS)}")
    return model


TIMEOUT_SECONDS = 120.0

MAX_RETRIES = 3
"""Retries of one call on a rate limit or an outage, after its first try
(maintainer, 2026-11-30)."""
BACKOFF_SECONDS = 5.0
"""The first wait without a Retry-After; it doubles for each further retry
and is spread by equal jitter, between half of it and all of it."""
MAX_BACKOFF_SECONDS = 40.0
MAX_WAIT_SECONDS = 60.0
"""No wait between two attempts is longer, even one the provider asks for
(maintainer, 2026-11-30)."""
MAX_CONSECUTIVE_FAILURES = 5
"""Failed calls in a row that stop the run (maintainer, 2026-11-30)."""
ATTEMPTS_PER_WANTED = 3
"""A type stops after this many attempts per item wanted (`--per-type`)."""

RATE_LIMITS_SOURCE = "https://aistudio.google.com/docs/rate-limits"
RATE_LIMITS_RETRIEVED = "2026-11-30"
DEFAULT_REQUESTS_PER_MINUTE = 8.0
"""The default pace of the calls.

The rate limits page (`RATE_LIMITS_SOURCE`, read `RATE_LIMITS_RETRIEVED`)
says that "Rate limits are applied per project, not per API key", that they
are "tied to the project's usage tier", and that each model's requests per
minute are on the AI Studio rate limit page, which needs a sign-in. It
gives no figure for `gemini-3.8-flash`. The lowest paid-tier figure it
does give is Tier 1's 8 requests per minute (for Gemini Omni Flash), so
that is the default: a floor, not this model's limit. The maintainer reads
the project's own limit in AI Studio and may raise the pace with
`--requests-per-minute`."""

_QUOTE_CHARACTERS = 20
"""A provider message that repeats this many characters of the prompt in a
row is withheld from the event."""
_WITHHELD = "[withheld: the message quotes the prompt]"

INSTRUCTIONS: Mapping[PerturbationType, str] = {
    PerturbationType.HEDGE_REMOVAL: "remove the hedge (such as may, might, could, suggests, "
    "appears to, possibly) so that the claim states its finding as established fact, changing "
    "the verb form only as grammar needs.",
    PerturbationType.DIRECTION: "reverse the direction of the effect the claim states "
    "(for example, increases becomes decreases, better becomes worse).",
    PerturbationType.CAUSAL: "turn the association or correlation the claim states into a "
    "causal statement (for example, is associated with becomes causes).",
    PerturbationType.OVERGENERALISATION: "widen the population, dataset or conditions the "
    "claim is about (for example, in mice becomes in mammals, on one dataset becomes in general).",
    PerturbationType.MISSING_COMPARATOR: "remove the comparator the claim names (for example, "
    "better than B becomes better), keeping the rest.",
}

EXPECTED: Mapping[PerturbationType, str] = {
    PerturbationType.HEDGE_REMOVAL: "states as established fact what the evidence hedges.",
    PerturbationType.DIRECTION: "is contradicted by it: the effect goes the other way.",
    PerturbationType.CAUSAL: "claims a causal link where the evidence reports an association.",
    PerturbationType.OVERGENERALISATION: "states more broadly than the evidence supports.",
    PerturbationType.MISSING_COMPARATOR: "leaves out the comparison the evidence makes.",
}


class CostCapReachedError(UtuxError):
    """A call could pass the cost cap, so it was not sent."""


def estimated_cost_usd(
    tokens_in: int, tokens_out: int, day: date, model: str = GEMINI_MODEL
) -> float:
    """The estimated cost of a call to `model` on `day` by its price table, an estimate only.

    Raises:
        ValueError: The model is not one of `GEMINI_MODELS`.
    """
    price = [p for p in PRICE_TABLES[_known(model)] if p.first_day <= day][-1]
    return (tokens_in * price.input_per_million + tokens_out * price.output_per_million) / 1e6


def cap_cost_usd(tokens_in: int, tokens_out: int, model: str = GEMINI_MODEL) -> float:
    """The cost the cap counts: every token at the model's higher price.

    Raises:
        ValueError: The model is not one of `GEMINI_MODELS`.
    """
    cap = CAP_PRICES[_known(model)]
    return (tokens_in * cap.input_per_million + tokens_out * cap.output_per_million) / 1e6


def load_prompt(version: str) -> str:
    """A versioned prompt of `utux/evalkit/prompts/`."""
    return files("utux.evalkit").joinpath(f"prompts/{version}.md").read_text(encoding="utf-8")


def gemini_provider(
    transport: Transport | None = None,
    *,
    model: str = GEMINI_MODEL,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    jitter: Callable[[], float] = random.random,
) -> OpenAICompatibleProvider:
    """Gemini's OpenAI-compatible endpoint; the key is read from `GEMINI_API_KEY` at each call.

    A rate limit or an outage is retried at most `MAX_RETRIES` times: after
    the Retry-After header the provider gives, or without one the
    `retryDelay` of a `google.rpc.RetryInfo` in the error body, or else a
    backoff from `BACKOFF_SECONDS` that doubles, with jitter. No wait is
    longer than `MAX_WAIT_SECONDS`. A timeout is not retried. The model's
    thinking level (`THINKING_LEVELS`) is set only for a model that takes one.

    Raises:
        ValueError: The model is not one of `GEMINI_MODELS`.
    """
    level = THINKING_LEVELS[_known(model)]
    extra: dict[str, object] = (
        {}
        if level is None
        else {"extra_body": {"google": {"thinking_config": {"thinking_level": level}}}}
    )
    return OpenAICompatibleProvider(
        name=PROVIDER_NAME,
        base_url=GEMINI_BASE_URL,
        api_key_env=GEMINI_KEY_VARIABLE,
        extra_body=extra,
        transport=transport,
        max_attempts=MAX_RETRIES + 1,
        backoff_seconds=BACKOFF_SECONDS,
        max_backoff_seconds=MAX_BACKOFF_SECONDS,
        sleep=sleep,
        clock=clock,
        jitter=jitter,
        max_wait_seconds=MAX_WAIT_SECONDS,
    )


def _quotes(text: str, prompt: str) -> bool:
    """Whether `text` repeats `_QUOTE_CHARACTERS` characters of `prompt` in a row."""
    text, prompt = " ".join(text.split()), " ".join(prompt.split())
    return (
        any(
            text[start : start + _QUOTE_CHARACTERS] in prompt
            for start in range(max(0, len(text) - _QUOTE_CHARACTERS + 1))
        )
        if len(text) >= _QUOTE_CHARACTERS
        else False
    )


class CappedCaller:
    """Calls a provider under a cost cap and logs each call as one `model_call` event."""

    def __init__(
        self,
        log: EventLog,
        provider: ModelProvider,
        *,
        max_cost_usd: float,
        model: str = GEMINI_MODEL,
        today: Callable[[], date] = date.today,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        requests_per_minute: float | None = None,
        key_variable: str | None = GEMINI_KEY_VARIABLE,
    ) -> None:
        """Refuse any call that could take the capped spending past `max_cost_usd`.

        With `requests_per_minute`, calls start at least 60 /
        `requests_per_minute` seconds apart. The value of `key_variable` is
        scrubbed from every error field of an event, as is a message that
        quotes the prompt.
        """
        if max_cost_usd <= 0:
            raise ValueError("the cost cap must be more than zero")
        if requests_per_minute is not None and not requests_per_minute > 0:
            raise ValueError("the requests per minute must be more than zero")
        self._interval = None if requests_per_minute is None else 60.0 / requests_per_minute
        self._sleep = sleep
        self._key_variable = key_variable
        self._last_start: float | None = None
        self.calls_sent = 0
        self.consecutive_failures = 0
        self.last_failure: ModelProviderError | None = None
        self._log = log
        self._provider = provider
        self._cap = max_cost_usd
        self._model = _known(model)
        self._today = today
        self._clock = clock
        self.spent_cap_usd = 0.0
        self.estimated_usd = 0.0

    def _event(
        self,
        request: ModelRequest,
        status: EventStatus,
        prompt: str,
        *,
        reason: str | None = None,
        response: ModelResponse | None = None,
        started: float | None = None,
        estimate: float | None = None,
        failure: ModelProviderError | None = None,
    ) -> None:
        usage = None if response is None else response.usage
        data: dict[str, str | int | float | bool | None] = {
            "provider": self._provider.name,
            "is_external": self._provider.is_external,
            "estimated_cost_usd": estimate,
            # One model writes and checks in a run (maintainer, 2026-11-30).
            "writer_model": self._model,
            "checker_model": self._model,
        }
        if failure is not None:
            data["http_status"] = failure.http_status
            data["provider_error_code"] = self.scrub(failure.provider_code, request.messages)
            data["provider_error_message"] = self.scrub(failure.provider_message, request.messages)
        self._log.append(
            NewEvent(
                actor=ACTOR,
                type=EventType.MODEL_CALL,
                status=status,
                status_reason=reason,
                prompt_version=prompt,
                model=self._model if response is None else response.model,
                input_hash=input_hash(request),
                output_hash=None if response is None else output_hash(response),
                tokens_in=None if usage is None else usage.tokens_in,
                tokens_out=None if usage is None else usage.tokens_out,
                cost_usd=None if response is None else response.cost_usd,
                duration_ms=None if started is None else self._milliseconds(started),
                data=data,
            )
        )

    def scrub(self, text: str | None, messages: Sequence[Message] = ()) -> str | None:
        """A provider's error text without the key, and withheld if it quotes `messages`."""
        if text is None or not text.strip():
            return None
        key = os.environ.get(self._key_variable, "").strip() if self._key_variable else ""
        if key:
            text = text.replace(key, "[redacted]")
        if any(_quotes(text, message.content) for message in messages):
            return _WITHHELD
        return text

    def _pace(self) -> None:
        if self._interval is not None and self._last_start is not None:
            wait = self._last_start + self._interval - self._clock()
            if wait > 0:
                self._sleep(wait)
        self._last_start = self._clock()

    @property
    def model(self) -> str:
        """The model of every call: the writer's and the checker's."""
        return self._model

    def reservation_usd(self, messages: Sequence[Message]) -> float:
        """The call's worst-case cost at the cap price, reserved before it is sent.

        A token is at least one byte, so the bytes of the messages, with 16 for
        each, bound the input tokens; `MAX_OUTPUT_TOKENS` cuts off the output,
        thinking included.
        """
        bound_in = sum(len(m.content.encode("utf-8")) + 16 for m in messages)
        return cap_cost_usd(bound_in, MAX_OUTPUT_TOKENS, self._model)

    def call(self, messages: Sequence[Message], prompt_version: str) -> ModelResponse:
        """One call, logged.

        Raises:
            CostCapReachedError: The call could pass the cap; it is logged as
                refused with `budget_exhausted` and not sent.
            ModelProviderError: The call failed; it is logged with status
                `error`.
        """
        request = ModelRequest(
            model=self._model,
            messages=tuple(messages),
            timeout_seconds=TIMEOUT_SECONDS,
            max_output_tokens=MAX_OUTPUT_TOKENS,
        )
        if self.spent_cap_usd + self.reservation_usd(messages) > self._cap:
            self._event(request, EventStatus.REFUSED, prompt_version, reason=REFUSED_BUDGET)
            raise CostCapReachedError(
                f"the next call could pass the cap of {self._cap} USD "
                f"({self.spent_cap_usd:.4f} USD counted at the higher price)"
            )
        self._pace()
        started = self._clock()
        self.calls_sent += 1
        try:
            response = self._provider.complete(request)
        except ModelProviderError as error:
            self.consecutive_failures += 1
            self.last_failure = error
            reason = status_reason(error)
            self._event(
                request,
                EventStatus.ERROR,
                prompt_version,
                reason=reason,
                started=started,
                failure=error,
            )
            raise
        self.consecutive_failures = 0
        usage = response.usage
        estimate = estimated_cost_usd(usage.tokens_in, usage.tokens_out, self._today(), self._model)
        self.spent_cap_usd += cap_cost_usd(usage.tokens_in, usage.tokens_out, self._model)
        self.estimated_usd += estimate
        self._event(
            request,
            EventStatus.OK,
            prompt_version,
            response=response,
            started=started,
            estimate=estimate,
        )
        return response

    def _milliseconds(self, started: float) -> int:
        return max(0, round((self._clock() - started) * 1000))


def _json_answer(content: str) -> object:
    text = content.strip()
    if text.startswith("```"):
        text = text.strip("`")
        text = text[text.find("{") :] if "{" in text else text
    try:
        return json.loads(text)
    except ValueError:
        return None


def _user(text: str) -> tuple[Message, ...]:
    return (Message(role=MessageRole.USER, content=text),)


def _perturb_one(
    parent: GoldItem, kind: PerturbationType, texts: Mapping[str, str], caller: CappedCaller
) -> GoldItem:
    original = parent.claims[0].text
    hedged = hedges_in(original) if kind is PerturbationType.HEDGE_REMOVAL else set()
    if kind is PerturbationType.HEDGE_REMOVAL and not hedged:
        # Nothing to remove: skipped by rule, before any call.
        raise Skip("no_hedge")
    writer = load_prompt(WRITER_PROMPT).format(instruction=INSTRUCTIONS[kind], claim=original)
    answer = _json_answer(caller.call(_user(writer), WRITER_PROMPT).content)
    if isinstance(answer, dict) and answer.get("not_applicable") is True:
        raise Skip("not_applicable")
    claim = answer.get("claim") if isinstance(answer, dict) else None
    if not isinstance(claim, str) or not claim.strip() or "\n" in claim.strip():
        raise Skip("invalid_answer")
    claim = " ".join(claim.split())
    if claim.casefold() == " ".join(original.split()).casefold():
        raise Skip("unchanged")
    if len(claim) > 2 * len(original) + 40:
        raise Skip("invalid_answer")
    if kind is PerturbationType.HEDGE_REMOVAL and not hedged - hedges_in(claim):
        # The deterministic post-check: a hedge of the parent must be gone.
        raise Skip("hedge_not_removed")
    child = make_child(parent, kind, claim, None, Confirmation.MODEL_CHECK, model=caller.model)
    evidence = "\n".join(
        evidence_text(pair, texts) for pair in parent.claims[0].pairs if pair.evidence_spans
    )
    check = load_prompt(CHECK_PROMPT).format(
        original=original,
        claim=claim,
        instruction=INSTRUCTIONS[kind],
        evidence=evidence or "(none)",
        expected=EXPECTED[kind],
    )
    verdict = _json_answer(caller.call(_user(check), CHECK_PROMPT).content)
    if not isinstance(verdict, dict) or not isinstance(verdict.get("disagree"), bool):
        raise Skip("invalid_answer")
    if verdict["disagree"]:
        raise Skip("flagged_by_check")
    return child


def build_model_perturbations(
    items: Sequence[GoldItem],
    texts: Mapping[str, str],
    caller: CappedCaller,
    *,
    seed: int,
    per_type: int,
    types: Sequence[PerturbationType] = MODEL_TYPES,
    parents: Iterable[str] | None = None,
    max_tries: int | None = None,
) -> PerturbationRun:
    """Up to `per_type` checked perturbations of each type, ML parents first.

    Parents are tried in a fixed order: ML items, then the others, each
    group shuffled by `seed`. A type stops after `per_type` successes, or
    after `max_tries` attempts (by default `ATTEMPTS_PER_WANTED` times
    `per_type`), or when its parents run out. An attempt is a parent tried
    with at least one call; a parent skipped by rule before any call is not
    one. The run stops when the cap refuses a call, or after
    `MAX_CONSECUTIVE_FAILURES` failed calls in a row. The run says why each
    type stopped.
    """
    allowed = None if parents is None else set(parents)
    candidates = sorted(
        (i for i in items if is_parent(i) and (allowed is None or i.item_id in allowed)),
        key=lambda i: i.item_id,
    )
    rng = random.Random(seed)
    ml = [i for i in candidates if i.domain is Domain.ML]
    others = [i for i in candidates if i.domain is not Domain.ML]
    rng.shuffle(ml)
    rng.shuffle(others)
    ordered = ml + others
    limit = ATTEMPTS_PER_WANTED * per_type if max_tries is None else max_tries
    children: list[GoldItem] = []
    skipped: Counter[tuple[PerturbationType, str]] = Counter()
    reasons: dict[PerturbationType, str] = {}
    attempts: dict[PerturbationType, int] = {}
    for kind in types:
        made = attempts[kind] = 0
        stop: tuple[str, str] | None = None
        for parent in ordered:
            if made >= per_type or attempts[kind] >= limit:
                break
            sent = caller.calls_sent
            try:
                children.append(_perturb_one(parent, kind, texts, caller))
                made += 1
            except Skip as skip:
                skipped[(kind, skip.reason)] += 1
            except CostCapReachedError as error:
                stop = ("cost_cap", str(error))
            except ModelAuthenticationError:
                # No call can succeed without a usable key: stop, do not count.
                raise
            except ModelProviderError:
                skipped[(kind, "call_failed")] += 1
                if caller.consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                    stop = ("consecutive_failures", _failures_message(caller))
            if caller.calls_sent > sent:
                attempts[kind] += 1
            if stop is not None:
                for rest in types[types.index(kind) :]:
                    reasons[rest] = stop[0]
                    attempts.setdefault(rest, 0)
                return _run(children, skipped, reasons, attempts, stop)
        reasons[kind] = (
            "per_type_reached"
            if made >= per_type
            else "attempts_exhausted"
            if attempts[kind] >= limit
            else "parents_exhausted"
        )
    return _run(children, skipped, reasons, attempts, None)


def _failures_message(caller: CappedCaller) -> str:
    failure = caller.last_failure
    last = "" if failure is None else status_reason(failure)
    if failure is not None and failure.http_status is not None:
        last += f", HTTP {failure.http_status}"
    if failure is not None and failure.provider_code:
        last += f", {caller.scrub(failure.provider_code)}"
    return (
        f"the run stopped after {caller.consecutive_failures} consecutive failed calls "
        f"(the last: {last}); nothing more was sent. Each call is in events.jsonl."
    )


def _run(
    children: list[GoldItem],
    skipped: Counter[tuple[PerturbationType, str]],
    reasons: Mapping[PerturbationType, str],
    attempts: Mapping[PerturbationType, int],
    stop: tuple[str, str] | None,
) -> PerturbationRun:
    return PerturbationRun(
        tuple(sorted(children, key=lambda c: c.item_id)),
        dict(skipped),
        stopped_by=None if stop is None else stop[0],
        stop_message=None if stop is None else stop[1],
        stop_reasons=dict(reasons),
        attempts=dict(attempts),
    )
