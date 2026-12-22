"""Patients can report how their appeal went: on the follow-up page, which the
emails, the letter page and the fax thank-you page lead to."""

from unittest.mock import patch

from bs4 import BeautifulSoup
from django.test import TestCase
from django.urls import reverse

from fighthealthinsurance.forms import FollowUpForm
from fighthealthinsurance.models import (
    AppealOutcome,
    Denial,
    FaxesToSend,
)

EMAIL = "result-tester@test-fhi.com"


class ReportResultTestCase(TestCase):
    def setUp(self):
        self.denial = Denial.objects.create(
            denial_text="Some denial text.",
            hashed_email=Denial.get_hashed_email(EMAIL),
            use_external=False,
            raw_email=EMAIL,
            health_history="",
        )
        self.path = self.denial.follow_up_path()

    def _soup(self, path):
        return BeautifulSoup(self.client.get(path).content, "html.parser")

    def _checked(self, response):
        """The answers the page shows picked."""
        soup = BeautifulSoup(response.content, "html.parser")
        return [
            radio["value"]
            for radio in soup.select('input[name="appeal_result"]')
            if radio.has_attr("checked")
        ]

    def _submit(self, path, **answers):
        """Submit the page's own form, hidden fields and all, with ``answers``."""
        form = self._soup(path).select_one('form[enctype="multipart/form-data"]')
        hidden = {
            field["name"]: field["value"]
            for field in form.select("input[type=hidden]")
            if field.get("value")
        }
        response = self.client.post(form["action"], {**hidden, **answers})
        self.assertTemplateUsed(response, "followup_thankyou.html")

    def recorded(self):
        self.denial.refresh_from_db()
        return self.denial.appeal_outcome


class TestTheFollowUpPage(ReportResultTestCase):
    def test_saving_from_an_emailed_answer_records_it(self):
        self._submit(self.path + "?result=won", appeal_result="Yes")
        self.assertEqual(self.recorded(), AppealOutcome.WON)

    def test_the_page_says_a_picked_answer_still_needs_saving(self):
        response = self.client.get(self.path + "?result=won")
        self.assertEqual(self._checked(response), ["Yes"])
        self.assertContains(response, 'id="answer-filled-in"')

    def test_it_says_nothing_is_filled_in_when_nothing_is(self):
        self.assertNotContains(self.client.get(self.path), 'id="answer-filled-in"')

    def test_every_outcome_has_a_form_answer_that_reads_back_as_it(self):
        for outcome in AppealOutcome:
            with self.subTest(outcome=outcome):
                answer = AppealOutcome.followup_answer_for(outcome)
                self.assertIn(answer, dict(FollowUpForm.Appeal_Result_Choices))
                self.assertEqual(AppealOutcome.from_followup_answer(answer), outcome)

    def test_the_result_and_the_letter_are_asked_before_a_save_button(self):
        form = self._soup(self.path).select_one('form[enctype="multipart/form-data"]')
        asked = []
        for tag in form.select("input:not([type=hidden]), textarea, button"):
            if tag.name == "button":
                break
            asked.append(tag["name"])
        self.assertEqual(list(dict.fromkeys(asked)), ["appeal_result", "letter_sent"])

    def test_every_field_of_the_form_is_on_the_page(self):
        shown = {tag["name"] for tag in self._soup(self.path).select("[name]")}
        self.assertLessEqual(set(FollowUpForm().fields), shown)

    def test_the_page_and_its_thank_you_load_no_outside_tags(self):
        self.assertNotContains(self.client.get(self.path), "googletagmanager.com")
        response = self.client.post(
            self.path,
            {
                "uuid": self.denial.uuid,
                "hashed_email": self.denial.hashed_email,
                "follow_up_semi_sekret": self.denial.follow_up_semi_sekret,
            },
        )
        self.assertTemplateUsed(response, "followup_thankyou.html")
        self.assertNotContains(response, "googletagmanager.com")
        self.assertEqual(response["Referrer-Policy"], "strict-origin")

    def test_nor_does_the_404_for_a_mangled_link(self):
        response = self.client.get(self.path + ")")
        self.assertNotContains(response, "googletagmanager.com", status_code=404)

    def test_a_refused_upload_keeps_the_answer_they_picked(self):
        with patch("fighthealthinsurance.upload_rate_limit.take", return_value=False):
            response = self.client.post(
                self.path + "?result=won", {"appeal_result": "No"}
            )
        self.assertEqual(self._checked(response), ["No"])
        self.assertNotContains(response, 'id="answer-filled-in"')


class TestTheWaysIn(ReportResultTestCase):
    def test_the_letter_page_links_to_the_form(self):
        response = self.client.post(
            reverse("choose_appeal"),
            {
                "denial_id": self.denial.denial_id,
                "email": EMAIL,
                "semi_sekret": self.denial.semi_sekret,
                "appeal_text": "Dear insurer, please cover this care.",
            },
        )
        link = BeautifulSoup(response.content, "html.parser").select_one(
            "#report-result-link"
        )
        self.assertEqual(link["href"], self.path)
        self.assertContains(self.client.get(link["href"]), 'name="appeal_result"')

    def _after_faxing(self, denial):
        """The report link on the page after paying to fax ``denial``'s letter."""
        fax = FaxesToSend.objects.create(
            hashed_email=denial.hashed_email,
            email=EMAIL,
            appeal_text="Dear insurer.",
            denial_id=denial,
            paid=True,
        )
        with patch(
            "fighthealthinsurance.fax_views.SendFaxHelper.remote_send_fax",
            return_value="dispatched",
        ):
            response = self.client.get(
                reverse(
                    "sendfaxview",
                    kwargs={"uuid": fax.uuid, "hashed_email": fax.hashed_email},
                ),
                follow=True,
            )
        soup = BeautifulSoup(response.content, "html.parser")
        return soup.select_one("#report-result-link")["href"]

    def test_each_fax_links_to_its_own_case_in_any_browser(self):
        other = Denial.objects.create(
            denial_text="Another.",
            hashed_email=self.denial.hashed_email,
            health_history="",
        )
        links = [self._after_faxing(denial) for denial in (self.denial, other)]
        self.client.cookies.clear()
        for link, denial in zip(links, (self.denial, other)):
            self.assertRedirects(self.client.get(link), denial.follow_up_path())

    def test_a_report_link_that_names_no_case_is_a_404(self):
        response = self.client.get(reverse("fax-report-result", args=["made-up"]))
        self.assertEqual(response.status_code, 404)
