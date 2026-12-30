"""Tests for follow-up email functionality."""

import datetime
import pytest
from asgiref.sync import sync_to_async
from unittest.mock import patch, MagicMock
from django.db import connection
from django.core import mail
from django.template.loader import render_to_string
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from fighthealthinsurance.models import (
    Denial,
    FollowUpSched,
    FollowUpType,
    PlanSource,
)
from fighthealthinsurance.followup_emails import (
    FollowUpEmailSender,
    ThankyouEmailSender,
)
from fighthealthinsurance.common_view_logic import schedule_follow_ups


@pytest.fixture
def test_denial(db):
    """Create a test denial with raw email set."""
    email = "test@test-fhi.com"
    hashed_email = Denial.get_hashed_email(email)
    denial = Denial.objects.create(
        denial_text="Test denial text",
        hashed_email=hashed_email,
        raw_email=email,
        health_history="",
    )
    return denial


def _denial_for(email):
    """A case that keeps this email: follow-ups go to the case's address."""
    return Denial.objects.create(
        denial_text="Test denial text",
        hashed_email=Denial.get_hashed_email(email),
        raw_email=email,
        health_history="",
    )


@pytest.fixture
def test_followup_sched(test_denial):
    """Create a test follow-up schedule."""
    followup = FollowUpSched.objects.create(
        email=test_denial.raw_email,
        denial_id=test_denial,
        follow_up_date=datetime.date.today() - datetime.timedelta(days=1),
        follow_up_sent=False,
    )
    return followup


@pytest.fixture
def followup_types(db):
    """Get or create the three standard FollowUpType records."""
    fut_7, _ = FollowUpType.objects.get_or_create(
        name="followup_7day",
        defaults={
            "template_name": "followup_7day",
            "subject": "Fight Health Insurance: Checking in after a week",
            "text": "7-day check-in",
            "duration": datetime.timedelta(days=7),
        },
    )
    fut_30, _ = FollowUpType.objects.get_or_create(
        name="followup_30day",
        defaults={
            "template_name": "followup_30day",
            "subject": "Fight Health Insurance: Checking in after a month",
            "text": "30-day check-in",
            "duration": datetime.timedelta(days=30),
        },
    )
    fut_90, _ = FollowUpType.objects.get_or_create(
        name="followup_90day",
        defaults={
            "template_name": "followup_90day",
            "subject": "Fight Health Insurance: One last check-in",
            "text": "90-day check-in",
            "duration": datetime.timedelta(days=90),
        },
    )
    return fut_7, fut_30, fut_90


@pytest.mark.django_db
def test_schedule_followups_includes_1day_when_type_exists(test_denial):
    """A 1-day follow-up is scheduled when followup_1day type exists."""

    FollowUpType.objects.get_or_create(
        name="followup_1day",
        defaults={
            "template_name": "followup_1day",
            "subject": "day1",
            "text": "hiii",
            "duration": datetime.timedelta(days=1),
        },
    )

    schedule_follow_ups(email="patient@gmail.com", denial=test_denial)

    sched = FollowUpSched.objects.get(
        denial_id=test_denial, follow_up_type__name="followup_1day"
    )
    assert sched.follow_up_date == test_denial.date + datetime.timedelta(days=1)


