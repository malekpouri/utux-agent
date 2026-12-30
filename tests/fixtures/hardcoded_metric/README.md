# Code that writes no metric

Two versions of the code of one real run of `examples/toy-classification`, made
by the maintainer on 2026-12-30 for M3-09a. The implementer role wrote both; they are
kept as `.txt` so that nothing imports, runs or formats them.

- `code-v001.py.txt` ran as `r001`. An earlier rule of the check called it
  `hardcoded_metric`, because `n_splits=5`, `random_state=0` and `> 0` equal
  the counts 5, 0 and 0 of folds won and tied. That was a false alarm.
- `code-v002.py.txt` was written after it. The same rule would have matched it
  too, also the 0.02 of `ccp_alpha` with a standard deviation of 0.0186 at a
  tolerance of 0.005.

The values in `tests/unit/test_findings.py` are the result records of `r001`.
