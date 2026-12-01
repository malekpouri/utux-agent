"""M2-07: `utux mcp approve` and `utux mcp record`, with the scripted server in a synthetic pack.

`approve` shows the manifest and the executable, asks, and records the
approval only on yes. `record` runs only an approved server and writes its
raw answers outside any git work tree. Nothing reaches the network.
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "unit"))

from mcp_fakes import new_project, write_manifest
from typer.testing import CliRunner

from utux.cli import app
from utux.events.log import EventLog
from utux.schemas.event import EventType
from utux.workspace.layout import EVENT_LOG_FILE

runner = CliRunner(env={"NO_COLOR": "1", "TERM": "dumb"})


@pytest.fixture
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """A project on the pack `synthetic-pack`, whose one server is the scripted one."""
    from utux.cli import mcp as mcp_cli

    packs = tmp_path / "packs"
    marker = tmp_path / "started"
    write_manifest(packs / "synthetic-pack" / "mcp", marker=marker)
    monkeypatch.setattr(mcp_cli, "packs_directory", lambda: packs)
    project = new_project(tmp_path, domain_pack="synthetic-pack")
    return project, marker


def _approvals(project: Path) -> list[object]:
    return [
        e for e in EventLog(project / EVENT_LOG_FILE) if e.type is EventType.MCP_SERVER_APPROVED
    ]


def test_approve_shows_the_manifest_and_records_on_yes(setup: tuple[Path, Path]) -> None:
    project, marker = setup
    result = runner.invoke(
        app, ["mcp", "approve", str(project), "synthetic", "--by", "a01"], input="y\n"
    )
    assert result.exit_code == 0, result.output
    for shown in ("synthetic", "1.0.0", "echo", "env", "big", "fail", "sha256:"):
        assert shown in result.output
    assert len(_approvals(project)) == 1
    # Approving does not start the server.
    assert not marker.exists()


def test_approve_records_nothing_on_no(setup: tuple[Path, Path]) -> None:
    project, _ = setup
    result = runner.invoke(
        app, ["mcp", "approve", str(project), "synthetic", "--by", "a01"], input="n\n"
    )
    assert result.exit_code == 1
    assert "not approved" in result.output
    assert _approvals(project) == []


def test_approve_refuses_a_server_the_pack_does_not_define(setup: tuple[Path, Path]) -> None:
    project, _ = setup
    result = runner.invoke(app, ["mcp", "approve", str(project), "other", "--by", "a01"])
    assert result.exit_code == 1
    assert "other" in result.stderr
    assert "synthetic" in result.stderr


def test_record_refuses_an_unapproved_server_and_never_starts_it(
    setup: tuple[Path, Path], tmp_path: Path
) -> None:
    project, marker = setup
    result = runner.invoke(
        app, ["mcp", "record", str(project), "synthetic", "--out", str(tmp_path / "rec")]
    )
    assert result.exit_code == 1
    assert "utux mcp approve" in result.stderr
    assert not marker.exists()
    assert not (tmp_path / "rec").exists()


def test_record_writes_the_raw_answers_outside_the_repository(
    setup: tuple[Path, Path], tmp_path: Path
) -> None:
    project, _ = setup
    runner.invoke(app, ["mcp", "approve", str(project), "synthetic", "--by", "a01"], input="y\n")
    out = tmp_path / "rec"
    result = runner.invoke(
        app,
        [
            "mcp", "record", str(project), "synthetic", "--out", str(out),
            "--call", 'echo={"q": "synthetic"}', "--call", "fail={}",
        ],
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    files = sorted(p.name for p in out.iterdir())
    assert files == [
        "01-initialize.json",
        "02-tools-list.json",
        "03-call-echo.json",
        "04-call-fail.json",
    ]
    tools = json.loads((out / "02-tools-list.json").read_text(encoding="utf-8"))
    # The raw answer, with the server's whole list and its input schemas.
    assert [t["name"] for t in tools["tools"]] == ["echo", "env", "big", "fail", "hidden", "biomcp"]
    echo = json.loads((out / "03-call-echo.json").read_text(encoding="utf-8"))
    assert echo["result"]["content"][0]["text"] == '{"q": "synthetic"}'
    failed = json.loads((out / "04-call-fail.json").read_text(encoding="utf-8"))
    assert failed["result"]["isError"] is True
    # It prints file names and counts, not what the server answered.
    assert '"q"' not in result.output


def test_record_refuses_an_output_inside_a_git_work_tree(setup: tuple[Path, Path]) -> None:
    project, _ = setup
    runner.invoke(app, ["mcp", "approve", str(project), "synthetic", "--by", "a01"], input="y\n")
    inside = Path(__file__).resolve().parents[2] / "recordings-must-not-exist"
    result = runner.invoke(app, ["mcp", "record", str(project), "synthetic", "--out", str(inside)])
    assert result.exit_code == 1
    assert not inside.exists()


def test_record_refuses_a_call_that_is_not_tool_equals_json(setup: tuple[Path, Path]) -> None:
    project, _ = setup
    result = runner.invoke(
        app,
        ["mcp", "record", str(project), "synthetic", "--out", "/tmp/x", "--call", "echo:{}"],
    )
    assert result.exit_code != 0


def test_record_keeps_to_the_manifests_tools(setup: tuple[Path, Path], tmp_path: Path) -> None:
    project, marker = setup
    runner.invoke(app, ["mcp", "approve", str(project), "synthetic", "--by", "a01"], input="y\n")
    result = runner.invoke(
        app,
        ["mcp", "record", str(project), "synthetic", "--out", str(tmp_path / "rec"),
         "--call", "hidden={}"],
    )  # fmt: skip
    assert result.exit_code == 1
    assert "hidden" in result.stderr
    assert not marker.exists()


def test_record_never_calls_a_run_any_command_tool(
    setup: tuple[Path, Path], tmp_path: Path
) -> None:
    project, _ = setup
    runner.invoke(app, ["mcp", "approve", str(project), "synthetic", "--by", "a01"], input="y\n")
    result = runner.invoke(
        app,
        ["mcp", "record", str(project), "synthetic", "--out", str(tmp_path / "rec"),
         "--call", 'biomcp={"command": "synthetic"}'],
    )  # fmt: skip
    assert result.exit_code == 1
    assert "biomcp" in result.stderr
    assert not (tmp_path / "rec").exists()