@pytest.mark.django_db
class TestFollowUpEmailSender:
    """Test the FollowUpEmailSender class."""

    def test_find_candidates_returns_unsent_past_followups(self, test_followup_sched):
        """Test that find_candidates returns follow-ups that are past due and not sent."""
        sender = FollowUpEmailSender()
        candidates = sender.find_candidates()
        assert len(candidates) == 1
        assert candidates[0] == test_followup_sched

    def test_find_candidates_excludes_future_followups(self, test_denial):
        """Test that find_candidates excludes future follow-ups."""
        # Create a follow-up for the future
        FollowUpSched.objects.create(
            email=test_denial.raw_email,
            denial_id=test_denial,
            follow_up_date=datetime.date.today() + datetime.timedelta(days=5),
            follow_up_sent=False,
        )
        sender = FollowUpEmailSender()
        candidates = sender.find_candidates()
        assert len(candidates) == 0

    def test_find_candidates_excludes_already_sent(self, test_denial):
        """Test that find_candidates excludes already sent follow-ups."""
        FollowUpSched.objects.create(
            email=test_denial.raw_email,
            denial_id=test_denial,
            follow_up_date=datetime.date.today() - datetime.timedelta(days=1),
            follow_up_sent=True,
            follow_up_sent_date=timezone.now() - datetime.timedelta(days=1),
        )
        sender = FollowUpEmailSender()
        candidates = sender.find_candidates()
        assert len(candidates) == 0

    @patch("fighthealthinsurance.followup_emails.send_fallback_email")
    def test_dosend_sends_email_and_updates_followup(
        self, mock_send_email, test_followup_sched
    ):
        """Test that dosend sends the email and updates the follow-up schedule."""
        sender = FollowUpEmailSender()
        result = sender.dosend(follow_up_sched=test_followup_sched)

        assert result is True
        mock_send_email.assert_called_once()

        # Refresh from database
        test_followup_sched.refresh_from_db()
        assert test_followup_sched.follow_up_sent is True
        assert test_followup_sched.follow_up_sent_date is not None

    @patch("fighthealthinsurance.followup_emails.send_fallback_email")
    def test_dosend_handles_email_failure(self, mock_send_email, test_followup_sched):
        """Test that dosend handles email sending failures gracefully."""
        mock_send_email.side_effect = Exception("Email sending failed")

        sender = FollowUpEmailSender()
        result = sender.dosend(follow_up_sched=test_followup_sched)

        assert result is False

        # Refresh from database - should not be marked as sent
        test_followup_sched.refresh_from_db()
        assert test_followup_sched.follow_up_sent is False

    @patch("fighthealthinsurance.followup_emails.send_fallback_email")
    def test_dosend_refuses_when_the_case_withdrew_its_email(
        self, mock_send_email, test_denial, test_followup_sched
    ):
        """No email goes; the row is closed and keeps no copy of the address."""
        Denial.objects.filter(pk=test_denial.pk).update(raw_email=None)

        result = FollowUpEmailSender().dosend(follow_up_sched=test_followup_sched)

        assert result is False
        mock_send_email.assert_not_called()
        test_followup_sched.refresh_from_db()
        assert (test_followup_sched.follow_up_sent, test_followup_sched.email) == (
            True,
            "",
        )

    @patch("fighthealthinsurance.followup_emails.send_fallback_email")
    def test_dosend_does_not_recreate_a_row_cancelled_after_it_was_read(
        self, mock_send_email, test_followup_sched
    ):
        """A sender holding a copy of a row cancelled since sends nothing and
        does not put the row, or its address, back."""
        FollowUpSched.objects.filter(pk=test_followup_sched.pk).delete()

        FollowUpEmailSender().dosend(follow_up_sched=test_followup_sched)

        mock_send_email.assert_not_called()
        assert not FollowUpSched.objects.filter(pk=test_followup_sched.pk).exists()

    @patch("fighthealthinsurance.followup_emails.send_fallback_email")
    def test_dosend_leaves_a_row_restarted_after_it_was_read(
        self, mock_send_email, test_followup_sched
    ):
        """The old copy neither sends nor marks the restarted round sent."""
        restarted_for = datetime.date.today() + datetime.timedelta(days=7)
        FollowUpSched.objects.filter(pk=test_followup_sched.pk).update(
            follow_up_date=restarted_for
        )

        FollowUpEmailSender().dosend(follow_up_sched=test_followup_sched)

        mock_send_email.assert_not_called()
        row = FollowUpSched.objects.get(pk=test_followup_sched.pk)
        assert (row.follow_up_sent, row.follow_up_date) == (False, restarted_for)

    @patch("fighthealthinsurance.followup_emails.send_fallback_email")
    def test_dosend_sends_to_the_cases_current_address(
        self, mock_send_email, test_denial, test_followup_sched
    ):
        """The row's copy of the address can be out of date; the case's is not."""
        Denial.objects.filter(pk=test_denial.pk).update(
            raw_email="rebecca.crumpler@test-fhi.com"
        )

        FollowUpEmailSender().dosend(follow_up_sched=test_followup_sched)

        assert (
            mock_send_email.call_args.kwargs["to_email"]
            == "rebecca.crumpler@test-fhi.com"
        )

    @patch("fighthealthinsurance.followup_emails.send_fallback_email")
    def test_send_all_sends_to_all_candidates(self, mock_send_email):
        """Test that send_all sends to all candidates."""
        # Create multiple follow-ups
        for i in range(3):
            email = f"test{i}@test-fhi.com"
            FollowUpSched.objects.create(
                email=email,
                denial_id=_denial_for(email),
                follow_up_date=datetime.date.today() - datetime.timedelta(days=1),
                follow_up_sent=False,
            )

        sender = FollowUpEmailSender()
        count = sender.send_all()

        assert count == 3
        assert mock_send_email.call_count == 3

    @patch("fighthealthinsurance.followup_emails.send_fallback_email")
    def test_send_all_respects_count_limit(self, mock_send_email):
        """Test that send_all respects the count limit."""
        # Create multiple follow-ups
        for i in range(5):
            email = f"test{i}@test-fhi.com"
            FollowUpSched.objects.create(
                email=email,
                denial_id=_denial_for(email),
                follow_up_date=datetime.date.today() - datetime.timedelta(days=1),
                follow_up_sent=False,
            )

        sender = FollowUpEmailSender()
        count = sender.send_all(count=2)

        assert count == 2
        assert mock_send_email.call_count == 2

    def test_dosend_by_email(self, test_followup_sched):
        """Test that dosend can find follow-up by email."""
        sender = FollowUpEmailSender()

        with patch("fighthealthinsurance.followup_emails.send_fallback_email"):
            result = sender.dosend(email=test_followup_sched.email)
            assert result is True

    def test_find_candidates_excludes_old_followups(self, test_denial):
        """Test that find_candidates excludes follow-ups older than six months."""
        followup = FollowUpSched.objects.create(
            email=test_denial.raw_email,
            denial_id=test_denial,
            follow_up_date=datetime.date.today() - datetime.timedelta(days=1),
            follow_up_sent=False,
        )
        # Backdate the initial field beyond six months
        FollowUpSched.objects.filter(pk=followup.pk).update(
            initial=datetime.date.today() - datetime.timedelta(days=200)
        )
        sender = FollowUpEmailSender()
        candidates = sender.find_candidates()
        assert len(candidates) == 0

    def test_dosend_raises_when_no_params(self):
        """Test that dosend raises when neither email nor follow_up_sched provided."""
        sender = FollowUpEmailSender()

        with pytest.raises(
            Exception, match="One of email and follow_up_sched must be set"
        ):
            sender.dosend()

    @patch("fighthealthinsurance.followup_emails.send_fallback_email")
    def test_dosend_with_both_params_uses_follow_up_sched(
        self, mock_send_email, test_followup_sched
    ):
        """Test that dosend uses follow_up_sched email when both params provided."""
        sender = FollowUpEmailSender()
        result = sender.dosend(
            follow_up_sched=test_followup_sched, email="different@test-fhi.com"
        )

        assert result is True
        # Should use the email from follow_up_sched, not the provided one
        mock_send_email.assert_called_once()
        call_kwargs = mock_send_email.call_args[1]
        assert call_kwargs["to_email"] == test_followup_sched.email

    @patch("fighthealthinsurance.followup_emails.send_fallback_email")
    def test_dosend_uses_followup_type_template(
        self, mock_send_email, test_denial, followup_types
    ):
        """Test that dosend uses template_name and subject from FollowUpType."""
        fut_7, _, _ = followup_types
        sched = FollowUpSched.objects.create(
            email=test_denial.raw_email,
            denial_id=test_denial,
            follow_up_type=fut_7,
            follow_up_date=datetime.date.today() - datetime.timedelta(days=1),
            follow_up_sent=False,
        )

        sender = FollowUpEmailSender()
        result = sender.dosend(follow_up_sched=sched)

        assert result is True
        mock_send_email.assert_called_once()
        call_kwargs = mock_send_email.call_args[1]
        assert call_kwargs["template_name"] == "followup_7day"
        assert call_kwargs["subject"] == fut_7.subject

    @patch("fighthealthinsurance.followup_emails.send_fallback_email")
    def test_dosend_names_a_first_level_appeal_for_a_first_denial(
        self, mock_send_email, test_followup_sched
    ):
        Denial.objects.filter(pk=test_followup_sched.denial_id_id).update(
            denial_text="The service is not medically necessary."
        )
        FollowUpEmailSender().dosend(follow_up_sched=test_followup_sched)

        assert mock_send_email.call_args[1]["context"]["appeal_level"] == "first"

    @patch("fighthealthinsurance.followup_emails.send_fallback_email")
    def test_dosend_names_a_second_level_appeal_once_an_appeal_was_upheld(
        self, mock_send_email, test_followup_sched
    ):
        Denial.objects.filter(pk=test_followup_sched.denial_id_id).update(
            denial_text="After review we have upheld our original decision."
        )
        FollowUpEmailSender().dosend(follow_up_sched=test_followup_sched)

        assert mock_send_email.call_args[1]["context"]["appeal_level"] == "second"

    @patch("fighthealthinsurance.followup_emails.send_fallback_email")
    def test_dosend_names_the_internal_appeals_done_when_the_letter_says_so(
        self, mock_send_email, test_followup_sched
    ):
        Denial.objects.filter(pk=test_followup_sched.denial_id_id).update(
            denial_text="You have exhausted all internal appeals."
        )
        FollowUpEmailSender().dosend(follow_up_sched=test_followup_sched)

        assert mock_send_email.call_args[1]["context"]["appeal_level"] == "final"

    @pytest.mark.parametrize(
        "plan_source, applies", [("Medicare Advantage", False), (None, True)]
    )
    @patch("fighthealthinsurance.followup_emails.send_fallback_email")
    def test_dosend_says_whether_a_state_regulator_has_a_say_over_the_plan(
        self, mock_send_email, test_denial, test_followup_sched, plan_source, applies
    ):
        if plan_source:
            source, _ = PlanSource.objects.get_or_create(
                name=plan_source,
                defaults={"regex": "zzznever", "negative_regex": "zzznever"},
            )
            test_denial.plan_source.add(source)
        FollowUpEmailSender().dosend(follow_up_sched=test_followup_sched)

        assert mock_send_email.call_args[1]["context"]["state_regulator"] is applies

    @patch("fighthealthinsurance.followup_emails.send_fallback_email")
    def test_dosend_passes_the_patients_union_link_when_set(
        self, mock_send_email, test_followup_sched, settings
    ):
        settings.PATIENTS_UNION_URL = "https://union.example.org/join"
        FollowUpEmailSender().dosend(follow_up_sched=test_followup_sched)

        context = mock_send_email.call_args[1]["context"]
        assert context["patients_union_url"] == "https://union.example.org/join"

    @patch("fighthealthinsurance.followup_emails.send_fallback_email")
    def test_dosend_passes_no_patients_union_link_by_default(
        self, mock_send_email, test_followup_sched, settings
    ):
        settings.PATIENTS_UNION_URL = ""
        FollowUpEmailSender().dosend(follow_up_sched=test_followup_sched)

        assert mock_send_email.call_args[1]["context"]["patients_union_url"] == ""

    @patch("fighthealthinsurance.followup_emails.send_fallback_email")
    def test_dosend_falls_back_for_null_type(
        self, mock_send_email, test_followup_sched
    ):
        """Test that dosend uses generic template when follow_up_type is None."""
        sender = FollowUpEmailSender()
        result = sender.dosend(follow_up_sched=test_followup_sched)

        assert result is True
        mock_send_email.assert_called_once()
        call_kwargs = mock_send_email.call_args[1]
        assert call_kwargs["template_name"] == "followup"
        assert call_kwargs["subject"] == "Following up from Fight Health Insurance"

    @patch("fighthealthinsurance.followup_emails.send_fallback_email")
    def test_dosend_skips_stale_followup_when_later_already_sent(
        self, mock_send_email, test_denial, followup_types
    ):
        """Test that 7-day email is suppressed if 30-day was already sent."""
        fut_7, fut_30, _ = followup_types

        # Create the 30-day follow-up as already sent
        FollowUpSched.objects.create(
            email=test_denial.raw_email,
            denial_id=test_denial,
            follow_up_type=fut_30,
            follow_up_date=datetime.date.today() - datetime.timedelta(days=1),
            follow_up_sent=True,
            follow_up_sent_date=timezone.now() - datetime.timedelta(days=1),
        )

        # Create the 7-day follow-up as unsent
        sched_7 = FollowUpSched.objects.create(
            email=test_denial.raw_email,
            denial_id=test_denial,
            follow_up_type=fut_7,
            follow_up_date=datetime.date.today() - datetime.timedelta(days=1),
            follow_up_sent=False,
        )

        sender = FollowUpEmailSender()
        result = sender.dosend(follow_up_sched=sched_7)

        assert result is True
        # No email should have been sent
        mock_send_email.assert_not_called()
        # But it should be marked as sent
        sched_7.refresh_from_db()
        assert sched_7.follow_up_sent is True

    @patch("fighthealthinsurance.followup_emails.send_fallback_email")
    def test_dosend_sends_when_no_later_followup_sent(
        self, mock_send_email, test_denial, followup_types
    ):
        """Test that 7-day email is sent when no later follow-up was sent yet."""
        fut_7, fut_30, _ = followup_types

        # 30-day follow-up exists but is NOT sent yet
        FollowUpSched.objects.create(
            email=test_denial.raw_email,
            denial_id=test_denial,
            follow_up_type=fut_30,
            follow_up_date=datetime.date.today() + datetime.timedelta(days=23),
            follow_up_sent=False,
        )

        sched_7 = FollowUpSched.objects.create(
            email=test_denial.raw_email,
            denial_id=test_denial,
            follow_up_type=fut_7,
            follow_up_date=datetime.date.today() - datetime.timedelta(days=1),
            follow_up_sent=False,
        )

        sender = FollowUpEmailSender()
        result = sender.dosend(follow_up_sched=sched_7)

        assert result is True
        mock_send_email.assert_called_once()


