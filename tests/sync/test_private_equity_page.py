"""Private equity in health care: published estimates and Medicare's ownership files.

One of the number pages, in Denial Watch's style. Every estimate sits beside
what it counts, a label for the kind of source and how sure it is. The
Medicare counts come from static/private_equity.json; these tests tie the
page's copy to that bundle and to its Sources and method.
"""

import csv
import importlib.util
import json
import re
import tempfile
from pathlib import Path

from bs4 import BeautifulSoup
from django.test import Client, TestCase
from django.urls import reverse

ROOT = Path(__file__).resolve().parents[2]
BUNDLE = json.loads((ROOT / "fighthealthinsurance" / "static" / "private_equity.json").read_text())
KINDS = ("Official", "Self-reported", "Government estimate", "Government report", "Study", "Survey", "Tracker", "Industry")
SURE = ("High", "Medium", "Low")
LABEL = re.compile(rf"^\(?(?:{'|'.join(KINDS)})(?:, [A-Z][A-Za-z' ]+)*, \d{{4}}")


def _text(node) -> str:
    return re.sub(r"\s+", " ", node.get_text(" ", strip=True)).strip()


def _label(node) -> str:
    """Text of a source label, with the spaces a link adds taken back out."""
    return re.sub(r"\s+([;),])", r"\1", re.sub(r"\(\s+", "(", _text(node)))


def _pct(part: int, whole: int) -> str:
    return f"{round(100 * part / whole)}%" if whole else ""


def _cells(counts: dict) -> list[str]:
    """A state's three cells for one kind of provider, as the page prints them."""
    n = counts["providers"]
    return [f"{n:,}", _pct(counts["for_profit"], n), f"{counts['pe_reported']:,}"]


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
            self.assertRegex(note, r"How sure: (high|medium|low)$", tile.get("id"))
            self.assertRegex(_text(tile), r"\b20\d\d\b", tile.get("id"))

    def test_the_hospital_tile_is_one_estimate_not_a_range(self):
        tile = self.soup.find(id="stat-hospitals")
        self.assertEqual(_text(tile.find("b", class_="dw-num")), "3.5%")
        self.assertNotIn(" to 12%", _text(tile))

    def test_the_emergency_figure_gives_both_of_its_years(self):
        for node in (self.soup.find(id="stat-er"), self.soup.find(id="row-er")):
            text = _text(node)
            self.assertIn("2024", text)
            self.assertIn("2021", text)

    def test_the_key_points_come_before_the_detail_and_link_to_what_to_check(self):
        points = self.soup.find(id="key-points")
        self.assertEqual(len(points.select("#key-points-list > li")), 5)
        self.assertIsNotNone(points.find("a", href="#act"))
        html = self.html
        self.assertLess(html.index('id="key-points"'), html.index('id="how-much"'))

    def test_every_estimate_row_says_what_it_counts_its_source_and_how_sure(self):
        rows = self.soup.select("#how-much-table tbody tr")
        self.assertGreaterEqual(len(rows), 10)
        for row in rows:
            cells = row.find_all(["th", "td"])
            self.assertEqual(len(cells), 5, row.get("id"))
            self.assertTrue(_text(cells[2]), row.get("id"))
            self.assertRegex(_text(cells[3]), LABEL, row.get("id"))
            # The rating, then the reason for it.
            rating, _, reason = _text(cells[4]).partition(".")
            self.assertIn(rating, SURE, row.get("id"))
            self.assertGreater(len(reason.strip()), 10, row.get("id"))

    def test_every_bar_in_the_estimates_chart_matches_its_table_row(self):
        bars = self.soup.select("#how-much-chart .dw-bar")
        rows = self.soup.select("#how-much-table tbody tr")
        self.assertEqual({b["data-row"] for b in bars}, {r["id"] for r in rows})
        self.assertEqual(len(bars), len(rows))
        for b in bars:
            row = self.soup.find(id=b["data-row"])
            value = _text(b.find(class_="dw-bar-value"))
            number = float(re.search(r"[\d.]+", value).group())
            self.assertIn(value.removeprefix("About "), _text(row.find_all("td")[0]).replace(" ", ""), b["data-row"])
            width = float(re.search(r"width:([\d.]+)%", b.find(class_="dw-bar-fill")["style"]).group(1))
            self.assertAlmostEqual(width, number / 30 * 100, delta=0.06, msg=b["data-row"])
            # Hatched bars are the rows rated low, and only those.
            low = _text(row.find_all("td")[3]).startswith("Low")
            self.assertEqual("pe-low" in b["class"], low, b["data-row"])

    def test_every_bar_in_the_research_chart_points_at_a_finding_that_states_it(self):
        bars = self.soup.select("#research-chart .dw-bar")
        self.assertEqual(len(bars), 6)
        for b in bars:
            finding = _text(self.soup.find(id=b["data-row"]))
            number = re.search(r"\d+", _text(b.find(class_="dw-bar-value"))).group()
            self.assertIn(f"{number}%", finding, b["data-row"])
            width = float(re.search(r"width:([\d.]+)%", b.find(class_="dw-bar-fill")["style"]).group(1))
            self.assertAlmostEqual(width, int(number) / 30 * 100, delta=0.06, msg=b["data-row"])

    def test_every_research_finding_has_a_label(self):
        for item in self.soup.select("#research-consistent li, #research-mixed li"):
            notes = [_label(n) for n in item.select("span.dw-note")]
            self.assertEqual(len(notes), 1, item.get("id"))
            self.assertRegex(notes[0], LABEL, item.get("id"))
            # Each label links straight to its source.
            self.assertTrue(item.select('span.dw-note a[href^="https://"]'), item.get("id"))

    def test_the_federal_report_is_labeled_as_a_report_and_sourced(self):
        self.assertIn("(Government report, HHS, 2025)", _label(self.soup.find(id="federal-report")))
        self.assertIsNotNone(self.soup.find(id="method-research").find("a", href=re.compile(r"hhs-consolidation")))

    def test_the_laws_section_keeps_to_private_equity_and_points_at_the_rest(self):
        section = self.soup.find(id="states")
        self.assertEqual([li["id"] for li in section.select("li")], ["states-name-pe", "states-others", "states-maine", "states-control", "states-federal"])
        self.assertEqual(section.find(id="states-more").find("a")["href"], reverse("who-owns-care") + "#states")
        self.assertIsNotNone(self.soup.find(id="method-states"))

    def test_what_to_check_is_set_out_by_kind_of_care(self):
        for card in ("act-nursing-home", "act-hospice", "act-home-health", "act-hospital", "act-practice", "act-ask", "act-bills", "act-report"):
            self.assertIsNotNone(self.soup.find(id=card), card)
        self.assertIn("go to the nearest emergency room", _text(self.soup.find(id="act-hospital")))
        self.assertEqual(len(self.soup.select("#act-ask ol > li")), 3)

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

    def test_each_kind_of_provider_matches_the_bundle_cell_by_cell(self):
        for setting in BUNDLE["settings"]:
            us = setting["us"]
            row = self.soup.find(id=f"files-{setting['key']}")
            self.assertIn(setting["label"], _text(row.find("th")))
            y, m, d = setting["as_of"].split("-")
            self.assertRegex(_text(row.find("th")), rf"CMS file of [A-Z][a-z]+ {int(d)}, {y}$")
            self.assertEqual(
                [_text(c) for c in row.find_all("td")],
                [
                    f"{us['providers']:,}",
                    _pct(us["for_profit"], us["providers"]),
                    f"{us['kind_not_given']:,}",
                    _pct(us["answered"], us["providers"]),
                    f"{us['pe_reported']:,}",
                    f"{us['reit_reported']:,}",
                ],
                setting["key"],
            )

    def test_the_said_yes_columns_are_never_called_a_full_count_or_a_floor(self):
        foot = _text(self.soup.select_one("#medicare-files-table tfoot"))
        self.assertEqual(foot.count("Official, high"), 3)
        self.assertEqual(foot.count("Self-reported, low"), 3)
        section = _text(self.soup.find(id="medicare-files"))
        self.assertNotIn("at least this many", section)
        self.assertIn("They are incomplete.", section)
        traced = [int(n.replace(",", "")) for n in re.findall(r"\d[\d,]*", _text(self.soup.find(id="said-yes-traced")))]
        # The same providers as the table's said-yes column, less nursing homes, which the lookup leaves out.
        self.assertEqual(traced[0], sum(s["us"]["pe_reported"] for s in BUNDLE["settings"] if s["key"] != "nursing_homes"))
        self.assertEqual(traced[0], sum(traced[1:]))

    def test_the_two_charts_draw_the_bundles_shares(self):
        for chart, field in (("for-profit-chart", "for_profit"), ("answered-chart", "answered")):
            bars = self.soup.select(f"#{chart} .dw-bar")
            self.assertEqual([b["data-s"] for b in bars], [s["key"] for s in BUNDLE["settings"]])
            for b, setting in zip(bars, BUNDLE["settings"]):
                us = setting["us"]
                self.assertEqual(_text(b.find(class_="dw-bar-value")), _pct(us[field], us["providers"]))
                width = float(re.search(r"width:([\d.]+)%", b.find(class_="dw-bar-fill")["style"]).group(1))
                self.assertAlmostEqual(width, 100 * us[field] / us["providers"], delta=0.06)
        said = [_text(b.find(class_="dw-bar-tag")) for b in self.soup.select("#answered-chart .dw-bar")]
        self.assertEqual(said, [f"{s['us']['pe_reported']:,} said yes" for s in BUNDLE["settings"]])

    def test_every_state_row_matches_the_bundle_cell_by_cell(self):
        rows = self.soup.select("#by-state-table tbody tr")
        self.assertEqual(len(rows), 51)
        for abbr in BUNDLE["settings"][0]["by_state"]:
            got = [_text(c) for c in self.soup.find(id=f"state-{abbr}").find_all("td")]
            expected = []
            for setting in BUNDLE["settings"]:
                expected += _cells(setting["by_state"][abbr])
            self.assertEqual(got, expected, abbr)

    def test_every_state_cell_names_its_row_group_and_column_headers(self):
        table = self.soup.find(id="by-state-table")
        self.assertEqual(len(table.find_all("colgroup")), 1 + len(BUNDLE["settings"]))
        ids = {n["id"] for n in table.find_all(id=True)}
        for td in table.select("tbody td"):
            headers = td["headers"]
            self.assertEqual(len(headers), 3)
            self.assertLessEqual(set(headers), ids)

    def test_a_zero_is_explained(self):
        self.assertIn("A zero means no provider said yes", _text(self.soup.find(id="by-state-details")))


