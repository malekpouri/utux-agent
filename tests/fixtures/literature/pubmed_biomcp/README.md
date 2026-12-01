# Synthetic BioMCP answers

Synthetic text in the JSON shape of BioMCP 0.9.3's `search` and `get` tools
with `entity: article` and `json: true`. Every title, abstract, name and
number is invented; the PMIDs start at 9990000001, above any real one.

**Confirmed against the maintainer's recordings (2026-11-30, BioMCP
0.9.3).** The raw recordings stay outside the repository; these files take
only their structure:

- `article_known.json`: the field structure of a `get` answer for one
  article: every key and nesting of the recording, with synthetic values.
  The abstract is `abstract_text`, the authors a list of names, the date
  `YYYY-MM-DD`, the PMID a string of digits.
- `article_not_found.txt`: the error text of `get` for a missing PMID, with
  `isError` true, word for word.
- `search_unknown_field.txt`: the error text of `search` when it is given
  the field `query`, which it refuses for articles. The recorded schema of
  `search` lists `keyword` (an array of strings) as the free-text field.
- `search_comparison.json`: the field structure of a successful article
  search (`biomcp-recordings-2`), sent as `{"entity": "article",
  "keyword": [<query>], "source": "pubmed", "sort": "relevance", "limit":
  <n>, "json": true}`: its rows under `results`, each with `pmid`,
  `title`, `journal`, `date`, `source` and `is_retracted`, and no authors.