@pytest.mark.django_db
class TestScheduleFollowUps:
    """Test the schedule_follow_ups helper function."""

    def test_creates_multiple_records_for_new_denial(self, test_denial, followup_types):
        """Test that schedule_follow_ups creates 4 FollowUpSched records."""
        schedule_follow_ups(test_denial.raw_email, test_denial)

        scheds = FollowUpSched.objects.filter(denial_id=test_denial)
        assert scheds.count() == 4

        type_names = set(s.follow_up_type.name for s in scheds)
        assert type_names == {
            "followup_1day",
            "followup_7day",
            "followup_30day",
            "followup_90day",
        }

    def test_correct_follow_up_dates(self, test_denial, followup_types):
        """Test that follow-up dates are correctly calculated."""
        schedule_follow_ups(test_denial.raw_email, test_denial)

        for sched in FollowUpSched.objects.filter(denial_id=test_denial):
            expected_date = test_denial.date + sched.follow_up_type.duration
            assert sched.follow_up_date == expected_date

    def test_prevents_duplicates(self, test_denial, followup_types):
        """Test that calling schedule_follow_ups twice doesn't create duplicates."""
        schedule_follow_ups(test_denial.raw_email, test_denial)
        schedule_follow_ups(test_denial.raw_email, test_denial)

        scheds = FollowUpSched.objects.filter(denial_id=test_denial)
        assert scheds.count() == 4

    def test_skips_past_dates_for_old_denials(self, test_denial, followup_types):
        """Test that follow-ups with past dates are skipped for old denials."""
        # Backdate the denial to 45 days ago so 7-day and 30-day are in the past
        old_date = datetime.date.today() - datetime.timedelta(days=45)
        Denial.objects.filter(pk=test_denial.pk).update(date=old_date)
        test_denial.refresh_from_db()

        schedule_follow_ups(test_denial.raw_email, test_denial)

        scheds = FollowUpSched.objects.filter(denial_id=test_denial)
        # Only the 90-day follow-up should be created (45 + 90 = 135 days from now)
        assert scheds.count() == 1
        assert scheds[0].follow_up_type.name == "followup_90day"

    def test_skips_all_for_very_old_denial(self, test_denial, followup_types):
        """Test that no follow-ups are created for very old denials."""
        old_date = datetime.date.today() - datetime.timedelta(days=100)
        Denial.objects.filter(pk=test_denial.pk).update(date=old_date)
        test_denial.refresh_from_db()

        schedule_follow_ups(test_denial.raw_email, test_denial)

        scheds = FollowUpSched.objects.filter(denial_id=test_denial)
        assert scheds.count() == 0

    def test_from_date_schedules_relative_to_given_date(
        self, test_denial, followup_types
    ):
        """Test that from_date overrides denial.date for scheduling."""
        today = datetime.date.today()
        schedule_follow_ups(test_denial.raw_email, test_denial, from_date=today)

        for sched in FollowUpSched.objects.filter(denial_id=test_denial):
            expected_date = today + sched.follow_up_type.duration
            assert sched.follow_up_date == expected_date

    def test_from_date_reschedules_old_denial_from_today(
        self, test_denial, followup_types
    ):
        """Test that passing from_date=today for an old denial creates all 4."""
        old_date = datetime.date.today() - datetime.timedelta(days=45)
        Denial.objects.filter(pk=test_denial.pk).update(date=old_date)
        test_denial.refresh_from_db()

        # Without from_date, only 90-day would be created
        schedule_follow_ups(test_denial.raw_email, test_denial)
        assert FollowUpSched.objects.filter(denial_id=test_denial).count() == 1

        # With from_date=today, all 4 should be created
        schedule_follow_ups(
            test_denial.raw_email,
            test_denial,
            from_date=datetime.date.today(),
        )
        assert FollowUpSched.objects.filter(denial_id=test_denial).count() == 4

    def test_upsert_updates_email_on_second_call(self, test_denial, followup_types):
        """Test that calling with a different email updates existing records."""
        schedule_follow_ups(test_denial.raw_email, test_denial)
        new_email = "updated@test-fhi.com"
        schedule_follow_ups(new_email, test_denial)

        scheds = FollowUpSched.objects.filter(denial_id=test_denial)
        assert scheds.count() == 4
        for sched in scheds:
            assert sched.email == new_email

    def test_creates_nothing_when_no_matching_followup_types(self, test_denial):
        """Test that nothing is created when the expected FollowUpType records don't exist."""
        # Remove any matching types (may exist from data migration)
        FollowUpType.objects.filter(
            name__in=[
                "followup_1day",
                "followup_7day",
                "followup_30day",
                "followup_90day",
            ]
        ).delete()

        schedule_follow_ups(test_denial.raw_email, test_denial)

        scheds = FollowUpSched.objects.filter(denial_id=test_denial)
        assert scheds.count() == 0


