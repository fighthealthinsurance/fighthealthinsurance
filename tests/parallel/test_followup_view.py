"""End-to-end tests for the follow-up page (view + helper)."""

import datetime

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from fighthealthinsurance.common_view_logic import FollowUpHelper, schedule_follow_ups
from fighthealthinsurance.followup_emails import FollowUpEmailSender
from fighthealthinsurance.models import (
    Denial,
    FollowUp,
    FollowUpDocuments,
    FollowUpSched,
)


def _make_denial(email: str = "followup-tester@test-fhi.com") -> Denial:
    """Create a minimal Denial suitable for follow-up tests."""
    hashed_email = Denial.get_hashed_email(email)
    return Denial.objects.create(
        denial_text="Some denial text.",
        hashed_email=hashed_email,
        use_external=False,
        raw_email=email,
        health_history="",
    )


class TestFollowUpURLRouting(TestCase):
    """The view must accept the link variants we email out (with trailing
    slash or trailing period) without 404-ing or crashing."""

    def setUp(self):
        self.client = Client()
        self.denial = _make_denial()

    def _base_path(self) -> str:
        return (
            f"/v0/followup/{self.denial.uuid}/"
            f"{self.denial.hashed_email}/{self.denial.follow_up_semi_sekret}"
        )

    def test_get_canonical_url_renders_form(self):
        response = self.client.get(self._base_path())
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Follow Up On Your Health Insurance Appeal")
        self.assertContains(response, 'id="submit"')
        self.assertContains(response, 'enctype="multipart/form-data"')

    def test_get_url_with_trailing_period(self):
        """Some email clients append a period to the link."""
        response = self.client.get(self._base_path() + ".")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Follow Up On Your Health Insurance Appeal")

    def test_get_url_with_trailing_slash(self):
        """Some email clients append a trailing slash. Regression test for
        the URL-pattern typo that mismatched the kwarg name and made the
        view crash with a TypeError."""
        response = self.client.get(self._base_path() + "/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Follow Up On Your Health Insurance Appeal")

    def test_get_canonical_url_via_named_route(self):
        url = reverse(
            "followup",
            kwargs={
                "uuid": self.denial.uuid,
                "hashed_email": self.denial.hashed_email,
                "follow_up_semi_sekret": self.denial.follow_up_semi_sekret,
            },
        )
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)


