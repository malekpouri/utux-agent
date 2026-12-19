"""The files `utux eval verify` writes (M2-17).

The configurations scored, the protocol and its baselines of RFC-002
section 8, are named here so that the scoring and the contracts of its
files share one list.
"""

from enum import StrEnum


class Configuration(StrEnum):
    """The configurations scored: the protocol and its baselines (RFC-002 section 8)."""

    FULL = "full"
    SINGLE_MODEL = "single_model"
    S1_S3 = "s1_s3"
    SAME_MODEL = "same_model"
