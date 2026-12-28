"""The provider of each profile (specification, section 5, "Profiles")."""

from collections.abc import Mapping
from types import MappingProxyType

from utux.errors import ModelProviderConfigError
from utux.interfaces.model_provider import ModelProvider
from utux.providers.openai_compatible import (
    OPENROUTER_KEY_VARIABLE,
    OpenAICompatibleProvider,
    openrouter,
)
from utux.schemas.common import Tier
from utux.schemas.project_config import Models, ProjectConfig

OLLAMA_BASE_URL = "http://localhost:11434/v1"
PROFILES = ("default", "local")

PROFILE_MODELS: Mapping[str, Models] = MappingProxyType(
    {
        # Arm C of the model-sensitivity study on gold v0's dev split, chosen by
        # the maintainer on 2026-12-28 (docs/eval/models-v0.md). Output limits:
        # 25,000 for the two reasoning models (OpenAI's advice for reasoning
        # models; our choice for Sonnet 5.6), 4,096 for gpt-4o-mini.
        "default": Models(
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
        ),
        # The local models a user has are theirs to name in utux.yaml.
        "local": Models(),
    }
)
"""The models each profile supplies where `utux.yaml` sets none (M3-02)."""


def models_for(config: ProjectConfig) -> Models:
    """A project's models: its profile's, with `utux.yaml`'s `models` winning key by key.

    Each of `tiers`, `roles`, `families` and `output_limits` is merged on its
    own: a tier, role, family or limit that `utux.yaml` sets replaces the
    profile's, and the rest of the profile's stay. A profile without models,
    such as `local`, or an unknown one supplies nothing.
    """
    base = PROFILE_MODELS.get(config.profile, Models())
    own = config.models
    return Models(
        tiers={**base.tiers, **own.tiers},
        roles={**base.roles, **own.roles},
        families={**base.families, **own.families},
        output_limits={**base.output_limits, **own.output_limits},
    )


def provider_for_profile(profile: str, *, local_base_url: str = OLLAMA_BASE_URL) -> ModelProvider:
    """Return the model provider of a profile.

    `default` is OpenRouter. `local` is an OpenAI-compatible server at
    `local_base_url`, `local_server.base_url` in `utux.yaml`, which needs no
    key. Whether it is external is derived from the host of that address,
    as for every provider: a server on another machine is external.

    Raises:
        ModelProviderConfigError: If the profile is not known, or its
            provider cannot be created.
    """
    if profile == "default":
        return openrouter()
    if profile == "local":
        return OpenAICompatibleProvider(name="ollama", base_url=local_base_url, api_key_env=None)
    raise ModelProviderConfigError(
        f"the profile {profile} has no provider; known profiles: {', '.join(PROFILES)}"
    )


def key_variable_for_profile(profile: str) -> str | None:
    """The environment variable that holds the API key of a profile's provider, or None.

    `default` (OpenRouter) needs `OPENROUTER_API_KEY`; `local` needs no key.
    Only the variable's name is given; the key is never read here.

    Raises:
        ModelProviderConfigError: If the profile is not known.
    """
    if profile == "default":
        return OPENROUTER_KEY_VARIABLE
    if profile == "local":
        return None
    raise ModelProviderConfigError(
        f"the profile {profile} has no provider; known profiles: {', '.join(PROFILES)}"
    )
