"""Appeal outcomes: what the insurer said, from patients' follow-up replies and
professionals' records, kept as an AppealOutcome."""

import datetime
import importlib
import json

from django.apps import apps as django_apps
from django.contrib.auth import get_user_model
from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from drf_spectacular.generators import SchemaGenerator
from rest_framework import status
from rest_framework.test import APITestCase

from fighthealthinsurance.common_view_logic import FollowUpHelper
from fighthealthinsurance.models import (
    Appeal,
    AppealOutcome,
    Denial,
    ExtraUserProperties,
    FollowUp,
    PatientUser,
    ProfessionalUser,
    UserDomain,
)

User = get_user_model()


def _make_denial(email: str = "outcome-tester@test-fhi.com", **kwargs) -> Denial:
    return Denial.objects.create(
        denial_text="Some denial text.",
        hashed_email=Denial.get_hashed_email(email),
        use_external=False,
        raw_email=email,
        health_history="",
        **kwargs,
    )


def _reply(denial: Denial, appeal_result: str) -> None:
    """A follow-up form reply for ``denial`` answering only the result."""
    FollowUpHelper.store_follow_up_result(
        uuid=denial.uuid,
        follow_up_semi_sekret=denial.follow_up_semi_sekret,
        hashed_email=denial.hashed_email,
        appeal_result=appeal_result,
    )


class TestAppealOutcomeFromFollowupAnswer(TestCase):
    def test_yes_is_won(self):
        self.assertEqual(AppealOutcome.from_followup_answer("Yes"), AppealOutcome.WON)

    def test_partial_is_partial(self):
        self.assertEqual(
            AppealOutcome.from_followup_answer("Partial"), AppealOutcome.PARTIAL
        )

    def test_do_not_know_yet_is_pending(self):
        self.assertEqual(
            AppealOutcome.from_followup_answer("Do not know yet"),
            AppealOutcome.PENDING,
        )

    def test_blank_answer_is_no_outcome(self):
        self.assertIsNone(AppealOutcome.from_followup_answer("  "))

    def test_unknown_answer_is_kept_as_other(self):
        self.assertEqual(
            AppealOutcome.from_followup_answer("They paid after a phone call"),
            AppealOutcome.OTHER,
        )

    def test_every_form_answer_has_an_outcome_of_its_own(self):
        from fighthealthinsurance.forms import FollowUpForm
        from fighthealthinsurance.models import _FOLLOWUP_ANSWER_OUTCOMES

        answers = {value for value, _ in FollowUpForm.Appeal_Result_Choices}
        self.assertEqual(answers, set(_FOLLOWUP_ANSWER_OUTCOMES))


class TestAppealOutcomeSupersedes(TestCase):
    def test_pending_does_not_replace_won(self):
        self.assertFalse(
            AppealOutcome.supersedes(AppealOutcome.PENDING, AppealOutcome.WON)
        )

    def test_no_outcome_replaces_nothing(self):
        self.assertFalse(AppealOutcome.supersedes(None, AppealOutcome.PENDING))

    def test_lost_replaces_won(self):
        self.assertTrue(AppealOutcome.supersedes(AppealOutcome.LOST, AppealOutcome.WON))

    def test_won_replaces_not_sent(self):
        self.assertTrue(
            AppealOutcome.supersedes(AppealOutcome.WON, AppealOutcome.NOT_SENT)
        )

    def test_not_sent_does_not_replace_lost(self):
        self.assertFalse(
            AppealOutcome.supersedes(AppealOutcome.NOT_SENT, AppealOutcome.LOST)
        )

    def test_first_outcome_is_stored(self):
        self.assertTrue(AppealOutcome.supersedes(AppealOutcome.UNDISCLOSED, None))


class TestAppealOutcomeSuccessFor(TestCase):
    def test_partial_counts_as_success(self):
        self.assertTrue(AppealOutcome.success_for(AppealOutcome.PARTIAL))

    def test_lost_is_not_success(self):
        self.assertFalse(AppealOutcome.success_for(AppealOutcome.LOST))

    def test_pending_is_undecided(self):
        self.assertIsNone(AppealOutcome.success_for(AppealOutcome.PENDING))


