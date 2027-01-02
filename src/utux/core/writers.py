"""The Markdown and the LaTeX writer (ADR-0023, M3-11).

Neither calls an outside tool. All text is escaped, so nothing that a model
or a source wrote is markup or a command. Ids are comments of the format:
they are in the source and not in what a reader sees. The references are
written by code from the bibliography's fields, so no BibTeX file of outside
text reaches the compiler.
"""

import re
from collections.abc import Callable, Sequence
from typing import Protocol

from utux.errors import WriterInputError
from utux.interfaces.writer import (
    DISABLED_LEAD,
    RECORD_MARK,
    CitedWork,
    ClaimBlock,
    FactualSentence,
    Figure,
    FigureBlock,
    Quotation,
    RenderedManuscript,
    ResultsTable,
    Sections,
    SourceFile,
    attribution,
    check_manuscript,
    claim_sentence,
    works_of,
)
from utux.schemas.claim_ledger import ClaimLedgerEntry

MARKDOWN_FILE = "manuscript.md"
LATEX_FILE = "manuscript.tex"
TITLE_PLACE, BODY_PLACE, REFERENCES_PLACE = "@@TITLE@@", "@@BODY@@", "@@REFERENCES@@"

_MARKDOWN_SPECIAL = re.compile(r"([\\`*_{}\[\]<>#+|~$^@!&-])")
_LATEX_SPECIAL = {
    "\\": r"\textbackslash{}",
    "{": r"\{",
    "}": r"\}",
    "$": r"\$",
    "&": r"\&",
    "#": r"\#",
    "%": r"\%",
    "_": r"\_",
    "^": r"\textasciicircum{}",
    "~": r"\textasciitilde{}",
    "`": r"\textasciigrave{}",
    "<": r"\textless{}",
    ">": r"\textgreater{}",
    "|": r"\textbar{}",
    "[": "{[}",
    "]": "{]}",
    "\u00b1": r"\ensuremath{\pm}",
    "\u00d7": r"\ensuremath{\times}",
    "\u2212": r"\ensuremath{-}",
    "\u2264": r"\ensuremath{\leq}",
    "\u2265": r"\ensuremath{\geq}",
    "\u2248": r"\ensuremath{\approx}",
}


def escape_markdown(text: str) -> str:
    """The text as Markdown shows it, on one line."""
    line = " ".join(text.split())
    # A hyphen inside a word or a number is never markup.
    escaped = _MARKDOWN_SPECIAL.sub(r"\\\1", line)
    return re.sub(r"(?<=\w)\\-(?=\w)", "-", escaped)


def escape_latex(text: str) -> str:
    """The text as LaTeX prints it, on one line; two hyphens stay two."""
    line = " ".join(text.split())
    escaped = "".join(_LATEX_SPECIAL.get(c, c) for c in line)
    return re.sub(r"-(?=-)", "-{}", escaped)


class _Format(Protocol):
    """What differs between the two formats."""

    def escape(self, text: str) -> str: ...
    def claim(self, text: str, works: Sequence[CitedWork], ids: str) -> str: ...
    def heading(self, text: str) -> str: ...
    def notice(self, text: str) -> str: ...
    def quotation(self, text: str) -> str: ...
    def table(self, table: ResultsTable) -> str: ...
    def figure(self, figure: Figure) -> str: ...


def reference_text(work: CitedWork) -> str:
    """A reference as the Markdown list shows it, without the format's own markup."""
    url = f" <{work.url}>" if work.url else ""
    return f"- {work.key}: {attribution([work])}. {_details(work)}{url}"


def _details(work: CitedWork) -> str:
    """What a reference's line says after its authors and year."""
    parts = [work.title.rstrip(".") + "."]
    if work.venue is not None:
        parts.append(work.venue.rstrip(".") + ".")
    return " ".join(parts)


def _lead(text: str) -> tuple[str, str]:
    """The bold beginning of the notice, and the rest."""
    if not text.startswith(DISABLED_LEAD):
        return "", text
    return DISABLED_LEAD, text.removeprefix(DISABLED_LEAD).strip()


def _lines_kept(text: str, escape: Callable[[str], str], end: str) -> list[str]:
    """Each line escaped, with `end` where the next line belongs to the same paragraph."""
    lines = [escape(line) for line in text.strip().splitlines()]
    return [
        line + end if line and following else line
        for line, following in zip(lines, [*lines[1:], ""], strict=True)
    ]


