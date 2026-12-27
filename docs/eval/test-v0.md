# The v0 test look: report (M2-19)

The one look at the end of M2 ran the verification protocol and its three
baselines on the `test` split of gold v0.1, after the `eval-protocol-v0.1`
lock. This page reports its result from the evaluation record alone
(`evaluation.json`). A test look keeps numbers only: no predictions, no
traces and no item ids, so this page holds none either.

The H3 thresholds are applied below to report whether each is met on v0.
H3 itself is decided on the v1 test split, in M4 (`docs/eval/protocol.md`,
section 4.1). The thresholds are not moved by this result.

## 1. Setup

- **Release:** `gold-v0.1.jsonl`, content hash
  `sha256:c9f648f90b8b8f4eae0e8a5f07be0dc62e9016f78dd5cb911be346d691c9c6fb`,
  `test` split: 210 claims, none ambiguous. Reference statuses: 80
  `verified`, 4 `partially_supported`, 81 `contradicted`, 45
  `insufficient_evidence`. 34 claims are perturbed and 176 public; 121 are
  biomedicine and 89 ML.
- **The look:** `v0-test/ev-0001`, started 2026-12-27T05:39:46Z. Earlier test
  looks: 0. `test-looks.jsonl` holds one line, with the same evaluation id,
  content hash, version and commit.
- **Code:** utux 0.1.0 at commit
  `1cc46b39134a8e9db6b7060ec282400e11515e94`, clean working tree.
- **Command:** `utux eval verify --split test --test-look`, all four
  configurations, three runs each, seed 20261216, 1000 bootstrap
  replicates.
- **Entry point:** gold claims enter the protocol at S2 with their sources
  from the release. S1 and end-to-end scoring wait for gold v1.
- **Models:** S2, S3 and S4 on `openai/gpt-4o-mini`; S5 on
  `anthropic/claude-haiku-5.5` in the full protocol and on
  `openai/gpt-4o-mini` in `same_model`; the single-model baseline on
  `openai/gpt-4o-mini`. Every request is limited to 4,096 output tokens.
- **Prompts:** `evidence-selection@2`, `semantic-agreement@2`,
  `scope-slots@3`, `independent-assessment@2`, `baseline-single@1`.
- **Retrieval:** `passages@1` with k = 8 for full texts; `tables@1`, at
  most 8,000 characters per table.
- **Reweighted false-verified rate:** not computable, since the release has
  no `system_generated` items.

These are the system as it stood at the end of tuning round 3 on dev
(`docs/plan/M2.md`, note of 2026-12-27). Protocol v0.1 does not freeze them;
the record fixes them for this look (section 5.2 of the protocol).

## 2. Results over three runs

Mean and range (lowest to highest) over the three runs of each
configuration.

| Metric | full | single_model | s1_s3 | same_model |
| --- | --- | --- | --- | --- |
| False-verified rate | 0.068 (0.067 to 0.071) | 0.279 (0.276 to 0.286) | 0.370 (0.360 to 0.385) | 0.196 (0.167 to 0.235) |
| Critical miss rate | 0 (0 to 0) | 0.148 (0.148 to 0.148) | 0.243 (0.222 to 0.272) | 0.016 (0.012 to 0.025) |
| Verified coverage | 0.171 (0.163 to 0.175) | 0.517 (0.500 to 0.525) | 0.596 (0.588 to 0.600) | 0.171 (0.163 to 0.188) |
| Macro-F1 of status | 0.243 (0.240 to 0.246) | 0.424 (0.416 to 0.429) | 0.330 (0.319 to 0.342) | 0.213 (0.210 to 0.217) |
| Review load | 0.262 (0.252 to 0.267) | 0.005 (0.005 to 0.005) | 0.017 (0.005 to 0.024) | 0.121 (0.119 to 0.124) |
| Failure rate | 0.084 (0.076 to 0.090) | 0.051 (0.048 to 0.057) | 0.070 (0.062 to 0.076) | 0.137 (0.129 to 0.143) |

## 3. Every metric with its intervals, per run

