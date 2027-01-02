"""The optional choices on the scan page are still as the person left them
when the flow's Back link brings them back to it.

The page used to come back with its defaults, so someone who had turned
outside AI services off turned them on again by pressing Submit.
remembered_options.ts does the same for the browser's own Back button
(test_letter_details_behaviour.py).
"""

from bs4 import BeautifulSoup
from django.test import TestCase
from django.urls import reverse

from fighthealthinsurance.models import Denial
from tests.back_links import back_link

EMAIL = "choices@example.com"
AGREEMENTS = ("pii", "privacy", "tos", "personalonly")
OPTIONS = (
    "store_raw_email",
    "use_external_models",
    "subscribe",
    "referral_source",
    "referral_source_details",
)


class GoingBackKeepsTheChoicesTest(TestCase):
    def _back(self, **case):
        denial = Denial.objects.create(
            denial_text="Denied.",
            hashed_email=Denial.get_hashed_email(EMAIL),
            **case,
        )
        return self._page(back_link(self.client, "scan", denial, EMAIL))

    def _page(self, url):
        return BeautifulSoup(self.client.get(url).content, "html.parser")

    def test_outside_ai_stays_off(self):
        box = self._back(use_external=False).find(id="use_external_models")
        self.assertFalse(box.has_attr("checked"))

    def test_outside_ai_stays_on(self):
        box = self._back(use_external=True).find(id="use_external_models")
        self.assertTrue(box.has_attr("checked"))

    def test_keep_my_email_stays_ticked(self):
        box = self._back(raw_email=EMAIL).find(id="store_raw_email")
        self.assertTrue(box.has_attr("checked"))

    def test_keep_my_email_stays_unticked(self):
        box = self._back().find(id="store_raw_email")
        self.assertFalse(box.has_attr("checked"))

    def test_how_they_heard_of_us_stays(self):
        page = self._back(
            referral_source="Friend or Family", referral_source_details="A cousin"
        )
        picked = page.find(id="referral_source").find("option", selected=True)
        self.assertEqual(picked["value"], "Friend or Family")
        self.assertEqual(page.find(id="referral_source_details")["value"], "A cousin")

    def test_the_browser_leaves_what_the_case_says_alone(self):
        page = self._back(use_external=False)
        kept = {name for name in OPTIONS if page.find(id=name).get("data-kept")}
        self.assertEqual(kept, set(OPTIONS) - {"subscribe"})

    def test_a_plain_visit_leaves_every_choice_to_the_browser(self):
        page = self._page(reverse("scan"))
        for name in OPTIONS:
            with self.subTest(option=name):
                option = page.find(id=name)
                self.assertEqual(option["data-remember"], "option")
                self.assertFalse(option.has_attr("data-kept"))

    def test_the_boxes_to_agree_to_are_asked_again(self):
        page = self._back()
        for name in AGREEMENTS:
            with self.subTest(box=name):
                box = page.find(id=name)
                self.assertFalse(box.has_attr("checked"))
                self.assertFalse(box.has_attr("data-remember"))

    def test_a_form_sent_back_keeps_how_they_heard_of_us(self):
        response = self.client.post(
            reverse("process"),
            {"email": EMAIL, "denial_text": "", "referral_source": "Other"},
        )
        page = BeautifulSoup(response.content, "html.parser")
        picked = page.find(id="referral_source").find("option", selected=True)
        self.assertEqual(picked["value"], "Other")
        box = page.find(id="use_external_models")
        self.assertFalse(box.has_attr("checked"))
        self.assertEqual(box["data-kept"], "server")
