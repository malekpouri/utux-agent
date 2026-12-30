"""Logged calls to a literature source (task M2-04).

`LoggedLiteratureSource` wraps a `LiteratureSource`. Every call writes one
`literature_call` event: the source, the operation, the identifier or, for a
search, only the hash of the query, the status with its reason, the
duration, and whether the shared cache answered. A result is kept in the
machine-wide cache (`utux.sources.cache`), so that the same call from any
project is answered without the network; a failure is never kept.

**A resolved record is kept for one day** (UTC), as a work can be retracted at
any time. In an outage an older record still answers, since that a work
exists does not change, but its `not_retracted` becomes `not_known`.
"""

import json
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import TypeVar

from pydantic import BaseModel, TypeAdapter

from utux.errors import (
    LiteratureCallRefusedError,
    LiteratureInvalidResponseError,
    LiteratureNotFoundError,
    LiteratureRateLimitError,
    LiteratureSourceError,
    LiteratureUnavailableError,
)
from utux.events.log import EventLog
from utux.interfaces.literature_source import (
    FetchedSource,
    LiteratureSource,
    RetractionStatus,
    WorkMetadata,
)
from utux.schemas.common import Scalar, Stage
from utux.schemas.event import EventStatus, EventType, NewEvent
from utux.schemas.project_config import DataPolicy
from utux.sources.cache import ContentCache
from utux.workspace.hashing import hash_bytes

SYSTEM_ACTOR = "system:utux"
DATA_POLICY_LOCAL_ONLY = "data_policy_local_only"

STATUS_REASONS: dict[type[LiteratureSourceError], str] = {
    LiteratureUnavailableError: "literature_unavailable",
    LiteratureRateLimitError: "rate_limited",
    LiteratureNotFoundError: "not_found",
    LiteratureInvalidResponseError: "invalid_response",
}
"""The `status_reason` of a failed call, by the error it raised."""

_SEARCH_RESULT = TypeAdapter(tuple[WorkMetadata, ...])
R = TypeVar("R")


def literature_reason(error: LiteratureSourceError) -> str:
    """The `status_reason` of a failed literature call."""
    for kind, reason in STATUS_REASONS.items():
        if isinstance(error, kind):
            return reason
    return "literature_error"


def _now() -> datetime:
    return datetime.now(UTC)


class LoggedLiteratureSource:
    """A literature source whose every call is logged and cached."""

    def __init__(
        self,
        log: EventLog,
        source: LiteratureSource,
        cache: ContentCache | None = None,
        *,
        policy: DataPolicy,
        clock: Callable[[], datetime] = _now,
    ) -> None:
        """Log the calls of `source` to `log`, keeping results in `cache` if given.

        Under `local_only`, a search on an external source is refused (see
        `search`); fetch and resolve by identifier are allowed.
        """
        self._log = log
        self._source = source
        self._cache = cache
        self._policy = policy
        self._clock = clock

    def _request(self, operation: str, asked: str, detail: str = "") -> str:
        """The cache key: what changes the answer, such as a search's limit."""
        return f"literature {self._source.name} {operation} {detail}{asked}"

    def _call(
        self,
        operation: str,
        asked: str,
        run: Callable[[], R],
        encode: Callable[[R], bytes],
        decode: Callable[[bytes], R],
        *,
        run_id: str | None,
        stage: Stage | None,
        detail: str = "",
    ) -> R:
        search = operation == "search"
        data: dict[str, Scalar] = {
            "source": self._source.name,
            "operation": operation,
            "identifier": None if search else asked,
            "query_hash": hash_bytes(asked.encode("utf-8")) if search else None,
            "cache_hit": False,
        }
        request = self._request(operation, asked, detail)
        started = time.monotonic()

        def log(status: EventStatus, reason: str | None) -> None:
            self._log.append(
                NewEvent(
                    actor=SYSTEM_ACTOR,
                    type=EventType.LITERATURE_CALL,
                    status=status,
                    status_reason=reason,
                    run_id=run_id,
                    stage=stage,
                    duration_ms=max(0, round((time.monotonic() - started) * 1000)),
                    data=data,
                )
            )

        if search and self._policy is DataPolicy.LOCAL_ONLY and self._source.is_external:
            # A query can carry project text; it does not leave the machine.
            log(EventStatus.REFUSED, DATA_POLICY_LOCAL_ONLY)
            raise LiteratureCallRefusedError(
                f"the data policy local_only refuses a search on {self._source.name}, an "
                "external source: a query can carry project text. Fetch and resolve by "
                "identifier stay allowed"
            )
        if self._cache is not None:
            kept = self._cache.get_response(request)
            if kept is not None:
                data["cache_hit"] = True
                result = decode(kept)
                log(EventStatus.OK, None)
                return result
        try:
            result = run()
        except LiteratureSourceError as error:
            log(EventStatus.ERROR, literature_reason(error))
            raise
        log(EventStatus.OK, None)
        if self._cache is not None:
            self._cache.put_response(request, encode(result))
        return result

    def search(
        self, query: str, limit: int, *, run_id: str | None = None, stage: Stage | None = None
    ) -> tuple[WorkMetadata, ...]:
        """Search, logged by the hash of the query.

        Raises:
            LiteratureCallRefusedError: The data policy is `local_only` and
                the source is external. No request is made, and a refused
                `literature_call` event records it.
        """
        return self._call(
            "search",
            query,
            lambda: self._source.search(query, limit),
            _SEARCH_RESULT.dump_json,
            _SEARCH_RESULT.validate_json,
            run_id=run_id,
            stage=stage,
            detail=f"limit={limit} ",
        )

    def fetch(
        self, identifier: str, *, run_id: str | None = None, stage: Stage | None = None
    ) -> FetchedSource:
        """Fetch, logged by the identifier."""
        return self._call(
            "fetch",
            identifier,
            lambda: self._source.fetch(identifier),
            _dump,
            FetchedSource.model_validate_json,
            run_id=run_id,
            stage=stage,
        )

    def resolve(
        self, identifier: str, *, run_id: str | None = None, stage: Stage | None = None
    ) -> WorkMetadata:
        """Resolve, logged by the identifier. An answer is kept for the day (UTC)."""
        older = self._request("resolve", identifier)

        def ask() -> WorkMetadata:
            work = self._source.resolve(identifier)
            if self._cache is not None:
                self._cache.put_response(older, _dump(work))
            return work

        def call(run: Callable[[], WorkMetadata], detail: str) -> WorkMetadata:
            return self._call(
                "resolve",
                identifier,
                run,
                _dump,
                WorkMetadata.model_validate_json,
                run_id=run_id,
                stage=stage,
                detail=detail,
            )

        day = self._clock().astimezone(UTC).date().isoformat()
        try:
            return call(ask, f"on={day} ")
        except (LiteratureUnavailableError, LiteratureRateLimitError):
            if self._cache is None or self._cache.get_response(older) is None:
                raise
            work = call(ask, "")
        if work.retraction is RetractionStatus.NOT_RETRACTED:
            return work.model_copy(update={"retraction": RetractionStatus.NOT_KNOWN})
        return work


def _dump(result: BaseModel) -> bytes:
    return json.dumps(result.model_dump(mode="json"), sort_keys=True).encode("utf-8")