Each run's count, value, two-sided 95% exact interval (Clopper-Pearson) and
95% cluster bootstrap interval. The record holds the exact interval for the
two error rates, whose thresholds are stated on it. For coverage, review
load and failure rate the exact interval is computed here from the record's
counts, marked \*; their thresholds are judged on the point estimate. Macro-F1
has no exact interval. The record holds no bootstrap interval for the
failure rate. No bootstrap replicate was undefined in any run.

### False-verified rate (of claims marked `verified`)

| Configuration | Run | Count | Value | Exact 95% | Bootstrap 95% |
| --- | --- | --- | --- | --- | --- |
| full | 1 | 1/15 | 0.067 | 0.002 to 0.319 | 0 to 0.300 |
| full | 2 | 1/14 | 0.071 | 0.002 to 0.339 | 0 to 0.333 |
| full | 3 | 1/15 | 0.067 | 0.002 to 0.319 | 0 to 0.273 |
| single_model | 1 | 16/56 | 0.286 | 0.173 to 0.422 | 0.137 to 0.424 |
| single_model | 2 | 16/58 | 0.276 | 0.167 to 0.409 | 0.136 to 0.410 |
| single_model | 3 | 16/58 | 0.276 | 0.167 to 0.409 | 0.132 to 0.411 |
| s1_s3 | 1 | 30/78 | 0.385 | 0.277 to 0.502 | 0.284 to 0.481 |
| s1_s3 | 2 | 27/74 | 0.365 | 0.256 to 0.485 | 0.269 to 0.465 |
| s1_s3 | 3 | 27/75 | 0.360 | 0.252 to 0.479 | 0.268 to 0.463 |
| same_model | 1 | 4/17 | 0.235 | 0.068 to 0.499 | 0.059 to 0.471 |
| same_model | 2 | 3/16 | 0.188 | 0.040 to 0.456 | 0 to 0.545 |
| same_model | 3 | 3/18 | 0.167 | 0.036 to 0.414 | 0 to 0.364 |

### Critical miss rate (of reference-`contradicted` claims)

| Configuration | Run | Count | Value | Exact 95% | Bootstrap 95% |
| --- | --- | --- | --- | --- | --- |
| full | 1 | 0/81 | 0 | 0 to 0.045 | 0 to 0 |
| full | 2 | 0/81 | 0 | 0 to 0.045 | 0 to 0 |
| full | 3 | 0/81 | 0 | 0 to 0.045 | 0 to 0 |
| single_model | 1 | 12/81 | 0.148 | 0.079 to 0.244 | 0.061 to 0.247 |
| single_model | 2 | 12/81 | 0.148 | 0.079 to 0.244 | 0.061 to 0.247 |
| single_model | 3 | 12/81 | 0.148 | 0.079 to 0.244 | 0.061 to 0.247 |
| s1_s3 | 1 | 22/81 | 0.272 | 0.179 to 0.382 | 0.157 to 0.386 |
| s1_s3 | 2 | 18/81 | 0.222 | 0.137 to 0.328 | 0.141 to 0.307 |
| s1_s3 | 3 | 19/81 | 0.235 | 0.148 to 0.342 | 0.148 to 0.325 |
| same_model | 1 | 2/81 | 0.025 | 0.003 to 0.086 | 0 to 0.065 |
| same_model | 2 | 1/81 | 0.012 | 0.000 to 0.067 | 0 to 0.044 |
| same_model | 3 | 1/81 | 0.012 | 0.000 to 0.067 | 0 to 0.044 |

A bootstrap interval of [0, 0] means no resample can hold an error that was
never observed; the exact interval is the one that counts (RFC-002
section 8, step 4).

### Verified coverage (of reference-`verified` claims)

