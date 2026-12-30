"""M3-10: the contract of `limits.json`."""

import json
from pathlib import Path

import pytest
from contract_checks import Row, check_invalid, check_round_trip, check_table, valid_paths
from pydantic import ValidationError

from utux.schemas.claim_limits import ClaimLimits, load_claim_limits

CONTRACT = "claim_limits"
INVALID: list[Row] = [
    ("two_limits_with_one_id.json", "limits", "duplicate_id"),
    ("scope_without_its_limit.json", "limits", "does_not_follow"),
    ("no_novelty_limit.json", "limits", "novelty_required"),
    ("unknown_kind.json", "limits.5.kind", "enum"),
    ("missing_supported_claim.json", "supported_claim", "missing"),
    ("scope_without_records.json", "scope.records", "too_short"),
    ("unknown_key.json", "novel", "unknown_key"),
]


def test_the_invalid_table_is_complete() -> None:
    check_table(CONTRACT, INVALID)


@pytest.mark.parametrize("row", INVALID, ids=lambda row: row[0])
def test_invalid(row: Row) -> None:
    check_invalid(CONTRACT, load_claim_limits, row)


@pytest.mark.parametrize("path", valid_paths(CONTRACT), ids=lambda path: path.name)
def test_round_trip(path: Path) -> None:
    check_round_trip(ClaimLimits, load_claim_limits, path)


def test_a_narrower_limit_needs_the_supported_claim() -> None:
    path = next(p for p in valid_paths(CONTRACT) if p.name == "full.json")
    document = json.loads(path.read_text(encoding="utf-8")) | {"supported_claim": None}
    with pytest.raises(ValidationError, match="narrower"):
        ClaimLimits.model_validate(document)
