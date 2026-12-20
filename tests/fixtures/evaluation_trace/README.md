# Fixtures for evaluation_trace files

All files here are synthetic and written by hand. They imitate the trace
`utux eval verify` keeps for each claim of a dev run (M2-17, maintainer,
2026-12-20): the raw output or the scrubbed error of every model call, the
steps as written, and the step that failed. The outputs, ids, passages and
messages are invented; none comes from a real gold item, a real source or a
real model.

- `valid/` holds documents that must validate.
- `invalid/` holds documents that must be rejected. Each one is wrong in
  exactly one way, and the file name states it. The expected field and code
  for each file are written out in `tests/unit/test_evaluation_contracts.py`.
