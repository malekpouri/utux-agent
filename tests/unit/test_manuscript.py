"""M3-11: what may enter a manuscript, decided by code. All texts are synthetic."""

import json
import sys
from collections.abc import Sequence
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "conformance"))

from test_relations import _folds
from writer_suite import WORK, derived, literature, unverified

from utux.core.manuscript import (
    Assembly,
    DraftSection,
    ManuscriptDraft,
    Refusal,
    assemble,
    cited_works,
    linking_problem,
    linking_refusal,
    self_containment_problem,
)
from utux.core.relations import ROUNDING_NOTE, Related, RelationProposal, relate, shown_values
from utux.core.writers import MarkdownWriter
from utux.errors import ModelTimeoutError
from utux.interfaces.model_provider import ModelRequest, ModelResponse
from utux.interfaces.writer import attribution
from utux.providers.scripted import ScriptedModelProvider, ScriptedReply
from utux.schemas.claim_ledger import ClaimLedgerEntry
from utux.schemas.claim_limits import ClaimLimits
from utux.verification.bibtex import parse_bibtex

NAMES = ("logistic_regression", "decision_tree", "dataset_x")
LINK = "The next part turns to the results."


class _Caller:
    def __init__(self, *answers: object) -> None:
        self.asked = 0
        self.provider = ScriptedModelProvider(
            [ScriptedReply(content=json.dumps(a)) for a in answers]
        )

    def call(self, request: ModelRequest, **_: object) -> ModelResponse:
        self.asked += 1
        return self.provider.complete(request)


class _Down:
    def call(self, request: ModelRequest, **_: object) -> ModelResponse:
        raise ModelTimeoutError("synthetic")


def _limits(supported: str | None = None) -> ClaimLimits:
    limits = [
        {"id": "L001", "kind": "novelty", "text": "No search was made, so novelty is not known."},
        {"id": "L002", "kind": "gap", "text": "Left open by the works read: 2 of 8 questions."},
    ]
    if supported is not None:
        limits.append({"id": "L003", "kind": "narrower", "text": supported})
    return ClaimLimits.model_validate_json(
        json.dumps(
            {
                "schema_version": 1,
                "scope": None,
                "supported_claim": supported,
                "search_artifact": None,
                "limits": limits,
            }
        )
    )


def _relation(claim_id: str, relation: str, *numbers: int) -> ClaimLedgerEntry:
    records = _folds()
    proposal = RelationProposal.model_validate(
        {"relation": relation, "records": [f"R{n:04d}" for n in numbers]}
    )
    found = relate(proposal, records, shown_values(records))
    assert isinstance(found, Related)
    return derived(
        claim_id,
        text=found.sentence,
        relation={"kind": found.kind.value, "records": list(found.records)},
    )


def _draft(section: str, *blocks: dict[str, str]) -> ManuscriptDraft:
    return ManuscriptDraft(
        sections=[DraftSection.model_validate({"section": section, "paragraphs": [list(blocks)]})]
    )


def _assemble(
    draft: ManuscriptDraft, ledger: Sequence[ClaimLedgerEntry], **changed: object
) -> Assembly:
    given: dict[str, object] = {
        "title": "Comparison of logistic regression and decision tree",
        "ledger": ledger,
        "records": _folds(),
        "limits": _limits(),
        "works": {WORK.source_id: WORK},
        "figures": (),
        "linking": lambda text: None,
        "unchecked": 0,
    }
    return assemble(draft, **(given | changed))  # type: ignore[arg-type]


def _text(found: Assembly) -> str:
    rendered = MarkdownWriter().render(found.claims, found.sections, found.figures, found.works)
    return rendered.files[0].text.replace("\\", "")


# A claim that cannot stand alone


@pytest.mark.parametrize(
    "text",
    [
        "The p-value is less than 0.001",
        "The difference was statistically significant",
        "Method A significantly improved accuracy",
        "Method A achieved higher accuracy",
        "Method A achieved the highest accuracy",
        "Accuracy was higher than the decision tree",
        "Method A was more accurate than the others",
        "Method A outperformed it",
        "It reached an accuracy of 90%",
        "These models were tuned",
        "The former was faster than method B",
        "The proposed method reached an accuracy of 90%",
        "Method A achieved 97% versus 92% accuracy",
        "Method A had the highest accuracy among the others",
        "Method A won against its competitors",
    ],
)
def test_a_claim_that_does_not_stand_alone_is_found(text: str) -> None:
    assert self_containment_problem(text, works=1) is not None