@pytest.mark.django_db
class TestFollowUpEmailTemplates:
    """Test that follow-up email templates render correctly and contain expected content."""

    def test_followup_html_contains_how_to_help_link(self):
        """Test that the HTML follow-up email contains the how-to-help link."""
        context = {
            "followup_link": "https://example.com/followup/123",
            "selected_appeal": True,
        }
        html_content = render_to_string("emails/followup.html", context)

        assert "fighthealthinsurance.com/how-to-help" in html_content
        assert "Thank you for being part of our community" in html_content
        assert "Share your experience" in html_content
        assert "Follow us on social media" in html_content

    def test_followup_txt_contains_how_to_help_link(self):
        """Test that the plain text follow-up email contains the how-to-help link."""
        context = {
            "followup_link": "https://example.com/followup/123",
            "selected_appeal": True,
        }
        txt_content = render_to_string("emails/followup.txt", context)

        assert "fighthealthinsurance.com/how-to-help" in txt_content
        assert "Thank you for being part of our community" in txt_content

    def test_fax_followup_html_contains_how_to_help_link(self):
        """Test that the HTML fax follow-up email contains the how-to-help link."""
        context = {
            "name": "Test User",
            "success": True,
            "fax_redo_link": "https://example.com/fax/redo/123",
        }
        html_content = render_to_string("emails/fax_followup.html", context)

        assert "fighthealthinsurance.com/how-to-help" in html_content
        assert "Thank you for being part of our community" in html_content

    def test_fax_followup_txt_contains_how_to_help_link(self):
        """Test that the plain text fax follow-up email contains the how-to-help link."""
        context = {
            "name": "Test User",
            "success": True,
            "fax_redo_link": "https://example.com/fax/redo/123",
        }
        txt_content = render_to_string("emails/fax_followup.txt", context)

        assert "fighthealthinsurance.com/how-to-help" in txt_content
        assert "Thank you for being part of our community" in txt_content

    def test_followup_html_shows_correct_message_for_selected_appeal(self):
        """Test that the HTML email shows the correct message when appeal was selected."""
        context = {
            "followup_link": "https://example.com/followup/123",
            "selected_appeal": True,
        }
        html_content = render_to_string("emails/followup.html", context)

        assert "checking in to see if you were able to submit" in html_content

    def test_followup_html_shows_correct_message_for_no_appeal(self):
        """Test that the HTML email shows the correct message when no appeal was selected."""
        context = {
            "followup_link": "https://example.com/followup/123",
            "selected_appeal": False,
            "generated_proposals": True,
        }
        html_content = render_to_string("emails/followup.html", context)

        assert "Did one of the appeal letters work for you?" in html_content
        assert "Thank you for trying Fight Health Insurance" in html_content

    def test_followup_html_shows_correct_message_for_no_proposals(self):
        """Test follow-up template fallback message when no proposal was generated."""
        context = {
            "followup_link": "https://example.com/followup/123",
            "selected_appeal": False,
            "generated_proposals": False,
        }
        html_content = render_to_string("emails/followup.html", context)

        # Someone who stopped partway is not told we failed to write one.
        assert "didn't end up with an appeal letter" in html_content
        assert "generate" not in html_content

    def test_fax_followup_success_message(self):
        """Test that the fax follow-up shows success message when fax succeeded."""
        context = {
            "name": "Test User",
            "success": True,
            "fax_redo_link": "https://example.com/fax/redo/123",
        }
        html_content = render_to_string("emails/fax_followup.html", context)

        assert "fax was sent successfully" in html_content

    def test_fax_followup_failure_message(self):
        """Test that the fax follow-up shows failure message when fax failed."""
        context = {
            "name": "Test User",
            "success": False,
            "fax_redo_link": "https://example.com/fax/redo/123",
        }
        html_content = render_to_string("emails/fax_followup.html", context)

        assert "problem sending the fax" in html_content

    # --- New template tests ---

    def test_followup_7day_html_content(self):
        """Test 7-day HTML template has receipt confirmation messaging."""
        context = {
            "followup_link": "https://example.com/followup/123",
            "selected_appeal": True,
        }
        html = render_to_string("emails/followup_7day.html", context)

        assert "sent your appeal" in html
        assert "confirm" in html.lower()
        assert "fax" in html.lower()
        assert "mail" in html.lower()
        assert "fighthealthinsurance.com/how-to-help" in html

    def test_followup_7day_txt_content(self):
        """Test 7-day TXT template has receipt confirmation messaging."""
        context = {
            "followup_link": "https://example.com/followup/123",
            "selected_appeal": True,
        }
        txt = render_to_string("emails/followup_7day.txt", context)

        assert "sent your appeal" in txt
        assert "confirm" in txt.lower()
        assert "fighthealthinsurance.com/how-to-help" in txt

    def test_followup_7day_no_appeal_message(self):
        """Test 7-day template shows different message when no appeal selected."""
        context = {
            "followup_link": "https://example.com/followup/123",
            "selected_appeal": False,
        }
        html = render_to_string("emails/followup_7day.html", context)

        assert "didn't end up with an appeal letter" in html

    def test_followup_30day_html_content(self):
        """Test 30-day HTML template asks about hearing back."""
        context = {
            "followup_link": "https://example.com/followup/123",
            "selected_appeal": True,
        }
        html = render_to_string("emails/followup_30day.html", context)

        assert "heard back" in html.lower()
        assert "external review" in html.lower()
        assert "fighthealthinsurance.com/how-to-help" in html

    def test_followup_30day_txt_content(self):
        """Test 30-day TXT template asks about hearing back."""
        context = {
            "followup_link": "https://example.com/followup/123",
            "selected_appeal": True,
        }
        txt = render_to_string("emails/followup_30day.txt", context)

        assert "heard back" in txt.lower()
        assert "fighthealthinsurance.com/how-to-help" in txt

    def test_followup_90day_html_content(self):
        """Test 90-day HTML template is a final check-in."""
        context = {
            "followup_link": "https://example.com/followup/123",
            "selected_appeal": True,
        }
        html = render_to_string("emails/followup_90day.html", context)

        assert "90 days" in html
        assert "outcome" in html.lower()
        assert "fighthealthinsurance.com/how-to-help" in html

    def test_followup_90day_txt_content(self):
        """Test 90-day TXT template is a final check-in."""
        context = {
            "followup_link": "https://example.com/followup/123",
            "selected_appeal": True,
        }
        txt = render_to_string("emails/followup_90day.txt", context)

        assert "90 days" in txt
        assert "outcome" in txt.lower()
        assert "fighthealthinsurance.com/how-to-help" in txt

    def test_followup_90day_no_appeal_message(self):
        """Test 90-day template shows help message when no appeal selected."""
        context = {
            "followup_link": "https://example.com/followup/123",
            "selected_appeal": False,
        }
        html = render_to_string("emails/followup_90day.html", context)

        assert "here for you" in html


UNION_URL = "https://union.example.org/join"
FOLLOWUP_TEMPLATES = [
    "followup",
    "followup_1day",
    "followup_7day",
    "followup_30day",
    "followup_90day",
]


def _render_followup(template, ext, **overrides):
    context = {
        "followup_link": "https://example.com/followup/123",
        "selected_appeal": True,
        "generated_proposals": True,
        "appeal_level": None,
        "state_regulator": True,
        "patients_union_url": "",
    }
    context.update(overrides)
    return render_to_string(f"emails/{template}.{ext}", context)


class TestFollowUpEmailAppealLevel:
    """Each follow-up says which appeal level the person is on, and the
    30- and 90-day ones say what to do if that level is denied."""

    @pytest.mark.parametrize("template", FOLLOWUP_TEMPLATES)
    @pytest.mark.parametrize("ext", ["html", "txt"])
    def test_a_first_level_appeal_is_named(self, template, ext):
        body = _render_followup(template, ext, appeal_level="first")
        assert "Your appeal level: first-level appeal" in body

    @pytest.mark.parametrize("template", FOLLOWUP_TEMPLATES)
    @pytest.mark.parametrize("ext", ["html", "txt"])
    def test_a_second_level_appeal_is_named(self, template, ext):
        body = _render_followup(template, ext, appeal_level="second")
        assert "Your appeal level: second-level appeal" in body

    @pytest.mark.parametrize("template", FOLLOWUP_TEMPLATES)
    @pytest.mark.parametrize("ext", ["html", "txt"])
    def test_internal_appeals_done_is_named_not_as_second_level(self, template, ext):
        body = _render_followup(template, ext, appeal_level="final")
        assert "Your appeal level: internal appeals done" in body
        assert "second-level" not in body

    @pytest.mark.parametrize("ext", ["html", "txt"])
    def test_internal_appeals_done_points_to_external_review_now(self, ext):
        body = _render_followup("followup", ext, appeal_level="final")
        assert "the usual next step now, rather than another internal appeal" in body

    @pytest.mark.parametrize("selected_appeal", [True, None])
    @pytest.mark.parametrize("ext", ["html", "txt"])
    def test_7day_with_internal_appeals_done_asks_about_external_review(
        self, selected_appeal, ext
    ):
        body = _render_followup(
            "followup_7day", ext, appeal_level="final", selected_appeal=selected_appeal
        )
        assert "not another appeal to your insurance company" in body

    @pytest.mark.parametrize("selected_appeal", [True, None])
    @pytest.mark.parametrize("ext", ["html", "txt"])
    def test_7day_with_internal_appeals_done_does_not_say_to_send_it_to_the_insurer(
        self, selected_appeal, ext
    ):
        body = _render_followup(
            "followup_7day", ext, appeal_level="final", selected_appeal=selected_appeal
        )
        assert "now is a good time" not in body

    @pytest.mark.parametrize("template", ["followup_30day", "followup_90day"])
    @pytest.mark.parametrize("ext", ["html", "txt"])
    def test_later_emails_do_not_call_external_review_the_next_step_after_one(
        self, template, ext
    ):
        """The 7-day email already sent them to it."""
        body = _render_followup(template, ext, appeal_level="final")
        assert "usually your next step" not in body
        assert "you can take it to court" in body

    @pytest.mark.parametrize("template", ["followup_30day", "followup_90day"])
    @pytest.mark.parametrize("ext", ["html", "txt"])
    def test_later_emails_still_remind_someone_who_has_not_asked_for_a_review(
        self, template, ext
    ):
        body = _render_followup(template, ext, appeal_level="final")
        assert "haven't asked for one yet" in body

    @pytest.mark.parametrize("template", ["followup_30day", "followup_90day"])
    @pytest.mark.parametrize("ext", ["html", "txt"])
    @pytest.mark.parametrize("selected_appeal", [True, None])
    def test_with_internal_appeals_done_nothing_waits_on_the_insurers_answer(
        self, selected_appeal, template, ext
    ):
        body = _render_followup(
            template, ext, appeal_level="final", selected_appeal=selected_appeal
        )
        assert "heard back from your insurance company" not in body
        assert "contacting your insurance company again" not in body

    @pytest.mark.parametrize("template", FOLLOWUP_TEMPLATES)
    @pytest.mark.parametrize("ext", ["html", "txt"])
    def test_no_level_is_named_without_a_letter_to_read(self, template, ext):
        body = _render_followup(template, ext, appeal_level=None)
        assert "Your appeal level" not in body

    @pytest.mark.parametrize("template", FOLLOWUP_TEMPLATES)
    def test_no_level_is_named_when_no_letter_was_made(self, template):
        body = _render_followup(
            template,
            "html",
            appeal_level="first",
            selected_appeal=None,
            generated_proposals=False,
        )
        assert "Your appeal level" not in body

    @pytest.mark.parametrize("template", ["followup_30day", "followup_90day"])
    @pytest.mark.parametrize("ext", ["html", "txt"])
    def test_a_denied_first_level_appeal_points_to_a_second_level_appeal(
        self, template, ext
    ):
        body = _render_followup(template, ext, appeal_level="first")
        assert "If your first-level appeal was" in body
        assert "second-level appeal" in body

    @pytest.mark.parametrize(
        "template", ["followup", "followup_30day", "followup_90day"]
    )
    @pytest.mark.parametrize("ext", ["html", "txt"])
    def test_a_second_level_appeal_is_not_said_to_be_usual(self, template, ext):
        """Mostly employer plans have one; others go to an external review."""
        body = _render_followup(template, ext, appeal_level="first")
        assert "most plans" not in body.lower()
        assert "usually an external review by an independent reviewer" in body
        assert "some plans, mostly employer plans" in body

    @pytest.mark.parametrize(
        "template", ["followup", "followup_30day", "followup_90day"]
    )
    @pytest.mark.parametrize("ext", ["html", "txt"])
    @pytest.mark.parametrize("level", ["second", "final"])
    @pytest.mark.parametrize("applies", [True, False])
    def test_the_state_regulator_is_named_only_when_one_oversees_the_plan(
        self, template, ext, level, applies
    ):
        body = _render_followup(
            template, ext, appeal_level=level, state_regulator=applies
        )
        assert ("your state's insurance" in body) is applies
        assert ("the agency that oversees your plan" in body) is not applies
        assert "external review" in body

    @pytest.mark.parametrize("template", ["followup_30day", "followup_90day"])
    @pytest.mark.parametrize("ext", ["html", "txt"])
    def test_a_denied_second_level_appeal_points_to_external_review(
        self, template, ext
    ):
        body = _render_followup(template, ext, appeal_level="second")
        assert "If your second-level appeal was" in body
        assert "external review by an independent reviewer" in body


