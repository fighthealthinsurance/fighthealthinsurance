"""Links say when they open a new tab, say where they lead, and look like links.

From an accessibility audit. A link that opens a new tab without saying so
strands a screen reader user, whose back button then does nothing; the
footer, the share buttons, the consent links, the Send step's free fax
services and the state help page did it. "Click here" and a row of "Visit
Website" buttons say nothing out of context, which is how a screen reader's
list of links reads them. And a link in small print or in the state help
page's contact list had no underline, so only its colour marked it.
"""

import re

from bs4 import BeautifulSoup
from django.template.loader import render_to_string
from django.test import Client, TestCase
from django.urls import reverse

from fighthealthinsurance.models import Denial
from fighthealthinsurance.state_help import get_state_help, get_state_help_slugs
from tests.parallel.test_contrast import load_rules, load_template_rules

NEW_TAB = "(opens in a new tab)"


def _announces_a_new_tab(link) -> bool:
    return NEW_TAB in link.get_text() or NEW_TAB in link.get("aria-label", "")


def _silent_new_tab_links(soup, within=None) -> list[str]:
    root = within or soup
    return [
        str(link)[:120]
        for link in root.find_all("a", target="_blank")
        if not _announces_a_new_tab(link)
    ]


def _soup(response) -> BeautifulSoup:
    return BeautifulSoup(response.content.decode(), "html.parser")


class NewTabLinksSaySoTest(TestCase):
    fixtures = ["./fighthealthinsurance/fixtures/initial.yaml"]

    def test_the_footer(self):
        soup = _soup(Client().get(reverse("about")))
        footer = soup.find("footer")
        self.assertIsNotNone(footer)
        self.assertEqual(_silent_new_tab_links(soup, footer), [])

    def test_the_share_buttons(self):
        soup = BeautifulSoup(
            render_to_string("partials/share_buttons.html"), "html.parser"
        )
        self.assertEqual(_silent_new_tab_links(soup), [])

    def test_the_consent_links(self):
        soup = _soup(Client().get(reverse("explain_denial")))
        form = soup.find("form", id="explain_denial_form")
        self.assertEqual(_silent_new_tab_links(soup, form), [])

    def test_the_free_fax_services_on_the_send_step(self):
        email = "patient@example.com"
        denial = Denial.objects.create(
            denial_text="denied",
            semi_sekret="the-case-secret",
            hashed_email=Denial.get_hashed_email(email),
            insurance_company="Example Health",
            appeal_fax_number="15550000000",
        )
        soup = _soup(
            Client().post(
                reverse("choose_appeal"),
                {
                    "denial_id": denial.denial_id,
                    "email": email,
                    "semi_sekret": denial.semi_sekret,
                    "appeal_text": "Dear Example Health, please cover my MRI.",
                },
            )
        )
        services = [
            link
            for link in soup.find_all("a", target="_blank")
            if "fax" in link.get("href", "")
        ]
        self.assertEqual(len(services), 4)
        self.assertEqual(_silent_new_tab_links(soup), [])

    def test_every_state_help_page(self):
        for slug in get_state_help_slugs():
            with self.subTest(state=slug):
                soup = _soup(Client().get(reverse("state_help", args=[slug])))
                main = soup.find("main") or soup
                self.assertEqual(_silent_new_tab_links(soup, main), [])


class LinksSayWhereTheyLeadTest(TestCase):
    fixtures = ["./fighthealthinsurance/fixtures/initial.yaml"]

    def test_the_state_help_buttons_name_the_organisation(self):
        for slug in get_state_help_slugs():
            state = get_state_help(slug)
            assistance = state.consumer_assistance
            soup = _soup(Client().get(reverse("state_help", args=[slug])))
            with self.subTest(state=slug):
                self.assertNotIn("Visit Website", soup.get_text())
                for name, url in (
                    (assistance.cap_name, assistance.cap_url),
                    (assistance.ship_name, assistance.ship_url),
                ):
                    if not (name and url):
                        continue
                    link = soup.find("a", href=url, class_="fhi-button")
                    self.assertIn(name, link.get_text())

    def test_the_privacy_policy_names_its_download(self):
        soup = _soup(Client().get(reverse("privacy_policy")))
        vague = [
            link
            for link in soup.find_all("a")
            if link.get_text().strip().lower() in ("here", "click here")
        ]
        self.assertEqual(vague, [])
        download = soup.find("a", download=True)
        self.assertEqual(download.get_text().strip(), "download this policy as a PDF")


class LinksInRunningTextAreUnderlinedTest(TestCase):
    def test_a_link_in_small_print_is_underlined(self):
        rules = [
            rule
            for rule in load_rules()
            if rule.stylesheet == "custom.css"
            and ("text-decoration", "underline", False) in rule.declarations
            and rule.selector.startswith("main :where(")
        ]
        self.assertTrue(rules)
        listed = re.search(r":where\(([^)]*)\) a", rules[0].selector).group(1)
        self.assertIn("small", [name.strip() for name in listed.split(",")])

    def test_the_state_help_contact_links_are_underlined_at_rest(self):
        contact = [
            rule
            for rule in load_template_rules()
            if rule.stylesheet == "templates/state_help.html"
            and rule.selector == ".contact-item a"
        ]
        self.assertEqual(len(contact), 1)
        self.assertIn(("text-decoration", "underline", False), contact[0].declarations)