@pytest.mark.parametrize(
    "text",
    [
        "the accuracy of method A is 97.5%",
        "method A achieved higher accuracy than method B",
        "Method A outperforms method B on image classification.",
        "The p-value of the difference between method A (90%) and method B (80%) was below 0.01",
        "Method A had a higher recall than that of method B",
        "The synthetic cohort had more than 500 patients",
        "The study tuned method A in inner folds",
        "Ten-fold cross-validation was used to evaluate the dataset",
        "Exposure A was significantly associated with outcome B",
        "Method A had the highest accuracy among method A, method B and method C",
        "Method A matches method B",
        "Synthetic illness is the most common illness in adults",
    ],
)
def test_a_claim_of_one_work_that_stands_alone_is_kept(text: str) -> None:
    assert self_containment_problem(text, works=1) is None


def test_the_study_is_not_clear_when_two_works_are_cited() -> None:
    assert self_containment_problem("The study tuned method A in inner folds", works=2) is not None


# The attribution


def _bibliography(author: str) -> str:
    return (
        f"@article{{k1,\n title = {{A synthetic title}},\n author = {{{author}}},\n"
        " year = {2023},\n doi = {10.0000/example},\n}\n"
    )


@pytest.mark.parametrize(
    ("author", "shown"),
    [
        ("Mononym", "Mononym (2023)"),
        ("Ada Doe and Bob Roe", "Doe and Roe (2023)"),
        ("Ada Doe and Bob Roe and Cy Wu", "Doe et al. (2023)"),
        # A name without a letter is not a name.
        ("Ada Doe and Bob Roe and . .", "Doe and Roe (2023)"),
        ("Ada Doe and others", "Doe et al. (2023)"),
        ("Jan van der Berg", "van der Berg (2023)"),
        ('{\\"O}zge \\"{O}zt{\\"u}rk', "Öztürk (2023)"),
        ("{Synthetic Study Group}", "Synthetic Study Group (2023)"),
    ],
)
def test_the_attribution_is_built_from_the_bibliography(author: str, shown: str) -> None:
    entries = parse_bibtex(_bibliography(author), "references.bib")
    works = cited_works(entries, {"k1": "doi:10.0000/example"}, frozenset())
    assert attribution([works["doi:10.0000/example"]]) == shown


def test_a_failed_reference_and_one_without_an_author_give_no_work() -> None:
    entries = parse_bibtex(_bibliography("Ada Doe"), "references.bib")
    citations = {"k1": "doi:10.0000/example"}
    assert cited_works(entries, citations, frozenset({"k1"})) == {}
    assert cited_works(parse_bibtex(_bibliography(". ."), "b"), citations, frozenset()) == {}


def test_two_works_are_both_named() -> None:
    other = WORK.model_copy(update={"key": "poe2021", "authors": ("Poe",), "year": 2021})
    assert attribution([WORK, other]) == "Doe et al. (2020) and Poe (2021)"


# Linking text


@pytest.mark.parametrize(
    "text",
    [
        "There were 5 folds.",
        "Two models follow.",
        "See [@doe2020].",
        "Next comes logistic regression.",
        "Decision trees come next.",
        "The accuracy follows.",
        "One model is better.",
        "The results show a clear pattern.",
        "We turn to the results.",
        "This is a novel question.",
        "First line.\nSecond line.",
    ],
)
def test_linking_text_that_may_state_something_is_refused(text: str) -> None:
    caller = _Caller()
    assert linking_problem(text, NAMES) is not None
    refused = linking_refusal(text, NAMES, caller, model="synthetic/s1")
    assert refused is not None
    assert refused[0] is Refusal.NOT_LINKING_TEXT
    assert caller.asked == 0


def test_linking_text_from_which_s1_extracts_a_claim_is_refused() -> None:
    text = "Synthetic illness is widespread in adults."
    assert linking_problem(text, NAMES) is None
    claim = {"text": text, "excerpt": text, "citations": [], "kind": "background"}
    refused = linking_refusal(text, NAMES, _Caller({"claims": [claim]}), model="synthetic/s1")
    assert refused is not None
    assert refused[0] is Refusal.STATES_A_CLAIM


def test_linking_text_that_s1_could_not_read_is_refused() -> None:
    for caller in (_Down(), _Caller("no object", "no object")):
        refused = linking_refusal(LINK, NAMES, caller, model="synthetic/s1")
        assert refused is not None
        assert refused[0] is Refusal.NOT_CHECKED


def test_linking_text_without_a_claim_is_kept() -> None:
    assert linking_refusal(LINK, NAMES, _Caller({"claims": []}), model="synthetic/s1") is None


