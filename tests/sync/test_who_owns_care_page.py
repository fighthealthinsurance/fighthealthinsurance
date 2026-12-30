"""The Who owns your care page: its numbers come from static/owner_types.json."""

import json
import re
from pathlib import Path

from django.test import TestCase
from django.urls import reverse

from fighthealthinsurance.views import _owner_type_row, owner_types_numbers

ROOT = Path(__file__).resolve().parents[2]
BUNDLE = json.loads((ROOT / "fighthealthinsurance" / "static" / "owner_types.json").read_text())
SCRIPT = (ROOT / "fighthealthinsurance" / "static" / "js" / "who_owns_care.js").read_text()


class OwnerTypeRowTest(TestCase):
    def test_shares_are_of_all_providers_and_the_sign_is_of_for_profit(self):
        row = _owner_type_row({"providers": 200, "government": 20, "nonprofit": 80, "for_profit": 99, "unclear": 1, "not_given": 0, "for_profit_with_sign": 33, "other_with_sign": 2})
        self.assertEqual([t["share"] for t in row["types"]], ["10%", "40%", "50%"])
        self.assertEqual(row["other"]["share"], "under 1%")
        self.assertEqual(row["sign"]["of_for_profit"], "33%")
        self.assertEqual(row["sign"]["elsewhere"], "2")
        self.assertEqual(row["top"]["key"], "for_profit")

    def test_no_sign_count_means_not_assessed_and_an_empty_place_does_not_divide_by_zero(self):
        row = _owner_type_row({"providers": 0, "government": 0, "nonprofit": 0, "for_profit": 0, "unclear": 0, "not_given": 0})
        self.assertIsNone(row["sign"])
        self.assertIsNone(row["top"])
        self.assertEqual(row["types"][0]["share"], "0%")


class WhoOwnsCarePageTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        response = cls.client_class().get(reverse("who-owns-care"))
        cls.status = response.status_code
        cls.html = response.content.decode()

    def _section(self, section_id):
        match = re.search(rf'<section[^>]*id="{section_id}".*?</section>', self.html, re.S)
        self.assertIsNotNone(match, section_id)
        return match.group(0)

    def test_the_page_renders_at_its_address(self):
        self.assertEqual(self.status, 200)
        self.assertEqual(reverse("who-owns-care"), "/who-owns-your-care")

    def test_sections_come_in_the_agreed_order_with_action_before_the_lookup(self):
        order = [self.html.index(f'<section class="fhi-stack" id="{name}"') for name in ("owners", "act", "lookup", "research", "states", "limits", "sources")]
        self.assertEqual(order, sorted(order))

    def test_state_laws_speak_for_the_recent_laws_only_and_cite_the_federal_report(self):
        states = self._section("states")
        for item in ("states-refuse", "states-notice", "states-vermont", "states-older", "states-rest", "states-public", "states-federal-count", "states-federal", "states-cms"):
            self.assertIn(f'id="{item}"', states)
        self.assertIn("Older state rules can also apply.", states)
        self.assertIn("(Government report, HHS, 2025)", states)
        self.assertIn(reverse("private-equity") + "#states", states)
        self.assertIn("hhs-consolidation", self.html[self.html.index('id="method-states"') :])

    def test_every_one_of_the_fourteen_states_is_placed_in_the_list(self):
        states = self._section("states")
        self.assertIn("Fourteen states have recent laws", states)
        placed = {
            "states-refuse": {"Oregon", "New Mexico", "Rhode Island", "Maine", "Minnesota"},
            "states-notice": {"California", "Connecticut", "Illinois", "Indiana", "Massachusetts", "Nevada", "New York", "Washington"},
            "states-vermont": {"Vermont"},
        }
        self.assertEqual(len(set().union(*placed.values())), 14)
        for item, names in placed.items():
            text = re.search(rf'<li id="{item}">.*?</li>', states, re.S).group(0)
            for name in names:
                self.assertIn(name, text, item)

    def test_the_bill_rights_line_and_the_date_sit_above_the_first_numbers(self):
        top = self.html[: self.html.index('id="oc-numbers"')]
        self.assertIn("Surprise-bill protections apply whoever the owner is.", top)
        self.assertIn("Numbers and links checked December 22, 2026.", top)

    def test_each_kind_of_care_shows_the_bundle_counts_for_the_country(self):
        for s in BUNDLE["settings"]:
            row = re.search(rf'<tr data-oc-kind="{s["key"]}">.*?</tr>', self.html, re.S).group(0)
            cells = [re.sub(r"<[^>]+>", "", c).strip() for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)]
            us = s["us"]
            self.assertEqual(cells[0], f"{us['providers']:,}")
            for cell, key in zip(cells[1:4], ("government", "nonprofit", "for_profit")):
                self.assertTrue(cell.startswith(f"{us[key]:,} ("), (s["key"], key, cell))
            self.assertEqual(cells[4], f"{us['for_profit_with_sign']:,}" if "for_profit_with_sign" in us else "Not assessed")
            self.assertEqual(cells[5], f"{us['unclear'] + us['not_given']:,}")

    def test_private_equity_is_a_share_of_for_profit_and_nursing_homes_say_not_assessed(self):
        owners = self._section("owners")
        for s in BUNDLE["settings"]:
            note = re.search(rf'id="owners-{s["key"]}-sign">(.*?)</p>', owners, re.S).group(1)
            if s["key"] == "nursing_homes":
                self.assertIn("not assessed here", note)
            else:
                share = round(100 * s["us"]["for_profit_with_sign"] / s["us"]["for_profit"])
                self.assertIn(f"Of the for-profit ones, <b data-oc=\"sign.of_for_profit\">{share}%</b>", note)
        self.assertIn("no sign doesn't mean no private equity", owners)

    def test_without_javascript_the_hatch_is_drawn_and_the_picker_is_off(self):
        owners = self._section("owners")
        for s in BUNDLE["settings"]:
            if "for_profit_with_sign" in s["us"]:
                part = 100 * s["us"]["for_profit_with_sign"] / s["us"]["for_profit"]
                self.assertIn(f'<b data-oc-part style="width:{part:.2f}%">', owners[owners.index(f'id="owners-{s["key"]}"') :])
        self.assertIn('id="oc-place" disabled', owners)
        self.assertIn("pick.disabled = false", SCRIPT)

    def test_a_state_with_none_of_a_kind_carries_zeros_not_blanks(self):
        row = _owner_type_row({"providers": 0, "government": 0, "nonprofit": 0, "for_profit": 0, "unclear": 0, "not_given": 0, "for_profit_with_sign": 0, "other_with_sign": 0})
        self.assertEqual((row["providers"], row["sign"]["of_for_profit"], row["sign"]["part"]), ("0", "0%", "0.00"))

    def test_the_picker_lists_every_state_and_the_page_carries_each_states_rows(self):
        self.assertEqual(len(re.findall(r"<option value=", self._section("owners"))), 52)
        data = json.loads(re.search(r'<script id="owner-types-data" type="application/json">(.*?)</script>', self.html, re.S).group(1))
        self.assertEqual(len(data), 52)
        texas = next(s for s in BUNDLE["settings"] if s["key"] == "hospitals")["by_state"]["TX"]
        self.assertEqual(data["TX"]["hospitals"]["providers"], f"{texas['providers']:,}")
        self.assertEqual(data["US"], owner_types_numbers()["by_place"]["US"])

    def test_the_picker_reads_the_rows_the_page_carries(self):
        picker = SCRIPT[: SCRIPT.index("// The provider lookup")]
        self.assertIn("owner-types-data", picker)
        self.assertNotIn("fetch(", picker)

    def test_the_lookup_form_points_at_the_state_files_and_names_no_owner(self):
        form = re.search(r'<form class="oc-lookup" id="owner-form"[^>]*>.*?</form>', self.html, re.S).group(0)
        self.assertRegex(form, r'data-src="[^"]*owner_lookup/"')
        version = json.loads((ROOT / "fighthealthinsurance" / "static" / "owner_lookup" / "version.json").read_text())["version"]
        self.assertIn(f'data-version="{version}"', form)
        # A late answer for another state, good or bad, must not write over this one.
        self.assertEqual(SCRIPT.count("if (state.value === st)"), 2)
        self.assertIn(f'data-detail="{reverse("private-equity")}#lookup"', form)
        self.assertEqual(len(re.findall(r"<option value=", form)), 52 + 5)
        self.assertNotIn(" name=", form)
        lookup = self._section("lookup")
        self.assertIn("It names no owner.", lookup)
        self.assertIn("No sign doesn't mean no private equity.", lookup)
        self.assertIn("No sign of private equity found in our sources. That doesn\\u2019t mean there is none.", SCRIPT)
        self.assertIn("not assessed for nursing homes", SCRIPT)
        self.assertIn("data.as_of", SCRIPT)
        self.assertIn("textContent", SCRIPT)
        self.assertNotIn("innerHTML", SCRIPT)

    def test_the_private_equity_lookup_stays_on_the_private_equity_page(self):
        other = self.client.get(reverse("private-equity")).content.decode()
        self.assertIn('id="lookup-form"', other)
        self.assertNotIn('id="lookup-form"', self.html)

    def test_research_names_no_single_verdict_and_every_finding_has_a_source_line(self):
        research = self._section("research")
        self.assertIn("None of this rates a single provider.", research)
        findings = re.findall(r'<li id="find-[^"]+">.*?</li>', research, re.S)
        self.assertGreaterEqual(len(findings), 10)
        for finding in findings:
            self.assertIn('<span class="dw-note">', finding)
            self.assertRegex(finding, r'<span class="dw-note">[^<]*<a href="https://')
        for card in ("research-for-profit", "research-nonprofit", "research-government"):
            self.assertIn(f'id="{card}"', research)

    def test_the_checklist_is_the_one_the_private_equity_page_uses(self):
        other = self.client.get(reverse("private-equity")).content.decode()
        self.assertIn("Five questions to ask any provider", self.html)
        self.assertEqual(len(re.findall(r"<li>", self.html[self.html.index('id="act-ask"') : self.html.index('id="act-bills"')])), 5)
        for marker in ('id="act-by-care"', 'id="act-bills"', 'id="act-ask"'):
            self.assertEqual(self.html.count(marker), 1)
            self.assertEqual(other.count(marker), 1)

    def test_the_surprise_bill_line_links_the_cms_page_for_patients(self):
        # cms.gov/nosurprises is CMS's page for providers and plans.
        item = re.search(r'<li id="act-surprise-bills">.*?</li>', self.html, re.S)
        self.assertIsNotNone(item)
        self.assertIn(
            'href="https://www.cms.gov/initiatives/your-patient-rights/medical-bill-rights"',
            item.group(0),
        )

    def test_no_owner_or_firm_is_named(self):
        for s in BUNDLE["settings"]:
            self.assertEqual(set(s) - {"key", "label", "as_of", "government_read", "us", "by_state"}, set())


class OwnershipPagesAreFindableTest(TestCase):
    def test_the_sitemap_lists_both_pages(self):
        from fighthealthinsurance.sitemap import StaticViewSitemap

        items = StaticViewSitemap().items()
        self.assertIn("who-owns-care", items)
        self.assertIn("private-equity", items)

    def test_each_page_links_the_other_number_pages_and_not_itself(self):
        owners = self.client.get(reverse("who-owns-care")).content.decode()
        pe = self.client.get(reverse("private-equity")).content.decode()
        self.assertIn('id="related-coverage-costs"', owners)
        self.assertNotIn('id="related-who-owns-care"', owners)
        self.assertIn('id="related-who-owns-care"', pe)
        self.assertIn('id="related-coverage-costs"', pe)
        self.assertIn('id="related-private-equity"', owners)
        self.assertNotIn('id="related-private-equity"', pe)

    def test_coverage_costs_links_who_owns_your_care(self):
        page = self.client.get(reverse("coverage-costs")).content.decode()
        self.assertIn('id="related-who-owns-care"', page)
