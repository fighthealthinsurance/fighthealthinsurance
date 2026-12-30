"""Daily totals for the ownership pages' lookups (lookup_counts.py)."""

import datetime
import re
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from fighthealthinsurance import lookup_counts
from fighthealthinsurance.models import LookupCount
from fighthealthinsurance.staff_views import AdminStatusView

TODAY = datetime.date(2026, 12, 29)


class CountLookupViewTest(TestCase):
    def post(self, data, **headers):
        client = Client(enforce_csrf_checks=True)
        return client.post(reverse("lookup-count"), data, **headers)

    def test_a_known_event_adds_one_without_a_csrf_token(self):
        self.assertEqual(
            self.post({"lookup": "owners", "event": "found"}).status_code, 204
        )
        self.assertEqual(LookupCount.objects.get().count, 1)

    def test_a_made_up_name_is_refused_and_stores_nothing(self):
        for data in (
            {},
            {"lookup": "owners", "event": "Rebecca Lee Crumpler"},
            {"lookup": "elsewhere", "event": "found"},
        ):
            with self.subTest(data=data):
                self.assertEqual(self.post(data).status_code, 400)
        self.assertFalse(LookupCount.objects.exists())

    def test_another_site_cannot_add_to_a_total(self):
        response = self.post(
            {"lookup": "owners", "event": "up"}, HTTP_SEC_FETCH_SITE="cross-site"
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(LookupCount.objects.exists())

    def test_past_the_minutes_limit_nothing_is_added(self):
        spent = {"minute": 5, "used": 1}
        with (
            mock.patch.object(lookup_counts, "MAX_PER_MINUTE", 2),
            mock.patch.object(lookup_counts, "_budget", spent),
            mock.patch.object(lookup_counts.time, "monotonic") as clock,
        ):
            clock.return_value = 5 * 60
            codes = [
                self.post({"lookup": "owners", "event": "up"}).status_code
                for _ in range(2)
            ]
            clock.return_value = 6 * 60
            codes.append(self.post({"lookup": "owners", "event": "up"}).status_code)
        self.assertEqual(codes, [204, 429, 204])
        self.assertEqual(LookupCount.objects.get().count, 2)

    def test_reading_the_address_is_refused(self):
        self.assertEqual(self.client.get(reverse("lookup-count")).status_code, 405)

    def test_it_sets_no_cookie(self):
        response = self.post({"lookup": "owners", "event": "up"})
        self.assertFalse(response.cookies)


class SummaryTest(TestCase):
    def test_events_on_one_day_share_a_row(self):
        for _ in range(3):
            lookup_counts.bump("owners", "up", day=TODAY)
        self.assertEqual(LookupCount.objects.get().count, 3)

    def test_each_window_holds_its_own_days(self):
        for days_ago in (0, 6, 7, 29, 30):
            lookup_counts.bump(
                "owners", "found", day=TODAY - datetime.timedelta(days=days_ago)
            )
        found = [name for name, _ in lookup_counts.EVENTS].index("found")
        rows = lookup_counts.summary(today=TODAY)[:3]
        self.assertEqual([row["cells"][found] for row in rows], [2, 4, 5])

    def test_a_lookup_nobody_used_shows_zeros(self):
        rows = lookup_counts.summary(today=TODAY)
        self.assertEqual(len(rows), 9)
        self.assertFalse(any(any(row["cells"]) for row in rows))


class FeedbackOnThePagesTest(TestCase):
    def test_each_lookup_has_its_thumbs_and_every_event_is_known(self):
        for url, names in (
            ("who-owns-care", ["owners"]),
            ("private-equity", ["practice-zips", "private-equity"]),
        ):
            with self.subTest(url=url):
                html = self.client.get(reverse(url)).content.decode()
                self.assertEqual(
                    sorted(re.findall(r'data-lookup-feedback="([^"]+)"', html)), names
                )
                events = set(re.findall(r'data-event="([^"]+)"', html))
                self.assertEqual(
                    events, {"up", "down", "not-listed", "unclear", "looks-wrong"}
                )
                self.assertLess(
                    html.index("js/lookup_feedback"),
                    html.index(
                        "js/who_owns_care"
                        if url == "who-owns-care"
                        else "js/private_equity."
                    ),
                )


class StaffPageTest(TestCase):
    def test_the_status_page_shows_the_totals(self):
        LookupCount.objects.create(day=TODAY, lookup="owners", event="up", count=4321)
        staff = get_user_model().objects.create_user(
            username="rebecca-lee-crumpler", password="x", is_staff=True
        )
        self.client.force_login(staff)
        # Only this section: the page's other panels check live services.
        context = {"lookups": AdminStatusView._lookup_status()}
        with mock.patch.object(
            AdminStatusView, "get_context_data", return_value=context
        ):
            html = self.client.get(reverse("admin_status")).content.decode()
        section = html.split('id="lookups"')[1].split("</table>")[0]
        self.assertIn("Thumbs up", section)
        self.assertIn('<td class="num">4321</td>', section)