# The assembly


def test_what_is_refused_is_left_out_and_named() -> None:
    draft = _draft(
        "introduction",
        {"claim": "C001"},
        {"claim": "C003"},
        {"claim": "C004"},
        {"claim": "C009"},
        {"text": "Bad text."},
        {"limit": "L009"},
        {"figure": "F1"},
    )
    alone = literature("C004", text="The p-value is less than 0.001.")
    found = _assemble(
        draft,
        [literature(), unverified("C003"), alone],
        linking=lambda text: (Refusal.STATES_A_CLAIM, "synthetic"),
    )
    assert [(r.item, r.reason) for r in found.refused] == [
        ("C003", Refusal.NOT_VERIFIED),
        ("C004", Refusal.NOT_SELF_CONTAINED),
        ("C009", Refusal.UNKNOWN),
        ("Bad text.", Refusal.STATES_A_CLAIM),
        ("L009", Refusal.UNKNOWN),
        ("F1", Refusal.UNKNOWN),
    ]
    text = _text(found)
    assert "Doe et al. (2020) reported that Method A outperforms method B" in text
    assert "p-value" not in text
    assert "Bad text" not in text


def test_a_claim_of_a_failed_reference_is_refused_and_its_reference_not_listed() -> None:
    found = _assemble(_draft("introduction", {"claim": "C001"}), [literature()], works={})
    assert [(r.item, r.reason) for r in found.refused] == [("C001", Refusal.NO_REFERENCE)]
    assert found.works == ()
    assert "## References" not in _text(found)


def test_a_sentence_that_code_would_not_write_now_is_refused() -> None:
    now = _relation("C002", "compare", 1, 3)
    old = now.model_copy(update={"text": now.text.replace("0.974", "0.97367")})
    found = _assemble(_draft("results", {"claim": "C002"}), [old])
    assert [(r.item, r.reason) for r in found.refused] == [("C002", Refusal.NOT_FROM_RECORDS)]
    assert "0.97367" not in _text(found)


def test_results_hold_the_table_and_every_relation_even_those_not_chosen() -> None:
    ledger = [_relation("C002", "compare", 1, 3), _relation("C005", "difference", 1, 3, 4)]
    found = _assemble(_draft("results", {"claim": "C005"}), ledger)
    text = _text(found)
    assert found.refused == ()
    for claim_id in ("C002", "C005"):
        assert text.count(f"<!-- {claim_id} ") == 1
    assert text.count(ROUNDING_NOTE) == 1
    for record, value in shown_values(_folds()).items():
        assert any(record in line and f"| {value} " in line for line in text.splitlines())


def test_limitations_hold_every_limit_word_for_word_and_nothing_can_leave_one_out() -> None:
    found = _assemble(ManuscriptDraft(sections=[]), [], unchecked=3)
    text = _text(found)
    assert found.sections.sections[-1].heading == "Limitations"
    for limit in _limits().limits:
        assert text.count(limit.text) == 1
    assert "3 statements of the literature review could not be checked" in text
    assert "verification.md" in text
    assert "could not be checked" not in _text(_assemble(ManuscriptDraft(sections=[]), []))


def test_limitations_say_when_claims_were_checked_against_abstracts_only() -> None:
    full = literature()
    evidence = json.loads(full.model_dump_json())["evidence"]
    evidence[0]["checked_text"] = "abstract"
    short = literature("C006", evidence=evidence, confidence="medium")
    draft = _draft("introduction", {"claim": "C001"}, {"claim": "C006"})
    both = _text(_assemble(draft, [full, short]))
    assert "1 of the 2 statements from the literature" in both
    assert "abstracts only" in both
    only_full = _text(_assemble(_draft("introduction", {"claim": "C001"}), [full, short]))
    assert "abstracts only" not in only_full


def test_with_a_narrower_claim_conclusions_hold_only_claims_checked_against_it() -> None:
    # The scope step compares a derived claim with the narrower claim before it
    # is verified; it never compares a literature claim.
    draft = _draft("conclusions", {"claim": "C001"}, {"claim": "C002"})
    ledger = [literature(), _relation("C002", "compare", 1, 3)]
    narrow = _limits("Only the synthetic claim is supported.")
    found = _assemble(draft, ledger, limits=narrow)
    assert [(r.item, r.reason) for r in found.refused] == [("C001", Refusal.BEYOND_SUPPORTED_CLAIM)]
    assert _assemble(draft, ledger).refused == ()
