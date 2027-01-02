"""The health history page takes medical records as a file, like the denial
letter on the page before it: read on the device, put in the box as text.

static/js/record_details.ts takes the person's details out of that text. It is
compiled with the repo's own tsc and run in node; skipped, not silently
passed, where node or the front-end toolchain is not installed.
"""

import json
import pathlib
import subprocess

from bs4 import BeautifulSoup
from django.template.loader import render_to_string
from django.test import SimpleTestCase

import pytest

from fighthealthinsurance.forms import HealthHistory
from tests.parallel.test_entity_fetcher_behaviour import (
    NODE,
    SHIP_LIB,
    SHIP_TARGET,
    TSC,
    needs_node,
)

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
JS = REPO_ROOT / "fighthealthinsurance" / "static" / "js"
DRIVER = REPO_ROOT / "tests" / "js" / "record_details_behaviour.cjs"

KNOWN = ["Ann", "Doe", "12 Sample St", "ann@example.com", None, ""]

# (text, what is left of it)
TAKEN_OUT = [
    ("Ann Doe was seen today", "[removed] [removed] was seen today"),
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
    "Annual exam on 01/02/2025",
    "Hemoglobin A1c 9.1 on 2025-03-04",
    "Tried sumatriptan 50 mg, 2019-2021",
    "MRN not recorded",
    "CPT 70553, ICD-10 G43.709",
]


@needs_node
def test_personal_details_come_out_and_the_medicine_stays(tmp_path):
    compiled = subprocess.run(
        [
            str(TSC),
            str(JS / "record_details.ts"),
            "--outDir",
            str(tmp_path),
            "--module",
            "commonjs",
            "--target",
            SHIP_TARGET,
            "--lib",
            SHIP_LIB,
            "--skipLibCheck",
        ],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert compiled.returncode == 0, compiled.stdout + compiled.stderr
    texts = [text for text, _ in TAKEN_OUT] + LEFT_ALONE
    done = subprocess.run(
        [NODE, str(DRIVER), str(tmp_path / "record_details.js")],
        input=json.dumps([[text, KNOWN] for text in texts]),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == [left for _, left in TAKEN_OUT] + LEFT_ALONE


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
