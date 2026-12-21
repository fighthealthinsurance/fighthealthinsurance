"""Private equity in health care: published estimates and Medicare's ownership files.

One of the number pages, in Denial Watch's style. Every estimate sits beside
what it counts, a label for the kind of source and how sure it is. The
Medicare counts come from static/private_equity.json; these tests tie the
page's copy to that bundle and to its Sources and method.
"""

import json
import re
from pathlib import Path

from bs4 import BeautifulSoup
from django.test import Client, TestCase
from django.urls import reverse

ROOT = Path(__file__).resolve().parents[2]
BUNDLE = json.loads((ROOT / "fighthealthinsurance" / "static" / "private_equity.json").read_text())
KINDS = ("Official", "Self-reported", "Government estimate", "Study", "Survey", "Tracker", "Industry")
SURE = ("High", "Medium", "Low")
LABEL = re.compile(rf"^\(?(?:{'|'.join(KINDS)})(?:, [A-Z][A-Za-z' ]+)*, \d{{4}}")


def _text(node) -> str:
    return re.sub(r"\s+", " ", node.get_text(" ", strip=True)).strip()


class PrivateEquityPageTest(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        response = Client().get(reverse("private-equity"))
        cls.status = response.status_code
        cls.html = response.content.decode()
        cls.soup = BeautifulSoup(cls.html, "html.parser")

    def test_renders_at_its_address(self):
        self.assertEqual(reverse("private-equity"), "/private-equity-in-health-care")
        self.assertEqual(self.status, 200)

    def test_sits_on_the_wide_column_in_denial_watchs_style(self):
        self.assertIn('<div class="fhi-page-wide dw">', self.html)

    def test_no_em_dashes(self):
        self.assertNotIn("\u2014", _text(self.soup.find(class_="dw")))

    def test_the_key_explains_every_label_and_rating(self):
        labels = _text(self.soup.find(id="pe-labels"))
        for kind in KINDS:
            self.assertIn(f"{kind}:", labels)
        sure = _text(self.soup.find(id="pe-sure"))
        for level in SURE:
            self.assertIn(f"{level}:", sure)

    def test_every_tile_has_a_label(self):
        tiles = self.soup.select("#pe-numbers .dw-stat")
        self.assertEqual(len(tiles), 4)
        for tile in tiles:
            note = _text(tile.find("p", class_="dw-note"))
            self.assertRegex(note, LABEL, tile.get("id"))

    def test_every_estimate_row_says_what_it_counts_its_source_and_how_sure(self):
        rows = self.soup.select("#how-much-table tbody tr")
        self.assertGreaterEqual(len(rows), 10)
        for row in rows:
            cells = row.find_all(["th", "td"])
            self.assertEqual(len(cells), 5, row.get("id"))
            self.assertTrue(_text(cells[2]), row.get("id"))
            self.assertRegex(_text(cells[3]), LABEL, row.get("id"))
            self.assertIn(_text(cells[4]), SURE, row.get("id"))

    def test_every_research_finding_has_a_label(self):
        for item in self.soup.select("#research-consistent li, #research-mixed li"):
            notes = [_text(n) for n in item.select("span.dw-note")]
            self.assertEqual(len(notes), 1, item.get("id"))
            self.assertRegex(notes[0], LABEL, item.get("id"))

    def test_both_hospital_estimates_show_and_the_gap_is_explained(self):
        table = _text(self.soup.find(id="how-much-table"))
        self.assertIn("3.5%", table)
        self.assertIn("11.9%", table)
        why = _text(self.soup.find(id="why-two-hospital-numbers"))
        self.assertIn("advocacy group", why)
        self.assertIn("trade group partly funded", why)

    def test_the_trade_groups_view_is_on_the_page(self):
        self.assertIn("American Investment Council", _text(self.soup.find(id="industry-view")))


class PrivateEquityMedicareFilesTest(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.soup = BeautifulSoup(Client().get(reverse("private-equity")).content.decode(), "html.parser")

    def test_each_kind_of_provider_matches_the_bundle(self):
        for setting in BUNDLE["settings"]:
            us = setting["us"]
            row = _text(self.soup.find(id=f"files-{setting['key']}"))
            self.assertIn(setting["label"], row)
            self.assertIn(f"{us['providers']:,}", row)
            self.assertIn(f"{round(100 * us['for_profit'] / us['providers'])}%", row)
            self.assertIn(f"{us['pe_reported']:,}", row)

    def test_the_reported_columns_are_labeled_as_a_floor(self):
        foot = _text(self.soup.select_one("#medicare-files-table tfoot"))
        self.assertEqual(foot.count("Official, high"), 2)
        self.assertEqual(foot.count("Self-reported, low: at least this many"), 2)

    def test_the_comparison_sentence_uses_the_bundles_hospital_count(self):
        hospitals = next(s for s in BUNDLE["settings"] if s["key"] == "hospitals")
        note = _text(self.soup.find(id="medicare-files").select("p.dw-note")[0])
        self.assertIn(f"The {hospitals['us']['pe_reported']} hospitals here compare with 561", note)

    def test_every_state_has_a_row_matching_the_bundle(self):
        rows = self.soup.select("#by-state-table tbody tr")
        self.assertEqual(len(rows), 51)
        texas = [_text(c) for c in self.soup.find(id="state-TX").find_all("td")]
        expected = []
        for setting in BUNDLE["settings"]:
            c = setting["by_state"]["TX"]
            expected += [f"{c['providers']:,}", f"{round(100 * c['for_profit'] / c['providers'])}%", f"{c['pe_reported']:,}"]
        self.assertEqual(texas, expected)

    def test_a_zero_is_explained(self):
        self.assertIn("A zero means no provider reported one", _text(self.soup.find(id="by-state-details")))


class PrivateEquityBundleTest(TestCase):
    def test_state_counts_add_up_to_the_states_and_dc_total(self):
        for setting in BUNDLE["settings"]:
            for field in ("providers", "for_profit", "pe_reported", "reit_reported"):
                total = sum(c[field] for c in setting["by_state"].values())
                self.assertEqual(total, setting["states_and_dc"][field], (setting["key"], field))

    def test_each_file_is_named_with_its_checksum(self):
        self.assertEqual(len(BUNDLE["sources"]), 8)
        for source in BUNDLE["sources"]:
            self.assertRegex(source["sha256"], r"^[0-9a-f]{64}$")


class PrivateEquitySourcesTest(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.soup = BeautifulSoup(Client().get(reverse("private-equity")).content.decode(), "html.parser")

    def test_each_section_links_to_its_method_and_back(self):
        for section in ("how-much", "medicare-files", "research"):
            self.assertIsNotNone(self.soup.find(id=section).find("a", href=f"#method-{section}"), section)
            self.assertIsNotNone(self.soup.find(id=f"method-{section}").find("a", href=f"#{section}"), section)

    def test_every_estimate_rows_source_is_linked_in_the_method(self):
        method = _text(self.soup.find(id="method-how-much"))
        for name in ("Naslund", "Private Equity Stakeholder Project", "GAO", "MedPAC", "Bhaumik", "Braun", "Cai", "American Medical Association", "Nasseh", "Zhu", "Borsa", "Journal of Urgent Care Medicine"):
            self.assertIn(name, method)

    def test_the_method_discloses_who_funded_or_made_the_hospital_numbers(self):
        method = _text(self.soup.find(id="method-how-much"))
        self.assertIn("partial support from the American Investment Council", method)
        self.assertIn("calls its numbers an approximation", method)

    def test_outside_links_are_https(self):
        for a in self.soup.find(class_="dw").find_all("a", href=True):
            if not a["href"].startswith(("#", "/")):
                self.assertTrue(a["href"].startswith("https://"), a["href"])

    def test_it_closes_with_the_general_information_note(self):
        self.assertIn("general information, not legal, medical or financial advice", _text(self.soup.find(id="sources-details")))
