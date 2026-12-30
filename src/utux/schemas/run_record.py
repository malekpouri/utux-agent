"""Schema of `.utux/run-records/<run_id>.json`: what a run runs with (M3 plan, rule 2).

The record is written when a run starts, and the run's `run_started` event
names its hash. It holds the code, the prompt versions, the model of each role
and each model's output limit. What each call used is in its `model_call`
event: a role that escalates asks a model of a higher tier.
"""

from pathlib import Path
from typing import Annotated, ClassVar, Self

from pydantic import Field, StrictBool, model_validator
from pydantic_core import InitErrorDetails

from utux.schemas.base import ContractDocument, ContractPart, field_problem, raise_field_problems
from utux.schemas.common import EventId, NonEmptyText, PositiveInt, Sha256Hash, Tier
from utux.schemas.json_io import read_json

RUN_RECORDS_DIRECTORY = ".utux/run-records"
"""Where the records are in a project, one file per run, named by its id."""

FullCommit = Annotated[str, Field(pattern=r"^[0-9a-f]{40}$", strict=True)]


class CodeState(ContractPart):
    """The utux code of a run.

    Attributes:
        utux_version: The version of the package.
        commit: The git commit, or null outside a work tree of utux.
        tree_clean: Whether nothing differs from the commit; null without one.
        changed_files: The files that differ: changed tracked files, and
            untracked ones under `src/` and `packs/`, which can run.
    """

    utux_version: NonEmptyText
    commit: FullCommit | None
    tree_clean: StrictBool | None
    changed_files: tuple[NonEmptyText, ...]

    @model_validator(mode="after")
    def _the_tree_follows(self) -> Self:
        code, reason = None, ""
        if (self.commit is None) != (self.tree_clean is None):
            code, reason = "required_with_commit", "is given exactly when the commit is"
        elif bool(self.changed_files) != (self.tree_clean is False):
            code, reason = "does_not_follow", "is false exactly when files changed"
        if code is not None:
            raise_field_problems(type(self).__name__, [field_problem(code, reason, "tree_clean")])
        return self


class RoleModel(ContractPart):
    """The tier a role starts at and its model, null when none is configured."""

    tier: Tier
    model: NonEmptyText | None


class RunRecord(ContractDocument):
    """What one run runs with.

    Attributes:
        run_id: The run, the id of its `run_started` event.
        code: The utux code.
        profile: The profile of `utux.yaml`.
        provider: The model provider.
        image_digest: The image that code runs in.
        prompts: The version of each prompt, by its name.
        roles: The roles of the workflow, each with its tier and model.
        tiers: The model of each tier that has one.
        output_limits: The output limit of each of these models.
    """

    SCHEMA_VERSION: ClassVar[int] = 1

    run_id: EventId
    code: CodeState
    profile: NonEmptyText
    provider: NonEmptyText
    image_digest: Sha256Hash
    prompts: dict[NonEmptyText, NonEmptyText]
    roles: dict[NonEmptyText, RoleModel]
    tiers: dict[Tier, NonEmptyText]
    output_limits: dict[NonEmptyText, PositiveInt]

    @model_validator(mode="after")
    def _the_parts_fit(self) -> Self:
        problems: list[InitErrorDetails] = [
            field_problem("does_not_follow", f"must be a version of {name}", f"prompts.{name}")
            for name, version in self.prompts.items()
            if not version.startswith(f"{name}@")
        ]
        problems += [
            field_problem(
                "does_not_follow",
                f"must be the model of the tier {role.tier.value}",
                f"roles.{name}.model",
            )
            for name, role in self.roles.items()
            if role.model != self.tiers.get(role.tier)
        ]
        missing = sorted(set(self.tiers.values()) - set(self.output_limits))
        if missing:
            problems.append(
                field_problem(
                    "output_limit_missing",
                    f"no output limit is recorded for {', '.join(missing)}",
                    "output_limits",
                )
            )
        raise_field_problems(type(self).__name__, problems)
        return self


def load_run_record(path: Path) -> RunRecord:
    """Read and validate a run record.

    Raises:
        ContractValidationError: If the file is missing or not valid.
    """
    return RunRecord.validate_document(read_json(path), str(path))