class TestFollowUpRepliesKeepTheMostDefiniteOutcome(TestCase):
    def setUp(self):
        self.denial = _make_denial()

    def _denial_outcome(self) -> str:
        self.denial.refresh_from_db()
        return self.denial.appeal_outcome

    def test_reply_stores_outcome_on_the_followup(self):
        _reply(self.denial, "Partial")
        self.assertEqual(
            FollowUp.objects.get(denial_id=self.denial).appeal_outcome,
            AppealOutcome.PARTIAL,
        )

    def test_reply_stores_outcome_on_the_denial(self):
        _reply(self.denial, "Yes")
        self.assertEqual(self._denial_outcome(), AppealOutcome.WON)

    def test_reply_stamps_when_the_outcome_was_reported(self):
        _reply(self.denial, "Yes")
        self.denial.refresh_from_db()
        self.assertIsNotNone(self.denial.appeal_outcome_at)

    def test_later_do_not_know_yet_keeps_an_earlier_win(self):
        _reply(self.denial, "Yes")
        _reply(self.denial, "Do not know yet")
        self.assertEqual(self._denial_outcome(), AppealOutcome.WON)

    def test_later_do_not_know_yet_keeps_the_earlier_answer_text(self):
        _reply(self.denial, "Yes")
        _reply(self.denial, "Do not know yet")
        self.denial.refresh_from_db()
        self.assertEqual(self.denial.appeal_result, "Yes")

    def test_later_blank_reply_keeps_an_earlier_win(self):
        _reply(self.denial, "Yes")
        _reply(self.denial, "")
        self.assertEqual(self._denial_outcome(), AppealOutcome.WON)

    def test_later_loss_replaces_an_earlier_win(self):
        _reply(self.denial, "Yes")
        _reply(self.denial, "No")
        self.assertEqual(self._denial_outcome(), AppealOutcome.LOST)

    def test_later_win_replaces_an_earlier_do_not_know_yet(self):
        _reply(self.denial, "Do not know yet")
        _reply(self.denial, "Yes")
        self.assertEqual(self._denial_outcome(), AppealOutcome.WON)

    def test_every_reply_is_kept_as_its_own_followup(self):
        _reply(self.denial, "Yes")
        _reply(self.denial, "Do not know yet")
        self.assertEqual(
            list(
                FollowUp.objects.filter(denial_id=self.denial)
                .order_by("followup_result_id")
                .values_list("appeal_outcome", flat=True)
            ),
            [AppealOutcome.WON, AppealOutcome.PENDING],
        )

    def test_a_kept_reply_still_counts_as_an_interaction(self):
        _reply(self.denial, "Yes")
        Denial.objects.filter(pk=self.denial.pk).update(
            last_interaction=timezone.now() - datetime.timedelta(days=60)
        )
        _reply(self.denial, "Do not know yet")
        self.denial.refresh_from_db()
        self.assertGreater(
            self.denial.last_interaction,
            timezone.now() - datetime.timedelta(minutes=5),
        )

    def test_support_email_reports_this_replys_answer(self):
        _reply(self.denial, "Yes")
        mail.outbox.clear()
        _reply(self.denial, "Do not know yet")
        self.assertIn("Appeal result: Do not know yet", mail.outbox[-1].body)


