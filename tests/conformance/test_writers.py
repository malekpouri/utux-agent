"""M3-11: the Markdown and the LaTeX writer pass the conformance suite."""

import html
import re

import pytest
from writer_suite import WriterConformance, literature, sections

from utux.core.services import packs_directory
from utux.core.writers import LatexWriter, MarkdownWriter
from utux.errors import WriterInputError
from utux.interfaces.writer import ClaimBlock, CodeText, Writer

TEMPLATE = (packs_directory() / "generic" / "latex" / "manuscript.tex").read_text("utf-8")


class TestMarkdownWriter(WriterConformance):
    raw_markup = ("<b>", "-->", "[g](h)", "*d*", " `e`")

    def make_writer(self) -> Writer:
        return MarkdownWriter()

    def plain(self, source: str) -> str:
        shown = re.sub(r"<!--.*?-->|(?<!\\)\*\*", "", source)
        return html.unescape(re.sub(r"\\([!-/:-@\[-`{-~])", r"\1", shown))


class TestLatexWriter(WriterConformance):
    raw_markup = ("\\input", "$x$", "100% a", "a_b", " #1", " & ", "-->", " {f}")

    def make_writer(self) -> Writer:
        return LatexWriter(TEMPLATE)

    def plain(self, source: str) -> str:
        shown = re.sub(r"(?<!\\)%.*", "", source)
        shown = re.sub(r"\\textbf\{([^{}]*)\}", r"\1", shown)
        names = {
            "textbackslash": "\\",
            "textasciitilde": "~",
            "textasciicircum": "^",
            "textasciigrave": "`",
            "textless": "<",
            "textgreater": ">",
            "textbar": "|",
        }
        shown = re.sub(
            r"\\(" + "|".join(names) + r")\{\}", lambda m: f"\0{ord(names[m[1]])}\0", shown
        )
        shown = shown.replace("{[}", "[").replace("{]}", "]").replace("-{}", "-")
        shown = re.sub(r"\\([%$&#_{}])", r"\1", shown)
        return re.sub("\0(\\d+)\0", lambda m: chr(int(m[1])), shown)

    def test_the_template_must_hold_each_place_once(self) -> None:
        for broken in (TEMPLATE.replace("@@BODY@@", ""), TEMPLATE + "@@TITLE@@"):
            with pytest.raises(WriterInputError, match="template"):
                LatexWriter(broken)

    def test_text_that_looks_like_a_place_is_not_filled(self) -> None:
        rendered = self.make_writer().render(
            (), sections(CodeText(text="@@REFERENCES@@", source="synthetic")), (), ()
        )
        assert "@@REFERENCES@@" in rendered.files[0].text

    def test_a_mark_in_the_source_does_not_join_two_sentences(self) -> None:
        block = ClaimBlock(claim_id="C001")
        text = self._render(block, block, claims=(literature(),)).files[0].text
        assert re.search(r"\. % C001", text)