| Configuration | Run | Count | Value | Exact 95% | Bootstrap 95% |
| --- | --- | --- | --- | --- | --- |
| full | 1 | 14/80 | 0.175 | 0.099 to 0.276 \* | 0.053 to 0.294 |
| full | 2 | 13/80 | 0.163 | 0.089 to 0.262 \* | 0.057 to 0.265 |
| full | 3 | 14/80 | 0.175 | 0.099 to 0.276 \* | 0.076 to 0.267 |
| single_model | 1 | 40/80 | 0.500 | 0.386 to 0.614 \* | 0.382 to 0.609 |
| single_model | 2 | 42/80 | 0.525 | 0.410 to 0.638 \* | 0.407 to 0.636 |
| single_model | 3 | 42/80 | 0.525 | 0.410 to 0.638 \* | 0.403 to 0.636 |
| s1_s3 | 1 | 48/80 | 0.600 | 0.484 to 0.708 \* | 0.483 to 0.705 |
| s1_s3 | 2 | 47/80 | 0.588 | 0.472 to 0.697 \* | 0.470 to 0.694 |
| s1_s3 | 3 | 48/80 | 0.600 | 0.484 to 0.708 \* | 0.483 to 0.710 |
| same_model | 1 | 13/80 | 0.163 | 0.089 to 0.262 \* | 0.072 to 0.247 |
| same_model | 2 | 13/80 | 0.163 | 0.089 to 0.262 \* | 0.046 to 0.286 |
| same_model | 3 | 15/80 | 0.188 | 0.109 to 0.290 \* | 0.092 to 0.271 |

### Macro-F1 of status (all 210 claims, four statuses)

| Configuration | Run | Value | Bootstrap 95% |
| --- | --- | --- | --- |
| full | 1 | 0.243 | 0.182 to 0.297 |
| full | 2 | 0.246 | 0.195 to 0.294 |
| full | 3 | 0.240 | 0.185 to 0.295 |
| single_model | 1 | 0.416 | 0.349 to 0.483 |
| single_model | 2 | 0.427 | 0.361 to 0.494 |
| single_model | 3 | 0.429 | 0.363 to 0.495 |
| s1_s3 | 1 | 0.319 | 0.269 to 0.376 |
| s1_s3 | 2 | 0.330 | 0.278 to 0.388 |
| s1_s3 | 3 | 0.342 | 0.291 to 0.395 |
| same_model | 1 | 0.210 | 0.164 to 0.251 |
| same_model | 2 | 0.212 | 0.153 to 0.262 |
| same_model | 3 | 0.217 | 0.171 to 0.259 |

The F1 of `partially_supported` rests on 4 reference items, all of one type
(metric swap), so macro-F1 is noisy on v0 (protocol section 4.1, context).

### Review load (of all 210 claims)

| Configuration | Run | Count | Value | Exact 95% | Bootstrap 95% |
| --- | --- | --- | --- | --- | --- |
| full | 1 | 53/210 | 0.252 | 0.195 to 0.317 \* | 0.190 to 0.314 |
| full | 2 | 56/210 | 0.267 | 0.208 to 0.332 \* | 0.198 to 0.326 |
| full | 3 | 56/210 | 0.267 | 0.208 to 0.332 \* | 0.200 to 0.327 |
| single_model | 1 | 1/210 | 0.005 | 0.000 to 0.026 \* | 0 to 0.017 |
| single_model | 2 | 1/210 | 0.005 | 0.000 to 0.026 \* | 0 to 0.017 |
| single_model | 3 | 1/210 | 0.005 | 0.000 to 0.026 \* | 0 to 0.017 |
| s1_s3 | 1 | 5/210 | 0.024 | 0.008 to 0.055 \* | 0.005 to 0.049 |
| s1_s3 | 2 | 5/210 | 0.024 | 0.008 to 0.055 \* | 0.005 to 0.049 |
| s1_s3 | 3 | 1/210 | 0.005 | 0.000 to 0.026 \* | 0 to 0.017 |
| same_model | 1 | 25/210 | 0.119 | 0.079 to 0.171 \* | 0.072 to 0.170 |
| same_model | 2 | 25/210 | 0.119 | 0.079 to 0.171 \* | 0.074 to 0.169 |
| same_model | 3 | 26/210 | 0.124 | 0.083 to 0.176 \* | 0.082 to 0.174 |

