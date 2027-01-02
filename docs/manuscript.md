# The manuscript

How a manuscript is built from checked parts (M3-11, ADR-0023). The last step of
`utux run` does it (M3-12, [The manuscript](run.md#the-manuscript)) and writes
`paper/manuscript.md`.

## Who decides what

| Part | Proposed by | Decided and worded by |
| --- | --- | --- |
| Which claim stands where | the writer role | code: see below |
| The words of a claim | nobody | the claim ledger, word for word |
| Who reported a literature claim | nobody | code, from `references.bib` |
| Sentences and the table of our results | nobody | code, from the result records |
| Linking text | the writer role | code and step S1: it may state nothing |
| Limitations | nobody | code, from `limits.json` |
| Methods | nobody | code: the plan word for word, and the run manifest |
| The abstract | the writer role, from sentences of the body | code |
| The title | nobody | the person's question or the idea's title, or code |
| Figures and captions | nobody | code, from the run manifest |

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

## A short paper

A paper is never filled up.

- A literature claim stands once in the body, and any block once in a section
  (`repeated`). The abstract may repeat what the body holds.
- A section that holds only linking text is left out (`nothing_to_link`).
- When no literature claim is used, Background says in one sentence, written by
  code, that there is none, and why when none is usable.

## Methods

`utux.core.methods.methods_section` writes two labelled parts.

- **Planned procedure:** `method.md` word for word, its version, and the person
  who approved it at the gate, or "No person approved this version."
- **What was run:** fixed sentences from the run manifest and the sidecars: the
  command, times, exit status, script version and hash, commit, image, packages,
  datasets, seeds and machine. An empty field is said to be not recorded. Seeds
  that were only found in the code are labelled "Found in the code".

Then it says what code confirmed: which plan the script was built from, and that
every planned measure has a record. It also says that code did not check each
step. [Departures](run.md#a-departure-from-the-plan) that remain are listed as
reported by the analyst and not checked.

The section is refused (`MethodsError`) when the plan or the script changed after
its version was recorded, or when the script was built from another plan or is
not the one that ran.

## The abstract, the title and the figures

- **The abstract** may name only claims and limits that stand in the body;
  anything else is refused with `not_in_body`. If it states a result, code adds
  every comparison of the results, the scope and the note on rounding.
- **The title** (`choose_title`) is the question, then the idea's title, each word
  for word, if it has at most 20 words and passes a filter. The filter refuses
  digits, comparisons and words that can hide a finding, such as "still" or "why".
  Otherwise code builds "Comparison of ... and ... on ...".
- **Figures** (`figures_of`) are the PNG files among the outputs of the execution
  whose hash is the recorded one. No step looks at a picture, and the caption
  says so.

## With verification off

`assemble(..., verification_disabled=True)` puts a fixed notice under the title
and lets in the sentences with the reason `verification_disabled`, each followed
by "(not checked)". They must still be clear alone and have their work in the
bibliography. All linking text is refused (`not_checked`), since S1 does not run.
A writer refuses such a sentence without the notice.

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

## The four checks on the finished text

`utux.core.manuscript_check.check_finished` reads the finished Markdown file line
by line and compares it with the ledger, the result records and the references as
they are then.

| Check | What must hold |
| --- | --- |
| Citation existence | Every cited work is listed and was found in this run, and no other is listed |
| Citation support | Every sentence with a claim id is the ledger's text word for word, with its own sources, and the claim is still `verified` |
| Numbers | Every number about our results is its record's value, in sentences and in the table |
| Consistency | A result record has one value in the whole text |

Every other line must be one that code wrote or a linking text that passed S1. A
line that nobody gave, or one that is missing, is a problem too.

**No model reads the finished sentences again.** The verdict of the support check
is about the same words and the same sources, which this check compares exactly. A
second reading could only add run-to-run noise.

Methods quotes `method.md`; its numbers are a plan, labelled as one, and are not
compared with the results.

## The writers

`Writer.render(claims, sections, figures, refs)` returns the source files, the
claim of each factual sentence, and the keys of the works cited.
`MarkdownWriter` writes `manuscript.md`, the only one that `utux run` uses until
M3-15. `LatexWriter` writes `manuscript.tex`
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
