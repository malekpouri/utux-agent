# The model-sensitivity study on gold v0 (dev)

Does a stronger model raise the verified coverage of the full protocol? The
study was designed, with its decision rule, on 2026-12-27, before any run
(`docs/plan/M2.md`, notes). It ran on the dev split of gold v0 only; no test
look was made. The maintainer ran it; this page reports it from the
evaluation records and the dev runs' predictions. Counts only: no claim,
source or label text.

## Setup

- **Release:** gold v0.1, dev split: 90 claims, of which 30 are
  reference-verified and 39 reference-contradicted.
- **Code:** utux 0.1.0 at commit 3ad2a08, clean tree. Prompts
  `evidence-selection@2`, `semantic-agreement@2`, `scope-slots@3` and
  `independent-assessment@2`; the table view `tables@1`.
- **Configuration:** the full protocol, three runs per arm. S2 was on
  `openai/gpt-4o-mini` in every arm.
- **Output limits** (`models.output_limits`): 25,000 for
  `openai/gpt-6.2-sol` and `anthropic/claude-sonnet-5.6`, and 4,096 for
  `openai/gpt-4o-mini` and `anthropic/claude-haiku-5.5`. No answer was cut
  off and no call failed.
- **Data collection:** every OpenRouter request denied it.
- **Determinism:** neither new model, nor Haiku 5.5, takes `temperature`,
  so those steps ran at the model's default and the runs are not
  deterministic.
- **Baseline:** `v0-pilot/ev-0004`, with S3 and S4 on `openai/gpt-4o-mini`
  and S5 on `anthropic/claude-haiku-5.5`. Each arm's run i is paired with
  the baseline's run i.

| Arm | S3 and S4 | S5 | Evaluations |
| --- | --- | --- | --- |
| A | `openai/gpt-4o-mini` | `anthropic/claude-sonnet-5.6` | `v0-models/ev-0003` |
| B | `openai/gpt-6.2-sol` | `anthropic/claude-haiku-5.5` | `v0-models/ev-0004` |
| C | `openai/gpt-6.2-sol` | `anthropic/claude-sonnet-5.6` | `v0-models/ev-0001` run 1, `ev-0002` runs 1 and 2 |

## Decision rule (fixed on 2026-12-27)

An arm shows that the models limit coverage if all three of these hold:

- its coverage is above the baseline's in all three runs;
- the exact McNemar p on coverage is below 0.05 in at least two runs;
- it has no critical miss.

A gain that misses the p condition is inconclusive. With 30 claims, about
6 gains and no loss are needed.

## Results

The intervals are exact binomial 95% intervals.

### Coverage (of 30 reference-verified claims)

| Run | Baseline | A | B | C |
| --- | --- | --- | --- | --- |
| 1 | 8 | 10 (0.17 to 0.53) | 4 (0.04 to 0.31) | 4 (0.04 to 0.31) |
| 2 | 7 | 9 (0.15 to 0.49) | 4 (0.04 to 0.31) | 4 (0.04 to 0.31) |
| 3 | 8 | 9 (0.15 to 0.49) | 4 (0.04 to 0.31) | 4 (0.04 to 0.31) |
| Gains / losses, per run | | 2/0, 2/0, 1/0 | 0/4, 0/3, 0/4 | 0/4, 0/3, 0/4 |
| McNemar p, per run | | 0.50, 0.50, 1.00 | 0.13, 0.25, 0.13 | 0.13, 0.25, 0.13 |

### Safety, review and status

| Metric, per run | Baseline | A | B | C |
| --- | --- | --- | --- | --- |
| False-verified | 0/8, 0/7, 0/8 | 0/10, 0/9, 0/9 | 0/4 in each | 0/4 in each |
| Critical miss (of 39) | 0 | 0 | 0 | 0 |
| Contradictions found (of 39) | 4, 4, 4 | 5, 4, 4 | 19, 17, 17 | 18, 21, 20 |
| Review load (of 90) | 29, 27, 28 | 23, 25, 27 | 17, 19, 16 | 20, 19, 16 |
| Failed claims (of 90) | 4, 8, 9 | 9, 7, 6 | 3, 1, 0 | 0, 0, 0 |
| Exact status (of 90) | 27, 26, 27 | 29, 27, 27 | 37, 35, 36 | 37, 40, 39 |
| McNemar p, exact status | | 0.63, 1.00, 1.00 | 0.05, 0.06, 0.06 | 0.05, 0.004, 0.02 |
| Macro-F1 of status | 0.25, 0.24, 0.25 | 0.28, 0.26, 0.26 | 0.35, 0.33, 0.34 | 0.35, 0.37, 0.36 |

