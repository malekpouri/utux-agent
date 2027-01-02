"""M3-08: stage 2 in the graph: search, novelty, and what happens to an idea.

These runs start through the library; `test_run_from_ideation.py` runs all
five stages with `utux run`. The models are scripted by prompt, the literature sources are
synthetic catalogs, nothing reaches the network and nothing is executed.
"""

import json
import os
from pathlib import Path
from typing import Any

import pytest
from literature_scripts import CLEAR, QUERY, WORKS, judge, review, scripted_sources, work
from test_ideation_stage import _critique, _idea_gate_off, _ideas
from typer.testing import CliRunner
from workflow_scripts import (
    CODE,
    METHOD,
    QUESTION,
    Raw,
    Reply,
    RoleScriptedProvider,
    configure_models,
    services,
    switch_gates_off,
)

from utux.cli import app
from utux.cli.app import _show_novelty
from utux.core.approvals import answer_approval
from utux.core.status import project_status
from utux.core.workflow import (
    WorkflowServices,
    current_artifact,
    resume_workflow,
    run_workflow,
)
from utux.errors import (
    AgentOutputError,
    IdeaNotFeasibleError,
    LiteratureRateLimitError,
    LiteratureSearchError,
    LiteratureUnavailableError,
    RunPausedError,
    RunRefusedError,
    SourceStoreError,
)
from utux.events.log import EventLog
from utux.interfaces.literature_source import RetractionStatus, WorkMetadata
from utux.schemas.approval import ApprovalKind, ApprovalRequest, Decision, load_approval_request
from utux.schemas.artifact_metadata import ArtifactState
from utux.schemas.common import Stage
from utux.schemas.event import Event, EventStatus, EventType
from utux.schemas.literature_search import (
    SEARCH_FILE,
    LiteratureSearch,
    Verdict,
    load_literature_search,
)
from utux.schemas.project_config import DataPolicy
from utux.schemas.source_record import Concern
from utux.sources.cache import ContentCache
from utux.sources.scripted import ScriptedLiteratureSource, ScriptedWork
from utux.sources.store import read_source, record_for, stored_passages, write_source
from utux.verification.claims import citation_keys
from utux.verification.document import text_units
from utux.workspace.project import init_project
from utux.workspace.staleness import files_in_doubt
from utux.workspace.validation import validate_project

HYPOTHESIS = "Synthetic hypothesis: a line fits the synthetic table.\n"
DOWN = ScriptedWork(error=LiteratureUnavailableError("a synthetic outage"))


def _critic(**changed: Any) -> Raw:
    answer = {
        "tools_feasible": True,
        "tools_reason": "Synthetic reason: it is quick.",
        "packages": ["numpy"],
        "data": "sufficient",
        "data_reason": "Synthetic reason: the table is described.",
        "supported_claim": None,
    }
    return Raw("hypothesis_critic", json.dumps(answer | changed))


