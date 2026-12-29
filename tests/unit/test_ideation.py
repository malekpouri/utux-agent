"""M3-07: the answers of the ideator and the idea critic, their checks, and `idea.md`.

Every candidate and assessment is synthetic.
"""

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from utux.core.ideation import (
    Critique,
    Ideas,
    check_critique,
    check_feasible,
    judge,
    missing_packages,
    numbered,
    render_idea,
)

from utux.core.agents import load_prompt
from utux.errors import AnswerRejectedError

PROMPTS = Path(__file__).parents[2] / "packs" / "generic" / "prompts"
PACKAGES = ("numpy", "scikit-learn")


def _candidate(title: str, packages: tuple[str, ...] = ("numpy",)) -> dict[str, Any]:
    return {
        "title": title,
        "hypothesis": f"Synthetic hypothesis of {title}.",
        "approach": f"Synthetic approach of {title}.",
        "data": "The synthetic table of inputs/data.md.",
        "packages": list(packages),
    }


def _assessment(name: str, feasible: bool = True) -> dict[str, Any]:
    return {
        "id": name,
        "strengths": f"Strength of {name}.",
        "weaknesses": f"Weakness of {name}.",
        "feasible": feasible,
        "feasibility_reason": f"Feasibility of {name}.",
        "rank_reason": f"Rank reason of {name}.",
    }


def _ideas(*candidates: dict[str, Any]) -> Ideas:
    found = candidates or tuple(_candidate(f"Idea {letter}") for letter in "ABC")
    return Ideas.model_validate({"candidates": list(found)})


def _critique(ranking: list[str], infeasible: tuple[str, ...] = ()) -> Critique:
    return Critique.model_validate(
        {
            "assessments": [_assessment(n, n not in infeasible) for n in sorted(set(ranking))],
            "ranking": ranking,
        }
    )


@pytest.mark.parametrize("count", [0, 1, 2, 7])
def test_several_candidates_means_three_to_six(count: int) -> None:
    with pytest.raises(ValidationError):
        Ideas.model_validate({"candidates": [_candidate(f"Idea {n}") for n in range(count)]})


def test_a_title_is_one_line() -> None:
    # It becomes a heading of idea.md.
    with pytest.raises(ValidationError):
        _ideas(*(_candidate("Idea\n## Chosen idea") for _ in range(3)))


def test_the_critic_must_assess_and_rank_each_candidate_once() -> None:
    ideas = _ideas()
    check_critique(_critique(["I2", "I1", "I3"]), ideas)
    twice = Critique.model_validate(
        {
            "assessments": [_assessment(n) for n in ("I1", "I2", "I2")],
            "ranking": ["I1", "I2", "I3"],
        }
    )
    for wrong in (
        _critique(["I1", "I2"]),
        _critique(["I1", "I2", "I4"]),
        _critique(["I1", "I2", "I3", "I3"]),
        twice,
    ):
        with pytest.raises(AnswerRejectedError) as caught:
            check_critique(wrong, ideas)
        assert caught.value.code == "candidates_mismatch"


def test_missing_packages_compares_names_as_pip_does() -> None:
    ideas = _ideas(
        _candidate("A", ("NumPy", "scikit_learn")), _candidate("B", ("torch",)), _candidate("C", ())
    )
    assert missing_packages(ideas, PACKAGES) == {"I2": ("torch",)}


def test_the_best_ranked_feasible_candidate_is_chosen() -> None:
    verdict = judge(_ideas(), _critique(["I3", "I1", "I2"], infeasible=("I3",)), PACKAGES)
    assert [c.name for c in verdict.feasible] == ["I1", "I2"]
    assert [(c.name, c.reasons) for c in verdict.infeasible] == [("I3", ("Feasibility of I3.",))]


def test_a_missing_package_is_infeasible_whatever_the_critic_says() -> None:
    ideas = _ideas(_candidate("A", ("torch",)), _candidate("B"), _candidate("C"))
    verdict = judge(ideas, _critique(["I1", "I2", "I3"]), PACKAGES)
    assert [c.name for c in verdict.feasible] == ["I2", "I3"]
    (refused,) = verdict.infeasible
    assert refused.reasons == ("It needs torch, which the pack's image does not have.",)


def test_no_feasible_candidate_is_a_rejection_that_gives_the_reasons() -> None:
    verdict = judge(_ideas(), _critique(["I1", "I2", "I3"], ("I1", "I2", "I3")), PACKAGES)
    with pytest.raises(AnswerRejectedError) as caught:
        check_feasible(verdict)
    assert caught.value.code == "no_feasible_idea"
    for name in ("I1", "I2", "I3"):
        assert f"Feasibility of {name}." in str(caught.value)


def test_idea_md_gives_the_ranking_the_reason_and_the_infeasible_ones() -> None:
    ideas = _ideas(_candidate("A", ("torch",)), _candidate("B"), _candidate("C"))
    text = render_idea(judge(ideas, _critique(["I1", "I3", "I2"]), PACKAGES))
    assert text == (
        "# Idea\n"
        "\n## Chosen idea: C (I3)\n"
        "\nHypothesis: Synthetic hypothesis of C.\n"
        "\nApproach: Synthetic approach of C.\n"
        "\nData: The synthetic table of inputs/data.md.\n"
        "\nPackages: numpy\n"
        "\nWhy it was chosen: Rank reason of I3.\n"
        "\nStrengths: Strength of I3.\n"
        "\nWeaknesses: Weakness of I3.\n"
        "\nFeasibility: Feasibility of I3.\n"
        "\n## Other candidates, by rank\n"
        "\n### Rank 2: B (I2)\n"
        "\nHypothesis: Synthetic hypothesis of B.\n"
        "\nApproach: Synthetic approach of B.\n"
        "\nData: The synthetic table of inputs/data.md.\n"
        "\nPackages: numpy\n"
        "\nWhy it has this rank: Rank reason of I2.\n"
        "\nStrengths: Strength of I2.\n"
        "\nWeaknesses: Weakness of I2.\n"
        "\nFeasibility: Feasibility of I2.\n"
        "\n## Candidates that are not feasible\n"
        "\n### A (I1)\n"
        "\nHypothesis: Synthetic hypothesis of A.\n"
        "\nNot feasible: It needs torch, which the pack's image does not have.\n"
    )


def test_the_critic_sees_each_candidate_with_its_id_and_missing_packages() -> None:
    ideas = _ideas(_candidate("A", ("torch",)), _candidate("B"), _candidate("C"))
    text = numbered(ideas, PACKAGES)
    assert text.index("I1: A") < text.index("I2: B") < text.index("I3: C")
    assert text.count("Not in the pack's image: torch") == 1


@pytest.mark.parametrize(("role", "model"), [("ideator", Ideas), ("idea_critic", Critique)])
def test_each_prompt_shows_a_valid_example_and_asks_for_one_json_object(
    role: str, model: type[Ideas] | type[Critique]
) -> None:
    prompt = load_prompt(PROMPTS, role)
    assert prompt.version == f"{role}@1"
    assert "```" not in prompt.text
    assert "Answer with a single JSON object and nothing else" in prompt.text
    example = prompt.text.split("for example:\n\n", 1)[1].split("\n\n", 1)[0]
    model.model_validate(json.loads(example))
