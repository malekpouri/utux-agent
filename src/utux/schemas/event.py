"""Schema of one event, a line of `events.jsonl`.

The fields are those of the specification, section 7, "Event log". The log
is the public interface for dashboards and audit, so a stored event states
every field, with null where a field does not apply.
"""

import json
import math
import re
from enum import StrEnum
from pathlib import Path
from typing import ClassVar, Self

from pydantic import Field, ValidationError, ValidationInfo, field_validator
from pydantic_core import InitErrorDetails, PydanticCustomError

from utux.schemas.base import ContractDocument, ContractPart
from utux.schemas.common import (
    Actor,
    ArtifactId,
    Count,
    EventId,
    FlatObject,
    Identifier,
    LimitKind,
    NonEmptyText,
    NonNegativeUsd,
    Scalar,
    Sha256Hash,
    Stage,
    Tier,
    UtcTimestamp,
)
from utux.schemas.json_io import parse_json, read_json


class EventType(StrEnum):
    """What happened."""

    PROJECT_CREATED = "project_created"
    STAGE_START = "stage_start"
    STAGE_END = "stage_end"
    MODEL_CALL = "model_call"
    TOOL_CALL = "tool_call"
    CODE_EXECUTION = "code_execution"
    VERIFICATION_RESULT = "verification_result"
    APPROVAL_REQUESTED = "approval_requested"
    APPROVAL_ANSWERED = "approval_answered"
    BUDGET_WARNING = "budget_warning"
    SETTING_CHANGED = "setting_changed"
    ERROR = "error"
    LOG_REPAIRED = "log_repaired"
    RUN_STARTED = "run_started"
    RUN_RESUMED = "run_resumed"
    RUN_RESTARTED = "run_restarted"
    ROUTE_BACK = "route_back"
    LOCK_REMOVED = "lock_removed"
    LITERATURE_CALL = "literature_call"
    MCP_SERVER_APPROVED = "mcp_server_approved"
    COST_ESTIMATE = "cost_estimate"
    ARTIFACT_STALE = "artifact_stale"
    ARTIFACT_REACCEPTED = "artifact_reaccepted"
    FILE_SUPPLIED = "file_supplied"
    FILE_KEPT = "file_kept"


class EventStatus(StrEnum):
    """How what the event records ended.

    `REFUSED` means that utux itself declined the action, for example a call
    to an external provider under the data policy `local_only`.
    """

    OK = "ok"
    ERROR = "error"
    REFUSED = "refused"


# The keys of `data` for each event type. A type that is not listed accepts
# only an empty object, until the task that emits it defines its keys.
_DATA_KEYS: dict[EventType, tuple[str, ...]] = {
    EventType.PROJECT_CREATED: ("utux_version",),
    EventType.SETTING_CHANGED: ("key", "old_value", "new_value"),
    EventType.LOG_REPAIRED: ("fragment_file", "fragment_hash", "fragment_bytes"),
    EventType.MODEL_CALL: (
        "provider",
        "is_external",
        "estimated_cost_usd",
        "http_status",
        "provider_error_code",
        "provider_error_message",
        "writer_model",
        "checker_model",
        "max_output_tokens",
        "cached",
    ),
    EventType.BUDGET_WARNING: ("spent_usd", "total_usd"),
    EventType.STAGE_START: ("node",),
    EventType.STAGE_END: ("node",),
    EventType.RUN_STARTED: (
        "mode",
        "commits",
        "commit_check_reason",
        "entry_stage",
        "first_stage",
        "record_hash",
        "code_commit",
        "code_clean",
    ),
    EventType.RUN_RESUMED: ("code_commit", "code_clean"),
    EventType.RUN_RESTARTED: ("changed_path", "expected_hash", "actual_hash"),
    EventType.APPROVAL_REQUESTED: ("approval_id", "kind", "gate"),
    EventType.APPROVAL_ANSWERED: ("approval_id", "decision", "feedback"),
    EventType.ROUTE_BACK: ("from_stage", "to_stage", "finding", "attempt", "cap", "evidence"),
    EventType.LOCK_REMOVED: ("pid", "host", "command", "started_at"),
    EventType.CODE_EXECUTION: ("execution_run_id", "image_digest", "exit_status", "stopped_by"),
    EventType.ERROR: ("trace",),
    EventType.LITERATURE_CALL: ("source", "operation", "identifier", "query_hash", "cache_hit"),
    EventType.VERIFICATION_RESULT: (
        "check",
        "reference",
        "outcome",
        "reasons",
        "resolved_by",
        "retraction",
    ),
    EventType.TOOL_CALL: ("server", "tool"),
    EventType.COST_ESTIMATE: (
        "command",
        "calls",
        "estimated_cost_usd",
        "remaining_usd",
        "unknown_models",
        "upper_calls",
        "upper_cost_usd",
    ),
    EventType.MCP_SERVER_APPROVED: (
        "server",
        "manifest_hash",
        "version",
        "binary_path",
        "binary_hash",
    ),
    EventType.ARTIFACT_STALE: ("artifact_id", "path", "changed"),
    EventType.ARTIFACT_REACCEPTED: ("artifact_id", "path"),
    EventType.FILE_SUPPLIED: ("path", "content_hash", "open_stage", "open_run"),
    EventType.FILE_KEPT: ("path", "content_hash", "kept_path"),
}