class TestFollowUpViewSubmit(TestCase):
    """POSTing the follow-up form persists the user's response."""

    def setUp(self):
        self.client = Client()
        self.denial = _make_denial()
        self.path = (
            f"/v0/followup/{self.denial.uuid}/"
            f"{self.denial.hashed_email}/{self.denial.follow_up_semi_sekret}"
        )

    def _payload(self, **overrides):
        data = {
            "uuid": str(self.denial.uuid),
            "hashed_email": self.denial.hashed_email,
            "follow_up_semi_sekret": self.denial.follow_up_semi_sekret,
            "user_comments": "",
            "quote": "",
            "name_for_quote": "",
            "email": "",
            "appeal_result": "",
        }
        data.update(overrides)
        return data

    def test_post_minimum_payload_renders_thank_you(self):
        response = self.client.post(self.path, data=self._payload())
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Thank you!")
        # A FollowUp record should have been created.
        self.assertEqual(FollowUp.objects.filter(denial_id=self.denial).count(), 1)

    def test_post_persists_user_comments(self):
        """Regression: user_comments must be saved on the FollowUp row."""
        response = self.client.post(
            self.path,
            data=self._payload(
                user_comments="Insurer reversed after the appeal letter.",
                appeal_result="Yes",
            ),
        )
        self.assertEqual(response.status_code, 200)
        followup = FollowUp.objects.get(denial_id=self.denial)
        self.assertEqual(
            followup.user_comments,
            "Insurer reversed after the appeal letter.",
        )
        self.assertEqual(followup.appeal_result, "Yes")

    def test_appeal_result_stored_on_denial_and_followup(self):
        self.client.post(self.path, data=self._payload(appeal_result="Partial"))
        self.denial.refresh_from_db()
        self.assertEqual(self.denial.appeal_result, "Partial")
        followup = FollowUp.objects.get(denial_id=self.denial)
        self.assertEqual(followup.appeal_result, "Partial")

    def test_quote_fields_persisted(self):
        self.client.post(
            self.path,
            data=self._payload(
                quote="The system actually worked.",
                use_quote="on",
                name_for_quote="A. Patient",
                email="contact@example.com",
            ),
        )
        followup = FollowUp.objects.get(denial_id=self.denial)
        self.assertEqual(followup.quote, "The system actually worked.")
        self.assertTrue(followup.use_quote)
        self.assertEqual(followup.name_for_quote, "A. Patient")
        self.assertEqual(followup.email, "contact@example.com")

    def test_follow_up_again_unchecked_does_not_schedule(self):
        self.client.post(self.path, data=self._payload())
        self.assertEqual(FollowUpSched.objects.filter(denial_id=self.denial).count(), 0)
        followup = FollowUp.objects.get(denial_id=self.denial)
        self.assertFalse(followup.more_follow_up_requested)

    def test_follow_up_again_checked_schedules_new_round(self):
        self.client.post(self.path, data=self._payload(follow_up_again="on"))
        # 7-day, 30-day, 90-day = 3 scheduled rows; a new round has no 1-day
        self.assertEqual(FollowUpSched.objects.filter(denial_id=self.denial).count(), 3)
        followup = FollowUp.objects.get(denial_id=self.denial)
        self.assertTrue(followup.more_follow_up_requested)

    def _every_follow_up_already_sent(self):
        """Where someone answering the 90 day email stands."""
        schedule_follow_ups(self.denial.raw_email, self.denial)
        FollowUpSched.objects.filter(denial_id=self.denial).update(
            follow_up_sent=True, follow_up_sent_date=timezone.now()
        )

    def test_follow_up_again_after_every_email_went_restarts_them_from_today(self):
        """The 7, 30 and 90 day check-ins go again from today; the 1 day one,
        a first-week nudge, is not repeated."""
        self._every_follow_up_already_sent()

        self.client.post(self.path, data=self._payload(follow_up_again="on"))

        today = datetime.date.today()
        pending = {
            s.follow_up_type.name: s.follow_up_date
            for s in FollowUpSched.objects.filter(
                denial_id=self.denial, follow_up_sent=False
            )
        }
        self.assertEqual(
            pending,
            {
                "followup_7day": today + datetime.timedelta(days=7),
                "followup_30day": today + datetime.timedelta(days=30),
                "followup_90day": today + datetime.timedelta(days=90),
            },
        )

    def test_a_restarted_follow_up_is_sent_when_due_even_past_six_months(self):
        """The sender skips rows scheduled over six months ago, so a restart
        counts its six months from the request."""
        self._every_follow_up_already_sent()
        FollowUpSched.objects.filter(denial_id=self.denial).update(
            initial=datetime.date.today() - datetime.timedelta(days=200)
        )

        self.client.post(self.path, data=self._payload(follow_up_again="on"))
        # A week on, the 7 day check-in falls due.
        FollowUpSched.objects.filter(
            denial_id=self.denial, follow_up_type__name="followup_7day"
        ).update(follow_up_date=datetime.date.today())

        due = FollowUpEmailSender().find_all_due()
        self.assertEqual([s.follow_up_type.name for s in due], ["followup_7day"])

    def test_a_restart_creates_no_1_day_check_in_where_there_was_none(self):
        self._every_follow_up_already_sent()
        FollowUpSched.objects.filter(
            denial_id=self.denial, follow_up_type__name="followup_1day"
        ).delete()

        self.client.post(self.path, data=self._payload(follow_up_again="on"))

        self.assertFalse(
            FollowUpSched.objects.filter(
                denial_id=self.denial, follow_up_type__name="followup_1day"
            ).exists()
        )

    def test_a_restart_does_not_send_a_pending_1_day_check_in_late(self):
        """An unsent 1 day row was held back because longer ones had gone;
        restarting those must not let it out."""
        self._every_follow_up_already_sent()
        FollowUpSched.objects.filter(
            denial_id=self.denial, follow_up_type__name="followup_1day"
        ).update(
            follow_up_sent=False,
            follow_up_sent_date=None,
            follow_up_date=datetime.date.today() - datetime.timedelta(days=1),
        )

        self.client.post(self.path, data=self._payload(follow_up_again="on"))
        with patch("fighthealthinsurance.followup_emails.send_fallback_email") as send:
            FollowUpEmailSender().send_all()

        send.assert_not_called()

    def test_invalid_secret_does_not_render_form(self):
        """Wrong secret must NOT render the follow-up form (and must not
        write a FollowUp row). The view raises Http404 for a stale or
        mangled follow-up link -- these live in emails for months, so a
        broken link is routine, not a server error."""
        bad_path = (
            f"/v0/followup/{self.denial.uuid}/"
            f"{self.denial.hashed_email}/not-the-real-sekret"
        )
        response = self.client.get(bad_path)
        self.assertEqual(response.status_code, 404)
        self.assertNotContains(
            response,
            "Follow Up On Your Health Insurance Appeal",
            status_code=404,
        )
        self.assertEqual(FollowUp.objects.filter(denial_id=self.denial).count(), 0)

    def test_invalid_secret_post_does_not_persist(self):
        """A POST with a wrong secret must not create a FollowUp row."""
        bad_path = (
            f"/v0/followup/{self.denial.uuid}/"
            f"{self.denial.hashed_email}/not-the-real-sekret"
        )
        response = self.client.post(bad_path, data=self._payload())
        self.assertEqual(response.status_code, 404)
        self.assertEqual(FollowUp.objects.filter(denial_id=self.denial).count(), 0)

    def test_blank_appeal_result_leaves_denial_pending(self):
        """Regression: storing a blank appeal_result must NOT mark the
        denial as having a result. Code in ucr_refresh_actor filters
        by ``appeal_result__isnull=True`` to find still-pending denials,
        so an empty string here would silently exclude them from
        downstream processing."""
        self.client.post(self.path, data=self._payload(appeal_result=""))
        self.denial.refresh_from_db()
        self.assertIsNone(self.denial.appeal_result)
        # The denial should still match the "pending" filter used by
        # ucr_refresh_actor.
        self.assertTrue(
            Denial.objects.filter(
                pk=self.denial.pk, appeal_result__isnull=True
            ).exists()
        )

    def test_no_documents_does_not_create_empty_document_rows(self):
        """Regression: when the user uploads no files we should not write
        empty FollowUpDocuments rows."""
        self.client.post(self.path, data=self._payload())
        self.assertEqual(
            FollowUpDocuments.objects.filter(denial=self.denial).count(), 0
        )


