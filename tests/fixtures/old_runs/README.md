# Runs left unfinished by an older utux

Each directory is a project whose last run was left unfinished by the utux of
commit `85e8458` (after M3-06), the last one whose graph had no stage 1 or 2.
They were made by running that commit itself with the scripted model and
executor of its own tests. Everything in them is synthetic.

- `gate_method`: paused at the method gate, before the implementation.
- `killed_methodology`: stopped before the methodology wrote anything.
- `killed_input`: as if killed between the first checkpoint and the first
  step. The later checkpoint was deleted by hand, since the moment is too
  short to hit.

`project/` is the project without its git repository, and `checkpoints.sql` is
`.utux/checkpoints.sqlite` as SQL text, so that it can be read in a diff.
`tests/integration/test_older_runs.py` puts them together.
