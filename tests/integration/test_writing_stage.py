"""M3-12: the writing stage, which builds `paper/manuscript.md` from checked parts.

The models are scripted, the literature is a synthetic catalog, and nothing is
executed or reaches the network. The kill and resume test kills a real child
process with SIGKILL.
"""

import json
import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path

import pytest
from literature_scripts import QUERY, judge, review
from test_ledger_stage import (
    CHILD,
    COMPARE,
    TWO,
    _events,
    _from_method,
    _of,
    _provider,
    _relations,
    _switch_off,
)
from test_run_from_ideation import IDEA, _project, _services, _utux, git_identity  # noqa: F401
from workflow_scripts import CODE, METHOD, Raw, every_claim, sentences, switch_gates_off

from utux.core.status import project_status
from utux.core.workflow import WorkflowServices, resume_workflow, run_workflow
from utux.core.writers import MarkdownWriter
from utux.errors import ManuscriptCheckError, RunPausedError
from utux.interfaces.writer import RenderedManuscript
from utux.schemas.artifact_metadata import ArtifactState, load_artifact_metadata
from utux.schemas.claim_ledger import ClaimStatus, ClaimType
from utux.schemas.claim_limits import load_claim_limits
from utux.schemas.common import Stage
from utux.schemas.event import EventType
from utux.verification.review import review_claim
from utux.verification.support import read_ledger
from utux.workspace.layout import MODEL_CACHE_DIRECTORY
from utux.workspace.validation import validate_project
from utux.workspace.writer import record_setting_changes

PAPER = "paper/manuscript.md"
STATEMENT = "A line can describe a table."
LINK = "The next part turns to the results."


@pytest.fixture
def project(tmp_path: Path) -> Path:
    project = _project(tmp_path / "p")
    switch_gates_off(project)
    config = project / "utux.yaml"
    text = config.read_text(encoding="utf-8").replace("    idea: null\n", "    idea: false\n")
    config.write_text(text, encoding="utf-8")
    return project


def _whole(project: Path, *more: Raw) -> WorkflowServices:
    # The shared review says "Least squares", which the stands-alone rule refuses as a comparison.
    every = (*IDEA, QUERY, judge(), review(text=STATEMENT), METHOD, CODE)
    return _services(project, (*every, _relations(COMPARE), *more), runs=(TWO,))


def _paper(project: Path) -> str:
    return (project / PAPER).read_text(encoding="utf-8")


def _writer(*sections: tuple[str, list[dict[str, str]]]) -> Raw:
    drafted = [{"section": name, "paragraphs": [blocks]} for name, blocks in sections]
    return Raw("writer", json.dumps({"sections": drafted}))


def _asked(services: WorkflowServices) -> list[str]:
    return [r.messages[-1].content for r in _provider(services).of("writer")]


def test_a_run_ends_with_a_checked_manuscript(project: Path) -> None:
    ran = _whole(project)
    assert run_workflow(project, ran).finished
    text = _paper(project)
    headings = [line[3:] for line in text.splitlines() if line.startswith("## ")]
    assert headings == ["Background", "Methods", "Results", "Limitations", "References"]
    for claim in read_ledger(project).values():
        usable = claim.type is ClaimType.LITERATURE or claim.type is ClaimType.DERIVED
        assert (f"<!-- {claim.id}" in text) is (usable and claim.status is ClaimStatus.VERIFIED)
    report = (project / "verification.md").read_text(encoding="utf-8")
    section = report.partition("## The manuscript\n")[2]
    assert f"`{PAPER}`" in section
    for check in ("Citation existence", "Citation support", "Numbers", "Consistency"):
        assert f"- {check}: " in section
    (sidecar,) = (project / ".utux" / "meta").glob("manuscript-*.json")
    metadata = load_artifact_metadata(sidecar)
    assert metadata.path == PAPER
    built_from = {i.rsplit("-v", 1)[0] for i in metadata.input_artifacts}
    assert built_from >= {"limits", "conclusions", "results", "literature", "method", "code"}
    assert validate_project(project).problems == ()


