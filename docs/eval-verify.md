# utux eval verify: scoring the protocol on a gold release

`utux eval verify` runs the verification protocol, and the baselines of
RFC-002 section 8, over one split of a frozen gold release. It prints the
metrics of RFC-002 section 7 with the intervals of section 8. Task M2-17;
the decisions are the maintainer's of 2026-12-16. The code is
`utux.evalkit.scoring`.

```text
utux eval verify --gold RELEASE --split dev|test --out DIR --budget-usd USD
                 [--sources DIR] [--project DIR] [--config all|full|single_model|s1_s3|same_model]
                 [--runs N] [--allow-unknown-cost] [--price-from DIR] [--test-look]
                 [--seed N]
```

- `--gold` is a release written by `utux gold freeze`. `--sources` is the
  directory of its source texts, `<hash>.txt`, and defaults to `sources/`
  beside the release. Each text must hash to its pair's `text_hash`.
- `--project` names the utux project whose `utux.yaml` is the system
  configuration: profile, models, families and data policy. Its budget is
  not used; `--budget-usd` is.
- `--out` must be outside any git work tree. Each evaluation gets its own
  directory, `ev-0001`, `ev-0002` and so on. In a project that is not a git
  work tree, `--out` may be the project's `evaluations/` directory, where
  `utux validate` checks the files (see Files).

## What enters the protocol

Each gold claim enters at S2, with the sources of its pairs read from the
release. This is RFC-002's score "with reference inputs from the earlier
steps". The v0 items have no claim lists, so S1 and end-to-end scoring wait
for gold v1. Every run record says so. A claim whose `kind` is null, as on
public items, is checked as a finding.

Each pair's source is read as the text its pair checks: an abstract
(SciFact) as an abstract, and full text, including a table rendered as
text (SciClaimEval), as full text, split into passages the way the
release split them. Every source is checked by the source record's
contract before the estimate. A source that fails stops the command with
one line naming the source, its pair and the problem, before any model
call or file.

## Configurations

| Configuration | What runs |
| --- | --- |
| `full` | S2 to S6 as the support check runs them |
| `single_model` | One call per pair under `baseline-single@1`, on S3's model. It gives one agreement label, and a fixed table gives the status: entails is `verified`, partial `partially_supported`, contradicts `contradicted`, neutral `insufficient_evidence`. Sources are combined by RFC-001 section 5. A model never names a status |
| `s1_s3` | S2 and S3 only, with no scope check and no second assessor. S6's rules take S3's label in S5's place, with no flags |
| `same_model` | The full protocol with S3's model in S5. The family check allows this only here, and the run record says `same_model_baseline: true` |

`--config all`, the default, runs all four in this order.

## Runs and budget

- **Runs:** three per configuration, as RFC-002 section 8 requires.
  `--runs` may be 1 or 2 on the dev split only.
- **The estimate:** before the first call the command estimates the calls.
  The protocol and its variants count one call per step per claim; the
  single-model baseline counts one per pair. Each model's calls are priced
  at the mean cost of its own calls, by model id, in earlier evaluations
  under `--out`, never from another model's. There is no price table
  (ADR-0007).
- **Per model:** below the total, one line per model, sorted by model id,
  gives its calls and its cost, for example
  `  openai/gpt-4o-mini: 2712 calls, about 0.5791 USD (mean of 293 past calls)`.
  The cost is rounded up to four decimal places. The refusal over budget
  repeats these lines, so a model the run should not use is visible before
  anything is spent.
- **Another directory's prices:** `--price-from DIR` also reads the
  earlier evaluations in `DIR`. A new directory, such as one kept for test
  looks, has no calls of its own, so a test look can keep its budget check
  without `--allow-unknown-cost`. The estimate prints the directories it
  was priced from, and `evaluation.json` records them as
  `estimate.priced_from` (`--out` first). A `DIR` that is not a directory
  is refused (maintainer, 2026-12-27).
- **Unknown prices:** a model with no earlier call of known cost has an
  unknown price. The command refuses unless `--allow-unknown-cost` is given.
  A refusal at the estimate comes before anything is written: no evaluation
  folder, and on the test split no line in `test-looks.jsonl`, so it counts
  no look.
- **Over budget:** an estimate above `--budget-usd` is refused. The upper
  bound, twice the estimate (one re-ask per step), is printed beside it and
  is not used for the check.