class TestBackfillMigration(TestCase):
    """0289's backfill, run against rows written the old way."""

    def setUp(self):
        self.migration = importlib.import_module(
            "fighthealthinsurance.migrations.0289_backfill_appeal_outcome"
        )

    def _old_style_reply(self, denial: Denial, answer: str, day: datetime.date):
        followup = FollowUp.objects.create(
            denial_id=denial, hashed_email=denial.hashed_email, appeal_result=answer
        )
        # response_date is auto_now_add: set the day it came afterwards.
        FollowUp.objects.filter(pk=followup.pk).update(response_date=day)
        # The old code copied each reply onto the denial, last one winning.
        Denial.objects.filter(pk=denial.pk).update(
            appeal_result=answer, appeal_outcome=None
        )

    def test_recovers_a_win_a_later_reply_overwrote(self):
        denial = _make_denial()
        self._old_style_reply(denial, "Yes", datetime.date(2026, 1, 1))
        self._old_style_reply(denial, "Do not know yet", datetime.date(2026, 3, 1))
        self.migration.backfill(django_apps, None)
        denial.refresh_from_db()
        self.assertEqual(
            (denial.appeal_outcome, denial.appeal_result),
            (AppealOutcome.WON, "Yes"),
        )

    def test_stamps_the_day_the_kept_reply_came(self):
        denial = _make_denial()
        self._old_style_reply(denial, "Partial", datetime.date(2026, 1, 1))
        self.migration.backfill(django_apps, None)
        denial.refresh_from_db()
        self.assertEqual(denial.appeal_outcome_at.date(), datetime.date(2026, 1, 1))

    def _reported_day(self, denial: Denial) -> datetime.date:
        denial.refresh_from_db()
        return denial.appeal_outcome_at.date()

    def test_a_result_reported_twice_keeps_its_first_day(self):
        denial = _make_denial()
        self._old_style_reply(denial, "Yes", datetime.date(2026, 1, 1))
        self._old_style_reply(denial, "Do not know yet", datetime.date(2026, 2, 1))
        self._old_style_reply(denial, "Yes", datetime.date(2026, 3, 1))
        self.migration.backfill(django_apps, None)
        self.assertEqual(self._reported_day(denial), datetime.date(2026, 1, 1))

    def test_a_result_that_changed_and_changed_back_takes_the_last_day(self):
        denial = _make_denial()
        self._old_style_reply(denial, "Yes", datetime.date(2026, 1, 1))
        self._old_style_reply(denial, "No", datetime.date(2026, 2, 1))
        self._old_style_reply(denial, "Yes", datetime.date(2026, 3, 1))
        self.migration.backfill(django_apps, None)
        self.assertEqual(self._reported_day(denial), datetime.date(2026, 3, 1))

    def test_reads_each_followup_reply(self):
        denial = _make_denial()
        self._old_style_reply(denial, "No Appeal Sent", datetime.date(2026, 1, 1))
        FollowUp.objects.update(appeal_outcome=None)
        self.migration.backfill(django_apps, None)
        self.assertEqual(
            FollowUp.objects.get(denial_id=denial).appeal_outcome,
            AppealOutcome.NOT_SENT,
        )

    def test_leaves_a_blank_reply_without_an_outcome(self):
        denial = _make_denial()
        self._old_style_reply(denial, "", datetime.date(2026, 1, 1))
        self.migration.backfill(django_apps, None)
        self.assertIsNone(FollowUp.objects.get(denial_id=denial).appeal_outcome)

    def test_keeps_an_outcome_the_new_code_already_stored(self):
        denial = _make_denial()
        Denial.objects.filter(pk=denial.pk).update(
            appeal_result="Do not know yet", appeal_outcome=AppealOutcome.WON
        )
        self.migration.backfill(django_apps, None)
        denial.refresh_from_db()
        self.assertEqual(denial.appeal_outcome, AppealOutcome.WON)

    def test_maps_a_denial_result_with_no_followup_left(self):
        denial = _make_denial()
        Denial.objects.filter(pk=denial.pk).update(appeal_result="No")
        self.migration.backfill(django_apps, None)
        denial.refresh_from_db()
        self.assertEqual(denial.appeal_outcome, AppealOutcome.LOST)


    def _live_outcome(self, denial: Denial, outcome: str) -> None:
        """An outcome the new code stored after the replies above."""
        Denial.objects.filter(pk=denial.pk).update(
            appeal_outcome=outcome, appeal_outcome_at=timezone.now()
        )

    def test_keeps_a_professionals_outcome_over_an_older_reply(self):
        denial = _make_denial()
        self._old_style_reply(denial, "Do not know yet", datetime.date(2026, 1, 1))
        self._live_outcome(denial, AppealOutcome.WON)
        self.migration.backfill(django_apps, None)
        denial.refresh_from_db()
        self.assertEqual(denial.appeal_outcome, AppealOutcome.WON)

    def test_recovers_a_win_over_a_live_do_not_know_yet(self):
        denial = _make_denial()
        self._old_style_reply(denial, "Yes", datetime.date(2026, 1, 1))
        self._old_style_reply(denial, "Do not know yet", datetime.date(2026, 3, 1))
        self._live_outcome(denial, AppealOutcome.PENDING)
        self.migration.backfill(django_apps, None)
        denial.refresh_from_db()
        self.assertEqual(denial.appeal_outcome, AppealOutcome.WON)

    def test_running_again_keeps_a_correction_made_since(self):
        denial = _make_denial()
        self._old_style_reply(denial, "Yes", datetime.date(2026, 1, 1))
        self.migration.backfill(django_apps, None)
        self._live_outcome(denial, AppealOutcome.LOST)
        self.migration.backfill(django_apps, None)
        denial.refresh_from_db()
        self.assertEqual(denial.appeal_outcome, AppealOutcome.LOST)


