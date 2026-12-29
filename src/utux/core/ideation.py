"""Stage 1: the answers of the ideator and the idea critic, and `idea.md` (M3-07).

The ideator proposes three to six candidates. The idea critic assesses each,
says whether it is feasible with the data and the pack's tools, and ranks
them all. The models propose; fixed rules decide:

- a candidate that needs a package the pack's image does not have is not
  feasible, whatever the critic says;
- the chosen idea is the best ranked feasible candidate;
- if none is feasible the ideas are rejected, and the ideator is asked again
  one tier up with the reasons, as after any rejection (ADR-0025).

`idea.md` is rendered from the validated answers, with the reason for each
rank and the candidates that are not feasible.
"""

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from utux.errors import AnswerRejectedError

CANDIDATES_MISMATCH = "candidates_mismatch"
NO_FEASIBLE_IDEA = "no_feasible_idea"
"""The codes of this stage's rejections, logged as `retry_reason`."""

Text = Annotated[str, Field(min_length=1, strict=True)]
Line = Annotated[str, Field(pattern=r"^[^\r\n]*\S[^\r\n]*$", strict=True)]
"""One line that is not blank: it is written into a heading or a list."""


class _Output(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Candidate(_Output):
    """One candidate idea."""

    title: Line
    hypothesis: Text
    approach: Text
    data: Text
    packages: tuple[Line, ...]


class Ideas(_Output):
    """The ideator's answer: three to six candidates."""

    candidates: Annotated[tuple[Candidate, ...], Field(min_length=3, max_length=6)]


class Assessment(_Output):
    """The critic's assessment of one candidate, named by its id."""

    id: Line
    strengths: Text
    weaknesses: Text
    feasible: Annotated[bool, Field(strict=True)]
    feasibility_reason: Text
    rank_reason: Text


class Critique(_Output):
    """The critic's answer: every candidate assessed, and all of them ranked, best first."""

    assessments: tuple[Assessment, ...]
    ranking: tuple[Line, ...]


@dataclass(frozen=True)
class Judged:
    """A candidate with its assessment.

    Attributes:
        name: Its id, `I1` and up in the order the ideator gave.
        candidate: The candidate.
        assessment: The critic's assessment.
        reasons: Why it is not feasible; empty if it is.
    """

    name: str
    candidate: Candidate
    assessment: Assessment
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class Verdict:
    """The candidates by rank: the feasible ones, of which the first is chosen, and the others."""

    feasible: tuple[Judged, ...]
    infeasible: tuple[Judged, ...]


def _named(ideas: Ideas) -> dict[str, Candidate]:
    return {f"I{n}": candidate for n, candidate in enumerate(ideas.candidates, start=1)}


def _normal(package: str) -> str:
    """A package name as pip compares it."""
    return re.sub(r"[-_.]+", "-", package.strip()).lower()


def missing_packages(ideas: Ideas, packages: Iterable[str]) -> dict[str, tuple[str, ...]]:
    """The packages each candidate needs that are not in the pack's image, by candidate id."""
    present = {_normal(package) for package in packages}
    missing = {
        name: tuple(p for p in candidate.packages if _normal(p) not in present)
        for name, candidate in _named(ideas).items()
    }
    return {name: found for name, found in missing.items() if found}


def check_critique(critique: Critique, ideas: Ideas) -> None:
    """Refuse a critique that does not assess and rank every candidate exactly once.

    Raises:
        AnswerRejectedError: The ids do not match the candidates.
    """
    wanted = sorted(_named(ideas))
    for what, found in (
        ("assessments", [a.id for a in critique.assessments]),
        ("ranking", list(critique.ranking)),
    ):
        if sorted(found) != wanted:
            raise AnswerRejectedError(
                CANDIDATES_MISMATCH,
                f"{what} names {', '.join(found) or 'no candidate'}; it must name each of "
                f"{', '.join(wanted)} exactly once",
            )


def judge(ideas: Ideas, critique: Critique, packages: Iterable[str]) -> Verdict:
    """Order the candidates by the critic's ranking and separate those that are not feasible."""
    named = _named(ideas)
    assessments = {a.id: a for a in critique.assessments}
    missing = missing_packages(ideas, packages)
    judged = []
    for name in critique.ranking:
        assessment = assessments[name]
        reasons = () if assessment.feasible else (assessment.feasibility_reason,)
        if name in missing:
            needs = f"It needs {', '.join(missing[name])}, which the pack's image does not have."
            reasons = (needs, *reasons)
        judged.append(Judged(name, named[name], assessment, reasons))
    return Verdict(
        feasible=tuple(j for j in judged if not j.reasons),
        infeasible=tuple(j for j in judged if j.reasons),
    )


def check_feasible(verdict: Verdict) -> None:
    """Refuse ideas of which none is feasible.

    Raises:
        AnswerRejectedError: No candidate is feasible; the message has each reason.
    """
    if verdict.feasible:
        return
    reasons = "; ".join(
        f"{j.candidate.title} ({j.name}): {' '.join(j.reasons)}" for j in verdict.infeasible
    )
    raise AnswerRejectedError(NO_FEASIBLE_IDEA, f"no candidate is feasible. {reasons}")


def numbered(ideas: Ideas, packages: Iterable[str]) -> str:
    """The candidates as the critic reads them, each with its id."""
    missing = missing_packages(ideas, packages)
    parts = []
    for name, candidate in _named(ideas).items():
        lacking = (
            f"\nNot in the pack's image: {', '.join(missing[name])}" if name in missing else ""
        )
        parts.append(
            f"{name}: {candidate.title}\nHypothesis: {candidate.hypothesis}\n"
            f"Approach: {candidate.approach}\nData: {candidate.data}\n"
            f"Packages: {_listed(candidate)}{lacking}"
        )
    return "\n\n".join(parts)


def tools_text(packages: Mapping[str, str], limits: str) -> str:
    """What a run has to work with, as both roles read it."""
    return (
        "The code of the project runs in a sandbox with no network. It has Python's standard "
        f"library and these packages: {', '.join(sorted(packages)) or 'none'}. The limits of "
        f"a run: {limits}."
    )


def _listed(candidate: Candidate) -> str:
    return ", ".join(candidate.packages) or "none"


def _body(judged: Judged, why: str) -> str:
    candidate, assessment = judged.candidate, judged.assessment
    return (
        f"\nHypothesis: {candidate.hypothesis}\n"
        f"\nApproach: {candidate.approach}\n"
        f"\nData: {candidate.data}\n"
        f"\nPackages: {_listed(candidate)}\n"
        f"\n{why}: {assessment.rank_reason}\n"
        f"\nStrengths: {assessment.strengths}\n"
        f"\nWeaknesses: {assessment.weaknesses}\n"
        f"\nFeasibility: {assessment.feasibility_reason}\n"
    )


def render_idea(verdict: Verdict, shared_model: str | None = None) -> str:
    """Write `idea.md`: the chosen idea, the others by rank, and those not feasible.

    `shared_model` is the model that gave both accepted answers, if one did.
    It is named, since the critique then does not come from another model.

    Raises:
        AnswerRejectedError: No candidate is feasible, so there is no idea to write.
    """
    check_feasible(verdict)
    chosen, *others = verdict.feasible
    parts = [
        f"# Idea\n\n## Chosen idea: {chosen.candidate.title} ({chosen.name})\n",
        _body(chosen, "Why it was chosen"),
    ]
    if others:
        parts.append("\n## Other candidates, by rank\n")
    # The place among the feasible ones: a candidate that is not has none.
    for place, judged in enumerate(others, start=2):
        parts.append(f"\n### Rank {place}: {judged.candidate.title} ({judged.name})\n")
        parts.append(_body(judged, "Why it has this rank"))
    if verdict.infeasible:
        parts.append("\n## Candidates that are not feasible\n")
    for judged in verdict.infeasible:
        parts.append(
            f"\n### {judged.candidate.title} ({judged.name})\n"
            f"\nHypothesis: {judged.candidate.hypothesis}\n"
            f"\nNot feasible: {' '.join(judged.reasons)}\n"
        )
    if shared_model is not None:
        parts.append(
            "\n## Models\n\nThe ideator and the idea critic used the same model, "
            f"{shared_model}, so the critique does not come from an independent model.\n"
        )
    return "".join(parts)
