"""M3-08: the contract of `sources/search/literature-search.json`."""

from pathlib import Path

import pytest
from contract_checks import Row, check_invalid, check_round_trip, check_table, valid_paths

from utux.schemas.literature_search import LiteratureSearch, load_literature_search

CONTRACT = "literature_search"
INVALID: list[Row] = [
    ("data_stated_without_quote.json", "works.0.judgement.data_quote", "required_with_data"),
    ("same_question_without_quote.json", "works.0.judgement.question_quote", "required_when_same"),
    ("retracted_work_with_a_mark.json", "works.5.may_be_close", "not_allowed_here"),
    ("unread_work_without_mark.json", "works.5.may_be_close", "required_when_unread"),
    ("failed_search_without_reason.json", "searches.1.reason", "required_for_failure"),
    ("narrower_without_claim.json", "feasibility.supported_claim", "required_with_narrower"),
    ("missing_idea_artifact.json", "idea_artifact", "missing"),
    ("read_work_without_judgement.json", "works.0.judgement", "required_when_read"),
    ("score_does_not_follow.json", "score", "does_not_follow"),
    ("unknown_key.json", "novel", "unknown_key"),
    ("unknown_verdict.json", "verdict", "enum"),
    ("verdict_does_not_follow.json", "verdict", "does_not_follow"),
]


def test_the_invalid_table_is_complete() -> None:
    check_table(CONTRACT, INVALID)


@pytest.mark.parametrize("row", INVALID, ids=lambda row: row[0])
def test_invalid(row: Row) -> None:
    check_invalid(CONTRACT, load_literature_search, row)


@pytest.mark.parametrize("path", valid_paths(CONTRACT), ids=lambda path: path.name)
def test_round_trip(path: Path) -> None:
    check_round_trip(LiteratureSearch, load_literature_search, path)