class TestFollowUpAnswers(TestCase):
    """What the form asks first: did the appeal win, and with which letter."""

    def setUp(self):
        self.denial = _make_denial()
        self.path = (
            f"/v0/followup/{self.denial.uuid}/"
            f"{self.denial.hashed_email}/{self.denial.follow_up_semi_sekret}"
        )
        self.ids = {
            "uuid": str(self.denial.uuid),
            "hashed_email": self.denial.hashed_email,
            "follow_up_semi_sekret": self.denial.follow_up_semi_sekret,
        }

    def _initial_answer(self, query: str = ""):
        return self.client.get(self.path + query).context["form"]["appeal_result"]

    def test_no_letter_is_chosen_for_the_person(self):
        letter = self.client.get(self.path).context["form"]["letter_sent"]
        self.assertNotIn("checked", str(letter))

    def test_no_answer_is_chosen_for_the_person(self):
        """It used to open on "Do not wish to disclose", so a form sent for
        its comments alone was stored as a refusal to answer."""
        self.assertNotIn("checked", str(self._initial_answer()))

    def test_an_email_answer_link_fills_the_answer_in(self):
        for result, answer in (
            ("won", "Yes"),
            ("partial", "Partial"),
            ("lost", "No"),
            ("pending", "Do not know yet"),
        ):
            with self.subTest(result=result):
                self.assertEqual(
                    self._initial_answer(f"?result={result}").value(), answer
                )

    def test_an_answer_link_naming_no_answer_fills_in_nothing(self):
        self.assertEqual(self._initial_answer("?result=<script>").value(), "")

    def test_opening_an_answer_link_stores_nothing(self):
        """Mail scanners open the links in an email."""
        self.client.get(self.path + "?result=won")
        self.denial.refresh_from_db()
        self.assertIsNone(self.denial.appeal_outcome)
        self.assertFalse(FollowUp.objects.exists())

    def test_the_answer_sent_wins_over_the_one_in_the_link(self):
        self.client.post(
            self.path + "?result=won", data={**self.ids, "appeal_result": "No"}
        )
        self.denial.refresh_from_db()
        self.assertEqual(self.denial.appeal_outcome, "lost")

    def test_the_letter_sent_is_stored(self):
        self.client.post(self.path, data={**self.ids, "letter_sent": "different"})
        self.assertEqual(FollowUp.objects.get().letter_sent, "different")

    def test_an_unanswered_letter_question_is_stored_as_null(self):
        self.client.post(self.path, data={**self.ids, "letter_sent": ""})
        self.assertIsNone(FollowUp.objects.get().letter_sent)


