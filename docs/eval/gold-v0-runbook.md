# Gold v0 runbook

The maintainer's steps to build gold set v0, by the
[gold v0 strategy](gold-v0-strategy.md) (ADR-0018) and task M0-15c. Every
output stays in `~/utux-data/gold`, outside the repository; the commands
refuse to write inside any git work tree. Every command prints counts only.

The seeds below are the ones recorded for v0. Keep them, or record new ones
before you run.

## 0. Before you start

The imports of `utux gold import-public` are in `~/utux-data/gold/items/scifact`
and `~/utux-data/gold/items/sciclaimeval` ([datasets.md](datasets.md)).

## 1. Draw the parents

The 250 imported items of v0, by seed:
- SciFact: 50 `verified`, 50 `contradicted` and 50 `insufficient_evidence`;
- SciClaimEval ML: 50 `verified` and 50 `contradicted`.

```bash
uv run utux gold sample \
  --imported ~/utux-data/gold/items/scifact --imported ~/utux-data/gold/items/sciclaimeval \
  --seed 20261123 --out ~/utux-data/gold/v0-parents
```

## 2. Rule-made perturbations, no model

Built from the `verified` parents. Each child records
`confirmation: deterministic`.

```bash
uv run utux gold perturb \
  --imported ~/utux-data/gold/items/scifact --imported ~/utux-data/gold/items/sciclaimeval \
  --parents ~/utux-data/gold/v0-parents/parents.jsonl \
  --method rules --seed 7 --out ~/utux-data/gold/v0-perturbed
```

| Type | Label by construction | Deterministic check |
| --- | --- | --- |
| Uncited abstract (SciFact only, at most 10) | pair `neutral`, `insufficient_evidence` | the abstract is the most similar one the claim does not cite |
| Number change | pair `contradicts`, flag `magnitude_mismatch`, `contradicted` | the changed number is in the evidence; the new one is nowhere in the source texts; years are left alone |
| Metric swap | flag `metric_mismatch`, status by the guideline | the metric is in the evidence; the new one is nowhere in the source texts |

**The fixed lists** are in `utux.evalkit.perturb`:
- **Hedges**, for the hedge-removal check of step 3: the adverbs possibly,
  probably, potentially, perhaps, presumably, apparently, seemingly,
  conceivably, plausibly, arguably; the modal verbs may, might, could; and the
  hedging verbs suggests, suggest, suggested, appears to, appear to, appeared
  to, seems to, seem to, seemed to.
- **ML metrics:** accuracy, precision, recall, F1, BLEU, ROUGE, perplexity,
  AUC.
- **Biomedical metrics:** mortality, incidence, prevalence, sensitivity,
  specificity, survival.

**Labels.** The parent's pair labels are kept, except where the type names
one. The flag is added to the supporting pairs, and the status follows
RFC-001's severity table (strategy, third review):
- a minor flag (`certainty_escalation`, `missing_comparator`) leaves an
  entailed claim `verified`;
- a major flag (`metric_mismatch`, `overgeneralisation`) gives
  `partially_supported`;
- a critical flag on a supporting pair (`causal_overreach`) gives
  `insufficient_evidence`, as RFC-001 section 4 does before a human review.

## 3. Model-written perturbations, with Gemini

Hedge removal, direction, causal overreach, overgeneralisation and missing
comparator. Gemini writes each item and checks it in a separate
call that only flags disagreement.
- **Dropped and counted:** flagged items, and hedge removals that leave every
  hedge of the parent in place (`hedge_not_removed`).
- **Kept:** the others record `confirmation: model_check`.
- **Parents:** ML parents are tried first. A parent without a hedge is
  skipped for hedge removal before any call.
- **Every request** sets `thinking_level` `low` and `max_tokens` 2048. Before
  each call, its worst case at the cap price (the input by its bytes, and
  2048 output tokens, thinking included) is reserved against
  `--max-cost-usd`; a call whose reservation would pass the cap is refused
  and the run stops (ADR-0019).

