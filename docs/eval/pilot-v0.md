# The v0 pilot: summary (M2-18)

The v0 pilot ran the wired verification protocol and its three baselines on
the `dev` split of gold v0.1. This page summarises its result before the
`eval-protocol-v0.1` lock (M2-19). It holds item ids and numbers only, never
a claim or a source text. No threshold is applied here, and nothing was run
on the `test` split.

## 1. Setup

- **Release:** `gold-v0.1.jsonl`, content hash
  `sha256:c9f648f90b8b8f4eae0e8a5f07be0dc62e9016f78dd5cb911be346d691c9c6fb`,
  `dev` split: 90 items, 90 claims, 94 claim-source pairs. Reference
  statuses: 30 `verified`, 6 `partially_supported`, 39 `contradicted`,
  15 `insufficient_evidence`; none ambiguous (`docs/eval/gold-v0-strategy.md`).
- **Entry point:** gold claims enter the protocol at S2 with their sources
  from the release. S1 and end-to-end scoring wait for gold v1.
- **Command:** `utux eval verify --split dev`, all four configurations,
  three runs each (RFC-002 section 8), seed 20261216, 1000 bootstrap
  replicates.
- **Models:** S1, S2, S3 and S4 on `openai/gpt-4o-mini`; S5 on
  `anthropic/claude-haiku-5.5`; the single-model baseline on S3's model.
  Every request is limited to 4,096 output tokens.
- **Prompts:** `evidence-selection@2`, `semantic-agreement@1`,
  `scope-slots@2`, `independent-assessment@1`, `baseline-single@1`.
- **Where the files are:** outside the repository, in the maintainer's
  `~/utux-data/evaluations/`. The step 2 evaluation is `v0-pilot/ev-0002`.
  Its traces hold source text and are never shared.

## 2. Results over three runs

Mean and range (lowest to highest) over the three runs of each
configuration.

| Metric | full | single_model | s1_s3 | same_model |
| --- | --- | --- | --- | --- |
| False-verified rate | 0 (0 to 0) | 0.284 (0.280 to 0.292) | 0.300 (0.300 to 0.300) | 0.145 (0.125 to 0.167) |
| Critical miss rate | 0 (0 to 0) | 0.128 (0.128 to 0.128) | 0.128 (0.128 to 0.128) | 0.026 (0.026 to 0.026) |
| Verified coverage | 0.111 (0.100 to 0.133) | 0.589 (0.567 to 0.600) | 0.467 (0.467 to 0.467) | 0.200 (0.167 to 0.233) |
| Macro-F1 of status | 0.216 (0.196 to 0.243) | 0.425 (0.420 to 0.430) | 0.328 (0.323 to 0.332) | 0.215 (0.201 to 0.226) |
| Review load | 0.230 (0.211 to 0.244) | 0 (0 to 0) | 0.041 (0.033 to 0.044) | 0.156 (0.156 to 0.156) |
| Failure rate | 0.107 (0.100 to 0.111) | 0.041 (0.033 to 0.056) | 0.059 (0.044 to 0.067) | 0.126 (0.111 to 0.144) |

The counts behind the two error rates, per run:

| Configuration | False-verified, runs 1 to 3 | Critical misses, runs 1 to 3 |
| --- | --- | --- |
| full | 0/3, 0/4, 0/3 | 0/39 in each run |
| single_model | 7/24, 7/25, 7/25 | 5/39 in each run |
| s1_s3 | 6/20 in each run | 5/39 in each run |
| same_model | 1/6, 1/8, 1/7 | 1/39 in each run |

- **Intervals.** For the full protocol, the upper end of the two-sided 95%
  exact interval of the false-verified rate is 0.708, 0.602 and 0.708 over
  the three runs: no error was seen, but on 3 or 4 verified claims that
  says almost nothing. The cluster bootstrap gives [0, 0], because no
  resample can hold an error that was never observed; the exact interval
  is the one that counts (RFC-002 section 8, step 4). The critical miss
  rate's exact upper end is 0.090 (0 of 39).
- **Agreement of S3 and S5** in the full protocol: kappa 0.214, 0.344 and
  0.302.

## 3. Comparisons with the full protocol

