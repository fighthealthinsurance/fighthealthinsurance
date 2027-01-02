"""The health history page takes medical records as a file, like the denial
letter on the page before it: read on the device, put in the box as text.

static/js/docx_text.ts reads the Word files and static/js/personal_details.ts
takes the person's details out of the text. Both are compiled with the repo's own tsc and run in node; skipped, not silently
passed, where node or the front-end toolchain is not installed.
"""

import base64
import io
import json
import os
import pathlib
import subprocess
import zipfile

from bs4 import BeautifulSoup
from django.template.loader import render_to_string
from django.test import SimpleTestCase

import pytest

from fighthealthinsurance.forms import HealthHistory
from tests.parallel.test_entity_fetcher_behaviour import NODE, needs_node
from tests.parallel.test_scrub_whole_words_behaviour import compile_typescript

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
JS = REPO_ROOT / "fighthealthinsurance" / "static" / "js"
DRIVER = REPO_ROOT / "tests" / "js" / "word_and_details_behaviour.cjs"

KNOWN = ["Ann", "Doe", "12 Sample St", "ann@example.com", None, ""]

# (text, what is left of it)
TAKEN_OUT = [
    ("Ann Doe was seen today", "[removed] was seen today"),
    ("AnnDoe, chart copy", "[removed], chart copy"),
    ("Lives at 12 Sample Street", "Lives at [removed]"),
    ("Contact ann@example.com", "Contact [removed]"),
    ("MRN: 00123456", "MRN: [removed]"),
    ("Medical Record Number 12-3456", "Medical Record Number [removed]"),
    ("DOB: 01/02/1980", "DOB: [removed]"),
    ("Date of Birth January 2, 1980", "Date of Birth [removed]"),
    ("SSN 123 45 6789", "SSN [removed]"),
    ("on file as 123-45-6789", "on file as [removed]"),
]
LEFT_ALONE = [
    "The patient reports daily pain. Patient denies fever.",
    "Annual exam on 01/02/2025",
    "Hemoglobin A1c 9.1 on 2025-03-04",
    "Tried sumatriptan 50 mg, 2019-2021",
    "MRN not recorded",
    "CPT 70553, ICD-10 G43.709",
]


W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
MC = 'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"'


def word_file(body: str, name: str = "word/document.xml", rels: str = "") -> bytes:
    made = io.BytesIO()
    with zipfile.ZipFile(made, "w", zipfile.ZIP_DEFLATED) as archive:
        if rels:
            archive.writestr("_rels/.rels", rels)
        archive.writestr(
            name,
            f'<?xml version="1.0"?><w:document {W} {MC}><w:body>{body}'
            "</w:body></w:document>",
        )
    return made.getvalue()


def _p(text: str) -> str:
    return f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>"


_BOX = "<w:txbxContent>" + _p("In the box") + "</w:txbxContent>"

WORD_FILES = {
    "paragraphs and entities": (
        word_file(_p("A1c &lt; 7 &amp; stable&#8212;ok") + "<w:p/>" + _p("Next")),
        "A1c < 7 & stable\u2014ok\n\nNext",
    ),
    "tabs and breaks, not tab stops": (
        word_file(
            '<w:p><w:pPr><w:tabs><w:tab w:val="left"/></w:tabs></w:pPr>'
            '<w:r><w:t xml:space="preserve">Drug </w:t><w:tab/><w:t>Dose</w:t>'
            "<w:br/><w:t>Max</w:t></w:r></w:p>"
        ),
        "Drug \tDose\nMax",
    ),
    "a tracked change": (
        word_file(
            "<w:p><w:del><w:r><w:delText>gone</w:delText></w:r></w:del>"
            "<w:moveFrom><w:r><w:t>moved</w:t></w:r></w:moveFrom>"
            "<w:ins><w:r><w:t>kept</w:t></w:r></w:ins></w:p>"
        ),
        "kept",
    ),
    "a text box saved twice": (
        word_file(
            "<w:p><w:r><mc:AlternateContent>"
            f'<mc:Choice Requires="wps">{_BOX}</mc:Choice>'
            f"<mc:Fallback>{_BOX}</mc:Fallback>"
            "</mc:AlternateContent></w:r></w:p>" + _p("After")
        ),
        "In the box\n\nAfter",
    ),
    "a body under another name": (
        word_file(
            _p("Found"),
            name="word/document2.xml",
            rels='<Relationships><Relationship Id="r1" Type="http://schemas.'
            "openxmlformats.org/officeDocument/2006/relationships/"
            'officeDocument" Target="word/document2.xml"/></Relationships>',
        ),
        "Found",
    ),
    "not a zip": (b"nope" * 50, None),
    "a zip with no body": (word_file("", name="other.xml"), None),
}


@pytest.fixture(scope="module")
def results(tmp_path_factory) -> dict:
    # Inside the front-end folder's reach, so the compiled module finds fflate.
    out = tmp_path_factory.mktemp("word-and-details")
    compile_typescript(
        out, [JS / "docx_text.ts", JS / "personal_details.ts"], cwd=JS
    )
    texts = [text for text, _ in TAKEN_OUT] + LEFT_ALONE
    done = subprocess.run(
        [NODE, str(DRIVER), str(out)],
        input=json.dumps(
            {
                "word": [
                    base64.b64encode(made).decode() for made, _ in WORD_FILES.values()
                ],
                "details": [[text, KNOWN] for text in texts],
            }
        ),
        capture_output=True,
        text=True,
        timeout=60,
        env=dict(os.environ, NODE_PATH=str(JS / "node_modules")),
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


@needs_node
def test_personal_details_come_out_and_the_medicine_stays(results):
    assert results["details"] == [left for _, left in TAKEN_OUT] + LEFT_ALONE


@needs_node
def test_word_files_are_read_on_the_device(results):
    read = dict(zip(WORD_FILES, results["word"], strict=True))
    assert read == {name: text for name, (_, text) in WORD_FILES.items()}


class TheHealthHistoryBoxTakesAFileTest(SimpleTestCase):
    def setUp(self):
        self.soup = BeautifulSoup(
            render_to_string("health_history.html", {"form": HealthHistory()}),
            "html.parser",
        )
        self.input = self.soup.find("input", attrs={"type": "file"})

    def test_the_file_button_shares_a_drop_box_with_the_history(self):
        box = self.input.find_parent(attrs={"data-file-drop": True})
        self.assertIsNotNone(box)
        self.assertIsNotNone(box.find("textarea", id="health_history"))

    def test_the_file_is_never_sent_with_the_form(self):
        self.assertFalse(self.input.has_attr("name"))

    def test_the_script_that_reads_it_is_loaded(self):
        sources = [tag.get("src", "") for tag in self.soup.find_all("script")]
        self.assertTrue(any("health_history.bundle.js" in src for src in sources))

    def test_there_is_a_place_to_say_how_the_reading_went(self):
        self.assertEqual(self.soup.find(id="records_status")["role"], "status")

    def test_it_has_the_scan_pages_scrub_button(self):
        self.assertEqual(
            self.soup.find("button", id="scrub-2").get_text(strip=True),
            "Remove personal details",
        )

    def test_the_picker_offers_word_files(self):
        self.assertIn(".docx", self.input["accept"])
