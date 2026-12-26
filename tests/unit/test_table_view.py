"""The table view `tables@1`: tables shown whole, rows with their caption and header.

After the v0 pilot (docs/eval/pilot-v0.md, section 5), S3 often labelled a
table row `partial` or `neutral` because the row came without its column
headers, and S2 and S5 saw only the top 8 rows of most tables. The passages
stay those of `passages@1`, so ids, offsets and quote checks are unchanged:

- a stored full text that is a table rendered as text (an optional caption
  paragraph, then rows of the same number of `|`-separated cells, the first
  of them the header) is recognised by a fixed rule;
- S2 and S5 see every passage of a table up to `TABLE_MAX_CHARACTERS`, in
  text order; a larger table keeps the top-k rule, with its caption and
  header always shown first;
- S3 sees a row with the table's caption and header, and with its whole row
  when the passage is a fragment of one; the sentence must still be in the
  passage.

Synthetic tables only.
"""

import json
from collections.abc import Sequence
from pathlib import Path

import pytest

from utux.errors import SemanticAgreementError
from utux.evalkit.public import render_table
from utux.interfaces.model_provider import ModelRequest, ModelResponse
from utux.providers.scripted import ScriptedModelProvider, ScriptedReply
from utux.schemas.claim_ledger import CheckedText, ExtractionQuality
from utux.schemas.source_record import SourceRecord
from utux.sources.passages import SPLITTER_VERSION, split_passages
from utux.sources.store import StoredSource
from utux.sources.tables import TABLE_MAX_CHARACTERS, TABLES_VERSION, table_view
from utux.verification.evidence import (
    FULL_TEXT_K,
    EvidenceCandidate,
    retrieval_settings,
    retrieve,
)
from utux.verification.independent import (
    INDEPENDENT_PROMPT,
    assess_independently,
    load_independent_prompt,
)
from utux.verification.semantic import AGREEMENT_PROMPT, assess_agreement, load_agreement_prompt

RECORDS = Path(__file__).resolve().parents[1] / "fixtures" / "source_record" / "valid"
SOURCE = "doi:10.0000/synthetic-table"
CLAIM = "Synthetic method A reaches 81.0 on score X."
CAPTION = "Table 9: Synthetic scores of four methods. Higher is better."
HEADER = ["Method", "Score X", "Score Y"]
ROWS = [
    ["Method A", "81.0", "60.0"],
    ["Method B", "74.0", "58.0"],
    # A full stop, a space and a capital: passages@1 cuts this row in two.
    ["Method C. Variant D", "70.0", "55.0"],
    ["Method E", "65.0", "50.0"],
]
TABLE = render_table(
    {"table_caption": CAPTION, "table_column_names": HEADER, "table_content_values": ROWS}
)
PROSE = "\n\n".join(
    f"Paragraph {n} of a synthetic paper. Method A is discussed here." for n in range(12)
)


def _large_table(rows: int) -> str:
    return render_table(
        {
            "table_caption": CAPTION,
            "table_column_names": HEADER,
            "table_content_values": [[f"Method {n}", f"{n}.0", f"{n}.5"] for n in range(rows)],
        }
    )


def _source(text: str, kind: CheckedText = CheckedText.FULL_TEXT) -> StoredSource:
    name = (
        "full_text_from_publisher.json"
        if kind is CheckedText.FULL_TEXT
        else ("abstract_from_index.json")
    )
    record = SourceRecord.from_json((RECORDS / name).read_text(encoding="utf-8"), name)
    return StoredSource(record=record.model_copy(update={"source_id": SOURCE}), text=text)


class _Caller:
    def __init__(self, answers: Sequence[object]) -> None:
        self.provider = ScriptedModelProvider(
            [ScriptedReply(content=a if isinstance(a, str) else json.dumps(a)) for a in answers]
        )
        self.calls: list[dict[str, object]] = []

    def call(self, request: ModelRequest, **options: object) -> ModelResponse:
        self.calls.append({"request": request, **options})
        return self.provider.complete(request)


def _user(caller: _Caller, index: int = 0) -> str:
    request = caller.calls[index]["request"]
    assert isinstance(request, ModelRequest)
    return request.messages[-1].content


def _text(offsets: tuple[int, int], text: str = TABLE) -> str:
    return text[offsets[0] : offsets[1]]


# Recognising a table -------------------------------------------------------------------------


def test_a_rendered_table_is_recognised_with_its_caption_header_and_rows() -> None:
    view = table_view(TABLE, CheckedText.FULL_TEXT)
    assert view is not None
    assert view.caption is not None
    assert _text(view.caption) == CAPTION
    assert _text(view.header) == "Method | Score X | Score Y"
    assert [_text(row) for row in view.rows] == [" | ".join(row) for row in ROWS]


def test_a_table_without_a_caption_is_recognised() -> None:
    text = render_table({"table_column_names": HEADER, "table_content_values": ROWS})
    view = table_view(text, CheckedText.FULL_TEXT)
    assert view is not None
    assert view.caption is None
    assert _text(view.header, text) == "Method | Score X | Score Y"


