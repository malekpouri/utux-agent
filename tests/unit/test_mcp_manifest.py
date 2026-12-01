"""M2-07: the permission manifest of an MCP server, and the servers of a domain pack.

Server definitions live in packs; `utux.yaml` may only enable a pack and
set a server's executable path (maintainer, 2026-11-30).
"""

import json
import sys
from pathlib import Path

import pytest
from mcp_fakes import write_manifest

from utux.errors import ContractValidationError, ToolUnavailableError
from utux.schemas.project_config import ProjectConfig
from utux.tools.approval import resolve_binding
from utux.tools.manifest import ServerManifest, load_manifest, pack_servers
from utux.workspace.hashing import hash_file

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "mcp" / "manifest"
PACKS = Path(__file__).resolve().parents[2] / "packs"


@pytest.mark.parametrize("path", sorted((FIXTURES / "valid").glob("*.json")), ids=lambda p: p.name)
def test_valid_manifests_round_trip(path: Path) -> None:
    manifest = ServerManifest.from_json(path.read_text(encoding="utf-8"), path.name)
    assert manifest.to_json() == path.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("name", "code"),
    [
        ("synthetic_no_tools", "too_short"),
        ("synthetic_duplicate_tool", "duplicate_tool"),
        ("synthetic_credential_not_a_variable", "string_pattern_mismatch"),
        ("synthetic_unknown_access", "enum"),
        ("synthetic_unknown_key", "unknown_key"),
    ],
)
def test_invalid_manifests_are_refused_for_their_reason(name: str, code: str) -> None:
    path = FIXTURES / "invalid" / f"{name}.json"
    with pytest.raises(ContractValidationError) as caught:
        ServerManifest.from_json(path.read_text(encoding="utf-8"), path.name)
    assert code in [p.code for p in caught.value.problems]


def test_the_bio_pilot_pack_defines_biomcp_pinned_and_with_two_tools() -> None:
    servers = pack_servers(PACKS, "bio-pilot")
    assert set(servers) == {"biomcp"}
    manifest = load_manifest(servers["biomcp"])
    assert (manifest.name, manifest.command, manifest.args) == ("biomcp", "biomcp", ("serve",))
    assert manifest.version == "0.9.3"
    assert manifest.tools == ("search", "get")
    # BioMCP's own "biomcp" tool runs any of its commands: never allowed.
    assert "biomcp" not in manifest.tools
    # Optional keys, passed only when set; no other variable reaches the server.
    assert set(manifest.credentials) == {"NCBI_API_KEY", "S2_API_KEY"}
    assert manifest.hosts


def test_a_pack_without_servers_has_none() -> None:
    assert pack_servers(PACKS, "generic") == {}


def test_a_pack_that_does_not_exist_is_refused() -> None:
    with pytest.raises(ToolUnavailableError, match="no-such-pack"):
        pack_servers(PACKS, "no-such-pack")


def test_the_binding_resolves_the_executable_and_hashes_it(tmp_path: Path) -> None:
    manifest = write_manifest(tmp_path)
    binding = resolve_binding(manifest)
    assert binding.server == "synthetic"
    assert binding.version == "1.0.0"
    assert binding.manifest_hash == hash_file(manifest)
    assert binding.binary_path == str(Path(sys.executable).resolve())
    assert binding.binary_hash == hash_file(Path(sys.executable).resolve())


def test_utux_yaml_may_override_the_executable_path(tmp_path: Path) -> None:
    manifest = write_manifest(tmp_path)
    other = tmp_path / "other-binary"
    other.write_bytes(b"synthetic executable\n")
    other.chmod(0o755)
    binding = resolve_binding(manifest, override=str(other))
    assert binding.binary_path == str(other.resolve())
    assert binding.binary_hash == hash_file(other)


def test_a_missing_executable_is_unavailable(tmp_path: Path) -> None:
    path = FIXTURES / "valid" / "synthetic_server.json"
    with pytest.raises(ToolUnavailableError, match="synthetic-server"):
        resolve_binding(path)


def test_utux_yaml_takes_only_binary_paths_for_mcp() -> None:
    base = {"schema_version": 1, "data_policy": "external_allowed", "budget": {"total_usd": 1.0}}
    config = ProjectConfig.validate_document(
        {**base, "domain_pack": "bio-pilot", "mcp": {"binaries": {"biomcp": "/opt/biomcp"}}}, "s"
    )
    assert config.mcp.binaries == {"biomcp": "/opt/biomcp"}
    assert ProjectConfig.validate_document(base, "s").mcp.binaries == {}
    for refused in (
        {"servers": {"biomcp": {"command": "biomcp"}}},
        {"binaries": {"biomcp": "relative/path"}},
    ):
        with pytest.raises(ContractValidationError):
            ProjectConfig.validate_document({**base, "mcp": refused}, "s")
    # The manifest text in the pack is plain JSON, as every contract file.
    json.loads((PACKS / "bio-pilot" / "mcp" / "biomcp.json").read_text(encoding="utf-8"))
