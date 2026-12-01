# S4: scope and conditions

RFC-001, step S4; M2-11. `utux.verification.scope.assess_scope` checks
whether a claim overreaches the passages that support it. It is composed
with the other steps in M2-14.

## What runs

S4 runs only on the pairs S3 labelled `entails` or `partial`; with none,
no model is called. A model fills one slot template for the claim and one
for each such passage. The prompt is `scope-slots@1`, the texts are passed
as data, and the request has temperature 0. A deterministic comparator,
`compare_slots`, then raises the flags. The model never raises a flag.

## The template

| Slot | Form |
| --- | --- |
| `population` | Restrictions on who or what: population, species, dataset, setting; a list of phrases |
| `method` | The method or intervention, or null |
| `comparator` | The baseline, or null |
| `outcome` | The outcomes or metrics; a list of phrases |
| `direction` | `increase`, `decrease`, `no_difference` or `none` |
| `magnitude` | Numbers, each with `value`, `unit`, `kind` (`absolute`, `relative`, `points`) and `shown`, the number as written |
| `conditions` | Further conditions, such as a dose; a list of phrases |
| `certainty` | `hedged` or `established` |
| `study_type` | `experimental`, `observational`, `review`, `other` or `none` |
| `causal` | Whether the text states causation |

Where the phrases of `population`, `conditions` or `outcome` differ between
the claim and a passage, ignoring case and extra spaces, the model picks a
relation for that slot from a fixed set (maintainer, PR #74 review):

| Relation | Meaning |
| --- | --- |
| `same` | They mean the same; only the wording differs ("adult mice" and "mice, adults") |
| `claim_broader` | The claim covers more than the passage |
| `claim_narrower` | The claim covers less than the passage |
| `different` | They are about different things |

A slot that differs without a relation, or with an unknown one, fails the
check. A relation for a slot that does not differ is ignored. The model
never names a flag.

## The flags

| Flag | Severity | Raised when |
| --- | --- | --- |
| `direction_mismatch` | critical | One side increases and the other decreases |
| `causal_overreach` | critical | The claim is causal and the evidence observational. Controlled experiments and ablations support causal language (RFC-001 S4, amended 1 Dec 2026) |
| `magnitude_mismatch` | critical | A claim number matches no evidence number of its unit at the claim's shown precision, or matches only one of another kind (relative against absolute change, or points) |
| `overgeneralisation` | major | The relation of `population` or `conditions` is `claim_broader` |
| `metric_mismatch` | major | The relation of `outcome` is `different` |
| `certainty_escalation` | minor | Hedged evidence stated as established |
| `missing_comparator` | minor | The evidence has a comparator and the claim drops it |

Each flag carries the two slots that disagree, as the ledger's flag entry
holds them.

## Numbers, in code

Two numbers match when their units agree and their values are equal after
rounding both to the claim's shown precision, half up. `%`, `percent` and
`per cent` count as one unit. Without numbers on both sides, no magnitude
flag is raised.

Every number the model puts in a template must occur in its text, the
claim or the passage. Otherwise the answer fails the check.

## Answers that fail a check

An answer is asked once more, with the problem named, if:
- it is not valid JSON or does not fit the template;
- a pair is missing or doubled;
- a slot differs without a relation, or a relation is unknown;
- a number is not in its text.

A second failure raises `ScopeAssessmentError`.

## Live test

`tests/integration/test_scope_conditions_live.py` checks two plain
overreaches with a real model:
- a claim that drops "in mice" and "may";
- a number changed from 12 to 30.

The maintainer runs it before merge, with `OPENROUTER_API_KEY` set and
optionally `UTUX_LIVE_SCOPE_MODEL` (rule 10 of the M2 plan).