class PrivateEquityBundleTest(TestCase):
    def test_state_counts_add_up_to_the_national_count(self):
        for setting in BUNDLE["settings"]:
            for field in ("providers", "for_profit", "government", "kind_not_given", "pe_reported", "reit_reported"):
                total = sum(c[field] for c in setting["by_state"].values())
                self.assertEqual(total, setting["us"][field], (setting["key"], field))

    def test_it_counts_the_same_providers_and_types_as_who_owns_your_care(self):
        owners = {s["key"]: s["us"] for s in json.loads((ROOT / "fighthealthinsurance" / "static" / "owner_types.json").read_text())["settings"]}
        for setting in BUNDLE["settings"]:
            us, other = setting["us"], owners[setting["key"]]
            with self.subTest(kind=setting["key"]):
                self.assertEqual(
                    [us["providers"], us["government"], us["nonprofit"], us["for_profit"], us["kind_not_given"]],
                    [other["providers"], other["government"], other["nonprofit"], other["for_profit"], other["unclear"] + other["not_given"]],
                )

    def test_said_yes_matches_the_providers_we_traced(self):
        for setting in BUNDLE["settings"]:
            if setting["key"] in LOOKUP["counts"]:
                letter = {"hospitals": "H", "hospices": "C", "home_health": "A"}[setting["key"]]
                traced = sum(1 for p in LOOKUP["providers"] if p.get("y") and p["t"] == letter and p["s"] in setting["by_state"])
                self.assertEqual(setting["us"]["pe_reported"], traced, setting["key"])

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
        items = self.soup.select("#method-how-much ol.dw-sources > li")
        for name in ("Naslund", "Private Equity Stakeholder Project", "GAO", "MedPAC", "Bhaumik", "Braun", "Cai", "American Medical Association", "Nasseh", "Zhu", "Borsa", "Journal of Urgent Care Medicine"):
            named = [li for li in items if name in _text(li)]
            self.assertTrue(named, name)
            self.assertTrue(any(li.find("a", href=re.compile("^https://")) for li in named), name)

    def test_the_method_discloses_who_funded_or_made_the_hospital_numbers(self):
        method = _text(self.soup.find(id="method-how-much"))
        self.assertIn("partial support from the American Investment Council", method)
        self.assertIn("calls its numbers an approximation", method)

    def test_the_hospital_study_sizes_match_the_studies_cited(self):
        limits = _text(self.soup.find(id="research-limits"))
        self.assertIn("51 to 73 hospitals", limits)
        self.assertIn("covers 257", limits)
        method = _text(self.soup.find(id="method-research"))
        for size in ("51 hospitals", "67 hospitals", "73 hospitals", "257 hospitals"):
            self.assertIn(size, method)

    def test_the_nursing_home_deaths_study_is_linked_in_the_finding_and_the_method(self):
        study = "https://econpapers.repec.org/article/ouprfinst/v_3a37_3ay_3a2024_3ai_3a4_3ap_3a1029-1077..htm"
        for section in ("find-nursing-homes", "method-research"):
            self.assertIsNotNone(self.soup.find(id=section).find("a", href=study), section)

    def test_outside_links_are_https(self):
        for a in self.soup.find(class_="dw").find_all("a", href=True):
            if not a["href"].startswith(("#", "/", "tel:")):
                self.assertTrue(a["href"].startswith("https://"), a["href"])

    def test_it_closes_with_the_general_information_note(self):
        self.assertIn("general information, not legal, medical or financial advice", _text(self.soup.find(id="sources-details")))


