"""Hints, required fields and errors on the forms are tied to their fields.

An accessibility audit found that a screen reader, tabbing through these
forms, heard none of the notes printed under the fields (what we keep, what
a box is for), could not tell the letter and email boxes were required, and
on three pages heard the server's errors as raw field names:
"first_name: This field is required." Each hint now has an id its field
names in aria-describedby; a field the server refused has its message under
it, in plain words, with an id the field names too; and a summary at the top
of the form lists the same messages, each a link to its field, with "Error:"
in front of the page's title.

Also here: the Send step's letter box has a label, the fax price choice is a
fieldset named by its legend, and the chat's message box, conversation and
"typing" line are named and announced (read from the source, since nothing
runs the React chat component in tests).
"""

import pathlib
import re

from bs4 import BeautifulSoup
from django.test import Client, TestCase
from django.urls import reverse

from fighthealthinsurance.consent_form_errors import FIELD_MESSAGES
from fighthealthinsurance.models import Denial

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
CHAT = REPO_ROOT / "fighthealthinsurance" / "static" / "js" / "chat_interface.tsx"
TEMPLATES = REPO_ROOT / "fighthealthinsurance" / "templates"

# The consent fields, by the id their widget carries.
CONSENT_FIELD_IDS = {
    "first_name": "store_fname",
    "last_name": "store_lname",
    "email": "email",
    "tos_agreement": "tos",
    "privacy_policy": "privacy",
}


def _described_by(tag) -> list[str]:
    return (tag.get("aria-describedby") or "").split()


class ConsentFormSentBackMixin:
    """Shared checks for a consent form posted with nothing filled in."""

    url_name = ""
    extra_fields: dict[str, str] = {}

    def setUp(self):
        self.client = Client()
        response = self.client.post(reverse(self.url_name), {})
        self.assertEqual(response.status_code, 200)
        self.page = response.content.decode()
        self.soup = BeautifulSoup(self.page, "html.parser")

    def fields(self) -> dict[str, str]:
        return dict(CONSENT_FIELD_IDS, **self.extra_fields)

    def test_no_raw_field_name_is_shown(self):
        for name in self.fields():
            with self.subTest(field=name):
                self.assertNotIn(f"{name}:", self.soup.get_text())
        self.assertNotIn("This field is required", self.soup.get_text())

    def test_the_title_starts_with_error(self):
        self.assertTrue(
            self.soup.title.get_text().strip().startswith("Error:"),
            self.soup.title.get_text(),
        )

    def test_the_summary_is_an_alert_linking_each_field(self):
        summary = self.soup.find(class_="fhi-form-errors")
        self.assertIsNotNone(summary)
        self.assertEqual(summary.get("role"), "alert")
        links = {a["href"]: a.get_text() for a in summary.find_all("a")}
        for name, field_id in self.fields().items():
            with self.subTest(field=name):
                self.assertEqual(links.get(f"#{field_id}"), FIELD_MESSAGES[name])

    def test_each_refused_field_has_its_message_under_it(self):
        for name, field_id in self.fields().items():
            with self.subTest(field=name):
                field = self.soup.find(id=field_id)
                message = self.soup.find(id=f"id_{name}_error")
                self.assertIsNotNone(message, name)
                self.assertEqual(message.get_text(), FIELD_MESSAGES[name])
                self.assertEqual(field.get("aria-invalid"), "true")
                self.assertIn(f"id_{name}_error", _described_by(field))


class ExplainDenialSentBackTest(ConsentFormSentBackMixin, TestCase):
    url_name = "explain_denial"
    extra_fields = {"denial_text": "denial_text"}

    def test_the_letter_box_keeps_its_tip_beside_the_error(self):
        box = self.soup.find(id="denial_text")
        self.assertEqual(
            _described_by(box), ["denial_text_tip", "id_denial_text_error"]
        )


class ChatConsentSentBackTest(ConsentFormSentBackMixin, TestCase):
    url_name = "chat_consent"


class UnderstandPolicySentBackTest(ConsentFormSentBackMixin, TestCase):
    url_name = "understand_policy"
    extra_fields = {"policy_document": "policy_document"}

    def setUp(self):
        self.client = Client()
        # Everything but the file: the choices come with a default.
        response = self.client.post(
            reverse(self.url_name),
            {"document_type": "summary_of_benefits", "plan_category": "unknown"},
        )
        self.assertEqual(response.status_code, 200)
        self.page = response.content.decode()
        self.soup = BeautifulSoup(self.page, "html.parser")


class AnEmailInTheWrongShapeKeepsTheServersWordsTest(TestCase):
    def test_the_message_says_what_is_wrong_not_that_it_is_missing(self):
        response = Client().post(reverse("chat_consent"), {"email": "someone@"})
        soup = BeautifulSoup(response.content.decode(), "html.parser")
        message = soup.find(id="id_email_error").get_text()
        self.assertNotEqual(message, FIELD_MESSAGES["email"])
        self.assertIn("valid email", message)


