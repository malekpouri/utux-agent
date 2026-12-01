# S5: independent assessment

RFC-001, step S5; ADR-0021; M2-12.
`utux.verification.independent.assess_independently` gives a second,
independent label for each cited source. It is composed with the other
steps in M2-14.

## Another model family

S5 must use a model of another family than S3's (ADR-0021):
1. **Declared:** `models.families` in `utux.yaml` maps a model id to its
   family, and a declared family always wins.
2. **The vendor prefix:** otherwise, an id of the form `vendor/model`
   belongs to its vendor's family. A fixed table merges a vendor's
   spellings: `meta-llama` and `meta` are `meta`, `mistralai` and `mistral`
   are `mistral`. Any other prefix is its own family.
3. **Unknown, refused:** an id with neither has no known family, and S5
   refuses to run.

Two models of one family are refused too, before any call
(`AssessorConfigError`). The exception is the same-model baseline of
M2-17, which runs and is recorded. The result records both families and
how each was found, `declared` or `prefix`. The verification run's record
keeps them (M2-13, M2-14).

**The prefix sees the vendor, not the base model.** A fine-tune or a
distill published by another vendor, such as a DeepSeek distill of Llama or
an NVIDIA fine-tune of Llama, carries its publisher's prefix. Declare the
family of every fine-tune and distill, as that of its base model:

```yaml
models:
  families:
    deepseek/synthetic-distill-llama: meta
```

## Blind to S2 to S4

S5 takes only the claim and the cited sources. It runs the same keyword
retrieval as S2 on its own: BM25, the top 8 passages of a full text and all
of an abstract. It never receives S2's quotes, S3's labels or rationales,
or S4's flags; its signature has no place for them. The prompt is
`independent-assessment@1`, the texts are passed as data, and the request
has temperature 0.

## Output and checks

For each source with stored text, S5 gives one of the five source labels:
`entails`, `partial`, `neutral`, `contradicts` or `conflicting`. It also
gives the passage that justifies the label and a verbatim quote from it.

**The quote check.** The quote must be an exact substring of that passage
after whitespace normalisation, as in S2, and is stored as the source's
own text at its offsets. A quote that fails is discarded with its source's
label and counted. That source then has no second label, so it cannot be
`verified`.

**When the assessor is unavailable.** If the model cannot be reached, or
its answer is not valid twice, the result is unavailable with
`second_assessor_unavailable`, and the claim cannot become `verified`. S5
does not raise in that case, so the reason always reaches S6.

## Live test

`tests/integration/test_independent_assessment_live.py` assesses two plain
claims, one `entails` and one `contradicts`, with a real model. It defaults
to `anthropic/claude-3.5-haiku` for S5 and checks it against
`openai/gpt-4o-mini` for S3. When it fails, it prints the raw answers,
which are synthetic. The maintainer runs it before merge (rule 10 of the
M2 plan).
