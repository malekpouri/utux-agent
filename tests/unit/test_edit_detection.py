"""M3-05 follow-up: `utux verify`, `review` and `accept` detect hand edits first.

ADR-0026 item 1 (maintainer, 2026-12-28): every command that writes to a
project records a changed artifact as a new version and marks what was built
from it stale, skipping the paths of open approval requests. The artifacts,
the records and the person `jane` are synthetic.
"""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from utux.events.log import EventLog
from utux.schemas.artifact_metadata import ArtifactState, load_artifact_metadata
from utux.schemas.claim_ledger import ClaimLedgerEntry, ClaimStatus
from utux.schemas.event import EventType
from utux.schemas.project_config import DataPolicy
from utux.schemas.result_record import ResultRecord
from utux.verification.review import review_claim
from utux.verification.verify import verify_project
from utux.workspace.hashing import hash_file
from utux.workspace.project import init_project
from utux.workspace.staleness import accept_artifact

CHAIN = (
    ("method-v001", "method.md", "methodology", []),
    ("code-v001", "code/main.py", "implementation", ["method-v001"]),
    ("metrics-v001", "runs/r001/outputs/metrics.json", "experiment", ["code-v001"]),
)
RESULTS = "# Results\n\nLogistic regression reached 0.95 [R0001] under cross-validation.\n"


class _NoCalls:
    """A caller for a check of numbers only: no model is asked."""

    def call(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("no model call is expected")


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    config = tmp_path / "synthetic.gitconfig"
    config.write_text(
        "[user]\n\tname = Synthetic Person\n\temail = person@example.org\n", encoding="utf-8"
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    project = init_project(
        tmp_path / "p",
        budget_usd=1,
        data_policy=DataPolicy.LOCAL_ONLY,
        clock=lambda: datetime(2026, 12, 28, 9, 0, tzinfo=UTC),
    )
    meta = project / ".utux" / "meta"
    for artifact_id, path, stage, inputs in CHAIN:
        (project / path).parent.mkdir(parents=True, exist_ok=True)
        (project / path).write_text(f"synthetic {artifact_id}\n", encoding="utf-8")
        sidecar = {
            "artifact_id": artifact_id,
            "path": path,
            "stage": stage,
            "schema_version": 1,
            "created_by": "system:utux",
            "created_at": "2026-12-28T09:00:00Z",
            "input_artifacts": inputs,
            "content_hash": hash_file(project / path),
            "state": "valid",
        }
        (meta / f"{artifact_id}.json").write_text(json.dumps(sidecar), encoding="utf-8")
    record = ResultRecord(
        schema_version=1,
        id="R0001",
        metric="accuracy",
        value=0.9512,
        unit="score",
        dataset="synthetic_data",
        model="logistic_regression",
        split="cv5",
        run_id="r001",
        source="runs/r001/outputs/metrics.json",
        tolerance=0.005,
    )
    (project / "results.jsonl").write_text(record.to_json_line(), encoding="utf-8")
    (project / "results.md").write_text(RESULTS, encoding="utf-8")
    return project


def _state(project: Path, artifact_id: str) -> ArtifactState:
    return load_artifact_metadata(project / ".utux" / "meta" / f"{artifact_id}.json").state


def _edited_by(project: Path, artifact_id: str) -> str:
    return load_artifact_metadata(project / ".utux" / "meta" / f"{artifact_id}.json").created_by


def _edit_method(project: Path) -> None:
    (project / "method.md").write_text("synthetic method, edited by hand\n", encoding="utf-8")


def _ledger(project: Path) -> list[ClaimLedgerEntry]:
    lines = (project / "claims.jsonl").read_text(encoding="utf-8").splitlines()
    return [ClaimLedgerEntry.from_json(line, "ledger") for line in lines]


def _verify(project: Path) -> None:
    verify_project(project, _NoCalls(), {}, clock=lambda: datetime(2026, 12, 28, 10, tzinfo=UTC))  # type: ignore[arg-type]


def test_verify_records_an_edit_first_so_its_evidence_is_stale(project: Path) -> None:
    _edit_method(project)
    _verify(project)
    assert _edited_by(project, "method-v002") == "human:unknown"
    assert _state(project, "code-v001") is ArtifactState.STALE
    assert _state(project, "metrics-v001") is ArtifactState.STALE
    (claim,) = _ledger(project)
    assert claim.status is ClaimStatus.UNVERIFIED
    assert [r.value for r in claim.reasons] == ["stale_evidence"]


def test_verify_over_unchanged_files_records_nothing(project: Path) -> None:
    _verify(project)
    assert not (project / ".utux" / "meta" / "method-v002.json").exists()
    (claim,) = _ledger(project)
    assert claim.status is ClaimStatus.VERIFIED


def test_review_records_an_edit_first(project: Path) -> None:
    _verify(project)
    _edit_method(project)
    review_claim(project, "C001", ClaimStatus.VERIFIED, note=None, person="jane")
    assert _edited_by(project, "method-v002") == "human:unknown"
    assert _state(project, "code-v001") is ArtifactState.STALE


def test_accept_records_an_edit_first_and_then_accepts(project: Path) -> None:
    # The edit makes code-v001 stale inside the same lock, so it can be accepted at once.
    _edit_method(project)
    accept_artifact(project, "code-v001", person="jane")
    assert _edited_by(project, "method-v002") == "human:unknown"
    assert _state(project, "code-v001") is ArtifactState.VALID
    assert _state(project, "metrics-v001") is ArtifactState.STALE
    kinds = [e.type for e in EventLog(project / "events.jsonl")]
    assert kinds.index(EventType.ARTIFACT_STALE) < kinds.index(EventType.ARTIFACT_REACCEPTED)
