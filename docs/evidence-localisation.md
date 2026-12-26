# S2: evidence localisation

RFC-001, step S2; M2-09. `utux.verification.evidence.localise_evidence`
finds the evidence for one claim in the stored texts of its cited sources.
It is composed with the other steps in M2-14.

## Retrieval

- **Passages:** each stored text is split by the shared splitter
  (`passages@1`, ADR-0015): sentences for an abstract, paragraphs and then
  sentences for a full text.
- **Ranking:** BM25, on the standard library (`bm25_scores`). Tokens are
  lower-case words and numbers, without a small fixed list of stop words,
  with `k1` 1.5, `b` 0.75 and `idf = ln((N - n + 0.5) / (n + 0.5) + 1)`
  over the passages of one source. Ties keep text order.
- **How many:** a full text keeps its top 8 passages, and an abstract keeps
  all (RFC-001 section 8). These are working values.
- **Tables:** a full text that is a table rendered as text (`tables@1`,
  [the table view](table-view.md)) shows every passage in text order, up to
  8,000 characters; a longer table shows its caption and header row, then
  its top 8 rows.
- **No embedding model in M2.** If retrieval recall on the gold `dev` split
  is too low, that is a finding for the maintainer, not a reason to add one.

## Selection and the check

A model sees the claim and the retrieved passages, each line starting with
its passage id, inside delimited blocks, as data. The prompt is
`evidence-selection@2`, and the request has temperature 0. The model
returns a verbatim quote from each passage that bears on the claim, without
judging it. A passage bears on the claim when it is about the same method,
dataset, measure or result, whether it agrees or not: a different value for
the same quantity contradicts the claim. A table is shown one row per line,
with its cells separated by ` | `, and a quote keeps any markers, symbols or
formatting of the text.

A quote is kept only if it is an exact substring of its passage after
whitespace normalisation. It is then stored as the source's own text at
its offsets, in code points of the stored text. Everything else is
discarded and counted by reason:
- `quote_not_found`: the quote is not in its passage;
- `unknown_passage`: the quote names a passage that was not shown.

Repeated quotes are kept once.

## Output and failures

Each candidate carries `source_id`, `passage_id`, `offsets`, `quote`,
`checked_text` and `extraction_quality`, from the source's record. A result
also lists the sources without stored text, and the discarded counts.

| Case | Result |
| --- | --- |
| No cited source has stored text | `no_text`; no model is called |
| No quote survives the check | `no_evidence_found` |
| An answer is not the JSON asked for | Asked once more with the problem named; a second one raises `EvidenceLocalisationError` |

## Live test

`tests/integration/test_evidence_localisation_live.py` checks that a real
model's quotes on a synthetic source pass the check. The maintainer runs it
before merge, with `OPENROUTER_API_KEY` set and optionally
`UTUX_LIVE_EVIDENCE_MODEL` (rule 10 of the M2 plan).
