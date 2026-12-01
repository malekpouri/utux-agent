# ADR-0021: The model family of S5's independent assessment

- Status: Accepted
- Date: 2026-12-01

## Context

RFC-001 asks that S5, the independent assessment, use "a model from a
different family than the S3 model", and the M2 plan asks that a
configuration where both are the same family be refused, except in the
same-model baseline of M2-17, where it is recorded (`docs/plan/M2.md`,
M2-12). The specification asks the same of the reviewer and the writer
(`docs/spec.md`, section 8). None of these documents says what a model's
family is.

Models are named by their id. Through OpenRouter an id is `vendor/model`,
such as `openai/gpt-4o-mini` or `anthropic/claude-...`. A local server
names its models freely, such as `llama3.1:8b`. Some vendors publish
models built on another vendor's base model: a distill of Llama published
by DeepSeek, or a Llama fine-tune published by NVIDIA.

## Decision

The maintainer decided on 2026-12-01:

1. **Declared first.** `models.families` in `utux.yaml` maps a model id to
   its family. A declared family always wins.
2. **Else the vendor prefix.** For an id of the form `vendor/model`, the
   family is the vendor prefix. A small fixed table merges the spellings of
   one vendor, such as `meta-llama` and `meta` as `meta`, or `mistralai`
   as `mistral`. Any other prefix is its own family.
3. **Else refused.** An id with neither a declared family nor a vendor
   prefix has no known family. S5 refuses to run, because it cannot show
   that the two models differ.
4. **Same family refused.** When S3's and S5's families are equal, S5
   refuses to run, unless the run is the same-model baseline of M2-17,
   where it runs and the result records it.
5. **Recorded.** S5's result records both families and how each was
   determined (`declared` or `prefix`), and the verification run's record
   keeps them (M2-13, M2-14).

**The prefix rule sees the vendor, not the base model.** A model a vendor
built on another vendor's base, such as a DeepSeek distill of Llama or an
NVIDIA fine-tune of Llama, has the publisher's prefix. The documentation
therefore recommends declaring the family of every fine-tune and distill,
so that it is that of its base.

## Alternatives rejected

- **Always declared.** Explicit, but every project would have to declare
  the family of OpenRouter ids whose prefix already names it.
- **Guessed from keywords in the name** (gpt, claude, gemini, llama). It
  needs no configuration, but the keyword table would drift as models
  change, and a wrong guess would pass silently.
- **Comparing model ids only.** Two models of one vendor, such as two
  sizes of one model, would count as independent.

## Consequences

- `utux.yaml` gains `models.families`, a mapping of model id to family.
- `utux.verification.independent` decides the families, refuses a
  same-family or unknown configuration before any call, and records the
  families in its result.
- A model's family is a stated property of the configuration. Its
  correctness for a fine-tune or a distill rests on the declaration.

## Sources

- `docs/rfc/RFC-001.md`, section 3 (S5) and section 7 ("Shared blind
  spots").
- `docs/spec.md`, section 8 (reviewer independence).
- `docs/plan/M2.md`, M2-12 and M2-17.
