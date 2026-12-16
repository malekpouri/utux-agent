"""A BibTeX reader on the standard library (M2-16; maintainer, 2026-12-15).

It reads what reference managers export, as Zotero and Google Scholar do:

- `@type{key, field = {...} | "..." | number | macro # ..., }`, delimited by
  braces or parentheses, with nested braces in values;
- `@string` macros, the month macros `jan` to `dec`, and `#` joining;
- `@comment` and `@preamble`, which are skipped, and free text between
  entries, which is a comment as in BibTeX.

A malformed entry is reported with its file and line, and every malformed
entry of the file is reported at once (`BibTeXError`); the file is not
used until it is fixed. A duplicate key is malformed.

Names are split on the word `and` outside braces, `and others` is dropped,
and each name is read in BibTeX's three forms: "First von Last", "von Last,
First" and "von Last, Jr, First". The particle (`van der`, `de la`) is the
run of lowercase words before the family name. A name in braces, such as
`{World Health Organization}`, is one family name. LaTeX accents and
special letters are decoded to Unicode before any name is compared.
"""

import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from utux.errors import BibTeXError
from utux.verification.existence import Reference

_ACCENTS = {
    '"': "\u0308",
    "'": "\u0301",
    "`": "\u0300",
    "^": "\u0302",
    "~": "\u0303",
    "=": "\u0304",
    ".": "\u0307",
    "c": "\u0327",
    "v": "\u030c",
    "u": "\u0306",
    "H": "\u030b",
    "k": "\u0328",
    "r": "\u030a",
    "d": "\u0323",
    "b": "\u0331",
}
_SPECIALS = {
    "ss": "\N{LATIN SMALL LETTER SHARP S}",
    "ae": "\N{LATIN SMALL LETTER AE}",
    "AE": "\N{LATIN CAPITAL LETTER AE}",
    "oe": "\N{LATIN SMALL LIGATURE OE}",
    "OE": "\N{LATIN CAPITAL LIGATURE OE}",
    "aa": "\N{LATIN SMALL LETTER A WITH RING ABOVE}",
    "AA": "\N{LATIN CAPITAL LETTER A WITH RING ABOVE}",
    "o": "\N{LATIN SMALL LETTER O WITH STROKE}",
    "O": "\N{LATIN CAPITAL LETTER O WITH STROKE}",
    "l": "\N{LATIN SMALL LETTER L WITH STROKE}",
    "L": "\N{LATIN CAPITAL LETTER L WITH STROKE}",
    "i": "i",
    "j": "j",
}
_BASE = r"(\\[ij](?![A-Za-z])|[A-Za-z])"
_SYMBOL_ACCENT = re.compile(r"\\([\"'`^~=.])\s*(?:\{\s*" + _BASE + r"\s*\}|" + _BASE + ")")
_LETTER_ACCENT = re.compile(r"\\([cvuHkrdb])(?:\s*\{\s*" + _BASE + r"\s*\}|\s+" + _BASE + ")")
_SPECIAL = re.compile(r"\\(ss|ae|AE|oe|OE|aa|AA|o|O|l|L|i|j)(?![A-Za-z])\s?")
_ESCAPED = re.compile(r"\\([&%$#_])")
_COMMAND = re.compile(r"\\[A-Za-z]+\s*")

MONTHS: Mapping[str, str] = MappingProxyType(
    {
        "jan": "January",
        "feb": "February",
        "mar": "March",
        "apr": "April",
        "may": "May",
        "jun": "June",
        "jul": "July",
        "aug": "August",
        "sep": "September",
        "oct": "October",
        "nov": "November",
        "dec": "December",
    }
)
"""BibTeX's predefined month macros."""


def _accented(match: re.Match[str]) -> str:
    accent = _ACCENTS[match.group(1)]
    base = next(g for g in match.groups()[1:] if g is not None)
    letter = _SPECIALS[base[1:]] if base.startswith("\\") else base
    return unicodedata.normalize("NFC", letter + accent)


