# bio-pilot

The domain pack of the biomedical pilot (`docs/spec.md`, sections 5 and 12).

- `mcp/biomcp.json`: the permission manifest of BioMCP 0.9.3, the PubMed
  source's MCP server (M2-07). A project enables it with
  `domain_pack: bio-pilot`, approves it with `utux mcp approve`, and may set
  its executable's path under `mcp.binaries.biomcp` in `utux.yaml`. See
  `docs/mcp.md`.

The pack has no prompts or image yet, so `utux run` refuses a project on
it until the pilot adds them.
