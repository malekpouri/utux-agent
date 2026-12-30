# The support check, end to end

M2-14. `utux.verification.support.verify_units(project, units, citations,
caller)` runs S1 to S6 (RFC-001) on each text unit and records the run.
`utux verify` (M2-16) and the pilot call it under the project lock.

## Routing

Each step is a role. Its tier is `models.roles.<role>` in `utux.yaml`, or
else the default; the tier's model comes from `models.tiers`.

| Role | Step | Default tier |
| --- | --- | --- |
| `verifier_s1` | S1, claims | light |
| `verifier_s2` | S2, evidence | light |
| `verifier_s3` | S3, agreement | standard |
| `verifier_s4` | S4, scope | standard |
| `verifier_s5` | S5, independent assessment | strong |

The family check of ADR-0021 runs on the models resolved for S3 and S5. The
run refuses to start if they share a family, or if a role's tier has no
model.

## What a run does

**S1 first.** Each unit's claims come from S1, and each claim then goes
through S2 to S6. Every model call goes through the project's logged
caller, with the step's actor (`agent:verifier-s1` to `agent:verifier-s5`),
its prompt version and the run's id, so the data policy and the budget
stop apply.

**Early exit and the cache:**
- **Early exit:** a claim whose cited sources have no stored text, or no
  candidate passage after S2, goes straight to S6; S3 to S5 do not run.
- **The cache:** a claim whose inputs are those of its stored verdict is
  not checked again (RFC-001 section 7). The inputs are its text, its
  sources, their stored texts and the prompt versions. A change of model
  id alone does not discard a verdict. A re-check keeps the claim's id.

**Stale sources (M3-08, ADR-0026).** A source that the literature review found
names the idea and search versions it was found from
([Stale sources](literature-review.md#stale-sources)). A claim that cites one
whose version is stale is `unverified` with the reason `stale_evidence`, and
one whose version has no sidecar, because a stage stopped halfway, is
`unverified` with `evidence_in_doubt`. S2 to S5 do not run for it, an earlier
verdict is not reused, and once the version is valid again the claim is
checked anew.

**Retracted works (ADR-0016).** A claim that cites a retracted work goes through
S1 to S6 like any other, so that its evidence is kept. Its status is then
`unverified` with `retracted_source` beside S6's reasons, and it waits for a
person. The trace holds S6's own verdict and, under `steps.retraction`, the
one recorded. A person's decision is kept by later runs for as long as the claim's
inputs and the retraction stay the same.

**Nothing partial.** A unit's traces are written to
`.utux/staging/verify/`, then moved into `verification/` only when the
whole unit is done. The ledger is then rewritten at once, atomically, and
one `verification_result` event per checked claim follows. A crash or a
budget stop in the middle of a unit leaves no trace and no ledger entry of
it, and the next run starts from an empty staging area.

## What was not checked

These make the run's result `incomplete`, never presented as fully
verified:
- **A text unit** S1 cannot read twice (`claim_extraction_failed`, or
  `output_limit_reached` when the second answer was cut off), or one
  citing a key the bibliography lacks (`unknown_citation_key`). It is
  listed in the run's record, with an `error` event, the statement, and what
  was wrong with each of S1's answers. Nothing of it is in the ledger, and an
  earlier verdict on it is removed, so nothing can be written from it.
- **A claim** whose step failed. It stays `unverified`, with the reason
  `check_failed`, and the next run checks it again.
- **A budget stop** (`budget_exhausted`) or another refused call. It ends
  the run, and the rest of the units are listed as not checked.

The summary (`VerificationRun.summary_lines`) states first how many text
units and claims were not checked.

**Nothing of this is silent** (maintainer, 2026-12-30). `unchecked(project)`
lists every statement and claim that is still not checked, the scope checks
that failed (`scope_not_checked`) included. `utux run`, `utux status`, `utux
verify` and `verification.md` name each with its reason. A statement stays on
the list until a run reads it or it leaves its file.

## A statement that is read again

S1 may split or word a statement differently each time. The claims of the
latest reading replace the earlier ones, in `utux run` and in `utux verify`
(M3-10). A claim's trace names its statement (`statement`), so an edit that
moves it does no harm. When a whole file is checked, the claims of a statement
that has left it go too.

A person's review of a replaced claim is kept
([the claim ledger](claim-ledger.md#reviews-that-no-longer-stand)). It never
moves to the new wording, which gets its own check. If the old wording comes
back, and its sources, prompts and protocol are the same, the review stands
again.

## The run's record

`verification/runs/<run_id>.json` (`VerificationRun`) holds:
- each role's tier and model;
- S5's independence: both models, both families and how each was found;
- the units checked and not checked;
- the claims checked, cached and not checked;
- the result, and what stopped the run, if anything.
