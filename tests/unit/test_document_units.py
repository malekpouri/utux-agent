"""M2-16: the text units of a Markdown document that S1 reads."""

from utux.verification.document import text_units

DOCUMENT = """# A synthetic paper

Method A is accurate [@doe2020]. It is also fast.
It runs on small machines [@roe2021].

## Methods

- We used dataset X [@doe2020].
- We split it five ways,
  as is usual.

```python
print("code is not read [@doe2020]")
```

| Model | Accuracy [@doe2020] |
| --- | --- |
| A | 0.95 |

Figure 1: Accuracy of method A [@doe2020].

Table 2. Results by dataset.

A paragraph with no citation.
"""


def test_paragraphs_and_list_items_are_units_and_the_rest_is_skipped() -> None:
    scan = text_units(DOCUMENT, "paper/main.md", cited_only=False)
    texts = [unit.text for unit in scan.units]
    assert texts == [
        "Method A is accurate [@doe2020]. It is also fast.\nIt runs on small machines [@roe2021].",
        "- We used dataset X [@doe2020].",
        "- We split it five ways,\n  as is usual.",
        "A paragraph with no citation.",
    ]
    assert scan.captions_skipped == 2
    assert scan.uncited_skipped == 0
    for unit in scan.units:
        assert unit.file == "paper/main.md"
        assert DOCUMENT[unit.start : unit.start + len(unit.text)] == unit.text


def test_only_cited_units_when_asked() -> None:
    scan = text_units(DOCUMENT, "results.md", cited_only=True)
    assert [unit.text[:12] for unit in scan.units] == ["Method A is ", "- We used da"]
    assert scan.uncited_skipped == 2


def test_an_empty_document_has_no_units() -> None:
    scan = text_units("# Only a heading\n", "x.md", cited_only=False)
    assert (scan.units, scan.captions_skipped, scan.uncited_skipped) == ((), 0, 0)
