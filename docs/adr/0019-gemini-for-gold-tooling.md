# ADR-0019: Direct Gemini access with an estimated cost, for gold tooling only

- Status: Accepted
- Date: 2026-11-23

## Context

ADR-0008 keeps direct Anthropic and Gemini keys out of the v1 core, where
models are reached through OpenRouter, and sets `cost_usd` to only what the
provider reports: "There is no price table and no estimate."

The gold v0 strategy (ADR-0018) has Gemini write some perturbations and
check them, pinned to `gemini-3.8-flash` on the paid tier of the Gemini API,
whose terms say prompts and responses are not used to improve Google's
products (`docs/eval/gold-v0-strategy.md`, section 7). Task M0-15c asks for
`utux gold perturb` with the key from `GEMINI_API_KEY` and a `--max-cost-usd`
cap (`docs/plan/M0.md`).

Gemini's OpenAI-compatible endpoint,
`https://generativelanguage.googleapis.com/v1beta/openai/`, takes the key as a
bearer token and reports token usage but no cost
([OpenAI compatibility](https://aistudio.google.com/docs/openai), read on
2026-11-23). A cap therefore needs a price table.

## Decision

The maintainer decided on 2026-11-23 on a scoped exception to ADR-0008, for
the gold tooling only (`utux.evalkit`, `utux gold perturb`):

1. **Access.** Gemini is reached directly through the existing
   standard-library OpenAI-compatible client, with the key read only from
   `GEMINI_API_KEY`.
2. **Estimated cost.** A pinned price table gives an estimated cost for each
   call. It is recorded as `estimated_cost_usd` in the `model_call` event's
   data and labelled an estimate in every report. It is never written to
   `cost_usd`, which stays reserved for cost the provider reports.
3. **The cap** always uses the higher of the table's prices (for
   `gemini-3.8-flash`; each model's own since 2026-11-30, below), $1.50 per
   million input tokens and $7.50 per million output tokens, thinking
   included, even before 2026-12-31. A wrong or stale table then cannot push
   spending over the cap.

The price table cites the [Gemini API pricing page](https://aistudio.google.com/docs/pricing),
read on 2026-11-23. For `gemini-3.8-flash` on the paid tier, standard, per
million tokens: input $0.75 through 2026-12-31 and $1.50 from 2027-01-01;
output, thinking included, $3.75 through 2026-12-31 and $7.50 from
2027-01-01.

ADR-0008 stays in force for the pipeline: no stage of a project run uses
this access, and no project `cost_usd` comes from a table.

## Alternatives rejected

- **OpenRouter, as ADR-0008 has it.** It reports cost, but requests would go
  under OpenRouter's terms instead of the Gemini API paid tier recorded in
  the strategy.
- **Deferring the model-written perturbations.** v0 would have no
  `partially_supported` items, which only perturbations can give (ADR-0018).
- **Writing the estimate to `cost_usd`.** It would mix an estimate with
  reported costs in the project's cost accounting.

## Consequences

- The `model_call` event gains an optional data key, `estimated_cost_usd`
  (a number of zero or more, or null). It may be absent, as in every event
  written before it existed.
- The gold tooling's own event log lies next to its outputs, outside the
  repository and outside any project.
- The price table is a constant with its source and retrieval date, and has
  to be checked against the pricing page before each run.

### Thinking and reservations, 2026-11-28

At the maintainer's decision in the review of pull request #59:
- every request sets `thinking_level` `low` and `max_tokens` 2048;
- each call reserves its worst-case cost at the cap price before it is sent,
  and is refused if the reservation would pass the cap.

`max_output_tokens` bounds the output, thinking included ([thinking](https://aistudio.google.com/docs/thinking),
read 2026-11-28). `gemini-3.8-flash` documents a thinking level but no
numeric thinking budget, so the level is what is set.

### A second pinned model, 2026-11-30

At the maintainer's decision, after `gemini-3.8-flash` returned 503 "high
demand" for a day while `gemini-3.1-flash-lite` answered, and
`gemini-2.5-flash` was closed to new users (404), both checked by the
maintainer:
- `utux gold perturb --model` allows only `gemini-3.8-flash` and
  `gemini-3.1-flash-lite`. Any other model is refused. The default is
  `gemini-3.1-flash-lite` since 2026-11-30, as gold v0 is built with it, so
  a run without `--model` cannot mix models (maintainer).
- The writer and the checker of one run use the same model. Every
  `model_call` event records it as `writer_model` and `checker_model`, and
  every model-checked item records both in its hidden record.
- Each model has its own price table and cap price. From the
  [pricing page](https://aistudio.google.com/docs/pricing), read on
  2026-11-30, paid tier, standard, per million tokens:

  | Model | Input | Output, thinking included | Cap price (input, output) |
  | --- | --- | --- | --- |
  | `gemini-3.8-flash` | $0.75 through 2026-12-31, $1.50 from 2027-01-01 | $3.75 through 2026-12-31, $7.50 from 2027-01-01 | $1.50, $7.50 |
  | `gemini-3.1-flash-lite` | $0.25 (text, image, video), $0.50 (audio) | $1.50 | $0.50, $1.50 |

  The cap uses each model's higher price: for `gemini-3.8-flash` the 2027
  price, for `gemini-3.1-flash-lite` the audio input price, although only
  text is sent.
- Thinking: the [thinking](https://aistudio.google.com/docs/thinking) page's
  table, read on 2026-11-30, gives `gemini-3.1-flash-lite` "On (minimal)"
  with the levels "minimal, low, medium, high", and the
  [OpenAI compatibility](https://aistudio.google.com/docs/openai) page maps
  `thinking_level` for Gemini 3.1 Flash-Lite. It accepts `thinking_level`,
  so it is sent `low`, as `gemini-3.8-flash` is.

## Sources

- `docs/adr/0008-model-access-without-litellm.md` and
  `docs/adr/0018-gold-v0-from-public-datasets.md`.
- `docs/eval/gold-v0-strategy.md`, section 7.
- `docs/plan/M0.md`, M0-15c.
- `docs/spec.md`, section 6 (model access), and `docs/rfc/RFC-002.md`, section 2
  (perturbations and Gemini's role).
