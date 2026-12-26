# S3: semantic agreement

RFC-001, step S3, as amended on 1 Dec 2026; M2-10.
`utux.verification.semantic.assess_agreement` labels each passage that S2
found evidence in. It is composed with the other steps in M2-14.

## Pairs and the request

- **Pairs:** each passage of S2's candidates is one claim-passage pair. Two
  quotes from one passage are one pair.
- **The request:** a model sees the claim and every pair, each passage with
  one passage of context on either side (`(none)` at the start or end of a
  text). All of it is inside delimited blocks, as data.
- **Tables:** a passage of a table (`tables@1`) is also shown with the
  table's caption (`<table_caption>`) and header row (`<column_headers>`),
  and with its whole row (`<row>`) when the passage is only part of one
  ([the table view](table-view.md)). These are context: the sentence must
  be in the passage.
- **The prompt** is `semantic-agreement@2`, with the four labels of RFC-001
  S3, and the request has temperature 0.
- **The answer:** for every pair, a label, the one sentence of the passage
  that justifies it, and a short rationale.

| Label | Meaning |
| --- | --- |
| `entails` | The passage states the claim, or the claim follows from it directly |
| `partial` | The passage supports part of the claim, or a weaker or narrower version of it |
| `neutral` | The passage is on the topic but does not settle the claim |
| `contradicts` | The passage states the opposite, or a result incompatible with the claim |

## The checks

Every pair must be labelled exactly once, with one of the four labels. The
justifying sentence must be in the passage itself, after whitespace
normalisation, not in its context. It is then stored as the source's own
text at its offsets, in code points of the stored text. An answer that
fails a check is asked once more, with the problem named; a second failure
raises `SemanticAgreementError`.

## The source label

`source_label` is a pure function of a source's pair labels, tested on
every set of them:
- **Conflicting:** a supporting passage, `entails` or `partial`, beside a
  `contradicts` one makes the source `conflicting`. This was amended on 1
  Dec 2026; before, only `entails` counted as support. The annotation
  guideline and the gold labels have it this way.
- **Otherwise the strongest label wins:** `entails` over `partial`, and
  both and `contradicts` over `neutral`.

A source with no pair has no label; S2's `no_evidence_found` and `no_text`
cover it.

## Live test

`tests/integration/test_semantic_agreement_live.py` checks two plain pairs,
one `entails` and one `contradicts`, with a real model, and that the
sentences pass the check. The maintainer runs it before merge, with
`OPENROUTER_API_KEY` set and optionally `UTUX_LIVE_AGREEMENT_MODEL` (rule
10 of the M2 plan).
