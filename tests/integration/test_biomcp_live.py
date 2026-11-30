"""M2-07: a live smoke test of the PubMed source through BioMCP, run by the maintainer.

It needs BioMCP 0.9.3 installed and approved in a project with the
`bio-pilot` pack, named by `UTUX_MCP_LIVE_PROJECT`; the test never approves
a server itself. It makes network calls through BioMCP (NCBI, PubTator3,
Europe PMC). Run it with `uv run pytest -m live tests/integration/test_biomcp_live.py`.
"""

import os
from pathlib import Path

import pytest

from utux.sources.pubmed import PubMedSource
from utux.tools.servers import open_server

pytestmark = pytest.mark.live


def _project() -> Path:
    value = os.environ.get("UTUX_MCP_LIVE_PROJECT", "").strip()
    if not value:
        pytest.fail(
            "set UTUX_MCP_LIVE_PROJECT to a project with domain_pack bio-pilot in which "
            "utux mcp approve has approved biomcp"
        )
    return Path(value)


def test_pubmed_through_biomcp_searches_and_fetches() -> None:
    with open_server(_project(), "biomcp") as tools:
        names = {tool.name for tool in tools.list_tools()}
        assert {"search", "get"} <= names
        source = PubMedSource(tools)
        works = source.search("BRAF V600E melanoma vemurafenib", 3)
        assert 1 <= len(works) <= 3
        assert all(work.identifier.startswith("pmid:") for work in works)
        fetched = source.fetch(works[0].identifier)
        assert fetched.metadata.identifier == works[0].identifier
        assert fetched.text
