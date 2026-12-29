"""M0-05: the event schema."""

import json
import re
from pathlib import Path

import pytest

from utux.errors import ContractValidationError
from utux.schemas.common import Stage, Tier
from utux.schemas.event import Event, EventStatus, EventType, NewEvent, load_event

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURES = REPO_ROOT / "tests" / "fixtures" / "event"
VALID = sorted((FIXTURES / "valid").glob("*.json"))

# SHA-256 of b"synthetic fixture content\n", computed with sha256sum.
SYNTHETIC_HASH = "sha256:3ee9b44b3924f2b73b8a8dddf4500a0982b82c237fc5235036252fe2a641eb41"

# Every field of the specification, section 7, "Event log".
SPEC_FIELDS = [
    "schema_version",
    "event_id",
    "run_id",
    "request_id",
    "parent_id",
    "ts",
    "actor",
    "stage",
    "type",
    "model",
    "prompt_version",
    "tool_version",
    "input_hash",
    "output_hash",
    "tokens_in",
    "tokens_out",
    "cost_usd",
    "duration_ms",
    "status",
    "status_reason",
    "retry_reason",
    "escalated_from",
    "data",
    "artifacts",
]

# One row per invalid fixture: file name, the field the error must name, and
# the code. No (field, code) pair is repeated.
INVALID = [
    ("unknown_type.json", "type", "enum"),
    ("model_call_output_limit_zero.json", "data.max_output_tokens", "greater_than"),
    ("unknown_status.json", "status", "enum"),
    ("missing_actor.json", "actor", "missing"),
    ("missing_cost.json", "cost_usd", "missing"),
    ("missing_status_reason.json", "status_reason", "missing"),
    ("missing_data.json", "data", "missing"),
    ("unknown_key.json", "message", "unknown_key"),
    ("negative_tokens.json", "tokens_in", "greater_than_equal"),
    ("negative_cost.json", "cost_usd", "greater_than_equal"),
    ("event_id_malformed.json", "event_id", "string_pattern_mismatch"),
    ("timestamp_without_z.json", "ts", "utc_timestamp"),
    ("unknown_stage.json", "stage", "enum"),
    ("hash_not_sha256.json", "input_hash", "string_pattern_mismatch"),
    ("artifact_without_version.json", "artifacts.1", "string_pattern_mismatch"),
    ("unknown_tier_in_escalated_from.json", "escalated_from", "enum"),
    ("actor_without_kind.json", "actor", "string_pattern_mismatch"),
    ("parent_is_the_event_itself.json", "parent_id", "self_reference"),
    ("parent_is_a_later_event.json", "parent_id", "parent_not_earlier"),
    ("error_without_status_reason.json", "status_reason", "status_reason_required"),
    ("ok_with_status_reason.json", "status_reason", "status_reason_not_allowed"),
    ("status_reason_is_a_sentence.json", "status_reason", "string_pattern_mismatch"),
    ("retry_reason_is_a_sentence.json", "retry_reason", "string_pattern_mismatch"),
    ("model_call_without_model.json", "model", "model_required"),
    ("data_not_an_object.json", "data", "dict_type"),
    ("data_key_not_defined_for_type.json", "data.note", "unknown_key"),
    ("setting_changed_without_new_value.json", "data.new_value", "missing"),
    ("setting_changed_value_is_nested.json", "data.new_value", "not_scalar"),
    ("setting_changed_key_is_not_text.json", "data.key", "string_type"),
    ("project_created_without_utux_version.json", "data.utux_version", "missing"),
    ("log_repaired_without_fragment_hash.json", "data.fragment_hash", "missing"),
    ("model_call_without_provider.json", "data.provider", "missing"),
    ("model_call_is_external_not_boolean.json", "data.is_external", "bool_type"),
    ("budget_warning_without_spent_usd.json", "data.spent_usd", "missing"),
    ("budget_warning_negative_total.json", "data.total_usd", "greater_than_equal"),
    ("budget_warning_spent_not_a_number.json", "data.spent_usd", "float_type"),
    ("newer_schema_version.json", "schema_version", "schema_version_newer"),
    ("not_an_object.json", "<document>", "not_a_mapping"),
    ("malformed_json.json", "<document>", "invalid_json"),
]


