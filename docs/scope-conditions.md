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

The prompt asks for the same phrase in both templates where the claim and
the passage state the same restriction, outcome or comparator. Code
compares phrases without case or extra spaces.

## The flags

| Flag | Severity | Raised when |
| --- | --- | --- |
| `direction_mismatch` | critical | One side increases and the other decreases |
| `causal_overreach` | critical | The claim is causal and the evidence observational. Controlled experiments and ablations support causal language (RFC-002, Pending for v0.1) |
| `magnitude_mismatch` | critical | A claim number matches no evidence number of its unit at the claim's shown precision, or matches only one of another kind (relative against absolute change, or points) |
| `overgeneralisation` | major | A restriction of the evidence (population, dataset or conditions) is missing from the claim |
| `metric_mismatch` | major | The claim names an outcome the evidence does not, when the evidence names outcomes |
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
- a number is not in its text.

A second failure raises `ScopeAssessmentError`.

## Live test

`tests/integration/test_scope_conditions_live.py` checks two plain
overreaches with a real model:
- a claim that drops "in mice" and "may";
- a number changed from 12 to 30.

The maintainer runs it before merge, with `OPENROUTER_API_KEY` set and
optionally `UTUX_LIVE_SCOPE_MODEL` (rule 10 of the M2 plan).
