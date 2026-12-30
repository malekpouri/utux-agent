# Running a project from the command line

Four commands drive a run: `utux run`, `utux approve`, `utux status` and
`utux unlock` (task M1-14). How a run itself works is in
[How a run works](run.md).

**Each refuses a project that fails `utux validate`**, says so, and changes
nothing; run `utux validate DIR` to see every problem. Warnings do not
count. One problem does not count either: `content_hash_mismatch`, a file
changed since its current version was recorded. That is an edit, which
`utux run` records as a new version (files win) and `utux approve ... edit`
names as the person's version; `utux validate` still reports it.

## utux run

```text
utux run [DIR] [--from STAGE] [--to STAGE] [--supplied PATH]... [--by ID]
```

Without `--from`, `utux run` resumes the last run if it is unfinished, and
otherwise starts a new one at the stage the project's files ask for
([Where a run starts](run.md#where-a-run-starts)). The stages of a run are `ideation`,
`literature`, `methodology`, `implementation`, `experiment` and `writing`; the
analysis and the check after it belong to `experiment`. `writing` has one step
for now, the check of [the project's claims](run.md#the-projects-claims).

- `--to STAGE` stops the run after that stage. It is not finished, and a
  later `utux run` continues it. A run already past the stage is refused.
  `--to experiment` stops after the analysis, before the claims are checked.
- `--from STAGE` starts a new run at that stage, whatever the state of the
  last run; an unfinished one is left as it is, and a later `utux run`
  resumes the new one. The stage works from the current versions of the
  files the earlier stages made: the idea for `literature`, `method.md` for
  `implementation`, and `method.md` and `code/main.py` for `experiment`,
  and `results.md` for `writing`.
  `--from methodology` skips stages 1 and 2: it needs none of their files,
  and uses those there are. A missing file, or a
  stale one, is refused before anything is written; a file
  changed by hand since its version is first recorded as a new version made
  by `human:unknown`, as on resume.

- `--supplied PATH` confirms that a file is yours when an interrupted stage
  may have written it ([Where a run starts](run.md#where-a-run-starts)), and
  starts a new run. Give it once for each file. It takes `idea.md`,
  `literature.md`, `method.md` or `code/main.py`, and is refused for a file
  that does not exist or is not in doubt. `--by` alone confirms nothing.
- `--by ID` is your id, recorded as `human:<id>` on the files you supplied
  by hand and on `inputs/hypothesis.md`. It is your login name by default. It is not used when a run
  resumes, or when you supplied no file.

Before a new run starts, the command prints its first stage, the stages it
does not run, and each file it records as yours:

```text
First stage: implementation (entry stage: implementation).
Recorded as human:jane: method.md (method-v001)
```

```text
First stage: methodology (entry stage: literature).
Not run: literature: novelty is not tested.
```

When the run goes back to an earlier stage, a line says so, with the evidence:

```text
Route back from experiment to implementation (1 of at most 2): the code did not run to its end. Evidence: run r001 ended with exit status 1
```

At the idea gate, `utux run` and `utux status` show your question beside the
title of the chosen idea, so that you see when the idea asks something else.

Before a run that starts at `ideation` or `literature`, it also says what these
stages send and may cost, and how to skip them. Nothing is sent before this:

```text
First stage: ideation (entry stage: ideation).
Stage 2 will send search queries, written from your files, to OpenAlex and arXiv, and ask Crossref about the works found, by DOI.
Estimate of ideation and literature: up to 12 model calls, at most 48 with re-asks and escalations (unknown price for anthropic/claude-sonnet-5.6, openai/gpt-6.2-sol). This is an estimate.
To skip stages 1 and 2, run: utux run DIR --from methodology
Code: utux 0.1.0, commit 0123456789ab, clean. Recorded in .utux/run-records/e-000004.json.
```

The estimate is for one pass; a route back to ideation adds another. The price
is unknown until each model has a past call in the project. Under the data
policy `local_only` the second line says that no search is made. The last line
names the utux code of the run and, if its tree has changes, up to five of the
changed files
([The run record](run.md#the-run-record)).

Before a resumed run replaces a file that has no record, it says so and
names the command that uses the file instead; when it replaces one, it
prints where the copy is:

```text
Kept: code/main.py as .utux/unrecorded/e-000004/code/main.py (sha256:...)
```

The command prints how the run ended and the known cost against the budget:

- finished: `Run e-000004 finished, with 1 result record.`
- stopped after `--to`: `Run e-000004 stopped after methodology, as --to asked; utux run DIR continues it.`
- paused at a gate, a budget or the retry cap: the message names the
  request and the command to answer it, `utux approve DIR a-000001
  approve|reject|edit [--feedback TEXT]`.
- a rejected budget or retry pause stops the run for good; the command
  fails and suggests `utux run DIR --from STAGE`.

Any other failure prints `error: ...`. The exit status is 0 when the run
completed (finished, or stopped after `--to` as asked), 1 on an error, and 3
when it paused for an approval ([How a run works](run.md#exit-status)).

`utux run` uses the provider of the project's profile, the Docker sandbox,
and the image and prompts of the project's domain pack. The literature review
searches OpenAlex and arXiv and asks Crossref about references
([The data policy](data-policy.md)). The packs are
the `packs/` directory of the utux source tree, so `utux run` works from a
checkout of the repository installed with `uv sync`. The pack's image must
be built and recorded (`utux image build`), and Docker must be reachable:
it is asked whether it runs rootless before the run starts.

## utux approve

```text
utux approve [DIR] APPROVAL_ID approve|reject|edit [--feedback TEXT] [--by ID]
```

The command writes `approvals/<id>.response.json` under the project lock;
the run takes the answer when it resumes. It does not write an event: the
`approval_answered` event is written by the run when it takes the answer.

- `--by ID` is the person, recorded as `human:<ID>`: lower-case letters,
  digits, `_`, `.` and `-`. The default is the login name. `unknown` is
  refused, since `human:unknown` stands for edits made outside utux. The
  command prints the id it recorded. **This id stays in the project**: it is
  in the response file and in the run's events, and it is shared with
  everyone the project is shared with through git. Set it with `--by` if
  the login name should not be shared.
- `approve` and `reject` are about the version the request names. If the
  file changed since the request, they are refused: answer with `edit` to
  take the file as it is, or undo the change.
- `reject` needs `--feedback`. For a file, the stage that made it runs again
  with the feedback; for a budget or retry pause, the run stops.
- `edit`: save your change to the file first. The response names the saved
  file as the next version of the artifact, for example `method-v002`, with
  its content hash; the run records that version, made by you, when it
  resumes. An unchanged file is refused, and so is `edit` for a budget or
  retry pause, which is not about a file.
- A request is answered once; a second answer is refused.

## utux status

```text
utux status [DIR]
```

Reads the project and writes nothing; it does not take the project lock, so
it can be read while a run holds it. It shows:

- the last workflow run, or "No workflow run yet." (`utux verify` is not a
  workflow run), its mode and whether it commits, and where it is: running
  (a live `run` process holds the lock), paused at a request, paused with
  the request answered, stopped by a rejection, not finished, or finished;
- the stage and node that started last, and whether that node finished;
  for a run whose last event is an error, its reason and, for an answer that
  was not valid, the trace that keeps the answer's raw text;
- every pending request: an answered one is marked, and is taken when the
  run resumes. Beside an experiment-plan request, the execution it
  approves: command, image digest, read-only paths and limits, timeout
  included. The limits are those that apply, the executor's defaults where
  `utux.yaml` sets none; only a request written before this was recorded
  shows `not set`;
- the last execution run, its exit status and the limit Docker reported, if
  any. For exit status 137 with no reported limit, a note says that the
  process was killed and that this is often the memory limit. The note is
  only shown; the run manifest names no limit Docker did not report;
- the stale artifacts: each current version that is stale, with its path
  and what to do (re-run its stage, or `utux accept`), or "Stale artifacts:
  none" ([Stale artifacts](artifact-metadata.md#stale-artifacts));
- what the last literature review showed about the idea, with the idea's
  version, if there was one ([Stage 2](literature-review.md#the-score));
- a warning for each file in doubt, which an interrupted stage may have
  written ([Where a run starts](run.md#where-a-run-starts));
- the last verification: when `utux verify` last checked a claim (the
  latest `checked_at` of the ledger), the number of claims and how many
  wait for review, or "Last verification: none";
- whether every statement and claim was checked, and each one that was not,
  with its reason;
- the claims of the ledger, counted per status, and the claims waiting for
  human review, by id and text (M2-16, [utux verify](verify.md));
- the known cost against the budget, as in `utux cost`;
- the project lock: not held, held by the run, held by another command,
  left by a process that is no longer running, or held on another host.

```text
Run e-000004 (guided mode, commits on): paused at a-000002, waiting for an answer
Stage: implementation (node implementation, finished)
Pending approvals:
  a-000002: experiment_plan gate, code/main.py (code-v001, sha256:...)
    command: python code/main.py
    image: sha256:...
    read-only paths: code, inputs
    limits: cpus 2, memory 4096 MB, gpus 0, disk 1024 MB, processes 256, output 100 MB, timeout 3600 s
Stale artifacts: none
Last verification: 2026-12-28T09:00:00Z, 4 claims, 1 waiting for review
Claims: 3 verified, 1 insufficient_evidence
Waiting for human review: 1
  C004: Method A reached 81.0 percent accuracy on dataset X.
Known cost: 0.0042 USD of a budget of 5 USD (4.9958 USD left)
Lock: not held
```

## utux unlock

```text
utux unlock [DIR]
```

Removes `.utux/lock` only if its holder is a process on this host that is
no longer running. The removal is recorded first, as a `lock_removed` event
that names the holder ([The event log](event-log.md)), and the file is then
removed. It is refused, and the lock left, when there is no lock, when the
lock cannot be read, when its holder is on another host (which cannot be
checked from here), and when its holder is still running.

After a crash the event log can also end with an incomplete line. The
project then fails `utux validate`, so `utux unlock` refuses; run
`utux log repair` instead. It makes the same check as `utux unlock`: if the
lock's holder is a process on this host that is no longer running, it
removes the lock, repairs the log, and appends `lock_removed` and then
`log_repaired`. One `utux log repair` recovers the project. A holder that
is running or on another host is refused, as by every command.