# Keys of `data` that may be absent: events of the type written before the key
# existed stay valid. `trace` of `error` came with the findings of M1-16.
_MAY_BE_ABSENT: dict[EventType, tuple[str, ...]] = {
    EventType.ERROR: ("trace",),
    # Where a run starts came with M3-06, and its record with M3-09. A run
    # refused before it starts has no record.
    EventType.RUN_STARTED: (
        "entry_stage",
        "first_stage",
        "record_hash",
        "code_commit",
        "code_clean",
    ),
    EventType.RUN_RESUMED: ("code_commit", "code_clean"),
    EventType.ROUTE_BACK: ("evidence",),
    # Only the existence check gives it, since the retracted works of M3-08.
    EventType.VERIFICATION_RESULT: ("retraction",),
    # Written only by the gold tooling (ADR-0019); pipeline calls leave them
    # out, and the error fields are written only for a failed call. The
    # writer and checker model came on 2026-11-30. The output limit came on
    # 2026-12-20 and is written only when the request sets one. `cached`
    # came with M3-04 and is written only for an answer from the cache.
    EventType.MODEL_CALL: (
        "estimated_cost_usd",
        "http_status",
        "provider_error_code",
        "provider_error_message",
        "writer_model",
        "checker_model",
        "max_output_tokens",
        "cached",
    ),
    # The upper bound of a stage's estimate, with its escalations (M3-03);
    # `utux verify` writes no such bound.
    EventType.COST_ESTIMATE: ("upper_calls", "upper_cost_usd"),
}

# Keys of `data` whose value must be non-empty text.
_TEXT_KEYS: dict[EventType, tuple[str, ...]] = {
    EventType.TOOL_CALL: ("server", "tool"),
    EventType.MCP_SERVER_APPROVED: (
        "server",
        "manifest_hash",
        "version",
        "binary_path",
        "binary_hash",
    ),
    EventType.PROJECT_CREATED: ("utux_version",),
    EventType.SETTING_CHANGED: ("key",),
    EventType.LOG_REPAIRED: ("fragment_file", "fragment_hash"),
    EventType.MODEL_CALL: ("provider",),
    EventType.STAGE_START: ("node",),
    EventType.STAGE_END: ("node",),
    EventType.RUN_STARTED: ("mode", "record_hash"),
    EventType.RUN_RESTARTED: ("changed_path",),
    EventType.APPROVAL_REQUESTED: ("approval_id", "kind"),
    EventType.APPROVAL_ANSWERED: ("approval_id", "decision"),
    EventType.ROUTE_BACK: ("from_stage", "to_stage"),
    EventType.LOCK_REMOVED: ("host", "command", "started_at"),
    EventType.CODE_EXECUTION: ("execution_run_id", "image_digest"),
    EventType.LITERATURE_CALL: ("source",),
    EventType.VERIFICATION_RESULT: ("reference",),
    EventType.COST_ESTIMATE: ("command",),
    EventType.ARTIFACT_STALE: ("artifact_id", "path", "changed"),
    EventType.ARTIFACT_REACCEPTED: ("artifact_id", "path"),
    EventType.FILE_SUPPLIED: ("path", "content_hash", "open_run"),
    EventType.FILE_KEPT: ("path", "content_hash", "kept_path"),
}