- **During the runs:** each run's model caller holds what is left of the
  budget, and a run stops when it is spent. The estimate counts S4 for
  every claim, but S4 reads only the pairs that S3 labelled entails or
  partial, so a run often makes fewer calls than estimated.

## Failed model calls

- **The key:** under the `default` profile, `OPENROUTER_API_KEY` must be
  set and not blank before the first claim. Otherwise the command refuses
  with one line, and no call is made. The `local` profile needs no key.
- **Five failures in a row:** five calls in a row to one model that fail
  stop the evaluation, counted per model across its runs. A call that
  returns resets only its own model's count, so successful calls to
  another model in between (S2's, before each S3 call) do not hide a model
  whose every call fails. The command prints one line naming the model and
  the last failure: its error
  type, HTTP status and the provider's message, with any key in the
  environment replaced by `[redacted]`. The runs' `events.jsonl` logs
  stay; no `evaluation.json` is written. An answer that is not valid is a
  returned call, not a failed one.
- **A high failure rate:** a finished run in which more than half the
  claims are `unverified` prints a warning line before its metrics: the
  numbers of that run are not meaningful.

## The output limit

Every request of S1 to S5 and of the single-model baseline asks for at most
its model's limit: `models.output_limits.<model id>` in `utux.yaml`, or else
4,096 output tokens (`MAX_OUTPUT_TOKENS`; maintainer, 2026-12-20 and
2026-12-27). Without a limit, a provider may hold credit for the model's
largest answer on every call. Each `model_call` event records the limit of
its request. `evaluation.json` records the default as `max_output_tokens`,
and each configuration the limit of each of its models as `output_limits`.
A record that gives `output_limits` gives one for every model of its
configuration; a record written before them has none.

```yaml
models:
  output_limits:
    openai/gpt-6.2-sol: 25000
```

Set a model's limit from its provider's documentation, and cite it where
the evaluation is recorded. For example, OpenAI recommends "reserving at
least 25,000 tokens for reasoning and outputs when you start experimenting
with these models" (https://developers.openai.com/api/docs/guides/reasoning);
Anthropic says that thinking "counts toward `max_tokens`, so leave room for
both" and names no figure
(https://platform.claude.com/docs/en/build-with-claude/thinking).

An answer that stops for its length is never used, even if its text happens
to be valid. The step asks once more, as after an invalid answer (RFC-001
section 2), with the retry reason `output_limit_reached` in the event. If the
second answer is cut off too, the claim is `unverified` with the failure
reason `output_limit_reached`, which the dev report lists among its failures.
The provider did answer, so this does not count as a failed call.

A reasoning model's reasoning can count towards the limit, so many
`output_limit_reached` failures mean that the limit is too low for the model.

## The test split

A run on the test split is a test look, and the command refuses one unless
all of these hold:

- `--test-look` is given;
- the working tree has no uncommitted change: no change to a tracked file
  and no untracked file under `src/` (untracked files elsewhere are
  allowed), so that the look's configuration is its commit's (protocol
  v0.1, section 5.2; maintainer, 2026-12-27);
- the repository has the tag `eval-protocol-v0.1`;
- `docs/eval/protocol.md` at that tag has a section headed with
  "Hypothesis H3" whose table has a row with a number for each of
  False-verified rate, Critical miss rate, Verified coverage, Macro-F1 of
  status and Review load;
- `--runs` is 3.

Until the pilot is done and v0.1 is locked, no test look is possible.

A test look prints and writes numbers only: counts, rates, intervals and
the breakdowns' group names, never an item id, a label or a text. No
per-claim predictions are written. A breakdown group of fewer than 10
claims is written as `"<10"`, with no counts or metrics, so that a small
group's numbers cannot tell how the system did on its few claims. The dev
split shows every group. Each look is appended to
`--out/test-looks.jsonl` (time, evaluation id, release hash, configurations,
runs, utux version and commit) when it starts, and the command prints the number of earlier looks.

## What is computed

Per run, on non-ambiguous claims (ambiguous ones are scored apart):

- **S6 and the headline metrics:** per-status precision, recall, F1 and
  false-positive rate; macro-F1; the false-verified rate, critical miss
  rate, verified coverage, review load and failure rate with its reasons.
  A claim whose step failed is `unverified`, with the error's type as its
  reason, or `output_limit_reached` when the answer was cut off (below).
- **The human-review flag** (RFC-002 section 7): of the wrong statuses,
  the share sent to review (`wrong_status_flagged`), and the flag against
  `expert_would_review` (`expert_review`): precision, recall, F1 and
  false-positive rate of `sent_to_review`, where a positive is a claim an
  expert would review, over the claims whose reference gives the field.
  Public items give none, so on gold v0 it scores 0 claims and every score
  is null; gold v1's annotated items give it. Records written before
  2026-12-28 have no `expert_review`.
- **Each step that ran is scored**, also when a later step of the claim
  failed: S2's retrieval and selection, S3's labels and, when it ran, S5's.
  The claim's status stays `unverified` (maintainer, 2026-12-20). Before
  this, a failure at S4 also removed the claim's S2 and S3 scores.
- **Intervals:** the false-verified rate and the critical miss rate have
  the exact binomial interval and the cluster bootstrap. Verified coverage,
  review load and macro-F1 have the cluster bootstrap. Clusters are those of
  `claim_clusters`, and the bootstrap's seed is `--seed`.
- **Pairs:** S3's labels, and apart S5's, against the reference label; the
  kappa between S3 and S5; scope flags on the pairs of items scored on S4.
- **S2**, on pairs of items scored on S2:
  - retrieval recall, the reference spans contained in a retrieved passage;
  - selection precision, the selected passages that overlap a reference span;
  - selection recall, the reference spans overlapped by a selected passage;
  - the share of quotes that passed the string check.
- **Breakdowns:** the claim metrics by domain, origin, evidence text
  (abstract, full text or mixed), hard case and error class. On the test
  split a group of fewer than 10 claims is `"<10"`.
- **Cost:** the run's calls, known cost, calls of unknown cost, and cost per
  claim, from its own `model_call` events.

Per configuration: the mean and range of the headline metrics over the
runs. Against the full protocol, each other configuration gets an exact
McNemar test per run index, on whether each claim's status matches the
reference. A claim left `unverified` is not a match.

Cost and time are compared with a paired bootstrap (RFC-002 section 8,
step 6; M2-20, maintainer, 2026-12-20). For each other configuration and
run index against the full protocol:

- Each claim's cost and model time come from its own `model_call` events:
  a run splits its events by the claims' call counts, as each call writes
  one event. Cost follows the rules of `utux cost`: a local provider's
  unpriced call counts as zero, an external one's as unknown. Model time is
  the sum of the calls' `duration_ms`; wall-clock time is not logged.
- The statistic is the mean per-claim difference, the configuration minus
  the full protocol, over every claim run, ambiguous ones included. Its
  interval is the cluster bootstrap with the same clusters, seed and
  replicates as the other intervals.
- The cost comparison is not computable when any call of either run had an
  unknown cost; the record gives the number of such calls. Model time is
  always compared.

`evaluation.json` holds the comparisons as `paired`, beside `mcnemar`;
records written before M2-20 have no `paired` key. The command prints one
line for each.

The false-verified rate re-weighted to the status mix of system-generated
items (RFC-002 section 7) is reported as not computable, because v0 has no
system-generated items.

The command applies no threshold.

## Files

```text
DIR/
  test-looks.jsonl              one line per test look
  ev-0001/
    evaluation.json             the record, rewritten after each run
    runs/full-r1/events.jsonl   the run's model calls
    runs/full-r1/predictions.jsonl   dev only: each claim's status and pair labels
    runs/full-r1/traces/<claim_id>.json   dev only: the claim's trace
```

A trace keeps, for error analysis, every model call's raw output or its
error (type, HTTP status, message), the steps as the protocol wrote them,
and the step that failed with its error's message. The value of any
`*_API_KEY`, `*_TOKEN` or `*_SECRET` variable is replaced by `[redacted]`
in outputs, steps and messages. Traces hold source text and model output:
keep them outside the repository and do not share them. A test look writes
no trace (maintainer, 2026-12-20).

`evaluation.json` holds:

- the code that ran (`code`): the utux version, the git commit and whether
  the tree was clean (null outside a git work tree). On dev a changed tree
  is recorded and the run goes on; a test record must have a commit and a
  clean tree. Records written before 2026-12-27 have no such key;
- the protocol version (`support_check@2`) and the prompt versions;
- the retrieval settings (`retrieval`): the passage splitter
  (`passages@1`), k for a full text (8), the table view (`tables@1`) and
  its size limit (8,000 characters). Each dev trace names them too.
  Records and traces written before `tables@1` have no such key;
- each configuration's model ids, and whether it is the same-model baseline;
- the release's file name, content hash and version, the split, the seed
  and the runs;
- the estimate, each run's numbers, the McNemar tests, the paired bootstrap
  of cost and model time, and the notes;
- on the test split, the number of earlier looks (`test_look`, null on dev).

The bootstrap uses 1000 replicates. This is fixed in the code and written
in every record; the v0.1 protocol is to state it (RFC-002, "Pending for
v0.1").

### Contracts

Each file has a contract with its own `schema_version`, in
`utux.evalkit.evaluation_record`, and the command writes every file through
it:

| File | Contract | `utux schema export` name |
| --- | --- | --- |
| `evaluation.json` | `EvaluationRecord` | `evaluation_record` |
| a line of `test-looks.jsonl` | `EvaluationLook` | `test_look` |
| a line of `predictions.jsonl` | `EvaluationPrediction` | `evaluation_prediction` |
| a trace, `traces/<claim_id>.json` | `EvaluationTrace` | `evaluation_trace` |

The record's rules between fields: a test record has `test_look` and a dev
record has it null; on test no breakdown group of fewer than 10 claims
shows numbers, and on dev none is `"<10"`; no configuration has more runs
than `runs`. In a trace, each call has its raw output or its error, not
both, and the failed step and its failure are given together.

When the evaluations live in a project's `evaluations/` directory,
`utux validate` checks each record, each line of predictions and each test
look against its contract. It also checks that a record is in the
directory of its own id, and that a test evaluation has no
`predictions.jsonl` (`predictions_on_test`) and no trace
(`traces_on_test`), and that a trace is named for its claim. The runs' `events.jsonl` files
are logs of model calls, not the project log, and are not read as one.

## utux eval report: the report of one dev run

```text
utux eval report --evaluation DIR --gold RELEASE [--sources DIR] [--run full-r1]
```

The command writes `report.md` into the evaluation's directory, beside
`evaluation.json`, and prints only its path. Task M2-18; the decisions are
the maintainer's of 2026-12-19, and the code is `utux.evalkit.report`.

- `--evaluation` is the evaluation's directory, `DIR/ev-NNNN`.
- `--gold` is the release it scored; its content hash must match the
  record's.
- `--sources` defaults to `sources/` beside the release.
- `--run` is the run, `<configuration>-r<number>`, as its directory under
  `runs/` is named.

It refuses a test evaluation, which has no predictions in any case. It also
refuses a release other than the one scored, and a run that does not exist.

**Item ids only.** The report holds item ids and numbers, never a claim or a
source text, so that it can be shared: SciFact texts are not
redistributable.

What it holds:

- **Per-step scores.** Ambiguous claims are left out, and their number is
  stated.
  - S2's retrieval and selection.
  - S3's agreement labels, with a confusion table of reference against
    predicted labels; `none` is a pair that got no label.
  - S4's scope flags, on the pairs of items scored on S4.
  - S5's labels with their confusion table, and the kappa between S3 and
    S5.
  - S6's headline metrics with their intervals, the per-status scores, and
    a confusion table of reference against predicted status.

  A step that the configuration does not run says so.
- **Error groups**, each ranked by size, then by name. Each group lists up
  to five item ids, the lowest first.
  - Wrong statuses, by reference and predicted status.
  - Failures, by reason.
  - Pairs where S3 and S5 disagree, by their two labels.
- **Passage boundaries after a single capital letter**, such as an author's
  initial ("J. Smith"). This is the known limitation of `passages@1`
  (`docs/passages.md`). The report counts:
  - the distinct source texts of the dev pairs;
  - their passage boundaries;
  - the boundaries after a single capital letter and a full stop;
  - of those, the boundaries at the edge of a reference evidence passage,
    with up to five item ids.

  Gold evidence spans are whole passages, so a boundary is never inside
  one. A boundary at the edge of a reference passage is where a cut
  sentence can make a correct quote fail S2.
