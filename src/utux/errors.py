"""Typed exceptions raised by utux.

Every error raised deliberately by this package derives from `UtuxError`, so
callers can catch the package's failures without catching unrelated ones.
"""

from dataclasses import dataclass
from pathlib import Path

DOCUMENT_FIELD = "<document>"
"""Field name used for a problem that concerns a whole file, not one field."""


class UtuxError(Exception):
    """Base class for all errors raised by utux."""


class HashingError(UtuxError):
    """A file or directory could not be hashed."""


@dataclass(frozen=True)
class Problem:
    """One reason why a contract file is not valid.

    Attributes:
        field: Dotted path of the field, for example `budget.total_usd`, or
            `DOCUMENT_FIELD` when the problem concerns the whole file.
        reason: One-line explanation for a person.
        code: Stable identifier of the kind of problem, for programs and tests.
    """

    field: str
    reason: str
    code: str


class ContractValidationError(UtuxError):
    """A contract file does not match its schema.

    The message has one line per problem, in the form `file: field: reason`,
    and lists every problem that was found, not only the first.

    Attributes:
        source: The file, as the caller named it.
        problems: Every problem found, in the order the validator reported them.
    """

    def __init__(self, source: str, problems: tuple[Problem, ...]) -> None:
        self.source = source
        self.problems = problems
        super().__init__(
            "\n".join(f"{source}: {problem.field}: {problem.reason}" for problem in problems)
        )


class ModelProviderError(UtuxError):
    """A call to a model provider failed.

    The message never contains an API key or the content of a message.

    Attributes:
        http_status: The HTTP status of the provider's answer, or None when
            there was none.
        provider_code: The provider's own error code, such as
            `RESOURCE_EXHAUSTED`, or None.
        provider_message: The provider's error message, without the key, or
            None.
        retry_after_seconds: How long the provider asked the caller to wait,
            or None when it did not say.
    """

    def __init__(
        self,
        message: str,
        *,
        http_status: int | None = None,
        provider_code: str | None = None,
        provider_message: str | None = None,
        retry_after_seconds: float | None = None,
    ) -> None:
        super().__init__(message)
        self.http_status = http_status
        self.provider_code = provider_code
        self.provider_message = provider_message
        self.retry_after_seconds = retry_after_seconds


class ModelAuthenticationError(ModelProviderError):
    """The provider has no valid credentials, or they were refused."""


class ModelRateLimitError(ModelProviderError):
    """The provider refused the call because of a rate limit."""

    def __init__(
        self,
        message: str,
        retry_after_seconds: float | None = None,
        *,
        http_status: int | None = None,
        provider_code: str | None = None,
        provider_message: str | None = None,
    ) -> None:
        super().__init__(
            message,
            http_status=http_status,
            provider_code=provider_code,
            provider_message=provider_message,
            retry_after_seconds=retry_after_seconds,
        )


class ModelTimeoutError(ModelProviderError):
    """The provider did not answer within the timeout of the request."""


class ModelInvalidResponseError(ModelProviderError):
    """The provider answered, but the answer is not a valid response."""


class ModelUnavailableError(ModelProviderError):
    """The provider could not be reached, or its server failed.

    Raised for a network failure or an upstream server error. The call may be
    retried, and this error is the trigger for falling back to another
    provider.
    """


class ModelRequestRejectedError(ModelProviderError):
    """The provider refused the request itself.

    Raised, for example, for an unknown model or an input longer than the
    model's context. Sending the same request again will fail again, so the
    call is not retried.
    """


class ScriptExhaustedError(UtuxError):
    """A scripted provider was called more often than its script has steps."""


class EventLogError(UtuxError):
    """The event log could not be read or written."""


class EventLogCorruptError(EventLogError):
    """The event log holds something that an intact log cannot hold.

    Raised for a last line that was only partly written and for event ids
    that do not increase. The log is never repaired or rewritten by utux.

    Attributes:
        path: The log file.
        line: The number of the offending line, counted from 1.
    """

    def __init__(self, path: Path, line: int, reason: str) -> None:
        self.path = path
        self.line = line
        super().__init__(f"{path}: line {line}: {reason}")


class SchemaExportError(UtuxError):
    """The JSON Schema files could not be written."""


class AtomicWriteError(UtuxError):
    """A file could not be written. The file it should replace is unchanged."""


class ProjectInitError(UtuxError):
    """A project could not be created. Nothing is left behind."""


class ModelProviderConfigError(UtuxError):
    """A model provider is configured in a way that cannot work.

    Raised when the provider is created, not when it is called.
    """


