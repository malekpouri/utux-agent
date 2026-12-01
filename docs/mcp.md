# MCP servers

utux reaches domain tools through MCP servers (ADR-0005), with its own
minimal client over stdio (ADR-0013) behind the public `ToolProvider`
interface (ADR-0020). In M2 the one server is BioMCP, the PubMed source of
the `bio-pilot` pack (M2-07).

## Where servers come from

A server is defined only in a domain pack, by its permission manifest,
`packs/<pack>/mcp/<server>.json`. A project enables a pack with
`domain_pack` in `utux.yaml`. The only MCP setting of a project is the
path of a server's executable, for one installed outside `PATH`:

```yaml
domain_pack: bio-pilot
mcp:
  binaries:
    biomcp: /home/me/.local/bin/biomcp
```

No server can be defined in `utux.yaml` in v1.

## The manifest

| Field | Meaning | Enforced |
| --- | --- | --- |
| `name` | The server's name, also the file's name | |
| `command`, `args` | How it is started; `command` is found on `PATH` unless it is absolute | |
| `version` | The pinned version; the server must report it when the session opens | yes |
| `tools` | The tools utux may call; no other tool is listed or called | yes |
| `credentials` | Environment variables passed to the server, when set; no other variable reaches it | yes |
| `paths` | Paths it may read or write | shown, not enforced |
| `hosts` | Hosts it may reach | shown, not enforced |
| `notes` | What the person approving should know | |

The server runs as a child process, which is not a sandbox: utux cannot
restrict its paths or hosts, so these are shown for approval only
(ADR-0013).

## Approval

```bash
uv run utux mcp approve <project> <server> --by <your id>
```

This command shows the manifest, the executable's path and SHA-256 and the
manifest's hash, and asks. Only a yes records an `mcp_server_approved`
event. The approval binds three things:
- the manifest file's hash;
- the version it pins;
- the executable's hash.

Any change of the three voids it, and a server without a valid approval is
never started: a call raises `ToolNotApprovedError`, with a refused
`tool_call` event. Nothing in a run asks for approval; it is given only
with this command.

## Tool calls

Every call writes one `tool_call` event:
- the server and tool in `data`;
- the server's version in `tool_version`;
- the SHA-256 of the arguments as canonical JSON in `input_hash`;
- the SHA-256 of the result text in `output_hash`.

Neither the arguments nor the result are stored. A result is text only,
treated as data, and a result over 1,000,000 characters is refused whole.

## Data policy

The PubMed source's `search` is a literature search, refused under
`local_only` like any other ([The data policy](data-policy.md)). A fetch
or resolve sends the PMID through BioMCP to its upstream services.

## BioMCP for the maintainer

BioMCP 0.9.3 is a Rust binary from the PyPI package `biomcp-cli`
(MIT).

> **Note:** The package `biomcp` on PyPI is a different project.

utux never installs or runs it in tests. Install the pinned release,
checking its checksum:

```bash
mkdir -p ~/biomcp-0.9.3 && cd ~/biomcp-0.9.3
python3 -m pip download --no-deps --only-binary=:all: biomcp-cli==0.9.3 -d .
# The SHA-256 PyPI publishes for each file of the release:
curl -s https://pypi.org/pypi/biomcp-cli/0.9.3/json \
  | python3 -c 'import json, sys; [print(f["digests"]["sha256"], f["filename"]) for f in json.load(sys.stdin)["urls"]]'
sha256sum biomcp_cli-0.9.3-*.whl   # must equal the line of the same file name above
uv tool install ./biomcp_cli-0.9.3-*.whl
biomcp --version                    # 0.9.3
```

Approve it in a project of its own, and record a few answers outside the
repository:

```bash
uv run utux init ~/utux-data/biomcp-project --budget-usd 1 \
  --data-policy external_allowed --domain-pack bio-pilot
uv run utux mcp approve ~/utux-data/biomcp-project biomcp --by a01
uv run utux mcp record ~/utux-data/biomcp-project biomcp --out ~/utux-data/biomcp-recordings \
  --call 'search={"entity": "article", "keyword": ["BRAF V600E melanoma vemurafenib"], "source": "pubmed", "sort": "relevance", "limit": 3, "json": true}' \
  --call 'get={"entity": "article", "id": "22663011", "json": true}' \
  --call 'get={"entity": "article", "id": "9990000009", "json": true}'
```

`record` writes the following, and prints only the file names:
- `01-initialize.json`, the session's opening;
- `02-tools-list.json`, every tool with its input schema;
- one file per call, with the server's whole answer.

The second `get` asks for a PMID that does not exist, to record BioMCP's
error. The raw recordings stay outside the repository. The test fixtures
in `tests/fixtures/literature/pubmed_biomcp/` take only their field
structure, with synthetic text.

Then run the live test:

```bash
UTUX_MCP_LIVE_PROJECT=~/utux-data/biomcp-project \
  uv run pytest -m live tests/integration/test_biomcp_live.py
```

**What the recordings of 2026-11-30 settled.**
- **Search:** sent as `{"entity": "article", "keyword": [<query>],
  "source": "pubmed", "sort": "relevance", "limit": <n>, "json": true}`.
  BioMCP refuses `query` for articles. With `source: pubmed` it searches
  PubMed only, leaves out retracted articles and keeps Semantic Scholar off.
  The schema allows `limit` up to 25 and a keyword of up to 256 characters,
  so a search asks for at most 25 and a longer query is cut at a word.
  Rows carry `pmid`, `title`, `journal`, `date`, `source` and
  `is_retracted`, and no authors; a row marked retracted is left out.
- **Get:** the structure of its answer, with `abstract_text` for the
  abstract.
- **A missing PMID:** BioMCP answers with `isError` and "Error: article
  '<pmid>' not found."

A failure quotes the first 200 characters of BioMCP's error text, with the
manifest's key values scrubbed.

**BioMCP's own `biomcp` tool runs any of its commands.** No manifest allows
it, so it is never listed or called through utux, and `utux mcp record`
refuses it.
