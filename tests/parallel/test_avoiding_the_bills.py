"""The Avoiding the Bills page (insurance navigation, very early)."""

from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils.html import escape

from fighthealthinsurance.avoiding_bills import (
    CHAT_SLUG,
    EMERGENCY_RULES,
    HEALTH_CENTER_FINDER_URL,
    LETTERS,
    LOWER_COST_CARE,
    PAGE_TITLE,
    PROTECTIONS,
    REMINDERS,
)
from fighthealthinsurance.hospital_ownership import load_ownership
from fighthealthinsurance.views import StaticIshView

# The test configuration uses DummyCache, which would never serve a cached page.
LOCMEM_CACHE = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "avoiding-the-bills-staging",
    }
}


class AvoidingTheBillsPageTest(TestCase):
    def setUp(self):
        self.response = self.client.get(reverse("avoiding-the-bills"))
        self.html = self.response.content.decode()

    def test_the_page_renders_with_its_title(self):
        self.assertEqual(self.response.status_code, 200)
        self.assertContains(self.response, PAGE_TITLE)

    def test_the_page_says_it_is_a_very_early_work_in_progress(self):
        self.assertIn("Very early work in progress", self.html)
        self.assertIn("This page is a very early work in progress", self.html)

    def test_the_page_says_it_is_insurance_navigation_not_care_navigation(self):
        self.assertIn("insurance navigation, not care navigation", self.html)
        self.assertIn("can't tell you what care you need", self.html)

    def test_the_page_sends_emergencies_to_911(self):
        self.assertIn('id="emergency"', self.html)
        self.assertIn('<a href="tel:911">911</a>', self.html)

    def test_the_hero_says_to_call_911(self):
        hero = self.html.split('id="avoiding-bills-hero"')[1].split("</section>")[0]
        self.assertIn('href="tel:911"', hero)

    def test_emergency_and_urgent_care_come_before_everything_else(self):
        # Nobody should read about directories in an emergency.
        anchors = ("emergency", "urgent-care", "wip-notice", "before-care", "protections")
        positions = [self.html.index(f'id="{anchor}"') for anchor in anchors]
        self.assertEqual(positions, sorted(positions))

    def test_the_page_offers_urgent_care_for_what_is_not_an_emergency(self):
        urgent = self.html.split('id="urgent-care"')[1].split("</div>")[0]
        self.assertIn("Urgent care</strong> is an option", urgent)

    def test_every_emergency_rule_is_on_the_page_with_its_source(self):
        for rule in EMERGENCY_RULES:
            self.assertIn(f'id="rule-{rule.slug}"', self.html)
            self.assertIn(rule.source_url, self.html)

    def test_every_lower_cost_option_is_on_the_page_with_its_source(self):
        for option in LOWER_COST_CARE:
            self.assertIn(f'id="lower-cost-{option.slug}"', self.html)
            self.assertIn(option.source_url, self.html)

    def test_the_zip_box_goes_to_the_federal_finder_and_not_to_us(self):
        form = self.html.split('id="health-center-search"')[1].split("</form>")[0]
        self.assertIn(f'action="{HEALTH_CENTER_FINDER_URL}" method="get"', form)
        self.assertIn('name="zip"', form)

    def test_every_reported_hospital_is_on_the_page(self):
        section = self.html.split('id="who-owns-it"')[1].split("</section>")[0]
        for hospitals in load_ownership().by_state.values():
            for hospital in hospitals:
                self.assertIn(escape(hospital.name), section)

    def test_the_page_says_the_ownership_list_misses_hospitals(self):
        limits = self.html.split('id="ownership-limits"')[1].split("</div>")[0]
        self.assertIn("This list misses a lot", limits)
        self.assertIn("November 12, 2026", limits)

    def test_the_page_says_it_cannot_check_a_doctor_yet(self):
        self.assertIn("can't look up your plan or check your doctor yet", self.html)

    def test_every_letter_is_on_the_page(self):
        for letter in LETTERS:
            self.assertIn(f'id="letter-text-{letter.slug}"', self.html)

    def test_every_rule_is_on_the_page_with_its_citation(self):
        for protection in PROTECTIONS:
            self.assertIn(f'id="rule-{protection.slug}"', self.html)
            self.assertIn(protection.source_url, self.html)

    def test_the_chat_link_carries_the_pages_attribution_slug(self):
        self.assertIn(f"{reverse('chat')}?microsite_slug={CHAT_SLUG}", self.html)

    def test_in_page_links_point_at_anchors_that_exist(self):
        for anchor in ("letter-written-network-answer", "rule-continuity-of-care", "got-a-bill", "before-care"):
            self.assertIn(f'id="{anchor}"', self.html)

    def test_every_reminder_is_on_the_page(self):
        for reminder in REMINDERS:
            self.assertIn(escape(reminder.heading), self.html)
            self.assertIn(escape(reminder.text), self.html)

    def test_the_page_warns_the_insurers_list_can_be_out_of_date(self):
        self.assertIn('id="reminder-directory-out-of-date"', self.html)
        self.assertIn("record what it says", self.html)

    def test_the_page_warns_a_network_belongs_to_a_plan_not_a_company(self):
        self.assertIn('id="reminder-plan-not-company"', self.html)
        self.assertIn("Networks belong to plans, not companies", self.html)

    def test_the_reminders_come_before_the_steps(self):
        # Read before someone checks the directory, not after.
        steps = self.html.index("Find your exact plan")
        for reminder in REMINDERS:
            self.assertLess(self.html.index(f'id="reminder-{reminder.slug}"'), steps)


class AvoidingTheBillsStagingTest(TestCase):
    """Off in production: the page is for local testing until it is ready."""

    @override_settings(AVOIDING_THE_BILLS_PAGE_ENABLED=False)
    def test_the_page_is_a_404_when_disabled(self):
        response = self.client.get(reverse("avoiding-the-bills"))
        self.assertEqual(response.status_code, 404)

    @override_settings(AVOIDING_THE_BILLS_PAGE_ENABLED=False)
    def test_options_does_not_reveal_the_page_when_disabled(self):
        response = self.client.options(reverse("avoiding-the-bills"))
        self.assertEqual(response.status_code, 404)

    @override_settings(CACHES=LOCMEM_CACHE)
    def test_a_cached_page_stops_serving_once_disabled(self):
        cache.clear()
        self.addCleanup(cache.clear)
        url = reverse("avoiding-the-bills")
        with patch.object(
            StaticIshView,
            "render_to_response",
            autospec=True,
            side_effect=StaticIshView.render_to_response,
        ) as rendered:
            self.assertEqual(self.client.get(url).status_code, 200)
            self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(
            rendered.call_count, 1, "the second page did not come from the cache"
        )
        with override_settings(AVOIDING_THE_BILLS_PAGE_ENABLED=False):
            self.assertEqual(self.client.get(url).status_code, 404)