def _builder():
    spec = importlib.util.spec_from_file_location("pe_build_bundle", ROOT / "scripts" / "private_equity" / "build_bundle.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class PrivateEquityBuilderTest(TestCase):
    """The build script, on small made-up files with counts worked out by hand."""

    OWNER_COLS = ["ENROLLMENT ID", "PRIVATE EQUITY COMPANY - OWNER", "REIT - OWNER"]

    def _write(self, folder: Path, name: str, cols: list[str], rows: list[list[str]]) -> Path:
        path = folder / name
        with path.open("w", encoding="latin-1", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(cols)
            writer.writerows(rows)
        return path

    def _tally(self, key: str, enrollments: list[list[str]], owners: list[list[str]], kind_col: str = "PROPRIETARY NONPROFIT") -> dict:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            e = self._write(folder, "e.csv", ["ENROLLMENT ID", "STATE", "CCN", kind_col], enrollments)
            o = self._write(folder, "o.csv", self.OWNER_COLS, owners)
            return _builder().tally(key, o, e)

    def test_a_provider_with_several_owners_counts_once(self):
        got = self._tally(
            "hospices",
            [["E1", "TX", "451000", "P"], ["E2", "TX", "451001", "N"], ["E3", "PR", "401000", "P"], ["E4", "OH", "361000", ""]],
            [
                ["E1", "Y", "N"],
                ["E1", "Y", "Y"],
                ["E1", "N", ""],
                ["E2", "N", "N"],
                ["E3", "", "Y"],
                ["E9", "Y", "Y"],  # no such enrollment: ignored
            ],
        )
        self.assertEqual(
            got["us"],
            # E3 is in Puerto Rico: only the 50 states and D.C. are counted.
            {"providers": 3, "for_profit": 1, "nonprofit": 1, "government": 0, "kind_not_given": 1, "answered": 2, "pe_reported": 1, "reit_reported": 1},
        )
        self.assertEqual(got["by_state"]["TX"]["providers"], 2)
        self.assertEqual(got["by_state"]["TX"]["pe_reported"], 1)
        self.assertEqual(got["by_state"]["OH"]["kind_not_given"], 1)
        self.assertEqual(got["by_state"]["WY"]["providers"], 0)

    def test_hospital_units_with_a_letter_in_their_number_are_left_out(self):
        got = self._tally(
            "hospitals",
            [["E1", "CA", "050001", "N"], ["E2", "CA", "05S001", "N"], ["E3", "CA", "05T001", "P"]],
            [["E1", "N", "N"], ["E2", "Y", "N"]],
            kind_col="PROPRIETARY_NONPROFIT",
        )
        self.assertEqual(got["us"]["providers"], 1)
        self.assertEqual(got["us"]["pe_reported"], 0)
        self.assertEqual(got["us"]["nonprofit"], 1)

    def test_the_same_number_filter_does_not_apply_to_other_kinds(self):
        got = self._tally("nursing_homes", [["E1", "CA", "05A001", "P"]], [])
        self.assertEqual(got["us"]["providers"], 1)

    def test_an_enrollment_listed_twice_with_different_facts_stops_the_build(self):
        with self.assertRaises(SystemExit):
            self._tally("hospices", [["E1", "TX", "451000", "P"], ["E1", "OK", "451000", "P"]], [])

    def test_an_enrollment_listed_twice_with_the_same_facts_counts_once(self):
        got = self._tally("hospices", [["E1", "TX", "451000", "P"], ["E1", "TX", "451000", "P"]], [])
        self.assertEqual(got["us"]["providers"], 1)

    def test_owners_and_enrollments_from_different_releases_stop_the_build(self):
        build = _builder()
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for _, _, owners_prefix, enroll_prefix in build.SETTINGS:
                self._write(folder, f"{owners_prefix}_2026.11.12.csv", self.OWNER_COLS, [])
                self._write(folder, f"{enroll_prefix}_2026.10.12.csv", ["ENROLLMENT ID", "STATE", "CCN", "PROPRIETARY NONPROFIT"], [])
            with self.assertRaises(SystemExit) as raised:
                build.main(["--raw-dir", str(folder), "--out", str(folder / "out.json")])
            self.assertIn("different releases", str(raised.exception))
            self.assertFalse((folder / "out.json").exists())


LOOKUP = json.loads((ROOT / "fighthealthinsurance" / "static" / "private_equity_lookup.json").read_text())


def _lookup_builder():
    import sys

    folder = str(ROOT / "scripts" / "private_equity")
    sys.path.insert(0, folder)
    try:
        spec = importlib.util.spec_from_file_location("pe_build_lookup", Path(folder) / "build_lookup.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path.remove(folder)


class PrivateEquityLookupPageTest(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.soup = BeautifulSoup(Client().get(reverse("private-equity")).content.decode(), "html.parser")

    def test_the_form_points_at_the_bundle_and_lists_every_state(self):
        form = self.soup.find(id="lookup-form")
        self.assertIn("private_equity_lookup.json", form["data-src"])
        self.assertEqual(len(form.select("#lookup-state option")), 52)
        self.assertIn("found no sign", form["data-none"])
        self.assertIn("not a no", form["data-none"])

    def test_a_search_with_no_match_points_to_the_owner_lookup(self):
        form = self.soup.find(id="lookup-form")
        self.assertEqual(form["data-owners"], reverse("who-owns-care") + "#lookup")

    def test_every_field_has_a_label_and_the_status_is_announced(self):
        for field in ("lookup-state", "lookup-kind", "lookup-name"):
            self.assertIsNotNone(self.soup.find("label", attrs={"for": field}), field)
        self.assertEqual(self.soup.find(id="lookup-status")["aria-live"], "polite")

    def test_each_kind_of_sign_is_explained_with_how_sure(self):
        for item in ("lookup-named", "lookup-estimated", "lookup-said-yes", "lookup-research-list", "lookup-history"):
            self.assertRegex(_text(self.soup.find(id=item)), r"How sure: (medium|low)", item)
        self.assertIn("No firm is named", _text(self.soup.find(id="lookup-estimated")))
        self.assertIn("not a no", _text(self.soup.find(id="lookup-none")))
        # The page says what research found, never that we skipped it.
        page = _text(self.soup)
        for phrase in ("haven't checked", "haven't confirmed", "haven't read", "didn't check", "could not verify"):
            self.assertNotIn(phrase, page, phrase)

    def test_the_counts_table_leaves_out_territories(self):
        # Same scope as the "we traced" sentence, so "Told Medicare yes" adds up to it.
        from fighthealthinsurance.views import _lookup_counts, private_equity_lookup_summary, private_equity_numbers

        in_states = {st["abbr"] for st in private_equity_numbers()["states"]}
        self.assertTrue(any(p["s"] not in in_states for p in LOOKUP["providers"]))
        counts = _lookup_counts(LOOKUP, in_states)
        yes = sum(c["said_yes"] for c in counts.values())
        self.assertEqual(f"{yes:,}", private_equity_lookup_summary()["said_yes"]["total"])
        self.assertEqual(yes, sum(1 for p in LOOKUP["providers"] if p.get("y") and p["s"] in in_states))

    def test_lookup_counts_for_every_place_match_the_builders(self):
        from fighthealthinsurance.views import _lookup_counts

        everywhere = {p["s"] for p in LOOKUP["providers"]}
        self.assertEqual(_lookup_counts(LOOKUP, everywhere), LOOKUP["counts"])

    def test_the_type_column_says_unclear_too(self):
        heads = [_text(th) for th in self.soup.find(id="medicare-files-table").find_all("th", scope="col")]
        self.assertIn("Type unclear or not recorded", heads)

    def test_the_counts_table_matches_the_bundle(self):
        from fighthealthinsurance.views import _lookup_counts, private_equity_numbers

        in_states = {st["abbr"] for st in private_equity_numbers()["states"]}
        for key, c in _lookup_counts(LOOKUP, in_states).items():
            row = self.soup.find(id=f"lookup-{key}")
            self.assertEqual(
                [_text(cell) for cell in row.find_all("td")],
                [f"{c[k]:,}" for k in ("listed", "named", "estimated", "said_yes", "on_list")]
                + [f"{c['history_only']:,}" if "history_only" in c else "Not tracked"],
                key,
            )

    def test_a_past_deal_is_never_called_todays_owner(self):
        self.assertIn("doesn't show who owns it today", _text(self.soup.find(id="lookup-history")))
        js = (ROOT / "fighthealthinsurance" / "static" / "js" / "private_equity.js").read_text()
        self.assertIn("A past buyout doesn't show who owns it today.", js)
        # A bankruptcy is not read as the day a private equity firm left.
        self.assertIn("A private equity firm may have left earlier", js)
        self.assertIn("We looked for a source for this buyout and found none that confirms it.", js)
        self.assertNotIn("haven't", js)
        # A deal-wide source is never worded as a check of this hospital.
        self.assertIn("We read a source for the buyout as a whole. This hospital's place in it, and what came next, are from the research list.", js)
        self.assertIn("We read a source for this hospital's buyout, not for what came next.", js)
        self.assertIn("didn't match a source we read, so we leave it out", js)
        self.assertNotIn("still held", js)
        # The chain is the one at the time of the buyout, worded by its role.
        self.assertIn("' of '+d.cn", js)
        self.assertIn("', when '+d.cn+' was sold'", js)
        self.assertIn("not today's", _text(self.soup.find(id="method-chains")))

    def test_a_contradicted_outcome_is_not_followed_by_no_source_for_it(self):
        js = (ROOT / "fighthealthinsurance" / "static" / "js" / "private_equity.js").read_text()
        self.assertIn("""d.xd?" We read a source for this hospital's buyout.":""", js)
        # An outcome is either confirmed or contradicted by a source, never both.
        self.assertFalse([d for d in LOOKUP["deals"] if d.get("xd") and d.get("kx")])

    def test_every_named_firm_shows_its_source(self):
        shown = self.soup.select("#lookup-firms li")
        self.assertEqual(len(shown), len(LOOKUP["firms"]))
        for li in shown:
            self.assertTrue(li.find("a")["href"].startswith("https://"))

    def test_the_method_cites_the_research_list_and_says_how_firms_are_named(self):
        method = self.soup.find(id="method-lookup")
        self.assertIsNotNone(method.find("a", href="https://github.com/sungilkim94/Kim-PE-Data"))
        self.assertIn("never people", _text(method))
        self.assertIn("We keep those firm names off this page", _text(method))


class PrivateEquityLookupBundleTest(TestCase):
    def test_a_named_provider_names_only_sourced_firms_and_is_not_also_estimated(self):
        for p in LOOKUP["providers"]:
            for index in p.get("f", []):
                self.assertTrue(LOOKUP["firms"][index]["url"].startswith("https://"))
            self.assertFalse("f" in p and "e" in p, p["n"])

    def test_every_provider_has_a_sign_and_only_the_expected_fields(self):
        for p in LOOKUP["providers"]:
            self.assertLessEqual(set(p), {"t", "n", "c", "s", "o", "f", "e", "y", "k", "h", "w", "i"})
            self.assertTrue({"f", "e", "y", "k", "h"} & set(p), p["n"])
            self.assertIn(p["t"], "HCA")

    def test_past_deals_are_for_hospitals_only_and_point_at_real_deals(self):
        for p in LOOKUP["providers"]:
            if "h" in p:
                self.assertEqual(p["t"], "H", p["n"])
                self.assertTrue(p["h"], p["n"])
                years = [LOOKUP["deals"][i]["y"] for i in p["h"]]
                self.assertEqual(years, sorted(years), p["n"])
            # Held today on the research list means a buyout it shows as ongoing.
            if "k" in p:
                self.assertTrue(any(LOOKUP["deals"][i]["t"] == "L" and LOOKUP["deals"][i].get("xt") == "O" for i in p["h"]), p["n"])

    def test_a_deal_holds_years_types_and_https_links_only(self):
        for d in LOOKUP["deals"]:
            self.assertLessEqual(set(d), {"y", "t", "x", "xt", "a", "xl", "u", "k", "kx", "xd", "cn", "cr"})
            # A chain is named only from our reviewed file, on a deal we checked as a whole.
            self.assertTrue("cn" not in d or (d["k"] == 1 and d["cr"] in "rb" and d["cn"] in CHAIN_NAMES), d)
            self.assertIn(d.get("k"), (None, 1, 2))
            # "What came next" is checked only where the source names the hospital,
            # and nothing about it is shown where a source differed.
            self.assertTrue("kx" not in d or d["k"] == 2, d)
            self.assertFalse("xd" in d and {"x", "xt", "xl", "kx"} & set(d), d)
            # Only buyouts are shown; stakes and other investments are left out.
            self.assertEqual(d["t"], "L")
            for link in (d.get("a"), d.get("xl")):
                self.assertTrue(link is None or link.startswith("https://"), d)
            if "x" in d:
                self.assertGreaterEqual(d["x"], d["y"])
                self.assertIn(d["xt"], "IPMBC")

    def test_the_counts_split_signs_today_from_past_deals(self):
        hospitals = [p for p in LOOKUP["providers"] if p["t"] == "H"]
        c = LOOKUP["counts"]["hospitals"]
        today = [p for p in hospitals if {"f", "e", "y", "k"} & set(p)]
        self.assertEqual(c["signs"], len(today))
        self.assertEqual(c["history_only"], len(hospitals) - len(today))
        self.assertEqual(c["history"], sum("h" in p for p in hospitals))
        for key in ("hospices", "home_health"):
            self.assertEqual(LOOKUP["counts"][key]["signs"], LOOKUP["counts"][key]["listed"])

    def test_no_nursing_homes_and_counts_add_up(self):
        self.assertNotIn("nursing_homes", LOOKUP["counts"])
        self.assertEqual(sum(c["listed"] for c in LOOKUP["counts"].values()), len(LOOKUP["providers"]))
        self.assertEqual(sum(c["named"] for c in LOOKUP["counts"].values()), sum("f" in p for p in LOOKUP["providers"]))

    def test_every_firm_in_the_bundle_is_confirmed_in_the_checked_in_file(self):
        with (ROOT / "scripts" / "private_equity" / "confirmed_firms.csv").open(newline="") as f:
            ok = {(r["firm"], r["portfolio_company"], r["source_url"]) for r in csv.DictReader(f) if r["status"] == "CONFIRMED_CURRENT" and r["read_directly"] == "yes" and r["source_url"].startswith("https://") and r["quote"]}
        self.assertEqual({(x["firm"], x["company"], x["url"]) for x in LOOKUP["firms"]}, ok)

    def test_our_corrections_to_who_owns_a_provider_are_in_the_bundle(self):
        overrides = _lookup_builder().load_overrides(ROOT / "scripts" / "private_equity" / "owner_overrides.csv")
        self.assertTrue(overrides)
        by_id = {p["i"]: p for p in LOOKUP["providers"] if "i" in p}
        for (enrollment, firm), row in overrides.items():
            provider = by_id.get(enrollment, {})
            named = {(LOOKUP["firms"][i]["firm"], LOOKUP["firms"][i]["company"]) for i in provider.get("f", [])}
            if row["action"] == "unnamed":
                self.assertNotIn((firm, row["portfolio_company"]), named, row["provider"])
                self.assertTrue({"f", "e"} & set(provider), row["provider"])
            else:
                self.assertNotIn(firm, {f for f, _ in named}, row["provider"])
                self.assertNotIn("e", provider, row["provider"])

    def test_each_firms_share_is_what_the_checked_in_file_says(self):
        build = _lookup_builder()
        stakes = build.load_stakes(build.CONFIRMED)
        for x in LOOKUP["firms"]:
            shown = {k: x[k] for k in ("stake", "with") if k in x}
            self.assertEqual(shown, stakes.get((x["firm"], x["company"]), {}), x)

    def test_the_checked_in_review_files_pass_the_builders_checks(self):
        build = _lookup_builder()
        checks = build.load_checks(build.CHECKS)
        self.assertTrue(checks)
        self.assertEqual(len(build.load_chains(build.CHAINS, checks)), LOOKUP["hospital_deals"]["chain_named_deals"])

    def test_no_replaced_link_is_in_the_bundle(self):
        build = _lookup_builder()
        fixes = build.load_link_fixes(build.LINK_FIXES)
        self.assertTrue(fixes)
        shown = {d[k].split("#")[0] for d in LOOKUP["deals"] for k in ("a", "xl") if k in d}
        self.assertEqual(shown & set(fixes), set())

    def _buyout_years(self, name: str, city: str) -> list[int]:
        (p,) = (p for p in LOOKUP["providers"] if p["t"] == "H" and (p["n"], p["c"]) == (name, city))
        return [LOOKUP["deals"][i]["y"] for i in p["h"]]

    def test_a_deal_our_source_ties_to_another_hospital_is_not_shown(self):
        # The 2001 purchase was Phoenix Memorial, not this hospital.
        self.assertEqual(self._buyout_years("Abrazo Central Campus", "Phoenix"), [2004])
        # Bought with St. Joseph in 2002, not again with Lovelace in 2003.
        self.assertEqual(self._buyout_years("Lovelace Medical Center", "Albuquerque"), [2002, 2015])

    def test_the_buyouts_by_year_add_up_to_the_total(self):
        deals = LOOKUP["hospital_deals"]
        self.assertEqual(sum(buyouts for _, buyouts, _ in deals["years"]), deals["buyout_rows"])
        self.assertEqual(sum(others for _, _, others in deals["years"]), deals["other_rows"])
        self.assertEqual(deals["buyout_rows"] + deals["other_rows"] + deals["left_out_rows"], deals["rows"])

    def test_the_letter_after_an_apostrophe_is_not_a_capital_s(self):
        for p in LOOKUP["providers"]:
            for shown in (p["n"], p["c"], p.get("o", "")):
                self.assertNotRegex(shown, r"'S\b")


CHAIN_NAMES = {r["name"] for r in csv.DictReader((ROOT / "scripts" / "private_equity" / "chain_names.csv").open(newline=""))}
OVERRIDE_COLS = ["enrollment_id", "firm", "portfolio_company", "action", "reason", "source_url"]
LINK_FIX_COLS = ["old_url", "new_url", "reason"]
CHECK_COLS = ["deal_id", "ccn", "deal", "next", "source_url", "next_source_url", "reason"]
DEAL_COLS = ["deal_id", "hospital_id", "hospital_cms_id", "deal_year", "hospital_name", "deal_type", "deal_announcement_link", "deal_closing_link", "deal_exit_type", "deal_exit_date", "deal_exit_link", "lbo_ambigious_flag"]


def _deal(ccn, year, kind, exit_type, bought="", exit_date="", exit_link="", deal_id=""):
    """One row of the research list, as its spreadsheet has it."""
    return [deal_id or f"D-{year}-{ccn}", "H-" + ccn, ccn, year, "Hospital " + ccn, kind, "", bought, exit_type, exit_date, exit_link, "0"]


class PrivateEquityLookupBuilderTest(TestCase):
    """The lookup build, on made-up files: who gets named, who is only estimated."""

    def _csv(self, path: Path, cols: list[str], rows: list[list[str]]) -> Path:
        with path.open("w", encoding="latin-1", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(cols)
            writer.writerows(rows)
        return path

    def _build(self, overrides: list[list[str]] | None = None) -> dict:
        build = _lookup_builder()
        enroll = ["ENROLLMENT ID", "ENROLLMENT STATE", "CCN", "PROPRIETARY_NONPROFIT", "ORGANIZATION NAME", "DOING BUSINESS AS NAME", "CITY", "STATE"]
        owner = ["ENROLLMENT ID", "ASSOCIATE ID - OWNER", "ROLE TEXT - OWNER", "PRIVATE EQUITY COMPANY - OWNER", "REIT - OWNER"]
        own, manage = "5% OR GREATER DIRECT OWNERSHIP INTEREST", "OPERATIONAL/MANAGERIAL CONTROL"
        with tempfile.TemporaryDirectory() as tmp:
            raw = Path(tmp)
            for _, _, owners_prefix, enroll_prefix in build.SETTINGS:
                self._csv(raw / f"{owners_prefix}_2026.01.01.csv", owner, [])
                self._csv(raw / f"{enroll_prefix}_2026.01.01.csv", enroll, [])
            self._csv(
                raw / "Hospice_Enrollments_2026.01.01.csv",
                enroll,
                [
                    ["E1", "TX", "451000", "P", "ALPHA CARE LLC", "ALPHA HOSPICE", "AUSTIN", "TX"],
                    ["E2", "TX", "451001", "P", "BETA CARE LLC", "", "WACO", "TX"],
                    ["E3", "OH", "361000", "P", "GAMMA CARE LLC", "GAMMA HOSPICE", "AKRON", "OH"],
                    ["E4", "OH", "361001", "N", "DELTA CARE", "DELTA HOSPICE", "TOLEDO", "OH"],
                    ["E5", "OH", "361002", "P", "EPSILON CARE", "EPSILON HOSPICE", "DAYTON", "OH"],
                    ["E6", "OH", "361003", "P", "ZETA CARE", "ZETA HOSPICE", "LIMA", "OH"],
                    ["E7", "OH", "361004", "P", "ETA CARE", "ETA HOSPICE", "XENIA", "OH"],
                ],
            )
            self._csv(
                raw / "Hospice_All_Owners_2026.01.01.csv",
                owner,
                [
                    ["E1", "A1", own, "N", "N"],  # a confirmed firm's fund
                    ["E2", "A2", own, "Y", "N"],  # an unconfirmed firm's fund, and it said yes
                    ["E3", "A3", own, "N", "N"],  # a fund of a firm that has since sold
                    ["E4", "A1", manage, "N", "N"],  # the confirmed fund, but as a manager only
                    ["E5", "A9", own, "Y", "N"],  # said yes, no reviewed owner
                    ["E6", "A4", own, "N", "N"],  # a lender's fund: not counted
                    ["E7", "A5", own, "N", "N"],  # the confirmed firm, but one of its two companies isn't confirmed
                ],
            )
            self._csv(
                raw / "Hospital_Enrollments_2026.01.01.csv",
                enroll,
                [["H1", "AL", "010006", "P", "RIVER LLC", "RIVER MEDICAL CENTER", "FLORENCE", "AL"], ["H2", "AL", "01S006", "P", "RIVER LLC", "RIVER UNIT", "FLORENCE", "AL"], ["H3", "OH", "010007", "P", "LAKE MEDICAL CENTER", "LAKE MEDICAL CENTER", "AKRON", "OH"]],
            )
            reviewed = self._csv(
                raw / "reviewed.csv",
                ["associate_id_owner", "verdict", "firm", "kind", "portfolio_company"],
                [["A1", "PE_FIRM_FUND", "Marie Curie Partners", "buyout", "Alpha Care"], ["A2", "PE_FIRM_FUND", "Ada Lovelace Capital", "growth", "Beta Care"], ["A3", "PE_FIRM_FUND", "Grace Hopper Equity", "buyout", "Gamma Care"], ["A4", "PE_FIRM_FUND", "Rosalind Franklin Credit", "credit/distressed", "Zeta Care"], ["A5", "PE_FIRM_FUND", "Marie Curie Partners", "buyout", "Alpha Care; Eta Care"]],
            )
            confirmed = self._csv(
                raw / "confirmed.csv",
                ["firm", "portfolio_company", "status", "source_url", "read_directly"],
                [["Marie Curie Partners", "Alpha Care", "CONFIRMED_CURRENT", "https://example.com/alpha", "yes"], ["Grace Hopper Equity", "Gamma Care", "EXITED", "https://example.com/gamma", "yes"], ["Ada Lovelace Capital", "Beta Care", "CONFIRMED_CURRENT", "https://example.com/beta", "no"]],
            )
            deals = self._csv(
                raw / "deals.csv",
                DEAL_COLS,
                [
                    _deal("010006", "2021", "LBO", "Ongoing", bought="https://example.com/bought"),
                    _deal("010006", "2010", "LBO", "PE-to-PE", exit_date="44348", exit_link="https://example.com/sold"),
                    _deal("019999", "2018", "LBO", "IPO", exit_date="43800"),
                    _deal("010007", "2018", "PIPE", "", bought="not a link"),
                    _deal("010007", "2005", "LBO", "M&A", bought="not a link", exit_date="39000", deal_id="D-1"),
                    _deal("010007", "2012", "LBO", "Ongoing", deal_id="D-2"),
                    _deal("010006", "2005", "LBO", "M&A", exit_date="39000", deal_id="D-1"),
                    # Left out whatever its kind, and a "still held" a source differs on.
                    _deal("019999", "2019", "PIPE", "", deal_id="D-3"),
                    _deal("019999", "2020", "LBO", "Ongoing", deal_id="D-4"),
                ],
            )
            checks = build.load_checks(
                self._csv(
                    raw / "checks.csv",
                    CHECK_COLS,
                    [
                        ["D-1", "", "checked", "", "https://example.com/a", "", ""],
                        ["D-1", "010007", "checked", "checked", "https://example.com/a", "https://example.com/a2", ""],
                        ["D-2", "", "left_out", "", "", "", "The source is about another hospital."],
                        ["D-3", "", "left_out", "", "", "", "Not an investment."],
                        ["D-4", "019999", "", "differs", "", "https://example.com/sold", ""],
                    ],
                )
            )
            chains = build.load_chains(self._csv(raw / "chains.csv", ["deal_id", "role", "name", "source_url"], [["D-1", "ran", "Florence Nightingale Health", "https://example.com/a"]]), checks)
            history, summary = build.hospital_history(deals, checks, chains)
            got = build.build(raw, build.load_reviewed(reviewed), build.load_confirmed(confirmed), build.load_exited(confirmed), build.held_hospitals(deals, checks), history, overrides=build.load_overrides(self._csv(raw / "overrides.csv", OVERRIDE_COLS, overrides or [])))
            got["hospital_deals"] = summary
            return got

    def test_who_is_named_estimated_or_left_out(self):
        got = self._build()
        by_name = {p["n"]: p for p in got["providers"]}
        self.assertEqual(set(by_name) - {"Lake Medical Center"}, {"Alpha Hospice", "Beta Care Llc", "Epsilon Hospice", "Eta Hospice", "River Medical Center"})
        self.assertEqual(got["firms"], [{"firm": "Marie Curie Partners", "company": "Alpha Care", "url": "https://example.com/alpha"}])
        self.assertEqual(by_name["Alpha Hospice"]["f"], [0])
        self.assertEqual(by_name["Eta Hospice"].get("e"), 1)
        self.assertNotIn("f", by_name["Eta Hospice"])
        self.assertNotIn("e", by_name["Alpha Hospice"])
        # Confirmed only from a search summary: estimated, and the firm stays out of the bundle.
        self.assertEqual(by_name["Beta Care Llc"].get("e"), 1)
        self.assertEqual(by_name["Beta Care Llc"].get("y"), 1)
        self.assertNotIn("f", by_name["Beta Care Llc"])
        self.assertEqual(by_name["Epsilon Hospice"], {"t": "C", "n": "Epsilon Hospice", "o": "Epsilon Care", "c": "Dayton", "s": "OH", "y": 1, "w": "P", "i": "E5"})
        self.assertEqual(by_name["River Medical Center"]["k"], "2021")
        self.assertNotIn("Ada Lovelace Capital", json.dumps(got))
        self.assertNotIn("Grace Hopper Equity", json.dumps(got))
        self.assertEqual(got["counts"]["hospices"], {"label": "Hospices", "as_of": "2026-01-01", "listed": 4, "named": 1, "estimated": 2, "said_yes": 2, "on_list": 0, "signs": 4})

    def test_a_provider_of_another_of_the_firms_companies_keeps_its_sign_but_not_the_name(self):
        got = self._build([["E1", "Marie Curie Partners", "Alpha Care", "unnamed", "The fund owns this one through Theta Care.", "https://example.com/theta"]])
        alpha = next(p for p in got["providers"] if p["n"] == "Alpha Hospice")
        self.assertEqual(alpha.get("e"), 1)
        self.assertNotIn("f", alpha)
        self.assertEqual({k: got["counts"]["hospices"][k] for k in ("listed", "named", "estimated", "signs")}, {"listed": 4, "named": 0, "estimated": 3, "signs": 4})

    def test_a_correction_about_another_company_leaves_the_name(self):
        got = self._build([["E1", "Marie Curie Partners", "Theta Care", "unnamed", "Why.", "https://example.com/theta"]])
        self.assertEqual(next(p for p in got["providers"] if p["n"] == "Alpha Hospice")["f"], [0])

    def test_a_stake_sold_long_ago_gives_no_sign_unless_the_provider_reports_one(self):
        gone = lambda enrollment, firm: [enrollment, firm, "", "no_sign", "Sold in 2010.", "https://example.com/sold"]  # noqa: E731
        got = self._build([gone("E1", "Marie Curie Partners"), gone("E2", "Ada Lovelace Capital")])
        by_name = {p["n"]: p for p in got["providers"]}
        self.assertNotIn("Alpha Hospice", by_name)
        # It told Medicare it has a private equity owner: that stays, our estimate goes.
        self.assertEqual(by_name["Beta Care Llc"].get("y"), 1)
        self.assertNotIn("e", by_name["Beta Care Llc"])
        # The same firm's fund on another provider still counts.
        self.assertEqual(by_name["Eta Hospice"].get("e"), 1)
        self.assertEqual({k: got["counts"]["hospices"][k] for k in ("listed", "named", "estimated", "signs")}, {"listed": 3, "named": 0, "estimated": 1, "signs": 3})

    def test_an_overrides_file_with_a_bad_row_stops_the_build(self):
        build = _lookup_builder()
        ok = ["E1", "Marie Curie Partners", "Alpha Care", "unnamed", "Why.", "https://example.com/a"]
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(list(build.load_overrides(self._csv(Path(tmp) / "o.csv", OVERRIDE_COLS, [ok]))), [("E1", "Marie Curie Partners")])
            for bad in (
                [ok, ok],
                [["", *ok[1:]]],
                [["E1 ", *ok[1:]]],
                [[*ok[:2], "", *ok[3:]]],  # which company isn't it?
                [[*ok[:3], "no_sign", *ok[4:]]],  # no_sign covers every company
                [[*ok[:3], "remove", *ok[4:]]],
                [[*ok[:4], "", ok[5]]],
                [[*ok[:5], "http://example.com/a"]],
            ):
                with self.assertRaises(SystemExit, msg=str(bad)):
                    build.load_overrides(self._csv(Path(tmp) / "o.csv", OVERRIDE_COLS, bad))

    def test_names_keep_a_small_s_after_an_apostrophe(self):
        build = _lookup_builder()
        self.assertEqual(build.name_case("ST. MARY'S HOSPICE"), "St. Mary's Hospice")
        self.assertEqual(build.name_case("O'SHEA HOME CARE LLC"), "O'Shea Home Care Llc")

    def test_a_hospitals_deals_are_listed_oldest_first_with_what_came_next(self):
        got = self._build()
        river = next(p for p in got["providers"] if p["n"] == "River Medical Center")
        self.assertEqual(
            [got["deals"][i] for i in river["h"]],
            [
                # Checked for the deal as a whole: the source didn't name this hospital.
                {"y": 2005, "t": "L", "k": 1, "cr": "r", "cn": "Florence Nightingale Health", "xt": "M", "x": 2006},
                {"y": 2010, "t": "L", "xt": "P", "x": 2021, "xl": "https://example.com/sold"},
                {"y": 2021, "t": "L", "xt": "O", "a": "https://example.com/bought"},
            ],
        )
        self.assertEqual(river["k"], "2021")

    def test_only_buyouts_we_did_not_leave_out_are_a_hospitals_history(self):
        got = self._build()
        lake = next(p for p in got["providers"] if p["n"] == "Lake Medical Center")
        # No sign about today's owner: the left-out buyout marked "still held" gives none.
        self.assertEqual(lake, {"t": "H", "n": "Lake Medical Center", "c": "Akron", "s": "OH", "h": lake["h"]})
        # The stake and the left-out buyout are gone; a non-https link is dropped.
        # This hospital's own row says what came next was checked too.
        self.assertEqual([got["deals"][i] for i in lake["h"]], [{"y": 2005, "t": "L", "k": 2, "kx": 1, "cr": "r", "cn": "Florence Nightingale Health", "xt": "M", "x": 2006}])
        self.assertTrue(all(d["t"] == "L" for d in got["deals"]))
        self.assertEqual({k: got["counts"]["hospitals"][k] for k in ("signs", "history", "history_only")}, {"signs": 1, "history": 2, "history_only": 1})

    def test_the_summary_counts_the_whole_list_by_year(self):
        summary = self._build()["hospital_deals"]
        self.assertEqual((summary["rows"], summary["buyout_rows"], summary["other_rows"], summary["still_held_rows"]), (9, 6, 1, 1))
        self.assertEqual((summary["left_out_rows"], summary["checked_rows"], summary["no_next_rows"], summary["buyout_hospitals"]), (2, 2, 0, 3))
        self.assertEqual((summary["checked_deals"], summary["checked_hospital_rows"], summary["next_differs_rows"]), (1, 1, 1))
        self.assertEqual(summary["years"][0], [2005, 2, 0])
        self.assertEqual(summary["years"][-1], [2021, 1, 0])
        by_year = dict((y, (b, o)) for y, b, o in summary["years"])
        self.assertEqual(by_year[2018], (1, 1))
        # The left-out buyout and the left-out stake are in no column.
        self.assertEqual(by_year[2012], (0, 0))
        self.assertEqual(by_year[2019], (0, 0))
        self.assertEqual(len(summary["years"]), 17)

    def test_a_source_that_differs_on_what_came_next_removes_it_and_the_sign(self):
        build = _lookup_builder()
        with tempfile.TemporaryDirectory() as tmp:
            deals = self._csv(Path(tmp) / "deals.csv", DEAL_COLS, [_deal("010006", "2020", "LBO", "Ongoing", deal_id="D-4"), _deal("010007", "2020", "LBO", "IPO", exit_date="45000", exit_link="https://example.com/x", deal_id="D-4")])
            rows = [["D-4", "010006", "", "differs", "", "https://example.com/sold", ""], ["D-4", "010007", "checked", "differs", "https://example.com/a", "https://example.com/sold", ""]]
            checks = build.load_checks(self._csv(Path(tmp) / "checks.csv", CHECK_COLS, rows))
            history, summary = build.hospital_history(deals, checks)
            # No "ongoing", no exit year or link; the buyout itself stays.
            self.assertEqual(history, {"010006": [{"y": 2020, "t": "L", "xd": 1}], "010007": [{"y": 2020, "t": "L", "k": 2, "xd": 1}]})
            self.assertEqual((summary["still_held_rows"], summary["next_differs_rows"]), (0, 2))
            self.assertEqual(build.held_hospitals(deals, checks), {})
            self.assertEqual(build.held_hospitals(deals), {"010006": "2020"})

    def test_a_dead_link_in_the_list_is_replaced_or_dropped(self):
        build = _lookup_builder()
        old, new, gone = "https://example.com/old", "https://example.com/new", "https://example.com/gone"
        rows = [
            _deal("010006", "2018", "LBO", "M&A", bought=old, exit_date="45000", exit_link=old + "#:~:text=Sold%2C%20today"),
            _deal("010007", "2018", "LBO", "M&A", bought=gone, exit_date="45000", exit_link=gone),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            deals = self._csv(Path(tmp) / "deals.csv", DEAL_COLS, rows)
            fixes = build.load_link_fixes(self._csv(Path(tmp) / "fixes.csv", LINK_FIX_COLS, [[old, new, "Moved."], [gone, "", "Not found."]]))
            history, summary = build.hospital_history(deals, link_fixes=fixes)
        shown = {"y": 2018, "t": "L", "xt": "M", "x": 2023}
        self.assertEqual(history, {"010006": [{**shown, "a": new, "xl": new}], "010007": [shown]})
        self.assertEqual(summary["no_purchase_link"], 1)

    def test_a_link_fixes_file_with_a_bad_row_stops_the_build(self):
        build = _lookup_builder()
        ok = ["https://example.com/old", "https://example.com/new", "Moved."]
        with tempfile.TemporaryDirectory() as tmp:
            for bad in (
                [ok, ok],
                [["", *ok[1:]]],
                [[ok[0] + "#part", *ok[1:]]],  # matched without its "#" part, so it would never apply
                [[ok[0], "http://example.com/new", ok[2]]],
                [[*ok[:2], ""]],
            ):
                with self.assertRaises(SystemExit, msg=str(bad)):
                    build.load_link_fixes(self._csv(Path(tmp) / "fixes.csv", LINK_FIX_COLS, bad))

    def test_a_chain_is_named_only_for_a_deal_checked_as_a_whole(self):
        build = _lookup_builder()
        cols = ["deal_id", "role", "name", "source_url"]
        with tempfile.TemporaryDirectory() as tmp:
            checks = build.load_checks(
                self._csv(Path(tmp) / "checks.csv", CHECK_COLS, [["D-1", "", "checked", "", "https://example.com/a", "", ""], ["D-2", "010006", "checked", "", "https://example.com/a", "", ""], ["D-3", "", "left_out", "", "", "", "Why."]])
            )
            good = ["D-1", "bought", "Elizabeth Blackwell System", "https://example.com/a"]
            self.assertEqual(build.load_chains(self._csv(Path(tmp) / "chains.csv", cols, [good]), checks), {"D-1": ("bought", "Elizabeth Blackwell System")})
            for bad in (
                [["D-2", "ran", "Elizabeth Blackwell System", "https://example.com/a"]],  # checked for one hospital only
                [["D-3", "ran", "Elizabeth Blackwell System", "https://example.com/a"]],  # left out
                [["D-9", "ran", "Elizabeth Blackwell System", "https://example.com/a"]],  # never checked
                [["D-1", "owner", "Elizabeth Blackwell System", "https://example.com/a"]],
                [["D-1", "ran", "", "https://example.com/a"]],
                [["D-1", "ran", "Elizabeth Blackwell System", "example.com"]],
                [good, good],
            ):
                with self.assertRaises(SystemExit, msg=str(bad)):
                    build.load_chains(self._csv(Path(tmp) / "chains.csv", cols, bad), checks)

    def test_a_checks_file_with_a_bad_row_stops_the_build(self):
        build = _lookup_builder()
        ok = ["D-1", "", "checked", "", "https://example.com/a", "", ""]
        with tempfile.TemporaryDirectory() as tmp:
            build.load_checks(self._csv(Path(tmp) / "checks.csv", CHECK_COLS, [ok]))
            for bad in (
                [["D-1", "", "left_out", "", "", "", ""]],
                [["D-1", "", "left_out", "", "", "", " "]],
                [["D-1", "", "left_out", "checked", "", "https://example.com/a", "Why."]],
                [["D-1", "", "checked", "", "http://example.com/a", "", ""]],
                [["D-1", "", "checked", "", "https://", "", ""]],
                [["D-1", "", "maybe", "", "https://example.com/a", "", ""]],
                [["D-1", "", "checked", "yes", "https://example.com/a", "", ""]],
                [["D-1", "", "checked", "checked", "https://example.com/a", "", ""]],
                [["D-1", "", "", "differs", "", "", ""]],
                [["D-1", "", "", "", "", "", ""]],
                [["D-1", "010006 ", "checked", "", "https://example.com/a", "", ""]],
                [["", "", "checked", "", "https://example.com/a", "", ""]],
                [["deal one", "", "checked", "", "https://example.com/a", "", ""]],
                [ok, ok],
            ):
                with self.assertRaises(SystemExit, msg=str(bad)):
                    build.load_checks(self._csv(Path(tmp) / "checks.csv", CHECK_COLS, bad))

    def test_deal_rows_with_an_unknown_type_or_a_bad_year_stop_the_build(self):
        build = _lookup_builder()
        with tempfile.TemporaryDirectory() as tmp:
            for bad in (_deal("010006", "2021", "Buyout", "Ongoing"), _deal("010006", "2021", "LBO", "Sold"), _deal("010006", "21", "LBO", "Ongoing"), _deal("010006", "2021", "LBO", "IPO", exit_date="soon"), _deal("010006", "2021", "LBO", "IPO", exit_date="40000"), _deal("010006", "2021", "LBO", "Ongoing", exit_date="40000"), _deal("010006", "2021", "LBO", "Ongoing", exit_date="45000")):
                path = self._csv(Path(tmp) / "deals.csv", DEAL_COLS, [bad])
                with self.assertRaises(SystemExit, msg=str(bad)):
                    build.hospital_history(path)


PRACTICES = json.loads((ROOT / "fighthealthinsurance" / "static" / "private_equity_practices.json").read_text())


class PrivateEquityPracticesTest(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.soup = BeautifulSoup(Client().get(reverse("private-equity")).content.decode(), "html.parser")

    def test_the_headline_gives_the_total_the_years_and_the_top_states(self):
        answer = _text(self.soup.select_one("#practices .dw-answer"))
        top = sorted(PRACTICES["states"], key=lambda s: -s["records"])[:3]
        self.assertIn(f"{PRACTICES['records']:,} practice locations", answer)
        self.assertIn(f"from {PRACTICES['first_year']} to {PRACTICES['last_year']}", answer)
        self.assertIn(f"{top[0]['name']}, {top[1]['name']} and {top[2]['name']}", answer)

    def test_the_chart_has_a_bar_for_each_kind_of_care_with_its_count(self):
        bars = self.soup.select("#practices-chart .dw-bar")
        self.assertEqual(
            [(_text(b.select_one(".dw-bar-name")), _text(b.select_one(".dw-bar-value"))) for b in bars],
            [(s["name"], f"{s['records']:,}") for s in PRACTICES["specialties"]],
        )

    def test_the_state_table_matches_the_bundle(self):
        rows = self.soup.select("#practices-table tbody tr")
        self.assertEqual(len(rows), len(PRACTICES["states"]))
        for row, st in zip(rows, PRACTICES["states"]):
            self.assertEqual(_text(row.find("th")), st["name"])
            self.assertEqual([_text(c) for c in row.find_all("td")], [f"{st['records']:,}"] + [str(n) for n in st["by_specialty"]])

    def test_the_bundle_adds_up(self):
        self.assertEqual(sum(s["records"] for s in PRACTICES["specialties"]), PRACTICES["records"])
        for st in PRACTICES["states"]:
            self.assertEqual(sum(st["by_specialty"]), st["records"], st["name"])

    def test_the_source_is_cited_with_its_limits_and_how_sure(self):
        method = self.soup.find(id="method-practices")
        self.assertIsNotNone(method.find("a", href="https://doi.org/10.26300/xfj4-s836"))
        self.assertIn("No practice names", _text(method))
        self.assertIn("How sure: medium", _text(self.soup.find(id="practices-sure")))


class PrivateEquityPracticesBuilderTest(TestCase):
    def test_counts_by_state_and_kind_of_care_and_leaves_out_hospitals(self):
        spec = importlib.util.spec_from_file_location("pe_build_practices", ROOT / "scripts" / "private_equity" / "build_practices.py")
        build = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(build)
        cols = ["State", "Segment of Practice", "Specialty", "Zip", "Financing Year"]
        rows = [
            ["Ohio", "Physician Practice", "Dermatology", "44101.0", "2016.0"],
            ["Ohio", "Physician Practice", "Dermatology", "44102.0", "2019.0"],
            ["Ohio", "Physician Practice", "Oncology", "44101.0", "2021.0"],
            ["Iowa", "Physician Practice", "Dermatology", "50301.0", "2023.0"],
            ["Iowa", "Hospital", "Hospital", "50301.0", "2018.0"],
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "data.csv"
            with path.open("w", newline="") as f:
                csv.writer(f).writerows([cols] + rows)
            got, zips = build.build(path)
            self.assertEqual((got["records"], got["first_year"], got["last_year"]), (4, 2016, 2023))
            self.assertEqual([y["records"] for y in got["years"]], [1, 0, 0, 1, 0, 1, 0, 1])
            self.assertEqual(zips["kinds"], ["Skin care", "Cancer care"])
            self.assertEqual(zips["zips"], {"44101": [[0, 2016, 1], [1, 2021, 1]], "44102": [[0, 2019, 1]], "50301": [[0, 2023, 1]]})
            self.assertEqual(got["specialties"], [{"name": "Skin care", "records": 3}, {"name": "Cancer care", "records": 1}])
            self.assertEqual(got["states"], [{"name": "Iowa", "records": 1, "by_specialty": [1, 0]}, {"name": "Ohio", "records": 3, "by_specialty": [2, 1]}])
            with path.open("a", newline="") as f:
                csv.writer(f).writerow(["Ohio", "Physician Practice", "Urology", "44101.0", "2020.0"])
            with self.assertRaises(SystemExit):
                build.build(path)


class PrivateEquityBuildersRefuseBadInputTest(TestCase):
    """The builders stop on input that would change counts or who is named."""

    def _write(self, path: Path, rows: list[list[str]]) -> Path:
        with path.open("w", newline="") as f:
            csv.writer(f).writerows(rows)
        return path

    def test_the_documented_commands_start_under_isolated_python(self):
        import subprocess
        import sys

        for script in ("build_bundle.py", "build_lookup.py", "build_practices.py"):
            done = subprocess.run([sys.executable, "-I", str(ROOT / "scripts" / "private_equity" / script), "--help"], capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, script + done.stderr[-300:])

    def test_the_newest_hospital_file_is_found_under_either_of_medicares_names(self):
        build = _builder()
        owners = next(prefix for key, _, prefix, _ in build.SETTINGS if key == "hospitals")
        with tempfile.TemporaryDirectory() as tmp:
            raw = Path(tmp)
            with self.assertRaises(SystemExit) as raised:
                build.newest(raw, owners)
            for name in ("Hospital_All_Owners_*.csv", "Hospital_Owners_*.csv"):
                self.assertIn(name, str(raised.exception))
            (raw / "Hospital_All_Owners_2026.09.29.csv").touch()
            (raw / "Hospital_Owners_2026.11.12.csv").touch()
            self.assertEqual(build.newest(raw, owners).name, "Hospital_Owners_2026.11.12.csv")
            (raw / "Hospital_All_Owners_2026.12.10.csv").touch()
            self.assertEqual(build.newest(raw, owners).name, "Hospital_All_Owners_2026.12.10.csv")

    def test_a_reissued_file_is_dated_and_beats_the_one_it_replaces(self):
        build = _builder()
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("SNF_All_Owners_2026.07.31.csv", "SNF_All_Owners_2026.07.31_update.csv"):
                (Path(tmp) / name).touch()
            got = build.newest(Path(tmp), "SNF_All_Owners")
        self.assertEqual((got.name, build.file_date(got)), ("SNF_All_Owners_2026.07.31_update.csv", "2026-07-31"))

    def test_a_fund_tied_to_two_companies_names_only_the_one_in_the_providers_name(self):
        build = _lookup_builder()
        row = {"firm": "Marie Curie Partners", "portfolio_company": "Alpha Care; Bravo Kids"}
        confirmed = {("Marie Curie Partners", "Alpha Care"): "https://example.com/a", ("Marie Curie Partners", "Bravo Kids"): "https://example.com/b"}
        self.assertEqual(build.confirmed_pairs(row, confirmed, "ALPHA HOSPITAL OF TULSA "), [("Marie Curie Partners", "Alpha Care")])
        self.assertEqual(build.confirmed_pairs(row, confirmed, "TULSA HOME HEALTH "), [])

    def test_a_confirmed_firm_needs_an_https_source(self):
        build = _lookup_builder()
        cols = ["firm", "portfolio_company", "status", "source_url", "read_directly"]
        with tempfile.TemporaryDirectory() as tmp:
            for url in ("javascript:alert(1)", "http://example.com/a", "", "https://example.com/a b"):
                path = self._write(Path(tmp) / "c.csv", [cols, ["Marie Curie Partners", "Alpha Care", "CONFIRMED_CURRENT", url, "yes"]])
                with self.assertRaises(SystemExit, msg=url):
                    build.load_confirmed(path)

    def test_a_pair_confirmed_twice_with_different_sources_is_refused(self):
        build = _lookup_builder()
        cols = ["firm", "portfolio_company", "status", "source_url", "read_directly"]
        row = ["Marie Curie Partners", "Alpha Care", "CONFIRMED_CURRENT", "https://example.com/a", "yes"]
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write(Path(tmp) / "c.csv", [cols, row, row[:3] + ["https://example.com/b", "yes"]])
            with self.assertRaises(SystemExit):
                build.load_confirmed(path)

    def test_an_owner_reviewed_twice_with_different_firms_is_refused(self):
        build = _lookup_builder()
        cols = ["associate_id_owner", "verdict", "firm", "kind", "portfolio_company"]
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write(Path(tmp) / "r.csv", [cols, ["A1", "PE_FIRM_FUND", "Marie Curie Partners", "buyout", "Alpha Care"], ["A1", "PE_FIRM_FUND", "Ada Lovelace Capital", "buyout", "Alpha Care"]])
            with self.assertRaises(SystemExit):
                build.load_reviewed(path)

    def test_practice_rows_with_a_bad_segment_state_or_year_are_refused(self):
        spec = importlib.util.spec_from_file_location("pe_build_practices", ROOT / "scripts" / "private_equity" / "build_practices.py")
        build = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(build)
        cols = ["State", "Segment of Practice", "Specialty", "Zip", "Financing Year"]
        good = ["Ohio", "Physician Practice", "Dermatology", "44101.0", "2016.0"]
        with tempfile.TemporaryDirectory() as tmp:
            for bad in (["Ohio", "Physician Practise", "Dermatology", "44101.0", "2016.0"], ["Ohoi", *good[1:]], ["", *good[1:]], [*good[:4], "2016.5"], [*good[:4], ""], [*good[:3], "", "2016.0"], [*good[:3], "441011", "2016.0"], [*good[:3], "4410A", "2016.0"]):
                path = self._write(Path(tmp) / "d.csv", [cols, good, bad])
                with self.assertRaises(SystemExit, msg=str(bad)):
                    build.build(path)

    def test_the_page_script_links_only_https_sources(self):
        js = (ROOT / "fighthealthinsurance" / "static" / "js" / "private_equity.js").read_text()
        self.assertEqual(js.count(".href="), js.count("href.startsWith('https://')"))
        self.assertNotIn("innerHTML", js)

    def test_a_zip_code_keeps_its_leading_zero_and_repeated_rows(self):
        spec = importlib.util.spec_from_file_location("pe_build_practices", ROOT / "scripts" / "private_equity" / "build_practices.py")
        build = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(build)
        cols = ["State", "Segment of Practice", "Specialty", "Zip", "Financing Year"]
        row = ["Massachusetts", "Physician Practice", "Dermatology", "2139.0", "2016.0"]
        with tempfile.TemporaryDirectory() as tmp:
            _, zips = build.build(self._write(Path(tmp) / "d.csv", [cols, row, row]))
        self.assertEqual(zips["zips"], {"02139": [[0, 2016, 2]]})


ZIPS = json.loads((ROOT / "fighthealthinsurance" / "static" / "private_equity_practice_zips.json").read_text())


class PrivateEquityZipCheckTest(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.soup = BeautifulSoup(Client().get(reverse("private-equity")).content.decode(), "html.parser")

    def test_the_zip_bundle_holds_every_practice_record_and_nothing_else(self):
        self.assertEqual(sum(n for rows in ZIPS["zips"].values() for _, _, n in rows), PRACTICES["records"])
        self.assertEqual(ZIPS["kinds"], [s["name"] for s in PRACTICES["specialties"]])
        for code, rows in ZIPS["zips"].items():
            self.assertRegex(code, r"^\d{5}$")
            for kind, year, n in rows:
                self.assertIn(kind, range(len(ZIPS["kinds"])))
                self.assertIn(year, range(PRACTICES["first_year"], PRACTICES["last_year"] + 1))
                self.assertGreater(n, 0)

    def test_the_page_is_dated_at_the_top(self):
        note = _text(self.soup.find(id="pe-checked"))
        self.assertIn("one point in time", note)
        self.assertTrue(note.endswith("Owners researched December 25, 2026. Other numbers and links checked December 21, 2026."), note)
        # The date sits above the first numbers.
        self.assertIsNotNone(self.soup.find(id="pe-checked").find_next(id="pe-numbers"))

    def test_the_form_is_labelled_and_says_what_a_record_is_not(self):
        form = self.soup.find(id="zip-form")
        self.assertIn("private_equity_practice_zips.json", form["data-src"])
        self.assertIsNotNone(self.soup.find("label", attrs={"for": "zip-code"}))
        self.assertEqual(self.soup.find(id="zip-status")["aria-live"], "polite")
        card = _text(self.soup.find(id="practices-zip"))
        self.assertIn("can't tell you which office", card)
        self.assertIn("How sure: low", card)
        # Without the script the form must not send the ZIP code to the server.
        self.assertFalse(form.find("input").has_attr("name"))

    def test_the_script_speaks_of_records_never_of_your_practice(self):
        js = (ROOT / "fighthealthinsurance" / "static" / "js" / "private_equity.js").read_text()
        self.assertIn("in ZIP code ${zip}", js)
        self.assertIn("That isn't proof there were no sales there", js)
        self.assertNotRegex(js, r"your (practice|office|doctor)")


class PrivateEquityTrendsTest(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.soup = BeautifulSoup(Client().get(reverse("private-equity")).content.decode(), "html.parser")

    def test_practice_locations_by_year_match_the_bundle(self):
        cols = self.soup.select("#practices-years .pe-col")
        self.assertEqual(
            [(_text(c.find("span")), _text(c.find("b"))) for c in cols],
            [(str(y["year"]), f"{y['records']:,}") for y in PRACTICES["years"]],
        )
        self.assertIn("not a running total", _text(self.soup.find(id="practices-years")))

    def test_hospital_buyouts_by_year_match_the_bundle(self):
        deals = LOOKUP["hospital_deals"]
        rows = self.soup.select("#hospital-deals-table tbody tr")
        self.assertEqual(
            [(_text(r.find("th")), _text(r.find("td"))) for r in rows],
            [(str(year), f"{bought:,}") for year, bought, _ in deals["years"]],
        )
        self.assertEqual(len(self.soup.select("#hospital-deals-chart .pe-col")), len(deals["years"]))
        card = _text(self.soup.find(id="hospital-deals-chart"))
        self.assertIn(f"{deals['buyout_hospitals']:,} general hospitals bought in private equity buyouts", card)
        self.assertIn(f"That makes {deals['buyout_rows']} records, one for each hospital in each buyout", card)
        self.assertIn(f"marks {deals['still_held_rows']} as ongoing and gives no outcome for {deals['no_next_rows']}.", card)
        self.assertIn("not proof a firm's influence ended", card)
        self.assertIn(f"{deals['other_rows']} records of other investments", card)
        checked = _text(self.soup.find(id="lookup-checked"))
        self.assertIn(f"We read sources for {deals['checked_deals']} of the buyouts.", checked)
        self.assertIn(f"For {deals['checked_hospital_rows']} records the source names the hospital.", checked)
        self.assertIn("the hospital's place in it is from the list", checked)
        self.assertIn(f"We left out {deals['left_out_rows']} records", checked)
        self.assertIn(f"what came next on {deals['next_differs_rows']} where a source differed", checked)
        self.assertIn("How sure: medium", _text(self.soup.find(id="hospital-deals-sure")))

    def test_the_two_series_are_separate_charts(self):
        # Brown counts locations and the study counts hospitals: never one chart.
        self.assertIsNone(self.soup.select_one("#practices #hospital-deals-chart"))
        self.assertIsNone(self.soup.select_one("#how-much #practices-years"))

    def test_every_column_chart_has_a_text_alternative(self):
        for chart in self.soup.select(".pe-cols"):
            self.assertEqual(chart["role"], "img")
            self.assertGreater(len(chart["aria-label"]), 40)


class PrivateEquityByStateTest(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.soup = BeautifulSoup(Client().get(reverse("private-equity")).content.decode(), "html.parser")
        cls.kinds = [("hospitals", "H"), ("hospices", "C"), ("home_health", "A")]
        cls.by_key = {s["key"]: s for s in BUNDLE["settings"]}

    def _signs(self, state: str, letter: str) -> int:
        return sum(1 for p in LOOKUP["providers"] if p["s"] == state and p["t"] == letter and {"f", "e", "y", "k"} & set(p))

    def test_every_state_row_matches_the_bundles(self):
        practices = {s["name"]: f"{s['records']:,}" for s in PRACTICES["states"]}
        rows = self.soup.select("#by-state-all-table tbody tr")
        self.assertEqual(len(rows), 51)
        for row in rows:
            abbr = row["id"].removeprefix("sign-")
            pairs = [(self._signs(abbr, letter), self.by_key[key]["by_state"][abbr]["providers"]) for key, letter in self.kinds]
            n, of = sum(a for a, _ in pairs), sum(b for _, b in pairs)
            self.assertEqual(
                [_text(c) for c in row.find_all("td")],
                [f"{a:,} of {b:,}" for a, b in pairs] + [f"{_pct(n, of)} ({n:,} of {of:,})", practices.get(_text(row.find("th")), "0")],
                abbr,
            )

    def test_a_past_hospital_deal_is_not_counted_as_a_sign(self):
        past_only = sum(1 for p in LOOKUP["providers"] if set(p) & {"h"} and not {"f", "e", "y", "k"} & set(p))
        self.assertGreater(past_only, 0)
        us = _text(self.soup.select_one("#sign-us td"))
        self.assertTrue(us.startswith(f"{LOOKUP['counts']['hospitals']['signs']:,} of "), us)

    def test_states_are_not_ranked(self):
        self.assertIsNone(self.soup.find(id="by-state-chart"))
        self.assertIn("We don't rank states.", _text(self.soup.find(id="by-state-sure")))
        names = [_text(r.find("th")) for r in self.soup.select("#by-state-all-table tbody tr")]
        self.assertEqual(names, sorted(names))

    def test_the_zip_check_is_folded_away(self):
        self.assertEqual(self.soup.find(id="zip-form").find_parent("details")["id"], "practices-zip-details")

    def test_the_headline_and_the_notes_call_it_a_floor(self):
        section = self.soup.find(id="by-state")
        self.assertRegex(_text(section.select_one(".dw-answer")), r"\d+% of Medicare's hospitals, hospices and home health agencies show a sign")
        self.assertIn("These count signs, not owners", _text(section))
        self.assertIn("likely higher", _text(section))
        self.assertNotIn("share a date", _text(section))
        self.assertIn("How sure: low", _text(self.soup.find(id="by-state-sure")))

    def test_practice_locations_are_beside_the_shares_and_never_added_in(self):
        self.assertIn("The doctors' office column can't", _text(self.soup.find(id="by-state-add")))
        self.assertIn("never added to them", _text(self.soup.find(id="method-by-state")))
        us = self.soup.find(id="sign-us").find_all("td")
        # The lookup also lists a few providers in territories; the table covers the 50 states and D.C.
        states = set(BUNDLE["settings"][0]["by_state"])
        total = sum(1 for p in LOOKUP["providers"] if p["s"] in states and any(k in p for k in ("f", "e", "y", "k")))
        providers = sum(s["us"]["providers"] for s in BUNDLE["settings"] if s["key"] != "nursing_homes")
        self.assertIn(f"({total:,} of {providers:,})", _text(us[3]))
        self.assertEqual(_text(us[4]), f"{PRACTICES['records']:,}")