# Keys of `data` whose value must be true or false.
_BOOLEAN_KEYS: dict[EventType, tuple[str, ...]] = {
    EventType.MODEL_CALL: ("is_external", "cached"),
    EventType.RUN_STARTED: ("commits",),
    EventType.LITERATURE_CALL: ("cache_hit",),
}

# Keys of `data` whose value must be a content hash.
_HASH_KEYS: dict[EventType, tuple[str, ...]] = {
    EventType.MCP_SERVER_APPROVED: ("manifest_hash", "binary_hash"),
    EventType.LOG_REPAIRED: ("fragment_hash",),
    EventType.RUN_STARTED: ("record_hash",),
    EventType.CODE_EXECUTION: ("image_digest",),
    EventType.FILE_SUPPLIED: ("content_hash",),
    EventType.FILE_KEPT: ("content_hash",),
}

# Keys of `data` whose value must be an execution run id, `r` and at least three digits.
_EXECUTION_RUN_KEYS: dict[EventType, tuple[str, ...]] = {
    EventType.CODE_EXECUTION: ("execution_run_id",),
}

_EXECUTION_RUN = re.compile(r"^r[0-9]{3,}$")

# Keys of `data` whose value must be a whole number (an exit status) or null.
_OPTIONAL_INTEGER_KEYS: dict[EventType, tuple[str, ...]] = {
    EventType.CODE_EXECUTION: ("exit_status",),
    EventType.MODEL_CALL: ("http_status",),
}

# Keys of `data` whose value must be a limit that stops a run, or null.
_OPTIONAL_LIMIT_KEYS: dict[EventType, tuple[str, ...]] = {
    EventType.CODE_EXECUTION: ("stopped_by",),
}

# Keys of `data` whose value must be a content hash or null.
_OPTIONAL_HASH_KEYS: dict[EventType, tuple[str, ...]] = {
    EventType.RUN_RESTARTED: ("expected_hash", "actual_hash"),
    EventType.LITERATURE_CALL: ("query_hash",),
}

# Keys of `data` whose value must be non-empty text or null.
_OPTIONAL_TEXT_KEYS: dict[EventType, tuple[str, ...]] = {
    EventType.APPROVAL_ANSWERED: ("feedback",),
    EventType.ROUTE_BACK: ("evidence",),
    EventType.ERROR: ("trace",),
    EventType.LITERATURE_CALL: ("identifier",),
    EventType.VERIFICATION_RESULT: ("reasons", "resolved_by"),
    EventType.COST_ESTIMATE: ("unknown_models",),
    EventType.MODEL_CALL: (
        "provider_error_code",
        "provider_error_message",
        "writer_model",
        "checker_model",
    ),
}

# Keys of `data` whose value must be a stable code, as `status_reason`, or null.
_OPTIONAL_CODE_KEYS: dict[EventType, tuple[str, ...]] = {
    EventType.RUN_STARTED: ("commit_check_reason",),
    EventType.APPROVAL_REQUESTED: ("gate",),
}

# Keys of `data` whose value must be one of the six stages.
_STAGE_KEYS: dict[EventType, tuple[str, ...]] = {
    EventType.RUN_STARTED: ("entry_stage", "first_stage"),
    EventType.FILE_SUPPLIED: ("open_stage",),
}

# Keys of `_STAGE_KEYS` that may also be null.
_NULLABLE_STAGE_KEYS: dict[EventType, tuple[str, ...]] = {
    EventType.RUN_STARTED: ("entry_stage",),
}

_CODE = re.compile(r"^[a-z][a-z0-9_]*$")

LITERATURE_OPERATIONS = ("search", "fetch", "resolve")
"""The operations of a `literature_call` event (ADR-0017)."""

# Keys of `data` whose value must be a whole number of zero or more.
_COUNT_KEYS: dict[EventType, tuple[str, ...]] = {
    EventType.LOG_REPAIRED: ("fragment_bytes",),
    EventType.ROUTE_BACK: ("attempt", "cap"),
    EventType.LOCK_REMOVED: ("pid",),
    EventType.COST_ESTIMATE: ("calls", "upper_calls"),
}

