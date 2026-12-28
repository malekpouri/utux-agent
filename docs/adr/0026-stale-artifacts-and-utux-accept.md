# ADR-0026: Stale artifacts and `utux accept`

- Status: Accepted (maintainer, 2026-12-28)
- Date: 2026-12-28

## Context

"A user edits an upstream file after later stages ran ... The content hash
changes and every artifact built from the old version is marked `stale`.
Stale results cannot back a verified claim until the stage is re-run, or
the user explicitly re-accepts them, which is logged" (`docs/spec.md`,
section 7). M1 implemented marking only, when a new version is approved at
a gate, and left every other staleness rule to M3 (`docs/plan/M1.md`,
rule 3). The maintainer approved the command `utux accept` with the M3
plan on 2026-12-28.

## Decision

Accepted by the maintainer on 2026-12-28:

1. **Detection.** Every command that writes to a project compares each
   artifact's file with its current sidecar's hash before it acts, as
   setting changes are compared today. A changed file becomes a new
   version with a sidecar created by `human:<id>`. Every artifact built
   from the old version, directly or not, is marked `stale`, with one
   event per artifact.
2. **Stale evidence.** A result record from a stale run, or a source
   behind a stale artifact, backs no `verified` claim. The claim falls to
   `unverified` with the new reason `stale_evidence`, and
   `verification.md` lists it.
3. **`utux accept ARTIFACT_ID [DIR]`:**
   - re-accepts one stale artifact version, and with it nothing else;
   - takes the project lock;
   - sets the sidecar's state to `valid`;
   - logs an `artifact_reaccepted` event naming the person
     (`human:<id>`, as `utux review` records it) and the version.
4. **Re-running a stage** rebuilds its artifacts as new versions. The
   stale ones stay as they were, as a record.

## Alternatives rejected

- **Re-run automatically on any change.** It could spend the budget
  without the user's knowledge, and it hides what changed.
- **Accept by editing the sidecar by hand.** Nothing would be logged, and
  the specification asks for a logged re-acceptance.
- **Re-accept a whole chain at once.** One command could accept results
  the person never looked at.

## Consequences

- The ledger schema gains the reason `stale_evidence`, and the event log
  `artifact_reaccepted`, each with its documented keys and `utux validate`
  rule (M1 rule 1).
- `utux status` and `utux validate` list stale artifacts.
- A user who edits `method.md` after the experiment sees the results go
  stale, and must re-run or accept them before writing.

## Sources

- `docs/spec.md`, section 7.
- `docs/plan/M1.md`, rule 3.
- `docs/plan/M3.md`, M3-01 and M3-05 (approved 2026-12-28).
