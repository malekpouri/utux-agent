# The manuscript

How a manuscript is built from checked parts (M3-11, ADR-0023). The step of
`utux run` that asks the writer role for a draft is M3-12; until then these
modules are a library that no command calls.

## Who decides what

| Part | Proposed by | Decided and worded by |
| --- | --- | --- |
| Which claim stands where | the writer role | code: see below |
| The words of a claim | nobody | the claim ledger, word for word |
| Who reported a literature claim | nobody | code, from `references.bib` |
| Sentences and the table of our results | nobody | code, from the result records |
| Linking text | the writer role | code and step S1: it may state nothing |
| Limitations | nobody | code, from `limits.json` |

`utux.core.manuscript.assemble` takes the draft and returns the sections, the
claims, works and figures they use, and every proposal it refused, with a
reason. A refused proposal is left out. Nothing is changed to make it pass.

## Claims

A claim is used only when its final status is `verified`, from the machine or
from `utux review`. These are refused:

| Reason | When |
| --- | --- |
| `unknown` | The id is not in the ledger |
| `not_verified` | Any other status |
| `not_from_records` | A claim about our results that is not the sentence code writes from the result records now, such as one with an earlier rounding. Run the step again |
| `no_reference` | The supporting work is not in the bibliography, failed the existence check, or has no author or year |
| `not_self_contained` | The claim is not clear alone: it points to something it does not name, or it compares or states a significance without naming both sides |
| `beyond_supported_claim` | A literature claim in the conclusions of a project whose data supports only a narrower claim. No step compares it with that claim; a derived claim was compared before it was verified |

A literature claim reads "Doe et al. (2020) reported that ... [@doe2020]." With
two authors both are named; with more, or with `and others`, `et al.` is used. A
name without a letter is not counted. "The study" or "the dataset" in a claim is
clear when it cites one work. Only works that support the claim are cited.

`not_self_contained` is decided by fixed patterns. They are strict: they refuse
some clear sentences, and they do not prove that what passes is clear.

## Linking text

Text that only joins the parts. A fixed filter refuses digits, number words,
citations, names of models, datasets and measures, and words of comparison, of
finding and of our own work (S1 is told to skip statements about the document's
own work, so the filter must catch them). What passes goes to
[S1](claim-extraction.md): a text from which it extracts any claim is refused
(`states_a_claim`), and so is one it could not read (`not_checked`).

## Results and Limitations

Results hold every relation sentence of the ledger that code can still write,
also those that the draft left out, so no comparison is dropped for how it came
out. The table holds every result record of the execution. Each record has one
rounding in the whole manuscript ([How values are
shown](run.md#how-values-are-shown)).

Limitations hold every limit of `limits.json`. They also say how many literature
claims were checked against abstracts only, and how many statements could not be
checked and are not used.

## The writers

`Writer.render(claims, sections, figures, refs)` returns the source files, the
claim of each factual sentence, and the keys of the works cited.
`MarkdownWriter` writes `manuscript.md`. `LatexWriter` writes `manuscript.tex`
from the pack's `latex/manuscript.tex`, which holds `@@TITLE@@`, `@@BODY@@` and
`@@REFERENCES@@`, each once.

- **Ids are marks in the source.** `<!-- C018 R0010 R0012 -->` or `% C018 R0010
  R0012` follows the sentence. A reader of the manuscript does not see them.
- **All text is escaped,** so nothing that a model or a source wrote is markup
  or a command. A control character is refused.
- **References** are written by code from the fields of the works cited. No
  BibTeX of outside text reaches the compiler.
- **Every writer refuses** a claim that is not verified, one without its work or
  its relation, linking text with a digit or a citation, and an unknown figure.

No PDF is made yet (M3-15), and the LaTeX source has not been compiled: model
text is compiled only in the sandbox.
