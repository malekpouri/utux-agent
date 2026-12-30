"""M3-10: a live test of the analysis and the claim ledger (rule 7 of M3).

The maintainer runs it before merge: `uv run pytest -m live
tests/integration/test_ledger_stage_live.py -s`. It needs `OPENROUTER_API_KEY`
and the network (OpenRouter, arXiv, OpenAlex, Crossref), and runs the default
models of the tiers. It uses no Docker: the metrics are synthetic, written for
this test, and come from the scripted executor.

The method, the code and the numbers are synthetic. The two references are
real, open arXiv preprints, each with one statement about its abstract. The
test checks that real answers of `analyst@6`, `analyst_relations@1` and the
support check pass the schemas and the fixed rules. It does not check that
every claim is verified. With `-s` it prints the calls, their cost, the texts
and the claims, for the maintainer to read.
"""

import json
import os
import time
from pathlib import Path

import pytest

from utux.core.project_claims import claims_text
from utux.core.workflow import WorkflowServices, run_workflow
from utux.events.log import EventLog
from utux.executors.scripted import ScriptedExecutor, ScriptedRun
from utux.interfaces.model_provider import ModelProvider
from utux.providers.openai_compatible import openrouter
from utux.schemas.claim_ledger import ClaimType, RelationKind
from utux.schemas.claim_limits import load_claim_limits
from utux.schemas.common import Stage
from utux.schemas.event import EventType
from utux.schemas.project_config import DataPolicy
from utux.sources.arxiv import ArxivSource
from utux.sources.cache import ContentCache
from utux.sources.crossref import CrossrefSource
from utux.sources.openalex import OpenAlexSource
from utux.verification.support import read_ledger
from utux.workspace.project import init_project
from utux.workspace.validation import validate_project

pytestmark = pytest.mark.live

PACK = Path(__file__).parents[2] / "packs" / "generic"
QUESTION = (
    "On the synthetic table `inputs/table.csv`, does a random forest or logistic regression "
    "reach the higher cross-validated accuracy?\n"
)
DATA = (
    "# Data\n\n`inputs/table.csv`: 400 synthetic rows with ten numeric columns and a binary "
    "target. There are no missing values.\n"
)
METHOD = """# Method

1. Split the table into five stratified outer folds.
2. In each outer fold, tune both models by a grid search over three inner folds.
3. Score each tuned model by its accuracy on the outer test fold.
4. Report the mean and the standard deviation over the five outer folds, and in how many
   outer folds each model had the higher accuracy.

- metric: accuracy_mean
- metric: accuracy_difference_mean
"""
CODE = "print('synthetic: the scripted executor does not run this')\n"
LITERATURE = """# Literature review

A synthetic review for a live test.

## What the works say

- The Transformer is based solely on attention mechanisms and dispenses with recurrence and \
convolutions. [@vaswani2017]
- Residual networks are easier to optimize and can gain accuracy from increased depth. [@he2015]
"""
BIB = """@misc{vaswani2017,
  title = {Attention Is All You Need},
  author = {Vaswani, Ashish and Shazeer, Noam and Parmar, Niki},
  year = {2017},
  eprint = {1706.03762},
  archiveprefix = {arXiv},
}

@misc{he2015,
  title = {Deep Residual Learning for Image Recognition},
  author = {He, Kaiming and Zhang, Xiangyu and Ren, Shaoqing and Sun, Jian},
  year = {2015},
  eprint = {1512.03385},
  archiveprefix = {arXiv},
}
"""


def _entry(
    metric: str, value: float, model: str, unit: str = "score", tolerance: float = 0.005
) -> dict[str, object]:
    return {
        "metric": metric,
        "value": value,
        "unit": unit,
        "dataset": "synthetic_table",
        "model": model,
        "split": "cv5",
        "tolerance": tolerance,
    }


