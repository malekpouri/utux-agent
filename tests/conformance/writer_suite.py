"""Conformance suite for `Writer` (ADR-0023).

Every implementation must pass this suite. To run it against a writer,
subclass `WriterConformance` in a test module, name the subclass `Test...`,
and implement `make_writer` and `plain`. All claims and works are synthetic.
"""

import inspect
import json
import re
from abc import ABC, abstractmethod
from pathlib import Path

import pytest

from utux.errors import WriterInputError
from utux.interfaces.writer import (
    DISABLED_NOTICE,
    CitedWork,
    ClaimBlock,
    CodeText,
    Figure,
    FigureBlock,
    LinkingText,
    Quotation,
    RenderedManuscript,
    ResultsTable,
    Section,
    Sections,
    TableRow,
    Writer,
)
from utux.schemas.claim_ledger import ClaimLedgerEntry

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "claim_ledger" / "valid"
COMPARED = (
    "On the dataset synthetic_set (split cv5), the accuracy of model_a was greater than the "
    "accuracy of model_b: 0.95 [R0001] against 0.90 [R0002]."
)
WORK = CitedWork(
    key="doe2020",
    source_id="doi:10.0000/example",
    authors=("Doe", "Roe", "Wu"),
    year=2020,
    title="A synthetic study of 100% made-up methods",
    venue="Synthetic Letters & Notes",
    url="https://doi.org/10.0000/example",
)
UNUSED = CitedWork(
    key="poe2021",
    source_id="doi:10.0000/unused",
    authors=("Poe",),
    year=2021,
    title="A synthetic work that nothing cites",
)
FIGURE = Figure(id="F1", path="figures/synthetic_plot.png", caption="A synthetic figure.")


def literature(claim_id: str = "C001", **changed: object) -> ClaimLedgerEntry:
    document = json.loads((FIXTURES / "literature_verified.json").read_text("utf-8"))
    return ClaimLedgerEntry.model_validate_json(json.dumps(document | {"id": claim_id} | changed))


def derived(claim_id: str = "C002", **changed: object) -> ClaimLedgerEntry:
    document = json.loads((FIXTURES / "derived_verified.json").read_text("utf-8"))
    relation = {"kind": "greater", "records": ["R0001", "R0002"]}
    document |= {"id": claim_id, "text": COMPARED, "relation": relation}
    return ClaimLedgerEntry.model_validate_json(json.dumps(document | changed))


def unverified(claim_id: str) -> ClaimLedgerEntry:
    document = json.loads((FIXTURES / "unverified_not_yet_checked.json").read_text("utf-8"))
    return ClaimLedgerEntry.model_validate_json(json.dumps(document | {"id": claim_id}))


def not_checked(claim_id: str) -> ClaimLedgerEntry:
    """A sentence of the review as the ledger holds it with verification off."""
    document = json.loads((FIXTURES / "unverified_not_yet_checked.json").read_text("utf-8"))
    reason = "verification_disabled"
    source = {"evidence_type": "unchecked_source", "source_id": WORK.source_id, "reason": reason}
    document |= {"id": claim_id, "text": "Synthetic illness is common.", "type": "literature"}
    document |= {"reasons": [reason], "evidence": [source]}
    return ClaimLedgerEntry.model_validate_json(json.dumps(document))


def sections(*blocks: object, notice: str | None = None) -> Sections:
    return Sections.model_validate(
        {
            "notice": notice,
            "title": "Comparison of model_a and model_b",
            "sections": (Section.model_validate({"heading": "Results", "paragraphs": (blocks,)}),),
        }
    )