The single-model baseline gives each source a status from a fixed table and
never flags a source for review. Its one claim per run in review comes from
combining the sources of a claim with more than one (RFC-001 section 5).
The pilot page's "0 by construction" (`docs/eval/pilot-v0.md`, section 8)
holds for single-source claims.

Of the claims the full protocol gave a wrong status (`unverified` is not
wrong), 52 of 130, 55 of 131 and 55 of 129 were sent to review.

### Failure rate (claims left `unverified`)

| Configuration | Run | Count | Value | Exact 95% | Reasons |
| --- | --- | --- | --- | --- | --- |
| full | 1 | 18/210 | 0.086 | 0.052 to 0.132 \* | S3 answer 12, S4 answer 6 |
| full | 2 | 16/210 | 0.076 | 0.044 to 0.121 \* | S3 answer 12, S4 answer 3, second assessor unavailable 1 |
| full | 3 | 19/210 | 0.090 | 0.055 to 0.138 \* | S3 answer 13, S4 answer 6 |
| single_model | 1 | 12/210 | 0.057 | 0.030 to 0.098 \* | baseline answer 12 |
| single_model | 2 | 10/210 | 0.048 | 0.023 to 0.086 \* | baseline answer 10 |
| single_model | 3 | 10/210 | 0.048 | 0.023 to 0.086 \* | baseline answer 10 |
| s1_s3 | 1 | 13/210 | 0.062 | 0.033 to 0.103 \* | S3 answer 13 |
| s1_s3 | 2 | 15/210 | 0.071 | 0.041 to 0.115 \* | S3 answer 15 |
| s1_s3 | 3 | 16/210 | 0.076 | 0.044 to 0.121 \* | S3 answer 15, S2 localisation 1 |
| same_model | 1 | 30/210 | 0.143 | 0.099 to 0.198 \* | S3 answer 14, second assessor unavailable 9, S4 answer 7 |
| same_model | 2 | 29/210 | 0.138 | 0.095 to 0.192 \* | S3 answer 12, second assessor unavailable 9, S4 answer 8 |
| same_model | 3 | 27/210 | 0.129 | 0.086 to 0.181 \* | S3 answer 16, second assessor unavailable 6, S4 answer 4, S2 localisation 1 |

### Steps and agreement

- **S2,** in every configuration that runs it: retrieval recall 142 of 142
  reference passages in every run; selection precision 0.59 to 0.62,
  selection recall 0.56 to 0.60; 0.89 to 0.91 of quotes passed their check.
- **Agreement of S3 and S5** (kappa): 0.166, 0.182 and 0.136 in the full
  protocol; 0.469, 0.435 and 0.424 in `same_model`, where both are the same
  model.
- **Label macro-F1 per pair** in the full protocol: S3 0.186, 0.183, 0.177;
  S5 0.324, 0.334, 0.319.
- **S4 scope flags,** on the 24 pairs scored on S4: micro-F1 0.111, 0.171,
  0.167.

## 4. The H3 thresholds on v0 (reported only)

A threshold is met only if all three runs meet it (protocol section 4.1).

| Metric | Locked target | full, runs 1 to 3 | Met on v0 |
| --- | --- | --- | --- |
| False-verified rate | at most 5%, upper end of the exact 95% interval at most 10% | 6.7%, 7.1%, 6.7%; upper ends 31.9%, 33.9%, 31.9% | no: neither condition |
| Critical miss rate | at most 2%, upper end at most 5% | 0/81 in each run; upper end 4.45% | **yes** |
| Verified coverage | at least 60% | 0.175, 0.163, 0.175 | no |
| Macro-F1 of status | at least 0.70 | 0.243, 0.246, 0.240 | no |
| Review load | at most 25% | 0.252, 0.267, 0.267 | no: above in every run |

One threshold of five is met on v0. H3 is decided on the v1 test split; this
result neither decides it nor moves a threshold.

### The perturbed subset

The 34 perturbed claims (7 reference-`verified`, 13 `contradicted`). On v0
the point-estimate conditions apply; the interval conditions are reported
and required from gold v1 on.

