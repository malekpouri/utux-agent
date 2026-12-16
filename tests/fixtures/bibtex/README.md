# Synthetic BibTeX fixtures

Every entry here is synthetic: invented titles, authors, DOIs, arXiv ids and
PubMed ids. The files are shaped like real exports so that the reader is
tested on their layout:

- `zotero_synthetic.bib`: Zotero's BibTeX export (tab indents, `month = jan`
  macros, `doi`, `url` and arXiv `note` fields, one biblatex `date`).
- `scholar_synthetic.bib`: Google Scholar's export (`{...}` values without
  spaces, `and others`, arXiv ids only in `journal`, no DOI).
- `malformed_synthetic.bib`: two good entries and three malformed ones.
