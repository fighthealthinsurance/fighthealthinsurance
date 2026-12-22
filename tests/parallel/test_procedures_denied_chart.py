"""The denied-procedures chart, as entered and normalized."""

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from fighthealthinsurance.denied_item_normalization import backfill
from fighthealthinsurance.models import Denial

AS_ENTERED = "charts:procedures_denied_chart"
NORMALIZED = "charts:procedures_denied_normalized_chart"


class ProceduresDeniedChartTest(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user(
            username="chart_staff", password="pw", is_staff=True
        )
        self.client.force_login(user)

    def _denials(self, *procedures):
        for procedure in procedures:
            Denial.objects.create(
                denial_text="text", hashed_email="hash", procedure=procedure
            )

    def test_as_entered_keeps_spellings_apart(self):
        self._denials("MRI Scan", "mri  scan", "MRI scan.")
        backfill()
        response = self.client.get(reverse(AS_ENTERED))
        self.assertContains(response, "Total unique procedures: 2<")
        self.assertContains(response, "<td>mri scan.</td>")

    def test_normalized_groups_spellings(self):
        self._denials("MRI Scan", "mri  scan", "MRI scan.")
        backfill()
        response = self.client.get(reverse(NORMALIZED))
        self.assertContains(response, "Total denials with procedures: 3<")
        self.assertContains(response, "Total unique procedures: 1<")

    def test_normalized_counts_the_denials_it_leaves_out(self):
        self._denials("MRI", "Unknown")
        backfill()
        response = self.client.get(reverse(NORMALIZED))
        self.assertContains(response, "no normalized procedure: 1 ")

    def test_normalized_before_the_backfill_says_what_is_missing(self):
        self._denials("MRI")
        response = self.client.get(reverse(NORMALIZED))
        self.assertContains(response, "No procedure data available.")
        self.assertContains(response, "no normalized procedure: 1 ")
        self.assertContains(response, f'href="{reverse(AS_ENTERED)}"')

    def test_each_version_links_to_the_other(self):
        self._denials("MRI")
        backfill()
        for shown, other in ((AS_ENTERED, NORMALIZED), (NORMALIZED, AS_ENTERED)):
            with self.subTest(shown=shown):
                self.assertContains(
                    self.client.get(reverse(shown)), f'href="{reverse(other)}"'
                )

    def test_the_staff_dashboard_links_to_both(self):
        response = self.client.get(reverse("staff_dashboard"))
        self.assertContains(response, f'href="{reverse(AS_ENTERED)}"')
        self.assertContains(response, f'href="{reverse(NORMALIZED)}"')

    def test_normalized_is_staff_only(self):
        self.client.logout()
        self.assertEqual(self.client.get(reverse(NORMALIZED)).status_code, 302)
