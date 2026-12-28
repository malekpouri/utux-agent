"""M0-11: the provider of each profile."""

import pytest

from utux.errors import ModelProviderConfigError
from utux.providers import profiles
from utux.schemas.common import Tier
from utux.schemas.project_config import Models, ProjectConfig
from utux.verification.support import resolve_routing


def test_default_profile_is_openrouter() -> None:
    provider = profiles.provider_for_profile("default")
    assert provider.name == "openrouter"
    assert provider.is_external is True


def test_local_profile_is_a_local_openai_compatible_server() -> None:
    provider = profiles.provider_for_profile("local")
    assert provider.name == "ollama"
    assert provider.is_external is False


def test_unknown_profile_is_a_configuration_error() -> None:
    with pytest.raises(ModelProviderConfigError, match="synthetic-profile"):
        profiles.provider_for_profile("synthetic-profile")


def test_local_profile_uses_the_configured_address() -> None:
    provider = profiles.provider_for_profile("local", local_base_url="http://127.0.0.1:8080/v1")
    assert provider.name == "ollama"
    assert provider.is_external is False


def test_a_local_profile_pointed_at_another_host_is_external() -> None:
    # is_external is derived from the host, not from the profile's name.
    provider = profiles.provider_for_profile(
        "local", local_base_url="https://models.example.org/v1"
    )
    assert provider.is_external is True


def test_the_default_address_is_ollamas() -> None:
    assert profiles.OLLAMA_BASE_URL == "http://localhost:11434/v1"


# Default models per tier (M3-02, maintainer 2026-12-28: arm C of the model study) ---------------

DEFAULT_MODELS = Models(
    tiers={
        Tier.LIGHT: "openai/gpt-4o-mini",
        Tier.STANDARD: "openai/gpt-6.2-sol",
        Tier.STRONG: "anthropic/claude-sonnet-5.6",
    },
    families={
        "openai/gpt-4o-mini": "openai",
        "openai/gpt-6.2-sol": "openai",
        "anthropic/claude-sonnet-5.6": "anthropic",
    },
    output_limits={
        "openai/gpt-4o-mini": 4096,
        "openai/gpt-6.2-sol": 25000,
        "anthropic/claude-sonnet-5.6": 25000,
    },
)


def _config(profile: str = "default", models: dict[str, object] | None = None) -> ProjectConfig:
    document: dict[str, object] = {
        "schema_version": 1,
        "profile": profile,
        "data_policy": "external_allowed",
        "budget": {"total_usd": 1},
    }
    if models is not None:
        document["models"] = models
    return ProjectConfig.validate_document(document, "utux.yaml")


def test_the_default_profile_names_a_model_for_every_tier() -> None:
    assert profiles.PROFILE_MODELS["default"] == DEFAULT_MODELS


def test_the_local_profile_names_no_models() -> None:
    # Which local models a user has is theirs to say in utux.yaml.
    assert profiles.PROFILE_MODELS["local"] == Models()


def test_every_profile_has_its_models() -> None:
    assert set(profiles.PROFILE_MODELS) == set(profiles.PROFILES)


def test_a_project_without_models_gets_its_profiles() -> None:
    assert profiles.models_for(_config()) == DEFAULT_MODELS


def test_utux_yaml_wins_key_by_key() -> None:
    models = profiles.models_for(
        _config(
            models={
                "tiers": {"strong": "synthetic/strong-model"},
                "roles": {"verifier_s4": "strong"},
                "families": {"synthetic/strong-model": "synthetic", "openai/gpt-4o-mini": "other"},
                "output_limits": {"synthetic/strong-model": 1000, "openai/gpt-6.2-sol": 30000},
            }
        )
    )
    assert models.tiers == {
        Tier.LIGHT: "openai/gpt-4o-mini",
        Tier.STANDARD: "openai/gpt-6.2-sol",
        Tier.STRONG: "synthetic/strong-model",
    }
    assert models.roles == {"verifier_s4": Tier.STRONG}
    assert models.families == {
        "openai/gpt-4o-mini": "other",
        "openai/gpt-6.2-sol": "openai",
        "anthropic/claude-sonnet-5.6": "anthropic",
        "synthetic/strong-model": "synthetic",
    }
    assert models.output_limits == {
        "openai/gpt-4o-mini": 4096,
        "openai/gpt-6.2-sol": 30000,
        "anthropic/claude-sonnet-5.6": 25000,
        "synthetic/strong-model": 1000,
    }


def test_a_local_project_has_only_its_own_models() -> None:
    config = _config("local", {"tiers": {"light": "synthetic/local-model"}})
    assert profiles.models_for(config) == config.models


def test_an_unknown_profile_supplies_no_models() -> None:
    config = _config("synthetic-profile", {"tiers": {"light": "synthetic/model"}})
    assert profiles.models_for(config) == config.models


def test_the_verifier_routing_uses_the_profiles_models() -> None:
    routing = resolve_routing(_config())
    assert routing.models["verifier_s2"] == "openai/gpt-4o-mini"
    assert routing.models["verifier_s3"] == "openai/gpt-6.2-sol"
    assert routing.models["verifier_s4"] == "openai/gpt-6.2-sol"
    assert routing.models["verifier_s5"] == "anthropic/claude-sonnet-5.6"