def _valid_document() -> dict[str, object]:
    document = json.loads((FIXTURES / "valid" / "model_call.json").read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    return document


def _problems(document: dict[str, object]) -> list[tuple[str, str]]:
    with pytest.raises(ContractValidationError) as caught:
        Event.from_json(json.dumps(document), source="event.json")
    return [(p.field, p.code) for p in caught.value.problems]


# Fields


def test_event_has_exactly_the_fields_of_the_specification() -> None:
    assert sorted(Event.model_fields) == sorted(SPEC_FIELDS)


def test_every_field_is_required_in_a_stored_event() -> None:
    for field in SPEC_FIELDS:
        document = _valid_document()
        del document[field]
        assert _problems(document) == [(field, "missing")]


def test_model_call_fixture_reads_every_field() -> None:
    event = load_event(FIXTURES / "valid" / "model_call.json")
    assert event.schema_version == 1
    assert event.event_id == "e-000913"
    assert event.run_id == "p-7f3a"
    assert event.request_id == "q-0412"
    assert event.parent_id == "e-000907"
    assert event.ts == "2026-11-15T10:42:07Z"
    assert event.actor == "agent:planner"
    assert event.stage is Stage.METHODOLOGY
    assert event.type is EventType.MODEL_CALL
    assert event.model == "synthetic/model"
    assert event.prompt_version == "planner@3"
    assert event.tool_version is None
    assert event.input_hash == SYNTHETIC_HASH
    assert event.output_hash == SYNTHETIC_HASH
    assert event.tokens_in == 5120
    assert event.tokens_out == 830
    assert event.cost_usd == 0.012
    assert event.duration_ms == 8400
    assert event.status is EventStatus.OK
    assert event.status_reason is None
    assert event.retry_reason is None
    assert event.escalated_from is None
    assert event.data == {"provider": "synthetic-provider", "is_external": True}
    assert event.artifacts == ("method-v003",)


def test_event_with_only_the_fields_that_always_apply() -> None:
    event = load_event(FIXTURES / "valid" / "project_created.json")
    assert event.type is EventType.PROJECT_CREATED
    assert event.actor == "system:utux"
    assert event.stage is None
    assert event.cost_usd is None
    assert event.artifacts == ()
    assert event.data == {"utux_version": "0.1.0"}


def test_escalation_names_the_tier_the_call_came_from() -> None:
    event = load_event(FIXTURES / "valid" / "failed_escalated_retry.json")
    assert event.escalated_from is Tier.STANDARD
    assert event.retry_reason == "check_rejected"
    assert event.status is EventStatus.ERROR
    assert event.status_reason == "model_timeout"


@pytest.mark.parametrize("path", VALID, ids=lambda p: p.name)
def test_round_trip_through_json(path: Path) -> None:
    event = load_event(path)
    line = event.to_json_line()
    again = Event.from_json(line)
    assert again == event
    assert again.to_json_line() == line
    assert json.loads(line) == json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("path", VALID, ids=lambda p: p.name)
def test_an_event_is_written_as_exactly_one_line(path: Path) -> None:
    line = load_event(path).to_json_line()
    assert line.endswith("\n")
    assert line.count("\n") == 1


def test_text_with_line_breaks_still_gives_one_line() -> None:
    document = json.loads((FIXTURES / "valid" / "setting_changed.json").read_text("utf-8"))
    document["data"]["new_value"] = "first line\nsecond line\r\nthird"
    line = Event.from_json(json.dumps(document)).to_json_line()
    assert line.count("\n") == 1
    assert Event.from_json(line).data["new_value"] == "first line\nsecond line\r\nthird"


def test_there_are_valid_fixtures() -> None:
    assert len(VALID) >= 2


# The example of the specification


def test_specification_example_validates() -> None:
    """The event example of docs/spec.md, section 7, is a valid event.

    The example elides two digests as "sha256:...". Those placeholders are
    the one thing replaced here, with a synthetic digest; everything else is
    validated as written in the specification.
    """
    spec = (REPO_ROOT / "docs" / "spec.md").read_text(encoding="utf-8")
    section = spec.split("### Event log", 1)[1]
    match = re.search(r"```json\n(.*?)```", section, flags=re.DOTALL)
    assert match is not None
    example = match.group(1)
    assert example.count('"sha256:..."') == 2
    assert sorted(json.loads(example)) == sorted(SPEC_FIELDS)
    event = Event.from_json(
        example.replace('"sha256:..."', f'"{SYNTHETIC_HASH}"'), source="docs/spec.md"
    )
    assert event.event_id == "e-000913"
    assert event.parent_id == "e-000907"
    assert event.type is EventType.MODEL_CALL
    assert event.actor == "agent:methodologist"
    assert event.stage is Stage.METHODOLOGY
    assert event.cost_usd == 0.012
    assert event.artifacts == ("method-v003",)


# Closed sets


def test_event_types_are_the_ones_named_in_the_specification_and_the_plan() -> None:
    assert {kind.value for kind in EventType} == {
        "project_created",
        "stage_start",
        "stage_end",
        "model_call",
        "tool_call",
        "code_execution",
        "verification_result",
        "approval_requested",
        "approval_answered",
        "budget_warning",
        "setting_changed",
        "error",
        "log_repaired",
        "run_started",
        "run_resumed",
        "run_restarted",
        "route_back",
        "lock_removed",
        "literature_call",
        # ADR-0020 (M2-07): the approval of an MCP server.
        "mcp_server_approved",
        # M2-16: the cost estimate of utux verify, logged as an estimate (ADR-0007).
        "cost_estimate",
        # ADR-0026 (M3-05): an artifact marked stale, and one a person re-accepted.
        "artifact_stale",
        "artifact_reaccepted",
        # M3-06: a file in doubt a person confirmed, and an unrecorded file kept.
        "file_supplied",
        "file_kept",
    }


@pytest.mark.parametrize("value", ["model-call", "MODEL_CALL", "llm_call", "", None, 3])
def test_unknown_type_is_rejected(value: object) -> None:
    document = _valid_document()
    document["type"] = value
    assert [field for field, _ in _problems(document)] == ["type"]


def test_status_is_a_closed_set() -> None:
    assert {status.value for status in EventStatus} == {"ok", "error", "refused"}


# Values


@pytest.mark.parametrize("field", ["tokens_in", "tokens_out", "duration_ms"])
@pytest.mark.parametrize("value", [-1, 1.5, "12", True])
def test_counts_are_whole_numbers_of_zero_or_more(field: str, value: object) -> None:
    document = _valid_document()
    document[field] = value
    assert [name for name, _ in _problems(document)] == [field]


@pytest.mark.parametrize("value", [-0.01, "0.01", True])
def test_cost_is_a_number_of_zero_or_more_or_null(value: object) -> None:
    document = _valid_document()
    document["cost_usd"] = value
    assert [name for name, _ in _problems(document)] == ["cost_usd"]


def test_cost_of_zero_and_unknown_cost_are_different_and_both_valid() -> None:
    document = _valid_document()
    document["cost_usd"] = 0
    assert Event.from_json(json.dumps(document)).cost_usd == 0.0
    document["cost_usd"] = None
    assert Event.from_json(json.dumps(document)).cost_usd is None


@pytest.mark.parametrize("value", ["e-913", "E-000913", "e000913", "e-00091x", "x-000913"])
def test_event_id_is_e_and_at_least_six_digits(value: str) -> None:
    document = _valid_document()
    document["event_id"] = value
    document["parent_id"] = None
    assert _problems(document) == [("event_id", "string_pattern_mismatch")]


def test_event_id_may_grow_beyond_six_digits() -> None:
    document = _valid_document()
    document["event_id"] = "e-1000000"
    assert Event.from_json(json.dumps(document)).event_id == "e-1000000"


def test_parent_must_be_an_earlier_event() -> None:
    document = _valid_document()
    document["parent_id"] = "e-000912"
    assert Event.from_json(json.dumps(document)).parent_id == "e-000912"
    # Compared as numbers, not as text.
    document["event_id"] = "e-1000000"
    document["parent_id"] = "e-999999"
    assert Event.from_json(json.dumps(document)).parent_id == "e-999999"


@pytest.mark.parametrize("field", ["run_id", "request_id", "model", "prompt_version"])
def test_text_fields_may_be_null_but_not_empty(field: str) -> None:
    document = _valid_document()
    # Not a model_call, which must name its model and its provider.
    document["type"] = "stage_start"
    document["data"] = {"node": "methodology"}
    document[field] = None
    assert getattr(Event.from_json(json.dumps(document)), field) is None
    document[field] = ""
    assert [name for name, _ in _problems(document)] == [field]


# A new event, before the log gives it an id and a time


def test_new_event_needs_only_actor_type_and_status() -> None:
    new = NewEvent(actor="system:utux", type=EventType.PROJECT_CREATED, status=EventStatus.OK)
    assert new.stage is None
    assert new.cost_usd is None
    assert new.status_reason is None
    assert new.data == {}
    assert new.artifacts == ()


def test_new_event_has_every_event_field_except_those_the_log_sets() -> None:
    assert set(NewEvent.model_fields) == set(SPEC_FIELDS) - {"schema_version", "event_id", "ts"}


def test_new_event_rejects_an_unknown_type_and_an_unknown_field() -> None:
    with pytest.raises(ValueError, match="type"):
        NewEvent(actor="system:utux", type="coffee_break", status=EventStatus.OK)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="message"):
        NewEvent(  # type: ignore[call-arg]
            actor="system:utux", type=EventType.ERROR, status=EventStatus.ERROR, message="x"
        )


