# utux verify and utux review

`utux verify` checks the claims and numbers of a text and writes
`verification.md` (spec section 8). `utux review` records a person's
verdict on a claim. Task M2-16; the decisions are the maintainer's of
2026-12-15.

```text
utux verify [DIR]
utux verify --document FILE.md --bib FILE.bib [DIR]
utux review [DIR] CLAIM_ID verified|partially_supported|contradicted|insufficient_evidence [--note TEXT] [--by ID]
```

Both act only on a project that passes `utux validate`, and take the
project lock.

## The two modes

- **The project** (`utux verify [DIR]`). The numbers of `results.md` are
  checked against `results.jsonl` ([numeric traceability](numeric-traceability.md)).
  Its paragraphs and list items that cite a key go through S1 to S6
  ([the support check](support-check.md)), against the project's
  `references.bib` when there is one. Paragraphs without a citation are not
  sent to S1.
- **A document** (`--document FILE.md --bib FILE.bib`). The first part of the
  review-only mode. Both files are copied into the project's `paper/`
  directory when they are outside it, so that the ledger's spans name
  project files. Every paragraph and list item goes through S1 to S6, and
  the document's numbers through numeric traceability. `--document` and
  `--bib` go together; one without the other exits with status 2.

S1 reads paragraphs and list items only. Headings, fenced code, tables and
figure or table captions (a line beginning `Figure N:`, `Fig. N.` or
`Table N:`) are not read; `verification.md` says so.

## The bibliography

The BibTeX file is read by a standard-library reader
(`utux.verification.bibtex`). It accepts the exports of Zotero and Google
Scholar: `@string` macros and `#` joining, the month macros, `@comment` and
`@preamble`, braces or parentheses. LaTeX accents such as `{\"u}`, `{\'e}`
and `\c{c}` become Unicode before names are compared. Authors are split on
`and`; `Last, First`, `First Last` and particles such as `van der` and
`de la` are read as BibTeX reads them.

An entry's identifier is its `doi` (a doi.org URL is accepted), then an
arXiv id (`eprint` with `archiveprefix = {arXiv}`, or an arXiv `journal`,
as Google Scholar writes it), then a `pmid`. A malformed entry stops the
command before anything is checked, with its line: `paper.bib:2: ...`.

Each reference goes through the [citation existence check](citation-existence.md).
A PMID goes to PubMed (through BioMCP, in a project that approved it) and
then to OpenAlex.

## Sources

