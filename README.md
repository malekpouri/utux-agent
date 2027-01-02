<p align="center">
  <img src="docs/assets/logo.svg" width="96" height="96" alt="The utux mark: two square brackets with a check mark between them">
</p>

<h1 align="center">utux Agent</h1>

<p align="center"><strong>Research you can trace.</strong></p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/licence-Apache--2.0-blue.svg" alt="Licence: Apache-2.0"></a>
  <a href="https://github.com/malekpouri/utux-agent/actions/workflows/ci.yml"><img src="https://github.com/malekpouri/utux-agent/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
</p>

<p align="center"><a href="README.fa.md">فارسی</a></p>

utux Agent is an open-source framework that takes a computational research
project from idea to reviewed manuscript. Its defining property is
traceability: every claim in an output must point to checked evidence in a
cited source or to a computed result, and every step, model call and human
approval is recorded. A model may propose; only fixed, tested rules decide
whether a claim is supported.

## Status

utux is in development, and no release exists yet. There are no accuracy
figures: they come from the pilot evaluation on the gold set, which is in
progress.

**Works today:**
- **Projects:** `utux init` creates one, `utux validate` checks every file
  contract, and an append-only event log records every action. A project
  holds a lock, and hand edits of `utux.yaml` are recorded.
- **Runs:** ideation, the literature review, methodology, implementation and
  experiment run with approval gates (`utux run`, `utux approve`,
  `utux status`). Every model call is
  logged, counted against a budget, and refused under the data policy
  `local_only`.
- **Sandboxed code runs:** model-written code runs only in a hardened Docker
  sandbox, and its numbers become result records with a run manifest.
- **Literature sources:** OpenAlex, arXiv and Crossref, and PubMed through
  BioMCP, an MCP server that runs only after `utux mcp approve`. A citation
  existence check is included.
- **Claim support verification:** the six steps S1 to S6 of RFC-001 exist
  as tested modules, each model step with a live test.
- **The gold set:** tooling for the evaluation set, and gold set v0, frozen
  as a pilot set.
- **`utux verify`:** checking a Markdown document against its BibTeX file,
  end to end ([Checking a document](#checking-a-document)).

**In progress:**
- The pilot evaluation of the verification on the gold set's `dev` split.
- The writer and the reviewer, for the full pipeline from question to
  manuscript.

## Claim support verification

Each claim is checked against the sources it cites in six steps (RFC-001).
A quote counts only if code finds it word for word in the stored source.

<p align="center"><img src="docs/assets/verification.svg" alt="The six steps: S1 claims, S2 evidence, S3 agreement, S4 scope, S5 second opinion, S6 decision"></p>

## A project's stages

The specification defines six stages. Today, stages 1 to 5 run, and
the project's claims are then checked and the manuscript is written from them
(`paper/manuscript.md`); the PDF and the review are planned.

<p align="center"><img src="docs/assets/research-flow.svg" alt="Six stages from ideation to writing and review, with approval gates and route-backs"></p>

## Quick start

You need Python 3.12 or newer, [uv](https://docs.astral.sh/uv/), git 2.28
or newer, and Linux. These commands make no model call and need no key:

```bash
git clone https://github.com/malekpouri/utux-agent.git
cd utux-agent
uv sync
uv run utux --help
uv run utux init my-project --budget-usd 20 --data-policy local_only
uv run utux validate my-project
uv run utux status my-project
uv run utux cost my-project
uv run utux schema export my-schemas
```

`init` creates a project directory with `utux.yaml`, the event log and a git
repository. `validate` checks its files, `status` and `cost` show its state
and budget, and `schema export` writes a JSON Schema for every file
contract. Under `local_only`, no call goes to an external service.

A first run with a real model, including the toy task through its approval
gates, is in [A first run, with a real model](docs/toy-run.md). A project with
a question starts at ideation, and one with a hypothesis at the literature
review, which sends search queries written from your files to OpenAlex and
arXiv. `utux run` says so, with an estimate, before it starts, and
`utux run my-project --from methodology` skips both stages.

## Checking a document

`utux verify --document` checks each claim of a Markdown document against
the sources its BibTeX file cites. Unlike the quick start, it calls models
and literature services: it needs `OPENROUTER_API_KEY` in the environment
and network access to Crossref and OpenAlex. Expect a cost of a few US
cents.

The example below is one sentence written for this README. It cites
"Array programming with NumPy" (Harris et al., *Nature* 585, 2020), which
is published under CC BY 4.0. Create a project:

```bash
uv run utux init my-check --budget-usd 2 --data-policy external_allowed
```

One edit of `my-check/utux.yaml` follows. A new project has no past model
calls to price an estimate from, so allow unknown prices: replace

```yaml
  allow_unknown_cost: false
```

with

```yaml
  allow_unknown_cost: true
```

The models come from the `default` profile: `openai/gpt-4o-mini` for the
light tier, `openai/gpt-6.2-sol` for the standard tier and
`anthropic/claude-sonnet-5.6` for the strong tier, so S5 is of a different
family than S3 ([model families](docs/independent-assessment.md)). Set
`models` in `utux.yaml` to use others; see
[the models of each profile](docs/utux-yaml.md#the-models-of-each-profile).

Save the document as `example.md`:

```markdown
NumPy is the primary array programming library for the Python language [@harris2020].
```

and its bibliography as `example.bib`:

```bibtex
@article{harris2020,
  author = {Harris, Charles R. and Millman, K. Jarrod and van der Walt, St{\'e}fan J.},
  title = {Array programming with {NumPy}},
  journal = {Nature},
  volume = {585},
  pages = {357--362},
  year = {2020},
  doi = {10.1038/s41586-020-2649-2}
}
```

Then check it and see the result:

```bash
uv run utux verify --document example.md --bib example.bib my-check
uv run utux status my-check
```

`verify` prints the estimate before the first model call, then writes
`my-check/verification.md` and the claim ledger `my-check/claims.jsonl`.
`verified` means that the cited source, as stored, supports the sentence.
It does not mean the sentence is true; see
[what verification establishes](docs/verification.md).

## Documentation

- **Design documents:** the [specification](docs/spec.md),
  [RFC-001: claim support verification](docs/rfc/RFC-001.md),
  [RFC-002: the gold standard and the evaluation](docs/rfc/RFC-002.md), and
  the [architecture decisions](docs/adr/).
- **The evaluation protocol:** [docs/eval/protocol.md](docs/eval/protocol.md).
- **What verification establishes, and what it does not:**
  [docs/verification.md](docs/verification.md).
- **Guides and references:** the [docs](docs/) directory, for example
  [running a project](docs/cli-runs.md), [the `utux.yaml`
  reference](docs/utux-yaml.md) and [the claim ledger](docs/claim-ledger.md).
- [Contributing](CONTRIBUTING.md) and [Security](SECURITY.md).

## Development

```bash
uv sync                      # install dependencies from uv.lock
uv run pytest                # unit and integration tests (no network)
uv run pytest -m docker      # sandbox tests (need Docker and a local image)
uv run ruff check .          # lint
uv run ruff format --check . # format check
uv run mypy src              # type check (strict)
```

## Consulting

For consulting on utux and traceable research workflows: admin@utux.ir,
https://utux.ir.

## Licence

Apache-2.0. See [LICENSE](LICENSE).