# Invalid fixtures


def test_at_least_five_invalid_fixtures_with_distinct_reasons() -> None:
    reasons = [(field, code) for _, field, code in INVALID]
    assert len(INVALID) >= 5
    assert len(set(reasons)) == len(reasons)


def test_every_invalid_fixture_is_listed() -> None:
    on_disk = sorted(path.name for path in (FIXTURES / "invalid").glob("*.json"))
    assert on_disk == sorted(name for name, _, _ in INVALID)


@pytest.mark.parametrize(("name", "field", "code"), INVALID, ids=[row[0] for row in INVALID])
def test_invalid_fixture_fails_for_its_own_reason(name: str, field: str, code: str) -> None:
    path = FIXTURES / "invalid" / name
    with pytest.raises(ContractValidationError) as caught:
        load_event(path)
    error = caught.value
    assert [(p.field, p.code) for p in error.problems] == [(field, code)]
    assert error.source == str(path)
    assert str(error) == f"{path}: {field}: {error.problems[0].reason}"


# Status and its reason


def _with(**changes: object) -> dict[str, object]:
    return {**_valid_document(), **changes}


def test_refused_is_a_status_with_a_reason() -> None:
    event = load_event(FIXTURES / "valid" / "refused_model_call.json")
    assert event.status is EventStatus.REFUSED
    assert event.status_reason == "data_policy_local_only"


@pytest.mark.parametrize("status", ["error", "refused"])
def test_status_other_than_ok_needs_a_reason(status: str) -> None:
    assert _problems(_with(status=status)) == [("status_reason", "status_reason_required")]
    event = Event.from_json(json.dumps(_with(status=status, status_reason="budget_exhausted")))
    assert event.status_reason == "budget_exhausted"


def test_status_ok_has_no_reason() -> None:
    assert _problems(_with(status_reason="model_timeout")) == [
        ("status_reason", "status_reason_not_allowed")
    ]


