"""A person's verdict on a claim: `utux review` (M2-16, RFC-001 section 4).

The person sets the claim's final status. The entry keeps the machine's
verdict beside it in `human` (RFC-001 section 4, `docs/claim-ledger.md`):

- `status` becomes the decision, and the reviewer joins `verified_by` as
  `human:<id>`, after the machine's checks;
- `confidence` stays the machine's when the decision is the machine's
  status, and is `low` otherwise: a review never raises the confidence that
  the checked evidence gave;
- a second review replaces the first decision and reviewer, and the machine
  verdict stays the one the machine set.

One `verification_result` event records the review, with the check
`human_review` and the person as actor.
"""

import re
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from utux.errors import ClaimReviewError
from utux.events.log import EventLog
from utux.schemas.claim_ledger import (
    STATUSES_THAT_REST_ON_EVIDENCE,
    ClaimLedgerEntry,
    ClaimStatus,
    Confidence,
    HumanReview,
)
from utux.schemas.event import HUMAN_REVIEW, EventStatus, EventType, NewEvent
from utux.verification.support import read_ledger, reasons_text, write_ledger
from utux.workspace.layout import EVENT_LOG_FILE
from utux.workspace.staleness import detect_edits
from utux.workspace.writer import writing_command

_PERSON = re.compile(r"^[a-z0-9][a-z0-9_.-]*$")


def _now() -> datetime:
    return datetime.now(UTC)


def review_claim(
    project: Path,
    claim_id: str,
    decision: ClaimStatus,
    *,
    note: str | None,
    person: str,
    clock: Callable[[], datetime] = _now,
) -> ClaimLedgerEntry:
    """Record a person's verdict on a claim, under the project lock.

    Raises:
        ClaimReviewError: The claim is not in the ledger, the person's id is
            not a valid id, the decision needs evidence and there is none, or
            it is a verdict on a claim that no check has read.
        ProjectLockedError: Another command holds the project lock.
    """
    person = person.strip().lower()
    if not _PERSON.match(person):
        raise ClaimReviewError(
            f"{person!r} is not a valid id: use lowercase letters, digits, '.', '_' and '-'"
        )
    reviewer = f"human:{person}"
    with writing_command(project, "review"):
        detect_edits(project)
        ledger = read_ledger(project)
        entry = ledger.get(claim_id)
        if entry is None:
            raise ClaimReviewError(f"there is no claim {claim_id} in the claim ledger")
        if decision in STATUSES_THAT_REST_ON_EVIDENCE and not entry.evidence:
            raise ClaimReviewError(
                f"{claim_id} has no evidence in the ledger, so it cannot be {decision.value}; "
                "decide unverified or insufficient_evidence, or cite a source with a text"
            )
        if decision is not ClaimStatus.UNVERIFIED and entry.check_id is None:
            raise ClaimReviewError(
                f"{claim_id} was never checked ({reasons_text(entry)}), so it cannot be "
                f"{decision.value}; check it first, with verification.enabled true"
            )
        if entry.human is not None:
            machine_status = entry.human.machine_status
            machine_confidence = entry.human.machine_confidence
        else:
            machine_status, machine_confidence = entry.status, entry.confidence
        confidence = machine_confidence if decision is machine_status else Confidence.LOW
        checks = tuple(v for v in entry.verified_by if not v.startswith("human:"))
        reviewed = entry.model_copy(
            update={
                "status": decision,
                "confidence": confidence,
                "verified_by": (*checks, reviewer),
                "human": HumanReview(
                    reviewer=reviewer,
                    decision=decision,
                    note=note.strip() if note and note.strip() else None,
                    reviewed_at=clock().astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    machine_status=machine_status,
                    machine_confidence=machine_confidence,
                ),
            }
        )
        # Validated as a whole, as the ledger's rules apply across fields.
        reviewed = ClaimLedgerEntry.model_validate(reviewed.model_dump())
        ledger[claim_id] = reviewed
        write_ledger(project, ledger)
        EventLog(project / EVENT_LOG_FILE).append(
            NewEvent(
                actor=reviewer,
                type=EventType.VERIFICATION_RESULT,
                status=EventStatus.OK,
                data={
                    "check": HUMAN_REVIEW,
                    "reference": claim_id,
                    "outcome": decision.value,
                    "reasons": None,
                    "resolved_by": reviewer,
                },
            )
        )
    return reviewed
