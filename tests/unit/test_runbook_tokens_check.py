"""The runbook's one-line check of `tokens_out` on a trial's events (maintainer, 2026-11-30).

The command is read from the runbook and run on a synthetic event log, so the
document cannot drift from what the command does.
"""

import json
import re
import subprocess
import sys
from datetime import date
from pathlib import Path

from utux.evalkit.model_perturb import CappedCaller
from utux.events.log import EventLog
from utux.interfaces.model_provider import Message, MessageRole
from utux.providers.scripted import ScriptedModelProvider, ScriptedReply

ROOT = Path(__file__).resolve().parents[2]
RUNBOOK = ROOT / "docs" / "eval" / "gold-v0-runbook.md"
EVENT_LOG_DOC = ROOT / "docs" / "event-log.md"


def _command() -> str:
    (line,) = [
        line.strip()
        for line in RUNBOOK.read_text(encoding="utf-8").splitlines()
        if line.strip().startswith("uv run python -c") and "tokens_out" in line
    ]
    return line


def test_the_runbook_check_counts_calls_over_the_output_limit(tmp_path: Path) -> None:
    log = tmp_path / "events.jsonl"
    replies = [
        ScriptedReply(content="{}", tokens_in=10, tokens_out=n, cost_usd=None)
        for n in (20, 2048, 2100)
    ]
    caller = CappedCaller(
        EventLog(log),
        ScriptedModelProvider(replies, name="gemini"),
        max_cost_usd=5.0,
        today=lambda: date(2026, 11, 30),
    )
    for _ in replies:
        caller.call((Message(role=MessageRole.USER, content="Synthetic."),), "perturb-check@1")
    match = re.fullmatch(r"uv run python -c '(.+)' (\S+)", _command())
    assert match is not None, _command()
    assert match.group(2).endswith("/v0-perturbed-trial/events.jsonl")
    done = subprocess.run(
        [sys.executable, "-c", match.group(1), str(log)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert done.stdout.strip() == "3 calls; largest tokens_out 2100; over 2048: 1"
    # The field is the top-level one of each event.
    assert all("tokens_out" in json.loads(line) for line in log.read_text().splitlines())


def test_the_event_log_names_the_field_of_output_tokens() -> None:
    text = EVENT_LOG_DOC.read_text(encoding="utf-8")
    assert "`tokens_out`" in text
    assert "`usage.completion_tokens`" in text