# Keys of `data` whose value must be a whole number above zero.
_POSITIVE_KEYS: dict[EventType, tuple[str, ...]] = {
    EventType.MODEL_CALL: ("max_output_tokens",),
}

# Keys of `data` whose value must be a stable code: lower-case letters, digits and _.
_CODE_KEYS: dict[EventType, tuple[str, ...]] = {
    EventType.ROUTE_BACK: ("finding",),
    EventType.VERIFICATION_RESULT: ("check",),
}

# Keys of `data` whose value must be an amount in US dollars: a number of
# zero or more.
_USD_KEYS: dict[EventType, tuple[str, ...]] = {
    EventType.BUDGET_WARNING: ("spent_usd", "total_usd"),
    EventType.MODEL_CALL: ("estimated_cost_usd",),
    EventType.COST_ESTIMATE: ("estimated_cost_usd", "remaining_usd", "upper_cost_usd"),
}

# Keys of `_USD_KEYS` that may also be null.
_NULLABLE_USD_KEYS: dict[EventType, tuple[str, ...]] = {
    EventType.MODEL_CALL: ("estimated_cost_usd",),
    EventType.COST_ESTIMATE: ("estimated_cost_usd", "upper_cost_usd"),
}

_FULL_COMMIT = re.compile(r"^[0-9a-f]{40}$")
_SHA256 = re.compile(r"^sha256:[0-9a-f]{64}$")


def _check_status_reason(value: str | None, info: ValidationInfo) -> str | None:
    status = info.data.get("status")
    if status is None:
        # The status is invalid and is reported on its own field.
        return value
    if status is EventStatus.OK and value is not None:
        raise PydanticCustomError("status_reason_not_allowed", "must be null when the status is ok")
    if status is not EventStatus.OK and value is None:
        raise PydanticCustomError(
            "status_reason_required",
            "a status of {status} needs a reason code",
            {"status": status.value},
        )
    return value


def _check_model(value: str | None, info: ValidationInfo) -> str | None:
    if value is None and info.data.get("type") is EventType.MODEL_CALL:
        raise PydanticCustomError("model_required", "a model_call event must name its model")
    return value


EXISTENCE_OUTCOMES = ("exists", "removed", "incomplete")
"""The outcomes of a citation existence `verification_result` (M2-06)."""
EXISTENCE_REASONS = ("not_found", "title_mismatch", "author_mismatch", "year_mismatch")
"""The failed rules of ADR-0016, the only `reasons` of a removed reference."""
EXISTENCE_INCOMPLETE = "existence_check_incomplete"
RETRACTION_STATUSES = ("retracted", "retraction_notice", "not_retracted", "not_known")
"""What the source says of the work's retraction (ADR-0016, amended)."""


def _problem(code: str, message: str, key: str) -> InitErrorDetails:
    return {"type": PydanticCustomError(code, message), "loc": (key,), "input": None}


SUPPORT_CHECK = "claim_support"
NUMERIC_CHECK = "numeric_traceability"
HUMAN_REVIEW = "human_review"
RELATION_CHECK = "relation"
_CLAIM_CHECKS = (SUPPORT_CHECK, NUMERIC_CHECK, HUMAN_REVIEW, RELATION_CHECK)
"""Checks whose result is a claim status: the support check, numeric traceability (M2-16),
a person's review (M2-16) and the relation of a derived claim (M3-10)."""
_CLAIM_STATUSES = frozenset(
    {"verified", "partially_supported", "contradicted", "insufficient_evidence", "unverified"}
)
_CLAIM_REASONS = frozenset(
    {
        "direction_mismatch", "causal_overreach", "magnitude_mismatch", "overgeneralisation",
        "metric_mismatch", "certainty_escalation", "missing_comparator", "no_source", "no_text",
        "no_evidence_found", "assessor_disagreement", "conflict_within_source",
        "conflict_across_sources", "citation_not_supporting", "second_assessor_unavailable",
        "degraded_source_text", "value_mismatch", "context_mismatch", "inconsistent_number",
        "unknown_record", "stale_evidence", "evidence_in_doubt", "retracted_source",
        "outside_scope", "scope_not_checked", "parent_not_verified", "no_relation",
        "partial_support", "check_failed", "reference_failed", "model_not_attributed",
        "dataset_not_attributed", "split_not_attributed", "measure_not_attributed",
        "comparison_not_checked", "negated_number",
    }
)  # fmt: skip