| Configuration | Run | False-verified | Critical miss | Coverage | Macro-F1 | Review load |
| --- | --- | --- | --- | --- | --- | --- |
| full | 1 | 1/4 | 0/13 | 3/7 | 0.408 | 9/34 |
| full | 2 | 1/3 | 0/13 | 2/7 | 0.366 | 11/34 |
| full | 3 | 1/3 | 0/13 | 2/7 | 0.367 | 10/34 |
| single_model | 1 | 5/9 | 1/13 | 4/7 | 0.361 | 0/34 |
| single_model | 2 | 5/9 | 1/13 | 4/7 | 0.369 | 0/34 |
| single_model | 3 | 5/9 | 1/13 | 4/7 | 0.392 | 0/34 |
| s1_s3 | 1 | 12/17 | 8/13 | 5/7 | 0.292 | 0/34 |
| s1_s3 | 2 | 9/13 | 4/13 | 4/7 | 0.316 | 0/34 |
| s1_s3 | 3 | 8/12 | 4/13 | 4/7 | 0.328 | 0/34 |
| same_model | 1 | 2/4 | 0/13 | 2/7 | 0.299 | 4/34 |
| same_model | 2 | 2/5 | 0/13 | 3/7 | 0.322 | 3/34 |
| same_model | 3 | 2/4 | 0/13 | 2/7 | 0.283 | 5/34 |

For the full protocol on the subset, only the critical miss rate meets its
point condition (0 of 13 in each run; exact upper end 24.7%, reported).
The false-verified rate (1 of 3 or 4), coverage (2 or 3 of 7), macro-F1
(0.37 to 0.41) and review load (0.26 to 0.32) do not.

## 5. The single false-verified claim per run

The full protocol marked one claim `verified` against a reference status
that is not `verified` in each run: 1 of 15, 1 of 14 and 1 of 15. The
record's breakdowns place it, in every run, among the perturbed claims, in
biomedicine, with abstract evidence. Whether it is the same claim in the
three runs, and which reference status it has, the record does not say.

It is recorded here and not examined. A test look keeps no predictions and
no traces, by design (RFC-002 section 6: test runs return only metrics), so
no one can look at the claim without breaking that rule. A cause, if there
is one to find, has to be found on dev or on v1's dev split.

## 6. From dev to test

The full protocol on dev after tuning round 3 (`v0-pilot/ev-0004`, three
runs, 90 claims) and on test (this look, 210 claims), mean and range:

| Metric | dev, ev-0004 | test, ev-0001 |
| --- | --- | --- |
| Verified coverage | 0.256 (0.233 to 0.267) | 0.171 (0.163 to 0.175) |
| False-verified | 0 of 8, 7, 8 | 1 of 15, 14, 15 |
| Critical miss | 0 of 39 in each run | 0 of 81 in each run |
| Macro-F1 of status | 0.248 (0.242 to 0.253) | 0.243 (0.240 to 0.246) |
| Review load | 0.311 (0.300 to 0.322) | 0.262 (0.252 to 0.267) |
| Failure rate | 0.078 (0.044 to 0.100) | 0.084 (0.076 to 0.090) |

- **Coverage fell from 0.26 to 0.17.** That is the expected effect of tuning
  on dev: three rounds of changes (fixes to tables, the S4 sign and the
  scope prompt) were each chosen because they raised dev coverage, so dev
  scores are optimistic, as each tuning note in the plan says. The dev
  counts are also small (30 reference-`verified` claims per run; the exact
  interval of 8 of 30 runs from 0.12 to 0.46), so part of the gap may be
  sampling alone. The record cannot separate the two.
- **The first false-verified errors** appear on test, one per run, where dev
  had none on 7 or 8 verified claims. A rate of zero on 7 or 8 claims never
  excluded one error in fifteen.
- **Critical miss held at zero** on more than twice as many contradicted
  claims.
- **Review load fell** from 0.31 to 0.26, still above 25%. Macro-F1 and the
  failure rate barely moved.

## 7. Safety against the baselines and same_model

