"""The per-project cache of model answers (task M3-04, ADR-0025).

Re-running an unchanged step costs nothing: an answer is kept under the
hash of the whole request, and the same request is answered from the cache.
The cache lives in the project, in `.utux/cache/`, out of git, so that a
project's re-run is reproducible without other projects' answers.

- **The key** is the provider, the prompt version and every parameter of
  the request: the model, the messages, the temperature, the output limit
  and the timeout. A parameter added to `ModelRequest` joins the key by
  itself, since the whole request is part of it.
- **What is kept:** only a complete answer, one whose `finish_reason` is
  `stop`. A cut-off or filtered answer, and a failed call, never are.
- **It never holds keys.** Entries are kept by `ContentCache`, which refuses
  a request or an answer holding the value of a secret variable.
- Evaluation runs and `utux model ping` do not use it: their callers have no
  cache.
"""

import json
from pathlib import Path

from pydantic import ValidationError

from utux.errors import CacheError
from utux.interfaces.model_provider import FinishReason, ModelRequest, ModelResponse
from utux.sources.cache import ContentCache
from utux.workspace.layout import MODEL_CACHE_DIRECTORY


def cache_key(request: ModelRequest, prompt_version: str | None, provider: str) -> str:
    """The key of a request: canonical JSON of the provider, prompt version and request."""
    canonical = {
        "provider": provider,
        "prompt_version": prompt_version,
        "request": request.model_dump(mode="json"),
    }
    return json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


class ModelCache:
    """The model answers of one project, in `.utux/cache/`."""

    def __init__(self, project: Path) -> None:
        """Use the cache of `project`; it is created on the first answer kept."""
        self.directory = project / MODEL_CACHE_DIRECTORY
        self._store = ContentCache(self.directory)

    def get(
        self, request: ModelRequest, prompt_version: str | None, provider: str
    ) -> ModelResponse | None:
        """The answer kept for a request, or None.

        An entry whose content no longer matches its hash is removed and is a
        miss.

        Raises:
            CacheError: An entry matches its hash but is not an answer.
        """
        body = self._store.get_response(cache_key(request, prompt_version, provider))
        if body is None:
            return None
        try:
            return ModelResponse.model_validate_json(body)
        except ValidationError as error:
            raise CacheError(
                f"an entry of the model cache in {self.directory} is not a model answer; "
                "clear it with utux cache clear --project"
            ) from error

    def put(
        self,
        request: ModelRequest,
        prompt_version: str | None,
        provider: str,
        response: ModelResponse,
    ) -> bool:
        """Keep a complete answer; return whether it was kept.

        Raises:
            CacheError: The request or the answer holds the value of a secret
                variable; nothing is kept.
        """
        if response.finish_reason is not FinishReason.STOP:
            return False
        body = response.model_dump_json().encode("utf-8")
        self._store.put_response(cache_key(request, prompt_version, provider), body)
        return True

    def clear(self) -> int:
        """Remove every entry, under the cache's lock; return how many were removed.

        Raises:
            CacheError: Another process holds the lock.
        """
        return self._store.clear()