def decode_latex(text: str) -> str:
    """The text with LaTeX accents, special letters, dashes and braces turned into Unicode."""
    text = _SYMBOL_ACCENT.sub(_accented, text)
    text = _LETTER_ACCENT.sub(_accented, text)
    text = _SPECIAL.sub(lambda m: _SPECIALS[m.group(1)], text)
    text = _ESCAPED.sub(r"\1", text)
    text = _COMMAND.sub("", text)
    text = text.replace("---", "\N{EM DASH}").replace("--", "\N{EN DASH}").replace("~", " ")
    text = text.replace("{", "").replace("}", "")
    return unicodedata.normalize("NFC", text)


def _clean(text: str) -> str:
    return " ".join(decode_latex(text).split())


# Names -------------------------------------------------------------------------------------


@dataclass(frozen=True)
class BibName:
    """One name of an author or editor field, decoded to Unicode.

    `particle` is the "von" part, such as `van der`; `family` is the name
    without it. A corporate name in braces is all `family`.
    """

    given: str
    particle: str
    family: str
    suffix: str = ""


def _words(text: str) -> list[str]:
    """Whitespace-separated words, keeping braced groups whole."""
    words: list[str] = []
    current: list[str] = []
    depth = 0
    for character in text:
        if character == "{":
            depth += 1
        elif character == "}":
            depth = max(0, depth - 1)
        if character.isspace() and depth == 0:
            if current:
                words.append("".join(current))
                current = []
        else:
            current.append(character)
    if current:
        words.append("".join(current))
    return words


def _split_commas(text: str) -> list[str]:
    parts: list[str] = []
    current: list[str] = []
    depth = 0
    for character in text:
        if character == "{":
            depth += 1
        elif character == "}":
            depth = max(0, depth - 1)
        if character == "," and depth == 0:
            parts.append("".join(current))
            current = []
        else:
            current.append(character)
    parts.append("".join(current))
    return [part.strip() for part in parts]


def _is_lower(word: str) -> bool:
    """Whether a word starts in lowercase, as BibTeX reads it; a braced group is not."""
    if word.startswith("{") and not word.startswith("{\\"):
        return False
    letters = [c for c in decode_latex(word) if c.isalpha()]
    return bool(letters) and letters[0].islower()


def _von_last(words: list[str]) -> tuple[list[str], list[str]]:
    """The particle and the family name of "von Last" words."""
    lower = [k for k in range(len(words) - 1) if _is_lower(words[k])]
    if not lower:
        return [], words
    end = lower[-1] + 1
    return words[lower[0] : end], words[end:]


def _name(text: str) -> BibName:
    parts = _split_commas(text)
    if len(parts) == 1:
        words = _words(parts[0])
        lower = [k for k in range(len(words) - 1) if _is_lower(words[k])]
        if lower:
            given, particle, family = words[: lower[0]], *_von_last(words[lower[0] :])
        else:
            given, particle, family = words[:-1], [], words[-1:]
        suffix: list[str] = []
    else:
        particle, family = _von_last(_words(parts[0]))
        suffix = _words(parts[1]) if len(parts) > 2 else []
        given = _words(parts[-1])
    return BibName(
        given=_clean(" ".join(given)),
        particle=_clean(" ".join(particle)),
        family=_clean(" ".join(family)),
        suffix=_clean(" ".join(suffix)),
    )


def parse_names(value: str) -> tuple[BibName, ...]:
    """The names of an author or editor field, split on `and`; `others` is dropped."""
    groups: list[list[str]] = [[]]
    for word in _words(value):
        if word.lower() == "and":
            groups.append([])
        else:
            groups[-1].append(word)
    names = [" ".join(group) for group in groups if group]
    return tuple(_name(name) for name in names if name.strip().lower() != "others")


# Entries -----------------------------------------------------------------------------------

_DOI_URL = re.compile(r"^https?://(?:dx\.)?doi\.org/(\S+)$", re.IGNORECASE)
_ARXIV_ID = re.compile(r"arxiv[:\s/]*(?:abs/)?(\d{4}\.\d{4,5}(?:v\d+)?)", re.IGNORECASE)


