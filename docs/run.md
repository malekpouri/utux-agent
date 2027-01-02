# How a run works

A run takes a project through stages 1 to 5 of the specification: ideation,
the literature review, methodology, implementation, and experiment and
analysis, then checks the project's claims (M3-10) and writes the manuscript
(M3-12), the first two steps of stage 6. The rest of stage 6, the review and the
final gate, joins it with M3-13 and M3-14. It is the graph in
`utux.core.workflow`, built on LangGraph, which no module outside `utux.core`
imports. `run_workflow(project, services)` starts a run and
`resume_workflow(project, services)` continues one; `utux run` does either
([Running a project from the command line](cli-runs.md)). Both hold the
project lock and record setting changes first ([Creating a project](project.md)).

In short, a run:

1. starts with a `run_started` event and a record of what it runs with and,
   if git can sign, commits each finished node;
2. runs `ideation`, `literature`, `methodology`, `implementation`,
   `experiment`, `analysis` and `ledger`, from the one the project's files ask for, each
   writing into a staging area and moving its files into place only when it
   completes, and checkpoints after each node;
3. stops at the idea gate, the method gate and the experiment-plan gate until
   a person answers, at a finding about the idea, and at a budget or retry
   limit;
4. checks the novelty after the literature review and the results after the
   analysis, and sends the run back to an earlier stage when a check fails,
   within the retry cap;
5. is resumed with `utux run`, from its checkpoint, after a pause, a stop
   or a crash, and the files win: what changed is run again.

Every step is an event in `events.jsonl` as it happens
([The event log](event-log.md)).

## Two kinds of run

| Kind | What it is | Its id |
| --- | --- | --- |
| Workflow run | One pass through the nodes, from `run_workflow` to the end, resumed as often as needed | The id of its `run_started` event, for example `e-000004`. It is in the `run_id` field of every event of the run, and it is the thread id of the run's checkpoints |
| Execution run | One step in a container, started by the `experiment` node | `r` and at least three digits, for example `r012`. It names `runs/<id>/`, the run manifest's `run_id` and the result records' `run_id` |

The two forms cannot be confused: an event id starts with `e-`, and a run
manifest refuses one.

## The nodes

