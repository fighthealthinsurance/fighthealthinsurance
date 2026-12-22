"""The number pages carry what their sources published in November 2026.

Each was shown as projected, proposed or not out yet: Medicare's Part B
premium, the FSA limit, Families USA's weighted price change, the 2028
negotiated drug prices, Farxiga's last year at its Medicare price, and
Pennsylvania's report on 2025 claims.
"""

import json
import pathlib

from django.test import TestCase
from django.urls import reverse

REPO = pathlib.Path(__file__).resolve().parents[2]


def _page(name: str) -> str:
    from django.test import Client

    return Client().get(reverse(name)).content.decode()


class CoverageChangesTest(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.html = _page("coverage-changes")

    def test_the_part_b_premium_is_the_official_one(self):
        self.assertIn("The Part B premium is $209.40 a month,", self.html)
        self.assertNotIn("209.50", self.html)

    def test_the_fsa_limit_is_out(self):
        self.assertIn("The 2027 FSA limit is $3,500,", self.html)
        self.assertIn("carry over up to $700", self.html)
        self.assertNotIn("isn't out yet", self.html)

    def test_what_is_out_is_no_longer_listed_as_unknown(self):
        start = self.html.index('id="unknowns"')
        unknowns = self.html[start : self.html.index("</section>", start)]
        self.assertNotIn("Part B", unknowns)
        self.assertNotIn("FSA", unknowns)

    def test_the_weighted_price_change_says_it_mixes_final_and_proposed(self):
        self.assertIn("is 14.6%, with final rates in some states and proposed rates in others.", self.html)

    def test_the_new_sources_are_linked(self):
        for source in ("2027-medicare-parts-b-premiums-deductibles", "rp-26-35.pdf", "familiesusa.org/resources/aca-marketplace-premium-rate-tracker"):
            self.assertIn(source, self.html)
        self.assertNotIn("cms.gov/oact/tr/2026", self.html)


class CoverageCostsTest(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.html = _page("coverage-costs")

    def test_no_projected_part_b_figure_is_left_as_the_figure(self):
        self.assertNotIn("Projected, Medicare Trustees", self.html)
        self.assertEqual(self.html.count("<b>$209.50</b>"), 0)

    def test_part_b_is_no_longer_still_to_come(self):
        self.assertNotIn('id="pending-part-b"', self.html)

    def test_the_mixed_label_is_explained(self):
        self.assertIn("<b>Mixed:</b> final rates in some states, proposed in others;", self.html)


class DenialWatchTest(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.html = _page("denial-watch")

    def test_the_2028_prices_are_given_as_published(self):
        self.assertIn("$150 for Trulicity and $8,650 each for Kisqali and Verzenio, from January 1, 2028", self.html)
        self.assertNotIn("due to publish the 2028 prices", self.html)
        self.assertIn("fact-sheet-negotiated-prices-ipay-2028.pdf", self.html)

    def test_farxiga_has_its_end_date(self):
        self.assertIn("Xarelto's ends after 2026 and Farxiga's after 2027,", self.html)
        self.assertIn("so its price applies through December 31, 2027", self.html)

    def test_pennsylvanias_2025_report_is_quoted_not_recalculated(self):
        self.assertIn("15,652,102 claims received and 2,715,478 denied", self.html)
        self.assertIn("the chart and table still show 2024", self.html)
        # The report's in-network received count equals its all-claims count, so we don't use it.
        self.assertNotIn("2,624,954", self.html)


class NewFiguresTest(TestCase):
    """Five figures added in November 2026, each with its label, source and date."""

    def test_job_plan_deductible_is_on_the_costs_page(self):
        html = _page("coverage-costs")
        self.assertIn("$1,955 for one person, among workers whose plan has one.", html)

    def test_self_funded_share_and_the_denial_survey_are_on_denial_watch(self):
        html = _page("denial-watch")
        start = html.index('id="job-plan-numbers"')
        items = html[start : html.index("</ul>", start)]
        self.assertIn("71% of workers with job-based coverage are in a self-funded plan in 2026", items)
        self.assertIn("(Survey, KFF, October 22, 2026)", items)
        # The Labor Department's advisors don't handle government or church plans.
        self.assertIn("For a private employer's plan (not a government or church plan), the U.S. Labor Department's", items)
        self.assertIn(
            "21% of working-age adults with private insurance said they or a family member were denied coverage "
            "for care a doctor recommended in the past year.",
            items,
        )
        self.assertIn("30% got the care approved and a quarter got approval for a different kind of care.", items)
        self.assertIn("(Survey, Commonwealth Fund, June 4, 2026)", items)

    def test_medicare_advantage_appeals_say_their_year(self):
        html = _page("denial-watch")
        start = html.index('id="pa-appeals"')
        note = html[start : html.index("</p>", start)]
        self.assertIn("In Medicare Advantage, few denials are appealed, and most appeals are overturned at least in part.", note)
        self.assertIn("In 2024, insurers denied 4.1 million prior authorization requests in full or in part,", note)
        self.assertIn("11.5% of those denials were appealed, and 80.7% of the appeals were overturned in full or in part.", note)
        self.assertNotIn("people", note)
        self.assertIn("The plan rates below are for 2025.", note)

    def test_job_coverage_access_is_on_the_open_enrollment_page(self):
        html = _page("open-enrollment")
        self.assertIn("71% of private industry workers had access to a medical plan through their job, and 46% took part in one.", html)
        self.assertIn("Access was 87% for full-time workers and 23% for part-time workers.", html)
        self.assertIn("(Official, U.S. Bureau of Labor Statistics, September 25, 2026)", html)

    def test_each_new_figure_has_its_source_in_sources_and_method(self):
        for name, link in (
            ("denial-watch", "commonwealthfund.org/publications/surveys/2026/jun/"),
            ("denial-watch", "medicare-advantage-insurers-made-nearly-53-million"),
            ("denial-watch", "kff.org/health-costs/2026-employer-health-benefits-survey/"),
            ("open-enrollment", "bls.gov/news.release/ebs2.nr0.htm"),
        ):
            html = _page(name)
            sources = html[html.index('id="sources"') :]
            self.assertIn(link, sources, name)


class DrugPriceTagsInThePagesDataTest(TestCase):
    """The tags come from the data the page reads, so the end date shows wherever the drug does."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        drugs = json.loads((REPO / "fighthealthinsurance" / "static" / "denial_watch.json").read_text())["drugs"]
        cls.tags = {}
        for rows in drugs.values():
            if isinstance(rows, list):
                for row in rows:
                    if "medicare_price" in row:
                        cls.tags.setdefault(row["Brnd_Name"], []).append(row["medicare_price"])

    def test_farxigas_tag_ends_in_2027_in_every_list_that_shows_it(self):
        self.assertGreaterEqual(len(self.tags["Farxiga"]), 2)
        for tag in self.tags["Farxiga"]:
            self.assertEqual(tag, {"from": 2026, "until": 2027, "label": "Medicare price 2026 to 2027"})

    def test_the_2028_drugs_are_no_longer_only_picked(self):
        for brand in ("Trulicity", "Kisqali", "Verzenio"):
            for tag in self.tags[brand]:
                self.assertEqual(tag, {"from": 2028, "until": None, "label": "Medicare price from 2028"}, brand)

    def test_no_tag_still_says_picked(self):
        labels = {tag["label"] for tags in self.tags.values() for tag in tags}
        self.assertFalse([label for label in labels if label.startswith("Picked")])