@pytest.mark.parametrize(
    "text",
    [
        pytest.param(PROSE, id="prose"),
        pytest.param(f"{CAPTION}\n\nMethod | Score X", id="a header and no row"),
        pytest.param(f"{CAPTION}\n\nA | B | C\n\nA | B", id="rows of different widths"),
        pytest.param(f"{CAPTION}\n\nA | B\n\nC | D\n\nA closing sentence.", id="prose after rows"),
        pytest.param(f"{CAPTION}\n\nA second caption.\n\nA | B\n\nC | D", id="two captions"),
        pytest.param("A\n\nB\n\nC", id="no cells"),
    ],
)
def test_other_full_texts_are_not_tables(text: str) -> None:
    assert table_view(text, CheckedText.FULL_TEXT) is None


def test_an_abstract_is_never_a_table() -> None:
    assert table_view(TABLE, CheckedText.ABSTRACT) is None


def test_each_passage_finds_its_paragraph() -> None:
    view = table_view(TABLE, CheckedText.FULL_TEXT)
    assert view is not None
    fragments = [p for p in split_passages(TABLE, CheckedText.FULL_TEXT) if "Variant D" in p.text]
    (fragment,) = fragments
    assert fragment.text == "Variant D | 70.0 | 55.0"
    paragraph = view.paragraph_of(fragment.offsets)
    assert paragraph is not None
    assert _text(paragraph) == "Method C. Variant D | 70.0 | 55.0"


# Retrieval for S2 and S5 ---------------------------------------------------------------------


def test_a_table_within_the_limit_shows_every_passage_in_text_order() -> None:
    passages = split_passages(TABLE, CheckedText.FULL_TEXT)
    assert retrieve(CLAIM, TABLE, CheckedText.FULL_TEXT) == passages


def test_a_table_over_the_limit_keeps_top_k_with_its_caption_and_header_first() -> None:
    text = _large_table(400)
    assert len(text) > TABLE_MAX_CHARACTERS
    view = table_view(text, CheckedText.FULL_TEXT)
    assert view is not None
    shown = retrieve("Method 7 reaches 7.0 on score X.", text, CheckedText.FULL_TEXT)
    caption_and_header = [
        p for p in split_passages(text, CheckedText.FULL_TEXT) if p.offsets[1] <= view.header[1]
    ]
    # The caption is two sentences, so two passages, then the header row.
    assert len(caption_and_header) == 3
    assert shown[:3] == tuple(caption_and_header)
    rows = shown[3:]
    assert len(rows) == FULL_TEXT_K
    assert "Method 7 | 7.0 | 7.5" in [p.text for p in rows]


def test_prose_full_text_keeps_the_top_k_rule() -> None:
    shown = retrieve(CLAIM, PROSE, CheckedText.FULL_TEXT)
    assert len(shown) == FULL_TEXT_K


def test_an_abstract_keeps_every_passage() -> None:
    text = "Method A reaches 81.0. Method B reaches 74.0. Method C reaches 70.0."
    assert len(retrieve(CLAIM, text, CheckedText.ABSTRACT)) == 3


def test_the_retrieval_settings_name_k_the_splitter_and_the_table_view() -> None:
    assert SPLITTER_VERSION == "passages@1"
    assert TABLES_VERSION == "tables@1"
    assert TABLE_MAX_CHARACTERS == 8000
    assert retrieval_settings() == {
        "splitter": "passages@1",
        "full_text_k": 8,
        "tables": "tables@1",
        "table_max_characters": 8000,
    }


# S3: a row with its caption and header -------------------------------------------------------


def _candidate(passage_text: str) -> EvidenceCandidate:
    passage = next(
        p for p in split_passages(TABLE, CheckedText.FULL_TEXT) if p.text == passage_text
    )
    return EvidenceCandidate(
        source_id=SOURCE,
        passage_id=passage.passage_id,
        offsets=passage.offsets,
        quote=passage.text,
        checked_text=CheckedText.FULL_TEXT,
        extraction_quality=ExtractionQuality.CLEAN,
    )


def _labels(sentence: str) -> dict[str, object]:
    return {
        "labels": [
            {"pair": "1", "label": "entails", "sentence": sentence, "rationale": "Synthetic."}
        ]
    }


def test_s3_shows_a_table_row_with_its_caption_and_header() -> None:
    caller = _Caller([_labels("Method A | 81.0")])
    agreement = assess_agreement(
        CLAIM, [_candidate("Method A | 81.0 | 60.0")], [_source(TABLE)], caller, model="s/m"
    )
    assert agreement.pairs[0].sentence == "Method A | 81.0"
    assert caller.calls[0]["prompt_version"] == AGREEMENT_PROMPT == "semantic-agreement@2"
    user = _user(caller)
    assert f"<table_caption>\n{CAPTION}\n</table_caption>" in user
    assert "<column_headers>\nMethod | Score X | Score Y\n</column_headers>" in user
    assert "<passage>\nMethod A | 81.0 | 60.0\n</passage>" in user
    # The passage is a whole row: no row block.
    assert "<row>" not in user


