"""The privacy policy says where the on-device model's files come from.

When a person turns on better text recognition on the scan page, their
browser downloads the model files from Hugging Face, which then sees the
download request and nothing else. The policy must say so, say what stays
private, link Hugging Face's own policy, and carry the date of that change;
the printed PDF is made from this page, so the page is the source of truth.
"""

from bs4 import BeautifulSoup
from django.test import Client, TestCase
from django.urls import reverse


class PrivacyPolicyNamesTheModelHostTest(TestCase):
    def setUp(self):
        body = Client().get(reverse("privacy_policy")).content.decode("utf-8")
        self.page = BeautifulSoup(body, "html.parser")
        self.text = " ".join(self.page.get_text(" ").split())

    def test_the_disclosure_sits_in_the_content_delivery_bullet(self):
        bullet = next(
            (li for li in self.page.find_all("li") if "Content Delivery" in li.get_text()),
            None,
        )
        self.assertIsNotNone(bullet, "the content delivery bullet is gone")
        bullet_text = " ".join(bullet.get_text(" ").split())
        self.assertIn("your browser downloads the AI model files from Hugging Face", bullet_text)
        self.assertIn("but not your documents or your text", bullet_text)
        link = bullet.find("a", href="https://huggingface.co/privacy")
        self.assertIsNotNone(link, "Hugging Face's privacy policy is not linked")
        self.assertIn("Hugging Face", link.get_text(strip=True))

    def test_the_option_is_named_as_it_appears_on_the_scan_page(self):
        self.assertIn("better text recognition for photos and scans on the scan page", self.text)

    def test_the_date_moved_with_the_change(self):
        # Moved again on 2026-11-07, when OpenRouter joined the AI providers
        # and the search services were named.
        self.assertIn("Last updated: November 7, 2026", self.text)
        self.assertNotIn("October 5, 2026", self.text)

    def test_the_deletion_right_says_anonymous_totals_survive(self):
        # Since the status counters (#1017) a deletion request leaves
        # count-only totals behind; the right says so, in one plain sentence,
        # right after the request link.
        deletion = next(li for li in self.page.find_all("li") if "Deletion" in li.get_text() and "remove_data" in li.decode())
        text = " ".join(deletion.get_text(" ").split())
        self.assertIn(
            "We keep anonymous totals of how much work the service has done, such as how many appeals it has generated; "
            "they contain no information about you and are not affected by your request.",
            text,
        )

    def test_no_em_dash_entered_with_the_change(self):
        bullet = next(li for li in self.page.find_all("li") if "Content Delivery" in li.get_text())
        self.assertNotIn("—", bullet.get_text())


class PrivacyPolicyNamesTheSearchServicesTest(TestCase):
    def test_the_search_services_bullet_names_what_is_sent_and_to_whom(self):
        body = Client().get(reverse("privacy_policy")).content.decode("utf-8")
        page = BeautifulSoup(body, "html.parser")
        bullet = next(
            (
                li
                for li in page.find_all("li")
                if "Research and Search Services" in li.get_text()
            ),
            None,
        )
        self.assertIsNotNone(bullet, "no search services disclosure")
        text = " ".join(bullet.get_text(" ").split())
        self.assertIn(
            "searches may be conducted using external services (like PubMed, "
            "OpenRouter web search, Serpent API, and similar services)",
            text,
        )
        self.assertIn(
            "In chat, what is searched for can be decided automatically by the "
            "AI assistant; in the appeal flow, the search is normally just the "
            "procedure and diagnosis, sometimes with the name of the insurance "
            "company.",
            text,
        )


class AboutAiPageDisclosesSearchesTest(TestCase):
    def test_the_page_says_searches_run_whatever_the_outside_models_choice(self):
        body = Client().get(reverse("about-ai")).content.decode("utf-8")
        text = " ".join(BeautifulSoup(body, "html.parser").get_text(" ").split())
        self.assertIn(
            "Searches may be conducted using external services (like PubMed, "
            "OpenRouter web search, Serpent API, and similar) either way.",
            text,
        )
