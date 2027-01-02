"""The public pages tell apart what the site looks up (clinical evidence and
coverage policies) and what it never fetches (the person's medical records)."""

from bs4 import BeautifulSoup
from django.test import TestCase
from django.urls import reverse

from fighthealthinsurance.agent_docs import build_llms_txt


class ResearchAndRecordsCopyTest(TestCase):
    def _soup(self, name: str) -> BeautifulSoup:
        response = self.client.get(reverse(name))
        self.assertEqual(response.status_code, 200)
        return BeautifulSoup(response.content, "html.parser")

    def test_home_has_a_card_for_each_of_the_three(self):
        cards = self._soup("root").select("#research-and-records .fhi-card")
        self.assertEqual(
            [card["id"] for card in cards],
            ["clinical-evidence-home", "policy-analysis-home", "medical-records-home"],
        )

    def test_every_link_to_a_section_lands_on_it(self):
        targets = {
            reverse("faq"): self._soup("faq"),
            reverse("about-ai"): self._soup("about-ai"),
        }
        for name in ("root", "faq", "about-ai", "understand_policy"):
            found = 0
            for link in self._soup(name).find_all("a", href=True):
                path, _, anchor = link["href"].partition("#")
                if anchor and path in targets:
                    found += 1
                    with self.subTest(page=name, href=link["href"]):
                        self.assertIsNotNone(targets[path].find(id=anchor))
            self.assertGreater(found, 0, name)

    def test_faq_says_we_do_not_get_records(self):
        heading = self._soup("faq").find(id="medical-records")
        answer = heading.find_next_sibling("p").get_text(" ", strip=True)
        self.assertTrue(answer.startswith("No."))

    def test_faq_quotes_the_health_history_checkbox(self):
        from django.template.loader import get_template

        label = "Use this in my appeal letter"
        self.assertIn(label, self._soup("faq").get_text())
        self.assertIn(label, get_template("health_history.html").template.source)

    def test_llms_txt_says_records_are_not_fetched(self):
        self.assertIn("Medical records: not fetched.", build_llms_txt())