class TestFollowUpHelper(TestCase):
    """Direct unit tests of the helper, independent of the view."""

    def setUp(self):
        self.denial = _make_denial()

    def test_fetch_denial_finds_denial(self):
        found = FollowUpHelper.fetch_denial(
            uuid=self.denial.uuid,
            follow_up_semi_sekret=self.denial.follow_up_semi_sekret,
            hashed_email=self.denial.hashed_email,
        )
        self.assertEqual(found.pk, self.denial.pk)

    def test_fetch_denial_rejects_bad_sekret(self):
        # Returns None (per its callers' `if denial is None` guards) rather
        # than raising: the view maps this to a 404 for stale email links.
        self.assertIsNone(
            FollowUpHelper.fetch_denial(
                uuid=self.denial.uuid,
                follow_up_semi_sekret="bogus-sekret",
                hashed_email=self.denial.hashed_email,
            )
        )

    def test_store_follow_up_result_rejects_bad_sekret(self):
        # The WRITE path still refuses hard: a follow-up result can't be
        # stored against a denial that doesn't match the link.
        with self.assertRaises(Denial.DoesNotExist):
            FollowUpHelper.store_follow_up_result(
                uuid=self.denial.uuid,
                follow_up_semi_sekret="bogus-sekret",
                hashed_email=self.denial.hashed_email,
                user_comments="x",
                appeal_result="Yes",
                follow_up_again=False,
                medicare_someone_to_help=False,
                email="me@example.com",
                quote="",
                name_for_quote="",
                use_quote=False,
            )

    def test_store_follow_up_result_saves_all_fields(self):
        FollowUpHelper.store_follow_up_result(
            uuid=self.denial.uuid,
            follow_up_semi_sekret=self.denial.follow_up_semi_sekret,
            hashed_email=self.denial.hashed_email,
            user_comments="Helpful tool!",
            appeal_result="Yes",
            follow_up_again=False,
            medicare_someone_to_help=True,
            email="me@example.com",
            quote="It worked.",
            name_for_quote="Pat",
            use_quote=True,
        )
        followup = FollowUp.objects.get(denial_id=self.denial)
        self.assertEqual(followup.user_comments, "Helpful tool!")
        self.assertEqual(followup.appeal_result, "Yes")
        self.assertEqual(followup.email, "me@example.com")
        self.assertEqual(followup.quote, "It worked.")
        self.assertEqual(followup.name_for_quote, "Pat")
        self.assertTrue(followup.use_quote)
        self.assertTrue(followup.follow_up_medicare_someone_to_help)

    def test_feedback_does_not_write_back_an_email_withdrawn_meanwhile(self):
        """The case was read before the email was withdrawn; saving the
        feedback must not put the address back."""
        read_before = Denial.objects.get(pk=self.denial.pk)
        Denial.objects.filter(pk=self.denial.pk).update(raw_email=None)

        with patch.object(FollowUpHelper, "fetch_denial", return_value=read_before):
            FollowUpHelper.store_follow_up_result(
                uuid=self.denial.uuid,
                follow_up_semi_sekret=self.denial.follow_up_semi_sekret,
                hashed_email=self.denial.hashed_email,
                appeal_result="Yes",
            )

        self.denial.refresh_from_db()
        self.assertIsNone(self.denial.raw_email)

    def test_store_follow_up_result_with_documents_filters_none(self):
        """None entries (e.g. from MultipleFileField with no upload) must
        not turn into empty FollowUpDocuments rows."""
        FollowUpHelper.store_follow_up_result(
            uuid=self.denial.uuid,
            follow_up_semi_sekret=self.denial.follow_up_semi_sekret,
            hashed_email=self.denial.hashed_email,
            user_comments="",
            appeal_result="",
            follow_up_again=False,
            followup_documents=[None],
        )
        self.assertEqual(
            FollowUpDocuments.objects.filter(denial=self.denial).count(), 0
        )

    def test_store_follow_up_result_with_follow_up_again_schedules(self):
        FollowUpHelper.store_follow_up_result(
            uuid=self.denial.uuid,
            follow_up_semi_sekret=self.denial.follow_up_semi_sekret,
            hashed_email=self.denial.hashed_email,
            user_comments="",
            appeal_result="",
            follow_up_again=True,
        )
        self.assertEqual(FollowUpSched.objects.filter(denial_id=self.denial).count(), 3)


class TestStaffFollowUpSender(TestCase):
    """The staff page that sends due follow-ups takes a count or an address."""

    PATH = "/timbit/help/followup_sender_test"

    def setUp(self):
        self.client.force_login(
            get_user_model().objects.create_user(
                username="staff", password="pw123", is_staff=True
            )
        )
        for email in ("first@test-fhi.com", "second@test-fhi.com"):
            schedule_follow_ups(email, _make_denial(email))
        FollowUpSched.objects.filter(follow_up_type__name="followup_7day").update(
            follow_up_date=datetime.date.today()
        )

    def _sent_to(self, typed: str) -> list[str]:
        with patch("fighthealthinsurance.followup_emails.send_fallback_email") as send:
            response = self.client.post(self.PATH, {"email": typed})
        self.assertEqual(response.status_code, 200)
        return [call.kwargs["to_email"] for call in send.call_args_list]

    def test_a_count_sends_that_many(self):
        self.assertEqual(len(self._sent_to("1")), 1)

    def test_anything_else_sends_nothing(self):
        # A negative number once meant "all but the last"; 101 is over the cap.
        for typed in ("-1", "101", "4255551234", "nobody"):
            with self.subTest(typed=typed):
                self.assertEqual(self._sent_to(typed), [])

    def test_an_address_sends_to_that_address(self):
        self.assertEqual(self._sent_to("second@test-fhi.com"), ["second@test-fhi.com"])
