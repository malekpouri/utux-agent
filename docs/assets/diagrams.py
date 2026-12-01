"""Generate the README's diagrams as SVG, from the text below.

Run `uv run python docs/assets/diagrams.py` to write `verification.svg` and
`research-flow.svg` beside this file. A test checks that the committed files
are what this script writes, so a change of the text is a change of the
pictures. The steps come from RFC-001 (section 3) and the stages from the
specification (section 4).
"""

from html import escape
from pathlib import Path

HERE = Path(__file__).resolve().parent
FONT = "font-family=\"-apple-system, 'Segoe UI', Helvetica, Arial, sans-serif\""
INK, MUTED, ACCENT, LINE, FILL = "#1f2937", "#4b5563", "#0f766e", "#9ca3af", "#f8fafc"

STEPS = [
    ("S1", "Claims", "Split the text into atomic claims, each tied to its words and citations."),
    (
        "S2",
        "Evidence",
        "Retrieve passages by keyword; keep only quotes found verbatim in the source.",
    ),
    ("S3", "Agreement", "Label each passage: entails, partial, neutral or contradicts."),
    ("S4", "Scope", "Compare claim and evidence slot by slot; code raises the scope flags."),
    ("S5", "Second opinion", "A model of another family labels each source on its own."),
    ("S6", "Decision", "Fixed rules set status, confidence and human review; ledger and trace."),
]

STAGES = [
    ("1", "Ideation", "idea.md", True),
    ("2", "Literature", "literature.md", False),
    ("3", "Methodology", "method.md", True),
    ("4", "Implementation", "code/", False),
    ("5", "Experiment", "results.md", True),
    ("6", "Writing and review", "paper/", True),
]


def _text(x: float, y: float, value: str, size: int, fill: str, weight: str = "400") -> str:
    return (
        f'<text x="{x}" y="{y}" {FONT} font-size="{size}" font-weight="{weight}" '
        f'fill="{fill}">{escape(value)}</text>'
    )


def verification() -> str:
    """The six steps of the claim support check, one line each, top to bottom."""
    width, top, row, gap = 760, 56, 54, 14
    height = top + len(STEPS) * (row + gap) + 10
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="img" aria-labelledby="title">',
        '<title id="title">The six steps of claim support verification, S1 to S6</title>',
        f'<rect width="{width}" height="{height}" fill="#ffffff"/>',
        _text(20, 34, "Claim support verification (RFC-001)", 18, INK, "600"),
    ]
    for index, (code, name, line) in enumerate(STEPS):
        y = top + index * (row + gap)
        parts.append(
            f'<rect x="20" y="{y}" width="{width - 40}" height="{row}" rx="8" '
            f'fill="{FILL}" stroke="{LINE}"/>'
        )
        parts.append(f'<rect x="20" y="{y}" width="64" height="{row}" rx="8" fill="{ACCENT}"/>')
        parts.append(_text(36, y + 34, code, 18, "#ffffff", "700"))
        parts.append(_text(100, y + 23, name, 15, INK, "600"))
        parts.append(_text(100, y + 43, line, 13, MUTED))
        if index < len(STEPS) - 1:
            arrow_y = y + row
            parts.append(
                f'<path d="M52 {arrow_y + 2} V{arrow_y + gap - 2}" stroke="{ACCENT}" '
                f'stroke-width="2" marker-end="url(#arrow)"/>'
            )
    parts.insert(
        3,
        f'<defs><marker id="arrow" viewBox="0 0 10 10" refX="5" refY="5" markerWidth="5" '
        f'markerHeight="5" orient="auto"><path d="M0 0 L10 5 L0 10 z" fill="{ACCENT}"/>'
        f"</marker></defs>",
    )
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


def research_flow() -> str:
    """The six stages of a project, their outputs, approval gates and route-backs."""
    box, gap, left, top = 166, 22, 20, 60
    width = left * 2 + len(STAGES) * box + (len(STAGES) - 1) * gap
    height = 230
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="img" aria-labelledby="title">',
        '<title id="title">The six pipeline stages of a utux project</title>',
        f'<defs><marker id="arrow" viewBox="0 0 10 10" refX="5" refY="5" markerWidth="6" '
        f'markerHeight="6" orient="auto"><path d="M0 0 L10 5 L0 10 z" fill="{MUTED}"/>'
        f"</marker></defs>",
        f'<rect width="{width}" height="{height}" fill="#ffffff"/>',
        _text(left, 34, "A project's six stages (specification, section 4)", 18, INK, "600"),
    ]
    for index, (number, name, output, gate) in enumerate(STAGES):
        x = left + index * (box + gap)
        parts.append(
            f'<rect x="{x}" y="{top}" width="{box}" height="78" rx="8" fill="{FILL}" '
            f'stroke="{LINE}"/>'
        )
        parts.append(_text(x + 12, top + 24, f"{number}. {name}", 13, INK, "600"))
        parts.append(_text(x + 12, top + 50, output, 12, MUTED))
        if gate:
            parts.append(
                f'<rect x="{x + 12}" y="{top + 58}" width="88" height="14" rx="7" fill="{ACCENT}"/>'
            )
            parts.append(_text(x + 20, top + 69, "approval gate", 10, "#ffffff", "600"))
        if index < len(STAGES) - 1:
            parts.append(
                f'<path d="M{x + box + 2} {top + 39} H{x + box + gap - 3}" stroke="{MUTED}" '
                f'stroke-width="2" marker-end="url(#arrow)"/>'
            )
    last = left + (len(STAGES) - 1) * (box + gap) + box / 2
    first = left + box / 2
    parts.append(
        f'<path d="M{last} {top + 82} V{top + 120} H{first} V{top + 86}" fill="none" '
        f'stroke="{ACCENT}" stroke-width="2" stroke-dasharray="6 4" marker-end="url(#arrow)"/>'
    )
    parts.append(
        _text(
            left + 30,
            top + 142,
            "Review findings route back to the stage that caused them, within a retry cap "
            "and a budget cap.",
            12,
            MUTED,
        )
    )
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


DIAGRAMS = {"verification.svg": verification, "research-flow.svg": research_flow}


def main() -> None:
    """Write every diagram beside this script."""
    for name, make in DIAGRAMS.items():
        (HERE / name).write_text(make(), encoding="utf-8")


if __name__ == "__main__":
    main()
