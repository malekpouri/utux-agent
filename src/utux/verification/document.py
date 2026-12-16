"""The text units of a Markdown document that S1 reads (M2-16).

A unit is a paragraph or a list item, with its offsets in the file. These
are never units: headings, fenced code, tables, and figure or table
captions (a line starting `Figure N:`, `Fig. N.` or `Table N:`). Captions
are counted, so that `verification.md` can say they were not read.

With `cited_only`, as for `results.md` (maintainer, 2026-12-15), only units
with a citation key go to S1, and the others are counted.
"""

import re
from dataclasses import dataclass

from utux.verification.claims import TextUnit, citation_keys

_CAPTION = re.compile(r"^\s*(?:\*\*|_)?(?:figure|fig\.|table)\s+\d+[a-z]?[.:]", re.IGNORECASE)
_LIST_ITEM = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
_HEADING = re.compile(r"^#{1,6}\s")


@dataclass(frozen=True)
class UnitScan:
    """The units of a document, and what was left out and counted."""

    units: tuple[TextUnit, ...]
    captions_skipped: int
    uncited_skipped: int


def _blocks(text: str) -> tuple[list[tuple[int, int]], int]:
    """The spans of paragraphs and list items, and the number of captions."""
    blocks: list[tuple[int, int]] = []
    captions = 0
    start: int | None = None
    end = 0
    fenced = False
    offset = 0

    def close() -> None:
        nonlocal start
        if start is not None:
            blocks.append((start, end))
            start = None

    for line in text.splitlines(keepends=True):
        body = line.rstrip("\n").rstrip("\r")
        stripped = body.strip()
        if stripped.startswith("```"):
            close()
            fenced = not fenced
        elif fenced:
            pass
        elif not stripped or _HEADING.match(body) or stripped.startswith("|"):
            close()
        elif _CAPTION.match(body):
            close()
            captions += 1
        elif _LIST_ITEM.match(body):
            close()
            start, end = offset, offset + len(body)
        else:
            if start is None:
                start = offset
            end = offset + len(body)
        offset += len(line)
    close()
    return blocks, captions


def text_units(text: str, file: str, *, cited_only: bool) -> UnitScan:
    """The units S1 reads in a document.

    Args:
        text: The document.
        file: Its path in the project, as the units' `file`.
        cited_only: Keep only the units with a citation key.
    """
    blocks, captions = _blocks(text)
    units: list[TextUnit] = []
    uncited = 0
    for start, end in blocks:
        body = text[start:end]
        if cited_only and not citation_keys(body):
            uncited += 1
            continue
        units.append(TextUnit(file=file, start=start, text=body))
    return UnitScan(tuple(units), captions, uncited)