class ModelCallRefusedError(UtuxError):
    """utux declined to make a model call, for example under the data policy.

    No request was sent. This is not a `ModelProviderError`: the provider was
    never asked.
    """


class BudgetExhaustedError(ModelCallRefusedError):
    """A model call was refused because its budget is exhausted.

    The known cost has reached the project budget, or the budget of the
    call's stage. The provider was never asked.

    Attributes:
        refused_event_id: The `model_call` event that records the refusal.
    """

    def __init__(self, message: str, refused_event_id: str | None = None) -> None:
        super().__init__(message)
        self.refused_event_id = refused_event_id


class GoldSetError(UtuxError):
    """A gold release cannot be processed, for example split."""


class CheckpointDataError(UtuxError):
    """A checkpoint holds, or would hold, something other than plain data.

    The graph state of a run is ids, relative paths, hashes and small enums.
    A checkpoint that names a Python object to construct is refused rather
    than loaded, and so is a state that would need one.
    """


class UnknownCostNotAllowedError(ModelCallRefusedError):
    """A model call was refused because the provider reports no cost.

    An earlier successful call to the same external provider returned no
    cost, and `budget.allow_unknown_cost` is false. The provider was not asked.
    """


class ProjectLockedError(UtuxError):
    """Another command holds the lock of the project, so this one does not start."""


class StaleProjectLockError(ProjectLockedError):
    """The project lock was left by a process that is no longer running.

    It is reported, not taken over: a person checks that nothing is still
    writing and removes the lock file.
    """


class NotAProjectError(UtuxError):
    """A command that writes to a project was given a directory that is not one."""


class ExecutorError(UtuxError):
    """An executor could not run a step."""


class ImageMismatchError(ExecutorError):
    """The step's image is not the pack's recorded one, or is not present locally."""


class ExecutorUnavailableError(ExecutorError):
    """The sandbox of an executor cannot be used, for example Docker is missing.

    Nothing was run, and nothing falls back to running on the host.
    """


class ResultRecordingError(UtuxError):
    """The results of a run cannot be recorded as given.

    The manifest does not belong to the run, its outputs differ from what
    the run wrote, the run is already recorded, or the metrics file changed
    after the run. Nothing was written.
    """


class PackImageError(UtuxError):
    """A pack's image cannot be built, or its recorded digest cannot be read."""


class CommitError(UtuxError):
    """A stage commit could not be made."""


class RunRefusedError(UtuxError):
    """A run did not start, for example because commits fail in `auto` mode."""


class NoRunToResumeError(UtuxError):
    """There is no checkpointed run to resume."""


class CheckpointMismatchError(UtuxError):
    """The checkpoint database is not one of this project's runs.

    No `run_started` event in the project's log matches it, so it may come
    from another project or another copy; utux does not resume from it.
    """


class RunPausedError(UtuxError):
    """A run paused for a person's answer to an approval request.

    The process ends; `utux run` resumes once the answer is written.

    Attributes:
        approval_id: The request that waits.
    """

    def __init__(self, message: str, approval_id: str) -> None:
        super().__init__(message)
        self.approval_id = approval_id


class RunRejectedError(UtuxError):
    """A person rejected a request, so the run stops."""


class ApprovalMismatchError(UtuxError):
    """An answer cannot be taken: an edit does not match the edited file."""


class MethodFormatError(UtuxError):
    """`method.md` names no metric, or a metric line is not of the exact form.

    The run stops before the implementation; correct `method.md` and run again.
    """


class PromptError(UtuxError):
    """A role's prompt is missing or malformed."""


class AgentOutputError(UtuxError):
    """A role's answer is not valid, after the one retry it is given.

    The stage fails and writes nothing; an `error` event records it.
    """


class AnswerRejectedError(AgentOutputError):
    """A deterministic check rejected a role's answer; `code` names the rejection.

    A pipeline role's rejected answer is asked again one tier up (ADR-0025).
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class RoleFailedError(AgentOutputError):
    """A role has no valid answer left to give, so its stage fails.

    It is not a rejection of another role's answer whose check asked this one.
    """


class LiteratureSearchError(UtuxError):
    """Every search of the literature review failed, so there is nothing to review."""


class IdeaNotFeasibleError(UtuxError):
    """A person's hypothesis cannot be tested here, and nobody is asked, in `auto` mode."""


class ArtifactAcceptError(UtuxError):
    """`utux accept` could not re-accept an artifact: unknown, not stale, or a bad id."""


