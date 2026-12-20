# Fixtures for evaluation_record files

All files here are synthetic. The evaluation record and the predictions
were produced by `utux eval verify` on the synthetic release of
`tests/unit/eval_fakes.py` with its fake model provider, then reshaped by
hand to the contract; the test looks were written by hand. None describes a
real evaluation, a real gold item or a real model's answers.

The `paired` comparison of `valid/dev.json` (M2-20) was written by hand
from the synthetic release's call counts: the single-model baseline makes
one call per claim and the full protocol 4, 4, 3 and 4, at 0.001 USD and
250 ms per call.

- `valid/` holds documents that must validate.
- `invalid/` holds documents that must be rejected. Each one is wrong in
  exactly one way, and the file name states it. The expected field and code
  for each file are written out in `tests/unit/test_evaluation_contracts.py`.