def _body(
    form: _Format,
    file: str,
    claims: Sequence[ClaimLedgerEntry],
    sections: Sections,
    figures: Sequence[Figure],
    refs: Sequence[CitedWork],
) -> tuple[str, list[FactualSentence], list[CitedWork]]:
    """The sections in a format, each factual sentence, and the works cited."""
    by_id = {claim.id: claim for claim in claims}
    drawn = {figure.id: figure for figure in figures}
    sentences: list[FactualSentence] = []
    cited: dict[str, CitedWork] = {}
    parts: list[str] = [] if sections.notice is None else [form.notice(sections.notice)]
    for section in sections.sections:
        parts.append(form.heading(section.heading))
        for paragraph in section.paragraphs:
            line: list[str] = []
            for block in paragraph:
                if isinstance(block, ClaimBlock):
                    claim = by_id[block.claim_id]
                    works = works_of(claim, refs)
                    cited |= {work.key: work for work in works if work.key not in cited}
                    text = claim_sentence(claim, works)
                    marks = dict.fromkeys(RECORD_MARK.findall(text))
                    shown = form.escape(RECORD_MARK.sub("", text))
                    line.append(form.claim(shown, works, " ".join([claim.id, *marks])))
                    sentences.append(FactualSentence(claim_id=claim.id, text=f"{text}.", file=file))
                elif isinstance(block, FigureBlock | ResultsTable | Quotation):
                    if line:
                        parts.append("\n".join(line))
                        line = []
                    if isinstance(block, ResultsTable):
                        parts.append(form.table(block))
                    elif isinstance(block, Quotation):
                        parts.append(form.quotation(block.text))
                    else:
                        parts.append(form.figure(drawn[block.figure_id]))
                else:
                    line.append(form.escape(block.text))
            if line:
                parts.append("\n".join(line))
    return "\n\n".join(parts), sentences, list(cited.values())


class _Markdown:
    def __init__(self, to_project: str) -> None:
        self.to_project = to_project

    def escape(self, text: str) -> str:
        # A number or a sign at the start of a line would begin a list.
        return re.sub(r"^(\d+)([.)])(?=\s|$)", r"\1\\\2", escape_markdown(text))

    def claim(self, text: str, works: Sequence[CitedWork], ids: str) -> str:
        keys = f" [{'; '.join(f'@{w.key}' for w in works)}]" if works else ""
        return f"{text}{keys}. <!-- {ids} -->"

    def heading(self, text: str) -> str:
        return f"## {self.escape(text)}"

    def notice(self, text: str) -> str:
        lead, rest = _lead(text)
        return f"**{self.escape(lead)}** {self.escape(rest)}" if lead else self.escape(text)

    def quotation(self, text: str) -> str:
        return "\n".join(
            f"> {line}" if line else ">"
            # A backslash at the end of a line keeps the next one apart.
            for line in _lines_kept(text, self.escape, "\\")
        )

    def table(self, table: ResultsTable) -> str:
        def row(cells: Sequence[str], mark: str = "") -> str:
            return f"| {' | '.join(self.escape(c) for c in cells)}{mark} |"

        return "\n".join(
            [
                self.escape(table.caption),
                "",
                row(table.header),
                f"|{' --- |' * len(table.header)}",
                *(row(r.cells, f" <!-- {r.record_id} -->") for r in table.rows),
            ]
        )

    def figure(self, figure: Figure) -> str:
        return f"![{self.escape(figure.caption)}](<{self.to_project}{figure.path}>)"


class MarkdownWriter:
    """Writes `manuscript.md`, with Pandoc citations and a list of references.

    `to_project` leads from the manuscript's directory to the project's, such
    as `../`, so that a reader of the file sees the figures.
    """

    def __init__(self, to_project: str = "") -> None:
        self._to_project = to_project

    def render(
        self,
        claims: Sequence[ClaimLedgerEntry],
        sections: Sections,
        figures: Sequence[Figure],
        refs: Sequence[CitedWork],
    ) -> RenderedManuscript:
        """As `Writer.render`."""
        check_manuscript(claims, sections, figures, refs)
        _check_paths(figures)
        form = _Markdown(self._to_project)
        body, sentences, cited = _body(form, MARKDOWN_FILE, claims, sections, figures, refs)
        parts = [f"# {form.escape(sections.title)}", body]
        if cited:
            parts.append("## References")
            parts.append(
                "\n".join(
                    f"- {form.escape(f'{w.key}: {attribution([w])}. {_details(w)}')}"
                    + (f" <{w.url}>" if w.url else "")
                    for w in cited
                )
            )
        return RenderedManuscript(
            files=(SourceFile(path=MARKDOWN_FILE, text="\n\n".join(parts) + "\n"),),
            sentences=tuple(sentences),
            references=tuple(w.key for w in cited),
        )