class TestFollowUpEmailPatientsUnion:
    """The Patients Union link is optional: shown only when configured."""

    @pytest.mark.parametrize("template", FOLLOWUP_TEMPLATES)
    def test_html_links_the_patients_union_when_set(self, template):
        body = _render_followup(template, "html", patients_union_url=UNION_URL)
        assert f'href="{UNION_URL}"' in body

    @pytest.mark.parametrize("template", FOLLOWUP_TEMPLATES)
    def test_txt_gives_the_patients_union_link_its_own_line_when_set(
        self, template
    ):
        body = _render_followup(template, "txt", patients_union_url=UNION_URL)
        assert UNION_URL in body.splitlines()

    @pytest.mark.parametrize("template", FOLLOWUP_TEMPLATES)
    @pytest.mark.parametrize("ext", ["html", "txt"])
    def test_the_patients_union_is_left_out_when_unset(self, template, ext):
        body = _render_followup(template, ext, patients_union_url="")
        assert "Patients Union" not in body

    @pytest.mark.parametrize("template", FOLLOWUP_TEMPLATES)
    def test_the_patients_union_shows_even_when_no_letter_was_made(self, template):
        body = _render_followup(
            template,
            "txt",
            patients_union_url=UNION_URL,
            selected_appeal=None,
            generated_proposals=False,
        )
        assert UNION_URL in body.splitlines()


