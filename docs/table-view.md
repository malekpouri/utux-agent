# The table view (`tables@1`)

Gold v0 stores a table as text (`render_table`). The caption comes first,
then the header row, then each data row, one paragraph each, with the
cells of a row separated by ` | `. The passage splitter `passages@1` cuts
this text as it cuts any full text, so each row is one passage, or more
than one when a row holds a full stop followed by a capital letter.

The v0 pilot showed what that costs (`docs/eval/pilot-v0.md`, section 5):

- S3 judged a row with no column headers, so a correct row read as
  `partial` or `neutral`;
- S2 and S5 saw only the top 8 rows of 25 of the 34 dev tables, often
  without the caption or the header.

The table view fixes what the steps are shown. It does not change the
passages: their ids, offsets, and the quote and sentence checks stay those
of `passages@1`.

## Recognising a table

`utux.sources.tables.table_view(text, kind)` returns the caption, the header
row and the data rows of a stored text, or none. A stored full text is a
table when, over its paragraphs:

- every paragraph is a row, a paragraph that holds ` | `, except at most
  the first, which is then the caption;
- there are at least two rows, and the first row is the header;
- every row has the same number of cells, at least two.

Cells are counted with a space added at either end of the row. A trimmed
row whose first or last cell is empty starts with `| ` or ends with ` |`,
which is common in a header over a column of row labels. On the gold v0 dev
split the rule recognises all 34 tables and none of the 40 other sources.

An abstract is never a table, and neither is any other full text, so
abstracts and papers are shown as before. The rule uses no model. Changing
it means a new version.

## What each step is shown

| Step | A table within 8,000 characters | A longer table |
| --- | --- | --- |
| S2 | every passage, in text order | the caption and header row, then the top 8 rows by BM25 |
| S3 | the passage, with its neighbours, the table's caption and header row, and its whole row when the passage is part of one | the same |
| S5 | as S2 | as S2 |

The size limit is `TABLE_MAX_CHARACTERS`, 8,000 characters, about 2,000
tokens. That is over three times the longest dev table of gold v0 (2,553
characters), and small beside S5's prompt, which holds every cited source.

Prompts: S3 uses `semantic-agreement@2`, which explains the table blocks
and keeps the sentence in the passage. S5 uses `independent-assessment@2`,
which describes how a table is shown. S2's `evidence-selection@2` already
described a table as caption, header rows and data rows, one per line, so
it is unchanged. No prompt names a dataset.

## Where it is recorded

`evaluation.json` and every dev trace hold `retrieval`: the splitter, k,
`tables@1` and the size limit (`docs/eval-verify.md`).

## Limitations

- **Claims over several rows.** A claim such as "all values are below X"
  needs several rows. S3 still labels each passage alone, so such a claim
  stays `partial` at best. Judging the whole table as one unit would change
  S3's unit in RFC-001.
- **Tables inside a full text.** Only a text that is a table as a whole is
  recognised. A table inside a paper's full text is shown as prose, since
  today's sources do not mark tables apart.
- **Multi-row headers.** Only the first row is the header. A table whose
  header spans several rows shows the others as data rows. Every dev table
  of gold v0 has one header row; the test split was not looked at.
