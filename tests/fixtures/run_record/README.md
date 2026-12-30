# Fixtures for the run record

All files here are synthetic, written for the tests of the schema of
`.utux/run-records/<run_id>.json`. No commit, model or run in them is real.

- `valid/` holds documents that must validate.
- `invalid/` holds documents that must be rejected, each wrong in exactly one
  way, which the file name states. The expected field and code are written out
  in `tests/unit/test_run_record.py`.
