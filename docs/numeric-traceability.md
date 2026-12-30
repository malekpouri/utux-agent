# Numeric traceability and internal consistency

M2-15. `utux.verification.numeric.check_numbers(text, file, records, relations)` checks
the numbers of a Markdown text, such as `results.md` or a manuscript,
against the project's result records. It returns findings and writes
nothing; `utux verify` (M2-16) records them, as it does the findings of S1
to S6. Every rule is deterministic. The check's version is
`numeric_check@2` (M3-10: [attribution](#attribution)). `relations` holds the sentences
that code wrote from the records.

## Where a number comes from, in v1

| Number | How it is carried | Checked by |
| --- | --- | --- |
| A computed value, a dataset statistic included | Its result record's id after it: `0.95 [R0042]` | This check |
| A number from the literature | A citation in its sentence: `[@key]` | S4 (RFC-001) |
| Anything else in Methods or Results, configuration parameters included | Nothing | Reported as `untraced_number`, a warning |

v1 has no other marker (maintainer, 2026-12-01). A marker for configuration
parameters is proposed for v2 in ADR-0022.

## Findings

| Code | Severity | When |
| --- | --- | --- |
| `value_mismatch` | error | A marked number does not equal its record's value at the precision shown |
| `unknown_record` | error | A marker names no record of the project |
| `context_mismatch` | error | A split, metric, dataset, model or unit named with the number is not the record's; `field` says which |
| `inconsistent_number` | error | The same marker carries numbers that disagree |
| `model_not_attributed`, `dataset_not_attributed`, `split_not_attributed`, `measure_not_attributed` | undecided | No pattern ties the number to its record's own, or two disagree |
| `comparison_not_checked` | undecided | The sentence compares, and no relation that code computed says the same |
| `negated_number` | undecided | The sentence holds a negation |
| `untraced_number` | warning | A number in Methods or Results with neither a marker nor a citation |

Each finding has the file, the span of the number, its place (`text`,
`table` or `caption`), the number found and, where there is one, the
record's id and the expected value or field.

An `error` makes the claim `contradicted`. An `undecided` number is not wrong,
but it is `unverified` and waits for a person.

## The rules

### At the precision shown

A marked number equals its record's value when they differ by at most half
a unit of the number's last decimal. For a record of 0.9512:
- `0.95`, `0.951` and `1.0` match;
- `0.9` and `0.952` do not.

An integer is compared to the nearest unit. A minus sign is kept. The record's tolerance is not used: a number
in a manuscript reports the record, rounded, and tolerance is for comparing
a rerun with the record (specification, section 8).

### Which number a marker takes

A marker attaches to the nearest number before it, if all of these hold:
- the number is in the same clause: no `,` `;` `:` `.` `!` `?`, bracket or
  table cell border lies between them;
- at most three words lie between them, a unit such as `s` or `%` included;
- no other number lies between them.

Years and the excluded numbers listed under "Untraced numbers" are not
candidates. Examples:
- `0.95 overall [R0001]`: the marker takes 0.95.
- `0.95 and 0.93 [R0001]`: the marker takes 0.93, and 0.95 is untraced.
- `0.95 across all the folds [R0001]`: four words lie between, so the marker
  takes nothing, and 0.95 is untraced.

A marker that takes no number, as in "see [R0001]", is not a finding.

### Context

The sentence of a marked number is read for these words:

- **Splits:**
  - test: "test split", "test set", "test data", "test fold", "held-out" and
    "hold-out";
  - validation: "validation", "dev" or "development" set, split or data;
  - training: "training" or "train" set, split or data;
  - cross-validation: "cross-validation" and "k-fold". "5-fold" or
    "five-fold" also gives the number of folds.

  A record's split `cv5`, `5fold` or `cross_validation` is cross-validation,
  `test`, `held_out` or `holdout` is test, and so on. A split the list does
  not know is not compared.
- **Metrics:** a fixed list, each with its spellings:
  - accuracy, balanced accuracy, AUC (ROC AUC, AUROC), AUPRC (average
    precision);
  - F1, macro F1, precision, recall (sensitivity), specificity;
  - RMSE, MSE, MAE, R², log loss (cross-entropy);
  - perplexity, BLEU.

  The longest spelling wins, so "balanced accuracy" is not "accuracy". A
  record's metric is read the same way, so `cv_accuracy` is accuracy. A
  metric off the list is not compared.
- **Datasets and models:** the names in the project's own records, with
  `_` and `-` read as spaces, so `logistic_regression` is "logistic
  regression".
- **Units:** a percent sign needs a record whose unit is `%`, and a record
  in `%` needs the sign. Seconds, milliseconds, minutes and hours are
  compared when written right after the number.

A sentence that names one thing of a kind must name the record's. One that
names several is read as [Attribution](#attribution) says. "On the test split"
for a `cv5` record is a `context_mismatch` on `split`: this was finding 5 of
M1-16.

A sentence is one of these:
- a sentence of a paragraph;
- a table row;
- a caption line (`Figure 1:`, `Table 2.`);
- a list item;
- a heading.

### Attribution

M3-10; `utux.verification.attribution`. A sentence can hold the right numbers
for the wrong models. So when the records in scope are of two or more models,
a fixed pattern must tie each number to its own model, whether the sentence
names two models, one or none. In scope are the records of the current
execution and those the text cites. With one model in scope, a sentence need
not name it. A dataset or a split must be tied where the sentence names two or
more. Tied to another, the number is a `context_mismatch`. With no pattern, or
with two that disagree, it is undecided. It is never passed by default.

| What | The patterns; N is a number with its marker |
| --- | --- |
| Model | "N for M", "N by M", "N (M)", "M (N)", "M: N", "M reached N" and like verbs, a second "and M N" with the verb left out, "the accuracy of M was N", "For M, the mean accuracy was N", "difference (A minus B) was N", a table row that names one model, one spread right after its number ("N ± N", "N, with a standard deviation of N"), and two lists of equal length with "respectively" |
| Folds won | "M won N", "M was more accurate in N", "M had the higher accuracy in N", "higher accuracy for M was N", "N were won by M", "tied in N". Such a count always needs one |
| Dataset, split | "N on D", "N in D", "On D, ... N" up to the next one named, and "respectively" |
| Mean, spread | A record of a standard deviation needs those words, or "±", before its number; a record of anything else must not have them |

"A minus B" is one name, a third beside A and B. The last word of a name, such
as "tree" for `decision_tree`, stands for it when no other model's name has
that word, and when the words beside it make no other name of it, as in "tree
ensemble".

**Comparisons.** A sentence with "than", "higher", "best", "won", "behind"
and the like is undecided. It passes only when a relation that code computed
from the records says the same: the same two models, the same metric and the
same direction. "Better" and "worse" never pass.

**Negation.** A sentence with "not", "never", "failed to", "no more than",
"hardly", "it is false that" and the like is undecided.

**Sentences that code wrote** from the records
(`utux.core.relations.stated_relations`) pass as a whole. Each is computed
again and must be the same, word for word, so one that was edited, or whose
records changed, is read like any other.

A property test runs every accepted form with the two names swapped, with the
other model's short name, and with no known name. None of the numbers that are
then wrong or unnamed may be verified (`tests/unit/test_attribution.py`).

**Limits.** The check reads one sentence at a time and knows only the names in
the records and its own lists.
- Right sentences are often undecided: one that names its model only in the
  sentence before, a table with the models as column headers, or free wording.
- A comparison in words that are not on the lists, such as "fell to", is not
  seen. The number is still tied to its own model.

### Consistency

Numbers carried by the same marker must agree, wherever they are: in
prose, in table cells or in captions. Two numbers agree when the coarser is
a rounding of the finer, a tie either way. So `0.95` and `0.951` agree, and
`0.95` and `0.96` do not, even when both match a record of 0.955. Only
numbers that equal their record are compared; one that does not is already
a `value_mismatch`. Matching numbers by their description, without a
marker, is left for v2.

### Untraced numbers

These are scanned:
- `results.md` and `method.md`, whole;
- in other files, the sections under the headings Method, Methods,
  Methodology, Materials and methods, Results, and Results and discussion,
  with their subsections.

A number in a sentence with a citation is carried by the citation. These
are never reported:
- years from 1900 to 2099;
- numbers after section, figure, table, equation, step, stage, algorithm,
  line, page, chapter or appendix, such as "Section 3.1" and "Figure 2a";
- ordinals, such as "2nd";
- numeric citations, such as `[3]`, `[2, 5]` and `[3–7]`;
- digits in names, such as `GPT-4`, `COVID-19`, `F1` and `cv5`;
- fold counts, such as "5-fold";
- headings, fenced and inline code, and URLs.

A marked number is checked wherever it is, in any section.

## Scoring

The numeric traceability component of the gold set does not exist in v0.
Scoring this check on it is deferred to gold v1, before M4 (RFC-002,
"Pending for gold v1"). Until then the check is tested on synthetic texts
and records only (`tests/unit/test_numeric_traceability.py`).
