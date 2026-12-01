"""Every verification step's actor is one an event may have (M2-13).

The steps pass their actor to the model caller, and `LoggedModelCaller`
writes it into a `model_call` event, whose actor must be `agent:`,
`human:` or `system:` with an id. The scripted callers of the steps' tests
ignore the actor, so this test holds the constants to the event's rule.
"""

import pytest

from utux.schemas.event import EventStatus, EventType, NewEvent
from utux.verification import claims, evidence, independent, record, scope, semantic


@pytest.mark.parametrize(
    "module", [claims, evidence, semantic, scope, independent, record], ids=lambda m: m.__name__
)
def test_each_steps_actor_is_a_valid_event_actor(module: object) -> None:
    actor = module.ACTOR  # type: ignore[attr-defined]
    NewEvent(actor=actor, type=EventType.MODEL_CALL, status=EventStatus.OK, model="synthetic")


def test_the_model_steps_act_as_agents_and_s6_as_the_system() -> None:
    assert [m.ACTOR for m in (claims, evidence, semantic, scope, independent)] == [
        f"agent:verifier-s{n}" for n in range(1, 6)
    ]
    assert record.ACTOR == "system:utux"