def test_s3_shows_the_whole_row_of_a_fragment() -> None:
    caller = _Caller([_labels("Variant D | 70.0")])
    assess_agreement(
        CLAIM, [_candidate("Variant D | 70.0 | 55.0")], [_source(TABLE)], caller, model="s/m"
    )
    assert "<row>\nMethod C. Variant D | 70.0 | 55.0\n</row>" in _user(caller)


def test_s3_shows_no_table_blocks_for_prose() -> None:
    text = "We compare methods.\n\nMethod A reached 81.0 on score X.\n\nMethod B reached 74.0."
    passage = split_passages(text, CheckedText.FULL_TEXT)[1]
    candidate = EvidenceCandidate(
        source_id=SOURCE,
        passage_id=passage.passage_id,
        offsets=passage.offsets,
        quote=passage.text,
        checked_text=CheckedText.FULL_TEXT,
        extraction_quality=ExtractionQuality.CLEAN,
    )
    caller = _Caller([_labels("Method A reached 81.0")])
    assess_agreement(CLAIM, [candidate], [_source(text)], caller, model="s/m")
    user = _user(caller)
    for tag in ("<table_caption>", "<column_headers>", "<row>"):
        assert tag not in user


def test_s3_refuses_a_sentence_taken_from_the_header_and_not_the_passage() -> None:
    header_sentence = "Method | Score X | Score Y"
    caller = _Caller([_labels(header_sentence), _labels(header_sentence)])
    with pytest.raises(SemanticAgreementError, match="not in passage 1"):
        assess_agreement(
            CLAIM, [_candidate("Method A | 81.0 | 60.0")], [_source(TABLE)], caller, model="s/m"
        )


# S5: the whole table, or its caption, header and top-k rows -----------------------------------


def _s5_answer(passage_id: str, quote: str) -> dict[str, object]:
    return {
        "sources": [
            {"source_id": SOURCE, "label": "entails", "passage_id": passage_id, "quote": quote}
        ]
    }


def test_s5_sees_every_row_of_a_table_within_the_limit() -> None:
    passages = split_passages(TABLE, CheckedText.FULL_TEXT)
    row = next(p for p in passages if p.text.startswith("Method A"))
    caller = _Caller([_s5_answer(row.passage_id, "Method A | 81.0")])
    result = assess_independently(
        CLAIM, [_source(TABLE)], caller, model="other/s5", s3_model="s/m", families={}
    )
    assert result.sources[0].quote == "Method A | 81.0"
    assert caller.calls[0]["prompt_version"] == INDEPENDENT_PROMPT == "independent-assessment@2"
    user = _user(caller)
    lines = [line for line in user.splitlines() if line.startswith("[p-")]
    assert [line.split("] ", 1)[1] for line in lines] == [p.text for p in passages]


# The prompts ---------------------------------------------------------------------------------


@pytest.mark.parametrize("prompt", [load_agreement_prompt, load_independent_prompt])
def test_the_new_prompts_describe_a_table_in_general_terms(prompt: object) -> None:
    assert callable(prompt)
    text = " ".join(prompt().text.split())
    assert "column headers" in text
    assert '" | "' in text
    for word in ("SciClaimEval", "SciFact", "BOLD", "ITALIC"):
        assert word not in text, word


def test_s3_is_told_the_table_blocks_are_context_and_not_to_quote_them() -> None:
    text = " ".join(load_agreement_prompt().text.split())
    for tag in ("<table_caption>", "<column_headers>", "<row>"):
        assert tag in text
    assert 'copy into "sentence" the one sentence of the passage' in text


def test_the_first_prompts_are_kept_unchanged() -> None:
    from importlib.resources import files

    folder = files("utux.verification").joinpath("prompts")
    s3 = folder.joinpath("semantic-agreement@1.md").read_text("utf-8")
    s5 = folder.joinpath("independent-assessment@1.md").read_text("utf-8")
    assert "<table_caption>" not in s3
    assert "column headers" not in s5


def test_a_row_with_an_empty_first_or_last_cell_keeps_its_width() -> None:
    """An empty edge cell leaves "| x" or "x |" once the paragraph is trimmed.

    The header's first cell is often empty over a column of row labels.
    """
    text = render_table(
        {
            "table_caption": CAPTION,
            "table_column_names": ["", "Score X", "Score Y"],
            "table_content_values": [["Method A", "81.0", ""], ["Method B", "74.0", "58.0"]],
        }
    )
    view = table_view(text, CheckedText.FULL_TEXT)
    assert view is not None
    assert _text(view.header, text) == "| Score X | Score Y"
    assert [_text(row, text) for row in view.rows] == [
        "Method A | 81.0 |",
        "Method B | 74.0 | 58.0",
    ]