class InvalidProjectError(UtuxError):
    """The project fails `utux validate`, so a command does not act on it."""


class ApprovalAnswerError(UtuxError):
    """An answer to an approval request cannot be written as given."""


class UnlockRefusedError(UtuxError):
    """The project lock is not removed: it is absent, unreadable, or may be in use."""


class SourceStoreError(UtuxError):
    """A source cannot be written or read as its record says."""


class CacheError(UtuxError):
    """The cache cannot be used as asked: a key in the data, or a held lock."""


class LiteratureSourceError(UtuxError):
    """A literature source failed a call (ADR-0017)."""


class LiteratureUnavailableError(LiteratureSourceError):
    """The source could not be reached, or its server failed. Retryable."""


class LiteratureRateLimitError(LiteratureSourceError):
    """The source refused the call because of a rate limit. Retryable later."""


class LiteratureNotFoundError(LiteratureSourceError):
    """The source has no work with the identifier."""


class LiteratureInvalidResponseError(LiteratureSourceError):
    """The source's answer cannot be turned into a valid result."""


class LiteratureCallRefusedError(UtuxError):
    """utux refused a literature call itself, for example under `local_only`."""


class ToolProviderError(UtuxError):
    """A call to a tool provider failed (ADR-0020).

    The message never contains a key. A server's own error message may be
    quoted in it; events hold only reason codes and hashes.
    """


class ToolNotApprovedError(ToolProviderError):
    """The server has no valid approval, so it was not started.

    `utux mcp approve` records an approval; a change of the manifest, the
    pinned version or the executable voids it (ADR-0013).
    """


class ToolUnavailableError(ToolProviderError):
    """The server cannot be used, and stays unusable for the provider's life.

    It did not start, did not answer in time, broke the protocol or speaks a
    protocol version the client does not support.
    """


class ToolNotAllowedError(ToolProviderError):
    """The tool is not one the server's manifest allows; nothing was sent."""


class ToolCallError(ToolProviderError):
    """The server refused the call with a protocol error."""


class ToolOutputTooLargeError(ToolCallError):
    """The tool's result is over the size limit; it is not passed on in part."""


class CitationKeyError(UtuxError):
    """A text unit cites a key that the bibliography does not have (RFC-001 S1)."""


class ClaimExtractionError(UtuxError):
    """The model's claims failed the checks of RFC-001 S1 twice.

    Attributes:
        problems: What was wrong with each answer, in order.
    """

    def __init__(self, message: str, problems: tuple[str, ...] = ()) -> None:
        super().__init__(message)
        self.problems = problems


class OutputLimitError(UtuxError):
    """A model's answer was cut off by the request's limit on output tokens."""


class EvidenceLocalisationError(UtuxError):
    """The model's choice of evidence was not a valid answer twice (RFC-001 S2)."""


class SemanticAgreementError(UtuxError):
    """The model's labels failed the checks of RFC-001 S3 twice."""


class ScopeAssessmentError(UtuxError):
    """The model's slot templates failed the checks of RFC-001 S4 twice."""


class AssessorConfigError(UtuxError):
    """S5's model is not shown to be of another family than S3's (ADR-0021)."""


class BibTeXError(UtuxError):
    """A BibTeX file has malformed entries; the message names each by file and line."""


class CostEstimateError(ModelCallRefusedError):
    """utux verify did not start: its estimate exceeds the remaining budget, or a price is unknown.

    No model was called. The estimate is the mean cost of past calls, never a
    cost (ADR-0007).
    """


class ClaimCheckError(UtuxError):
    """A number of the project's results contradicts its record, so a run stops (M3-10)."""


class ClaimReviewError(UtuxError):
    """A human review could not be recorded, for example for a claim not in the ledger."""


class VerifyInputError(UtuxError):
    """`utux verify` was given a document or bibliography it cannot read."""


class BaselineAnswerError(UtuxError):
    """The single-model baseline's answer failed its checks twice (M2-17)."""


class EvaluationRefusedError(UtuxError):
    """`utux eval verify` refused to start, for example a test look before the protocol lock."""


class EvaluationStoppedError(UtuxError):
    """`utux eval verify` stopped a run: too many model calls failed in a row."""


class MethodsError(UtuxError):
    """The plan or the code is not the version that the results come from (M3-11)."""


class ManuscriptCheckError(UtuxError):
    """The finished manuscript fails one of the four checks, so it is not kept (M3-12)."""


class WriterInputError(UtuxError):
    """A writer was given what may not enter a manuscript, so nothing was written (M3-11)."""
