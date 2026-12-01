"""The README's pictures: generated from code, and the files committed are that code's output."""

import runpy
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
ASSETS = ROOT / "docs" / "assets"


def _diagrams() -> dict[str, object]:
    return runpy.run_path(str(ASSETS / "diagrams.py"))


@pytest.mark.parametrize("name", ["verification.svg", "research-flow.svg"])
def test_each_diagram_is_what_the_script_writes(name: str) -> None:
    make = _diagrams()["DIAGRAMS"][name]  # type: ignore[index]
    assert (ASSETS / name).read_text(encoding="utf-8") == make()


def test_the_verification_diagram_has_the_six_steps_of_rfc_001() -> None:
    text = (ASSETS / "verification.svg").read_text(encoding="utf-8")
    for step in ("S1", "S2", "S3", "S4", "S5", "S6"):
        assert f">{step}<" in text


@pytest.mark.parametrize("readme", ["README.md", "README.fa.md"])
def test_each_readme_shows_the_mark_and_both_diagrams(readme: str) -> None:
    text = (ROOT / readme).read_text(encoding="utf-8")
    for asset in (
        "docs/assets/logo.svg",
        "docs/assets/verification.svg",
        "docs/assets/research-flow.svg",
    ):
        assert asset in text
    assert "admin@utux.ir" in text
    assert "https://utux.ir" in text