@pytest.mark.parametrize(
    "value", ["The model timed out.", "Model_Timeout", "model timeout", "", "9lives", 7]
)
def test_status_reason_is_a_machine_code_not_a_message(value: object) -> None:
    problems = _problems(_with(status="error", status_reason=value))
    assert [field for field, _ in problems] == ["status_reason"]


@pytest.mark.parametrize("value", ["rejected by a check", "Check rejected", ""])
def test_retry_reason_is_a_machine_code_not_a_message(value: str) -> None:
    assert [field for field, _ in _problems(_with(retry_reason=value))] == ["retry_reason"]


def test_no_field_of_an_event_holds_a_free_text_message() -> None:
    """The fields that explain a failure accept codes only."""
    for field in ("status_reason", "retry_reason"):
        for text in ("Connection reset by peer", "timeout after 30 s"):
            document = _with(status="error", status_reason="model_timeout")
            document[field] = text
            problems = _problems(document)
            assert [name for name, _ in problems] == [field]
    assert "message" not in Event.model_fields
    assert "error" not in Event.model_fields


# Type rules


def test_model_call_must_name_its_model() -> None:
    assert _problems(_with(model=None)) == [("model", "model_required")]


def test_other_types_need_no_model() -> None:
    event = load_event(FIXTURES / "valid" / "project_created.json")
    assert event.model is None


# data of project_created


def _created(**data: object) -> dict[str, object]:
    document = json.loads((FIXTURES / "valid" / "project_created.json").read_text("utf-8"))
    assert isinstance(document, dict)
    document["data"] = data
    return document


def test_project_created_carries_the_utux_version() -> None:
    event = Event.from_json(json.dumps(_created(utux_version="1.2.3")))
    assert event.data == {"utux_version": "1.2.3"}


def test_project_created_needs_the_utux_version_and_no_other_key() -> None:
    assert _problems(_created()) == [("data.utux_version", "missing")]
    assert _problems(_created(utux_version="1.2.3", host="x")) == [("data.host", "unknown_key")]


@pytest.mark.parametrize("value", ["", 1, None, True])
def test_utux_version_is_non_empty_text(value: object) -> None:
    assert _problems(_created(utux_version=value)) == [("data.utux_version", "string_type")]


# data


def _setting(**data: object) -> dict[str, object]:
    document = json.loads((FIXTURES / "valid" / "setting_changed.json").read_text("utf-8"))
    assert isinstance(document, dict)
    document["data"] = data
    return document


def test_setting_changed_carries_key_old_value_and_new_value() -> None:
    event = load_event(FIXTURES / "valid" / "setting_changed.json")
    assert event.data == {"key": "verification.enabled", "old_value": True, "new_value": False}


@pytest.mark.parametrize("value", ["text", 3, 0.5, True, False, None])
def test_data_values_are_strings_numbers_booleans_or_null(value: object) -> None:
    document = _setting(key="budget.total_usd", old_value=value, new_value=value)
    event = Event.from_json(json.dumps(document))
    assert event.data["old_value"] == value
    assert type(event.data["old_value"]) is type(value)


@pytest.mark.parametrize("value", [{"nested": 1}, [1, 2], []])
def test_data_is_flat(value: object) -> None:
    document = _setting(key="budget.total_usd", old_value=value, new_value=1)
    assert _problems(document) == [("data.old_value", "not_scalar")]


def test_each_missing_setting_key_is_reported_on_its_own_path() -> None:
    assert _problems(_setting()) == [
        ("data.key", "missing"),
        ("data.old_value", "missing"),
        ("data.new_value", "missing"),
    ]


def test_setting_changed_accepts_no_other_key() -> None:
    document = _setting(key="oversight.mode", old_value="guided", new_value="auto", why="x")
    assert _problems(document) == [("data.why", "unknown_key")]


@pytest.mark.parametrize("key", [7, None, True, ""])
def test_setting_key_is_non_empty_text(key: object) -> None:
    document = _setting(key=key, old_value="guided", new_value="auto")
    assert [field for field, _ in _problems(document)] == ["data.key"]


def test_types_without_defined_keys_accept_only_an_empty_object() -> None:
    for kind in EventType:
        # These types define keys of their own, tested separately.
        if kind in (
            EventType.SETTING_CHANGED,
            EventType.PROJECT_CREATED,
            EventType.LOG_REPAIRED,
            EventType.MODEL_CALL,
            EventType.BUDGET_WARNING,
            EventType.STAGE_START,
            EventType.STAGE_END,
            EventType.RUN_STARTED,
            EventType.RUN_RESTARTED,
            EventType.CODE_EXECUTION,
            EventType.ERROR,
            EventType.LITERATURE_CALL,
            EventType.VERIFICATION_RESULT,
            # ADR-0020 (M2-07); tested in test_mcp_approval.py.
            EventType.TOOL_CALL,
            EventType.MCP_SERVER_APPROVED,
            EventType.LOCK_REMOVED,
            EventType.APPROVAL_REQUESTED,
            EventType.APPROVAL_ANSWERED,
            EventType.ROUTE_BACK,
            # M2-16; tested in test_cost_estimate_event below.
            EventType.COST_ESTIMATE,
            # M3-05; tested in test_staleness_events below.
            EventType.ARTIFACT_STALE,
            EventType.ARTIFACT_REACCEPTED,
            # M3-06; tested in test_file_events below.
            EventType.FILE_SUPPLIED,
            EventType.FILE_KEPT,
        ):
            continue
        document = _with(type=kind.value, data={})
        assert Event.from_json(json.dumps(document)).data == {}
        document = _with(type=kind.value, data={"first": 1, "second": "x"})
        assert _problems(document) == [
            ("data.first", "unknown_key"),
            ("data.second", "unknown_key"),
        ]