def _support_problems(value: dict[str, Scalar]) -> list[InitErrorDetails]:
    """A support check's result: a claim status as outcome, and reason codes or null (M2-13)."""
    errors: list[InitErrorDetails] = []
    if "retraction" in value:
        errors.append(_problem("extra_forbidden", "only for the existence check", "retraction"))
    if value.get("outcome") not in _CLAIM_STATUSES:
        errors.append(_problem("unknown_outcome", "must be a claim status", "outcome"))
    reasons = value.get("reasons")
    if reasons is not None and (
        not isinstance(reasons, str)
        or not reasons
        or any(code not in _CLAIM_REASONS for code in reasons.split(" "))
    ):
        errors.append(
            _problem(
                "unknown_reason",
                "must be the ledger's reason codes separated by single spaces, or null",
                "reasons",
            )
        )
    return errors


def _verification_problems(
    value: dict[str, Scalar], status: object, reason: object
) -> list[InitErrorDetails]:
    """A citation existence result: its outcome fits its status, and only a removal has rules.

    An incomplete check is `error` with `existence_check_incomplete`, never
    `ok` and never a rule's code, so it cannot be read as a failed rule.
    """
    outcome, reasons = value.get("outcome"), value.get("reasons")
    if outcome not in EXISTENCE_OUTCOMES:
        return [_problem("unknown_outcome", "must be exists, removed or incomplete", "outcome")]
    errors: list[InitErrorDetails] = []
    if "retraction" in value and value["retraction"] not in RETRACTION_STATUSES:
        errors.append(_problem("unknown_retraction", "must be a retraction status", "retraction"))
    incomplete = (status, reason) == (EventStatus.ERROR, EXISTENCE_INCOMPLETE)
    finished = (status, reason) == (EventStatus.OK, None)
    if (outcome == "incomplete" and not incomplete) or (outcome != "incomplete" and not finished):
        errors.append(
            _problem(
                "outcome_status_mismatch",
                "an incomplete check is error with existence_check_incomplete; "
                "a finished one is ok without a reason",
                "outcome",
            )
        )
    if outcome == "removed" and reasons is None:
        errors.append(
            _problem("reasons_required", "a removed reference names its rules", "reasons")
        )
    elif outcome != "removed" and reasons is not None:
        errors.append(
            _problem("reasons_not_allowed", "only a removed reference has reasons", "reasons")
        )
    elif isinstance(reasons, str) and any(
        code not in EXISTENCE_REASONS for code in reasons.split(" ")
    ):
        errors.append(
            _problem(
                "unknown_reason",
                "must be codes of ADR-0016 separated by single spaces",
                "reasons",
            )
        )
    return errors


def _literature_problems(value: dict[str, Scalar]) -> list[InitErrorDetails]:
    """The operation is known; a search names its query by hash, the others an identifier."""
    operation = value.get("operation")
    if operation not in LITERATURE_OPERATIONS:
        return [
            {
                "type": PydanticCustomError(
                    "enum",
                    "must be one of {operations}",
                    {"operations": ", ".join(LITERATURE_OPERATIONS)},
                ),
                "loc": ("operation",),
                "input": None,
            }
        ]
    errors: list[InitErrorDetails] = []
    search = operation == "search"
    for key, wanted in (("identifier", not search), ("query_hash", search)):
        if (value.get(key) is not None) != wanted:
            reason = f"a {operation} names its {key}" if wanted else f"a {operation} has no {key}"
            errors.append(
                {
                    "type": PydanticCustomError("operation_mismatch", reason),
                    "loc": (key,),
                    "input": None,
                }
            )
    return errors