class TestStaleCopiesKeepOutcomes(TestCase):
    """A save without update_fields, of a copy loaded before an outcome was
    recorded, must not write the old outcome back (OutcomeFieldsMixin)."""

    def setUp(self):
        self.denial = _make_denial()
        self.appeal = Appeal.objects.create(for_denial=self.denial)

    def test_stale_denial_save_keeps_the_recorded_outcome(self):
        stale = Denial.objects.get(pk=self.denial.pk)
        Denial.objects.get(pk=self.denial.pk).record_outcome(AppealOutcome.WON)
        stale.appeal_text = "The letter I chose."
        stale.save()
        self.denial.refresh_from_db()
        self.assertEqual(self.denial.appeal_outcome, AppealOutcome.WON)

    def test_stale_denial_save_still_saves_its_own_change(self):
        stale = Denial.objects.get(pk=self.denial.pk)
        Denial.objects.get(pk=self.denial.pk).record_outcome(AppealOutcome.WON)
        stale.appeal_text = "The letter I chose."
        stale.save()
        self.denial.refresh_from_db()
        self.assertEqual(self.denial.appeal_text, "The letter I chose.")

    def test_denial_outcome_changed_on_the_copy_is_saved(self):
        denial = Denial.objects.get(pk=self.denial.pk)
        denial.appeal_outcome = AppealOutcome.LOST
        denial.save()
        self.denial.refresh_from_db()
        self.assertEqual(self.denial.appeal_outcome, AppealOutcome.LOST)

    def test_stale_appeal_save_keeps_the_recorded_outcome(self):
        stale = Appeal.objects.get(pk=self.appeal.pk)
        Appeal.objects.filter(pk=self.appeal.pk).update(
            outcome=AppealOutcome.WON, success=True
        )
        stale.pending = False
        stale.save()
        self.appeal.refresh_from_db()
        self.assertEqual(
            (self.appeal.outcome, self.appeal.success), (AppealOutcome.WON, True)
        )

    def test_appeal_outcome_changed_on_the_copy_is_saved(self):
        appeal = Appeal.objects.get(pk=self.appeal.pk)
        appeal.outcome = AppealOutcome.PARTIAL
        appeal.save()
        self.appeal.refresh_from_db()
        self.assertEqual(self.appeal.outcome, AppealOutcome.PARTIAL)

    def test_new_appeal_saves_its_outcome(self):
        appeal = Appeal.objects.create(
            for_denial=self.denial, outcome=AppealOutcome.LOST
        )
        appeal.refresh_from_db()
        self.assertEqual(appeal.outcome, AppealOutcome.LOST)


