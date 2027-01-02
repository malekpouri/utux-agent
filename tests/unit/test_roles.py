"""M3-03: the role registry, each role's default tier, and who may escalate.

Escalation covers the pipeline roles only. The verifier roles S1 to S5 keep
RFC-001's re-ask at the same tier: S3 one tier up would be on S5's family
(ADR-0021), and the measured protocol would change (ADR-0025, maintainer
2026-12-28).
"""

import pytest

from utux.errors import ContractValidationError
from utux.schemas.common import Tier
from utux.schemas.project_config import ProjectConfig
from utux.schemas.roles import (
    PIPELINE_ROLES,
    ROLE_TIERS,
    VERIFIER_ROLES,
    escalated_tier,
    step_up,
)
from utux.verification.support import DEFAULT_TIERS


def test_every_role_has_its_default_tier() -> None:
    # Specification section 9: methodology is strong work; code and analysis standard.
    # Ideas are drafting; their critique is review (M3-07).
    assert ROLE_TIERS == {
        "ideator": Tier.STANDARD,
        "idea_critic": Tier.STRONG,
        "query_writer": Tier.STANDARD,
        "literature_reviewer": Tier.STANDARD,
        "methodologist": Tier.STRONG,
        "implementer": Tier.STANDARD,
        "analyst": Tier.STANDARD,
        "writer": Tier.STANDARD,
        "verifier_s1": Tier.LIGHT,
        "verifier_s2": Tier.LIGHT,
        "verifier_s3": Tier.STANDARD,
        "verifier_s4": Tier.STANDARD,
        "verifier_s5": Tier.STRONG,
    }


def test_the_roles_are_pipeline_or_verifier_roles() -> None:
    pipeline = {
        "ideator",
        "idea_critic",
        "query_writer",
        "literature_reviewer",
        "methodologist",
        "implementer",
        "analyst",
        "writer",
    }
    assert frozenset(pipeline) == PIPELINE_ROLES
    assert frozenset(f"verifier_s{n}" for n in range(1, 6)) == VERIFIER_ROLES
    assert set(ROLE_TIERS) == PIPELINE_ROLES | VERIFIER_ROLES
    assert not PIPELINE_ROLES & VERIFIER_ROLES


def test_the_verifier_uses_the_registry() -> None:
    assert dict(DEFAULT_TIERS) == {role: ROLE_TIERS[role] for role in VERIFIER_ROLES}


def test_one_tier_up() -> None:
    assert step_up(Tier.LIGHT) is Tier.STANDARD
    assert step_up(Tier.STANDARD) is Tier.STRONG
    assert step_up(Tier.STRONG) is None


@pytest.mark.parametrize("role", sorted(PIPELINE_ROLES))
def test_a_pipeline_role_escalates_one_tier_up(role: str) -> None:
    assert escalated_tier(role, Tier.LIGHT) is Tier.STANDARD
    assert escalated_tier(role, Tier.STANDARD) is Tier.STRONG
    assert escalated_tier(role, Tier.STRONG) is None


@pytest.mark.parametrize("role", sorted(VERIFIER_ROLES))
@pytest.mark.parametrize("tier", list(Tier))
def test_no_verifier_role_can_escalate(role: str, tier: Tier) -> None:
    assert escalated_tier(role, tier) is None


def test_an_unknown_role_cannot_escalate() -> None:
    with pytest.raises(KeyError):
        escalated_tier("planner", Tier.LIGHT)


def _config(roles: dict[str, str]) -> ProjectConfig:
    return ProjectConfig.validate_document(
        {
            "schema_version": 1,
            "data_policy": "local_only",
            "budget": {"total_usd": 1},
            "models": {"roles": roles},
        },
        "utux.yaml",
    )


def test_every_known_role_may_be_moved() -> None:
    config = _config(dict.fromkeys(ROLE_TIERS, "light"))
    assert set(config.models.roles) == set(ROLE_TIERS)


def test_an_unknown_role_is_refused() -> None:
    with pytest.raises(ContractValidationError) as raised:
        _config({"planner": "strong"})
    assert [(p.field, p.code) for p in raised.value.problems] == [
        ("models.roles.planner", "unknown_role")
    ]