@dataclass(frozen=True)
class BibEntry:
    """One entry: its key, type, line, and field values as written (macros expanded)."""

    key: str
    entry_type: str
    line: int
    fields: Mapping[str, str] = field(default_factory=dict)

    @property
    def title(self) -> str | None:
        """The title, decoded to Unicode."""
        value = self.fields.get("title")
        return _clean(value) if value else None

    @property
    def authors(self) -> tuple[BibName, ...]:
        """The authors, in order."""
        value = self.fields.get("author")
        return parse_names(value) if value else ()

    @property
    def year(self) -> int | None:
        """The year, from `year` or else from a biblatex `date`."""
        for name in ("year", "date"):
            found = re.search(r"\b(\d{4})\b", self.fields.get(name, ""))
            if found:
                return int(found.group(1))
        return None

    @property
    def identifier(self) -> str | None:
        """`doi:`, `pmid:` or `arxiv:` and the id, from the fields that carry one."""
        doi = _clean(self.fields.get("doi", ""))
        if doi:
            url = _DOI_URL.match(doi)
            return f"doi:{url.group(1) if url else doi}"
        url = _DOI_URL.match(_clean(self.fields.get("url", "")))
        if url:
            return f"doi:{url.group(1)}"
        pmid = re.sub(r"\D", "", self.fields.get("pmid", ""))
        if pmid:
            return f"pmid:{pmid}"
        prefix = _clean(
            self.fields.get("archiveprefix", "") or self.fields.get("eprinttype", "")
        ).lower()
        eprint = _clean(self.fields.get("eprint", ""))
        if eprint and prefix == "arxiv":
            return f"arxiv:{eprint}"
        for name in ("journal", "note", "url", "howpublished", "eprint"):
            found = _ARXIV_ID.search(self.fields.get(name, ""))
            if found:
                return f"arxiv:{found.group(1)}"
        return None


def reference_of(entry: BibEntry) -> Reference:
    """The entry as the citation existence check reads it (ADR-0016).

    The first author's family name is given without its particle: the
    service's name must contain it as whole words.
    """
    authors = entry.authors
    return Reference(
        key=entry.key,
        identifier=entry.identifier,
        title=entry.title,
        first_author_family=(authors[0].family or None) if authors else None,
        year=entry.year,
    )


class _MalformedError(Exception):
    def __init__(self, position: int, problem: str) -> None:
        super().__init__(problem)
        self.position = position
        self.problem = problem


_START = re.compile(r"@\s*([A-Za-z]+)\s*([{(])")
_KEY = re.compile(r"\s*([^,\s{}()=\"#]+)\s*")
_FIELD = re.compile(r"\s*([A-Za-z][\w\-:.+]*)\s*")
_NUMBER = re.compile(r"\d+")
_MACRO = re.compile(r"[A-Za-z][\w\-:.+]*")


