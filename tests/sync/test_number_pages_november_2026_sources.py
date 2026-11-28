"""The number pages carry what their sources published in November 2026.

Each was shown as projected, proposed or not out yet: Medicare's Part B
premium, the FSA limit, Families USA's weighted price change, the 2028
negotiated drug prices, Farxiga's last year at its Medicare price, and
Pennsylvania's report on 2025 claims.
"""

from django.test import TestCase
from django.urls import reverse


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
