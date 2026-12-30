# Fixtures for the claim limits

All files here are synthetic, written for the tests of the schema of
`limits.json`. No work, dataset or model in them is real.

- `valid/` holds documents that must validate.
- `invalid/` holds documents that must be rejected, each wrong in exactly one
  way, which the file name states. The expected field and code are written out
  in `tests/unit/test_claim_limits.py`.
