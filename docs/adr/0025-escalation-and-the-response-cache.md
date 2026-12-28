# ADR-0025: Tier escalation and the model response cache

- Status: Accepted (maintainer, 2026-12-28)
- Date: 2026-12-28

## Context

Each agent role maps to a tier, and each tier to a model in the profile.
"A task starts at its role's tier. If a deterministic check or a reviewer
rejects the output, it is retried one tier up." Model responses are cached
by input hash, so re-running an unchanged step costs nothing
(`docs/spec.md`, section 9). Events carry `retry_reason` and
`escalated_from` (section 7). M1 asks for an answer once more on an invalid
structured answer, at the same tier (`docs/plan/M1.md`, M1-13).

Since M3-02, the default profile's `standard` and `strong` models take no
`temperature`, so their answers vary between calls
(the model study report, docs/eval/models-v0.md, in PR #104).

## Decision

Accepted by the maintainer on 2026-12-28:

1. **The order of retries.**
   - An invalid structured answer is asked once more at the same tier, as
     in M1.
   - A rejection by a deterministic check, or a `blocking` reviewer issue
     for the stage, repeats the call one tier up: `light` to `standard` to
     `strong`.
   - Each tier is tried at most once per output. At `strong` the rejection
     stands and the stage fails or routes back as it does today.
2. **Logged.** Each escalated call's `model_call` event has
   `escalated_from` set to the tier it left and `retry_reason` set to the
   rejection's code.
3. **The cache:**
   - **Key:** the hash of the whole request: model, prompt version,
     messages, `temperature`, `max_tokens` and every other parameter.
   - **Place:** in the project (`.utux/cache/`), out of git, so that a
     project's re-run is reproducible without other projects' answers.
   - **A hit:** logs a `model_call` event with zero cost and `data.cached`
     true.
   - **What is cached:** only successful, complete answers. A cut-off or
     failed answer never is.
4. **Not-deterministic models are cached like any other.** A re-run
   repeats the stored answer; `utux cache clear --project` clears a
   project's cache to ask again.

## Alternatives rejected

- **Escalate on every retry, invalid answers included.** It would raise
  costs for formatting slips that the same tier usually fixes.
- **A machine-wide model cache,** like the literature cache. It is shared
  across projects, but one project's answers would change another's run,
  and the answers can hold project data.
- **No cache for models without `temperature`.** It would make a re-run of
  an unchanged step cost again, against section 9.

## Consequences

- The cost estimate before a stage counts the possible escalations (M3-03).
- `docs/event-log.md` gains `data.cached` for `model_call`. `utux cache
  clear` gains `--project`, a change to a named command.
- The project layout of the specification, section 7, gains
  `.utux/cache/` `[later]`, and the `.gitignore` of `utux init` gains it
  (M1 rule 11: the specification changes in the same pull request).
- Evaluation runs (`utux eval verify`) do not use the cache, so each of the
  three runs asks the models.

## Sources

- `docs/spec.md`, sections 7 and 9.
- `docs/plan/M1.md`, M1-13.
- The model study report (M3-02, PR #104).
