# `utux.yaml`: project configuration

Every project has one `utux.yaml` in its root directory. The schema is
`utux.schemas.project_config.ProjectConfig`. The fields come from the
specification, sections 5, 7, 9 and 10.

## Smallest valid file

```yaml
schema_version: 1
data_policy: local_only
budget:
  total_usd: 20
```

These three values are required. Everything else has a default.

## Fields

| Field | Type | Default | Meaning |
| --- | --- | --- | --- |
| `schema_version` | integer | none; required | Version of this schema. Currently `1` |
| `data_policy` | `external_allowed` or `local_only` | none; required | What may be sent to external services. There is no default on purpose. See [The data policy](data-policy.md) |
| `budget.total_usd` | number above 0 | none; required | Total budget of the project in US dollars |
| `budget.allow_unknown_cost` | boolean | `false` | Whether calls to an external provider may continue after one of its calls reported no cost. See [Cost and budget](cost.md) |
| `budget.per_stage_usd` | mapping of stage to number above 0 | empty | Budget per stage. Stages: `ideation`, `literature`, `methodology`, `implementation`, `experiment`, `writing`. No stage budget may exceed `budget.total_usd`; their sum may |
| `profile` | name | `default` | The named combination of implementations |
| `local_server.base_url` | `http` or `https` URL with a host, without a user name or password | `http://localhost:11434/v1` | The OpenAI-compatible server of the `local` profile. Whether it is external is derived from the host, so a server on another machine counts as external. Codes `invalid_url` and `credentials_in_url`; the value is not repeated in an error |
| `domain_pack` | name | `generic` | The domain pack |
| `oversight.mode` | `guided` or `auto` | `guided` | Which approval gates are on |
| `oversight.gates.idea` | boolean | follows the mode | Switch for the idea gate |
| `oversight.gates.method` | boolean | follows the mode | Switch for the method gate |
| `oversight.gates.experiment_plan` | boolean | follows the mode | Switch for the experiment-plan gate |
| `oversight.gates.final_manuscript` | `true` | always on | May be stated as `true`. `false` is an error |
| `verification.enabled` | boolean | `true` | The verification toggle |
| `verification.allow_disabled_in_auto` | boolean | `false` | Whether `utux run` may start in auto mode with verification off. Without it, such a run is refused and `utux validate` warns (`verification_disabled_in_auto`). See [Verification off](run.md#verification-off) |
| `verification.audit_share` | number from 0 to 1 | 0.05 | The share of `verified` claims drawn for human review, to measure the false-verified rate in use (RFC-001 sections 4 and 8). The draw is fixed by each claim's hash and check id. See [S6](support-decision.md) |
| `ai_disclosure.draft` | boolean | `true` | Whether an AI-use disclosure statement is drafted |
| `resources.cpus` | number above 0 | not set | CPU limit per run |
| `resources.memory_mb` | integer above 0 | not set | Memory limit per run |
| `resources.gpus` | integer, 0 or more | not set | GPU limit per run |
| `resources.wall_clock_seconds` | integer above 0 | not set | Time limit per run |
| `resources.disk_mb` | integer above 0 | not set | Disk limit per run |
| `resources.max_processes` | integer above 0 | not set | Process-count limit per run |
| `resources.output_mb` | integer above 0 | not set | Size limit of a run's output directory, in MiB; the executor's default is 1024. See [The sandbox](sandbox.md) |
| `models.tiers` | mapping of `light`, `standard`, `strong` to a model id | empty | Model for each tier. What is not set comes from the profile |
| `models.roles` | mapping of role name to tier | empty | Tier for each agent role. What is not set comes from the profile, then from the role's default tier. A role that does not exist is refused (`unknown_role`). See [The roles](#the-roles) |
| `models.families` | mapping of model id to a family name | empty | The family of a model, for S5's independence from S3 (ADR-0021). A declared family wins over the id's vendor prefix; declare fine-tunes and distills as their base model's family. What is not set comes from the profile. See [S5](independent-assessment.md) |
| `models.output_limits` | mapping of model id to an integer above 0 | empty | The output limit of every request to that model; a model listed by neither this file nor the profile gets 4,096 tokens. A reasoning model's reasoning counts towards it. See [The output limit](eval-verify.md#the-output-limit) |
| `workflow.retry_cap` | integer, 0 or more | `2` | How many times a run may be routed back to one stage before it pauses and asks; the same cap for every loop. See [How a run works](run.md) |
| `literature.contact_email` | an email address, or null | null | The address some literature APIs ask for. utux never requires it, and sends it only to a service whose current documentation says it helps; OpenAlex and arXiv get it never. An API key is never read from `utux.yaml`. See [The data policy](data-policy.md) |
| `mcp.binaries` | mapping of server name to an absolute path | empty | The executable of a server of the domain pack, for one installed outside `PATH`. The only MCP setting of a project: servers are defined only in domain packs. See [MCP servers](mcp.md) |

Names (`profile`, `domain_pack`, role names) are lower-case letters, digits,
`-` and `_`, starting with a letter.

A change of any setting is recorded as a `setting_changed` event by the
next command that writes to the project ([Creating a project](project.md)).

In `guided` mode every gate is on. In `auto` mode only the final-manuscript
gate is on. A per-gate switch overrides the mode for that gate.

## The roles

The roles are a registry in code (`utux.schemas.roles`, M3-03). Each starts
at its default tier unless `models.roles` moves it:

| Role | Default tier | Escalates |
| --- | --- | --- |
| `ideator` | `standard` | yes |
| `idea_critic` | `strong` | yes |
| `query_writer` | `standard` | yes |
| `literature_reviewer` | `standard` | yes |
| `methodologist` | `strong` | yes |
| `implementer` | `standard` | yes |
| `analyst` | `standard` | yes |
| `verifier_s1`, `verifier_s2` | `light` | no |
| `verifier_s3`, `verifier_s4` | `standard` | no |
| `verifier_s5` | `strong` | no |

A rejected answer of a role that escalates is asked again one tier up; the
verifier roles keep their re-ask at the same tier (ADR-0025,
[Escalation](run.md#escalation)). Later roles, such as the writer and the
reviewer, join the registry in the tasks that add them.

## The models of each profile

Each of `models.tiers`, `models.roles`, `models.families` and
`models.output_limits` is merged with the profile's on its own: what
`utux.yaml` sets wins, key by key, and the rest comes from the profile. The
`local` profile supplies no models; name your local models in `utux.yaml`.

The `default` profile (M3-02, chosen by the maintainer on 2026-12-28):

| Tier | Model | Family | Output limit | Takes `temperature` |
| --- | --- | --- | --- | --- |
| `light` | `openai/gpt-4o-mini` | openai | 4,096 | yes |
| `standard` | `openai/gpt-6.2-sol` | openai | 25,000 | no |
| `strong` | `anthropic/claude-sonnet-5.6` | anthropic | 25,000 | no |

- **Cost:** with the verifier's default tiers (S2 light, S3 and S4
  standard, S5 strong), the support check cost $0.0098 to $0.0102 per claim
  on gold v0's dev split.
- **Evidence:** the model-sensitivity study, arm C
  ([`eval/models-v0.md`](eval/models-v0.md)). It measured the verification
  roles only, on dev; the other roles have no measurement yet (M4).
- **Output limits:** 25,000 follows OpenAI's advice for reasoning models
  ("reserving at least 25,000 tokens for reasoning and outputs"). Anthropic
  gives no figure, so 25,000 for Sonnet 5.6 is our choice.
- **Temperature:** utux sends `temperature` 0 on every verification step.
  A model that does not take it runs at its own default
  ([The model provider](model-provider.md)), so its runs are not
  deterministic.

### A cheaper choice

Arm B of the study keeps the `light` and `standard` models and puts
`anthropic/claude-haiku-5.5` on `strong`. It cost $0.0055 to $0.0063 per
claim on dev, against $0.0098 to $0.0102. Its verification scores were
close to the default's: coverage 4 of 30 in each run for both, and
contradictions found 17 to 19 of 39 against 18 to 21. Set it in `utux.yaml`:

```yaml
models:
  tiers:
    strong: anthropic/claude-haiku-5.5
  families:
    anthropic/claude-haiku-5.5: anthropic
  output_limits:
    anthropic/claude-haiku-5.5: 4096
```

Haiku 5.5 takes no `temperature` either. The strong tier also serves
planning, methodology and review from M3, where the study measured nothing.

## A complete file

Every field set, including the two added in M1, `local_server.base_url` and
`budget.allow_unknown_cost`:

```yaml
schema_version: 1
profile: local
domain_pack: bio-pilot
data_policy: external_allowed
local_server:
  base_url: http://127.0.0.1:8080/v1
budget:
  total_usd: 50
  allow_unknown_cost: true
  per_stage_usd:
    ideation: 2
    literature: 5
    methodology: 5
    implementation: 10
    experiment: 20
    writing: 8
oversight:
  mode: auto
  gates:
    idea: true
    method: false
    experiment_plan: true
    final_manuscript: true
verification:
  enabled: false
ai_disclosure:
  draft: false
resources:
  cpus: 4
  memory_mb: 8192
  gpus: 0
  wall_clock_seconds: 3600
  disk_mb: 20480
  max_processes: 256
  output_mb: 2048
models:
  tiers:
    light: example/light-model
    standard: example/standard-model
    strong: example/strong-model
  roles:
    methodologist: strong
    analyst: light
    verifier_s4: strong
  output_limits:
    example/strong-model: 25000
workflow:
  retry_cap: 3
literature:
  contact_email: person@example.org
```

## Errors

An invalid file is rejected with one line per problem, in the form
`file: field: reason`. All problems are listed, not only the first.

```text
utux.yaml: colour: unknown key
utux.yaml: data_policy: required field is missing
utux.yaml: oversight.gates.final_manuscript: the final-manuscript gate is always on and cannot be switched off
```

- Unknown keys are errors, at every level (`unknown_key`).
- A key that appears twice in one mapping is an error (`duplicate_key`).
- A stage budget above `budget.total_usd` is reported on that stage
  (`stage_budget_exceeds_total`).
- `oversight.gates.final_manuscript: false` is an error (`final_gate_off`).
- A file with a newer `schema_version` than this version of utux supports is
  refused, and nothing else in it is judged.
