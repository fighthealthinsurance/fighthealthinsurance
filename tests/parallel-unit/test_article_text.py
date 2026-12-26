"""Reading a published article's text, and printing it (article_text.py)."""

import pytest

from fighthealthinsurance import article_text
from fighthealthinsurance.article_text import (
    is_page_source,
    pmc_article_text,
    printable,
)


def _body(inner: str) -> str:
    xml = (
        '<pmc-articleset><article xmlns:mml="http://www.w3.org/1998/Math/MathML">'
        f"<front/><body>{inner}</body></article></pmc-articleset>"
    )
    return pmc_article_text(xml.encode(), 10_000)


class TestPmcArticleText:
    def test_headings_and_paragraphs_are_apart_and_each_on_one_line(self):
        text = _body(
            "<sec><title>Results</title><p>Fewer\n  <italic>infections</italic> "
            "were seen.</p><p>No harm.</p></sec>"
        )
        assert text == "Results\n\nFewer infections were seen.\n\nNo harm."

    def test_a_list_inside_a_paragraph_is_a_paragraph_an_item(self):
        text = _body(
            "<p>Two groups:<list><list-item><label>1</label><p>treated</p></list-item>"
            "<list-item><label>2</label><p>control</p></list-item></list>followed up.</p>"
        )
        assert text == "Two groups:\n\ntreated\n\ncontrol\n\nfollowed up."

    @pytest.mark.parametrize(
        "raised,expected",
        [
            ('patients<sup><xref ref-type="bibr">12</xref></sup>.', "patients[12]."),
            ('patients<xref ref-type="bibr"><sup>12</sup></xref>.', "patients[12]."),
            ("5 × 10<sup>9</sup>/L", "5 × 10^9/L"),
            ("HbA<sub>1c</sub>", "HbA1c"),
        ],
    )
    def test_a_raised_number_does_not_join_the_one_before_it(self, raised, expected):
        assert _body(f"<p>{raised}</p>") == expected

    def test_tables_and_figures_are_left_out(self):
        text = _body(
            "<p>Before.</p><table-wrap><table><tr><td>1</td><td>2</td></tr></table>"
            "</table-wrap><fig><caption><p>Figure text</p></caption></fig><p>After.</p>"
        )
        assert text == "Before.\n\nAfter."

    def test_a_formula_is_named_rather_than_run_together(self):
        text = _body(
            "<p>Risk was <inline-formula><mml:math><mml:mn>1</mml:mn><mml:mn>2"
            "</mml:mn></mml:math></inline-formula> overall.</p>"
        )
        assert text == "Risk was [formula] overall."

    def test_text_stops_at_the_character_cap(self):
        xml = b"<a><article><body><p>abcdefgh</p></body></article></a>"
        assert pmc_article_text(xml, 5) == "abcde"

    @pytest.mark.parametrize(
        "xml",
        [
            b"<pmc-articleset><article><front/></article></pmc-articleset>",
            b'<pmc-articleset><error id="9">not available</error></pmc-articleset>',
            b'{"error":"API rate limit exceeded"}',
            b"",
        ],
    )
    def test_no_article_body_gives_no_text(self, xml):
        assert pmc_article_text(xml, 100) == ""


@pytest.mark.parametrize(
    "text,expected",
    [
        ("<!DOCTYPE html><html>", True),
        ("\n  <html lang='en'>", True),
        ("\ufeff<?xml version='1.0'?>", True),
        ("<!-- a page --><head>", True),
        ("Background: p < 0.05 in <b>both</b> arms", False),
        ("< 5% of patients relapsed", False),
        ("<LOD (below the limit of detection) in both groups", False),
        ("<LOD at baseline, and IgG >5 at week 12", False),
        ('<div class="page"><p>Sign in</p></div>', True),
        ("", False),
        (None, False),
    ],
)
def test_page_source_is_told_from_prose(text, expected):
    assert is_page_source(text) is expected


class TestPrintable:
    @pytest.mark.parametrize(
        "text,expected",
        [
            ("BMI ≥ 35, HbA1c ≤ 7%", "BMI >= 35, HbA1c <= 7%"),
            ("p ≠ 0, ∼40 patients, −3.2 kg", "p not equal to 0, ~40 patients, -3.2 kg"),
            ("TNF-α, IFN-γ, ΔG, 5 μg", "TNF-alpha, IFN-gamma, DeltaG, 5 µg"),
            ("10⁻³ and 10⁹ but m²", "10^-3 and 10^9 but m²"),
            ("CO₂ and ﬁbrosis", "CO2 and fibrosis"),
            ("5\u2009mg\u200b", "5 mg"),
            ("Muñoz, Łukasz, Ștefan", "Muñoz, Łukasz, Stefan"),
            ("one\n\ntwo", "one\n\ntwo"),
            (None, ""),
        ],
    )
    def test_characters_are_spelled_as_a_reader_expects(self, text, expected):
        assert printable(text) == expected

    def test_a_character_with_no_spelling_is_marked_rather_than_dropped(self):
        assert printable("a 中 b") == "a [?] b"

    def test_every_spelling_is_itself_printable(self):
        spellings = "".join(article_text._SPELLED.values())
        assert printable(spellings) == spellings