def test_data_rules_are_silent_when_the_type_is_itself_invalid() -> None:
    assert _problems(_with(type="coffee_break", data={"note": 1})) == [("type", "enum")]


def test_new_event_takes_status_reason_and_data() -> None:
    new = NewEvent(
        actor="human:alex",
        type=EventType.SETTING_CHANGED,
        status=EventStatus.OK,
        data={"key": "verification.enabled", "old_value": True, "new_value": False},
    )
    assert new.data["new_value"] is False
    refused = NewEvent(
        actor="system:utux",
        type=EventType.MODEL_CALL,
        status=EventStatus.REFUSED,
        status_reason="budget_exhausted",
        model="synthetic/model",
    )
    assert refused.status_reason == "budget_exhausted"


# data of log_repaired


def _repaired(**changes: object) -> dict[str, object]:
    document = json.loads((FIXTURES / "valid" / "log_repaired.json").read_text("utf-8"))
    assert isinstance(document, dict)
    document["data"] = {**document["data"], **changes}
    return document


def test_log_repaired_carries_file_hash_and_byte_length() -> None:
    event = load_event(FIXTURES / "valid" / "log_repaired.json")
    assert event.type is EventType.LOG_REPAIRED
    assert event.data == {
        "fragment_file": "events.jsonl.fragment-20261116T110712.125Z",
        "fragment_hash": SYNTHETIC_HASH,
        "fragment_bytes": 57,
    }


@pytest.mark.parametrize("value", [-1, 1.5, True, "57", None])
def test_fragment_bytes_is_a_whole_number_of_zero_or_more(value: object) -> None:
    assert _problems(_repaired(fragment_bytes=value)) == [("data.fragment_bytes", "int_type")]


@pytest.mark.parametrize("value", ["sha256:...", "md5:abc", "", 3])
def test_fragment_hash_is_a_content_hash(value: object) -> None:
    assert [field for field, _ in _problems(_repaired(fragment_hash=value))] == [
        "data.fragment_hash"
    ]


@pytest.mark.parametrize("value", ["", None, 4])
def test_fragment_file_is_non_empty_text(value: object) -> None:
    assert _problems(_repaired(fragment_file=value)) == [("data.fragment_file", "string_type")]


# data of model_call


def test_model_call_names_its_provider_and_whether_it_is_external() -> None:
    assert _problems(_with(data={})) == [
        ("data.provider", "missing"),
        ("data.is_external", "missing"),
    ]
    event = Event.from_json(json.dumps(_with(data={"provider": "ollama", "is_external": False})))
    assert event.data == {"provider": "ollama", "is_external": False}


@pytest.mark.parametrize("value", ["", None, 3, True])
def test_model_call_provider_is_non_empty_text(value: object) -> None:
    document = _with(data={"provider": value, "is_external": True})
    assert _problems(document) == [("data.provider", "string_type")]


@pytest.mark.parametrize("value", ["yes", 1, 0, None])
def test_model_call_is_external_is_a_boolean(value: object) -> None:
    document = _with(data={"provider": "openrouter", "is_external": value})
    assert _problems(document) == [("data.is_external", "bool_type")]


def test_model_call_accepts_no_other_data_key() -> None:
    document = _with(data={"provider": "openrouter", "is_external": True, "prompt": "x"})
    assert _problems(document) == [("data.prompt", "unknown_key")]


# data of budget_warning