- **False-verified upper bounds:** 0.31 to 0.34 for A, and 0.60 for B and C
  (4 verified claims each).
- **Critical miss upper bound:** 0.09 for every arm.
- **Review load:** B's and C's intervals run from 0.11 to 0.32; the
  baseline's point estimates are 0.30 to 0.32.

### Cost per claim

The paired cluster bootstrap gives each arm's extra cost per claim over the
baseline (1,000 replicates).

| Run | Baseline | A | B | C |
| --- | --- | --- | --- | --- |
| 1 | $0.00082 | $0.00403 (+0.0032, 0.0025 to 0.0039) | $0.00629 (+0.0055, 0.0039 to 0.0071) | $0.01022 (+0.0094, 0.0074 to 0.0113) |
| 2 | $0.00079 | $0.00414 (+0.0034, 0.0026 to 0.0040) | $0.00578 (+0.0050, 0.0037 to 0.0062) | $0.00978 (+0.0090, 0.0073 to 0.0107) |
| 3 | $0.00081 | $0.00410 (+0.0033, 0.0026 to 0.0039) | $0.00545 (+0.0046, 0.0033 to 0.0058) | $0.00990 (+0.0091, 0.0071 to 0.0112) |

The study cost $5.37: A $1.10, B $1.58 and C $2.69. The estimate before it
was $5.90 to $21.96.

### Where coverage is lost

Each of the 90 reference-verified claim-runs per arm (30 claims, 3 runs) is
counted by the first step that kept it from `verified`. The steps are
checked in this order:
1. a failed step;
2. S2 kept no passage;
3. S3's best label was not `entails`;
4. S4 raised a flag;
5. S5 was not `entails`.

| Where | Baseline | A | B | C |
| --- | --- | --- | --- | --- |
| Verified | 23 | 28 | 12 | 12 |
| S2 kept no passage | 14 | 13 | 14 | 11 |
| S3 not `entails` | 20 | 20 | 49 | 50 |
| S4 flag | 21 | 21 | 14 | 17 |
| S5 not `entails` | 7 | 3 | 0 | 0 |
| A step failed | 5 | 5 | 1 | 0 |

- **What S3 answered:** on reference-verified claims, the stronger S3's
  best label was `partial` on 13 to 16 claims per run, against 4 to 5 for
  the baseline.
- **Per pair:** the F1 of `entails` fell from about 0.61 to 0.65 to about
  0.36 to 0.43. The F1 of `contradicts` rose from 0.18 to 0.65 to 0.71.

## Decision

**No arm met the rule.**

- **A** raised coverage in every run (5 gains, no loss), but no p was below
  0.05: inconclusive.
- **B and C** lowered coverage in every run.

## What the study shows

- **The trade.** A stronger S3 trades coverage for contradictions found:
  - coverage 4 of 30 against 7 to 8;
  - contradictions found 18 to 21 of 39 in C, 17 to 19 in B, against 4;
  - lower review load: 16 to 20 of 90 against 27 to 29;
  - fewer failed claims;
  - no safety loss: no false-verified claim and no critical miss in any arm.
- **The coverage limit is passage presentation, not the model.** The coverage
  is lost at S3, which judges one passage at a time. The stronger model
  answers `partial` where the reference, judged on the whole source, is
  `entails`. This is the single-passage effect the pilot found
  (`docs/eval/pilot-v0.md`, section 5). A stronger model makes it larger,
  not smaller. Judging several passages together is task M3-20b.

## Use of the result

The maintainer chose arm C as the `default` profile's models on 2026-12-28
(M3-02), with arm B documented as a cheaper choice
([`utux.yaml`](../utux-yaml.md#the-models-of-each-profile)).

## Limitations

- **Dev only.** The choice is dev tuning, and only the v1 test split
  measures it. The study cannot explain the drop in coverage from dev
  (0.26) to test (0.17).
- **Small counts.** 30 reference-verified and 39 reference-contradicted
  claims give wide intervals.
- **Not deterministic.** The steps on models without `temperature` vary
  from run to run, beyond what three runs show.
- **Verification roles only.** The strong tier's other roles (planning,
  methodology, review) were not measured.
- **The first-blocking-step counts** come from the dev predictions, with
  the order given above. They are not a metric of RFC-002.
