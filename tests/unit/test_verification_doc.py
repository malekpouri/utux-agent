"""M2-20: `docs/verification.md`, what each check does and does not establish.

The page opens in the words of RFC-001 section 1, read from the RFC itself,
names every check of a claim, and its relative links resolve.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PAGE = ROOT / "docs" / "verification.md"
RFC = ROOT / "docs" / "rfc" / "RFC-001.md"
SENTENCE = "verification of evidence support is not verification of scientific truth"
CHECK_PAGES = (
    "citation-existence.md",
    "claim-extraction.md",
    "evidence-localisation.md",
    "semantic-agreement.md",
    "scope-conditions.md",
    "independent-assessment.md",
    "support-decision.md",
    "numeric-traceability.md",
)


def _body() -> list[str]:
    text = PAGE.read_text(encoding="utf-8")
    return [p.strip() for p in text.split("\n\n") if p.strip() and not p.startswith("#")]


def test_the_rfc_states_the_sentence() -> None:
    assert f"**What this protocol does not establish.** {SENTENCE.capitalize()}." in (
        RFC.read_text(encoding="utf-8")
    )


def test_the_page_opens_with_rfc_001_section_1() -> None:
    first = _body()[0]
    assert first.startswith(f"{SENTENCE.capitalize()}."), first
    assert "RFC-001" in first


def test_every_check_has_a_section_and_a_link() -> None:
    text = PAGE.read_text(encoding="utf-8")
    headings = re.findall(r"^## (.+)$", text, re.MULTILINE)
    for step in ("S1", "S2", "S3", "S4", "S5", "S6"):
        assert any(h.startswith(step) for h in headings), step
    assert any("existence" in h.lower() for h in headings)
    assert any("numeric" in h.lower() or "numbers" in h.lower() for h in headings)
    for page in CHECK_PAGES:
        assert f"]({page})" in text, page


def test_each_check_says_what_it_does_not_establish() -> None:
    text = PAGE.read_text(encoding="utf-8")
    sections = re.split(r"^## ", text, flags=re.MULTILINE)[1:]
    checks = [s for s in sections if not s.startswith(("What", "See also"))]
    assert len(checks) >= 8
    for section in checks:
        assert "**Establishes:**" in section, section.splitlines()[0]
        assert "**Does not establish:**" in section, section.splitlines()[0]


def test_the_relative_links_resolve() -> None:
    text = PAGE.read_text(encoding="utf-8")
    for target in re.findall(r"\]\(([^)#:]+)(?:#[^)]*)?\)", text):
        assert (PAGE.parent / target).exists(), target
