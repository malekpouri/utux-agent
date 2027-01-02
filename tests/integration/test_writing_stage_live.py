"""M3-12: a live test of the writing stage (rule 7 of M3).

The maintainer runs it before merge: `uv run pytest -m live
tests/integration/test_writing_stage_live.py -s`. It needs `OPENROUTER_API_KEY`
and the network (OpenRouter, arXiv, OpenAlex, Crossref), and runs the default
models of the tiers. The project is the synthetic one of
`test_ledger_stage_live.py`: its method, code and numbers are synthetic, and its
two references are real preprints.

It checks that real answers of `writer@1` pass the schema, and that the
manuscript passes the four checks. With `-s` it prints the calls, their cost,
the manuscript and what was left out, for the maintainer to read.
"""

import os
import time
from pathlib import Path

import pytest
from test_ledger_stage_live import make_project, make_services

from utux.core.workflow import run_workflow
from utux.events.log import EventLog
from utux.providers.openai_compatible import openrouter
from utux.schemas.common import Stage
from utux.schemas.event import EventType
from utux.workspace.validation import validate_project

pytestmark = pytest.mark.live


@pytest.mark.skipif(
    not os.environ.get("OPENROUTER_API_KEY"), reason="OPENROUTER_API_KEY is not set"
)
def test_a_real_writer_arranges_the_manuscript(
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
        for name in ("paper/manuscript.md", "verification.md"):
            if (project / name).is_file():
                print(f"\n----- {name}\n{(project / name).read_text(encoding='utf-8')}")
    assert outcome.finished
    writer = [c for c in calls if c.actor == "agent:writer"]
    assert writer
    assert {c.prompt_version for c in writer} == {"writer@1"}
    report = (project / "verification.md").read_text(encoding="utf-8")
    assert "passed the four checks" in report
    assert validate_project(project).problems == ()
