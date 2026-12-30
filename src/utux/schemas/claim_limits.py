"""The contract of `limits.json`: what the writer may not go beyond (M3-10).

A limit is not a claim with evidence, so it is not in the claim ledger. Code
writes this file, never a model: the scope of the result records that support
claims, the result of the literature search with what it leaves open, and the
narrower claim of a person's hypothesis when there is one. A writer may state
the novelty of the work only with the text of the `novelty` limit.
"""

from enum import StrEnum
from pathlib import Path
from typing import Annotated, ClassVar, Self

from pydantic import Field, model_validator

from utux.schemas.base import ContractDocument, ContractPart, field_problem, raise_field_problems
from utux.schemas.common import ArtifactId, NonEmptyText
from utux.schemas.json_io import read_json

LIMITS_FILE = "limits.json"


class LimitKind(StrEnum):
    """What a limit is about."""

    SCOPE = "scope"
    NARROWER = "narrower"
    NOVELTY = "novelty"
    SEARCH_FAILED = "search_failed"
    CLOSE_WORK_NOT_READ = "close_work_not_read"
    GAP = "gap"


class Limit(ContractPart):
    """One limit, in words that may be quoted as they are."""

    id: Annotated[str, Field(pattern=r"^L[0-9]{3,}$", strict=True)]
    kind: LimitKind
    text: NonEmptyText


class ResultScope(ContractPart):
    """What the result records that support claims are about.

    Attributes:
        execution_run_id: The one execution they come from.
        datasets: Their datasets.
        splits: Their splits; empty when no record states one.
        models: Their models; empty when no record states one.
        records: Their ids.
    """

    execution_run_id: Annotated[str, Field(pattern=r"^r[0-9]{3,}$", strict=True)]
    datasets: Annotated[tuple[NonEmptyText, ...], Field(min_length=1)]
    splits: tuple[NonEmptyText, ...]
    models: tuple[NonEmptyText, ...]
    records: Annotated[tuple[NonEmptyText, ...], Field(min_length=1)]


class ClaimLimits(ContractDocument):
    """The limits of a project's claims. Every field is required.

    Attributes:
        scope: What the results are about, or null without result records.
        supported_claim: The narrower claim that the data supports, from the
            check of a person's hypothesis, or null.
        search_artifact: The version of the literature search the novelty
            limits come from, or null when no search was made.
        limits: Every limit in words, with its own id.
    """

    SCHEMA_VERSION: ClassVar[int] = 1

    scope: ResultScope | None
    supported_claim: NonEmptyText | None
    search_artifact: ArtifactId | None
    limits: tuple[Limit, ...]

    @model_validator(mode="after")
    def _the_limits_state_the_fields(self) -> Self:
        problems = []
        ids = [limit.id for limit in self.limits]
        kinds = [limit.kind for limit in self.limits]
        if len(set(ids)) != len(ids):
            problems.append(field_problem("duplicate_id", "each limit has its own id", "limits"))
        for kind, value in (
            (LimitKind.SCOPE, self.scope),
            (LimitKind.NARROWER, self.supported_claim),
        ):
            if kinds.count(kind) != (0 if value is None else 1):
                problems.append(
                    field_problem("does_not_follow", f"one {kind.value} limit states it", "limits")
                )
        if kinds.count(LimitKind.NOVELTY) != 1:
            problems.append(field_problem("novelty_required", "one limit states it", "limits"))
        raise_field_problems(type(self).__name__, problems)
        return self


def load_claim_limits(path: Path) -> ClaimLimits:
    """Read and validate a limits file.

    Raises:
        ContractValidationError: If the file cannot be read or is not valid.
    """
    return ClaimLimits.validate_document(read_json(path), str(path))