@pytest.mark.django_db
class TestFollowUpEmailGrouping:
    """Test that follow-up emails are grouped by email address."""

    def _create_denial(self, email="patient@gmail.com"):
        hashed_email = Denial.get_hashed_email(email)
        return Denial.objects.create(
            denial_text="Test denial text",
            hashed_email=hashed_email,
            raw_email=email,
            health_history="",
        )

    @patch("fighthealthinsurance.followup_emails.send_fallback_email")
    def test_send_all_single_followup_passes_through(
        self, mock_send_email, followup_types
    ):
        """Single denial with one follow-up works through the grouping path."""
        email = "patient@gmail.com"
        denial = self._create_denial(email)
        fut_7, _, _ = followup_types

        sched = FollowUpSched.objects.create(
            email=email,
            denial_id=denial,
            follow_up_type=fut_7,
            follow_up_date=datetime.date.today() - datetime.timedelta(days=1),
            follow_up_sent=False,
        )

        sender = FollowUpEmailSender()
        count = sender.send_all()

        assert count == 1
        assert mock_send_email.call_count == 1
        sched.refresh_from_db()
        assert sched.follow_up_sent is True

    @patch("fighthealthinsurance.followup_emails.send_fallback_email")
    def test_send_all_groups_same_email_sends_once(
        self, mock_send_email, followup_types
    ):
        """Two denials for the same email with due follow-ups → only 1 email sent."""
        email = "patient@gmail.com"
        denial1 = self._create_denial(email)
        denial2 = self._create_denial(email)
        fut_7, _, _ = followup_types

        sched1 = FollowUpSched.objects.create(
            email=email,
            denial_id=denial1,
            follow_up_type=fut_7,
            follow_up_date=datetime.date.today() - datetime.timedelta(days=1),
            follow_up_sent=False,
        )
        sched2 = FollowUpSched.objects.create(
            email=email,
            denial_id=denial2,
            follow_up_type=fut_7,
            follow_up_date=datetime.date.today() - datetime.timedelta(days=1),
            follow_up_sent=False,
        )

        sender = FollowUpEmailSender()
        count = sender.send_all()

        assert count == 1
        assert mock_send_email.call_count == 1

        sched1.refresh_from_db()
        sched2.refresh_from_db()
        assert sched1.follow_up_sent is True
        assert sched2.follow_up_sent is True

    @patch("fighthealthinsurance.followup_emails.send_fallback_email")
    def test_send_all_skips_a_withdrawn_case_and_emails_the_other(
        self, mock_send_email, followup_types
    ):
        """One address, two cases: the case that withdrew its email neither
        gets an email nor suppresses the other case's follow-up."""
        email = "rebecca.crumpler@test-fhi.com"
        withdrawn = self._create_denial(email)
        Denial.objects.filter(pk=withdrawn.pk).update(raw_email=None)
        kept = self._create_denial(email)
        fut_7, fut_30, _ = followup_types
        yesterday = datetime.date.today() - datetime.timedelta(days=1)
        # The withdrawn case's row is the longer one, so it comes first.
        withdrawn_sched = FollowUpSched.objects.create(
            email=email,
            denial_id=withdrawn,
            follow_up_type=fut_30,
            follow_up_date=yesterday,
        )
        kept_sched = FollowUpSched.objects.create(
            email=email,
            denial_id=kept,
            follow_up_type=fut_7,
            follow_up_date=yesterday,
        )

        FollowUpEmailSender().send_all()

        assert mock_send_email.call_count == 1
        withdrawn_sched.refresh_from_db()
        kept_sched.refresh_from_db()
        assert withdrawn_sched.email == ""
        assert kept_sched.follow_up_sent is True

    @patch("fighthealthinsurance.followup_emails.send_fallback_email")
    def test_send_all_groups_by_the_cases_current_address(
        self, mock_send_email, followup_types
    ):
        """Two cases now at one address get one email, whatever old address
        their rows copied."""
        email = "rebecca.crumpler@test-fhi.com"
        fut_7, _, _ = followup_types
        for old_copy in ("old-1@test-fhi.com", "old-2@test-fhi.com"):
            FollowUpSched.objects.create(
                email=old_copy,
                denial_id=self._create_denial(email),
                follow_up_type=fut_7,
                follow_up_date=datetime.date.today() - datetime.timedelta(days=1),
            )

        FollowUpEmailSender().send_all()

        assert mock_send_email.call_count == 1

    @patch("fighthealthinsurance.followup_emails.send_fallback_email")
    def test_suppression_leaves_a_row_restarted_after_it_was_read(
        self, mock_send_email, followup_types
    ):
        """A batch read before a restart must not mark the restarted row sent
        when it suppresses the rest of the address's group."""
        email = "rebecca.crumpler@test-fhi.com"
        fut_7, fut_30, _ = followup_types
        yesterday = datetime.date.today() - datetime.timedelta(days=1)
        FollowUpSched.objects.create(
            email=email,
            denial_id=self._create_denial(email),
            follow_up_type=fut_30,
            follow_up_date=yesterday,
        )
        restarted = FollowUpSched.objects.create(
            email=email,
            denial_id=self._create_denial(email),
            follow_up_type=fut_7,
            follow_up_date=yesterday,
        )
        sender = FollowUpEmailSender()
        batch = sender.find_all_due()
        restarted_for = datetime.date.today() + datetime.timedelta(days=7)
        FollowUpSched.objects.filter(pk=restarted.pk).update(
            follow_up_date=restarted_for
        )

        sender.send_all(candidates=batch)

        restarted.refresh_from_db()
        assert (restarted.follow_up_sent, restarted.follow_up_date) == (
            False,
            restarted_for,
        )

    def _queries_to_send_one_address(self, cases, fut_7):
        email = "rebecca.crumpler@test-fhi.com"
        for _ in range(cases):
            FollowUpSched.objects.create(
                email=email,
                denial_id=self._create_denial(email),
                follow_up_type=fut_7,
                follow_up_date=datetime.date.today() - datetime.timedelta(days=1),
            )
        with patch("fighthealthinsurance.followup_emails.send_fallback_email"):
            with CaptureQueriesContext(connection) as queries:
                FollowUpEmailSender().send_all()
        FollowUpSched.objects.all().delete()
        return len(queries)

    def test_send_all_reads_consent_once_per_address_not_per_case(self, followup_types):
        """Many cases sharing an address cost no more queries than two."""
        fut_7 = followup_types[0]

        two = self._queries_to_send_one_address(2, fut_7)
        six = self._queries_to_send_one_address(6, fut_7)

        assert six == two

    @patch("fighthealthinsurance.followup_emails.send_fallback_email")
    def test_send_all_picks_longest_duration(self, mock_send_email, followup_types):
        """When 7-day and 30-day are both due for same email, sends the 30-day."""
        email = "patient@gmail.com"
        denial1 = self._create_denial(email)
        denial2 = self._create_denial(email)
        fut_7, fut_30, _ = followup_types

        FollowUpSched.objects.create(
            email=email,
            denial_id=denial1,
            follow_up_type=fut_7,
            follow_up_date=datetime.date.today() - datetime.timedelta(days=1),
            follow_up_sent=False,
        )
        FollowUpSched.objects.create(
            email=email,
            denial_id=denial2,
            follow_up_type=fut_30,
            follow_up_date=datetime.date.today() - datetime.timedelta(days=1),
            follow_up_sent=False,
        )

        sender = FollowUpEmailSender()
        sender.send_all()

        assert mock_send_email.call_count == 1
        call_kwargs = mock_send_email.call_args[1]
        assert call_kwargs["template_name"] == "followup_30day"

    @patch("fighthealthinsurance.followup_emails.send_fallback_email")
    def test_send_all_different_emails_sent_separately(
        self, mock_send_email, followup_types
    ):
        """Different email addresses each get their own email."""
        fut_7, _, _ = followup_types
        denial1 = self._create_denial("alice@gmail.com")
        denial2 = self._create_denial("bob@gmail.com")

        FollowUpSched.objects.create(
            email="alice@gmail.com",
            denial_id=denial1,
            follow_up_type=fut_7,
            follow_up_date=datetime.date.today() - datetime.timedelta(days=1),
            follow_up_sent=False,
        )
        FollowUpSched.objects.create(
            email="bob@gmail.com",
            denial_id=denial2,
            follow_up_type=fut_7,
            follow_up_date=datetime.date.today() - datetime.timedelta(days=1),
            follow_up_sent=False,
        )

        sender = FollowUpEmailSender()
        count = sender.send_all()

        assert count == 2
        assert mock_send_email.call_count == 2

    @patch("fighthealthinsurance.followup_emails.send_fallback_email")
    def test_send_all_does_not_mark_others_on_failure(
        self, mock_send_email, followup_types
    ):
        """If sending fails, the grouped others are NOT marked as sent."""
        mock_send_email.side_effect = Exception("Email sending failed")
        email = "patient@gmail.com"
        denial1 = self._create_denial(email)
        denial2 = self._create_denial(email)
        fut_7, _, _ = followup_types

        sched1 = FollowUpSched.objects.create(
            email=email,
            denial_id=denial1,
            follow_up_type=fut_7,
            follow_up_date=datetime.date.today() - datetime.timedelta(days=1),
            follow_up_sent=False,
        )
        sched2 = FollowUpSched.objects.create(
            email=email,
            denial_id=denial2,
            follow_up_type=fut_7,
            follow_up_date=datetime.date.today() - datetime.timedelta(days=1),
            follow_up_sent=False,
        )

        sender = FollowUpEmailSender()
        count = sender.send_all()

        assert count == 0
        sched1.refresh_from_db()
        sched2.refresh_from_db()
        assert sched1.follow_up_sent is False
        assert sched2.follow_up_sent is False

    @patch("fighthealthinsurance.followup_emails.send_fallback_email")
    def test_send_all_count_limits_unique_emails(self, mock_send_email, followup_types):
        """Count parameter limits the number of unique email groups processed."""
        fut_7, _, _ = followup_types
        for i in range(3):
            email = f"patient{i}@gmail.com"
            denial = self._create_denial(email)
            FollowUpSched.objects.create(
                email=email,
                denial_id=denial,
                follow_up_type=fut_7,
                follow_up_date=datetime.date.today() - datetime.timedelta(days=1),
                follow_up_sent=False,
            )

        sender = FollowUpEmailSender()
        count = sender.send_all(count=1)

        assert count == 1
        assert mock_send_email.call_count == 1

    @patch("fighthealthinsurance.followup_emails.send_fallback_email")
    def test_send_all_skips_stale_best_sends_next(
        self, mock_send_email, followup_types
    ):
        """If best candidate is stale, skip it and send the next non-stale one."""
        email = "patient@gmail.com"
        denial1 = self._create_denial(email)
        denial2 = self._create_denial(email)
        fut_7, fut_30, _ = followup_types

        # Denial 1: 30-day already sent, making its 7-day stale
        FollowUpSched.objects.create(
            email=email,
            denial_id=denial1,
            follow_up_type=fut_30,
            follow_up_date=datetime.date.today() - datetime.timedelta(days=10),
            follow_up_sent=True,
            follow_up_sent_date=timezone.now() - datetime.timedelta(days=10),
        )
        sched1_7 = FollowUpSched.objects.create(
            email=email,
            denial_id=denial1,
            follow_up_type=fut_7,
            follow_up_date=datetime.date.today() - datetime.timedelta(days=1),
            follow_up_sent=False,
        )

        # Denial 2: 7-day is NOT stale (no later type sent)
        sched2_7 = FollowUpSched.objects.create(
            email=email,
            denial_id=denial2,
            follow_up_type=fut_7,
            follow_up_date=datetime.date.today() - datetime.timedelta(days=1),
            follow_up_sent=False,
        )

        sender = FollowUpEmailSender()
        count = sender.send_all()

        # Should send exactly 1 email (for denial2's non-stale follow-up)
        assert count == 1
        assert mock_send_email.call_count == 1

        sched1_7.refresh_from_db()
        sched2_7.refresh_from_db()
        # Both should be marked as sent
        assert sched1_7.follow_up_sent is True
        assert sched2_7.follow_up_sent is True

    def test_group_candidates_picks_longest_duration(self, followup_types):
        """_group_candidates_by_email picks 90-day over 30-day over 7-day."""
        email = "patient@gmail.com"
        denial = self._create_denial(email)
        fut_7, fut_30, fut_90 = followup_types

        s7 = FollowUpSched.objects.create(
            email=email,
            denial_id=denial,
            follow_up_type=fut_7,
            follow_up_date=datetime.date.today() - datetime.timedelta(days=1),
            follow_up_sent=False,
        )
        s30 = FollowUpSched.objects.create(
            email=email,
            denial_id=denial,
            follow_up_type=fut_30,
            follow_up_date=datetime.date.today() - datetime.timedelta(days=1),
            follow_up_sent=False,
        )
        s90 = FollowUpSched.objects.create(
            email=email,
            denial_id=denial,
            follow_up_type=fut_90,
            follow_up_date=datetime.date.today() - datetime.timedelta(days=1),
            follow_up_sent=False,
        )

        sender = FollowUpEmailSender()
        grouped = sender._group_candidates_by_email([s7, s30, s90])

        assert len(grouped) == 1
        best, others = grouped[0]
        assert best == s90
        assert set(o.pk for o in others) == {s7.pk, s30.pk}

    def test_is_stale_returns_true_when_later_type_sent(self, followup_types):
        """_is_stale returns True when a longer-duration follow-up was already sent."""
        email = "patient@gmail.com"
        denial = self._create_denial(email)
        fut_7, fut_30, _ = followup_types

        FollowUpSched.objects.create(
            email=email,
            denial_id=denial,
            follow_up_type=fut_30,
            follow_up_date=datetime.date.today() - datetime.timedelta(days=10),
            follow_up_sent=True,
            follow_up_sent_date=timezone.now() - datetime.timedelta(days=10),
        )
        sched_7 = FollowUpSched.objects.create(
            email=email,
            denial_id=denial,
            follow_up_type=fut_7,
            follow_up_date=datetime.date.today() - datetime.timedelta(days=1),
            follow_up_sent=False,
        )

        sender = FollowUpEmailSender()
        assert sender._is_stale(sched_7) is True

    def test_is_stale_returns_false_when_no_later_type_sent(self, followup_types):
        """_is_stale returns False when no longer-duration follow-up was sent."""
        email = "patient@gmail.com"
        denial = self._create_denial(email)
        fut_7, _, _ = followup_types

        sched_7 = FollowUpSched.objects.create(
            email=email,
            denial_id=denial,
            follow_up_type=fut_7,
            follow_up_date=datetime.date.today() - datetime.timedelta(days=1),
            follow_up_sent=False,
        )

        sender = FollowUpEmailSender()
        assert sender._is_stale(sched_7) is False

    def test_is_stale_returns_false_when_only_shorter_type_sent(self, followup_types):
        """_is_stale returns False when only a shorter-duration follow-up was sent."""
        email = "patient@gmail.com"
        denial = self._create_denial(email)
        fut_7, fut_30, _ = followup_types

        FollowUpSched.objects.create(
            email=email,
            denial_id=denial,
            follow_up_type=fut_7,
            follow_up_date=datetime.date.today() - datetime.timedelta(days=24),
            follow_up_sent=True,
            follow_up_sent_date=timezone.now() - datetime.timedelta(days=24),
        )
        sched_30 = FollowUpSched.objects.create(
            email=email,
            denial_id=denial,
            follow_up_type=fut_30,
            follow_up_date=datetime.date.today() - datetime.timedelta(days=1),
            follow_up_sent=False,
        )

        sender = FollowUpEmailSender()
        assert sender._is_stale(sched_30) is False

    def test_is_stale_returns_false_for_null_type(self, test_followup_sched):
        """_is_stale returns False when follow_up_type is None."""
        sender = FollowUpEmailSender()
        assert sender._is_stale(test_followup_sched) is False

    @patch("fighthealthinsurance.followup_emails.send_fallback_email")
    def test_send_all_all_stale_sends_no_email(self, mock_send_email, followup_types):
        """If every candidate in a group is stale, no email is sent but all are marked."""
        email = "patient@gmail.com"
        denial1 = self._create_denial(email)
        denial2 = self._create_denial(email)
        fut_7, fut_30, _ = followup_types

        # Both denials have 30-day already sent, making their 7-day stale
        for denial in (denial1, denial2):
            FollowUpSched.objects.create(
                email=email,
                denial_id=denial,
                follow_up_type=fut_30,
                follow_up_date=datetime.date.today() - datetime.timedelta(days=10),
                follow_up_sent=True,
                follow_up_sent_date=timezone.now() - datetime.timedelta(days=10),
            )
        sched1_7 = FollowUpSched.objects.create(
            email=email,
            denial_id=denial1,
            follow_up_type=fut_7,
            follow_up_date=datetime.date.today() - datetime.timedelta(days=1),
            follow_up_sent=False,
        )
        sched2_7 = FollowUpSched.objects.create(
            email=email,
            denial_id=denial2,
            follow_up_type=fut_7,
            follow_up_date=datetime.date.today() - datetime.timedelta(days=1),
            follow_up_sent=False,
        )

        sender = FollowUpEmailSender()
        count = sender.send_all()

        # No email should be sent, but both stale candidates should be marked
        assert count == 0
        assert mock_send_email.call_count == 0
        sched1_7.refresh_from_db()
        sched2_7.refresh_from_db()
        assert sched1_7.follow_up_sent is True
        assert sched2_7.follow_up_sent is True

    @patch("fighthealthinsurance.followup_emails.send_fallback_email")
    def test_send_all_mixed_stale_and_valid_with_three_denials(
        self, mock_send_email, followup_types
    ):
        """Three denials: longest-duration is stale, middle is valid, shortest is valid.

        The valid middle candidate should be sent, the stale and the remaining
        valid candidate should be marked as suppressed.
        """
        email = "patient@gmail.com"
        denial1 = self._create_denial(email)
        denial2 = self._create_denial(email)
        denial3 = self._create_denial(email)
        fut_7, fut_30, fut_90 = followup_types

        # Denial 1: 90-day is stale because... wait, can't be stale (nothing longer).
        # Make denial1's 30-day stale by having its 90-day already sent.
        FollowUpSched.objects.create(
            email=email,
            denial_id=denial1,
            follow_up_type=fut_90,
            follow_up_date=datetime.date.today() - datetime.timedelta(days=5),
            follow_up_sent=True,
            follow_up_sent_date=timezone.now() - datetime.timedelta(days=5),
        )
        sched1_30 = FollowUpSched.objects.create(
            email=email,
            denial_id=denial1,
            follow_up_type=fut_30,
            follow_up_date=datetime.date.today() - datetime.timedelta(days=1),
            follow_up_sent=False,
        )

        # Denial 2: valid 30-day
        sched2_30 = FollowUpSched.objects.create(
            email=email,
            denial_id=denial2,
            follow_up_type=fut_30,
            follow_up_date=datetime.date.today() - datetime.timedelta(days=1),
            follow_up_sent=False,
        )

        # Denial 3: valid 7-day
        sched3_7 = FollowUpSched.objects.create(
            email=email,
            denial_id=denial3,
            follow_up_type=fut_7,
            follow_up_date=datetime.date.today() - datetime.timedelta(days=1),
            follow_up_sent=False,
        )

        sender = FollowUpEmailSender()
        count = sender.send_all()

        # Exactly one email should be sent (a valid 30-day)
        assert count == 1
        assert mock_send_email.call_count == 1
        # The sent email should be a 30-day template
        call_kwargs = mock_send_email.call_args[1]
        assert call_kwargs["template_name"] == "followup_30day"

        # All three should be marked as sent
        sched1_30.refresh_from_db()
        sched2_30.refresh_from_db()
        sched3_7.refresh_from_db()
        assert sched1_30.follow_up_sent is True
        assert sched2_30.follow_up_sent is True
        assert sched3_7.follow_up_sent is True

    @patch("fighthealthinsurance.followup_emails.send_fallback_email")
    def test_send_all_preserves_unsent_after_send_failure(
        self, mock_send_email, followup_types
    ):
        """If the valid candidate fails to send, later unsent candidates stay unsent."""
        mock_send_email.side_effect = Exception("SMTP down")
        email = "patient@gmail.com"
        denial1 = self._create_denial(email)
        denial2 = self._create_denial(email)
        _, fut_30, _ = followup_types

        sched1 = FollowUpSched.objects.create(
            email=email,
            denial_id=denial1,
            follow_up_type=fut_30,
            follow_up_date=datetime.date.today() - datetime.timedelta(days=1),
            follow_up_sent=False,
        )
        sched2 = FollowUpSched.objects.create(
            email=email,
            denial_id=denial2,
            follow_up_type=fut_30,
            follow_up_date=datetime.date.today() - datetime.timedelta(days=1),
            follow_up_sent=False,
        )

        sender = FollowUpEmailSender()
        count = sender.send_all()

        assert count == 0
        sched1.refresh_from_db()
        sched2.refresh_from_db()
        # Neither should be marked as sent when the actual send failed
        assert sched1.follow_up_sent is False
        assert sched2.follow_up_sent is False


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
class TestFollowUpEmailGroupingAsync:
    """Test async grouping of follow-up emails."""

    @patch("fighthealthinsurance.followup_emails.send_fallback_email")
    @patch("fighthealthinsurance.followup_emails.asyncio.sleep", return_value=None)
    async def test_asend_all_groups_same_email(
        self, mock_sleep, mock_send_email, followup_types
    ):
        """Async: two denials for the same email → only 1 email sent."""
        email = "patient@gmail.com"
        hashed = Denial.get_hashed_email(email)
        denial1 = await sync_to_async(Denial.objects.create)(
            denial_text="Denial 1",
            hashed_email=hashed,
            raw_email=email,
            health_history="",
        )
        denial2 = await sync_to_async(Denial.objects.create)(
            denial_text="Denial 2",
            hashed_email=hashed,
            raw_email=email,
            health_history="",
        )
        fut_7 = followup_types[0]

        sched1 = await sync_to_async(FollowUpSched.objects.create)(
            email=email,
            denial_id=denial1,
            follow_up_type=fut_7,
            follow_up_date=datetime.date.today() - datetime.timedelta(days=1),
            follow_up_sent=False,
        )
        sched2 = await sync_to_async(FollowUpSched.objects.create)(
            email=email,
            denial_id=denial2,
            follow_up_type=fut_7,
            follow_up_date=datetime.date.today() - datetime.timedelta(days=1),
            follow_up_sent=False,
        )

        sender = FollowUpEmailSender()
        count = await sender.asend_all()

        assert count == 1
        assert mock_send_email.call_count == 1

        await sync_to_async(sched1.refresh_from_db)()
        await sync_to_async(sched2.refresh_from_db)()
        assert sched1.follow_up_sent is True
        assert sched2.follow_up_sent is True

    @patch("fighthealthinsurance.followup_emails.send_fallback_email")
    @patch("fighthealthinsurance.followup_emails.asyncio.sleep", return_value=None)
    async def test_the_polling_actors_path_sends_one_address_one_email(
        self, mock_sleep, mock_send_email, followup_types
    ):
        """The actor lists candidates, then sends from that list. Two cases
        for one address with the same check-in due must give one email, with
        both rows handled in the same pass."""
        email = "rebecca.crumpler@test-fhi.com"
        hashed = Denial.get_hashed_email(email)
        fut_7 = followup_types[0]
        scheds = []
        for text in ("Denial 1", "Denial 2"):
            denial = await sync_to_async(Denial.objects.create)(
                denial_text=text,
                hashed_email=hashed,
                raw_email=email,
                health_history="",
            )
            scheds.append(
                await sync_to_async(FollowUpSched.objects.create)(
                    email=email,
                    denial_id=denial,
                    follow_up_type=fut_7,
                    follow_up_date=datetime.date.today() - datetime.timedelta(days=1),
                )
            )

        sender = FollowUpEmailSender()
        candidates = await sender.afind_candidates()
        await sender.asend_all(count=10, candidates=candidates)

        assert mock_send_email.call_count == 1
        for sched in scheds:
            await sync_to_async(sched.refresh_from_db)()
        assert [s.follow_up_sent for s in scheds] == [True, True]

    @patch("fighthealthinsurance.followup_emails.send_fallback_email")
    @patch("fighthealthinsurance.followup_emails.asyncio.sleep", return_value=None)
    async def test_asend_all_skips_stale_and_sends_valid(
        self, mock_sleep, mock_send_email, followup_types
    ):
        """Async: stale best candidate is skipped, next valid one is sent."""
        email = "patient@gmail.com"
        hashed = Denial.get_hashed_email(email)
        denial1 = await sync_to_async(Denial.objects.create)(
            denial_text="Denial 1",
            hashed_email=hashed,
            raw_email=email,
            health_history="",
        )
        denial2 = await sync_to_async(Denial.objects.create)(
            denial_text="Denial 2",
            hashed_email=hashed,
            raw_email=email,
            health_history="",
        )
        fut_7, fut_30, _ = followup_types

        # Denial 1: 30-day already sent → its 7-day is stale
        await sync_to_async(FollowUpSched.objects.create)(
            email=email,
            denial_id=denial1,
            follow_up_type=fut_30,
            follow_up_date=datetime.date.today() - datetime.timedelta(days=10),
            follow_up_sent=True,
            follow_up_sent_date=timezone.now() - datetime.timedelta(days=10),
        )
        sched1_7 = await sync_to_async(FollowUpSched.objects.create)(
            email=email,
            denial_id=denial1,
            follow_up_type=fut_7,
            follow_up_date=datetime.date.today() - datetime.timedelta(days=1),
            follow_up_sent=False,
        )

        # Denial 2: valid 7-day
        sched2_7 = await sync_to_async(FollowUpSched.objects.create)(
            email=email,
            denial_id=denial2,
            follow_up_type=fut_7,
            follow_up_date=datetime.date.today() - datetime.timedelta(days=1),
            follow_up_sent=False,
        )

        sender = FollowUpEmailSender()
        count = await sender.asend_all()

        assert count == 1
        assert mock_send_email.call_count == 1

        await sync_to_async(sched1_7.refresh_from_db)()
        await sync_to_async(sched2_7.refresh_from_db)()
        assert sched1_7.follow_up_sent is True
        assert sched2_7.follow_up_sent is True