class _Latex:
    def escape(self, text: str) -> str:
        return escape_latex(text)

    def claim(self, text: str, works: Sequence[CitedWork], ids: str) -> str:
        cite = f"~\\cite{{{','.join(w.key for w in works)}}}" if works else ""
        # The space before the comment is the one between two sentences.
        return f"{text}{cite}. % {ids}"

    def heading(self, text: str) -> str:
        return f"\\section{{{self.escape(text)}}}"

    def notice(self, text: str) -> str:
        lead, rest = _lead(text)
        bold = f"\\textbf{{{self.escape(lead)}}} " if lead else ""
        return f"\\noindent {bold}{self.escape(rest)}"

    def quotation(self, text: str) -> str:
        # The braces keep a star or a bracket of the next line from being an option.
        lines = _lines_kept(text, self.escape, r"\\{}")
        return "\n".join([r"\begin{quote}", *lines, r"\end{quote}"])

    def table(self, table: ResultsTable) -> str:
        def row(cells: Sequence[str]) -> str:
            return " & ".join(self.escape(c) for c in cells) + r" \\"

        return "\n".join(
            [
                r"\begin{table}[htbp]",
                r"\centering",
                f"\\caption{{{self.escape(table.caption)}}}",
                f"\\begin{{tabular}}{{{'l' * len(table.header)}}}",
                r"\hline",
                row(table.header),
                r"\hline",
                *(f"{row(r.cells)} % {r.record_id}" for r in table.rows),
                r"\hline",
                r"\end{tabular}",
                r"\end{table}",
            ]
        )

    def figure(self, figure: Figure) -> str:
        return "\n".join(
            [
                r"\begin{figure}[htbp]",
                r"\centering",
                f"\\includegraphics[width=\\linewidth]{{{figure.path}}}",
                f"\\caption{{{self.escape(figure.caption)}}}",
                r"\end{figure}",
            ]
        )


class LatexWriter:
    """Writes `manuscript.tex` from a pack's template.

    The template holds `@@TITLE@@`, `@@BODY@@` and `@@REFERENCES@@`, each once.

    Raises:
        WriterInputError: The template does not.
    """

    def __init__(self, template: str) -> None:
        for place in (TITLE_PLACE, BODY_PLACE, REFERENCES_PLACE):
            if template.count(place) != 1:
                raise WriterInputError(f"the LaTeX template must hold {place} exactly once")
        self._template = template

    def render(
        self,
        claims: Sequence[ClaimLedgerEntry],
        sections: Sections,
        figures: Sequence[Figure],
        refs: Sequence[CitedWork],
    ) -> RenderedManuscript:
        """As `Writer.render`."""
        check_manuscript(claims, sections, figures, refs)
        _check_paths(figures)
        body, sentences, cited = _body(_Latex(), LATEX_FILE, claims, sections, figures, refs)
        filled = {
            TITLE_PLACE: escape_latex(sections.title),
            BODY_PLACE: body,
            REFERENCES_PLACE: self._references(cited),
        }
        # One pass, so a place named in the text itself is not filled.
        places = re.compile("|".join(re.escape(place) for place in filled))
        fill: Callable[[re.Match[str]], str] = lambda found: filled[found.group()]  # noqa: E731
        return RenderedManuscript(
            files=(SourceFile(path=LATEX_FILE, text=places.sub(fill, self._template)),),
            sentences=tuple(sentences),
            references=tuple(w.key for w in cited),
        )

    def _references(self, cited: Sequence[CitedWork]) -> str:
        if not cited:
            return ""
        lines = [r"\begin{thebibliography}{99}"]
        for work in cited:
            url = f" \\texttt{{{escape_latex(work.url)}}}" if work.url else ""
            lines.append(f"\\bibitem{{{work.key}}} {escape_latex(attribution([work]))}.")
            lines.append(f"{escape_latex(_details(work))}{url}")
        return "\n".join([*lines, r"\end{thebibliography}"])


def _check_paths(figures: Sequence[Figure]) -> None:
    """A figure's path is written as it is, so it may hold no markup of either format."""
    for figure in figures:
        if re.fullmatch(r"[A-Za-z0-9_./-]+", figure.path) is None:
            raise WriterInputError(f"the path of {figure.id} may not be written: {figure.path!r}")
