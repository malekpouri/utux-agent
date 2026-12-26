# What verification establishes

Verification of evidence support is not verification of scientific truth.
That is how RFC-001 states it, in section 1. The checks show whether the
sources a document cites, as utux stored them, support its claims as
stated. They do not show that a
source's result is correct, generalisable or reproducible.

A deterministic last step does not make a verdict correct either. S3, S4
and S5 are model outputs and can be wrong, which is why the protocol is
scored against the gold set of RFC-002. No accuracy figures exist yet: the
pilot evaluation on gold set v0 is in progress.

Each section below names one check: what a passed check establishes, and
what it does not. The linked page describes how the check works. Task
M2-20.

## The citation existence check

[Citation existence](citation-existence.md) runs before the claim checks.

- **Establishes:** the cited DOI, arXiv id or PMID resolves at Crossref,
  OpenAlex, arXiv or PubMed, and the work found matches the bibliography
  entry by the rules of ADR-0016 (title, first author, year).
- **Does not establish:** that the work is the one the author meant beyond
  those fields, or anything about its quality, review or later correction.
  A reference that fails the check, or whose check could not finish, makes
  every claim citing it `unverified`, and no model is asked about those
  claims.

## S1: claims

[Atomic claim extraction](claim-extraction.md) splits each citing sentence
into claims.

- **Establishes:** each claim is tied to an excerpt found verbatim in the
  document, and cites keys that exist in the bibliography. Every citing
  sentence gives at least one claim.
- **Does not establish:** that the split matches what the author meant. A
  sentence without a citation is not checked against any source; it is
  `insufficient_evidence` with `no_source`. Headings, code, tables and
  captions are not read.

## S2: evidence

[Evidence localisation](evidence-localisation.md) finds the passages that
bear on a claim.

- **Establishes:** every quote kept as evidence occurs word for word in the
  stored source text, after whitespace is normalised; code checks it, not a
  model.
- **Does not establish:** that all the relevant evidence was found.
  Retrieval is by keywords (BM25), and only the top 8 passages of a full
  text are shown to the model (a table is shown whole up to 8,000
  characters); an abstract may not hold the evidence at
  all. A claim with no kept quote is `insufficient_evidence`, which says
  nothing about whether the source supports it.

## S3: agreement

[Semantic agreement](semantic-agreement.md) labels each claim and passage
pair: entails, partial, neutral or contradicts.

- **Establishes:** the label comes with a sentence that occurs in the
  passage, checked by code.
- **Does not establish:** that the label is right. It is one model's
  judgement; its error rate is measured on the gold set.

## S4: scope and conditions

[Scope and conditions](scope-conditions.md) compares what the claim and the
evidence say about population, outcome, numbers, certainty and causation.

- **Establishes:** where the model's slot templates differ, fixed rules
  raise the flags of RFC-001 S4, such as overgeneralisation, a number that
  does not match at the precision shown, or causal language on
  observational evidence. Every number in a template must occur in its
  text.
- **Does not establish:** that every scope problem is found. The templates
  are model output, and a difference the model does not write down raises
  no flag. A failed S4 leaves the claim `unverified`: it was not checked.

## S5: second assessment

[Independent assessment](independent-assessment.md) asks a model of a
different family, which sees neither S3 nor S4, for its own label and
quote.

- **Establishes:** a second label, from a model of another family (ADR-0021),
  with a quote checked against the source as in S2.
- **Does not establish:** independent errors. Models of different families
  can share mistakes. An assessor that is unavailable leaves a claim with no
  other support `unverified`.

## S6: the decision

[The support decision](support-decision.md) sets the status, the
confidence and whether a person should review the claim.

- **Establishes:** the status follows from the labels, flags and failures
  by fixed, tested rules; no model output sets it. Every failure path ends
  in `unverified` or `insufficient_evidence`, never in `verified`.
- **Does not establish:** that the verdict is correct. `verified` means
  supported by the evidence that was checked, not proven true; its inputs
  from S3, S4 and S5 can be wrong.

## Numbers: numeric traceability

[Numeric traceability](numeric-traceability.md) checks the numbers of a
text against the project's result records.

- **Establishes:** a number marked `[R####]` equals its result record at
  the precision shown, and the split, metric, dataset, model and unit named
  with it are the record's. A number in Methods or Results with no marker
  is reported as `untraced_number`.
- **Does not establish:** that the computation behind a record is correct;
  that rests on the sandboxed run and its manifest. Numbers taken from the
  literature are carried by their citations and checked only through S2 to
  S5.

## See also

- [utux verify and utux review](verify.md): the command, and how a person's
  review is recorded beside the machine's verdict.
- [The support check](support-check.md): how S1 to S6 run together.
- [Scoring on the gold set](eval-verify.md): how the checks are measured.