class _Reader:
    def __init__(self, text: str, file: str) -> None:
        self.text = text
        self.file = file
        self.macros: dict[str, str] = dict(MONTHS)

    def line(self, position: int) -> int:
        return self.text.count("\n", 0, position) + 1

    def skip_space(self, position: int) -> int:
        while position < len(self.text) and self.text[position].isspace():
            position += 1
        return position

    def braced(self, position: int, entry_start: int) -> tuple[str, int]:
        """The text inside the braces that open at `position`, and the position after them."""
        depth = 0
        for index in range(position, len(self.text)):
            if self.text[index] == "{":
                depth += 1
            elif self.text[index] == "}":
                depth -= 1
                if depth == 0:
                    return self.text[position + 1 : index], index + 1
        raise _MalformedError(entry_start, "the entry is not closed: unbalanced braces")

    def quoted(self, position: int, entry_start: int) -> tuple[str, int]:
        depth = 0
        for index in range(position + 1, len(self.text)):
            character = self.text[index]
            if character == "{":
                depth += 1
            elif character == "}":
                depth -= 1
            elif character == '"' and depth == 0:
                return self.text[position + 1 : index], index + 1
        raise _MalformedError(entry_start, "the entry is not closed: unbalanced quotes")

    def value(self, position: int, entry_start: int) -> tuple[str, int]:
        """A field value: pieces joined by `#`."""
        pieces: list[str] = []
        while True:
            position = self.skip_space(position)
            if position >= len(self.text):
                raise _MalformedError(entry_start, "the entry is not closed")
            character = self.text[position]
            if character == "{":
                piece, position = self.braced(position, entry_start)
            elif character == '"':
                piece, position = self.quoted(position, entry_start)
            elif number := _NUMBER.match(self.text, position):
                piece, position = number.group(0), number.end()
            elif macro := _MACRO.match(self.text, position):
                name = macro.group(0).lower()
                if name not in self.macros:
                    raise _MalformedError(position, f"undefined macro {macro.group(0)}")
                piece, position = self.macros[name], macro.end()
            else:
                raise _MalformedError(position, f"a value was expected, not {character!r}")
            pieces.append(piece)
            position = self.skip_space(position)
            if position < len(self.text) and self.text[position] == "#":
                position += 1
                continue
            return "".join(pieces), position

    def skip_group(self, position: int, close: str, entry_start: int) -> int:
        """The position after the group that opened just before `position`."""
        depth = 0
        for index in range(position, len(self.text)):
            character = self.text[index]
            if character == "{":
                depth += 1
            elif character == "}":
                if depth == 0 and close == "}":
                    return index + 1
                depth -= 1
            elif character == close and depth == 0:
                return index + 1
        raise _MalformedError(entry_start, "the entry is not closed: unbalanced braces")

    def fields(self, position: int, close: str, entry_start: int) -> tuple[dict[str, str], int]:
        values: dict[str, str] = {}
        while True:
            position = self.skip_space(position)
            if position >= len(self.text):
                raise _MalformedError(entry_start, "the entry is not closed")
            if self.text[position] == close:
                return values, position + 1
            name = _FIELD.match(self.text, position)
            if name is None:
                raise _MalformedError(position, "a field name was expected")
            position = name.end()
            if position >= len(self.text) or self.text[position] != "=":
                raise _MalformedError(position, f"'=' was expected after the field {name.group(1)}")
            value, position = self.value(position + 1, entry_start)
            values[name.group(1).lower()] = value
            if position < len(self.text) and self.text[position] == ",":
                position += 1
            elif position >= len(self.text):
                raise _MalformedError(entry_start, "the entry is not closed")
            elif self.text[position] != close:
                raise _MalformedError(position, "',' or the end of the entry was expected")

    def read(self) -> tuple[BibEntry, ...]:
        entries: list[BibEntry] = []
        problems: list[str] = []
        keys: set[str] = set()
        position = 0
        while start := _START.search(self.text, position):
            kind, opening = start.group(1).lower(), start.group(2)
            close = "}" if opening == "{" else ")"
            key = "?"
            try:
                if kind in ("comment", "preamble"):
                    position = self.skip_group(start.end(), close, start.start())
                    continue
                if kind == "string":
                    found, position = self.fields(start.end(), close, start.start())
                    self.macros.update(found)
                    continue
                matched = _KEY.match(self.text, start.end())
                if matched is None or not matched.group(1):
                    raise _MalformedError(start.end(), "the entry has no key")
                key = matched.group(1)
                position = matched.end()
                if position < len(self.text) and self.text[position] == ",":
                    position += 1
                elif position >= len(self.text) or self.text[position] != close:
                    raise _MalformedError(position, "',' was expected after the key")
                values, position = self.fields(position, close, start.start())
                if key in keys:
                    raise _MalformedError(start.start(), f"duplicate key {key}")
                keys.add(key)
                entries.append(
                    BibEntry(key, kind, self.line(start.start()), MappingProxyType(values))
                )
            except _MalformedError as malformed:
                problems.append(
                    f"{self.file}:{self.line(malformed.position)}: entry {key}: {malformed.problem}"
                )
                following = re.compile(r"^\s*@", re.MULTILINE).search(
                    self.text, max(malformed.position, start.end())
                )
                position = following.start() if following else len(self.text)
        if problems:
            raise BibTeXError(
                f"{self.file} has malformed entries; fix them and run again:\n"
                + "\n".join(f"  {problem}" for problem in problems)
            )
        return tuple(entries)


def parse_bibtex(text: str, file: str) -> tuple[BibEntry, ...]:
    """Read every entry of a BibTeX file.

    Args:
        text: The file's text.
        file: Its name, for the messages.

    Raises:
        BibTeXError: Some entries are malformed. The message names each by
            file and line; no entry is returned.
    """
    return _Reader(text, file).read()