class WriterConformance(ABC):
    """Tests that every `Writer` implementation must pass."""

    raw_markup: tuple[str, ...]
    """What the source would hold if the hostile text of the suite were markup."""

    @abstractmethod
    def make_writer(self) -> Writer:
        """The writer."""

    @abstractmethod
    def plain(self, source: str) -> str:
        """What a reader sees of a source: no comments, and its escapes undone."""

    def _render(self, *blocks: object, claims: tuple[ClaimLedgerEntry, ...]) -> RenderedManuscript:
        return self.make_writer().render(claims, sections(*blocks), (FIGURE,), (WORK, UNUSED))

    def _seen(self, rendered: RenderedManuscript) -> str:
        return " ".join(self.plain(rendered.files[0].text).split())

    # Shape of the interface

    def test_is_a_writer(self) -> None:
        assert isinstance(self.make_writer(), Writer)

    def test_render_takes_its_documented_parameters(self) -> None:
        parameters = list(inspect.signature(self.make_writer().render).parameters)
        assert parameters == ["claims", "sections", "figures", "refs"]

    def test_the_same_input_gives_the_same_manuscript(self) -> None:
        blocks = (ClaimBlock(claim_id="C001"), ClaimBlock(claim_id="C002"))
        claims = (literature(), derived())
        assert self._render(*blocks, claims=claims) == self._render(*blocks, claims=claims)

    # Claims

    def test_every_factual_sentence_carries_its_claim_id(self) -> None:
        rendered = self._render(
            ClaimBlock(claim_id="C001"),
            LinkingText(text="The next part turns to the results."),
            ClaimBlock(claim_id="C002"),
            claims=(literature(), derived()),
        )
        assert [s.claim_id for s in rendered.sentences] == ["C001", "C002"]
        source, seen = rendered.files[0].text, self._seen(rendered)
        for sentence in rendered.sentences:
            # A mark in the source, which the reader never sees (maintainer, 2027-01-01).
            assert sentence.claim_id in source
            assert sentence.claim_id not in seen
            assert sentence.file == rendered.files[0].path

    def test_a_literature_claim_is_attributed_and_cited_and_not_reworded(self) -> None:
        rendered = self._render(ClaimBlock(claim_id="C001"), claims=(literature(),))
        wanted = (
            "Doe et al. (2020) reported that Method A outperforms method B on image classification"
        )
        assert wanted in self._seen(rendered)
        assert "doe2020" in rendered.files[0].text

    def test_a_result_claim_is_shown_without_its_record_marks(self) -> None:
        rendered = self._render(ClaimBlock(claim_id="C002"), claims=(derived(),))
        assert re.sub(r" \[R\d+\]", "", COMPARED) in self._seen(rendered)
        assert "R0001" in rendered.files[0].text
        assert rendered.sentences[0].text == COMPARED

    def test_a_claim_that_is_not_verified_is_refused(self) -> None:
        with pytest.raises(WriterInputError, match="C003"):
            self._render(ClaimBlock(claim_id="C003"), claims=(unverified("C003"),))

    def test_a_claim_that_is_not_given_is_refused(self) -> None:
        with pytest.raises(WriterInputError, match="C009"):
            self._render(ClaimBlock(claim_id="C009"), claims=(literature(),))

    def test_a_literature_claim_without_its_work_is_refused(self) -> None:
        with pytest.raises(WriterInputError, match="C001"):
            self.make_writer().render(
                (literature(),), sections(ClaimBlock(claim_id="C001")), (), (UNUSED,)
            )

    def test_a_derived_claim_without_its_relation_or_with_other_records_is_refused(self) -> None:
        other = {"kind": "greater", "records": ["R0001", "R0003"]}
        for relation in (None, other):
            with pytest.raises(WriterInputError, match="C002"):
                self._render(ClaimBlock(claim_id="C002"), claims=(derived(relation=relation),))

    # Verification switched off (maintainer, 2027-01-01)

    def test_an_unchecked_sentence_is_written_only_under_the_notice_and_says_so(self) -> None:
        claims, block = (not_checked("C007"),), ClaimBlock(claim_id="C007")
        for notice in (None, "Another notice."):
            with pytest.raises(WriterInputError, match="C007"):
                self.make_writer().render(claims, sections(block, notice=notice), (), (WORK,))
        rendered = self.make_writer().render(
            claims, sections(block, notice=DISABLED_NOTICE), (), (WORK,)
        )
        seen = self._seen(rendered)
        assert "reported that Synthetic illness is common (not checked)" in seen
        assert seen.index(DISABLED_NOTICE) < seen.index("Results")

    def test_the_notice_lets_no_other_unverified_claim_in(self) -> None:
        with pytest.raises(WriterInputError, match="C003"):
            self.make_writer().render(
                (unverified("C003"),),
                sections(ClaimBlock(claim_id="C003"), notice=DISABLED_NOTICE),
                (),
                (WORK,),
            )

    # Numbers, and text that is not a claim

    @pytest.mark.parametrize("text", ["There were 5 parts.", "See [@doe2020].", "See R0001 [x]."])
    def test_linking_text_with_a_number_or_a_citation_is_refused(self, text: str) -> None:
        with pytest.raises(WriterInputError):
            self._render(LinkingText(text=text), claims=())

    def test_a_table_shows_its_cells_and_marks_its_records(self) -> None:
        table = ResultsTable(
            caption="The result records.",
            header=("Measure", "Value"),
            rows=(TableRow(record_id="R0001", cells=("accuracy_mean", "0.95")),),
        )
        rendered = self._render(table, claims=())
        seen = self._seen(rendered)
        assert all(text in seen for text in ("The result records.", "accuracy_mean", "0.95"))
        assert "R0001" in rendered.files[0].text
        assert "R0001" not in seen

    def test_text_is_never_markup(self) -> None:
        hostile = r"\input{/etc/passwd} $x$ 100% a_b #1 & <b>c</b> *d* ~ ^ `e` --> | {f} [g](h)"
        rendered = self._render(CodeText(text=hostile, source="synthetic"), claims=())
        assert hostile in self._seen(rendered)
        for raw in self.raw_markup:
            assert raw not in rendered.files[0].text

    def test_a_quotation_keeps_every_word_and_line(self) -> None:
        text = "# Method\n\n1. Load 569 samples_x.\n- metric: r2\n\\input{x} <b>"
        rendered = self._render(Quotation(text=text, source="method.md"), claims=())
        seen = self._seen(rendered)
        for line in ("Method", "1. Load 569 samples_x.", "metric: r2", "\\input{x} <b>"):
            assert line in seen
        lines = [x for x in rendered.files[0].text.splitlines() if "Load" in x or "metric" in x]
        assert len(lines) == 2

    def test_control_characters_are_refused(self) -> None:
        with pytest.raises(WriterInputError):
            self._render(CodeText(text="a\x00b", source="synthetic"), claims=())

    # References and figures

    def test_only_the_references_used_are_listed(self) -> None:
        rendered = self._render(ClaimBlock(claim_id="C001"), claims=(literature(),))
        assert rendered.references == ("doe2020",)
        seen = self._seen(rendered)
        assert WORK.title in seen
        assert UNUSED.title not in seen

    def test_without_a_citation_there_is_no_reference(self) -> None:
        rendered = self._render(ClaimBlock(claim_id="C002"), claims=(derived(),))
        assert rendered.references == ()
        assert WORK.title not in self._seen(rendered)

    def test_a_figure_is_shown_with_its_caption(self) -> None:
        rendered = self._render(FigureBlock(figure_id="F1"), claims=())
        assert FIGURE.path in self.plain(rendered.files[0].text)
        assert FIGURE.caption in self._seen(rendered)

    def test_a_figure_path_that_could_be_markup_is_refused(self) -> None:
        figure = FIGURE.model_copy(update={"path": "figures/a}b.png"})
        with pytest.raises(WriterInputError, match="F1"):
            self.make_writer().render((), sections(FigureBlock(figure_id="F1")), (figure,), ())

    def test_an_unknown_figure_is_refused(self) -> None:
        with pytest.raises(WriterInputError, match="F2"):
            self._render(FigureBlock(figure_id="F2"), claims=())