def test_the_writer_sees_only_what_it_may_use(project: Path) -> None:
    ran = _whole(project)
    run_workflow(project, ran)
    (asked,) = _asked(ran)
    usable = [e for e in read_ledger(project).values() if e.status is ClaimStatus.VERIFIED]
    shown = [e for e in usable if e.type is not ClaimType.RESULT]
    assert shown
    assert all(f"- {e.id}: " in asked for e in shown)
    limits = [limit.text for limit in load_claim_limits(project / "limits.json").limits]
    # No other claim, no file of the project, and no result but the sentences by code.
    assert all(f"- {e.id}: " not in asked for e in read_ledger(project).values() if e not in shown)
    for path in ("method.md", "literature.md", "inputs/question.md", "code/main.py"):
        lines = (project / path).read_text(encoding="utf-8").splitlines()
        # The limits quote the novelty of the review, and the writer is given the limits.
        assert max((line for line in lines if line not in limits), key=len) not in asked
    prompt = _provider(ran).of("writer")[0].messages[0].content
    assert prompt.startswith("# Role: writer\n")


def test_a_draft_with_an_unknown_claim_is_asked_again_once_and_then_left_out(
    project: Path,
) -> None:
    wrong = _writer(("background", [{"claim": "C999"}]))
    ran = _whole(project, wrong, wrong)
    assert run_workflow(project, ran).finished
    first, second = _asked(ran)
    assert "C999" in second.removeprefix(first)
    assert "C999" not in _paper(project)
    report = (project / "verification.md").read_text(encoding="utf-8")
    assert "- background, C999: unknown" in report


def test_linking_text_is_read_by_s1_and_one_that_states_something_is_left_out(
    project: Path,
) -> None:
    probe = _whole(project)
    run_workflow(project, probe)
    draft = every_claim(_asked(probe)[0])
    sections = draft["sections"]
    assert isinstance(sections, list)
    sections[0]["paragraphs"][0].append({"text": LINK})
    # The writer's request is the same, so its answer would come from the cache.
    shutil.rmtree(project / MODEL_CACHE_DIRECTORY)
    again = _from_method(project, _relations(COMPARE), Raw("writer", json.dumps(draft)))
    _provider(again).steps.states_nothing = (LINK,)
    again.literature = probe.literature
    run_workflow(project, again, from_stage=Stage.WRITING)
    assert LINK in _paper(project)
    shutil.rmtree(project / MODEL_CACHE_DIRECTORY)
    # Without that answer, S1 finds a claim in it.
    other = _from_method(
        project, _relations(COMPARE), Raw("writer", json.dumps(draft).replace("next", "last"))
    )
    other.literature = probe.literature
    run_workflow(project, other, from_stage=Stage.WRITING)
    assert "turns to the results" not in _paper(project)
    report = (project / "verification.md").read_text(encoding="utf-8")
    assert "states_a_claim" in report


def test_without_literature_the_paper_is_short_and_says_so(project: Path) -> None:
    assert run_workflow(project, _from_method(project), from_stage=Stage.METHODOLOGY).finished
    text = _paper(project)
    background = text.partition("## Background\n")[2].partition("\n## ")[0]
    assert background.strip().startswith("No statement from the literature is used here")
    assert "## Introduction" not in text
    assert "## References" not in text