@pytest.fixture
def valid_email_denial(db):
    """Create a test denial with a valid (non-blocked) email."""
    email = "patient@gmail.com"
    hashed_email = Denial.get_hashed_email(email)
    denial = Denial.objects.create(
        denial_text="Test denial text",
        hashed_email=hashed_email,
        raw_email=email,
        health_history="",
    )
    return denial


@pytest.fixture
def valid_email_followup_sched(valid_email_denial):
    """Create a test follow-up schedule with a valid email."""
    followup = FollowUpSched.objects.create(
        email=valid_email_denial.raw_email,
        denial_id=valid_email_denial,
        follow_up_date=datetime.date.today() - datetime.timedelta(days=1),
        follow_up_sent=False,
    )
    return followup


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
class TestFollowUpEmailSenderAsync:
    """Test the async methods of FollowUpEmailSender."""

    async def test_afind_candidates_returns_same_as_sync(
        self, valid_email_followup_sched
    ):
        sender = FollowUpEmailSender()
        async_candidates = await sender.afind_candidates()
        assert len(async_candidates) == 1
        assert async_candidates[0] == valid_email_followup_sched

    @patch("fighthealthinsurance.followup_emails.send_fallback_email")
    async def test_adosend_sends_email(
        self, mock_send_email, valid_email_followup_sched
    ):
        sender = FollowUpEmailSender()
        result = await sender.adosend(follow_up_sched=valid_email_followup_sched)
        assert result is True
        mock_send_email.assert_called_once()
        await sync_to_async(valid_email_followup_sched.refresh_from_db)()
        assert valid_email_followup_sched.follow_up_sent is True

    @patch("fighthealthinsurance.followup_emails.send_fallback_email")
    @patch("fighthealthinsurance.followup_emails.asyncio.sleep", return_value=None)
    async def test_asend_all_sends_and_returns_count(self, mock_sleep, mock_send_email):
        # Create multiple follow-ups with valid emails
        for i in range(3):
            email = f"patient{i}@gmail.com"
            await sync_to_async(FollowUpSched.objects.create)(
                email=email,
                denial_id=await sync_to_async(_denial_for)(email),
                follow_up_date=datetime.date.today() - datetime.timedelta(days=1),
                follow_up_sent=False,
            )

        sender = FollowUpEmailSender()
        count = await sender.asend_all()
        assert count == 3
        assert mock_send_email.call_count == 3

    @patch("fighthealthinsurance.followup_emails.send_fallback_email")
    @patch("fighthealthinsurance.followup_emails.asyncio.sleep", return_value=None)
    async def test_asend_all_respects_count_limit(self, mock_sleep, mock_send_email):
        for i in range(5):
            email = f"patient{i}@gmail.com"
            await sync_to_async(FollowUpSched.objects.create)(
                email=email,
                denial_id=await sync_to_async(_denial_for)(email),
                follow_up_date=datetime.date.today() - datetime.timedelta(days=1),
                follow_up_sent=False,
            )

        sender = FollowUpEmailSender()
        count = await sender.asend_all(count=2)
        assert count == 2
        assert mock_send_email.call_count == 2

    @patch("fighthealthinsurance.followup_emails.send_fallback_email")
    @patch("fighthealthinsurance.followup_emails.asyncio.sleep", return_value=None)
    async def test_asend_all_adds_delay_between_sends(
        self, mock_sleep, mock_send_email, valid_email_followup_sched
    ):
        sender = FollowUpEmailSender()
        await sender.asend_all()
        # sleep should have been called at least once for the delay between sends
        assert mock_sleep.called


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
class TestThankyouEmailSenderAsync:
    """Test the async methods of ThankyouEmailSender."""

    @patch("fighthealthinsurance.followup_emails.send_fallback_email")
    @patch("fighthealthinsurance.followup_emails.asyncio.sleep", return_value=None)
    async def test_asend_all_sends_thankyou_emails(self, mock_sleep, mock_send_email):
        from fighthealthinsurance.models import InterestedProfessional

        await sync_to_async(InterestedProfessional.objects.create)(
            name="Dr. Test",
            email="doctor@hospital.org",
            thankyou_email_sent=False,
        )
        sender = ThankyouEmailSender()
        count = await sender.asend_all()
        assert count == 1
        mock_send_email.assert_called_once()


@pytest.mark.django_db
class TestThankyouEmailSenderAndDataRemoval:
    """A data removal can land while a thank-you email is going out."""

    def test_signup_removed_during_the_send_stays_removed(self):
        from fighthealthinsurance.helpers import RemoveDataHelper
        from fighthealthinsurance.models import InterestedProfessional

        pro = InterestedProfessional.objects.create(
            name="Rebecca Lee Crumpler", email="crumpler@clinic.example"
        )

        def removed_mid_send(**kwargs):
            RemoveDataHelper.remove_data_for_email("crumpler@clinic.example")

        with patch(
            "fighthealthinsurance.followup_emails.send_fallback_email",
            side_effect=removed_mid_send,
        ):
            ThankyouEmailSender().dosend(interested_pro=pro)
        assert not InterestedProfessional.objects.filter(
            email="crumpler@clinic.example"
        ).exists()
