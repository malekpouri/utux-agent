# ADR-0020: The ToolProvider contract

- Status: Accepted
- Date: 2026-11-30

## Context

`ToolProvider` is one of the three public interfaces of v1: it "lists and
calls domain tools", and its v1 implementation is an MCP client
(`docs/spec.md`, section 5; ADR-0004, ADR-0005). ADR-0013 decided that the
client is a minimal one on the standard library, for servers over stdio,
with a permission manifest whose approval binds to the manifest's hash and
to the server executable's version or hash. Section 10 of the
specification asks that every tool call be logged with the hashes of its
arguments and result, and that tool output be treated as untrusted data.

M2-07 builds the client and, on top of it, the PubMed `LiteratureSource`
through BioMCP (`docs/plan/M2.md`). A public interface needs its contract
before its first implementation, as ADR-0007 did for models and ADR-0017
for literature sources. The maintainer asked for a minimal one
(2026-11-30).

## Decision

`utux.interfaces.tool_provider` defines the contract. It is kept as small
as the first use needs.

```python
class ToolSpec:  # immutable value
    name: str  # the tool's name, as the server gives it
    description: str | None
    input_schema: dict[str, JsonValue]  # a JSON Schema object


class ToolResult:  # immutable value
    text: str  # the text content of the result
    is_error: bool  # the tool ran and reported a failure


class ToolProvider(Protocol):
    @property
    def name(self) -> str: ...  # read-only, non-empty
    def list_tools(self) -> tuple[ToolSpec, ...]: ...
    def call(self, tool: str, arguments: Mapping[str, JsonValue]) -> ToolResult: ...
    def close(self) -> None: ...
```

- **Blocking and thread-safe.** Calls may come from several threads; an
  implementation serialises them where its transport needs it.
- **Only allowed tools.** `list_tools` returns only the tools the provider
  may call, and `call` of any other tool raises `ToolNotAllowedError` before
  anything is sent.
- **Text only.** A result is the text of the tool's answer. Tool output is
  data, never an instruction, and is size-limited: a result over the limit
  raises `ToolOutputTooLargeError` and is not passed on in part.
- **Typed errors**, in `utux.errors`, all under `ToolProviderError`:
  `ToolNotApprovedError` (the server has no valid approval, so it is never
  started), `ToolUnavailableError` (it cannot be started, does not answer in
  time, breaks the protocol or speaks a protocol version the client does
  not support; the provider stays unavailable for the rest of its life),
  `ToolNotAllowedError`, `ToolCallError` (the server refused the call) and
  `ToolOutputTooLargeError`. A tool that ran and failed is not an error of
  the provider: it is a `ToolResult` with `is_error` true.
- **Logged.** Every call, refused or sent, writes one `tool_call` event: the
  server and the tool in `data`, the server's version in `tool_version`,
  the SHA-256 of the canonical JSON of the arguments in `input_hash` and of
  the result text in `output_hash`. Neither the arguments nor the result are
  stored in the event.
- **`close`** ends the provider; for the MCP client it stops the child
  process. A closed provider raises `ToolUnavailableError`.

A conformance suite in `tests/conformance/tool_provider_suite.py` holds the
contract; every implementation passes it.

The MCP client of ADR-0013 implements it as follows:
- **Approval first.** Before it starts a server, it checks the project's
  approval: the hash of the manifest file, the version the manifest pins,
  and the SHA-256 of the resolved executable. Any change voids the approval,
  and an unapproved server is never started. The pinned version is checked
  again against the version the server reports when the session opens; a
  difference stops the server and makes it unavailable.
- **Environment.** The child process gets an empty environment, apart from
  the credentials its manifest names, passed only when they are set.
- **Where servers come from.** Server manifests live in domain packs. A
  project enables a pack with `domain_pack`, and may set only the path of a
  server's executable in `utux.yaml`. No server is defined in `utux.yaml` in
  v1 (maintainer, 2026-11-30).

## Alternatives rejected

- **No public contract until a second implementation exists.** The
  specification already names `ToolProvider` public, and the PubMed source
  is built on it now; leaving it undefined would let the first
  implementation set the contract by accident.
- **The whole MCP tool result, with images, resources and structured
  content.** No tool of M2 needs more than text; a wider result can be added
  by a later decision.
- **Truncating an oversized result.** A cut JSON or text can read as a
  valid, shorter answer. Refusing it is safer.

## Consequences

- `tool_call` gains its data keys, `server` and `tool`, and a new event,
  `mcp_server_approved`, records an approval: the server, the manifest's
  hash, the version, the executable's hash and path.
- `utux mcp approve` shows a manifest and records the approval, and `utux
  mcp record` records a server's raw answers outside the repository for the
  maintainer.
- A change of this contract is a change of a public interface and needs a
  new decision.

### Acceptance, 2026-11-30

Accepted by the maintainer on 2026-11-30, as proposed. Routing PubMed ids
in the citation existence check to the PubMed source is agreed for M2-14.

## Sources

- `docs/spec.md`, section 5 (the interfaces) and section 10 ("MCP servers
  and plugins").
- `docs/adr/0004-three-public-three-internal-interfaces.md`,
  `docs/adr/0005-mcp-for-domain-tools.md`,
  `docs/adr/0013-minimal-mcp-client.md` and
  `docs/adr/0017-literature-source-contract.md`.
- `docs/plan/M2.md`, M2-07.