def _code_problems(value: dict[str, Scalar]) -> list[InitErrorDetails]:
    """The commit of the utux code is a full id or null, and the tree's state goes with it."""
    errors: list[InitErrorDetails] = []
    commit, clean = value.get("code_commit"), value.get("code_clean")
    if commit is not None and not (isinstance(commit, str) and _FULL_COMMIT.match(commit)):
        errors.append(
            _problem(
                "string_pattern_mismatch", "must be null or a full git commit id", "code_commit"
            )
        )
    if clean is not None and not isinstance(clean, bool):
        errors.append(_problem("bool_type", "must be true, false or null", "code_clean"))
    return errors


def _check_data_keys(value: dict[str, Scalar], info: ValidationInfo) -> dict[str, Scalar]:
    kind = info.data.get("type")
    if kind is None:
        # The type is invalid and is reported on its own field.
        return value
    expected = _DATA_KEYS.get(kind, ())
    absent_ok = _MAY_BE_ABSENT.get(kind, ())
    errors: list[InitErrorDetails] = [
        {"type": "missing", "loc": (key,), "input": None}
        for key in expected
        if key not in value and key not in absent_ok
    ]
    errors += [
        {"type": "extra_forbidden", "loc": (key,), "input": None}
        for key in value
        if key not in expected
    ]
    for key in _TEXT_KEYS.get(kind, ()):
        if key in value:
            text = value[key]
            if not isinstance(text, str) or not text:
                errors.append({"type": "string_type", "loc": (key,), "input": None})
            elif key in _HASH_KEYS.get(kind, ()) and not _SHA256.match(text):
                errors.append(
                    {
                        "type": PydanticCustomError(
                            "string_pattern_mismatch",
                            "must be sha256: and 64 lower-case hexadecimal digits",
                        ),
                        "loc": (key,),
                        "input": None,
                    }
                )
    for key in _OPTIONAL_HASH_KEYS.get(kind, ()):
        if key in value and value[key] is not None:
            hashed = value[key]
            if not isinstance(hashed, str) or not _SHA256.match(hashed):
                errors.append(
                    {
                        "type": PydanticCustomError(
                            "string_pattern_mismatch",
                            "must be null or sha256: and 64 lower-case hexadecimal digits",
                        ),
                        "loc": (key,),
                        "input": None,
                    }
                )
    for key in _OPTIONAL_TEXT_KEYS.get(kind, ()):
        if key in value and value[key] is not None:
            text = value[key]
            if not isinstance(text, str) or not text:
                errors.append({"type": "string_type", "loc": (key,), "input": None})
    for key in _STAGE_KEYS.get(kind, ()):
        if key not in value or (value[key] is None and key in _NULLABLE_STAGE_KEYS.get(kind, ())):
            continue
        if value[key] not in {stage.value for stage in Stage}:
            errors.append(
                {
                    "type": PydanticCustomError("unknown_stage", "must be one of the six stages"),
                    "loc": (key,),
                    "input": None,
                }
            )
    for key in _CODE_KEYS.get(kind, ()):
        if key in value:
            code = value[key]
            if not isinstance(code, str) or not _CODE.match(code):
                errors.append(
                    {
                        "type": PydanticCustomError(
                            "string_pattern_mismatch",
                            "must be a code of lower-case letters, digits and _",
                        ),
                        "loc": (key,),
                        "input": None,
                    }
                )
    for key in _OPTIONAL_CODE_KEYS.get(kind, ()):
        if key in value and value[key] is not None:
            code = value[key]
            if not isinstance(code, str) or not _CODE.match(code):
                errors.append(
                    {
                        "type": PydanticCustomError(
                            "string_pattern_mismatch",
                            "must be null or a code of lower-case letters, digits and _",
                        ),
                        "loc": (key,),
                        "input": None,
                    }
                )
    for key in _EXECUTION_RUN_KEYS.get(kind, ()):
        run = value.get(key)
        if isinstance(run, str) and run and not _EXECUTION_RUN.match(run):
            errors.append(
                {
                    "type": PydanticCustomError(
                        "string_pattern_mismatch", "must be r and at least three digits"
                    ),
                    "loc": (key,),
                    "input": None,
                }
            )
    for key in _OPTIONAL_INTEGER_KEYS.get(kind, ()):
        number = value.get(key)
        if number is not None and (not isinstance(number, int) or isinstance(number, bool)):
            errors.append(
                {
                    "type": PydanticCustomError("int_type", "must be a whole number or null"),
                    "loc": (key,),
                    "input": None,
                }
            )
    for key in _OPTIONAL_LIMIT_KEYS.get(kind, ()):
        limit = value.get(key)
        if limit is not None and limit not in {each.value for each in LimitKind}:
            errors.append(
                {
                    "type": PydanticCustomError(
                        "enum",
                        "must be null or one of {limits}",
                        {"limits": ", ".join(each.value for each in LimitKind)},
                    ),
                    "loc": (key,),
                    "input": None,
                }
            )
    if kind in (EventType.RUN_STARTED, EventType.RUN_RESUMED):
        errors += _code_problems(value)
    if kind is EventType.LITERATURE_CALL:
        errors += _literature_problems(value)
    if kind is EventType.VERIFICATION_RESULT and value.get("check") == "citation_existence":
        errors += _verification_problems(
            value, info.data.get("status"), info.data.get("status_reason")
        )
    elif kind is EventType.VERIFICATION_RESULT and value.get("check") in _CLAIM_CHECKS:
        errors += _support_problems(value)
    for key in _BOOLEAN_KEYS.get(kind, ()):
        if key in value and not isinstance(value[key], bool):
            errors.append(
                {
                    "type": PydanticCustomError("bool_type", "must be true or false"),
                    "loc": (key,),
                    "input": None,
                }
            )
    for key in _COUNT_KEYS.get(kind, ()):
        if key in value:
            count = value[key]
            if not isinstance(count, int) or isinstance(count, bool) or count < 0:
                errors.append(
                    {
                        "type": PydanticCustomError(
                            "int_type", "must be a whole number of zero or more"
                        ),
                        "loc": (key,),
                        "input": None,
                    }
                )
    for key in _POSITIVE_KEYS.get(kind, ()):
        if key in value:
            limit = value[key]
            if not isinstance(limit, int) or isinstance(limit, bool):
                errors.append(
                    {
                        "type": PydanticCustomError("int_type", "must be a whole number"),
                        "loc": (key,),
                        "input": None,
                    }
                )
            elif limit <= 0:
                errors.append(
                    {
                        "type": PydanticCustomError("greater_than", "must be above zero"),
                        "loc": (key,),
                        "input": None,
                    }
                )
    for key in _USD_KEYS.get(kind, ()):
        if key in value and not (value[key] is None and key in _NULLABLE_USD_KEYS.get(kind, ())):
            amount = value[key]
            if (
                not isinstance(amount, int | float)
                or isinstance(amount, bool)
                or not math.isfinite(amount)
            ):
                errors.append(
                    {
                        "type": PydanticCustomError("float_type", "must be a number"),
                        "loc": (key,),
                        "input": None,
                    }
                )
            elif amount < 0:
                errors.append(
                    {
                        "type": PydanticCustomError("greater_than_equal", "must be zero or more"),
                        "loc": (key,),
                        "input": None,
                    }
                )
    if errors:
        raise ValidationError.from_exception_data("data", errors)
    return value


