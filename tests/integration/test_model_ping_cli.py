"""M0-11: `utux model ping`.

The provider is the scripted fake, put in place of the profile's provider;
no test reaches the network.
"""

import os
from pathlib import Path

import pytest
from typer.testing import CliRunner

from utux.cli import app
from utux.errors import ModelAuthenticationError
from utux.events.log import EventLog
from utux.interfaces.model_provider import ModelProvider
from utux.providers import profiles
from utux.providers.scripted import ScriptedFailure, ScriptedModelProvider, ScriptedReply
from utux.schemas.event import EventStatus, EventType, NewEvent
from utux.workspace.validation import validate_project
from utux.workspace.writer import project_lock

runner = CliRunner(env={"NO_COLOR": "1", "TERM": "dumb"})

# utux init writes every default, so the empty tier mapping is replaced.
EMPTY_TIERS = "  tiers: {}\n"
TIERS = "  tiers:\n    light: synthetic/light-model\n"


@pytest.fixture(autouse=True)
def git_identity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = tmp_path / "synthetic.gitconfig"
    config.write_text(
        "[user]\n\tname = Synthetic Person\n\temail = person@example.org\n", encoding="utf-8"
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


class Use:
    """Puts a scripted provider in place of the profile's provider."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.monkeypatch = monkeypatch
        self.profiles: list[str] = []
        self.local_base_urls: list[str] = []

    def __call__(self, provider: ModelProvider) -> None:
        def factory(profile: str, *, local_base_url: str) -> ModelProvider:
            self.profiles.append(profile)
            self.local_base_urls.append(local_base_url)
            return provider

        self.monkeypatch.setattr(profiles, "provider_for_profile", factory)


@pytest.fixture
def use(monkeypatch: pytest.MonkeyPatch) -> Use:
    return Use(monkeypatch)


def _project(
    tmp_path: Path, policy: str = "external_allowed", tiers: str = TIERS, profile: str = "default"
) -> Path:
    project = tmp_path / "p"
    result = runner.invoke(
        app,
        ["init", str(project), "--budget-usd", "5", "--data-policy", policy, "--profile", profile],
    )
    assert result.exit_code == 0, result.output
    config = project / "utux.yaml"
    text = config.read_text(encoding="utf-8")
    assert text.count(EMPTY_TIERS) == 1
    config.write_text(text.replace(EMPTY_TIERS, tiers), encoding="utf-8")
    return project


def test_ping_prints_tokens_and_cost_and_logs_the_call(tmp_path: Path, use: Use) -> None:
    provider = ScriptedModelProvider(
        [ScriptedReply(content="pong", tokens_in=14, tokens_out=1, cost_usd=0.0000021)],
        name="synthetic-provider",
    )
    use(provider)
    project = _project(tmp_path)
    result = runner.invoke(app, ["model", "ping", "--tier", "light", str(project)])
    assert result.exit_code == 0, result.output
    assert "synthetic/light-model" in result.output
    assert "14 tokens in, 1 token out" in result.output
    assert "cost 0.0000021 USD" in result.output
    assert use.profiles == ["default"]
    (request,) = provider.requests
    assert request.model == "synthetic/light-model"
    events = list(EventLog(project / "events.jsonl"))
    # The tier was set by editing utux.yaml after init; the edit is recorded
    # before the call (M1-05).
    assert [event.type for event in events] == [
        EventType.PROJECT_CREATED,
        EventType.SETTING_CHANGED,
        EventType.MODEL_CALL,
    ]
    assert events[1].data == {
        "key": "models.tiers.light",
        "old_value": None,
        "new_value": "synthetic/light-model",
    }
    call = events[-1]
    assert call.status is EventStatus.OK
    assert (call.tokens_in, call.tokens_out, call.cost_usd) == (14, 1, 0.0000021)
    assert call.actor == "system:utux"
    assert call.prompt_version == "ping@1"
    assert call.data == {
        "provider": "synthetic-provider",
        "is_external": True,
        "max_output_tokens": 8,
    }
    assert validate_project(project).problems == ()


def test_ping_says_when_the_cost_is_unknown(tmp_path: Path, use: Use) -> None:
    use(ScriptedModelProvider([ScriptedReply(cost_usd=None)]))
    result = runner.invoke(app, ["model", "ping", str(_project(tmp_path))])
    assert result.exit_code == 0, result.output
    assert "cost unknown: the provider reported none" in result.output


def test_ping_defaults_to_the_light_tier_and_the_current_directory(
    tmp_path: Path, use: Use, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider = ScriptedModelProvider([ScriptedReply()])
    use(provider)
    monkeypatch.chdir(_project(tmp_path))
    result = runner.invoke(app, ["model", "ping"])
    assert result.exit_code == 0, result.output
    assert provider.requests[0].model == "synthetic/light-model"


def test_failed_ping_is_logged_and_exits_1(tmp_path: Path, use: Use) -> None:
    use(ScriptedModelProvider([ScriptedFailure(ModelAuthenticationError("synthetic: no key"))]))
    project = _project(tmp_path)
    result = runner.invoke(app, ["model", "ping", str(project)])
    assert result.exit_code == 1
    assert "synthetic: no key" in result.output
    assert "Traceback" not in result.output
    call = list(EventLog(project / "events.jsonl"))[-1]
    assert (call.status, call.status_reason) == (EventStatus.ERROR, "model_authentication")


def test_refused_ping_is_logged_and_makes_no_call(tmp_path: Path, use: Use) -> None:
    provider = ScriptedModelProvider([ScriptedReply()], is_external=True)
    use(provider)
    project = _project(tmp_path, policy="local_only")
    result = runner.invoke(app, ["model", "ping", str(project)])
    assert result.exit_code == 1
    assert "local_only" in result.output
    assert provider.requests == ()
    call = list(EventLog(project / "events.jsonl"))[-1]
    assert (call.status, call.status_reason) == (EventStatus.REFUSED, "data_policy_local_only")


def test_ping_after_the_budget_is_exhausted_is_refused_and_makes_no_call(
    tmp_path: Path, use: Use
) -> None:
    provider = ScriptedModelProvider([ScriptedReply()])
    use(provider)
    project = _project(tmp_path)  # budget 5 USD
    EventLog(project / "events.jsonl").append(
        NewEvent(
            actor="agent:planner",
            type=EventType.MODEL_CALL,
            status=EventStatus.OK,
            model="synthetic/model",
            cost_usd=5.0,
            data={"provider": "synthetic-provider", "is_external": True},
        )
    )
    result = runner.invoke(app, ["model", "ping", str(project)])
    assert result.exit_code == 1
    assert "budget" in result.output
    assert "Traceback" not in result.output
    assert provider.requests == ()
    call, warning = list(EventLog(project / "events.jsonl"))[-2:]
    assert (call.status, call.status_reason) == (EventStatus.REFUSED, "budget_exhausted")
    assert warning.type is EventType.BUDGET_WARNING
    assert warning.data == {"spent_usd": 5.0, "total_usd": 5.0}
    assert validate_project(project).problems == ()


def test_a_default_project_pings_its_profiles_model(tmp_path: Path, use: Use) -> None:
    provider = ScriptedModelProvider([ScriptedReply()])
    use(provider)
    project = _project(tmp_path, tiers=EMPTY_TIERS)
    result = runner.invoke(app, ["model", "ping", "--tier", "strong", str(project)])
    assert result.exit_code == 0, result.output
    assert [r.model for r in provider.requests] == ["anthropic/claude-sonnet-5.6"]


def test_tier_without_a_model_is_an_error_and_nothing_is_logged(tmp_path: Path, use: Use) -> None:
    provider = ScriptedModelProvider([ScriptedReply()])
    use(provider)
    # The `local` profile supplies no models (M3-02); `default` supplies one per tier.
    project = _project(tmp_path, tiers=EMPTY_TIERS, profile="local")
    before = (project / "events.jsonl").read_bytes()
    result = runner.invoke(app, ["model", "ping", "--tier", "strong", str(project)])
    assert result.exit_code == 1
    assert "no model is configured for the tier strong" in result.output
    assert provider.requests == ()
    assert (project / "events.jsonl").read_bytes() == before


def test_unknown_tier_is_a_usage_error(tmp_path: Path) -> None:
    result = runner.invoke(app, ["model", "ping", "--tier", "huge", str(tmp_path)])
    assert result.exit_code == 2


def test_directory_without_a_project_fails(tmp_path: Path) -> None:
    result = runner.invoke(app, ["model", "ping", str(tmp_path)])
    assert result.exit_code == 1
    assert "utux.yaml" in result.output


def test_model_command_is_listed_in_the_help() -> None:
    assert "model" in runner.invoke(app, ["--help"]).output


# The project lock and the configured local server (M1-05)


def test_ping_is_refused_while_another_command_holds_the_lock(tmp_path: Path, use: Use) -> None:
    provider = ScriptedModelProvider([ScriptedReply()])
    use(provider)
    project = _project(tmp_path)
    with project_lock(project, "synthetic holder"):
        result = runner.invoke(app, ["model", "ping", str(project)])
    assert result.exit_code == 1
    assert f"process {os.getpid()}" in result.output
    assert provider.requests == ()
    assert [e.type for e in EventLog(project / "events.jsonl")] == [EventType.PROJECT_CREATED]


def test_ping_passes_the_configured_local_server_to_the_profile(tmp_path: Path, use: Use) -> None:
    use(ScriptedModelProvider([ScriptedReply()], is_external=False))
    project = _project(tmp_path)
    config = project / "utux.yaml"
    text = config.read_text(encoding="utf-8")
    old = "  base_url: http://localhost:11434/v1\n"
    assert text.count(old) == 1
    config.write_text(text.replace(old, "  base_url: http://127.0.0.1:8080/v1\n"), "utf-8")
    result = runner.invoke(app, ["model", "ping", str(project)])
    assert result.exit_code == 0, result.output
    assert use.local_base_urls == ["http://127.0.0.1:8080/v1"]