@override_settings(FIGHT_PAPERWORK_ENABLED=True)
class TestRecordAppealOutcome(APITestCase):
    """POST /ziggy/rest/appeals/record_outcome: a professional records the
    insurer's answer."""

    def setUp(self):
        self.domain = UserDomain.objects.create(
            name="outcomedomain",
            visible_phone_number="1234567890",
            internal_phone_number="0987654321",
            active=True,
            display_name="Outcome Domain",
            business_name="Outcome Business",
            country="USA",
            state="CA",
            city="Test City",
            address1="123 Test St",
            zipcode="12345",
        )
        self.professional = self._make_professional("outcomepro")
        self.denial = _make_denial(
            primary_professional=self.professional,
            creating_professional=self.professional,
            domain=self.domain,
        )
        self.appeal = Appeal.objects.create(
            for_denial=self.denial,
            pending=False,
            sent=True,
            primary_professional=self.professional,
            creating_professional=self.professional,
            domain=self.domain,
        )
        self._login("outcomepro")

    def _make_professional(self, username: str) -> ProfessionalUser:
        user = User.objects.create_user(
            username=f"{username}🐼{self.domain.id}",
            password="testpass",
            email=f"{username}@example.com",
        )
        user.is_active = True
        user.save()
        ExtraUserProperties.objects.create(user=user, email_verified=True)
        return ProfessionalUser.objects.create(
            user=user, active=True, npi_number="1234567890"
        )

    def _login(self, username: str) -> None:
        self.client.logout()
        self.client.login(username=f"{username}🐼{self.domain.id}", password="testpass")
        session = self.client.session
        session["domain_id"] = str(self.domain.id)
        session.save()

    def _post(self, **payload):
        payload.setdefault("appeal_id", self.appeal.id)
        return self.client.post(
            reverse("appeals-record-outcome"),
            json.dumps(payload),
            content_type="application/json",
        )

    def test_records_the_outcome_on_the_appeal(self):
        response = self._post(outcome="won")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.appeal.refresh_from_db()
        self.assertEqual(self.appeal.outcome, AppealOutcome.WON)

    def test_a_win_in_part_counts_as_success(self):
        self._post(outcome="partial")
        self.appeal.refresh_from_db()
        self.assertTrue(self.appeal.success)

    def test_a_loss_is_not_success(self):
        self._post(outcome="lost")
        self.appeal.refresh_from_db()
        self.assertFalse(self.appeal.success)

    def test_response_date_defaults_to_today(self):
        self._post(outcome="won")
        self.appeal.refresh_from_db()
        self.assertEqual(self.appeal.response_date, timezone.localdate())

    def test_response_date_given_is_kept(self):
        self._post(outcome="won", response_date="2026-11-02")
        self.appeal.refresh_from_db()
        self.assertEqual(self.appeal.response_date, datetime.date(2026, 11, 2))

    def test_future_response_date_is_refused(self):
        tomorrow = timezone.localdate() + datetime.timedelta(days=1)
        response = self._post(outcome="won", response_date=tomorrow.isoformat())
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_undecided_outcome_is_refused(self):
        response = self._post(outcome="pending")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_outcome_reaches_the_denial(self):
        self._post(outcome="lost")
        self.denial.refresh_from_db()
        self.assertEqual(self.denial.appeal_outcome, AppealOutcome.LOST)

    def test_recording_again_corrects_the_outcome(self):
        self._post(outcome="lost")
        self._post(outcome="won")
        self.denial.refresh_from_db()
        self.assertEqual(self.denial.appeal_outcome, AppealOutcome.WON)

    def test_success_rate_counts_the_recorded_win(self):
        self._post(outcome="won")
        stats = self.client.get(reverse("appeals-absolute-stats")).json()
        self.assertEqual(stats["success_rate"], 100.0)

    def test_outcome_is_shown_on_the_appeal(self):
        self._post(outcome="partial")
        response = self.client.get(reverse("appeals-detail", args=[self.appeal.id]))
        self.assertEqual(response.json()["outcome"], AppealOutcome.PARTIAL)

    def test_anonymous_request_is_refused(self):
        self.client.logout()
        response = self._post(outcome="won")
        self.assertIn(
            response.status_code,
            (status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN),
        )

    def _login_as_the_appeals_patient(self) -> None:
        user = User.objects.create_user(
            username="outcomepatient", password="testpass", email="p@example.com"
        )
        ExtraUserProperties.objects.create(user=user, email_verified=True)
        patient = PatientUser.objects.create(user=user, active=True)
        Appeal.objects.filter(pk=self.appeal.pk).update(patient_user=patient)
        self.client.logout()
        self.client.login(username="outcomepatient", password="testpass")

    def test_patient_cannot_record_an_outcome(self):
        self._login_as_the_appeals_patient()
        response = self._post(outcome="won")
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_patients_refused_request_leaves_the_appeal_alone(self):
        self._login_as_the_appeals_patient()
        self._post(outcome="won")
        self.appeal.refresh_from_db()
        self.assertIsNone(self.appeal.outcome)

    def _login_as_a_professional_who_is_the_patient(self) -> ProfessionalUser:
        professional = self._make_professional("clinicianpatient")
        patient = PatientUser.objects.create(user=professional.user, active=True)
        Appeal.objects.filter(pk=self.appeal.pk).update(
            patient_user=patient, patient_visible=True
        )
        self._login("clinicianpatient")
        return professional

    def test_professional_cannot_record_on_an_appeal_they_are_the_patient_of(self):
        professional = self._login_as_a_professional_who_is_the_patient()
        self.assertIn(self.appeal, Appeal.filter_to_allowed_appeals(professional.user))
        response = self._post(outcome="won")
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def _invite(self, **payload):
        return self.client.post(
            reverse("appeals-invite-provider"),
            json.dumps({"appeal_id": self.appeal.id, **payload}),
            content_type="application/json",
        )

    def test_the_patient_cannot_add_themselves_as_a_professional_by_id(self):
        professional = self._login_as_a_professional_who_is_the_patient()
        response = self._invite(professional_id=professional.id)
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_the_patient_cannot_add_themselves_as_a_professional_by_email(self):
        professional = self._login_as_a_professional_who_is_the_patient()
        self._invite(email=professional.user.email)
        self.assertEqual(self._post(outcome="won").status_code, 404)

    def test_the_patient_can_still_invite_another_professional(self):
        self._login_as_a_professional_who_is_the_patient()
        other = self._make_professional("invitedpro")
        response = self._invite(professional_id=other.id)
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_another_professionals_appeal_is_not_found(self):
        self._make_professional("otherpro")
        self._login("otherpro")
        response = self._post(outcome="won")
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)


class TestOutcomeInTheApiSchema(TestCase):
    def test_both_outcome_fields_share_one_named_enum(self):
        # Unnamed, drf-spectacular calls the second one "Outcome<hash>Enum",
        # and generated API clients would depend on that name.
        schemas = SchemaGenerator().get_schema(public=True)["components"]["schemas"]
        self.assertEqual(
            [
                name
                for name, schema in schemas.items()
                if schema.get("enum") == AppealOutcome.values
            ],
            ["AppealOutcomeEnum"],
        )
