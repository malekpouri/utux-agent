"""M3-08: a source behind a stale artifact backs no verified claim (ADR-0026, item 2)."""

from pathlib import Path

import pytest
from test_support_check import (
    ALL,
    CITATIONS,
    SOURCE,
    _Caller,
    _ledger,
    _unit,
    project,
)

from utux.schemas.artifact_metadata import ArtifactMetadata, ArtifactState
from utux.schemas.claim_ledger import ClaimStatus, Reason
from utux.schemas.common import Stage
from utux.sources.store import read_source, write_source
from utux.verification.support import verify_units

__all__ = ["project"]


def _found_from(project: Path, *artifacts: str) -> None:
    stored = read_source(project, SOURCE)
    record = stored.record.model_copy(update={"found_from": artifacts})
    write_source(project, record, stored.text)


def _search(project: Path, state: ArtifactState) -> None:
    sidecar = ArtifactMetadata(
        schema_version=1,
        artifact_id="search-v001",
        path="sources/search/literature-search.json",
        stage=Stage.LITERATURE,
        created_by="agent:literature_reviewer",
        created_at="2026-12-29T10:00:00Z",
        input_artifacts=(),
        content_hash="sha256:" + "a" * 64,
        state=state,
    )
    path = project / ".utux" / "meta" / "search-v001.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(sidecar.to_json(), encoding="utf-8")


def _check(project: Path) -> tuple[ClaimStatus, tuple[Reason, ...], int]:
    caller = _Caller(ALL)
    verify_units(project, [_unit()], CITATIONS, caller)
    (entry,) = _ledger(project)
    return entry.status, entry.reasons, len(caller.calls)


@pytest.fixture
def stored(project: Path) -> Path:
    """The project of the support check's tests, with its source stored."""
    return project


def test_a_source_found_from_a_stale_search_backs_no_claim(stored: Path) -> None:
    _search(stored, ArtifactState.VALID)
    _found_from(stored, "search-v001")
    assert _check(stored)[0] is ClaimStatus.VERIFIED
    _search(stored, ArtifactState.STALE)
    status, reasons, calls = _check(stored)
    assert (status, reasons) == (ClaimStatus.UNVERIFIED, (Reason.STALE_EVIDENCE,))
    # Only S1 is asked; the verdict of the ledger is not reused.
    assert calls == 1


def test_a_reaccepted_search_lets_the_claim_be_checked_again(stored: Path) -> None:
    _search(stored, ArtifactState.STALE)
    _found_from(stored, "search-v001")
    assert _check(stored)[0] is ClaimStatus.UNVERIFIED
    _search(stored, ArtifactState.VALID)
    assert _check(stored)[0] is ClaimStatus.VERIFIED


def test_a_source_whose_search_has_no_record_is_in_doubt(stored: Path) -> None:
    # A literature stage that stopped halfway moved the source before the sidecar.
    _found_from(stored, "search-v001")
    status, reasons, _ = _check(stored)
    assert (status, reasons) == (ClaimStatus.UNVERIFIED, (Reason.EVIDENCE_IN_DOUBT,))


def test_a_source_a_person_cited_has_no_search_and_is_checked(stored: Path) -> None:
    assert read_source(stored, SOURCE).record.found_from == ()
    assert _check(stored)[0] is ClaimStatus.VERIFIED