class HintsOnAFreshPageTest(TestCase):
    """Each hint under a field is named by the field, and nothing is
    marked invalid before the form is sent."""

    HINTS = {
        "explain_denial": {
            "denial_text": ["denial_text_tip"],
            "store_fname": ["name_kept_note"],
            "store_lname": ["name_kept_note"],
            "email": ["email_kept_note"],
            "phone": ["phone_kept_note"],
            "subscribe": ["subscribe_note"],
            "referral_source_details": ["referral_source_details_hint"],
            "use_external_models": ["use_external_models_note"],
        },
        "understand_policy": {
            "document_type": ["document_type_hint"],
            "policy_document": ["policy_document_hint", "policy_document_training"],
            "plan_category": ["plan_category_hint", "plan_category_regulators"],
            "user_question": ["user_question_hint"],
        },
    }

    def test_each_hint_is_named_by_its_field(self):
        for url_name, fields in self.HINTS.items():
            soup = BeautifulSoup(
                Client().get(reverse(url_name)).content.decode(), "html.parser"
            )
            for field_id, hint_ids in fields.items():
                with self.subTest(page=url_name, field=field_id):
                    field = soup.find(id=field_id)
                    self.assertEqual(_described_by(field), hint_ids)
                    self.assertIsNone(field.get("aria-invalid"))
                    for hint_id in hint_ids:
                        self.assertIsNotNone(soup.find(id=hint_id), hint_id)


class TheIntakePageMarksWhatItNeedsTest(TestCase):
    fixtures = ["./fighthealthinsurance/fixtures/initial.yaml"]

    def setUp(self):
        self.soup = BeautifulSoup(
            Client().get(reverse("scan")).content.decode(), "html.parser"
        )

    def test_the_letter_is_marked_required(self):
        box = self.soup.find(id="denial_text")
        self.assertEqual(box.get("aria-required"), "true")
        label = self.soup.find("label", attrs={"for": "denial_text"})
        self.assertIn("(required)", label.get_text())

    def test_the_email_is_marked_required(self):
        box = self.soup.find(id="email")
        self.assertEqual(box.get("aria-required"), "true")
        label = self.soup.find("label", attrs={"for": "email"})
        self.assertIn("(required)", label.get_text())

    def test_the_letter_is_described_by_both_of_its_hints(self):
        box = self.soup.find(id="denial_text")
        self.assertEqual(
            _described_by(box), ["denial_text_hint", "denial_text_sent_hint"]
        )
        for hint_id in _described_by(box):
            self.assertIsNotNone(self.soup.find(id=hint_id), hint_id)

    def test_remove_personal_details_is_described_by_what_it_does(self):
        button = self.soup.find(id="scrub-2")
        hint = self.soup.find(id=button.get("aria-describedby"))
        self.assertIn("out of your letter", hint.get_text())

    def test_referral_details_is_described_by_its_hint(self):
        box = self.soup.find(id="referral_source_details")
        self.assertIsNotNone(self.soup.find(id=box.get("aria-describedby")))


class TheAssistantTermsPageMatchesTheIntakePageTest(TestCase):
    """The same boxes on assistant_terms.html, read from the template, since
    serving it takes an assistant's link."""

    def setUp(self):
        self.template = (TEMPLATES / "assistant_terms.html").read_text()

    def test_the_letter_and_email_are_marked_required(self):
        self.assertIn("The letter your assistant sent (required)", self.template)
        self.assertIn('<div id="email-label">Email (required)', self.template)
        self.assertEqual(self.template.count('aria-required="true"'), 2)

    def test_each_hint_has_the_id_its_field_names(self):
        for hint_id in (
            "denial_text_hint",
            "denial_text_sent_hint",
            "scrub_hint",
            "referral_source_details_hint",
            "on_behalf_hint",
        ):
            with self.subTest(hint=hint_id):
                self.assertIn(f'id="{hint_id}"', self.template)
                self.assertRegex(
                    self.template, rf'aria-describedby="[^"]*\b{hint_id}\b'
                )


class TheSendStepTest(TestCase):
    """appeal.html as ChooseAppeal renders it."""

    def setUp(self):
        email = "patient@example.com"
        denial = Denial.objects.create(
            denial_text="denied",
            semi_sekret="the-case-secret",
            hashed_email=Denial.get_hashed_email(email),
            insurance_company="Example Health",
            appeal_fax_number="15550000000",
        )
        response = Client().post(
            reverse("choose_appeal"),
            {
                "denial_id": denial.denial_id,
                "email": email,
                "semi_sekret": denial.semi_sekret,
                "appeal_text": "Dear Example Health, please cover my MRI.",
            },
        )
        self.soup = BeautifulSoup(response.content.decode(), "html.parser")

    def test_the_letter_box_has_a_label(self):
        label = self.soup.find("label", attrs={"for": "scrubbed_appeal_text"})
        self.assertIsNotNone(label)
        self.assertEqual(
            label.get_text().strip(), "Your appeal letter (you can edit it)"
        )

    def test_the_fax_price_is_a_fieldset_named_by_its_legend(self):
        radio = self.soup.find("input", attrs={"name": "fax_pwyw"})
        fieldset = radio.find_parent("fieldset")
        self.assertIsNotNone(fieldset, "the price radios are not in a fieldset")
        self.assertIn("Fax price", fieldset.find("legend").get_text())
        self.assertIsNone(fieldset.get("aria-label"))


class TheChatNamesItsBoxAndAnnouncesMessagesTest(TestCase):
    def setUp(self):
        self.source = CHAT.read_text()

    def test_both_message_boxes_are_named(self):
        textareas = re.findall(r"<Textarea\b.*?/>", self.source, re.S)
        self.assertEqual(len(textareas), 2)
        for textarea in textareas:
            self.assertIn('aria-label="Message to the assistant"', textarea)

    def test_the_conversation_is_a_polite_log(self):
        self.assertIn('<div role="log" aria-live="polite">', self.source)

    def test_typing_is_a_status(self):
        status = re.search(r'<Box role="status">(.*?)</Box>', self.source, re.S)
        self.assertIsNotNone(status)
        self.assertIn("Assistant is typing", status.group(1))
