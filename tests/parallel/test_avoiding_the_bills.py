"""The Avoiding the Bills page (care navigator, phase 0)."""

from django.test import TestCase
from django.urls import reverse
from django.utils.html import escape

from fighthealthinsurance.avoiding_bills import (
    CHAT_SLUG,
    LETTERS,
    PAGE_TITLE,
    PROTECTIONS,
    REMINDERS,
)


class AvoidingTheBillsPageTest(TestCase):
    def setUp(self):
        self.response = self.client.get(reverse("avoiding-the-bills"))
        self.html = self.response.content.decode()

    def test_the_page_renders_with_its_title(self):
        self.assertEqual(self.response.status_code, 200)
        self.assertContains(self.response, PAGE_TITLE)

    def test_the_page_says_it_is_an_early_work_in_progress(self):
        self.assertIn("Early work in progress", self.html)
        self.assertIn("This page is an early work in progress", self.html)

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
