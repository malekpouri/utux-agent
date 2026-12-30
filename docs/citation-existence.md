# The citation existence check

Task M2-06, `utux.verification.existence`, by the rules of ADR-0016 and
section 8 of the specification. Only these deterministic rules decide; no
model takes part.

## The rules

A reference exists when all four hold:

1. **It resolves** by its identifier, through these services in order:

   | Scheme | Services |
   | --- | --- |
   | `doi:` | Crossref, then OpenAlex |
   | `arxiv:` | arXiv, then OpenAlex |
   | `pmid:` | PubMed (through BioMCP, in a project that approved it), then OpenAlex |

   A service that says the work does not exist passes the reference on to
   the next. A reference with no identifier, or one of another scheme, is
   `not_found`.
2. **Its title matches.** Both titles are normalised: Unicode NFKC,
   diacritics folded, case folding, punctuation removed, runs of whitespace made one space. One
   minus the Levenshtein distance divided by the length of the longer title
   is at least `TITLE_SIMILARITY`, 0.9.
3. **The first author's family name matches.** The cited family name must
   appear as whole words in the service's family name where one is given, as
   by Crossref, and otherwise in its display name, as from OpenAlex and
   arXiv; a display name is never split.
   - **Name forms.** Names are compared with hyphens as word boundaries,
     diacritics folded (NFKD, combining marks dropped), and ü, ö, ä also as
     ue, oe, ae (ADR-0016, amended).
   - **Examples.** "Müller" matches "Muller" and "Mueller", "García" matches
     "José García-López", and "van der Berg" matches "Anna van der Berg".
     "Berg" does not match "Anna Bergman".
   - Titles fold diacritics too (rule 2), without the ue, oe, ae
     transliterations.
4. **The years differ by at most** `YEAR_TOLERANCE`, one, to allow a
   preprint and its published version.

Each failed rule is a reason, in this order: `not_found`, `title_mismatch`,
`author_mismatch`, `year_mismatch`. A field missing on either side fails its
rule.

## The bibliography and its claims

`check_bibliography` checks every reference and keys:

- **removed:** the references for which a rule failed, with their reasons.
  They leave the bibliography.
- **incomplete:** the references no service could answer, because each was
  unavailable, rate limited or gave an invalid answer, and none said the
  work does not exist. An outage is not evidence that a reference is
  invented, so these are kept.

An incomplete check has its own reason, `existence_check_incomplete`, never
one of the four codes of a failed rule. It appears in `BibliographyCheck.report()`:

```json
{"kept": ["real", "down"],
 "removed": {"invented": ["not_found"], "wrong": ["title_mismatch", "year_mismatch"]},
 "incomplete": {"down": "existence_check_incomplete"}}
```

`record_bibliography_check` writes one `verification_result` event per
reference ([The event log](event-log.md)): status `ok` with the outcome
`exists` or `removed`, or `error` with `existence_check_incomplete`.

`claims_to_unverify` gives the claims that cite a removed or incomplete
reference. Their status becomes `unverified` (specification section 8), the
operational state of RFC-002 section 3.

## Retracted works

A retracted work exists, so its reference is kept. The result also gives what
the service says of a retraction (ADR-0016, amended;
[The `LiteratureSource` interface](literature-source.md)):

| Status | In `verification.md` | Claims that cite it |
| --- | --- | --- |
| `retracted` | named, and listed in the summary | `unverified` with `retracted_source`, until a person accepts them |
| `retraction_notice` | named as a notice | no effect |
| `not_retracted` | nothing | no effect |
| `not_known` | "retraction status not known" | no effect |

An expression of concern or a partial retraction that Crossref reports is named
beside the reference, with no effect on its claims.

For a retracted work, rule 2 also compares the service's title without a
leading mark such as "RETRACTED: ".

References come in as `Reference` records: key, identifier, title, the first
author's family name and year. Reading them from a BibTeX file belongs to
`utux verify` (M2-16).

## Scoring

`utux.evalkit.metrics.existence_metrics` computes the metrics of RFC-002
section 7 for this component:

- the precision and recall of detecting invalid references;
- the false-alarm rate on real references.

The gold set's citation existence items are real references, and real
references with an altered title, first author or year. They are built with
the perturbations (`docs/eval/gold-v0-strategy.md`, section 6), and the
check is scored on them then.