def test_a_manuscript_that_fails_a_check_is_not_written(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    right = MarkdownWriter.render

    def wrong(self: MarkdownWriter, *given: object) -> RenderedManuscript:
        found = right(self, *given)  # type: ignore[arg-type]
        text = found.files[0].text
        assert "0.97" in text
        file = found.files[0].model_copy(update={"text": text.replace("0.97", "0.98", 1)})
        return found.model_copy(update={"files": (file,)})

    monkeypatch.setattr(MarkdownWriter, "render", wrong)
    with pytest.raises(ManuscriptCheckError, match=r"C\d+.*0\.98"):
        run_workflow(project, _whole(project))
    assert not (project / PAPER).exists()
    assert not list((project / ".utux" / "meta").glob("manuscript-*.json"))
    report = (project / "verification.md").read_text(encoding="utf-8")
    assert "**Blocked.**" in report
    assert "0.98" in report.partition("## The manuscript\n")[2]
    # The run can go on once the cause is gone.
    monkeypatch.setattr(MarkdownWriter, "render", right)
    assert resume_workflow(project, _whole(project)).finished
    assert "0.98" not in _paper(project)
    assert "**Blocked.**" not in (project / "verification.md").read_text(encoding="utf-8")


def test_with_verification_off_the_paper_says_so_on_top(project: Path) -> None:
    _switch_off(project)
    ran = _whole(project)
    assert run_workflow(project, ran).finished
    text = _paper(project)
    assert text.splitlines()[2].startswith("**Verification disabled.**")
    assert "(not checked)" in text
    assert "Linking text is not used" in _asked(ran)[0]
    assert validate_project(project).problems == ()


def test_the_manuscript_is_stale_when_verification_is_switched(project: Path) -> None:
    _switch_off(project)
    run_workflow(project, _whole(project))
    (sidecar,) = (project / ".utux" / "meta").glob("manuscript-*.json")
    config = project / "utux.yaml"
    text = config.read_text(encoding="utf-8").replace("  enabled: false", "  enabled: true")
    config.write_text(text, encoding="utf-8")
    assert load_artifact_metadata(sidecar).state is ArtifactState.VALID
    record_setting_changes(project)
    assert load_artifact_metadata(sidecar).state is ArtifactState.STALE


def test_the_manuscript_is_stale_when_a_claim_changes(project: Path) -> None:
    run_workflow(project, _whole(project))
    (sidecar,) = (project / ".utux" / "meta").glob("manuscript-*.json")
    assert load_artifact_metadata(sidecar).state is ArtifactState.VALID
    claim = _of(project, ClaimType.LITERATURE)[0]
    review_claim(project, claim.id, ClaimStatus.UNVERIFIED, note=None, person="alex")
    assert load_artifact_metadata(sidecar).state is ArtifactState.STALE
    (event,) = [e for e in _events(project, EventType.ARTIFACT_STALE) if e.data["path"] == PAPER]
    assert event.data["changed"] == "claims.jsonl"
    # Written again, it does not hold the claim, and is current.
    again = _from_method(project)
    again.literature = _whole(project).literature
    run_workflow(project, again, from_stage=Stage.WRITING)
    assert f"<!-- {claim.id}" not in _paper(project)
    current = project / ".utux" / "meta" / "manuscript-v002.json"
    assert load_artifact_metadata(current).state is ArtifactState.VALID


def test_the_command_names_the_file(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    code, output = _utux(monkeypatch, "run", str(project))
    assert code == 0
    assert f"Manuscript: {project / PAPER}" in output


@pytest.mark.parametrize("moment", ["before", "staged", "moved"])
def test_a_run_killed_in_the_writing_resumes_with_the_same_manuscript(
    project: Path, tmp_path: Path, moment: str
) -> None:
    def child(directory: Path, *where: str) -> int:
        arguments = [sys.executable, str(CHILD), str(directory), "stages-1-to-5", *where]
        return subprocess.run(
            arguments, env=dict(os.environ), capture_output=True, check=False, timeout=60
        ).returncode

    assert child(project, "manuscript", moment) == -signal.SIGKILL
    status = project_status(project)
    assert status.run is not None
    assert status.run.state.value != "finished"
    if (project / ".utux" / "lock").exists():
        (project / ".utux" / "lock").unlink()
    assert child(project) == 0

    whole = _project(tmp_path / "whole")
    (whole / "utux.yaml").write_text(
        (project / "utux.yaml").read_text(encoding="utf-8"), encoding="utf-8"
    )
    run_workflow(whole, _services(whole))
    assert sentences(project) == sentences(whole)
    versions = [p.name for p in (project / ".utux" / "meta").glob("manuscript-*.json")]
    assert versions == ["manuscript-v001.json"]
    assert validate_project(project).problems == ()


def test_a_spent_budget_pauses_the_writing(project: Path) -> None:
    run_workflow(project, _whole(project), to_stage=Stage.EXPERIMENT)
    config = project / "utux.yaml"
    text = config.read_text(encoding="utf-8")
    config.write_text(text.replace("total_usd: 5.0", "total_usd: 0.0105"), encoding="utf-8")
    ran = _services(project, (), cost_usd=0.002)
    with pytest.raises(RunPausedError):
        resume_workflow(project, ran)
    assert not (project / PAPER).exists()
