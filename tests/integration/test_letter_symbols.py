"""A symbol typed in a letter is printed in its PDF. pandoc's default font has
no "≥", "μ" or "☐", and a letter that loses one can say something else: "BMI ≥
35" used to print as "BMI 35"."""

import asyncio
import os
import shutil
import subprocess

import pytest
from pypdf import PdfReader

from fighthealthinsurance.common_view_logic import AppealAssemblyHelper
from fighthealthinsurance.fax_utils import FlexibleFaxMagic
from fighthealthinsurance.utils import PANDOC_SYMBOL_FONT
from tests.conftest import skip_if_pandoc_cannot_make_pdf

SENTENCES = (
    "The policy covers a BMI ≥ 35.",
    "My HbA1c was ≤ 7% on 5 μg.",
    "TNF-α and β-blockers failed.",
    "About ⅔ of the dose, x ≠ y.",
    "☐ Expedited ☑ Standard",
    "Жанна Łukasz Ωmega",
)


def _missing_tools() -> str:
    """What this machine lacks to print these symbols, or "". CI installs it
    all, so there a missing part fails the tests."""
    if os.environ.get("CI"):
        return ""
    for tool in ("pandoc", "xelatex", "fc-list"):
        if shutil.which(tool) is None:
            return f"{tool} is not installed"
    fonts = subprocess.run(
        ["fc-list", PANDOC_SYMBOL_FONT], capture_output=True, text=True
    )
    return "" if fonts.stdout.strip() else f"no {PANDOC_SYMBOL_FONT} font"


# The shared guard passes with pdflatex alone, which cannot print these symbols,
# so the tools and font they need are checked as well.
pytestmark = [
    skip_if_pandoc_cannot_make_pdf,
    pytest.mark.skipif(bool(_missing_tools()), reason=_missing_tools()),
]


def _printed(pdf_path: str) -> str:
    text = " ".join(page.extract_text() for page in PdfReader(pdf_path).pages)
    return " ".join(text.split())


@pytest.fixture
def letter(tmp_path):
    path = tmp_path / "letter.txt"
    path.write_text("\n\n".join(SENTENCES), encoding="utf-8")
    return str(path)


def test_an_appeal_letter_prints_its_symbols(letter):
    printed = _printed(asyncio.run(AppealAssemblyHelper()._convert_input(letter)))
    assert [s for s in SENTENCES if s not in printed] == []


def test_a_faxed_letter_prints_its_symbols(letter, tmp_path):
    (sent,) = asyncio.run(
        FlexibleFaxMagic([]).assemble_outputs("Header", "", [letter], str(tmp_path))
    )
    printed = _printed(sent)
    assert [s for s in SENTENCES if s not in printed] == []


def test_a_cover_page_prints_its_symbols(tmp_path):
    cover = tmp_path / "cover.html"
    cover.write_text(
        '<html><head><meta charset="utf-8"></head>'
        "<body><p>Appeal for a BMI ≥ 35, μg</p></body></html>",
        encoding="utf-8",
    )
    printed = _printed(asyncio.run(AppealAssemblyHelper()._convert_input(str(cover))))
    assert "Appeal for a BMI ≥ 35, μg" in printed