| Node | Stage | Reads | Writes |
| --- | --- | --- | --- |
| `ideation` | `ideation` | `inputs/*.md` | `idea.md`, from the ideator's candidates and the idea critic's ranking ([Stage 1](#stage-1-ideation)) |
| `literature` | `literature` | `inputs/*.md`, and `idea.md` if it is the idea | `literature.md`, `references.bib`, the search file and the sources found ([Stage 2](literature-review.md)) |
| `methodology` | `methodology` | `inputs/*.md`, `idea.md` if it is the idea, and `literature.md` if there is one | `method.md`, from the methodologist's plan |
| `implementation` | `implementation` | `method.md` | `code/main.py`, from the implementer |
| `experiment` | `experiment` | `code/main.py` | `runs/<run>/`: the run in the sandbox, its manifest and its result records ([Result records from a run](results.md)), and a `code_execution` event |
| `analysis` | `experiment` | the run's manifest and records | `results.md`, from the analyst's text and the result records |
| `ledger` | `writing` | `results.md`, `literature.md`, the search file and the result records | `conclusions.md`, `limits.json`, `claims.jsonl` and `verification.md` ([The project's claims](#the-projects-claims)) |
| `manuscript` | `writing` | the claims, the limits, the result records, `method.md`, the run manifest and `references.bib` | `paper/manuscript.md`, and a section of `verification.md` ([The manuscript](#the-manuscript)) |

Each node writes its outputs with sidecars, between a `stage_start` and a
`stage_end` event that name it in `data.node`.

**A node that stops halfway leaves nothing in place** (specification,
section 7). A node writes its outputs and their sidecars into
`.utux/staging/<node>/`, which mirrors the project's paths and is not in git;
the experiment's container writes its outputs there too. Only when the node
has finished are the files moved into the project, sidecars last, before its
`stage_end` event. A node that runs again after a crash starts from an empty
staging area. If a crash comes after the files were moved, the node runs
again and finds that the current version of each output already has the
same content, inputs and maker; it is that version, and no second one is
made. The model calls are logged
with the run's id.

## The roles

Eight roles answer the model calls of the run, each with its prompt and
its tier: `models.roles` in `utux.yaml` if it names the role, else the
role's default: `strong` for the idea critic and the methodologist, `light`
for the query writer, and `standard` for the ideator, the literature reviewer,
the implementer, the analyst and the writer (M3-03, M3-07, M3-08, M3-12). See [Escalation](#escalation).

| Role | Node | Reads | Answers |
| --- | --- | --- | --- |
| ideator | `ideation` | the files `inputs/*.md`, the packages of the pack's image and the limits of a run | three to six candidate ideas |
| idea_critic | `ideation` | the same, and the candidates with their ids | an assessment of each candidate, and a ranking of all of them |
| idea_critic | `literature` | a person's hypothesis, their other files and the tools | whether the hypothesis can be tested here |
| query_writer | `literature` | the person's files and the idea | one to four search queries |
| literature_reviewer | `literature` | the idea, and works with their passages | what each work shares with the idea, with quotes; then statements and gaps, each with its passages |
| methodologist | `methodology` | the files `inputs/*.md`: the question and the data description | numbered steps, each with a title, a description, a success criterion and the metrics it produces |
| implementer | `implementation` | `method.md` | the code of the step, which writes `metrics.json` into the directory in the environment variable `UTUX_OUTPUT_DIR` |
| analyst | `analysis` | the question or hypothesis, the method, the code, and the run's result records: id, metric, dataset, split, model, value and unit | a text that refers to every number by its result id, `[R0001]`, and has no other digit |
| writer | `manuscript` | the claims that may be used, the limits and the figures, each with its id; no file of the project | an order of those ids in sections, and linking text |

**Prompts** are versioned files of the pack, `packs/generic/prompts/<role>@<n>.md`,
whose first line is `# Role: <role>`. A role that does more than one thing has
a prompt for each: `hypothesis_critic` of the idea critic, and
`literature_judge` and `literature_review` of the literature reviewer. The
highest version of each is used, and its name, such as `methodologist@1`, is the `prompt_version` of every model call.
The prompt is the call's system message; the inputs are its user message.

**Answers are JSON**, validated against the role's schema
(`utux.core.agents`). The prompts ask for a single JSON object and nothing
else, and show their example without a code fence. If the whole answer,
after trimming whitespace, is exactly one block fenced with ```` ```json ````
or ```` ``` ````, its content is read; anything else stays as it is and is
invalid if it is not JSON: text before or after the block, more than one
block, or a block of another language. An answer that is not valid is asked
for once more at the same tier, with the problems in the request and
`retry_reason` `invalid_structured_output` on the call's event. A second
invalid answer at that tier fails the stage with `AgentOutputError`, records
an `error` event with that reason, and writes nothing.

**Output limits.** Every call of a role asks for at most its model's limit,
`models.output_limits` in `utux.yaml`, else the profile's, else 4,096 tokens.
Without a limit OpenRouter holds credit for the model's largest answer and
may refuse the call (HTTP 402). An answer that the limit cut off is never
used, even if it is valid JSON. It is asked for once more at the same tier
with `retry_reason` `output_limit_reached`; a second failure fails the stage
as above, and the message names the setting that raises the limit. A cut-off
answer and an invalid one together are two failures, and the `error` event
has the reason of the last.

**Traces.** The raw text of every answer that is not valid is kept in
`.utux/traces/<event_id>.txt`, named by the answer's `model_call` event, and
the `error` event names the last one in `data.trace`; `utux status` shows it
beside the error. Traces stay on the machine: `.gitignore` keeps them out of
git (ADR-0009) and a stage commit never adds them. They are written under
every data policy; under `local_only` nothing changes, since such calls never
reach an external provider. Remove them when they are no longer needed.

- `method.md` is written by utux from the methodologist's steps, so its
  metric lines always have their exact form.
- `results.md` is written by utux from the analyst's text: each `[R0001]`
  becomes `<value> <unit> [R0001]` from that record
  ([How values are shown](#how-values-are-shown)). A dimensionless unit
  (`score`, `ratio`, `fraction`, `dimensionless`, `count`, `1`) is not shown.
  It has these sections: what was done, whose number of folds must be that of
  the records; the departures from the plan that the analyst reports, if any;
  the findings; the answer to the question, which code writes
  from the relations the analyst proposes; and the scope, which code writes
  from the records. The record in
  `results.jsonl` keeps the full value. The analyst writes no unit words:
  utux adds them. The text is checked
  before (no digit and no number word outside a reference, no unknown
  reference) and `results.md` after: a number without its result record is
  refused. The number words are zero to nineteen, the tens, hundred,
  thousand, million, billion, percent, per cent, half, twice, double and
  triple, as whole words in any case. Zero to ten are allowed, as in "the
  two models", unless the next word is percent, per cent, percentage, times,
  fold, point or points, or the word is joined to fold with a hyphen
  (five-fold); then they state an amount and are refused. A refusal names
  the word and the sentence it is in, and the analyst is asked again with
  it. The check catches digits and these words; it is not a proof that no number was written ("a dozen", a number
  in another language). Configuration numbers, such as the number of folds,
  belong in `method.md`, and the analyst's prompt says so.

### How values are shown

A tolerance says how far a rerun may differ. It gives the first number of
decimals (0.005 gives two, 0.0001 four, never more than four), and a
tolerance of 0 gives four significant digits. A whole number with tolerance 0
is shown without decimals, such as `5 folds`. When rounding makes related
numbers disagree, such as two means and their difference, all of them get one
more decimal, and never more, because further digits would claim a precision
that the tolerance denies (maintainer, 2027-01-01). If they still do not add
up, `results.md` and `conclusions.md` each say once: "Differences are computed
before rounding." For example, with tolerance 0.005: 0.974, 0.917 and a
difference of 0.056. Two values that differ beyond their tolerances are never
shown as equal, so they get the decimals that tell them apart.

## Stage 1: ideation

The ideator proposes three to six candidates, each with a hypothesis, an
approach, the data it needs and the packages it needs. The idea critic
assesses each, says whether it is feasible with the described data and the
pack's tools, and ranks them all. Fixed rules then decide
(`utux.core.ideation`):

- a critique that does not assess and rank each candidate exactly once is
  rejected (`candidates_mismatch`);
- a candidate that needs a package the pack's image does not have is not
  feasible, whatever the critic says. Whether the data is enough is the
  critic's judgement;
- the chosen idea is the best ranked feasible candidate;
- if none is feasible, the ideas are rejected (`no_feasible_idea`) and the
  ideator is asked again one tier up with the reasons. If none is feasible at
  `strong` either, the stage fails, writes nothing, and its message gives the
  reasons.

With the default tiers and models the two roles use models of different
families. When the ideator escalates to `strong`, it uses the critic's own
model, so the critique is then not independent. That is allowed, no family
check covers this pair (ADR-0024), and `idea.md` names the model whenever one
model gave both accepted answers.

`idea.md` holds the chosen idea with the reason, the other feasible
candidates by rank, and those that are not feasible with the reason. The
estimate before the stage is shown per role. Ideas a person rejects at the
gate are given to both roles again with the feedback.

## Escalation

A role's answer that a deterministic check rejects is asked again one tier
up (ADR-0025): `light` to `standard` to `strong`. Today the check is the
analyst's, with the codes `number_without_reference` and
`unknown_reference`. The escalated call's `model_call` event has
`escalated_from` set to the tier it left and `retry_reason` set to the
rejection's code. Each tier is tried at most once, and an answer that is not
valid gets its one re-ask at each tier. At `strong` the rejection stands:
the stage fails with `AgentOutputError` and an `error` event whose
`status_reason` is the rejection's code.

A route back from [the check after the analysis](#the-check-after-the-analysis-and-routing-back)
reruns its stage one tier up for each such route back in the run, up to
`strong`; the first call has `escalated_from` set and the finding, such as
`run_failed`, as its `retry_reason`. A person's rejection at a gate reruns
the stage at its own tier.

The roles of the verification steps S1 to S5 never escalate: they keep
RFC-001's re-ask at the same tier, so that S3 and S5 stay on different model
families (ADR-0021) and the measured protocol does not change.

**The estimate.** Before each stage that asks a model, utux logs a
`cost_estimate` event with `command` `run` and the stage: `calls` is one
answer at the start tier, or for the literature review the most it can need, and `upper_calls` asks twice at every tier from
the start to `strong`, the most the stage can ask with its re-asks and its
escalations. The prices are the mean cost of past calls of each model in the
project; a model with no past call of known cost has no price, and the
estimate is null rather than zero. `utux run` prints it, as "Estimate before
implementation (implementer): 1 model call, at most 4 with re-asks and
escalations, starting on …". The run does not stop on it.

## Where a run starts

The project's files decide the **entry stage** (specification, section 3;
`utux.core.entry`):

| Files | Entry stage |
| --- | --- |
| `inputs/question.md`, `inputs/data.md`, or both | `ideation` |
| `inputs/hypothesis.md`, alone or with the others | `literature` |
| A supplied `idea.md` | `literature` |
| A supplied `literature.md` | `methodology` |
| A supplied `method.md` | `implementation` |
| A supplied `code/main.py` | `experiment` |

A supplied file wins over the inputs, and with several the latest in stage
order decides, not the newest file. Other `inputs/*.md` files are context for
the methodologist and decide nothing. With none of these files a run is
refused.

The **first stage** is the one that runs first: the entry stage, unless an
explicit `--from` wins over it. When `--from` skips stage 1 or 2, `utux run`
names what is not done, for example that novelty is not tested. Before a run
that starts at one of them it says where the searches go and what the two
stages may cost ([utux run](cli-runs.md#utux-run)). `run_started` records
both, as `entry_stage` and `first_stage`.

**Supplied files.** A stage's file without a sidecar is recorded as version
1, made by `human:<id>`, from no known input. `utux run` lists each one with
the id before the run starts, and the files are committed before the first
stage. Then:

- a method or code a person supplied passes the same gates and the same
  checks after the analysis as a generated one; a run that starts at the
  experiment is refused if `method.md` names no metric;
- a file a stage of the run needs and that is missing, such as `method.md`
  beside a supplied `code/main.py`, is refused by name;
- a supplied file keeps deciding the entry stage of later runs until a stage
  writes that file. To run the stage instead, give `--from`;
- a file that has a sidecar is not a supplied file: a change to it is an
  edit, recorded as made by `human:unknown` (below), unless it is in doubt.

**A file in doubt.** A stage moves its files into place before their
sidecars, so a crash between the two leaves a file without one, or beside
the sidecar of an older version. A stage logs its `stage_start` before it
writes and its `stage_end` after both are in place and forced to disk. So a
file with no sidecar, or whose content is not that of its current version, is
in doubt while the last start of the stage that owns it, in any run, has no
end. A run that only stopped before that stage, at a gate or after `--to`,
leaves no doubt. A stage that failed before it wrote anything also has no
end, so a file changed since is in doubt too. The doubt ends when the stage
runs to its end, when a person confirms the file, or when a later run starts
after that stage, since it has then checked the file.

A file in doubt is not recorded as an edit by any command:

- `utux approve`, `review` and `accept` leave it alone and name it. An
  answer about the file itself, or accepting a version of it, is refused;
- `utux verify` refuses to check it, and a number whose evidence rests on it
  is `unverified` ([utux verify](verify.md#numbers-in-the-ledger));
- `utux status` and `utux validate` name it as a warning.

A run refuses to start from a file in doubt and names it. Then either

- confirm that it is yours, with `utux run DIR --supplied PATH`. The file is
  recorded as made by you, built from the older version if it has one, and a
  `file_supplied` event holds its path and
  hash, your id, and the stage and run that left the doubt; or
- remove it; or
- let the stage write it again, by finishing the last run with `utux run` or
  with `--from` at that stage. Both replace the file, after copying it.

**Content with no record, and a person's version, are never destroyed.** Before a stage replaces a
file that has no sidecar, or whose content is not that of its current
version, the old content is copied to `.utux/unrecorded/<run id>/<path>`,
which is not in git, and a `file_kept` event names the file, the copy and
the hash. The same is done for a person's current version, such as a
supplied file or an edit saved at a gate, that the project's current commit
does not hold, because commits are off or failed. For example, a `code/main.py` added while the run waits at the
method gate is copied before the implementation replaces it. No copy is made
when the new content starts with the old, as when records are added to
`results.jsonl`. When a run resumes, `utux run` first names each such file
that it is going to replace, and the command that uses the file instead.
utux never deletes the copies.

## Starting a run, and commits

A new run first takes the project lock and records every artifact whose
file changed since its current version as a new version, made by
`human:unknown`; what was built from the old version is marked `stale`
([Stale artifacts](artifact-metadata.md#stale-artifacts)). A run `--from` a
later stage is then refused if a file it needs is stale.

It then makes the test commit of ADR-0010 in a temporary repository with
the project's git configuration: standard input closed,
`GIT_TERMINAL_PROMPT=0`, and a 10-second timeout. Then it writes a
`run_started` event with `mode`, `commits`, `commit_check_reason`,
`entry_stage` and `first_stage`, and the hash of [the run
record](#the-run-record) with the commit of the utux code.

- If the check passes, each node ends with a commit `utux: <node> (<run id>)`.
- If it fails in `guided` mode, the run continues without commits, and the
  event says why (`commit_check_failed` or `commit_check_timeout`).
- If it fails in `auto` mode, the run does not start: the `run_started`
  event has status `refused`, and nothing else is written.

The id of the `run_started` event is the run's id, for example `e-000004`.

## The run record

When a run starts, `.utux/run-records/<run id>.json` records what it runs with
(`utux.schemas.run_record`):

| Field | Meaning |
| --- | --- |
| `code` | `utux_version`; `commit`, the git commit of the utux checkout; `tree_clean`, whether nothing differs from it; and `changed_files`: the tracked files that differ, and untracked ones under `src/` and `packs/`. `commit` and `tree_clean` are null when utux does not run from its own checkout |
| `profile`, `provider`, `image_digest` | the profile of `utux.yaml`, the model provider, and the image code runs in |
| `prompts` | the version of each prompt of the pack that is used |
| `roles` | for each role of the workflow, the tier it starts at and that tier's model, null when none is configured |
| `tiers`, `output_limits` | the model of each tier, and the output limit of each of these models |

The file is written before the `run_started` event, which names its hash
(`record_hash`) and the code (`code_commit`, `code_clean`), and it never
changes. `utux run` prints the code and any changed files. Building the pack's
image changes `packs/generic/image/digest.txt`, so after a build the tree is
not clean, and the record says so.

The record says what the run starts with. What each call used, after an
escalation for example, is in its `model_call` event. A run may be resumed by
other code than the one that started it, so each `run_resumed` event names its
`code_commit` and `code_clean` too.

`utux validate` checks the record against its schema and its hash. A record
that no event names, left by a crash between the two, is a warning. Runs from
before M3-09 have no record.

## Gates and pauses

Three gates of the specification fall in stages 1 to 5:

| Gate | Checked | Approves |
| --- | --- | --- |
| `idea` | before `literature` starts, and before `methodology` in a run without the review, if `idea.md` is the idea, supplied or generated | the current version of `idea.md` |
| `method` | before `implementation` starts | the current version of `method.md` |
| `experiment_plan` | before `experiment` runs anything | the current version of `code/main.py`, the code the experiment will run; M1 has no separate plan file |

A gate is on as `oversight.gate_enabled` says: every gate in `guided` mode,
and in `auto` mode only those switched on in `utux.yaml`.

**Pausing.** At a gate with no answer, the run writes an `artifact` request
`approvals/<id>.request.json`, records an `approval_requested` event, and
stops with `RunPausedError`, whose message names the request. The lock is
released; the checkpoint of the last finished node stays. Resuming before
an answer pauses again on the same request.

**Answers.** A person writes `approvals/<id>.response.json`, with
`utux approve` ([Running a project from the command line](cli-runs.md)). When the run resumes, the answers are taken first, each
recorded as an `approval_answered` event by the person:

- `approve`: the run continues from the gate.
- `reject`, with the person's feedback: the stage that made the file runs
  again with the feedback in its input (`methodology` for the method,
  `implementation` for the experiment plan), and the gate then asks again.
  This is a route back with the finding `rejected_at_gate`, counted against
  the retry cap of that stage like any other; beyond the cap the run pauses
  with a `retry_limit` request. The feedback is in the response and in the
  `approval_answered` event.
- `edit`: the person has changed the file and names the version they saved.
  It is taken only if the file's hash is the response's
  `edited_content_hash` (otherwise `ApprovalMismatchError`, and nothing is
  recorded). The version gets its sidecar, made by the person from the
  requested version, and every artifact built from the requested version,
  directly or not, is marked `stale`, with an `artifact_stale` event each.
  The run continues with the edited version.

**A finding about the idea.** When stage 2 finds a close match, or that a
hypothesis is not feasible or is wider than its data supports, `guided` mode asks the person with a request of
kind `idea_finding` ([Stage 2](literature-review.md#what-is-done-with-it)). A
version the person approves or saves there passes the idea gate too.

**Budget.** When a model call is refused because the budget is exhausted,
the run writes a `budget_exhausted` request with the stage and the
`refused_event_id` of the refused call, and pauses. `approve` lets the run
continue only if a `setting_changed` event for `budget.total_usd` or the
stage's budget was written after the request: raise the budget in
`utux.yaml`, and the next `utux run` records the change and then repeats the
refused call. Before that, the run stays paused. `reject` stops the run.

**What an experiment-plan approval covers.** The request records the
execution it approves in `execution`: the image digest, the command, the
read-only paths and the limits, the timeout included. Each limit is the one
that will apply: the value in `utux.yaml`, or else the executor's default
(for the Docker executor: 1 CPU, 2048 MB of memory, no GPU, 512 MB of
`/tmp`, 256 processes and 1024 MiB of output), so that an approval names
what will actually apply, and `utux status` shows those values. Before the
experiment runs, utux builds the same record again from `utux.yaml` and the pack's
image. If anything differs, for example a rebuilt image, a changed limit or
another pack, the approval does not cover it and the run asks again before
anything runs.

## The check after the analysis, and routing back

There is no reviewer agent yet (M3-13). A deterministic check runs after the
analysis instead, as the graph's `check` node; it is not a stage, so it writes no
stage events and makes no commit.

| Finding | When | Routed back to |
| --- | --- | --- |
| `run_failed` | the execution run's exit status is not zero, or a limit stopped it | `implementation` |
| `hardcoded_metric` | a metric's value is written into `code/main.py` as a number ([below](#a-metric-written-into-the-code)) | `implementation` |
| `metric_missing` | a metric that `method.md` names has no result record of the run | `methodology` |

Before that, a generated idea with a close match on the same data goes back
from the literature review to `ideation` with the finding
`close_match_same_data` ([Stage 2](literature-review.md#what-is-done-with-it)).
Every loop below has its own retry cap, and every call counts against the
budget.

The person is told of every route back: `utux run` prints it when it happens,
with the two stages, the finding in words, the evidence, the attempt and the
cap. `utux status` lists the route backs of the run, and the next approval
request repeats them in its `note`. Once the stage ran again and the check
passed, `utux status` ends the line with, for example, "Resolved: run r002
passed the check"; for a rejection it names the approval that followed. The evidence is also in the `route_back`
event. The stage that runs again gets the finding and the evidence, and the
implementer also the code of the previous attempt, with the instruction to make
the smallest change that corrects it.

### A departure from the plan

The analyst compares the code with `method.md` and lists where they differ
(`departures`, prompt `analyst@7`). No code checks the list. A departure is the
finding `method_departure` and goes back to `implementation`, like the others.
At the retry cap it does not pause the run: it stays listed in `results.md` and
`verification.md`, and a person decides at the final gate (M3-14).

Each route back repeats the implementation, the experiment and the analysis, so
a departure that cannot be corrected costs them up to `workflow.retry_cap` times.

### A metric written into the code

The check parses the code and never runs it. A number in the code is a finding
when one of these holds for a result record:

- it is given as a metric's value, as `"value": 0.97`, `value=0.97` or
  `row["value"] = 0.97`, and is the recorded value, whatever its digits;
- it has at least three significant digits, and the recorded value rounded to
  the number's own precision is that number: 0.9737 for 0.97366868. The zeros
  that end a whole number, as in 100 or 10.0, do not count as digits.

So seeds, fold numbers, small counts, grid values and confidence levels such as
0.95 are no finding. The evidence names the record, the number and its line.

Known limits:

- A short value that reaches the metric another way is missed: `acc = 0.97`
  and then `"value": acc`, or `entry("r2", 0.97)`. So is a value built from
  parts or read from a file. The reviewer (M3-13) and the negative control of
  the benchmark (M4) are the stronger checks.
- An ordinary number of three digits or more can still equal a metric, for
  example a check that the table has 569 rows beside a metric that counts them.

`method.md` names each metric on a line of exactly this form:

```text
- metric: <name>
```

The hyphen starts the line, there is one space on each side of `metric:`,
and the name is letters, digits, `_`, `.` and `-`, starting with a letter or
digit, with nothing after it. If `method.md` names no metric, or a line
looks like a metric line but is not of this form (`- Metric: r2`,
`-  metric: r2`, `- metric: r2 and auc`), the run stops before the
implementation with `MethodFormatError`, naming the line; correct
`method.md` and run again.

A route back is a `route_back` event with status `ok`, naming the stages,
the finding, the attempt and the cap; the stage runs again with the finding
as part of its input, and the stages after it run again too. Each loop, one
target stage, has the retry cap `workflow.retry_cap` of `utux.yaml`,
default 2. The route back after the
cap is a `route_back` event with status `refused` and `status_reason`
`retry_limit`, and the run pauses with a `retry_limit` request whose
`refused_event_id` names that event. `approve` allows one more route back
for that loop: the next `route_back` event shows the cap raised by one.
`reject` stops the run.

Attempts and caps are counted from the event log, not kept in the graph
state.

## The project's claims

The node `ledger` runs after the check has passed (stage `writing`,
`utux.core.project_claims`), before the manuscript, and
`utux run --from writing` starts with it on a project that has a
`results.md`. In order:

1. **The analyst's relations.** The analyst, with the prompt
   `analyst_relations`, proposes which result records to compare, to subtract
   or to count together. Code refuses a relation between records that do not
   fit, computes the others and writes each sentence from a template
   ([Relations](claim-ledger.md#relations)). `conclusions.md` holds them, the
   refused ones with their reason, and the limits. With fewer than two records
   nothing is asked.
2. **The limits.** `limits.json` holds the scope of the records that support
   claims, and the other limits of the project (specification, section 7).
3. **Numbers.** Each marked number of `results.md` and `conclusions.md` is a
   result claim, checked by [numeric traceability](numeric-traceability.md),
   which also says whether the sentence gives each number to its own model,
   dataset, split and measure. A number it cannot place is `unverified` and
   waits for a person. The same sentence in both files is one claim.
4. **Scope.** Each sentence of `results.md` with a verified number is compared
   with the scope, and with the narrower claim when there is one. Code decides
   that a sentence it wrote itself is inside the scope, and so is one whose
   every word is a name of the scope or on a fixed list of words that restrict
   nothing. About any other, step S4 of the support check is asked, once more
   if the model does not answer. A sentence that is broader in its population or conditions,
   or about another population, is `unverified` with `outside_scope`. A
   comparison that fails gives `scope_not_checked`. A derived claim is
   compared when there is a narrower claim; its own sentence already names
   the dataset and the split.
5. **Derived claims.** One is `verified` when code computed its relation, all
   its result claims are verified, and it is within the limits. A sentence of
   the findings without a number or a citation is entered as a derived claim
   that is `unverified` with `no_relation`, for a person.
6. **Literature claims.** The statements under "What the works say", and
   any sentence of `results.md` that cites a work, go through
   [the support check](support-check.md) against the whole stored text of
   their works. The gaps are limits, not claims.

Only the records of the latest passing execution support claims. When a run
replaces an execution, the replaced metrics are marked `stale`, and a claim
that cites one is `unverified` with `stale_evidence`.

Poor results do not stop the run. The command lists each claim that is not
verified, and it waits for a person (`utux review`). One thing stops it: a
number that differs from its record (`value_mismatch`). The run then ends with
status 1 after writing `verification.md`; correct the text and run `utux run`
again. Any other contradiction makes its own claim `contradicted`, and the
rest can be used.

A statement or claim that could not be checked is never silent: `utux run`,
`utux status` and `verification.md` say `Result: incomplete`, how many there
are, and each by name with its reason ([what was not
checked](support-check.md#what-was-not-checked)). Nothing is written from one.

A claim whose text, evidence and sources have not changed is not
checked again, and a person's review of it stays.

When the models of S3 and S5 share a family, a run that would check
statements is refused before its first call (ADR-0021).

### Verification off

With `verification.enabled: false` no step asks a model whether a source
supports a sentence, and no estimate is shown for it. In auto mode the run is
refused before any call unless `verification.allow_disabled_in_auto` is true.

- The references are still looked up, and a number that differs from its record
  still stops the run.
- Each cited sentence of `literature.md` and `results.md` enters the ledger as
  it stands, `unverified` with `verification_disabled`. One whose reference
  failed or is retracted has that reason instead, and is not used. Such a
  sentence cannot be accepted with `utux review`, because nothing read it.
- Earlier claims of those files are replaced. A person's review is kept in
  `verification/reviews.jsonl`.
- The sentences that code writes from the records are checked as usual. One of
  the analyst's own whose scope only a model can judge is `unverified` with
  `scope_not_checked`.
- `verification.md` starts with "**Verification disabled.**".

`utux verify` checks nothing while verification is off, and its
`verification.md` says so. With verification on again, the next `utux run` or
`utux verify` checks the sentences.

## The manuscript

The node `manuscript` runs after the claims are checked (stage `writing`). It is
the last step of a run for now. How the parts are decided is in
[the manuscript](manuscript.md). In order:

1. **The draft.** The writer, with the prompt `writer`, is given the claims that
   no rule refuses, the limits and the figures. It answers with an order of their
   ids and with linking text. An id it was not given is asked about once, one tier
   up; a second one is left out. Without a usable claim no model is asked.
2. **The assembly.** Code builds the sections. Step S1 reads each linking text
   that passes the fixed filter. These calls are few and short, and the estimate
   does not count them.
3. **The four checks** read the finished file again
   ([below](manuscript.md#the-four-checks-on-the-finished-text)). If one fails,
   the file is not written, `verification.md` names each sentence, and the run
   ends with status 1. `utux run` continues it once the cause is gone.

`verification.md` ends with a section on the manuscript: what the four checks
counted, and what was left out of the draft, each with its reason.

The manuscript becomes `stale` when a claim changes, for example with
`utux review`, when `verification.enabled` changes, or when a file it was built
from changes. `utux run --from writing` writes it again.

## Checkpoints

After every node the graph state is written to `.utux/checkpoints.sqlite`
(not in git), with `utux.core.checkpoints.StrictCheckpointSerializer`, which
stores plain data only. The state holds only ids, relative paths, hashes and
node names: for each finished node, its inputs and outputs by path and hash
and the artifact versions it made, the id of the experiment's run, and the
ids of its result records. Texts and model output stay in the files.

## The code_execution event

When an execution run ends, and before it is recorded, the `experiment` node
appends one `code_execution` event: the execution run's id, the image, the
exit status and the limit that stopped it, the hash of the executed code and
of `metrics.json`, and the duration ([The event log](event-log.md)). A run
that exits 0 with no limit is `ok`; any other is an `error` with the reason
`nonzero_exit` or `limit_<limit>`. A run that could not start is recorded too,
as `executor_unavailable` (Docker missing or unreachable) or `image_mismatch`:
the image is not the pack's recorded one, which the node checks before the
run, or it is not present locally. Any other executor error that stops the
run before or while it starts, such as a missing read-only path or a
container that would not start, is `executor_error`. The Docker executor
reports only the limits `wall_clock`, `memory` and `output_size`;
`limit_processes` and `limit_disk` exist for other executors. `utux validate` checks that every run
manifest has exactly one such event.

## Exit status

`utux run` ends with one of three exit statuses, so that a script can tell
them apart:

| Status | Meaning |
| --- | --- |
| 0 | The run completed: it finished, or it stopped after the stage `--to` named, as asked |
| 1 | An error: the run did not start, failed, or was stopped by a rejected budget or retry pause; the message says why |
| 3 | The run paused for an approval; the message names the request, and `utux run` continues once it is answered |

## Resuming

`resume_workflow` continues the last unfinished workflow run and writes a
`run_resumed` event. After a crash the project lock is left behind;
`utux unlock` removes it once its holder is no longer running, and
`utux log repair` does the same when the crash also left an incomplete last
line in the event log.

**Only our own checkpoint.** The checkpoint's run must match a `run_started`
event of the project's log. A checkpoint copied from another project, or
from another copy of this one, is refused with `CheckpointMismatchError`, and
nothing is written. So is a checkpoint file that cannot be read.

**A run left by another version of utux** resumes where it was when this
version has the step it waits at. Runs left by the version before stages 1 and
2 joined the graph do; none of the new stages is added to them. A run that
waits at a step this version does not have is refused in one line
(`RunRefusedError`): continue it with the version that left it, or start a new
run with `--from`. It is never taken for a finished run. A run stopped right
after its first checkpoint starts again at its first stage.

**The files win.** For each finished node, the hashes of its inputs, as it
recorded them, are compared with the files now. The run restarts at the
earliest node whose inputs changed, and a `run_restarted` event names the
node's stage, the changed path and both hashes. For example:

- an edited `method.md` restarts the run at `implementation`;
- an edited `inputs/question.md` restarts it at the first stage it ran, since
  stages 1 to 3 all read it.

A file that a finished node wrote and that changed outside utux is recorded
as a new version, made by `human:unknown` from the version before it, so
that the chain of artifacts stays whole, and what was built from the old
version is marked `stale`. Only the outputs of finished nodes are compared
here: an unfinished node may have left a file half-moved, and it runs
again. `human:unknown` is used for nothing
else: `utux validate` reports a sidecar made by it that is not built from one
earlier version of the same artifact (`edit_actor_misused`).

## The project lock

A run holds the project lock, `.utux/lock`, from start to end, also while
it waits for a model or the sandbox; a second writing command on the same
project is refused and names the holder ([Creating a project](project.md)).
A pause releases the lock: the process ends. `utux status` shows whether
the lock is held, by the run or by another command, and reads the project
without taking it.

## After a crash

A run that is killed, or whose machine stops, leaves three things behind:
the checkpoint of the last finished node, the lock, and possibly a half
written last line of the event log or a half filled staging area. Nothing
is lost that a finished node wrote. To recover:

1. Make sure no utux process is still running on the project.
2. Run `utux validate DIR`. If it reports an incomplete last line of
   `events.jsonl`, run `utux log repair DIR`: it saves the fragment aside,
   removes the lock if its holder is gone, and records both. Otherwise run
   `utux unlock DIR`, which removes the lock only if its holder, a process
   on this host, is no longer running, and records it.
3. Run `utux run DIR`. The run resumes from its checkpoint: the node that
   was interrupted runs again from its start, from an empty staging area,
   and a file edited in the meantime is taken as a new version (the files
   win). `utux status DIR` shows where it is.

A lock held on another host, or by a process that is still running, is
never removed; wait for that process, or stop it.

