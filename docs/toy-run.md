# A first run, with a real model

This walkthrough creates a project, sends one logged prompt to a model, and
runs the toy task from its question through stages 1 to 5: ideation, the
literature review, methodology, implementation and experiment, with three
approval gates. The model calls are real, paid calls to OpenRouter
and need the `OPENROUTER_API_KEY` environment variable. The literature review
sends search queries, written from your files, to OpenAlex and arXiv, and asks
Crossref about the works found. Building the image needs Docker and the
network. For a first look without keys or network, see
the quick start in the [README](../README.md).

The commands below are run by an integration test
(`tests/integration/test_readme_quick_start.py`) with scripted models, so
this page and the tool cannot drift apart.

## Requirements

- Python 3.12 or newer, [uv](https://docs.astral.sh/uv/) and git 2.28 or
  newer.
- Linux. utux is tested on Linux. macOS should work but is not tested in CI.
  Windows is not supported: the project lock relies on POSIX process checks.

## Quick start

You need the requirements above.

```bash
git clone https://github.com/malekpouri/utux-agent.git
cd utux-agent
uv sync
```

Create a project and check it:

```bash
uv run utux init my-project --budget-usd 20 --data-policy external_allowed
uv run utux validate my-project
```

`--budget-usd` and `--data-policy` are required and have no default. See
[Creating a project](project.md). Under `--data-policy local_only`,
every call to an external provider such as OpenRouter is refused.

`utux model ping` uses the tier it is given, and the roles of a run use
`standard` unless `models.roles` says otherwise. With the `default` profile
every tier already has a model ([the models of each
profile](utux-yaml.md#the-models-of-each-profile)): `standard` is
`openai/gpt-6.2-sol`, a reasoning model. To keep this first run cheap, set
`openai/gpt-4o-mini`, which costs far less, for the tiers `light` and
`standard`. The idea critic and the methodologist use `strong`, which keeps its
default, `anthropic/claude-sonnet-5.6`. Stages 1 and 2 have been tried with the
default models only; an answer that fails its checks is asked for again one
tier up. To run with the default models, leave the file as it is. `utux init` writes a `models` section with an empty tier
mapping; edit that section in `my-project/utux.yaml`. Replace this line:

```yaml
  tiers: {}
```

with:

```yaml
  tiers:
    light: openai/gpt-4o-mini
    standard: openai/gpt-4o-mini
```

Do not append a second `models:` key at the end of the file; a key that
appears twice is rejected as a duplicate. Then send a short prompt to the
model of the `light` tier:

```bash
uv run utux model ping my-project --tier light
```

With the `default` profile this is a real, paid call to OpenRouter and needs
the `OPENROUTER_API_KEY` environment variable. See
[Logged model calls and `utux model ping`](model-calls.md).

### Run the toy task

The toy task compares two classifiers on a dataset that ships with
scikit-learn, so its code needs no network inside the sandbox. Describe it in
the project's `inputs/` directory.

Write `my-project/inputs/question.md`:

```markdown
# Question

On the breast cancer dataset that ships with scikit-learn, does logistic
regression classify tumours more accurately than a decision tree, measured
by accuracy under 5-fold cross-validation?
```

Write `my-project/inputs/data.md`:

```markdown
# Data

The Wisconsin breast cancer dataset, loaded in the code with
`sklearn.datasets.load_breast_cancer()`: 569 samples, 30 numeric features,
and a binary label (malignant or benign). It is bundled with scikit-learn;
nothing is downloaded.
```

Build the image of the generic pack once. This needs Docker and the network.
Building writes your local image id into `packs/generic/image/digest.txt`.
That is expected: the id depends on the machine and the Docker setup, so it
differs from the committed one, and a run uses only the image whose id is
recorded there. Do not commit that change. Then run the five stages:

```bash
uv run utux image build
uv run utux run my-project                     # exit status 3: paused at the idea gate, a-000001
uv run utux status my-project
uv run utux approve my-project a-000001 approve
uv run utux run my-project                     # exit status 3: paused at the method gate, a-000002
uv run utux approve my-project a-000002 approve
uv run utux run my-project                     # exit status 3: paused at the experiment-plan gate, a-000003
uv run utux approve my-project a-000003 approve
uv run utux run my-project                     # exit status 0: finished
uv run utux validate my-project
```

`utux run` exits with 0 when the run completed, 1 on an error and 3 when it
paused for an approval; the message names the request and the command that
answers it. Read `my-project/idea.md` before you approve `a-000001`,
`my-project/method.md` before `a-000002`, and `my-project/code/main.py`, with
the execution `utux status` shows, before `a-000003`. To change a file instead, edit it and answer with
`edit`; to ask for another version, answer `reject --feedback "..."`. The
model calls of the run are real, paid calls. The results are in
`my-project/results.md` and `my-project/results.jsonl`. See
[Running a project from the command line](cli-runs.md) and
[How a run works](run.md).

**The first command says what it is going to do**, before any call: that
`question.md` starts the run at ideation, where the search queries go, and the
estimate of stages 1 and 2. In a new project no model has a past cost, so the
price is "unknown". To run without these two stages, start with
`uv run utux run my-project --from methodology`; no idea is then compared and
novelty is not tested.

**The literature review can pause the run too**, before the method gate. An
idea close to a work found on the same data goes back to ideation, and the idea
gate asks about the new one. On other data, or when the abstract does not state
the data, the run asks you with the works and their quotes
([Stage 2](literature-review.md#what-is-done-with-it)). The approval ids then
go on from there, so always use the id that `utux run` printed. A question as
well studied as this one may well be found close to published work.

See what the project has spent, as text or as JSON:

```bash
uv run utux cost my-project
uv run utux cost my-project --json
```

See [Cost and budget](cost.md).