EventData = FlatObject
"""The `data` object: flat, with scalar values only."""


def event_number(event_id: str) -> int:
    """Return the number in an event id, for example 913 for `e-000913`."""
    return int(event_id.removeprefix("e-"))


def format_event_id(number: int) -> str:
    """Return the event id for a number, for example `e-000913` for 913."""
    return f"e-{number:06d}"


class NewEvent(ContractPart):
    """An event before it is stored.

    It has every field of `Event` except the three that the event log sets:
    `schema_version`, `event_id` and `ts`. Only `actor`, `type` and `status`
    must be given; a field that does not apply is left as None. The rules
    between fields are checked when the log stores the event.
    """

    actor: Actor
    type: EventType
    status: EventStatus
    status_reason: Identifier | None = None
    run_id: NonEmptyText | None = None
    request_id: NonEmptyText | None = None
    parent_id: EventId | None = None
    stage: Stage | None = None
    model: NonEmptyText | None = None
    prompt_version: NonEmptyText | None = None
    tool_version: NonEmptyText | None = None
    input_hash: Sha256Hash | None = None
    output_hash: Sha256Hash | None = None
    tokens_in: Count | None = None
    tokens_out: Count | None = None
    cost_usd: NonNegativeUsd | None = None
    duration_ms: Count | None = None
    retry_reason: Identifier | None = None
    escalated_from: Tier | None = None
    data: EventData = Field(default_factory=dict)
    artifacts: tuple[ArtifactId, ...] = ()


