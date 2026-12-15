"""M2-16: the BibTeX reader, on synthetic exports shaped like Zotero's and Google Scholar's."""

from pathlib import Path

import pytest

from utux.errors import BibTeXError, UtuxError
from utux.verification.bibtex import BibName, decode_latex, parse_bibtex, parse_names, reference_of
from utux.verification.existence import Reference

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "bibtex"


def _read(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


# LaTeX to Unicode --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("latex", "text"),
    [
        (r"M{\"u}ller", "Müller"),
        (r"M\"{u}ller", "Müller"),
        (r"M\"uller", "Müller"),
        (r"Jos{\'e}", "José"),
        (r"Garc{\'\i}a", "García"),
        (r"Garc\'{\i}a", "García"),
        (r"Fran\c{c}ois", "François"),
        (r"Fran\c cois", "François"),
        (r"{\v{S}}koda", "Škoda"),
        (r"Pe\~{n}a", "Peña"),
        (r"Erd\H{o}s", "Erdős"),
        (r"G\`{e}nes", "Gènes"),
        (r"H\^{o}tel", "Hôtel"),
        (r"{\o}stergaard", "østergaard"),
        (r"Stra{\ss}e", "Straße"),
        (r"{\aa}se", "åse"),
        (r"{\L}{\'o}d{\'z}", "Łódź"),
        (r"pages 1--10", "pages 1\N{EN DASH}10"),
        (r"a---b", "a\N{EM DASH}b"),
        (r"A~B", "A B"),
        (r"Smith \& Sons", "Smith & Sons"),
        (r"{A} synthetic {Study}", "A synthetic Study"),
    ],
)
def test_latex_accents_and_specials_decode_to_unicode(latex: str, text: str) -> None:
    assert decode_latex(latex) == text


# Names -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "names"),
    [
        ("Doe, Jane", [BibName("Jane", "", "Doe")]),
        ("Jane Doe", [BibName("Jane", "", "Doe")]),
        ("van der Berg, Pieter", [BibName("Pieter", "van der", "Berg")]),
        ("Pieter van der Berg", [BibName("Pieter", "van der", "Berg")]),
        ("Ana de la Cruz", [BibName("Ana", "de la", "Cruz")]),
        ("de la Cruz, Ana", [BibName("Ana", "de la", "Cruz")]),
        ("Ludwig van Beethoven", [BibName("Ludwig", "van", "Beethoven")]),
        ("Doe, Jr, John", [BibName("John", "", "Doe", "Jr")]),
        ("{World Health Organization}", [BibName("", "", "World Health Organization")]),
        (r"M{\"u}ller, J{\"o}rg", [BibName("Jörg", "", "Müller")]),
        (r"Jos{\'e} Garc{\'\i}a", [BibName("José", "", "García")]),
        ("Plato", [BibName("", "", "Plato")]),
        (
            "Doe, Jane and Roe, Richard AND Lee, Ann",
            [BibName("Jane", "", "Doe"), BibName("Richard", "", "Roe"), BibName("Ann", "", "Lee")],
        ),
        (
            "{Barnes and Noble} and Doe, Jane",
            [
                BibName("", "", "Barnes and Noble"),
                BibName("Jane", "", "Doe"),
            ],
        ),
        ("Doe, Jane and others", [BibName("Jane", "", "Doe")]),
    ],
)
def test_names_are_split_on_and_and_read_in_each_form(value: str, names: list[BibName]) -> None:
    assert list(parse_names(value)) == names


# Exports -----------------------------------------------------------------------------------


def test_a_zotero_shaped_export() -> None:
    entries = parse_bibtex(_read("zotero_synthetic.bib"), "zotero_synthetic.bib")
    assert [e.key for e in entries] == [
        "doe_synthetic_2020",
        "roe_synthetic_2021",
        "wu_synthetic_2019",
    ]
    doe, roe, wu = entries
    assert (doe.entry_type, doe.line) == ("article", 2)
    assert doe.title == "A synthetic study of method A"
    assert doe.identifier == "doi:10.0000/synthetic-a"
    assert doe.year == 2020
    assert [a.family for a in doe.authors] == ["Doe", "Berg", "Müller"]
    assert doe.authors[1].particle == "van der"
    assert doe.fields["month"] == "January"
    assert roe.identifier == "arxiv:2101.00001"
    assert [a.family for a in roe.authors] == ["Roe", "Cruz"]
    assert wu.identifier == "pmid:00000001"
    assert wu.year == 2019
    assert [a.family for a in wu.authors] == ["Wu", "García", "François", "Škoda"]


