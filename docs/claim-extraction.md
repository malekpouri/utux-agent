# S1: atomic claim extraction

RFC-001, step S1; M2-08. `utux.verification.claims.extract_claims` splits a
text unit into atomic claims with a model, then checks them in code. It is
composed with the other steps in M2-14.

## Input and output

- **Input:** a `TextUnit`, which is the file, the code-point offset where
  the unit starts in it, and its text. With it come the bibliography's keys,
  a model caller (`LoggedModelCaller` in a project) and the model.
- **Output:** `ExtractedClaim`s with `claim_id` (`C001`, numbered from
  `first_number`), `text`, `span` (file, start and end in the file's code
  points), `cited_sources` (the keys) and `kind` (`finding`,
  `quantitative`, `method`, `definition`, `background`).
- **Verdicts:** a claim without a citation inherits the work that its
  sentence cites, if that is exactly one, or else the one its list item
  cites (M3-10). A sentence of a paragraph inherits nothing from the
  sentences around it. Any other claim without a citation is `insufficient_evidence` with
  `no_source` (`Extraction.no_source`).

## Citations

Pandoc citations: `[@key]`, `[@key1; @key2, p. 3]`, and `@key` in the text.
An `@` after a letter, a digit or another `@`, as in an email address,
does not start a citation.

## The checks of RFC-001 S1

| Check | How |
| --- | --- |
| Every citation key exists | A key the unit cites that the bibliography lacks refuses the unit, before any model call (`CitationKeyError`). A claim that cites a key the unit does not cite fails the check |
| Every claim maps to a span of the input | The model copies each claim's words from the unit as an `excerpt`; code finds it, after whitespace normalisation. Of several places, the first at or after the previous claim's is taken whose sentence carries all the claim's citations. An excerpt that leaves out words of one sentence is placed from its first word to its last (M3-10). One with a word or a number that the sentence lacks, or in another order, fails |
| A claim reports one number | `reported_numbers` counts them (maintainer, 2027-01-01). A value with its spread or interval, a range, a change from one value to another and a share such as "4 of 5" each count as one. Names ("10-fold"), years and settings ("on 569 samples", "at 10 mg") do not count. The patterns count too few rather than too many, because a statement whose claims are refused twice is not checked at all |
| No citing sentence is left without a claim | Sentences are those of `passages@1` for an abstract; each that carries a citation must overlap a claim's span. Citations that follow a full stop belong to the sentence before them, as in `literature.md` |

**Retries.** An answer that fails a check, or is not the JSON the prompt
asks for, is asked once more, with the problem named. The retry's
`model_call` event has `retry_reason` `invalid_structured_output`. A second
failure raises `ClaimExtractionError`, whose `problems` hold what was wrong
with each answer.

## The prompt

`src/utux/verification/prompts/claim-extraction@3.md` (`CLAIM_PROMPT`). The
text unit is passed inside `<text_unit>` and `</text_unit>`, as data, with
the keys it cites. It follows the guideline's rules for a claim (atomic,
self-contained, faithful, cited) and its claim kinds. The request has
temperature 0.

`claim-extraction@3` (2027-01-01) asks for one fact in a claim, with at most one
reported number, and resolves only what would be unclear alone: pronouns,
abbreviations, and both sides of a comparison or a p-value. It adds no dataset,
sample size or setting from another sentence. Version 2 asked for more context;
on the toy project it packed several facts into a claim, so no single passage
supported them. V0 does not score S1, so the toy project is the check.

## Live test

`tests/integration/test_claim_extraction_live.py` checks that a real
model's answers on two synthetic units pass the checks above. The
maintainer runs it before merge, with `OPENROUTER_API_KEY` set and
optionally `UTUX_LIVE_CLAIMS_MODEL` (rule 10 of the M2 plan).
