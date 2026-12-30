# S4: scope and conditions

RFC-001, step S4; M2-11. `utux.verification.scope.assess_scope` checks
whether a claim overreaches the passages that support it. It is composed
with the other steps in M2-14.

## What runs

S4 runs only on the pairs S3 labelled `entails` or `partial`; with none,
no model is called. A model fills one slot template for the claim and one
for each such passage. The prompt is `scope-slots@3`, the texts are passed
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

The model is asked for a relation only where both sides name something:
- **A dropped restriction:** a restriction the evidence has and the claim
  lacks (population or conditions) is `claim_broader` by rule in code. The
  model is not asked, and its relation cannot override it. The one exception
  is [a study description](#omitted-details).
- **One side only:** a restriction only the claim has, or an outcome the
  claim does not name, needs no relation and raises nothing.

A slot that needs a relation and has none, or has an unknown one, fails
the check. A relation for a slot that does not need one is ignored. A
relation for a slot that takes none, such as `magnitude`, is ignored and
counted in the pair's trace (`ignored_relations`), not a failure.
Relations never touch certainty, direction, study type or numbers, which
keep their fixed comparisons. The model never names a flag.

## The flags

| Flag | Severity | Raised when |
| --- | --- | --- |
| `direction_mismatch` | critical | One side increases and the other decreases |
| `causal_overreach` | critical | The claim is causal and the evidence observational. Controlled experiments and ablations support causal language (RFC-001 S4, amended 1 Dec 2026) |
| `magnitude_mismatch` | critical | A claim number matches no evidence number of its unit at the claim's shown precision, or matches only one of another kind (relative against absolute change, or points) |
| `overgeneralisation` | major | The relation of `population` or `conditions` is `claim_broader`, except for a detail that a study description leaves out |
| `metric_mismatch` | major | The relation of `outcome` is `different` |
| `certainty_escalation` | minor | Hedged evidence stated as established |
| `missing_comparator` | minor | The evidence has a comparator and the claim drops it |

Each flag carries the two slots that disagree, as the ledger's flag entry
holds them.

## Omitted details

"The study used nested cross-validation" leaves out the dataset, and says
nothing wrong. So a detail left out raises no `overgeneralisation` when the
claim only describes how a study was done (RFC-001 S4, amended 2026-12-30;
M3-20). A detail is left out when the claim's phrases of a slot are none, or
some of the passage's and no others. Code decides, on two conditions:

- **The slots state no finding.** There is no comparator, direction or causal
  wording. There is no outcome or number either, except a count: the outcome
  is "number of ..." samples, patients, features, folds, classifiers or the
  like, and each number is a whole one of them.
- **The claim's words agree.** The model can leave a finding out of its
  slots, as in "Logistic regression is the best classifier". So the claim
  must hold a verb of study design (`_DESIGN`) and no word of a finding
  (`_RESULT`): a comparison, a measure, a decimal or percentage, "all",
  "no", "found", "effective" and so on.

Whatever fails a condition is read as a finding and keeps the flag. A claim
with a phrase of its own that is broader keeps it too. No other flag changes.

**Limits.** The lists are closed, so some plain descriptions keep the flag.
The rule was written from the toy claims it helps, and dev v0 has no claim of
this kind. Gold v1 must confirm it.

## Numbers, in code

Two numbers match when their units agree and their values are equal after
rounding both to the claim's shown precision, half up. `%`, `percent` and
`per cent` count as one unit. Without numbers on both sides, no magnitude
flag is raised.

Every number the model puts in a template must occur in its text, the
claim or the passage. Otherwise the answer fails the check. A negative
number occurs where the text writes it with a minus sign, a hyphen or
U+2212 that does not follow a letter, digit or dot; so `-0.36` occurs in
"by -0.36" but not in "10-0.36". The size alone, `0.36`, occurs in both.

`scope-slots@3` (2026-12-26) adds two things to `@2`, from the dev traces
of the round 2 runs:
- Whole lists are compared: lists that share a phrase but differ in
  another still need a relation. Most missing relations were of this kind.
- The claim's magnitude holds only numbers written in the claim, never one
  from a passage or a computed difference. A value has a minus sign only
  where the text writes one.

## Answers that fail a check

Before the checks, a null list slot (`population`, `outcome`, `magnitude`,
`conditions`) is read as `[]` and a null `direction` as `none`. This changes
the form only; any other wrong value or type still fails. Each such reading
is counted per slot, across the answers S4 checked, in the step's
`normalised` field, which an evaluation trace keeps, so a run shows how
often the prompt still needs it (the maintainer's decision of 2026-12-20).

An answer is asked once more, with the problem named, if:
- it is not valid JSON or does not fit the template;
- a pair is missing or doubled;
- a slot that needs a relation has none, or an unknown one;
- a number is not in its text.

A second failure raises `ScopeAssessmentError`.

## Live test

`tests/integration/test_scope_conditions_live.py` checks two plain
overreaches with a real model, and prints the model's raw answers, which
are synthetic, when it fails:
- a claim that drops "in mice" and "may";
- a number changed from 12 to 30.

The maintainer runs it before merge, with `OPENROUTER_API_KEY` set and
optionally `UTUX_LIVE_SCOPE_MODEL` (rule 10 of the M2 plan).