A reference that exists is fetched through its routes and stored in
`sources/` ([stored sources](sources.md#what-utux-verify-stores)). A claim that cites
a reference that failed the existence check, or that could not be resolved
or fetched, is `unverified`, and no model is asked about it (spec
section 8).

**A retracted work** exists and is fetched, but a claim that cites it is
`unverified` with the reason `retracted_source`, whatever the support check
finds. The command names the retracted works. The claim waits for a person, who
sees its evidence and may accept it with `utux review`, since citing a
retracted work can be deliberate
([Retracted works](citation-existence.md#retracted-works)). A decision that
needs evidence is refused for a claim that has none in the ledger.

## The cost estimate

In the document mode, before the first model call, the command estimates
the number of calls: one S1 call per text unit, and one call each of S2 to
S5 per citation of a usable reference. Each model's calls are priced at the
mean cost of its past `model_call` events in the project. There is no price
table (ADR-0007).

- A model with no past call of known cost has an unknown price. With
  `budget.allow_unknown_cost` false the command refuses and names the
  models; with true it goes on without a price.
- An estimate above what is left of the budget is refused.

Beside the estimate the command prints an upper bound that assumes one
re-ask per step: twice the estimated calls and, when every price is known,
twice the estimated price. It is labelled as an upper bound and is only
printed; the budget check uses the estimate (maintainer, 2026-12-15).

```text
Estimated model calls: 5 (about 0.5 USD from the mean cost of past calls). This is an estimate.
Upper bound, assuming one re-ask per step: 10 model calls, about 1 USD. The budget check uses the estimate.
```

The estimate is printed and logged as a `cost_estimate` event
([the event log](event-log.md)). It is an estimate, never a cost: the costs
are those the model calls report, as always.

## Numbers in the ledger

Each marked number (`[R####]`) is a `result` claim of kind `quantitative`.
Its text is its sentence, its evidence is the result record, and
`verified_by` is `numeric_check@1`.

| Finding | Status | Confidence | Reasons |
| --- | --- | --- | --- |
| none | `verified` | `high` | none |
| `value_mismatch`, `context_mismatch`, `inconsistent_number` | `contradicted` | `low` | the finding's code |
| `unknown_record` | `unverified` | `low` | `unknown_record` |
| the record's source file is a stale artifact | `unverified` | `low` | `stale_evidence` |
| the record's source file, or a file it was built from, is in doubt | `unverified` | `low` | `evidence_in_doubt` |

Stale evidence comes before the comparison: a record of a stale run backs
no verdict, whatever its value, until its stage is re-run or the artifact is
re-accepted with `utux accept` ([Stale artifacts](artifact-metadata.md#stale-artifacts)).

A file is in doubt when an interrupted stage may have written it
([Where a run starts](run.md#where-a-run-starts)). Evidence that rests on one
backs no verdict either; both reasons are given when both apply. If the text
to check is itself in doubt, such as `results.md`, the command refuses, names
it, and checks nothing.

A contradicted result claim stays `low`, as spec section 8, RFC-001
section 6 and the ledger's rules require. The verdict is deterministic,
which `verified_by` and the reason code show. A number that matches no
record blocks the text: the command says so and exits with status 1.

Each verdict has its trace, `verification/<claim_id>/<check_id>.json`, as
a support check's has (`docs/claim-ledger.md`). It holds no model call: its
`inputs` are the protocol `numeric_check@1`, the claim hash and the hash of
the record's line in `results.jsonl` under the record's id (none for an
unknown record), and its `steps.numeric` holds the record id, the number
shown, the status and the finding codes.

A run's claim ledger step also checks whether such a sentence stays within
the project's limits ([the project's claims](run.md#the-projects-claims)). `utux
verify` does not repeat that check, and does not lift its reasons
`outside_scope` and `scope_not_checked`.

An `untraced_number` is a warning in `verification.md`, not a claim. A
re-run keeps unchanged result claims as they were; a result claim without a
trace, written before traces existed, is checked again.

## verification.md

It states:

- what was checked, when, and the support check's run;
- the result. `incomplete` comes with how many statements and claims were
  not checked, each by name with its reason and with what was wrong with
  S1's answers, from whatever file or run ([what was not
  checked](support-check.md#what-was-not-checked)). `blocked` means that a
  number is not its record's value, which also stops `utux run`;
- the counts per status, and the claims waiting for human review;
- each reference: exists, removed with its reasons, not checked
  (`existence_check_incomplete`), not fetched, or metadata only, and
  whether it is retracted, a retraction notice, or of unknown status;
- each literature claim, with its reasons and evidence quotes;
- each result claim, and the untraced numbers;
- the limitations: how many stored sources are abstracts only, that
  captions, tables, headings and code are not read by S1, and that the
  steps are models while the rules are fixed.

A quote from a source that may not be redistributed is cut to 200
characters and given with its offsets. The rest of the stored text is never
written to `verification.md`.

## Exit status

`utux verify` exits with status 1 when a claim is contradicted, a number
does not match its record, the support check's run is `incomplete`, or a
statement or claim of the project is still not checked. It exits with status 0 otherwise, with 2 for wrong arguments.

## utux review

A person sets a claim's final status (RFC-001 section 4):

- `status` becomes the decision, and `human:<id>` joins `verified_by`;
- the confidence stays the machine's when the decision is the machine's
  status, and is `low` otherwise. A review never raises the confidence that
  the checked evidence gave;
- `human` keeps the machine's status and confidence. A second review
  replaces the first decision, and the machine's verdict stays as the
  machine set it.

`--by` gives the id, by default the login name, as `utux approve` does.
`unverified` is the machine's answer when it could not check, not a
person's verdict, so it is not accepted. One `verification_result` event
records the review, with the check `human_review` and the person as actor.

`utux status` shows the counts per status and the claims waiting for
review ([utux status](cli-runs.md#utux-status)).
