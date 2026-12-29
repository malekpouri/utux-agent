"""M3-08: two live tests of stage 2 on synthetic hypotheses (rule 7 of M3).

The maintainer runs them before merge: `uv run pytest -m live
tests/integration/test_literature_stage_live.py -s`. It needs
`OPENROUTER_API_KEY` and runs the default models of the roles' tiers. The
searches reach OpenAlex, arXiv and Crossref and need no key. The query text is
written by the model from the synthetic hypothesis below. The second test stops at the
feasibility check and makes no search. Neither uses Docker.

The tests check that real answers pass the schemas and the fixed rules, not
that the review is good. With `-s` it prints the calls, their cost and
`literature.md`, for the maintainer to read.
"""

import os
import time
from collections.abc import Mapping
from pathlib import Path

import pytest

from utux.core.workflow import WorkflowServices, run_workflow
from utux.errors import RunPausedError
from utux.events.log import EventLog
from utux.executors.scripted import ScriptedExecutor
from utux.interfaces.literature_source import LiteratureSource
from utux.providers.openai_compatible import openrouter
from utux.schemas.approval import ApprovalRequest, load_approval_request
from utux.schemas.common import Stage
from utux.schemas.event import EventType
from utux.schemas.literature_search import SEARCH_FILE, load_literature_search
from utux.schemas.project_config import DataPolicy
from utux.sources.arxiv import ArxivSource
from utux.sources.cache import ContentCache
from utux.sources.crossref import CrossrefSource
from utux.sources.openalex import OpenAlexSource
from utux.sources.scripted import ScriptedLiteratureSource
from utux.workspace.project import init_project
from utux.workspace.validation import validate_project

pytestmark = pytest.mark.live

PACK = Path(__file__).parents[2] / "packs" / "generic"
MATCHING = (
    "# Hypothesis\n\nOn the table `inputs/table.csv`, a random forest reaches a higher "
    "cross-validated accuracy than logistic regression.\n"
)
"""About the described table only, so the data is enough."""
GENERAL = (
    "# Hypothesis\n\nOn small tabular classification datasets, a random forest reaches a higher "
    "cross-validated accuracy than logistic regression.\n"
)
"""About small tables in general, of which the data describes one."""
DATA = (
    "# Data\n\n`inputs/table.csv`: 400 synthetic rows with ten numeric columns and a binary "
    "target. There are no missing values.\n"
)


needs_key = pytest.mark.skipif(
    not os.environ.get("OPENROUTER_API_KEY"), reason="OPENROUTER_API_KEY is not set"
)


def _project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hypothesis: str) -> Path:
    git = tmp_path / "synthetic.gitconfig"
    git.write_text(
        "[user]\n\tname = Synthetic Person\n\temail = person@example.org\n", encoding="utf-8"
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(git))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    project = init_project(tmp_path / "p", budget_usd=2, data_policy=DataPolicy.EXTERNAL_ALLOWED)
    (project / "inputs" / "hypothesis.md").write_text(hypothesis, encoding="utf-8")
    (project / "inputs" / "data.md").write_text(DATA, encoding="utf-8")
    return project


def _run(
    project: Path, literature: Mapping[str, LiteratureSource], cache: Path
) -> ApprovalRequest | None:
    """Run stage 2, print its calls and cost, and return what it paused on, if it did."""
    services = WorkflowServices(
        provider=openrouter(),
        executor=ScriptedExecutor(project, []),
        image_digest="sha256:" + "a" * 64,
        locked_packages=lambda digest: {"numpy": "2", "pandas": "2", "scikit-learn": "1"},
        rootless=False,
        prompts=PACK / "prompts",
        literature=literature,
        literature_cache=ContentCache(cache),
    )
    started = time.monotonic()
    try:
        run_workflow(project, services, from_stage=Stage.LITERATURE, to_stage=Stage.LITERATURE)
    except RunPausedError as paused:
        name = f"{paused.approval_id}.request.json"
        request = load_approval_request(project / "approvals" / name)
        print(f"paused: {request.finding}\n{request.question}")
        return request
    finally:
        calls = [e for e in EventLog(project / "events.jsonl") if e.type is EventType.MODEL_CALL]
        for call in calls:
            print(call.actor, call.prompt_version, call.model, call.status, call.retry_reason,
                  call.tokens_in, call.tokens_out, call.cost_usd)  # fmt: skip
        print(f"cost {sum(c.cost_usd or 0 for c in calls):.4f} USD")
        print(f"time {time.monotonic() - started:.0f} s")
    return None


@needs_key
def test_real_models_and_sources_review_a_hypothesis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The full stage: the data matches the hypothesis, so it must reach the searches."""
    project = _project(tmp_path, monkeypatch, MATCHING)
    sources = {
        "openalex": OpenAlexSource(),
        "arxiv": ArxivSource(),
        "crossref": CrossrefSource(),
    }
    request = _run(project, sources, tmp_path / "cache")
    if request is not None:
        # In guided mode a close match asks the person, which this question may
        # well have. A finding about feasibility is a failure here.
        assert str(request.finding).startswith("close_match_")
    # Written before the pause on a close match, too.
    text = (project / "literature.md").read_text(encoding="utf-8")
    print(text)
    print((project / "references.bib").read_text(encoding="utf-8"))
    search = load_literature_search(project / SEARCH_FILE)
    assert search.searches
    assert any(work.source_id is not None for work in search.works)
    assert search.idea_artifact == "hypothesis-v001"
    assert "is novel" not in text
    assert validate_project(project).problems == ()


@needs_key
def test_a_real_critic_finds_the_data_narrower_than_a_general_hypothesis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The cheap case: it stops at the check, and its sources are scripted and empty."""
    project = _project(tmp_path, monkeypatch, GENERAL)
    source = ScriptedLiteratureSource((), name="openalex")
    request = _run(project, {"openalex": source}, tmp_path / "cache")
    assert request is not None, "the run did not pause at the feasibility check"
    assert request.finding == "narrower_data"
    assert source.calls == 0