FOREST, LOGISTIC = "random_forest", "logistic_regression"
BOTH = "random_forest_minus_logistic_regression"
METRICS = json.dumps(
    {
        "schema_version": 1,
        "entries": [
            _entry("accuracy_mean", 0.91236, FOREST),
            _entry("accuracy_std", 0.01874, FOREST),
            _entry("accuracy_mean", 0.86749, LOGISTIC),
            _entry("accuracy_std", 0.02217, LOGISTIC),
            _entry("accuracy_difference_mean", 0.04487, BOTH),
            _entry("folds_won_random_forest", 5.0, BOTH, "folds", 0.0),
            _entry("folds_tied", 0.0, BOTH, "folds", 0.0),
            _entry("folds_won_logistic_regression", 0.0, BOTH, "folds", 0.0),
        ],
    }
).encode()


def make_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    git = tmp_path / "synthetic.gitconfig"
    git.write_text(
        "[user]\n\tname = Synthetic Person\n\temail = person@example.org\n", encoding="utf-8"
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(git))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    project = init_project(tmp_path / "p", budget_usd=2, data_policy=DataPolicy.EXTERNAL_ALLOWED)
    (project / "code").mkdir(exist_ok=True)
    for path, text in (
        ("inputs/question.md", QUESTION),
        ("inputs/data.md", DATA),
        ("method.md", METHOD),
        ("code/main.py", CODE),
        ("literature.md", LITERATURE),
        ("references.bib", BIB),
    ):
        (project / path).write_text(text, encoding="utf-8")
    config = project / "utux.yaml"
    text = config.read_text(encoding="utf-8")
    for gate in ("method", "experiment_plan"):
        text = text.replace(f"    {gate}: null\n", f"    {gate}: false\n")
    # No model has a past cost here, so every price is unknown.
    text = text.replace("allow_unknown_cost: false", "allow_unknown_cost: true")
    config.write_text(text, encoding="utf-8")
    return project


def make_services(project: Path, provider: ModelProvider, cache: Path) -> WorkflowServices:
    run = ScriptedRun(stdout=b"synthetic\n", files={"metrics.json": METRICS})
    return WorkflowServices(
        provider=provider,
        executor=ScriptedExecutor(project, [run]),
        image_digest="sha256:" + "a" * 64,
        locked_packages=lambda digest: {"numpy": "2", "pandas": "2", "scikit-learn": "1"},
        rootless=False,
        prompts=PACK / "prompts",
        literature={
            "openalex": OpenAlexSource(),
            "arxiv": ArxivSource(),
            "crossref": CrossrefSource(),
        },
        literature_cache=ContentCache(cache),
    )


@pytest.mark.skipif(
    not os.environ.get("OPENROUTER_API_KEY"), reason="OPENROUTER_API_KEY is not set"
)
def test_real_models_write_the_results_and_check_the_projects_claims(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = make_project(tmp_path, monkeypatch)
    services = make_services(project, openrouter(), tmp_path / "cache")
    started = time.monotonic()
    try:
        outcome = run_workflow(project, services, from_stage=Stage.EXPERIMENT, supplied_by="alex")
    finally:
        calls = [e for e in EventLog(project / "events.jsonl") if e.type is EventType.MODEL_CALL]
        for call in calls:
            print(call.actor, call.prompt_version, call.model, call.status, call.retry_reason,
                  call.tokens_in, call.tokens_out, call.cost_usd)  # fmt: skip
        print(f"cost {sum(c.cost_usd or 0 for c in calls):.4f} USD")
        print(f"time {time.monotonic() - started:.0f} s")
        for name in ("results.md", "conclusions.md", "limits.json", "verification.md"):
            if (project / name).is_file():
                print(f"\n----- {name}\n{(project / name).read_text(encoding='utf-8')}")
    assert outcome.finished
    ledger = read_ledger(project)
    print("\n".join(claims_text(ledger)))
    assert {e.type for e in ledger.values()} == set(ClaimType)
    greater = [e for e in ledger.values() if e.relation and e.relation.kind is RelationKind.GREATER]
    assert greater, "no comparison of the two mean accuracies was proposed"
    limits = load_claim_limits(project / "limits.json")
    assert limits.scope is not None
    assert limits.scope.datasets == ("synthetic_table",)
    results = (project / "results.md").read_text(encoding="utf-8")
    for word in ("significant", "outperform"):
        assert word not in results
    assert validate_project(project).problems == ()