Exact McNemar test per run on whether each claim's status matches the
reference. `b` counts claims the full protocol got right and the other
configuration got wrong; `c` the reverse.

| Configuration | Run 1: b, c, p | Run 2: b, c, p | Run 3: b, c, p |
| --- | --- | --- | --- |
| single_model | 4, 19, 0.003 | 7, 19, 0.029 | 4, 20, 0.002 |
| s1_s3 | 1, 12, 0.003 | 4, 11, 0.118 | 2, 13, 0.007 |
| same_model | 3, 2, 1.0 | 6, 3, 0.508 | 4, 4, 1.0 |

On exact status, the single-model baseline beats the full protocol in all
three runs, and `s1_s3` in two of three. Most of that gap is claims the
baselines mark `verified` correctly and the full protocol does not
(section 5). The full protocol and `same_model` do not differ on exact
status; they differ on safety (section 4).

The paired cluster bootstrap of cost and model time per claim, the other
configuration minus the full protocol (95% interval):

| Configuration | Cost per claim, USD | Model time per claim, s |
| --- | --- | --- |
| single_model | about −0.00056 (−0.00071 to −0.00042) | about −8.2 (−10.7 to −5.9) |
| s1_s3 | about −0.00037 (−0.00049 to −0.00026) | about −4.6 (−6.7 to −2.5) |
| same_model | about −0.00010 (−0.00016 to −0.00004) | about −0.3 (−1.1 to 0.7) |

Each value is the mean of the three runs' estimates, and each interval
runs from the lowest lower end to the highest upper end over the three runs;
every run's own interval is in `evaluation.json`. The cost intervals, and
the time intervals of the two baselines, exclude zero in every run;
`same_model`'s time interval includes zero in every run.

## 4. Safety against coverage

- **The full protocol** made no false-verified and no critical-miss error in
  any run, but it verified only 3 or 4 of 30 reference-verified claims.
  The zero rests on so few verified claims that its interval is wide
  (above).
- **The single-model and `s1_s3` baselines** verify far more (about 0.59 and
  0.47 coverage), but about 28% and 30% of what they verify is wrong, and
  each misses 5 of 39 contradictions (0.128) in every run. Both use one
  model judgement per pair with nothing to check it.
- **`same_model`** shows what the second, independent assessor adds. With S5
  on S3's model, the contradicted claim G3220000224 is marked `verified` in
  all three runs: 1 false-verified and 1 critical miss each time. With S5
  on another family (the full protocol) the claim is never verified.
- The protocol is safe on v0 dev because it rarely says `verified` at all,
  not because it is shown to be precise.

## 5. Where the full protocol loses coverage

The 30 reference-verified claims over the three full runs (90 claim-runs),
by the first step that kept each claim from `verified`:

| Where | Claim-runs |
| --- | --- |
| Verified | 10 |
| S2 kept no passage | 15 (5 claims, in every run) |
| S3's best label was not `entails` | 30 (neutral 15, partial 14, conflicting 1) |
| S3 `entails`, S5 not `entails` | 18 (partial 13, neutral 5) |
| S4 raised a flag | 3 |
| A step failed | 14 (S4 12, S3 2) |

- **S3 and S5 read single passages.** The reference labels judge the whole
  source. The pilot's error analysis (S3's rationales in the dev traces of
  ev-0003) found two causes behind most `partial` and `neutral` labels on
  reference-verified claims:
  - a table row shown without its column headers or caption, or a caption
    without its rows;
  - a claim that needs several rows or sentences, each judged alone.
- **A stronger model did not close the gap.** In the sensitivity run
  ev-0003, S3 on `google/gemini-4-neon` on the same passages turned no
  `partial` into `entails` and turned 9 `entails` into `partial` (section 6).
- **S4 still fails often.** 8 to 10 of 36 to 39 first answers per run fail
  its check, and 4 to 6 claims per run end `unverified` on it.

## 6. Tuning history (M2-18, dev only)

Every run of the pilot was on the dev split. No test look was made: neither
evaluation folder holds a `test-looks.jsonl`.

