"""The table view `tables@1`: a table rendered as text, seen as a table (M2-18).

Gold v0 stores a table as text: its caption, its header row and each row,
one paragraph each, with the cells of a row separated by `" | "`
(`utux.evalkit.public.render_table`). The passages of such a text are those
of `passages@1`, so ids, offsets and quote checks are unchanged. This
module only recognises the shape, so that the steps can show a row with
its caption and header (docs/table-view.md).

A stored full text is a table when, over its paragraphs:

- every paragraph is a row, a paragraph holding `" | "`, except at most
  the first, which is then the caption;
- there are at least two rows, the first of which is the header row;
- every row has the same number of cells, at least two.

A row's cells are counted with a space added at either end, because a
trimmed paragraph whose first or last cell is empty starts with `"| "` or
ends with `" |"`.

Anything else, and every abstract, is not a table. The rule uses no model.
A change of it is a new `TABLES_VERSION`.
"""

from dataclasses import dataclass

from utux.schemas.claim_ledger import CheckedText
from utux.sources.passages import paragraph_bounds

TABLES_VERSION = "tables@1"
"""The version of the rule above and of what the steps are shown."""

TABLE_MAX_CHARACTERS = 8000
"""A table up to this length is shown whole to S2 and S5; a longer one keeps top-k.

About 2,000 tokens: over three times the longest table of the gold v0 dev
split (2,553 characters), and small beside S5's prompt, which holds every
cited source. A longer table keeps the top-k rule, with its caption and
header row always shown (maintainer, 2026-12-26).
"""

CELL_SEPARATOR = " | "


@dataclass(frozen=True)
class TableView:
    """The caption, header row and data rows of a table, as offsets in its stored text."""

    caption: tuple[int, int] | None
    header: tuple[int, int]
    rows: tuple[tuple[int, int], ...]

    def paragraph_of(self, offsets: tuple[int, int]) -> tuple[int, int] | None:
        """The caption, header or row that holds a passage, or None."""
        start, end = offsets
        for paragraph in (self.caption, self.header, *self.rows):
            if paragraph is not None and paragraph[0] <= start and end <= paragraph[1]:
                return paragraph
        return None


def table_view(text: str, kind: CheckedText) -> TableView | None:
    """The table a stored text is, or None when it is not one by the rule of `tables@1`."""
    if kind is not CheckedText.FULL_TEXT:
        return None
    paragraphs = paragraph_bounds(text)
    if not paragraphs:
        return None
    first = paragraphs[0]
    caption = None if _is_row(text[first[0] : first[1]]) else first
    rows = paragraphs[1:] if caption is not None else paragraphs
    if len(rows) < 2:
        return None
    widths = set()
    for start, end in rows:
        row = text[start:end]
        if not _is_row(row):
            return None
        widths.add(_width(row))
    if len(widths) != 1:
        return None
    return TableView(caption=caption, header=rows[0], rows=tuple(rows[1:]))


def _is_row(paragraph: str) -> bool:
    return CELL_SEPARATOR in f" {paragraph} "


def _width(row: str) -> int:
    """The number of cells of a row, counting an empty first or last cell."""
    return len(f" {row} ".split(CELL_SEPARATOR))
