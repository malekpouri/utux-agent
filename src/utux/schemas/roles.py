"""The role registry: every agent role, its default tier, and who may escalate (M3-03).

A role starts at its tier: `models.roles` in `utux.yaml` if it names the
role, else the default here (specification section 9). Only the roles
listed here exist; `utux.yaml` may not name another (`unknown_role`).
Later roles join the registry in the tasks that add them.

Escalation (ADR-0025) covers the pipeline roles of stages 1 to 6. The
verifier roles S1 to S5 keep RFC-001's re-ask at the same tier: S3 one tier
up would share S5's family (ADR-0021), and the protocol measured on gold v0
would change (maintainer, 2026-12-28).
"""

from collections.abc import Mapping
from types import MappingProxyType

from utux.schemas.common import Tier

PIPELINE_TIERS: Mapping[str, Tier] = MappingProxyType(
    {
        "ideator": Tier.STANDARD,
        "idea_critic": Tier.STRONG,
        "query_writer": Tier.STANDARD,
        "literature_reviewer": Tier.STANDARD,
        "methodologist": Tier.STRONG,
        "implementer": Tier.STANDARD,
        "analyst": Tier.STANDARD,
        "writer": Tier.STANDARD,
    }
)
"""The roles of the workflow's stages, which may escalate."""

VERIFIER_TIERS: Mapping[str, Tier] = MappingProxyType(
    {
        "verifier_s1": Tier.LIGHT,
        "verifier_s2": Tier.LIGHT,
        "verifier_s3": Tier.STANDARD,
        "verifier_s4": Tier.STANDARD,
        "verifier_s5": Tier.STRONG,
    }
)
"""The roles of RFC-001's steps S1 to S5, which never escalate."""

ROLE_TIERS: Mapping[str, Tier] = MappingProxyType({**PIPELINE_TIERS, **VERIFIER_TIERS})
"""Every role and its default tier."""

PIPELINE_ROLES = frozenset(PIPELINE_TIERS)
VERIFIER_ROLES = frozenset(VERIFIER_TIERS)

_ORDER = (Tier.LIGHT, Tier.STANDARD, Tier.STRONG)


def step_up(tier: Tier) -> Tier | None:
    """The tier one above, or None above `strong`."""
    index = _ORDER.index(tier)
    return _ORDER[index + 1] if index + 1 < len(_ORDER) else None


def escalated_tier(role: str, tier: Tier) -> Tier | None:
    """The tier a rejected output of a role is asked again at, or None if it is not.

    Raises:
        KeyError: The role is not in the registry.
    """
    if role not in ROLE_TIERS:
        raise KeyError(role)
    return step_up(tier) if role in PIPELINE_TIERS else None
