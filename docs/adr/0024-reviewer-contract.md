# ADR-0024: The reviewer contract

- Status: Accepted (maintainer, 2026-12-28)
- Date: 2026-12-28

## Context

The reviewer is internal in v1, with the contract
`review(paper, code, ledger) -> issues`. v1 has a single independent
reviewer and a three-reviewer panel (`docs/spec.md`, section 5). The
reviewer:

- runs on a different model from the writer;
- sees only the paper, the code and the ledger, not the generation
  history;
- re-fetches evidence itself instead of trusting stored passages
  (section 8).

Review findings are routed back to the stage that caused them. A wrong
number goes back to stage 5, not to the writer; each loop has a retry cap
and a budget cap (section 4). The pack's rubric asks for contrary evidence
and alternative explanations (section 14). Reviewer agents are tested on
manuscripts with planted errors (section 11).

## Decision

Accepted by the maintainer on 2026-12-28:

1. **The contract.** `Reviewer` in `src/utux/interfaces/` with
   `review(paper, code, ledger) -> ReviewReport`. Each issue has:
   - a type from a closed list;
   - a location: a file and span, or a claim id;
   - its evidence: a quote with its source id, or a result record id;
   - a severity: `blocking` or `advisory`.
2. **The stage of each issue type is fixed in code, not chosen by the
   model:**

   | Issue type | Routes to |
   | --- | --- |
   | `wrong_number`, `number_context` | stage 5, experiment |
   | `method_flaw`, `test_set_leakage` | stage 3, methodology |
   | `code_defect` | stage 4, implementation |
   | `unsupported_literature`, `missing_contrary_evidence` | stage 2, literature review |
   | `unsupported_claim`, `writing` | stage 6, writing |

3. **Independence in code.** The writer's and the reviewer's models are of
   different families by the rule of ADR-0021 (declared, then the vendor
   prefix). A same or unknown family refuses the run before any call. The
   family check covers only the two pairs the documents name: the writer
   and the reviewer, and S3 and S5 (ADR-0021); other roles, such as the
   idea critic, are not checked. The reviewer gets only the paper, the
   code, the ledger and the pack's literature sources; it fetches its
   evidence through those sources and never reads `sources/` or the event
   log.
4. **What decides.** A `blocking` issue routes the run back within the
   retry cap, logged as a `route_back` event. The model's issues never set
   a claim's status; a finding about a claim sends it to human review at
   the final gate.
5. **One reviewer in M3.** The panel and the meta-reviewer come later.

## Alternatives rejected

- **The model names the stage to route to.** Simpler prompts, but a wrong
  route would send a wrong number to the writer, which section 4 rules out.
- **The reviewer reads the stored passages.** Cheaper, but section 8 asks
  it to re-fetch, so that a wrong stored passage is caught.
- **Free-text issues.** Nothing could be routed or scored.

## Consequences

- `review.md` is rendered from the report; its schema has a valid and an
  invalid fixture, and a conformance suite.
- The closed list of issue types is versioned. A new type needs a new
  version and its route.
- Planted-error tests cover one issue type each (M3-13). Their detection
  and false-alarm rates are scored in M4.

## Sources

- `docs/spec.md`, sections 4, 5, 8, 9, 11 and 14.
- ADR-0021.