1. **Check the price table.** Compare the tables in
   `utux.evalkit.model_perturb` (`PRICE_TABLES` and `CAP_PRICES`, read on
   2026-11-30) with the [pricing page](https://aistudio.google.com/docs/pricing),
   for the model you run. The cap uses each model's higher price whatever the
   day (ADR-0019).

   **The model.** `--model` takes `gemini-3.1-flash-lite` (the default since
   2026-11-30) or `gemini-3.8-flash`. **Gold v0 uses `gemini-3.1-flash-lite`**
   for every model-written item (strategy, section 7); steps 3 and 4 name it
   too. One model writes and checks in a run; every event and every item
   names it, and `gold sample` counts items per model.
2. **Use a paid-tier key.** The key must belong to a project with billing
   enabled (Paid Services), and is read only from the environment:

   ```bash
   export GEMINI_API_KEY=...        # never in utux.yaml or a file in the repository
   ```

3. **A small run first**, into its own directory:

   ```bash
   uv run utux gold perturb \
     --imported ~/utux-data/gold/items/scifact --imported ~/utux-data/gold/items/sciclaimeval \
     --parents ~/utux-data/gold/v0-parents/parents.jsonl \
     --method gemini --max-cost-usd 1 --per-type 2 --seed 7 --requests-per-minute 8 --model gemini-3.1-flash-lite \
     --out ~/utux-data/gold/v0-perturbed-trial
   ```

   Before the trial, read your project's requests-per-minute limit for
   `gemini-3.8-flash` on the [AI Studio rate limit
   page](https://aistudio.google.com/rate-limit) (it needs a sign-in). The
   [rate limits page](https://aistudio.google.com/docs/rate-limits) gives no
   figure for this model, so `--requests-per-minute` defaults to 8, the
   lowest paid-tier figure it gives (Tier 1). Pass your own limit, or less,
   if it is higher.

   The run protects itself (maintainer, 2026-11-30):
   - a rate limit or an outage is retried at most three times, after the
     provider's Retry-After header, or without one the `retryDelay` of a
     `google.rpc.RetryInfo` in the error body, or else a doubling backoff
     from 5 seconds with jitter; no wait is longer than 60 seconds;
   - after five failed calls in a row the run stops, prints one line that
     names the last failure, writes what it made and exits with status 1;
   - `--per-type N` stops a type after N items or 3N attempts, and the
     summary's `stop_reasons` says which (`per_type_reached`,
     `attempts_exhausted`, `parents_exhausted`, `cost_cap`,
     `consecutive_failures`).

   Check its `events.jsonl` before the full run:
   - every call is `ok`, with no `error` events. A failed call's event holds
     `http_status`, `provider_error_code` and `provider_error_message`, with
     the key scrubbed and a message that quotes the prompt withheld;
   - `tokens_out`, the top-level field of each `model_call` event, is at most
     2048 on every call. One line counts the calls and those over the limit:

     ```bash
     uv run python -c 'import json, sys; t = [e["tokens_out"] for e in map(json.loads, open(sys.argv[1])) if e["type"] == "model_call" and e["tokens_out"] is not None]; print(f"{len(t)} calls; largest tokens_out {max(t, default=0)}; over 2048: {sum(x > 2048 for x in t)}")' ~/utux-data/gold/v0-perturbed-trial/events.jsonl
     ```

     It should end `over 2048: 0`. `tokens_out` is Gemini's
     `usage.completion_tokens`. Google's pages do not say whether that count
     includes thinking tokens on the OpenAI-compatible endpoint (thinking,
     OpenAI compatibility and token counting pages, read 2026-11-30), so the
     check shows that the reported output stays within the limit, not that
     thinking does;
   - the estimated cost per call is in line with the estimate in the pull
     request.

4. **The full run:**

   ```bash
   uv run utux gold perturb \
     --imported ~/utux-data/gold/items/scifact --imported ~/utux-data/gold/items/sciclaimeval \
     --parents ~/utux-data/gold/v0-parents/parents.jsonl \
     --method gemini --max-cost-usd 5 --per-type 15 --seed 7 --requests-per-minute 8 --model gemini-3.1-flash-lite \
     --out ~/utux-data/gold/v0-perturbed
   ```

5. **Read the run.** Every call is a `model_call` event in
   `~/utux-data/gold/v0-perturbed/events.jsonl`, with `estimated_cost_usd`, an
   estimate from the table; `cost_usd` stays null, as Gemini reports none.
   The command prints the estimate and the amount counted against the cap.
   A call that could pass the cap is refused (`budget_exhausted`) and the
   run stops.

## 3b. Citation existence items, with OpenAlex

This step makes network calls to OpenAlex, with no key unless
`OPENALEX_API_KEY` is set. SciFact titles of the parents' abstracts are
searched.
- **Accepted** only when exactly one result has the identical normalised
  title. The others are dropped and counted.
- **Items:** each real reference gives a real item and one altered copy:
  title, first author or year, in turn.
- **Requests:** go one at a time, 10 a second, and every call is a
  `literature_call` event in the output's `events.jsonl`.

```bash
uv run utux gold existence-items \
  --scifact ~/utux-data/gold/scifact \
  --release ~/utux-data/gold/v0-parents/parents.jsonl \
  --max-documents 60 --seed 20261123 --out ~/utux-data/gold/v0-existence
```

It writes `existence-items.jsonl`, already split into `dev` and `test` by
real reference, and prints the counts: titles searched, real references,
drops by reason, and items by construction and split.

## 4. Draw v0

The 250 parents, about 50 perturbations of those parents (types in turn, ML
first, at most 10 uncited abstracts), and the split by source group (30%
`dev`).

```bash
uv run utux gold sample \
  --imported ~/utux-data/gold/items/scifact --imported ~/utux-data/gold/items/sciclaimeval \
  --perturbed ~/utux-data/gold/v0-perturbed/perturbed-rules.jsonl \
  --perturbed ~/utux-data/gold/v0-perturbed/perturbed-gemini.jsonl \
  --seed 20261123 --out ~/utux-data/gold/v0
```

A perturbed file with no items is refused, as a failed run writes one; pass
`--allow-empty` only to sample without it on purpose.

Only the retained types are sampled: uncited abstract, number change, metric
swap, direction and missing comparator. Overgeneralisation, causal overreach
and hedge removal are left out after the first audit (strategy, section 8),
and the report counts them under `left_out_by_type`. The resample after the
first audit went to `~/utux-data/gold/v0-retained`, with the same inputs and
seed, leaving the first v0 and its audit as they were.

It writes:
- `v0.jsonl`;
- `sources/`, the texts it needs;
- `sample-record.json`: the seed, the counts per split, origin, status,
  domain and confirmation, the ML share, and the hashes of its inputs and
  of `v0.jsonl`.

## 5. The audit

```bash
uv run utux gold audit export \
  --release ~/utux-data/gold/v0/v0.jsonl --seed 20261123 --out ~/utux-data/gold/v0/audit
```

1. **The sheet.** Open `audit-sheet.csv`: 30 rows (20 model-written items
   and 10 imported ones) with the claim and the evidence. Fill the `status`
   column with `verified`, `partially_supported`, `contradicted` or
   `insufficient_evidence`, from the claim and the evidence only.
2. **The key.** Do not open `audit-key.json` before scoring.
3. **Score it:**

   ```bash
   uv run utux gold audit score \
     --release ~/utux-data/gold/v0/v0.jsonl \
     --key ~/utux-data/gold/v0/audit/audit-key.json \
     --sheet ~/utux-data/gold/v0/audit/audit-sheet.csv \
     --annotator a01 --out ~/utux-data/gold/v0/v0-audited.jsonl
   ```

   It prints Cohen's kappa against the constructed labels.
   - **Below 0.6, or not computable:** the label mapping is reviewed.
   - **Model-written items you agreed with** become `confirmation: audit`
     with your id.
   - **Labels never change.**
4. **Break it down** before any decision on the mapping:

   ```bash
   uv run utux gold audit report \
     --release ~/utux-data/gold/v0/v0.jsonl \
     --key ~/utux-data/gold/v0/audit/audit-key.json \
     --sheet ~/utux-data/gold/v0/audit/audit-sheet.csv
   ```

   It prints, with no claim or evidence text:
   - one line per sheet row: row, origin, perturbation type (or the dataset
     of an imported item), the constructed status, your status, and agree or
     disagree;
   - agreement per type and per origin;
   - the 4x4 confusion matrix, constructed status by row and yours by column.

   It only reads; no file changes. Pass the release that was audited
   (`v0.jsonl`), not `v0-audited.jsonl`.

## 5b. The second audit, pre-registered

Fixed in the strategy (section 8) before it is run: 15 items, 3 of each
retained type, by seed 20261130, none of the first audit's items, floor 0.6.
Its kappa is the official one for v0. Whatever it is, v0 is frozen after it,
as a pilot set; there are no further rounds.

```bash
uv run utux gold audit export \
  --release ~/utux-data/gold/v0-retained/v0.jsonl --seed 20261130 \
  --exclude-key ~/utux-data/gold/v0/audit/audit-key.json \
  --types number_change --types metric_swap --types uncited_abstract \
  --types direction --types missing_comparator --per-type 3 \
  --out ~/utux-data/gold/v0-retained/audit2
```

Fill `audit2/audit-sheet.csv` blind, as in step 5, then score it and break
it down:

```bash
uv run utux gold audit score \
  --release ~/utux-data/gold/v0-retained/v0.jsonl \
  --key ~/utux-data/gold/v0-retained/audit2/audit-key.json \
  --sheet ~/utux-data/gold/v0-retained/audit2/audit-sheet.csv \
  --annotator a01 --out ~/utux-data/gold/v0-retained/v0-audited.jsonl
uv run utux gold audit report \
  --release ~/utux-data/gold/v0-retained/v0.jsonl \
  --key ~/utux-data/gold/v0-retained/audit2/audit-key.json \
  --sheet ~/utux-data/gold/v0-retained/audit2/audit-sheet.csv
```

An audit's sheet and key are never overwritten: `gold audit export` refuses
an output directory that holds either, unless `--force` is given.

## 6. The freeze

`utux gold split-report` and `utux gold freeze` on `v0-audited.jsonl`
([Annotation tooling](../annotation-tooling.md)). Done on 2026-11-30 after
the second audit:

```bash
uv run utux gold split-report ~/utux-data/gold/v0-retained/v0-audited.jsonl \
  --seed 20261123 --dev-share 0.3
uv run utux gold freeze ~/utux-data/gold/v0-retained/v0-audited.jsonl \
  --seed 20261123 --dev-share 0.3 --out ~/utux-data/gold/v0-frozen/gold-v0.1.jsonl
```

Release 0.1, its content hash and its limitations are in the strategy,
section 8. Next: lock the H3 thresholds and tag `eval-protocol-v0.1`
(`docs/eval/protocol.md`, section 6).