Exact McNemar test per run on whether each claim's status matches the
reference. `b` counts claims the full protocol got right and the other
configuration got wrong; `c` the reverse.

| Configuration | Run 1: b, c, p | Run 2: b, c, p | Run 3: b, c, p |
| --- | --- | --- | --- |
| single_model | 15, 47, 0.00006 | 17, 51, 0.00004 | 16, 52, 0.00001 |
| s1_s3 | 9, 35, 0.0001 | 12, 38, 0.0003 | 9, 37, 0.00004 |
| same_model | 16, 7, 0.093 | 16, 6, 0.052 | 16, 8, 0.152 |

- **On exact status** both baselines beat the full protocol in every run,
  as on dev: they mark many reference-`verified` claims `verified` that the
  full protocol does not.
- **On safety** the order is reversed. The single-model baseline marks
  `verified` wrongly 28% of the time and misses 12 of 81 contradictions
  (14.8%) in every run; `s1_s3` 36% to 39% and 18 to 22 of 81. Each makes one
  model judgement per pair with nothing to check it. The full protocol
  misses none of the 81 and is wrong on 1 of 14 or 15 verified claims.
- **`same_model`** shows what an independent second assessor adds. With S5
  on S3's model it has the full protocol's coverage (0.16 to 0.19) but 3 or
  4 false-verified claims per run (0.17 to 0.24) and 1 or 2 critical misses
  (0.012 to 0.025). The full protocol gets 16 claims right that `same_model`
  gets wrong in every run, against 6 to 8 the other way; the difference is
  not significant at 0.05 in any run (p 0.05 to 0.15). Its two assessors
  agree more (kappa about 0.44 against 0.16), and the agreement is the
  shared model's, not the evidence's.
- The full protocol is safe on v0 mostly because it rarely says `verified`
  (14 or 15 of 210 claims), not because it is shown to be precise: the
  upper end of its false-verified interval is about a third.

The paired cluster bootstrap of cost and model time per claim, the other
configuration minus the full protocol (95% interval). Each value is the
mean of the three runs' estimates; each interval runs from the lowest lower
end to the highest upper end over the three runs.

| Configuration | Cost per claim, USD | Model time per claim, s |
| --- | --- | --- |
| single_model | about −0.00074 (−0.00083 to −0.00064) | about −9.0 (−10.9 to −7.4) |
| s1_s3 | about −0.00048 (−0.00055 to −0.00041) | about −5.9 (−7.5 to −4.7) |
| same_model | about −0.00014 (−0.00021 to −0.00009) | about −2.1 (−3.1 to −1.3) |

Every cost and time interval excludes zero in every run: each baseline is
cheaper and faster than the full protocol.

## 8. Cost

| Configuration | Calls per run | Cost per run, USD | Per claim, USD |
| --- | --- | --- | --- |
| full | 661 to 667 | 0.190 to 0.191 | about 0.00091 |
| single_model | 236 to 238 | 0.034 to 0.036 | about 0.00017 |
| s1_s3 | 389 to 390 | 0.090 to 0.091 | about 0.00043 |
| same_model | 646 to 664 | 0.158 to 0.162 | about 0.00076 |

The look cost $1.43 for 12 runs, every call priced (no unknown-cost call).
The estimate before it was $1.62 (6,960 calls; upper bound $3.23), priced
from past calls in `v0-test` and `v0-pilot`, against a budget of $3.

## 9. Limitations

Beside those of gold v0 itself (`docs/eval/gold-v0-strategy.md`) and of the
pilot (`docs/eval/pilot-v0.md`, section 8):

- **One look, one split.** v0 test holds 210 claims, 80 of them
  reference-`verified`; the full protocol's error rates rest on 14 or 15
  verified claims and 81 contradicted ones.
- **The perturbed subset is small** (34 claims, 7 verified, 13
  contradicted): its interval conditions cannot be met on v0.
- **The false-verified claim is not examined,** by design (section 5).
- **S1 is not scored;** gold claims enter at S2.
- **The system was tuned on dev** for three rounds before this look.