1. **Pilot step 1, first attempts.** The run crashed on SciClaimEval tables
   (a source version that broke the record's contract), and then every
   call failed while metrics of 0 were printed. Both were fixed in code,
   not by tuning: release sources take their version from the text they
   check, and five failed calls in a row stop the run (plan notes of
   2026-12-19 and 2026-12-20).
2. **Fixes 1 and 2 (PR #86), scoring only.** Fix 1 scores each step that
   ran even when a later step of the claim failed; the claim's status
   stays `unverified`. Fix 2 keeps a trace per claim for dev runs, never
   for a test look. These changed what is measured, not the protocol.
3. **Fix 3 (PR #88), round 1 of prompt tuning,** on the dev traces of ev-0001:
   `scope-slots@2` with the S4 null normalisation, and
   `evidence-selection@2`. Its motivation is recorded in the plan note of
   2026-12-20. `semantic-agreement@1` was left unchanged. On the rerun:
   - S4's failed first answers fell from 19 of 29 to 8 of 36;
   - the SciClaimEval pairs that kept a passage rose from 26 of 49 to
     40 of 50.
4. **Sensitivity run ev-0003,** in `~/utux-data/evaluations/v0-pilot-gemini/`.
   S3 and S4 ran on `google/gemini-4-neon` in one full run. Beside it is
   that folder's ev-0002, an earlier attempt in which every call to that
   model failed with HTTP 402.
   - **Found:** more contradictions (11 of 39 against 6 of 39 in ev-0001)
     and no wrong `entails`.
   - **Coverage:** 1 of 30, and the `partial` against `entails` gap stayed.
   - **Failures:** 7 claims failed on `output_limit_reached`, and 17 of 61
     first S3 answers were cut off at 4,096 tokens.
   - **Cost:** $4.47, about $0.050 per claim against $0.0007.
   - **Then:** step 2 ran on ev-0001's models.
5. **Step 2,** `v0-pilot/ev-0002`, the result on this page, with the
   models and prompts of ev-0001 and no further change. The tuning was time-boxed:
   step 2 ran whatever the sensitivity run showed, and the limitations
   below are recorded instead of more tuning.

The dev scores after this tuning are optimistic, since the changes were
chosen on dev. Only the test split, after the lock, measures the protocol.

## 7. Cost

| Configuration | Calls per run | Cost per run, USD | Per claim, USD |
| --- | --- | --- | --- |
| full | 254 to 259 | 0.064 to 0.065 | about 0.0007 |
| single_model | 99 to 100 | 0.013 to 0.014 | about 0.00015 |
| s1_s3 | 157 to 160 | 0.031 to 0.032 | about 0.00035 |
| same_model | 257 to 261 | 0.055 to 0.056 | about 0.0006 |

Step 2 cost about $0.49 for 12 runs; the estimate before it was $0.70.
Over the whole pilot, the sensitivity run was the largest cost ($4.47).

## 8. Limitations

Reported with every result of the pilot, beside the limitations of gold v0
itself (`docs/eval/gold-v0-strategy.md`: a pilot set with kappa 0.649 on 15
rows, `partially_supported` on 10 items of one type, the undefined boundary
between contradiction and partial mismatch, three perturbation types left
out, an ML share of 46.3%).

- **Very low coverage.** The full protocol verifies 3 or 4 of 30
  reference-verified claims, so its false-verified rate rests on 3 or 4
  claims and says almost nothing about precision.
- **Single passages.** S3 and S5 judge one passage at a time, and table rows
  come without their headers or caption, while the reference labels judge
  the whole source.
- **One model for most steps.** `openai/gpt-4o-mini` finds fewer
  contradictions than the stronger model tried; the contradictions it
  misses mostly end `insufficient_evidence`, never `verified`.
- **One sensitivity run.** `google/gemini-4-neon` was tried once, with an
  output limit that cut off many of its answers.
- **Failures.** About one claim in ten fails a step, at S4's slot check or
  S3's answer check, and ends `unverified`.
- **Tuned on dev.** The prompts were chosen on the dev split, so dev scores
  are optimistic.
- **S1 is not scored.** Gold claims enter at S2; S1 and end-to-end scoring
  wait for gold v1.
- **The single-model baseline's review load is 0 by construction:** its
  fixed table never sends a claim to review.