def test_a_google_scholar_shaped_export() -> None:
    entries = parse_bibtex(_read("scholar_synthetic.bib"), "scholar_synthetic.bib")
    doe, roe, lee = entries
    # Scholar gives no DOI; the reference has no identifier and fails existence.
    assert doe.identifier is None
    assert [a.family for a in doe.authors] == ["Doe", "Berg"]
    # The arXiv id of a preprint is in the journal field.
    assert roe.identifier == "arxiv:2101.00001"
    assert [(a.given, a.particle, a.family) for a in lee.authors] == [
        ("Jane", "", "Lee"),
        ("Hugo", "de la", "Fontaine"),
        ("", "", "Synthetic Consortium"),
    ]


def test_malformed_entries_are_reported_by_line() -> None:
    with pytest.raises(BibTeXError) as raised:
        parse_bibtex(_read("malformed_synthetic.bib"), "malformed_synthetic.bib")
    assert issubclass(BibTeXError, UtuxError)
    message = str(raised.value)
    assert "malformed_synthetic.bib:8" in message
    assert "missing_equals_2021" in message
    assert "malformed_synthetic.bib:14" in message
    assert "notamacro" in message
    assert "malformed_synthetic.bib:24" in message
    assert "unbalanced_2024" in message
    # The good entries are not named as problems.
    assert "good_one_2020" not in message
    assert "good_two_2023" not in message


def test_strings_concatenation_comments_preamble_and_parentheses() -> None:
    text = (
        '@string{jsr = "Journal of Synthetic Results"}\n'
        "@comment{anything at all {even braces}}\n"
        '@preamble{"\\newcommand{\\x}{y}"}\n'
        "Free text between entries is a comment.\n"
        '@article(doe2020, journal = jsr # ", Series B", title = "Method {A}",\n'
        "  author = {Doe, Jane}, year = 2020)\n"
    )
    (entry,) = parse_bibtex(text, "x.bib")
    assert entry.fields["journal"] == "Journal of Synthetic Results, Series B"
    assert entry.title == "Method A"
    assert entry.year == 2020
    assert entry.line == 5


def test_a_duplicate_key_is_malformed() -> None:
    text = "@article{a, title = {One}}\n@article{a, title = {Two}}\n"
    with pytest.raises(BibTeXError, match=r"x\.bib:2.*duplicate"):
        parse_bibtex(text, "x.bib")


def test_a_doi_url_gives_the_doi() -> None:
    text = "@article{a, title = {T}, url = {https://doi.org/10.0000/Synthetic-B}}\n"
    (entry,) = parse_bibtex(text, "x.bib")
    assert entry.identifier == "doi:10.0000/Synthetic-B"


def test_the_reference_for_the_existence_check() -> None:
    (_, _, wu) = parse_bibtex(_read("zotero_synthetic.bib"), "zotero_synthetic.bib")
    (doe, _, _) = parse_bibtex(_read("zotero_synthetic.bib"), "zotero_synthetic.bib")
    assert reference_of(doe) == Reference(
        key="doe_synthetic_2020",
        identifier="doi:10.0000/synthetic-a",
        title="A synthetic study of method A",
        first_author_family="Doe",
        year=2020,
    )
    assert reference_of(wu).first_author_family == "Wu"
    # The family name, without its particle, is what the service's name must contain.
    text = "@article{b, author = {van der Berg, Pieter}, title = {T}, year = 2020}\n"
    (berg,) = parse_bibtex(text, "x.bib")
    assert reference_of(berg).first_author_family == "Berg"