def _budget_warning(data: object) -> dict[str, object]:
    document = json.loads((FIXTURES / "valid" / "budget_warning.json").read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    document["data"] = data
    return document


def test_budget_warning_holds_the_spent_amount_and_the_budget() -> None:
    event = load_event(FIXTURES / "valid" / "budget_warning.json")
    assert event.type is EventType.BUDGET_WARNING
    assert event.data == {"spent_usd": 20.0125, "total_usd": 20.0}
    assert _problems(_budget_warning({})) == [
        ("data.spent_usd", "missing"),
        ("data.total_usd", "missing"),
    ]


@pytest.mark.parametrize("value", ["1.0", None, True, False])
def test_budget_warning_amounts_are_numbers(value: object) -> None:
    document = _budget_warning({"spent_usd": 1.0, "total_usd": value})
    assert _problems(document) == [("data.total_usd", "float_type")]


def test_budget_warning_amounts_are_not_negative() -> None:
    document = _budget_warning({"spent_usd": -0.5, "total_usd": 1.0})
    assert _problems(document) == [("data.spent_usd", "greater_than_equal")]


def test_budget_warning_accepts_whole_numbers_and_zero() -> None:
    event = Event.from_json(json.dumps(_budget_warning({"spent_usd": 0, "total_usd": 20})))
    assert event.data == {"spent_usd": 0, "total_usd": 20}


def test_budget_warning_accepts_no_other_data_key() -> None:
    document = _budget_warning({"spent_usd": 1.0, "total_usd": 1.0, "stage": "methodology"})
    assert _problems(document) == [("data.stage", "unknown_key")]


# The events of a run (M1-10)


def _of(name: str, **data: object) -> dict[str, object]:
    document = json.loads((FIXTURES / "valid" / name).read_text("utf-8"))
    assert isinstance(document, dict)
    if data:
        document["data"] = data
    return document


def test_run_started_carries_mode_commits_and_the_check_reason() -> None:
    event = load_event(FIXTURES / "valid" / "run_started.json")
    assert event.data == {
        "mode": "guided",
        "commits": False,
        "commit_check_reason": "commit_check_timeout",
    }


def test_the_check_reason_of_run_started_may_be_null() -> None:
    document = _of("run_started.json", mode="auto", commits=True, commit_check_reason=None)
    assert Event.from_json(json.dumps(document)).data["commit_check_reason"] is None


@pytest.mark.parametrize(
    ("data", "problem"),
    [
        (
            {"mode": "guided", "commits": "yes", "commit_check_reason": None},
            ("data.commits", "bool_type"),
        ),
        ({"mode": "", "commits": True, "commit_check_reason": None}, ("data.mode", "string_type")),
        (
            {"mode": "guided", "commits": False, "commit_check_reason": "Not A Code"},
            ("data.commit_check_reason", "string_pattern_mismatch"),
        ),
        ({"mode": "guided", "commits": True}, ("data.commit_check_reason", "missing")),
    ],
)
def test_run_started_data_is_checked(data: dict[str, object], problem: tuple[str, str]) -> None:
    assert _problems(_of("run_started.json", **data)) == [problem]


def test_stage_events_name_their_node() -> None:
    event = load_event(FIXTURES / "valid" / "stage_end.json")
    assert event.data == {"node": "analysis"}
    assert _problems(_of("stage_end.json", node="")) == [("data.node", "string_type")]


def test_run_restarted_names_the_changed_path_and_both_hashes() -> None:
    event = load_event(FIXTURES / "valid" / "run_restarted.json")
    assert event.data["changed_path"] == "method.md"
    document = _of(
        "run_restarted.json",
        changed_path="method.md",
        expected_hash="sha256:" + "1" * 64,
        actual_hash=None,
    )
    # A file that is gone has no hash.
    assert Event.from_json(json.dumps(document)).data["actual_hash"] is None
    bad = _of("run_restarted.json", changed_path="method.md", expected_hash="x", actual_hash=None)
    assert _problems(bad) == [("data.expected_hash", "string_pattern_mismatch")]


# Approvals (M1-11)


def test_approval_requested_names_the_request_its_kind_and_gate() -> None:
    event = load_event(FIXTURES / "valid" / "approval_requested.json")
    assert event.data == {"approval_id": "a-000001", "kind": "artifact", "gate": "method"}
    budget = _of(
        "approval_requested.json", approval_id="a-000002", kind="budget_exhausted", gate=None
    )
    assert Event.from_json(json.dumps(budget)).data["gate"] is None


def test_approval_answered_names_the_request_the_decision_and_the_feedback() -> None:
    event = load_event(FIXTURES / "valid" / "approval_answered.json")
    assert event.data == {
        "approval_id": "a-000001",
        "decision": "reject",
        "feedback": "Synthetic feedback.",
    }
    approve = _of(
        "approval_answered.json", approval_id="a-000002", decision="approve", feedback=None
    )
    assert Event.from_json(json.dumps(approve)).data["feedback"] is None
    assert _problems(_of("approval_answered.json", approval_id="a-000001", feedback=None)) == [
        ("data.decision", "missing")
    ]
    empty = _of("approval_answered.json", approval_id="a-000001", decision="reject", feedback="")
    assert _problems(empty) == [("data.feedback", "string_type")]


# Routing back (M1-12)


def test_route_back_names_both_stages_the_finding_the_attempt_and_the_cap() -> None:
    event = load_event(FIXTURES / "valid" / "route_back.json")
    assert event.data == {
        "from_stage": "experiment",
        "to_stage": "implementation",
        "finding": "run_failed",
        "attempt": 3,
        "cap": 2,
    }


@pytest.mark.parametrize(
    ("data", "problem"),
    [
        (
            {
                "from_stage": "experiment",
                "to_stage": "implementation",
                "finding": "Run Failed",
                "attempt": 1,
                "cap": 2,
            },
            ("data.finding", "string_pattern_mismatch"),
        ),
        (
            {
                "from_stage": "experiment",
                "to_stage": "implementation",
                "finding": "run_failed",
                "attempt": -1,
                "cap": 2,
            },
            ("data.attempt", "int_type"),
        ),
        (
            {
                "from_stage": "",
                "to_stage": "implementation",
                "finding": "run_failed",
                "attempt": 1,
                "cap": 2,
            },
            ("data.from_stage", "string_type"),
        ),
    ],
)
def test_route_back_data_is_checked(data: dict[str, object], problem: tuple[str, str]) -> None:
    assert _problems(_of("route_back.json", **data)) == [problem]


# data of lock_removed (M1-14)


def test_lock_removed_names_the_holder_of_the_removed_lock() -> None:
    event = load_event(FIXTURES / "valid" / "lock_removed.json")
    assert event.data == {
        "pid": 4242,
        "host": "host-a",
        "command": "run",
        "started_at": "2026-11-21T09:00:00Z",
    }


@pytest.mark.parametrize(
    ("data", "problem"),
    [
        ({"pid": -1, "host": "host-a", "command": "run", "started_at": "x"}, "data.pid"),
        ({"pid": "4242", "host": "host-a", "command": "run", "started_at": "x"}, "data.pid"),
        ({"pid": 4242, "host": "", "command": "run", "started_at": "x"}, "data.host"),
        ({"pid": 4242, "host": "host-a", "command": None, "started_at": "x"}, "data.command"),
        ({"pid": 4242, "host": "host-a", "command": "run"}, "data.started_at"),
    ],
)
def test_lock_removed_data_is_checked(data: dict[str, object], problem: str) -> None:
    assert [field for field, _ in _problems(_of("lock_removed.json", **data))] == [problem]


# data of code_execution (M1-15b)


def test_code_execution_names_the_execution_run_its_image_and_how_it_ended() -> None:
    event = load_event(FIXTURES / "valid" / "code_execution.json")
    assert event.data == {
        "execution_run_id": "r001",
        "image_digest": "sha256:" + "3" * 64,
        "exit_status": 0,
        "stopped_by": None,
    }


_RUN = {"execution_run_id": "r001", "image_digest": "sha256:" + "3" * 64}


@pytest.mark.parametrize(
    ("data", "problem"),
    [
        (
            {**_RUN, "execution_run_id": "e-000001", "exit_status": 0, "stopped_by": None},
            "data.execution_run_id",
        ),
        (
            {**_RUN, "image_digest": "abc", "exit_status": 0, "stopped_by": None},
            "data.image_digest",
        ),
        ({**_RUN, "exit_status": "0", "stopped_by": None}, "data.exit_status"),
        ({**_RUN, "exit_status": True, "stopped_by": None}, "data.exit_status"),
        ({**_RUN, "exit_status": 0, "stopped_by": "cpu"}, "data.stopped_by"),
        ({**_RUN, "exit_status": 0}, "data.stopped_by"),
    ],
)
def test_code_execution_data_is_checked(data: dict[str, object], problem: str) -> None:
    assert [field for field, _ in _problems(_of("code_execution.json", **data))] == [problem]


def test_code_execution_accepts_a_limit_and_no_exit_status() -> None:
    document = _of("code_execution.json", **_RUN, exit_status=None, stopped_by="wall_clock")
    document.update(status="error", status_reason="limit_wall_clock")
    assert Event.from_json(json.dumps(document)).data["stopped_by"] == "wall_clock"


# data of error (findings of M1-16)


def test_an_error_event_names_its_trace_or_null() -> None:
    document = _of("lock_removed.json", trace=".utux/traces/e-000012.txt")
    document.update(type="error", status="error", status_reason="invalid_structured_output")
    assert Event.from_json(json.dumps(document)).data == {"trace": ".utux/traces/e-000012.txt"}
    document["data"] = {"trace": None}
    assert Event.from_json(json.dumps(document)).data == {"trace": None}
    document["data"] = {"trace": ""}
    assert [field for field, _ in _problems(document)] == ["data.trace"]
    document["data"] = {"trace": None, "other": 1}
    assert [field for field, _ in _problems(document)] == ["data.other"]


def test_an_error_event_written_before_the_trace_key_stays_valid() -> None:
    # The maintainer's first M1-16 run wrote error events with empty data; the
    # project must stay valid so that utux run can continue it.
    document = _of("lock_removed.json")
    document.update(
        type="error", status="error", status_reason="invalid_structured_output", data={}
    )
    assert Event.from_json(json.dumps(document)).data == {}


# data of literature_call (M2-04)

_SEARCH = {
    "source": "openalex",
    "operation": "search",
    "identifier": None,
    "query_hash": "sha256:" + "4" * 64,
    "cache_hit": True,
}


def test_literature_call_names_the_source_operation_and_what_was_asked() -> None:
    event = load_event(FIXTURES / "valid" / "literature_call.json")
    assert event.data["identifier"] == "doi:10.0000/example"
    assert Event.from_json(json.dumps(_of("literature_call.json", **_SEARCH))).data == _SEARCH


@pytest.mark.parametrize(
    ("changes", "problem"),
    [
        ({"operation": "download"}, "data.operation"),
        ({"cache_hit": "yes"}, "data.cache_hit"),
        ({"query_hash": "abc"}, "data.query_hash"),
        ({"source": ""}, "data.source"),
        # A search names its query by hash, never by an identifier.
        ({"identifier": "doi:10.0000/example"}, "data.identifier"),
        ({"query_hash": None}, "data.query_hash"),
    ],
)
def test_literature_call_data_is_checked(changes: dict[str, object], problem: str) -> None:
    fields = [name for name, _ in _problems(_of("literature_call.json", **{**_SEARCH, **changes}))]
    assert problem in fields


def test_a_resolve_or_fetch_names_its_identifier_and_no_query() -> None:
    data = {**_SEARCH, "operation": "fetch"}
    fields = [name for name, _ in _problems(_of("literature_call.json", **data))]
    assert "data.identifier" in fields
    assert "data.query_hash" in fields


def test_cost_estimate_event() -> None:
    data = {
        "command": "verify",
        "calls": 5,
        "estimated_cost_usd": None,
        "remaining_usd": 1.0,
        "unknown_models": "openai/gpt-4o-mini",
    }
    assert Event.from_json(json.dumps(_with(type="cost_estimate", data=data))).data == data
    assert [f for f, _ in _problems(_with(type="cost_estimate", data={**data, "calls": -1}))] == [
        "data.calls"
    ]
    nothing_left = _with(type="cost_estimate", data={**data, "remaining_usd": None})
    assert [f for f, _ in _problems(nothing_left)] == ["data.remaining_usd"]
    assert _problems(_with(type="cost_estimate", data={**data, "extra": 1})) == [
        ("data.extra", "unknown_key")
    ]


@pytest.mark.parametrize(
    ("kind", "data"),
    [
        (
            "artifact_stale",
            {"artifact_id": "code-v001", "path": "code/main.py", "changed": "method-v001"},
        ),
        ("artifact_reaccepted", {"artifact_id": "code-v001", "path": "code/main.py"}),
    ],
)
def test_staleness_events(kind: str, data: dict[str, str]) -> None:
    """M3-05 (ADR-0026): every key required, each non-empty text."""
    assert Event.from_json(json.dumps(_with(type=kind, data=data))).data == data
    for key in data:
        missing = {k: v for k, v in data.items() if k != key}
        assert [f for f, _ in _problems(_with(type=kind, data=missing))] == [f"data.{key}"]
        assert [f for f, _ in _problems(_with(type=kind, data={**data, key: ""}))] == [
            f"data.{key}"
        ]
    assert _problems(_with(type=kind, data={**data, "extra": "x"})) == [
        ("data.extra", "unknown_key")
    ]


@pytest.mark.parametrize("check", ["numeric_traceability", "human_review"])
def test_numeric_and_human_results_follow_the_claim_rules(check: str) -> None:
    data = {
        "check": check,
        "reference": "C001",
        "outcome": "contradicted",
        "reasons": "value_mismatch",
        "resolved_by": "k-000001",
    }
    assert Event.from_json(json.dumps(_with(type="verification_result", data=data))).data == data
    wrong = _with(type="verification_result", data={**data, "outcome": "wrong"})
    assert _problems(wrong) == [("data.outcome", "unknown_outcome")]
    made_up = _with(type="verification_result", data={**data, "reasons": "made_up"})
    assert _problems(made_up) == [("data.reasons", "unknown_reason")]


def test_a_model_call_may_record_its_output_limit() -> None:
    document = json.loads((FIXTURES / "valid" / "model_call.json").read_text(encoding="utf-8"))
    document["data"]["max_output_tokens"] = 4096
    event = Event.validate_document(document, "model_call.json")
    assert event.data["max_output_tokens"] == 4096


_RUN_STARTED = {"mode": "guided", "commits": True, "commit_check_reason": None}


def test_run_started_names_its_entry_and_first_stage() -> None:
    """M3-06: both may be absent, from before M3-06; an entry that cannot be inferred is null."""
    for more in (
        {},
        {"entry_stage": "ideation", "first_stage": "methodology"},
        {"entry_stage": None, "first_stage": "experiment"},
    ):
        data = {**_RUN_STARTED, **more}
        assert Event.from_json(json.dumps(_with(type="run_started", data=data))).data == data


@pytest.mark.parametrize(
    ("key", "value"),
    [("entry_stage", "analysis"), ("first_stage", "analysis"), ("first_stage", None)],
)
def test_run_started_refuses_what_is_not_a_stage(key: str, value: object) -> None:
    data = {**_RUN_STARTED, "entry_stage": "ideation", "first_stage": "methodology", key: value}
    assert _problems(_with(type="run_started", data=data)) == [(f"data.{key}", "unknown_stage")]


@pytest.mark.parametrize(
    ("kind", "data"),
    [
        (
            "file_supplied",
            {
                "path": "code/main.py",
                "content_hash": "sha256:" + "a" * 64,
                "open_stage": "implementation",
                "open_run": "e-000004",
            },
        ),
        (
            "file_kept",
            {
                "path": "code/main.py",
                "content_hash": "sha256:" + "a" * 64,
                "kept_path": ".utux/unrecorded/e-000004/code/main.py",
            },
        ),
    ],
)
def test_file_events(kind: str, data: dict[str, str]) -> None:
    """M3-06: every key required, the hash a content hash, the stage one of the six."""
    assert Event.from_json(json.dumps(_with(type=kind, data=data))).data == data
    for key in data:
        missing = {k: v for k, v in data.items() if k != key}
        assert [f for f, _ in _problems(_with(type=kind, data=missing))] == [f"data.{key}"]
        assert f"data.{key}" in {f for f, _ in _problems(_with(type=kind, data={**data, key: ""}))}
    assert _problems(_with(type=kind, data={**data, "content_hash": "abc"})) == [
        ("data.content_hash", "string_pattern_mismatch")
    ]
    if "open_stage" in data:
        assert _problems(_with(type=kind, data={**data, "open_stage": "analysis"})) == [
            ("data.open_stage", "unknown_stage")
        ]
