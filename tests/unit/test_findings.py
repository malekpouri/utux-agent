"""Findings that send a run back: the hard-coded metric rule, and how a route back is told."""

from pathlib import Path

import pytest

from utux.core.findings import FINDING_TEXT, FINDINGS, NO_FINDING, route_text, written_literals

FIXTURES = Path(__file__).parents[1] / "fixtures" / "hardcoded_metric"

# The result records of r001 of the real run (see the fixtures' README).
R001 = (
    0.9736686849868033,
    0.018589799576866343,
    0.9174351808725353,
    0.028729149839848325,
    0.05623350411426795,
    0.020175332563766895,
    5.0,
    0.0,
)


@pytest.mark.parametrize("version", ["code-v001", "code-v002"])
def test_the_code_of_the_real_run_writes_no_metric(version: str) -> None:
    code = (FIXTURES / f"{version}.py.txt").read_text(encoding="utf-8")
    assert "StratifiedKFold(n_splits=5" in code
    assert [written_literals(code, value) for value in R001] == [()] * len(R001)


@pytest.mark.parametrize(
    ("line", "value"),
    [
        ("accuracy = 0.9737", 0.9736686849868033),
        ("accuracy = 0.974", 0.9736686849868033),
        ("accuracy = 0.970", 0.9701),
        ("percent = 97.4", 97.36686),
        ("rmse = 1.23e-4", 0.000123),
        ("loss = -0.512", -0.5118),
        ("rows = 1234", 1234.0),
        ("print(f'{0.9737}')", 0.9736686849868033),
    ],
)
def test_a_literal_with_three_digits_that_equals_the_value_is_found(
    line: str, value: float
) -> None:
    (found,) = written_literals(f"import json\n{line}\n", value)
    assert found.line == 2
    assert not found.as_value


@pytest.mark.parametrize(
    ("line", "value"),
    [
        ("folds = 5", 5.0),
        ("seed = 42", 42.0),
        ("confidence = 0.95", 0.9508),
        ("alphas = [0.05, 0.02, 0.01]", 0.0186),
        ("steps = 10000", 10000.0),
        ("start = 10.0", 10.0),
        ("whole = 100.0", 100.0),
        ("nothing = 0.000", 0.0),
        ("right = True", 1.0),
        ("other = 0.9738", 0.9736686849868033),
        ("negative = -0.974", 0.9736686849868033),
        # Known misses, for the reviewer (M3-13) and the negative control (M4).
        ("acc = 0.97", 0.97),
        ("entry('r2', 0.97)", 0.97),
    ],
)
def test_an_ordinary_constant_is_not_found(line: str, value: float) -> None:
    assert written_literals(line + "\n", value) == ()


@pytest.mark.parametrize(
    ("line", "value", "text"),
    [
        ('row = {"metric": "folds_won", "value": 5}', 5.0, "5"),
        ("row = {'metric': 'r2', 'value': 0.97}", 0.97, "0.97"),
        ("row = dict(metric='r2', value=0.97)", 0.97, "0.97"),
        ("row = entry('ties', value=0)", 0.0, "0"),
        ("row['value'] = 0.97", 0.97, "0.97"),
        ("row = dict(value=-0.5)", -0.5, "-0.5"),
    ],
)
def test_a_literal_given_as_a_metrics_value_is_found_whatever_its_digits(
    line: str, value: float, text: str
) -> None:
    (found,) = written_literals(line + "\n", value)
    assert (found.line, found.text, found.as_value) == (1, text, True)


def test_a_value_key_with_another_number_is_not_this_records() -> None:
    # A start value that the code replaces is not what was recorded.
    assert written_literals("row = {'value': 0}\n", 0.4) == ()
    assert written_literals("row = {'value': True}\n", 1.0) == ()


def test_code_that_does_not_parse_has_no_literals() -> None:
    assert written_literals("value = = 0.9737\n", 0.9737) == ()


def _route(**changed: object) -> dict[str, object]:
    return {
        "from_stage": "experiment",
        "to_stage": "implementation",
        "finding": "hardcoded_metric",
        "attempt": 1,
        "cap": 2,
        "evidence": "r2 (R0001) is 0.97, and code/main.py line 3 gives it the value 0.97",
    } | changed


def test_a_route_back_is_told_in_words() -> None:
    text = route_text(_route(), refused=False)
    assert text.startswith("Route back from experiment to implementation (1 of at most 2): ")
    assert "written into the code" in text
    assert "Evidence: r2 (R0001) is 0.97, and code/main.py line 3" in text


def test_a_refused_route_back_says_that_the_cap_is_reached() -> None:
    text = route_text(_route(attempt=3), refused=True)
    assert text.startswith("No route back from experiment to implementation: ")
    assert "2" in text


def test_a_route_back_from_before_evidence_was_recorded_says_so() -> None:
    old = _route()
    del old["evidence"]
    assert "Evidence: not recorded" in route_text(old, refused=False)


def test_evidence_is_one_line_without_control_characters_and_not_endless() -> None:
    text = route_text(_route(evidence="a\n\x1b[31mb" + "c" * 2000), refused=False)
    assert "\n" not in text
    assert "\x1b" not in text
    assert len(text) < 1000


def test_every_finding_has_words() -> None:
    assert set(FINDING_TEXT) == set(FINDINGS) - {NO_FINDING}
