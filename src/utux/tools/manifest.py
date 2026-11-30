"""The permission manifest of an MCP server, and the servers of a domain pack (M2-07).

A manifest states which tools a server exposes to utux, which paths it may
read or write, which hosts it may reach and which credentials it receives
(`docs/spec.md`, section 10). It pins the server's version. utux enforces
the tools and the credentials; for a server run as a child process, the
paths and hosts are shown and approved, not enforced (ADR-0013).

Manifests live in a domain pack, `packs/<pack>/mcp/<server>.json`. A project
enables a pack with `domain_pack`; `utux.yaml` may set only the path of a
server's executable, never define a server (maintainer, 2026-11-30).
"""

from enum import StrEnum
from pathlib import Path
from typing import Annotated, ClassVar

from pydantic import Field, ValidationInfo, field_validator
from pydantic_core import PydanticCustomError

from utux.errors import ToolUnavailableError
from utux.schemas.base import ContractDocument, ContractPart
from utux.schemas.common import Identifier, NonEmptyText
from utux.schemas.text_io import read_contract_text

MCP_DIRECTORY = "mcp"
"""The directory of a pack that holds its servers' manifests."""

CredentialName = Annotated[str, Field(pattern=r"^[A-Z_][A-Z0-9_]*$", strict=True)]
"""The name of an environment variable."""


class Access(StrEnum):
    """What a server may do with a path."""

    READ = "read"
    WRITE = "write"


class PathAccess(ContractPart):
    """A path a server may read or write."""

    path: NonEmptyText
    access: Access


class ServerManifest(ContractDocument):
    """The permission manifest of one MCP server."""

    SCHEMA_VERSION: ClassVar[int] = 1

    name: Identifier
    command: NonEmptyText
    args: tuple[NonEmptyText, ...]
    version: NonEmptyText
    tools: Annotated[tuple[NonEmptyText, ...], Field(min_length=1)]
    paths: tuple[PathAccess, ...]
    hosts: tuple[NonEmptyText, ...]
    credentials: tuple[CredentialName, ...]
    notes: NonEmptyText | None

    @field_validator("tools", "credentials")
    @classmethod
    def _distinct(cls, value: tuple[str, ...], info: ValidationInfo) -> tuple[str, ...]:
        if len(set(value)) != len(value):
            # duplicate_tool or duplicate_credential
            code = f"duplicate_{(info.field_name or 'name').removesuffix('s')}"
            raise PydanticCustomError(code, "each name is listed once")
        return value


def load_manifest(path: Path) -> ServerManifest:
    """Read and validate a server manifest.

    Raises:
        ContractValidationError: The file cannot be read or is not a valid manifest.
    """
    return ServerManifest.from_json(read_contract_text(path), str(path))


def pack_servers(packs: Path, pack: str) -> dict[str, Path]:
    """The manifest files of a domain pack's servers, by server name.

    Raises:
        ToolUnavailableError: The pack does not exist, or a manifest is not
            named after its server.
        ContractValidationError: A manifest is not valid.
    """
    directory = packs / pack
    if not directory.is_dir():
        raise ToolUnavailableError(f"the domain pack {pack} does not exist in {packs}")
    servers: dict[str, Path] = {}
    for path in sorted((directory / MCP_DIRECTORY).glob("*.json")):
        manifest = load_manifest(path)
        if manifest.name != path.stem:
            raise ToolUnavailableError(
                f"{path} defines the server {manifest.name}; a manifest is named after its server"
            )
        servers[manifest.name] = path
    return servers