class Event(ContractDocument):
    """One stored event. Every field is required; many may be null.

    Attributes:
        event_id: Id of the event, unique and increasing within a project.
        run_id: The run the event belongs to, if any.
        request_id: The request the event belongs to, if any.
        parent_id: The earlier event that caused this one, if any.
        ts: When the event was recorded, in UTC.
        actor: Who acted.
        stage: The pipeline stage, if the event belongs to one.
        type: What happened.
        model: The model id. Required for a model call.
        prompt_version: The prompt version, for a model call.
        tool_version: The tool version, for a tool call.
        input_hash: Hash of what was sent. The content itself is not stored.
        output_hash: Hash of what came back.
        tokens_in: Input tokens.
        tokens_out: Output tokens.
        cost_usd: Cost in US dollars, or null when it is not known. A cost is
            never guessed, and zero is a known cost.
        duration_ms: How long it took, in milliseconds.
        status: `ok`, `error`, or `refused` when utux itself declined the
            action.
        status_reason: A stable machine code that explains a status other
            than `ok`, such as `model_timeout`. Null exactly when the status
            is `ok`. No free-text error message is stored in an event.
        retry_reason: A machine code for why a call was repeated.
        escalated_from: The tier a call was moved up from.
        data: Details that are specific to the event type: a flat object of
            scalar values with defined keys per type, empty when the type
            defines none. Message content and source text never go here.
        artifacts: The artifact versions the event produced or concerns.
    """

    SCHEMA_VERSION: ClassVar[int] = 1

    event_id: EventId
    run_id: NonEmptyText | None
    request_id: NonEmptyText | None
    parent_id: EventId | None
    ts: UtcTimestamp
    actor: Actor
    stage: Stage | None
    type: EventType
    model: NonEmptyText | None
    prompt_version: NonEmptyText | None
    tool_version: NonEmptyText | None
    input_hash: Sha256Hash | None
    output_hash: Sha256Hash | None
    tokens_in: Count | None
    tokens_out: Count | None
    cost_usd: NonNegativeUsd | None
    duration_ms: Count | None
    status: EventStatus
    status_reason: Identifier | None
    retry_reason: Identifier | None
    escalated_from: Tier | None
    data: EventData
    artifacts: tuple[ArtifactId, ...]

    _status_reason_matches_status = field_validator("status_reason")(_check_status_reason)
    _model_call_names_its_model = field_validator("model")(_check_model)
    _data_has_the_keys_of_its_type = field_validator("data")(_check_data_keys)

    @field_validator("parent_id")
    @classmethod
    def _parent_is_an_earlier_event(cls, value: str | None, info: ValidationInfo) -> str | None:
        event_id = info.data.get("event_id")
        if value is None or event_id is None:
            # No parent, or the event id is invalid and reported on its own field.
            return value
        if value == event_id:
            raise PydanticCustomError("self_reference", "an event cannot be its own parent")
        if event_number(value) > event_number(event_id):
            raise PydanticCustomError(
                "parent_not_earlier",
                "the parent {parent} is not an earlier event than {event}",
                {"parent": value, "event": event_id},
            )
        return value

    @classmethod
    def from_json(cls, text: str, source: str = "event") -> Self:
        """Parse and validate the JSON text of one event.

        Args:
            text: The JSON text, with or without a final newline.
            source: The file name to use in error messages.

        Raises:
            ContractValidationError: If the text is not a valid event.
        """
        return cls.validate_document(parse_json(text, source), source)

    def to_json_line(self) -> str:
        """Return the event as one line of JSON that ends with a newline.

        JSON escapes line breaks inside text, so the result is always
        exactly one line.
        """
        return json.dumps(self.model_dump(mode="json"), ensure_ascii=False) + "\n"


def load_event(path: Path) -> Event:
    """Read and validate a file that holds one event as a JSON document.

    Raises:
        ContractValidationError: If the file cannot be read or is not a valid
            event. The error names the path as it was given.
    """
    return Event.validate_document(read_json(path), str(path))
