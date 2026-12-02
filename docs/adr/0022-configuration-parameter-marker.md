# ADR-0022: A marker for configuration parameters in a manuscript, for v2

- Status: Proposed
- Date: 2026-12-01

## Context

The specification gives every number in a manuscript a source type: a
result record, the cited source passage, the experiment configuration in the
run manifest, or a dataset statistic (`docs/spec.md`, section 7). The
numeric traceability check of M2-15 matches "every number in the
manuscript to its source by source type" (`docs/spec.md`, section 8).

In v1, only result records have a marker in text: the record's id after the
value, as in `0.95 [R0042]`. The maintainer decided on 2026-12-01 that v1
adds no new marker. Computed numbers, dataset statistics included, come
from result records. Numbers from the literature are carried by their
citation and checked by S4 (`docs/rfc/RFC-001.md`, section 3). Any other
number in Methods or Results, a configuration parameter such as a learning
rate included, is an `untraced_number` warning.

A configuration parameter is therefore never checked against the run
manifest in v1. A manuscript that says "a learning rate of 0.01" for a run
whose manifest records 0.001 raises only the warning that every untraced
number raises.

## Decision

Proposed for v2, not decided: a marker that names a run and a parameter of
its manifest, such as `0.001 [r012:learning_rate]`. The check would compare
the number with the manifest's `parameters` entry at the precision shown,
as it does a result record's value, and would treat the same marker with
different numbers as inconsistent. A parameter given in a configuration
file would be named by its path in that file.

The maintainer decides at the start of v2 whether to adopt the marker, in
this form or another. Until then, v1 behaves as described under Context.

## Alternatives rejected

- **A marker in v1.** The maintainer kept v1 to the one marker it already
  has, so that the writer and the analyst learn no second form before the
  pilot shows how the first works.
- **Matching parameters by value, with no marker.** Small values such as
  0.001 or 10 recur across parameters, so a match by value alone would
  pass a number attached to the wrong parameter. This is the matching by
  description that the maintainer deferred to v2.
- **A result record for each parameter.** It would give parameters a marker
  without a new form, but a result record is a computed value with a
  metric and a dataset (`docs/spec.md`, section 7), and a parameter is
  neither.

## Consequences

- In v1, configuration parameters in Methods and Results are
  `untraced_number` warnings, never errors.
- If adopted, v2 needs: the marker's syntax in the writer's and the
  analyst's prompts; a check against `runs/<run_id>/manifest.json`; and
  gold items for it in the numeric traceability component.

## Sources

- `docs/spec.md`, section 7 (result records and the source types of a
  number) and section 8 (numeric traceability).
- `docs/rfc/RFC-001.md`, section 3 (S4, numbers in the magnitude slot).
- `docs/plan/M2.md`, M2-15.
