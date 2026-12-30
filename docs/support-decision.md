# S6: the decision, the ledger and the trace

RFC-001 sections 4 to 7; M2-13. `utux.verification.decide` holds the rules
as pure functions, and `utux.verification.record` holds the ledger entry,
the trace, re-verification and the audit sample. M2-14 runs S1 to S6 and
writes them.

## One source: the order of evaluation

For each cited source, the first rule that matches ends it:

| Rule | Status | Human | Reasons |
| --- | --- | --- | --- |
| 1. Step failure | `insufficient_evidence` for `no_source`, `no_text`, `no_evidence_found`; `unverified` for `second_assessor_unavailable` | no | The failure |
| 2. Either assessor says `conflicting` | `insufficient_evidence` | yes | `conflict_within_source` |
| 3. A critical flag | `insufficient_evidence` | yes | The flags |
| 4. The agreement matrix of S3 by S5 (RFC-001 section 4) | As the cell says | When the cell says | `assessor_disagreement` where the two differ and the source is left `insufficient_evidence` |
| 5. A major flag | `verified` becomes `partially_supported` | | The flags |
| 5. A minor flag | No change | | The flags |

Flags never upgrade a status. A source with no second label, because S5
discarded its quote, is `second_assessor_unavailable`. RFC-001 section 5
was amended on 1 Dec 2026 for unchecked sources and failed references
(maintainer, PR #76 review).

## The claim: combining sources (RFC-001 section 5)

| Sources | Claim |
| --- | --- |
| None cited | `insufficient_evidence`, `no_source` |
| A cited reference failed the existence check (ADR-0016) | `unverified`, whatever else |
| Support (`verified` or `partially_supported`) beside `contradicted` | `insufficient_evidence`, `conflict_across_sources`, for a human |
| Support beside sources that could not be checked (`no_text`, `no_evidence_found`, `second_assessor_unavailable`) | The weakest supporting status, confidence at most `medium`; each unchecked source is listed with its reason, not as `citation_not_supporting` |
| Support beside unsettled sources | The weakest supporting status; each unsettled source gives `citation_not_supporting` |
| No support, and the second assessor was unavailable for a source | `unverified` |
| `contradicted` beside unsettled sources | `contradicted` |
| Unsettled only | `insufficient_evidence` |

A quantitative claim with any `degraded` evidence goes to a human with
`degraded_source_text`.

**Confidence:**
- `high`: a `verified` claim whose supporting sources are full text of
  `clean` or `good` quality, with no flag;
- `medium`: any other `verified` claim, for example one resting on an
  abstract, on degraded text, or with a minor flag;
- `low`: every other status.

## The ledger entry and the trace

**The ledger entry** has the fields of RFC-001 section 6.
- **Evidence:** each cited source with checked evidence gives one entry,
  carrying the quote that decides its primary label. Each source that could
  not be checked gives an `unchecked_source` entry with its source id and
  its step failure as `reason` (`unchecked_evidence`). For a `conflicting`
  source that is the contradicting passage. The quote is S2's checked
  quote in that passage, or else S3's checked sentence.
- **`verified_by`:** `support_check@2`. Version 2 has the rule for omitted
  details (M3-20), so a verdict of version 1 is checked again.
- **`claim_hash`:** the SHA-256 of the canonical JSON of the claim's text
  and its sorted source ids.

**The trace** of each check is written once, at
`verification/<claim_id>/<check_id>.json` (`VerificationTrace`). It holds:
- the inputs the verdict rests on: the protocol, the claim hash, the
  stored texts' hashes, the prompt versions and the model ids;
- every model call with its actor, prompt version, model id, raw output
  and retry reason, as `RecordingCaller` keeps them;
- the steps' outputs, such as retrieval results, filled slot templates,
  S5's families and the cause of an unavailable assessor;
- whether the claim was drawn for the audit.

## Re-verification (RFC-001 section 7)

A stored verdict is discarded, and the claim returns to `unverified`
(`discard_verdict`), when any of these changes:
- the claim's text or its sources (`claim_changed`);
- a stored source text (`source_text_changed`);
- the protocol (`protocol_changed`);
- the prompt version of any step (`prompt_changed`).

A change of model id alone keeps the verdict, and is reported
(`models_changed`).

## The audit sample

A `verified` claim goes to a human when a hash of its claim hash and its
check id falls under `verification.audit_share` (5% by default, from 0 to
1). The draw is fixed by those two values, so the same check always draws
the same way. The audit is recorded in the trace, not in `reasons`, as it
is no cause of the verdict.

## The `verification_result` event

There is one per claim, written in M2-14, with `check` `claim_support`:
- `reference`: the claim id;
- `outcome`: its status;
- `reasons`: its reason codes separated by single spaces, or null;
- `resolved_by`: the check id.

An unknown status or reason code is refused.

## Actors

The model steps log their calls as `agent:verifier-s1` to
`agent:verifier-s5`. S6, which is code, writes its event as `system:utux`.
