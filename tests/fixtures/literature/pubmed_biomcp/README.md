# Synthetic BioMCP answers, unconfirmed

Synthetic text in the JSON shape this PR assumes for BioMCP 0.9.3's
`search` and `get` tools with `entity: article` and `json: true`. The shape
is **unconfirmed**: BioMCP's documentation names some fields (authors,
journal, date, PMID, DOI) but shows no example output, and no real answer
was recorded when these were written (M2-07, 2026-11-30). Every title,
abstract, name and number is invented; the PMIDs start at 9990000001, above
any real one.

After the maintainer records real answers with `utux mcp record`, these
files take only the field structure of those answers, with synthetic text.
The raw recordings stay outside the repository.

- `search_comparison.json`: the text of a `search` answer with three rows.
- `article_known.json`: the text of a `get` answer for `pmid:9990000001`.