CLOSE_SAME = (QUERY, judge(shares="qa", data="same"), review())
CLOSE_OTHER = (QUERY, judge(shares="qa", data="different"), review())


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    config = tmp_path / "synthetic.gitconfig"
    config.write_text(
        "[user]\n\tname = Synthetic Person\n\temail = person@example.org\n", encoding="utf-8"
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    project = init_project(tmp_path / "p", budget_usd=5, data_policy=DataPolicy.LOCAL_ONLY)
    (project / "inputs" / "question.md").write_text(QUESTION, encoding="utf-8")
    (project / "inputs" / "data.md").write_text("The synthetic table.\n", encoding="utf-8")
    configure_models(project)
    _replace(
        project,
        "    standard: scripted/standard-model\n",
        "    light: scripted/light-model\n    standard: scripted/standard-model\n"
        "    strong: another/strong-model\n",
    )
    switch_gates_off(project)
    _idea_gate_off(project)
    return project


@pytest.fixture
def hypothesis(project: Path) -> Path:
    (project / "inputs" / "question.md").unlink()
    (project / "inputs" / "hypothesis.md").write_text(HYPOTHESIS, encoding="utf-8")
    return project


def _replace(project: Path, old: str, new: str) -> None:
    config = project / "utux.yaml"
    text = config.read_text(encoding="utf-8")
    assert text.count(old) == 1, old
    config.write_text(text.replace(old, new), encoding="utf-8")


def _auto(project: Path) -> None:
    _replace(project, "  mode: guided\n", "  mode: auto\n")


def _with(
    project: Path,
    *replies: Reply,
    sources: dict[str, ScriptedLiteratureSource] | None = None,
) -> WorkflowServices:
    found = services(project, (*replies, METHOD, CODE))
    found.literature = scripted_sources() if sources is None else sources
    return found


def _run(
    project: Path,
    *replies: Reply,
    start: Stage = Stage.LITERATURE,
    to: Stage | None = None,
    sources: dict[str, ScriptedLiteratureSource] | None = None,
) -> WorkflowServices:
    found = _with(project, *replies, sources=sources)
    run_workflow(project, found, from_stage=start, to_stage=to)
    return found


def _pause(
    project: Path, *replies: Reply, start: Stage = Stage.LITERATURE
) -> tuple[ApprovalRequest, WorkflowServices]:
    found = _with(project, *replies)
    with pytest.raises(RunPausedError) as paused:
        run_workflow(project, found, from_stage=start)
    return _request(project, paused.value.approval_id), found


def _request(project: Path, approval_id: str) -> ApprovalRequest:
    return load_approval_request(project / "approvals" / f"{approval_id}.request.json")


def _provider(found: WorkflowServices) -> RoleScriptedProvider:
    assert isinstance(found.provider, RoleScriptedProvider)
    return found.provider


def _events(project: Path, kind: EventType) -> list[Event]:
    return [e for e in EventLog(project / "events.jsonl") if e.type is kind]


def _literature(project: Path) -> str:
    return (project / "literature.md").read_text(encoding="utf-8")


def _search(project: Path) -> LiteratureSearch:
    return load_literature_search(project / SEARCH_FILE)


def _nodes(project: Path) -> list[object]:
    return [e.data["node"] for e in _events(project, EventType.STAGE_START)]


# The stage


def test_stage_2_reviews_the_idea_and_the_method_reads_the_review(project: Path) -> None:
    found = _run(project, _ideas(), _critique(), *CLEAR, start=Stage.IDEATION)
    assert _nodes(project) == [
        "ideation",
        "literature",
        "methodology",
        "implementation",
        "experiment",
        "analysis",
        "ledger",
        "manuscript",
    ]
    search = _search(project)
    assert (search.idea_artifact, search.verdict, search.score) == (
        "idea-v001",
        Verdict.NO_MATCH,
        2,
    )
    inputs = {
        path: current_artifact(project, path).input_artifacts  # type: ignore[union-attr]
        for path in (SEARCH_FILE, "literature.md", "references.bib", "method.md")
    }
    assert inputs == {
        SEARCH_FILE: ("idea-v001",),
        "literature.md": ("idea-v001", "search-v001"),
        "references.bib": ("idea-v001", "search-v001"),
        "method.md": ("idea-v001", "literature-v001"),
    }
    (asked,) = _provider(found).of("methodologist")
    assert "No close match was found" in asked.messages[-1].content
    assert validate_project(project).problems == ()


def test_literature_md_names_the_queries_the_sources_the_date_and_the_works_read(
    project: Path,
) -> None:
    _run(project, _ideas(), _critique(), *CLEAR, start=Stage.IDEATION, to=Stage.LITERATURE)
    text = _literature(project)
    date = _search(project).searches[0].searched_at[:10]
    assert f"No close match was found in OpenAlex and arXiv on {date}" in text
    assert "6 works were read" in text
    assert "judged from their abstracts" in text
    assert "| line fits | OpenAlex |" in text
    assert "| line fits | arXiv |" in text
    assert "is novel" not in text


def test_every_statement_cites_a_stored_passage_by_id_in_a_form_the_support_check_reads(
    project: Path,
) -> None:
    _run(project, _ideas(), _critique(), *CLEAR, start=Stage.IDEATION, to=Stage.LITERATURE)
    passage = stored_passages(project, "doi:10.0000/w1")[1]
    cited = f"Least squares is one way to fit a line. [@example2020, {passage.passage_id}]"
    assert cited in _literature(project)
    units = text_units(_literature(project), "literature.md", cited_only=True).units
    assert [[key for key, _, _ in citation_keys(u.text)] for u in units] == [["example2020"]]
    bib = (project / "references.bib").read_text(encoding="utf-8")
    assert bib.count("@") == 1
    assert "{example2020," in bib


def test_each_stored_source_records_what_it_was_found_from(project: Path) -> None:
    _run(project, _ideas(), _critique(), *CLEAR, start=Stage.IDEATION, to=Stage.LITERATURE)
    for number in range(1, 7):
        record = read_source(project, f"doi:10.0000/w{number}").record
        assert record.found_from == ("idea-v001", "search-v001")


def test_an_answer_that_quotes_what_no_passage_says_is_asked_again_one_tier_up(
    project: Path,
) -> None:
    wrong = json.loads(judge(shares="qa").text)
    wrong["works"][0]["question_quote"]["quote"] = "asks whether a line is enough"
    replies = (QUERY, Raw("literature_judge", json.dumps(wrong)), judge(), review())
    _run(project, _ideas(), _critique(), *replies, start=Stage.IDEATION, to=Stage.LITERATURE)
    calls = [
        e
        for e in _events(project, EventType.MODEL_CALL)
        if e.prompt_version == "literature_judge@2"
    ]
    assert {e.actor for e in calls} == {"agent:literature_reviewer"}
    assert [(e.escalated_from, e.retry_reason) for e in calls] == [
        (None, None),
        ("standard", "quote_not_found"),
    ]


def test_works_are_judged_in_batches(project: Path) -> None:
    works = tuple(work(n) for n in range(1, 13))
    second = (Raw("query_writer", json.dumps({"queries": ["line fits", "table number"]})),)
    # Ten results for each query: the second query finds the same first ten.
    sources = scripted_sources(works)
    sources["arxiv"] = ScriptedLiteratureSource(works[10:], name="arxiv")
    replies = (*second, judge(10), judge(2, first=11), review())
    _run(
        project,
        _ideas(),
        _critique(),
        *replies,
        start=Stage.IDEATION,
        to=Stage.LITERATURE,
        sources=sources,
    )
    assert len(_search(project).works) == 12


def test_a_reference_that_fails_the_existence_check_is_not_in_the_bibliography(
    project: Path,
) -> None:
    other = work(1, title="Quite another synthetic title")
    sources = scripted_sources(crossref=(other, *WORKS[1:]))
    # The work whose reference failed is not offered to the reviewer.
    replies = (QUERY, judge(), review("W1.2"), review("W2.2"))
    _run(
        project,
        _ideas(),
        _critique(),
        *replies,
        start=Stage.IDEATION,
        to=Stage.LITERATURE,
        sources=sources,
    )
    bib = (project / "references.bib").read_text(encoding="utf-8")
    assert "10.0000/w2" in bib
    assert "10.0000/w1" not in bib
    assert "title_mismatch" in _literature(project)


def test_searches_are_made_afresh_and_their_date_is_theirs(project: Path, tmp_path: Path) -> None:
    sources = scripted_sources()
    for _ in range(2):
        found = _with(project, _ideas(), _critique(), *CLEAR, sources=sources)
        found.literature_cache = ContentCache(tmp_path / "cache")
        run_workflow(project, found, from_stage=Stage.IDEATION, to_stage=Stage.LITERATURE)
    calls = _events(project, EventType.LITERATURE_CALL)
    searches = [e for e in calls if e.data["operation"] == "search"]
    assert [e.data["cache_hit"] for e in searches] == [False] * 4
    fetched = [e.data["cache_hit"] for e in calls if e.data["operation"] == "fetch"]
    assert fetched == [False] * 6 + [True] * 6
    assert {(e.stage, e.run_id is not None) for e in calls} == {(Stage.LITERATURE, True)}


def test_the_estimate_covers_every_role_of_the_stage(hypothesis: Path) -> None:
    found = _with(hypothesis, _critic(), *CLEAR)
    shown: list[Any] = []
    found.estimate_shown = shown.append
    run_workflow(hypothesis, found, from_stage=Stage.LITERATURE, to_stage=Stage.LITERATURE)
    # At most eight batches of ten works and one review; standard and
    # strong for the query writer, two answers at each tier.
    assert [(e.role, e.calls, e.upper_calls) for e in shown] == [
        ("idea_critic", 1, 2),
        ("query_writer", 1, 4),
        ("literature_reviewer", 9, 36),
    ]


def test_a_new_search_keeps_a_stored_text_and_renews_what_it_was_found_from(project: Path) -> None:
    _run(project, _ideas(), _critique(), *CLEAR, start=Stage.IDEATION, to=Stage.LITERATURE)
    first = read_source(project, "doi:10.0000/w1")
    more = scripted_sources((*WORKS, work(7)))
    _run(project, judge(7), review(), to=Stage.LITERATURE, sources=more)
    again = read_source(project, "doi:10.0000/w1")
    assert again.record.found_from == ("idea-v001", "search-v002")
    assert again.record.retrieved_at == first.record.retrieved_at
    assert again.text == first.text
    # utux's own files are replaced without a copy.
    assert _events(project, EventType.FILE_KEPT) == []


def test_a_source_a_person_cited_does_not_come_to_rest_on_a_search(project: Path) -> None:
    record, text = record_for(
        "doi:10.0000/w1", WORKS[0], route="crossref", retrieved_at="2026-12-01T10:00:00Z"
    )
    (project / "sources").mkdir(exist_ok=True)
    write_source(project, record, text)
    _run(project, _ideas(), _critique(), *CLEAR, start=Stage.IDEATION, to=Stage.LITERATURE)
    assert read_source(project, "doi:10.0000/w1").record == record


def test_a_review_that_stopped_halfway_is_in_doubt_and_is_written_again(project: Path) -> None:
    replace = os.replace

    def dying(source: Any, target: Any) -> None:
        if Path(target).name == "literature-v001.json" and "staging" not in str(target):
            raise OSError("a synthetic crash")
        replace(source, target)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("utux.core.workflow.os.replace", dying)
        with pytest.raises(OSError, match="synthetic crash"):
            _run(project, _ideas(), _critique(), *CLEAR, start=Stage.IDEATION)
    assert "literature.md" in {d.path for d in files_in_doubt(project)}
    assert resume_workflow(project, _with(project)).finished
    assert validate_project(project).problems == ()


# Searches that fail


def test_a_source_that_is_down_makes_the_result_incomplete(project: Path) -> None:
    sources = scripted_sources(arxiv=ScriptedLiteratureSource((), every_call=DOWN, name="arxiv"))
    _run(
        project,
        _ideas(),
        _critique(),
        *CLEAR,
        start=Stage.IDEATION,
        to=Stage.LITERATURE,
        sources=sources,
    )
    search = _search(project)
    assert (search.verdict, search.score) == (Verdict.INCOMPLETE, None)
    text = _literature(project)
    assert "incomplete" in text
    assert "literature_unavailable" in text
    assert "No close match was found" not in text


class _Failing(ScriptedLiteratureSource):
    """A source whose first searches fail, each with the next error."""

    def __init__(self, *errors: Exception) -> None:
        super().__init__(WORKS, name="arxiv")
        self.errors = list(errors)

    def search(self, query: str, limit: int) -> tuple[WorkMetadata, ...]:
        if self.errors:
            raise self.errors.pop(0)
        return super().search(query, limit)


def test_a_failed_search_is_made_once_more_after_the_others(project: Path) -> None:
    waits: list[float] = []
    found = services(project, (_ideas(), _critique(), *CLEAR))
    found.literature = scripted_sources(arxiv=_Failing(LiteratureRateLimitError("synthetic")))
    found.wait = waits.append
    run_workflow(project, found, from_stage=Stage.IDEATION, to_stage=Stage.LITERATURE)
    search = _search(project)
    assert [(s.source, s.outcome) for s in search.searches] == [("openalex", "ok"), ("arxiv", "ok")]
    assert search.verdict is not Verdict.INCOMPLETE
    assert waits == [30.0]
    # Both tries are in the log.
    calls = [
        (e.data["source"], e.status_reason)
        for e in _events(project, EventType.LITERATURE_CALL)
        if e.data["operation"] == "search"
    ]
    assert calls == [("openalex", None), ("arxiv", "rate_limited"), ("arxiv", None)]


def test_a_search_that_fails_twice_is_named_with_its_source_and_reason(project: Path) -> None:
    failing = _Failing(LiteratureRateLimitError("synthetic"), LiteratureRateLimitError("synthetic"))
    _run(
        project,
        _ideas(),
        _critique(),
        *CLEAR,
        start=Stage.IDEATION,
        to=Stage.LITERATURE,
        sources=scripted_sources(arxiv=failing),
    )
    assert "1 of 2 searches failed: arXiv 1 (rate limit)" in _literature(project)


def test_when_every_search_fails_the_stage_fails_and_resuming_tries_again(project: Path) -> None:
    down = scripted_sources(
        openalex=ScriptedLiteratureSource((), every_call=DOWN, name="openalex"),
        arxiv=ScriptedLiteratureSource((), every_call=DOWN, name="arxiv"),
    )
    with pytest.raises(LiteratureSearchError, match="every search failed"):
        _run(project, _ideas(), _critique(), QUERY, start=Stage.IDEATION, sources=down)
    (error,) = _events(project, EventType.ERROR)
    assert error.status_reason == "literature_search_failed"
    assert not (project / "literature.md").exists()
    found = _with(project, judge(), review())
    assert resume_workflow(project, found).finished
    assert _search(project).score == 2


def test_local_only_makes_no_search_and_says_so(project: Path) -> None:
    sources = {
        name: ScriptedLiteratureSource(WORKS, name=name, is_external=True)
        for name in ("openalex", "arxiv", "crossref")
    }
    found = _run(project, _ideas(), _critique(), start=Stage.IDEATION, sources=sources)
    assert _search(project).verdict is Verdict.NO_SEARCH
    assert "no search was made" in _literature(project)
    assert [s.calls for s in sources.values()] == [0, 0, 0]
    assert _provider(found).of("query_writer") == []


def test_too_few_works_read_is_no_score_and_unread_works_are_listed(project: Path) -> None:
    works = (*WORKS[:4], *(work(n, text=False) for n in range(5, 9)))
    _run(
        project,
        _ideas(),
        _critique(),
        QUERY,
        judge(4),
        review(),
        start=Stage.IDEATION,
        to=Stage.LITERATURE,
        sources=scripted_sources(works),
    )
    search = _search(project)
    assert (search.verdict, search.score) == (Verdict.TOO_FEW_READ, None)
    text = _literature(project)
    assert "too few works read to judge" in text
    assert "A line fits table number 7" in text
    assert "no_abstract" in text


def test_unread_works_that_may_be_close_are_named_everywhere(project: Path) -> None:
    works = (*WORKS, work(7, text=False), work(8, text=False))
    found = _with(
        project,
        _ideas(),
        _critique(),
        QUERY,
        judge(titles=("U2",)),
        review(),
        sources=scripted_sources(works),
    )
    shown: list[str] = []
    found.novelty_shown = shown.append
    run_workflow(project, found, from_stage=Stage.IDEATION, to_stage=Stage.LITERATURE)
    (asked,) = _provider(found).of("literature_judge")
    assert "U2: A line fits table number 8 (2020)" in asked.messages[-1].content
    search = _search(project)
    assert [w.may_be_close for w in search.works] == [None] * 6 + [False, True]
    assert search.score == 2
    named = "may be close by title: A line fits table number 8 (doi:10.0000/w8)"
    status = CliRunner().invoke(app, ["status", str(project)]).output
    (told,) = shown
    for text in (_literature(project), status, told):
        assert named in text


@pytest.mark.parametrize("status", ["retracted", "retraction_notice"])
@pytest.mark.parametrize("known_by", ["openalex", "crossref"])
def test_a_retracted_work_or_notice_is_left_out(project: Path, status: str, known_by: str) -> None:
    gone = work(7, retraction=RetractionStatus(status))
    # When OpenAlex does not know it, Crossref is asked before the work is read.
    found = gone if known_by == "openalex" else work(7)
    provider = _run(
        project,
        _ideas(),
        _critique(),
        *CLEAR,
        start=Stage.IDEATION,
        to=Stage.LITERATURE,
        sources=scripted_sources((*WORKS, found), (*WORKS, gone)),
    )
    search = _search(project)
    assert [w.not_read_reason for w in search.works] == [None] * 6 + [status]
    assert (search.works[6].source_id, search.works[6].judgement) == (None, None)
    (asked,) = _provider(provider).of("literature_judge")
    assert "table number 7" not in asked.messages[-1].content
    assert "w7" not in (project / "references.bib").read_text(encoding="utf-8")
    text = _literature(project)
    assert f"not read: {status}" in text
    assert "1 retracted work or retraction notice was left out" in text
    with pytest.raises(SourceStoreError):
        read_source(project, "doi:10.0000/w7")


def test_a_work_under_a_concern_is_read_and_the_concern_is_shown(project: Path) -> None:
    concerned = work(2, concerns=(Concern.EXPRESSION_OF_CONCERN,))
    unread = work(7, text=False, concerns=(Concern.PARTIAL_RETRACTION,))
    _run(
        project,
        _ideas(),
        _critique(),
        *CLEAR,
        start=Stage.IDEATION,
        to=Stage.LITERATURE,
        # Only Crossref reports them.
        sources=scripted_sources(
            (*WORKS, work(7, text=False)), (WORKS[0], concerned, *WORKS[2:], unread)
        ),
    )
    search = _search(project)
    assert [w.concerns for w in search.works] == [
        (), ("expression_of_concern",), (), (), (), (), ("partial_retraction",)
    ]  # fmt: skip
    assert search.score == 2
    text = _literature(project)
    assert "read; it has an expression of concern" in text
    assert "not read: no_abstract; it has a partial retraction" in text


def test_retracted_works_leave_too_few_to_judge(project: Path) -> None:
    gone = tuple(work(n, retraction=RetractionStatus.RETRACTED) for n in range(5, 9))
    _run(
        project,
        _ideas(),
        _critique(),
        QUERY,
        judge(4),
        review(),
        start=Stage.IDEATION,
        to=Stage.LITERATURE,
        sources=scripted_sources((*WORKS[:4], *gone)),
    )
    assert _search(project).verdict is Verdict.TOO_FEW_READ


def test_when_crossref_is_down_openalex_decides_and_nothing_uncited_enters(project: Path) -> None:
    down = ScriptedLiteratureSource(
        (),
        every_call=ScriptedWork.failing(LiteratureUnavailableError("synthetic")),
        name="crossref",
    )
    gone = work(7, retraction=RetractionStatus.RETRACTED)
    _run(
        project,
        _ideas(),
        _critique(),
        *CLEAR,
        start=Stage.IDEATION,
        to=Stage.LITERATURE,
        sources=scripted_sources((*WORKS, gone)) | {"crossref": down},
    )
    assert _search(project).works[6].not_read_reason == "retracted"


def test_titles_are_judged_when_no_work_could_be_read(project: Path) -> None:
    works = tuple(work(n, text=False) for n in range(1, 4))
    _run(
        project,
        _ideas(),
        _critique(),
        QUERY,
        judge(0, titles=("U1",)),
        start=Stage.IDEATION,
        to=Stage.LITERATURE,
        sources=scripted_sources(works),
    )
    assert _search(project).verdict is Verdict.TOO_FEW_READ
    assert "may be close by title: A line fits table number 1" in _literature(project)


def test_a_possible_close_match_is_stated_and_neither_pauses_nor_routes_back(
    hypothesis: Path,
) -> None:
    _run(hypothesis, _critic(), QUERY, judge(shares="aQ"), review())
    search = _search(hypothesis)
    assert (search.verdict, search.score) == (Verdict.POSSIBLE_CLOSE, 1)
    assert _events(hypothesis, EventType.ROUTE_BACK) == []
    assert _events(hypothesis, EventType.APPROVAL_REQUESTED) == []
    status = CliRunner().invoke(app, ["status", str(hypothesis)]).output
    for text in (_literature(hypothesis), status):
        assert "possible close match, not settled by the abstract" in text
        assert "A line fits table number 1 (doi:10.0000/w1)" in text
        assert "No close match was found" not in text
    # The table shows what was not settled, and not as a "no".
    assert "| not stated | " in _literature(hypothesis)


def test_the_command_line_prints_the_novelty(capsys: pytest.CaptureFixture[str]) -> None:
    _show_novelty("a synthetic result.")
    assert capsys.readouterr().out == "Novelty: a synthetic result.\n"


# A generated idea


@pytest.mark.parametrize("auto", [False, True])
def test_a_generated_idea_that_is_not_novel_goes_back_to_stage_1(project: Path, auto: bool) -> None:
    if auto:
        _auto(project)
    replies = (_ideas(), _critique(), *CLOSE_SAME, _ideas("Second"), _critique(), *CLEAR)
    found = _run(project, *replies, start=Stage.IDEATION)
    (route,) = _events(project, EventType.ROUTE_BACK)
    assert route.data == {
        "from_stage": "literature",
        "to_stage": "ideation",
        "finding": "close_match_same_data",
        "attempt": 1,
        "cap": 2,
        "evidence": "A line fits table number 1 (doi:10.0000/w1)",
    }
    second = _provider(found).of("ideator")[1].messages[-1].content
    # The reason, with the passage that shows it.
    assert "asks if a line fits a table" in second
    assert "uses the least squares method" in second
    assert "A line fits table number 1" in second
    assert _search(project).idea_artifact == "idea-v002"
    assert _events(project, EventType.APPROVAL_REQUESTED) == []


def test_the_route_back_stops_at_the_retry_cap(project: Path) -> None:
    one = (_ideas(), _critique(), *CLOSE_SAME)
    with pytest.raises(RunPausedError) as paused:
        _run(project, *one, *one, *one, start=Stage.IDEATION)
    assert _request(project, paused.value.approval_id).kind is ApprovalKind.RETRY_LIMIT
    routes = [e.status for e in _events(project, EventType.ROUTE_BACK)]
    assert routes == [EventStatus.OK, EventStatus.OK, EventStatus.REFUSED]


def test_other_data_is_not_routed_back_the_person_decides(project: Path) -> None:
    request, _ = _pause(project, _ideas(), _critique(), *CLOSE_OTHER, start=Stage.IDEATION)
    assert _events(project, EventType.ROUTE_BACK) == []
    assert (request.kind, request.finding, request.artifact_id) == (
        ApprovalKind.IDEA_FINDING,
        "close_match_other_data",
        "idea-v001",
    )


@pytest.mark.parametrize("data", ["different", "not_stated"])
def test_auto_goes_on_with_other_or_unstated_data(project: Path, data: str) -> None:
    _auto(project)
    replies = (_ideas(), _critique(), QUERY, judge(shares="qa", data=data), review())
    _run(project, *replies, start=Stage.IDEATION)
    assert _events(project, EventType.ROUTE_BACK) == []
    assert "a known question and approach" in _literature(project)
    assert ("applied to other data" in _literature(project)) is (data == "different")
    assert (project / "results.md").is_file()


# A person's idea


def test_a_persons_hypothesis_with_a_close_match_pauses_and_says_what_answers_do(
    hypothesis: Path,
) -> None:
    request, _ = _pause(hypothesis, _critic(), *CLOSE_SAME)
    assert (request.kind, request.finding, request.path, request.stage) == (
        ApprovalKind.IDEA_FINDING,
        "close_match_same_data",
        "inputs/hypothesis.md",
        Stage.LITERATURE,
    )
    assert request.question is not None
    for part in ("score 0 of 2", "approve", "reject", "edit", "literature.md"):
        assert part in request.question
    # The review is written before the pause, so that the person can read it.
    assert "score 0 of 2" in _literature(hypothesis)
    assert (hypothesis / "references.bib").is_file()
    assert _search(hypothesis).score == 0
    assert not (hypothesis / "method.md").exists()
    assert not (hypothesis / "idea.md").exists()
    assert validate_project(hypothesis).problems == ()
    status = CliRunner().invoke(app, ["status", str(hypothesis)]).output
    assert "close_match_same_data" in status


def test_approve_keeps_the_idea_and_is_not_asked_again_for_this_version(hypothesis: Path) -> None:
    request, _ = _pause(hypothesis, _critic(), *CLOSE_SAME)
    answer_approval(hypothesis, request.approval_id, Decision.APPROVE, person="jane")
    found = _with(hypothesis)
    assert resume_workflow(hypothesis, found).finished
    assert (hypothesis / "inputs" / "hypothesis.md").read_text(encoding="utf-8") == HYPOTHESIS
    (asked,) = _provider(found).of("methodologist")
    assert "score 0 of 2" in asked.messages[-1].content
    # A new run finds the same match, and does not ask about this version again.
    _run(hypothesis, *CLOSE_SAME)
    assert len(_events(hypothesis, EventType.APPROVAL_REQUESTED)) == 1


def test_a_changed_hypothesis_is_a_new_version_and_is_asked_about(hypothesis: Path) -> None:
    request, _ = _pause(hypothesis, _critic(), *CLOSE_SAME)
    answer_approval(hypothesis, request.approval_id, Decision.APPROVE, person="jane")
    resume_workflow(hypothesis, _with(hypothesis))
    (hypothesis / "inputs" / "hypothesis.md").write_text("Another synthetic one.\n", "utf-8")
    second, _ = _pause(hypothesis, _critic(), *CLOSE_SAME)
    assert (request.artifact_id, second.artifact_id) == ("hypothesis-v001", "hypothesis-v002")


def test_reject_goes_back_to_stage_1_with_the_feedback(hypothesis: Path) -> None:
    request, _ = _pause(hypothesis, _critic(), *CLOSE_SAME)
    feedback = "Synthetic feedback: look at larger tables."
    answer_approval(
        hypothesis, request.approval_id, Decision.REJECT, person="jane", feedback=feedback
    )
    found = _with(hypothesis, _ideas(), _critique(), *CLEAR)
    assert resume_workflow(hypothesis, found).finished
    (route,) = _events(hypothesis, EventType.ROUTE_BACK)
    assert (route.data["from_stage"], route.data["to_stage"]) == ("literature", "ideation")
    asked = _provider(found).of("ideator")[0].messages[-1].content
    assert feedback in asked
    assert "A line fits table number 1" in asked
    # The person's file stays; the idea built after it is the one reviewed.
    assert (hypothesis / "inputs" / "hypothesis.md").read_text(encoding="utf-8") == HYPOTHESIS
    assert _search(hypothesis).idea_path == "idea.md"
    idea = current_artifact(hypothesis, "idea.md")
    assert idea is not None
    assert idea.input_artifacts == ("hypothesis-v001",)


def test_a_rejection_is_acted_on_once(hypothesis: Path) -> None:
    _replace(hypothesis, "    idea: false\n", "    idea: true\n")
    request, _ = _pause(hypothesis, _critic(), *CLOSE_SAME)
    answer_approval(
        hypothesis, request.approval_id, Decision.REJECT, person="jane", feedback="Synthetic."
    )
    with pytest.raises(RunPausedError) as gate:
        resume_workflow(hypothesis, _with(hypothesis, _ideas(), _critique()))
    assert _request(hypothesis, gate.value.approval_id).path == "idea.md"
    answer_approval(hypothesis, gate.value.approval_id, Decision.APPROVE, person="jane")
    assert resume_workflow(hypothesis, _with(hypothesis, *CLEAR)).finished
    assert len(_events(hypothesis, EventType.ROUTE_BACK)) == 1


def test_edit_changes_the_idea_and_it_is_searched_again(hypothesis: Path) -> None:
    request, _ = _pause(hypothesis, _critic(), *CLOSE_SAME)
    (hypothesis / "inputs" / "hypothesis.md").write_text("An edited hypothesis.\n", "utf-8")
    answer_approval(hypothesis, request.approval_id, Decision.EDIT, person="jane")
    found = _with(hypothesis, _critic(), *CLEAR)
    assert resume_workflow(hypothesis, found).finished
    edited = current_artifact(hypothesis, "inputs/hypothesis.md")
    assert edited is not None
    assert (edited.artifact_id, edited.created_by) == ("hypothesis-v002", "human:jane")
    assert _search(hypothesis).idea_artifact == "hypothesis-v002"
    (asked,) = _provider(found).of("query_writer")
    assert "An edited hypothesis." in asked.messages[-1].content


def test_auto_keeps_a_persons_idea_and_shows_the_match(hypothesis: Path) -> None:
    _auto(hypothesis)
    _run(hypothesis, _critic(), *CLOSE_SAME)
    assert _events(hypothesis, EventType.ROUTE_BACK) == []
    assert not (hypothesis / "idea.md").exists()
    assert "score 0 of 2" in _literature(hypothesis)
    novelty = project_status(hypothesis).novelty
    assert novelty is not None
    assert "score 0 of 2" in novelty
    assert "score 0 of 2" in CliRunner().invoke(app, ["status", str(hypothesis)]).output


def test_a_supplied_idea_is_a_persons_idea(project: Path) -> None:
    (project / "idea.md").write_text("A person's synthetic idea.\n", encoding="utf-8")
    found = _with(project, *CLOSE_SAME)
    with pytest.raises(RunPausedError) as paused:
        run_workflow(project, found, from_stage=Stage.LITERATURE, supplied_by="jane")
    request = _request(project, paused.value.approval_id)
    assert (request.kind, request.path) == (ApprovalKind.IDEA_FINDING, "idea.md")


def test_an_idea_edited_at_the_finding_is_not_asked_about_at_the_idea_gate(project: Path) -> None:
    _replace(project, "    idea: false\n", "    idea: true\n")
    (project / "idea.md").write_text("A person's synthetic idea.\n", encoding="utf-8")
    with pytest.raises(RunPausedError) as gate:
        run_workflow(project, _with(project), from_stage=Stage.LITERATURE, supplied_by="jane")
    answer_approval(project, gate.value.approval_id, Decision.APPROVE, person="jane")
    with pytest.raises(RunPausedError) as finding:
        resume_workflow(project, _with(project, *CLOSE_SAME))
    (project / "idea.md").write_text("The idea, edited.\n", encoding="utf-8")
    answer_approval(project, finding.value.approval_id, Decision.EDIT, person="jane")
    assert resume_workflow(project, _with(project, *CLEAR)).finished


def test_an_older_generated_idea_never_replaces_a_new_hypothesis(project: Path) -> None:
    _run(project, _ideas(), _critique(), *CLEAR, start=Stage.IDEATION, to=Stage.LITERATURE)
    (project / "inputs" / "hypothesis.md").write_text(HYPOTHESIS, encoding="utf-8")
    found = _run(project, _critic(), *CLEAR)
    assert _search(project).idea_path == "inputs/hypothesis.md"
    assert "Idea B" not in _provider(found).of("methodologist")[0].messages[-1].content


# Feasibility of a hypothesis


def test_a_hypothesis_that_is_not_feasible_pauses_before_any_search(hypothesis: Path) -> None:
    sources = scripted_sources()
    found = _with(hypothesis, _critic(data="insufficient", data_reason="No such column."))
    found.literature = sources
    with pytest.raises(RunPausedError) as paused:
        run_workflow(hypothesis, found, from_stage=Stage.LITERATURE)
    request = _request(hypothesis, paused.value.approval_id)
    assert request.finding == "not_feasible"
    assert request.question is not None
    assert "No such column." in request.question
    assert [s.calls for s in sources.values()] == [0, 0, 0]
    answer_approval(hypothesis, request.approval_id, Decision.APPROVE, person="jane")
    assert resume_workflow(hypothesis, _with(hypothesis, *CLEAR)).finished
    assert "No such column." in _literature(hypothesis)


def test_a_hypothesis_that_is_not_feasible_can_be_rejected_or_edited(hypothesis: Path) -> None:
    bad = _critic(tools_feasible=False, tools_reason="It needs a GPU.")
    request, _ = _pause(hypothesis, bad)
    (hypothesis / "inputs" / "hypothesis.md").write_text("An edited hypothesis.\n", "utf-8")
    answer_approval(hypothesis, request.approval_id, Decision.EDIT, person="jane")
    with pytest.raises(RunPausedError) as again:
        resume_workflow(hypothesis, _with(hypothesis, bad))
    answer_approval(
        hypothesis, again.value.approval_id, Decision.REJECT, person="jane", feedback="Smaller."
    )
    found = _with(hypothesis, _ideas(), _critique(), *CLEAR)
    assert resume_workflow(hypothesis, found).finished
    assert "It needs a GPU." in _provider(found).of("ideator")[0].messages[-1].content


def test_auto_stops_before_any_search_when_the_hypothesis_is_not_feasible(
    hypothesis: Path,
) -> None:
    _auto(hypothesis)
    sources = scripted_sources()
    found = _with(hypothesis, _critic(packages=["torch"]), sources=sources)
    with pytest.raises(IdeaNotFeasibleError, match="torch"):
        run_workflow(hypothesis, found, from_stage=Stage.LITERATURE)
    assert [s.calls for s in sources.values()] == [0, 0, 0]
    (error,) = _events(hypothesis, EventType.ERROR)
    assert error.status_reason == "idea_not_feasible"
    # Resuming asks nothing and stops for the same reason.
    with pytest.raises(IdeaNotFeasibleError):
        resume_workflow(hypothesis, _with(hypothesis))


CLAIM = "Synthetic claim: what holds for this one table."
NARROWER = _critic(data="narrower", data_reason="There is one table.", supported_claim=CLAIM)


def _limit_reached_the_method(project: Path, found: WorkflowServices) -> None:
    (asked,) = _provider(found).of("methodologist")
    assert f"supports only a narrower claim than the hypothesis states: {CLAIM}" in " ".join(
        asked.messages[-1].content.split()
    )
    assert CLAIM in _literature(project)
    feasibility = _search(project).feasibility
    assert feasibility is not None
    assert (feasibility.data, feasibility.supported_claim) == ("narrower", CLAIM)


def test_narrower_data_pauses_before_any_search_and_approve_records_the_limit(
    hypothesis: Path,
) -> None:
    sources = scripted_sources()
    found = _with(hypothesis, NARROWER, sources=sources)
    with pytest.raises(RunPausedError) as paused:
        run_workflow(hypothesis, found, from_stage=Stage.LITERATURE)
    request = _request(hypothesis, paused.value.approval_id)
    assert (request.kind, request.finding) == (ApprovalKind.IDEA_FINDING, "narrower_data")
    for part in (CLAIM, "There is one table.", "approve", "reject", "edit"):
        assert part in str(request.question)
    assert [s.calls for s in sources.values()] == [0, 0, 0]
    answer_approval(hypothesis, request.approval_id, Decision.APPROVE, person="jane")
    after = _with(hypothesis, *CLEAR)
    assert resume_workflow(hypothesis, after).finished
    _limit_reached_the_method(hypothesis, after)
    assert (hypothesis / "inputs" / "hypothesis.md").read_text(encoding="utf-8") == HYPOTHESIS
    assert len(_events(hypothesis, EventType.APPROVAL_REQUESTED)) == 1


def test_auto_goes_on_with_narrower_data_and_states_the_limit(hypothesis: Path) -> None:
    _auto(hypothesis)
    found = _run(hypothesis, NARROWER, *CLEAR)
    _limit_reached_the_method(hypothesis, found)
    assert _events(hypothesis, EventType.ERROR) == []


def test_a_limit_is_not_given_for_another_idea(hypothesis: Path) -> None:
    _auto(hypothesis)
    _run(hypothesis, NARROWER, *CLEAR)
    (hypothesis / "inputs" / "hypothesis.md").write_text("Another synthetic one.\n", "utf-8")
    found = _with(hypothesis)
    run_workflow(hypothesis, found, from_stage=Stage.METHODOLOGY)
    (asked,) = _provider(found).of("methodologist")
    assert "The described data supports only a narrower claim" not in asked.messages[-1].content


def test_without_data_md_missing_data_is_reported_and_the_run_goes_on(hypothesis: Path) -> None:
    (hypothesis / "inputs" / "data.md").unlink()
    _auto(hypothesis)
    _run(hypothesis, _critic(data="insufficient"), *CLEAR)
    assert "not described" in _literature(hypothesis)
    feasibility = _search(hypothesis).feasibility
    assert feasibility is not None
    assert (feasibility.feasible, feasibility.data) == (True, "not_described")


# Stale, refused, and the command line


def test_an_edited_idea_makes_the_review_and_its_search_stale(project: Path) -> None:
    _run(project, _ideas(), _critique(), *CLEAR, start=Stage.IDEATION)
    (project / "idea.md").write_text("Edited outside utux.\n", encoding="utf-8")
    run_workflow(project, _with(project), from_stage=Stage.METHODOLOGY)
    for path in ("literature.md", SEARCH_FILE):
        found = current_artifact(project, path)
        assert found is not None
        assert found.state is ArtifactState.STALE


def test_a_review_needs_an_idea_and_a_source(project: Path) -> None:
    with pytest.raises(RunRefusedError, match=r"idea\.md"):
        run_workflow(project, _with(project), from_stage=Stage.LITERATURE)
    assert _events(project, EventType.RUN_STARTED) == []


def test_a_failing_reviewer_writes_nothing(project: Path) -> None:
    bad = Raw("literature_review", "not JSON")
    with pytest.raises(AgentOutputError, match="literature_reviewer"):
        _run(project, _ideas(), _critique(), QUERY, judge(), bad, bad, start=Stage.IDEATION)
    assert not (project / "literature.md").exists()
    assert not (project / "sources" / "search").exists()


def test_validate_checks_the_search_file_and_what_a_source_was_found_from(project: Path) -> None:
    _run(project, _ideas(), _critique(), *CLEAR, start=Stage.IDEATION, to=Stage.LITERATURE)
    (project / ".utux" / "meta" / "search-v001.json").unlink()
    codes = {(p.field, p.code) for p in validate_project(project).problems}
    assert ("found_from", "unknown_reference") in codes
