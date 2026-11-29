"""The daily staff summary of shared plan documents (plan_documents_summary).

It counts, for yesterday and the 7 days up to yesterday, the files received,
read as a document, received but not readable, read but naming no company,
and the opted-in copies left out; it goes once a day to the staff list; a
quiet week sends one line on Mondays only; and it holds counts only.
"""

import datetime
import uuid
from unittest import mock

from django.core import mail
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory, TestCase, override_settings
from django.utils import timezone

from fighthealthinsurance import plan_documents_summary as summary
from fighthealthinsurance import shared_plan_documents
from fighthealthinsurance.models import (
    PlanSponsor,
    PolicyDocument,
    SharedPlanDocumentsDay,
)

PLAN_TEXT = "Summary Plan Description, Crumpler Cooperative Gold PPO. " * 10
STAFF = [
    "staff-one@fighthealthinsurance.example",
    "staff-two@fighthealthinsurance.example",
]
# A Wednesday, so a quiet week sends nothing unless a test says Monday.
WEDNESDAY = datetime.date(2026, 11, 11)
MONDAY = datetime.date(2026, 11, 9)


def _at(day: datetime.date) -> datetime.datetime:
    return datetime.datetime.combine(day, datetime.time(15), datetime.timezone.utc)


def received(
    day: datetime.date,
    status: str = PolicyDocument.PROCESSING_READY,
    text: str = PLAN_TEXT,
    company: str = "",
    **facts,
) -> PolicyDocument:
    """One shared file received on ``day``, read to ``status``."""
    if company:
        facts["plan_sponsor"] = PlanSponsor.objects.get_or_create(
            normalized_name=company.lower(), defaults={"name": company}
        )[0]
    doc = PolicyDocument.objects.create(
        source=facts.pop("source", PolicyDocument.SOURCE_SHARED),
        share_batch=uuid.uuid4(),
        fingerprint=uuid.uuid4().hex,
        processing_status=status,
        cleaned_text=text,
        **facts,
    )
    # created_at is set on save; move it to the day the test means.
    PolicyDocument.objects.filter(pk=doc.pk).update(created_at=_at(day))
    return doc


def dropped(day: datetime.date, reason: str, count: int) -> None:
    SharedPlanDocumentsDay.objects.create(day=day, name=reason, count=count)


class TheCountsTest(TestCase):
    def test_each_kind_of_file_is_counted(self):
        yesterday = WEDNESDAY - datetime.timedelta(days=1)
        received(yesterday, company="Crumpler Cooperative")
        received(yesterday)  # read, naming no company
        received(yesterday, PolicyDocument.PROCESSING_UNREADABLE, text="")
        received(yesterday, PolicyDocument.PROCESSING_RECEIVED, text="")
        dropped(yesterday, SharedPlanDocumentsDay.DROPPED_REFUSED, 2)
        counts = summary.summary_counts(WEDNESDAY)["day"]
        self.assertEqual(
            counts,
            {
                **{key: 0 for key, _ in summary.FIELDS},
                "received": 4,
                "waiting": 1,
                "read": 2,
                "read_through_work": 2,
                "unreadable": 1,
                "unreadable_no_reason": 1,
                "no_company": 1,
                "dropped": 2,
            },
        )

    def test_a_company_only_the_person_typed_is_its_own_count(self):
        yesterday = WEDNESDAY - datetime.timedelta(days=1)
        doc = received(yesterday, company="Crumpler Cooperative")
        PolicyDocument.objects.filter(pk=doc.pk).update(plan_sponsor_source="person")
        counts = summary.summary_counts(WEDNESDAY)["day"]
        self.assertEqual((counts["no_company"], counts["company_typed"]), (0, 1))

    def test_yesterday_and_the_week_are_their_own_windows(self):
        received(WEDNESDAY - datetime.timedelta(days=1))
        received(WEDNESDAY - datetime.timedelta(days=5))
        received(WEDNESDAY - datetime.timedelta(days=7))
        received(WEDNESDAY - datetime.timedelta(days=8))  # before the week
        received(WEDNESDAY)  # today: tomorrow's summary
        dropped(
            WEDNESDAY - datetime.timedelta(days=3),
            SharedPlanDocumentsDay.DROPPED_OVER_BUDGET,
            4,
        )
        dropped(
            WEDNESDAY - datetime.timedelta(days=9),
            SharedPlanDocumentsDay.DROPPED_NOT_SAVED,
            9,
        )
        counts = summary.summary_counts(WEDNESDAY)
        self.assertEqual(counts["day"]["received"], 1)
        self.assertEqual(counts["week"]["received"], 3)
        self.assertEqual(counts["day"]["dropped"], 0)
        self.assertEqual(counts["week"]["dropped"], 4)

    def test_removed_files_and_spam_are_left_out(self):
        yesterday = WEDNESDAY - datetime.timedelta(days=1)
        received(yesterday, PolicyDocument.PROCESSING_REMOVED, text="")
        received(yesterday, PolicyDocument.PROCESSING_SPAM)
        self.assertEqual(summary.summary_counts(WEDNESDAY)["week"]["received"], 0)

    def test_links_and_other_uploads_are_not_files_shared(self):
        yesterday = WEDNESDAY - datetime.timedelta(days=1)
        received(yesterday, source=PolicyDocument.SOURCE_EXPLAIN_POLICY)
        self.assertEqual(summary.summary_counts(WEDNESDAY)["week"]["received"], 0)


def _request():
    request = RequestFactory().post("/")
    request.session = {}
    return request


class DroppedCopiesAreCountedTest(TestCase):
    """share_opt_in_copies leaves a copy out as before, and now counts it."""

    def setUp(self):
        self.files = [
            SimpleUploadedFile("a.pdf", b"%PDF-1.4 a", content_type="application/pdf"),
            SimpleUploadedFile("b.pdf", b"%PDF-1.4 b", content_type="application/pdf"),
        ]

    def share(self):
        return shared_plan_documents.share_opt_in_copies(
            _request(),
            self.files,
            source=PolicyDocument.SOURCE_SHARED_APPEAL,
            details={},
            hashed_email=None,
        )

    def counted(self, reason):
        return (
            SharedPlanDocumentsDay.objects.filter(
                day=timezone.now().date(), name=reason
            )
            .values_list("count", flat=True)
            .first()
            or 0
        )

    def test_refused_files(self):
        with mock.patch(
            "fighthealthinsurance.chat_forms.validate_shared_document",
            side_effect=ValidationError("not a plan document"),
        ), mock.patch.object(
            shared_plan_documents, "daily_limit_problem", return_value=None
        ):
            self.assertEqual(self.share(), [])
        self.assertEqual(self.counted(SharedPlanDocumentsDay.DROPPED_REFUSED), 2)

    def test_over_budget(self):
        with mock.patch.object(
            shared_plan_documents, "daily_limit_problem", return_value="full"
        ):
            self.assertEqual(self.share(), [])
        self.assertEqual(self.counted(SharedPlanDocumentsDay.DROPPED_OVER_BUDGET), 2)

    def test_over_budget_leaves_out_copies_already_shared(self):
        already = {shared_plan_documents.fingerprint(self.files[0])}
        with mock.patch.object(
            shared_plan_documents, "daily_limit_problem", return_value="full"
        ):
            shared_plan_documents.share_opt_in_copies(
                _request(),
                self.files,
                source=PolicyDocument.SOURCE_SHARED_APPEAL,
                details={},
                hashed_email=None,
                already_shared=already,
            )
        self.assertEqual(self.counted(SharedPlanDocumentsDay.DROPPED_OVER_BUDGET), 1)

    def test_not_saved(self):
        with mock.patch(
            "fighthealthinsurance.chat_forms.validate_shared_document"
        ), mock.patch.object(
            shared_plan_documents, "daily_limit_problem", return_value=None
        ), mock.patch.object(
            shared_plan_documents, "save_shared_documents", side_effect=RuntimeError
        ):
            self.assertEqual(self.share(), [])
        self.assertEqual(self.counted(SharedPlanDocumentsDay.DROPPED_NOT_SAVED), 2)

    def test_a_count_that_fails_never_breaks_the_page(self):
        with mock.patch.object(
            shared_plan_documents, "daily_limit_problem", return_value="full"
        ), mock.patch.object(
            SharedPlanDocumentsDay.objects, "get_or_create", side_effect=RuntimeError
        ):
            self.assertEqual(self.share(), [])

    def test_the_counts_outlive_the_daily_prune(self):
        yesterday = timezone.now().date() - datetime.timedelta(days=1)
        names = (
            *SharedPlanDocumentsDay.DROPPED,
            SharedPlanDocumentsDay.STAFF_SUMMARY,
            SharedPlanDocumentsDay.STAFF_SUMMARY_TRIES,
        )
        for name in names:
            dropped(yesterday, name, 1)
        shared_plan_documents._drop_past_address_rows(timezone.now().date())
        self.assertEqual(
            SharedPlanDocumentsDay.objects.filter(day=yesterday).count(), len(names)
        )


@override_settings(PROFESSIONAL_SIGNUP_NOTIFICATION_EMAILS=STAFF)
class TheEmailTest(TestCase):
    def test_it_goes_to_the_staff_list_once_a_day(self):
        received(WEDNESDAY - datetime.timedelta(days=1))
        self.assertTrue(summary.send_summary_if_due(WEDNESDAY))
        self.assertFalse(summary.send_summary_if_due(WEDNESDAY))
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, STAFF)
        self.assertEqual(mail.outbox[0].subject, summary.SUBJECT)

    def test_a_quiet_week_sends_nothing_midweek(self):
        self.assertFalse(summary.send_summary_if_due(WEDNESDAY))
        self.assertEqual(mail.outbox, [])

    def test_a_quiet_week_sends_one_line_on_monday(self):
        self.assertTrue(summary.send_summary_if_due(MONDAY))
        (message,) = mail.outbox
        self.assertEqual(message.subject, summary.QUIET_SUBJECT)
        self.assertEqual(len(message.body.splitlines()), 1)

    def test_the_email_holds_counts_only(self):
        yesterday = WEDNESDAY - datetime.timedelta(days=1)
        received(
            yesterday,
            company="Crumpler Cooperative",
            filename="crumpler-cooperative-sbc-2027.pdf",
            employer_name="Crumpler Cooperative",
            insurer_name="Mahoney Mutual",
            hashed_email="f" * 64,
        )
        received(
            yesterday,
            PolicyDocument.PROCESSING_UNREADABLE,
            text="",
            filename="scan-from-rebecca.pdf",
        )
        summary.send_summary_if_due(WEDNESDAY)
        (message,) = mail.outbox
        everything = message.subject + "\n" + message.body
        for secret in (
            "crumpler",
            "mahoney",
            "rebecca",
            ".pdf",
            "summary plan description",
            "f" * 64,
            "@",
        ):
            self.assertNotIn(secret, everything.lower())
        # Each line past the heading is a label and two numbers.
        rows = [line for line in message.body.splitlines() if line[:1].isalpha()]
        for _, label in summary.FIELDS:
            (row,) = [line for line in rows if line.startswith(label)]
            self.assertTrue(all(part.isdigit() for part in row[len(label) :].split()))

    @override_settings(PROFESSIONAL_SIGNUP_NOTIFICATION_EMAILS=[])
    def test_with_no_staff_list_nothing_goes_and_it_says_so(self):
        received(WEDNESDAY - datetime.timedelta(days=1))
        with mock.patch.object(summary.logger, "error") as logged:
            self.assertFalse(summary.send_summary_if_due(WEDNESDAY))
        logged.assert_called_once()
        self.assertEqual(mail.outbox, [])

    def test_a_mail_failure_is_logged_and_not_raised(self):
        received(WEDNESDAY - datetime.timedelta(days=1))
        with mock.patch(
            "django.core.mail.EmailMultiAlternatives.send", side_effect=OSError
        ), mock.patch.object(summary.logger, "error") as logged:
            self.assertFalse(summary.send_summary_if_due(WEDNESDAY))
        logged.assert_called_once()

    def test_a_failed_send_lets_a_later_sweep_try_again(self):
        received(WEDNESDAY - datetime.timedelta(days=1))
        with mock.patch(
            "django.core.mail.EmailMultiAlternatives.send", side_effect=OSError
        ), mock.patch.object(summary.logger, "error"):
            self.assertFalse(summary.send_summary_if_due(WEDNESDAY))
        self.assertTrue(summary.send_summary_if_due(WEDNESDAY))
        self.assertEqual(len(mail.outbox), 1)
        self.assertFalse(summary.send_summary_if_due(WEDNESDAY))

    def test_a_count_that_raises_lets_a_later_sweep_try_again(self):
        received(WEDNESDAY - datetime.timedelta(days=1))
        with mock.patch.object(
            summary, "summary_counts", side_effect=RuntimeError
        ), mock.patch.object(summary.logger, "error") as logged:
            self.assertFalse(summary.send_summary_if_due(WEDNESDAY))
        logged.assert_called_once()
        self.assertTrue(summary.send_summary_if_due(WEDNESDAY))

    def test_a_broken_mail_setup_tries_a_few_times_a_day_then_stops(self):
        received(WEDNESDAY - datetime.timedelta(days=1))
        with mock.patch(
            "django.core.mail.EmailMultiAlternatives.send", side_effect=OSError
        ) as send, mock.patch.object(summary.logger, "error"):
            for _ in range(summary.MAX_TRIES_PER_DAY + 3):
                summary.send_summary_if_due(WEDNESDAY)
        self.assertEqual(send.call_count, summary.MAX_TRIES_PER_DAY)

    def test_a_sweep_that_loses_the_claim_uses_none_of_the_days_tries(self):
        received(WEDNESDAY - datetime.timedelta(days=1))
        # Another sweep took the claim after this one first looked.
        summary.reserve(SharedPlanDocumentsDay.STAFF_SUMMARY, 1, 1)
        with mock.patch.object(summary, "_taken", return_value=False):
            self.assertFalse(summary.send_summary_if_due(WEDNESDAY))
        self.assertFalse(
            SharedPlanDocumentsDay.objects.filter(
                name=SharedPlanDocumentsDay.STAFF_SUMMARY_TRIES, count__gt=0
            ).exists()
        )


class AStuckReadingShowsTest(TestCase):
    def test_files_still_waiting_are_their_own_row(self):
        received(
            WEDNESDAY - datetime.timedelta(days=2),
            PolicyDocument.PROCESSING_RECEIVED,
            text="",
        )
        counts = summary.summary_counts(WEDNESDAY)
        self.assertEqual((counts["day"]["waiting"], counts["week"]["waiting"]), (0, 1))
        body = summary.summary_text(WEDNESDAY, counts)
        self.assertIn(
            "Waiting for a first reading (should be 0: reading is stuck)", body
        )


class ReadingOutcomesShowTest(TestCase):
    """The plan check's outcomes, why a file was not readable, and files
    waiting to be read again each have their own row."""

    def test_personal_papers_and_not_a_plan_are_their_own_rows(self):
        yesterday = WEDNESDAY - datetime.timedelta(days=1)
        received(yesterday, PolicyDocument.PROCESSING_PERSONAL, text="")
        received(yesterday, PolicyDocument.PROCESSING_NOT_A_PLAN)
        counts = summary.summary_counts(WEDNESDAY)["day"]
        self.assertEqual(
            (counts["received"], counts["personal"], counts["not_a_plan"]),
            (2, 1, 1),
        )
        self.assertEqual((counts["read"], counts["unreadable"]), (0, 0))

    def test_each_reason_a_file_was_not_readable_is_counted(self):
        yesterday = WEDNESDAY - datetime.timedelta(days=1)
        for reason in (
            PolicyDocument.UNREADABLE_GARBLED,
            PolicyDocument.UNREADABLE_GARBLED,
            PolicyDocument.UNREADABLE_CANNOT_OPEN,
            "",
        ):
            received(
                yesterday,
                PolicyDocument.PROCESSING_UNREADABLE,
                text="",
                unreadable_reason=reason,
            )
        counts = summary.summary_counts(WEDNESDAY)["day"]
        self.assertEqual(counts["unreadable"], 4)
        self.assertEqual(counts["unreadable_garbled_text"], 2)
        self.assertEqual(counts["unreadable_cannot_open"], 1)
        self.assertEqual(counts["unreadable_no_reason"], 1)
        self.assertEqual(counts["unreadable_ocr_unavailable"], 0)

    def test_a_file_waiting_to_be_read_again_is_not_a_stuck_reading(self):
        received(
            WEDNESDAY - datetime.timedelta(days=1),
            PolicyDocument.PROCESSING_RECEIVED,
            text="",
            read_attempts=2,
            unreadable_reason=PolicyDocument.UNREADABLE_DID_NOT_FINISH,
        )
        counts = summary.summary_counts(WEDNESDAY)["day"]
        self.assertEqual((counts["waiting"], counts["waiting_again"]), (0, 1))
        # Still waiting, so not counted as not readable, whatever its reason.
        self.assertEqual(counts["unreadable"], 0)


class StorageCountsShowTest(TestCase):
    def test_files_refused_for_want_of_storage_are_summed_over_the_days(self):
        for days_ago, name, count in (
            (1, SharedPlanDocumentsDay.NO_BUCKET_SHARE_PAGE, 2),
            (3, SharedPlanDocumentsDay.NO_BUCKET_SHARE_PAGE, 1),
            (1, SharedPlanDocumentsDay.NO_BUCKET_OPT_IN, 4),
        ):
            dropped(WEDNESDAY - datetime.timedelta(days=days_ago), name, count)
        counts = summary.summary_counts(WEDNESDAY)
        self.assertEqual(
            (
                counts["day"]["no_bucket_share_page"],
                counts["week"]["no_bucket_share_page"],
            ),
            (2, 3),
        )
        self.assertEqual(counts["week"]["no_bucket_opt_in"], 4)

    def test_the_last_file_check_is_shown_as_it_stood(self):
        older = WEDNESDAY - datetime.timedelta(days=2)
        latest = WEDNESDAY - datetime.timedelta(days=1)
        dropped(older, SharedPlanDocumentsDay.FILE_CHECK_MISSING, 9)
        dropped(latest, SharedPlanDocumentsDay.FILE_CHECK_WHOLE, 40)
        dropped(latest, SharedPlanDocumentsDay.FILE_CHECK_MISSING, 1)
        check = summary.summary_counts(WEDNESDAY)["now"]["file_check"]
        self.assertEqual(check["day"], latest)
        self.assertEqual(check["counts"][SharedPlanDocumentsDay.FILE_CHECK_WHOLE], 40)
        self.assertEqual(check["counts"][SharedPlanDocumentsDay.FILE_CHECK_MISSING], 1)
        self.assertEqual(
            check["counts"][SharedPlanDocumentsDay.FILE_CHECK_CUT_SHORT], 0
        )
        body = summary.summary_text(WEDNESDAY, summary.summary_counts(WEDNESDAY))
        self.assertIn(f"Nightly file check of {latest}:", body)

    def test_with_no_file_check_on_record_it_says_so(self):
        counts = summary.summary_counts(WEDNESDAY)
        self.assertIsNone(counts["now"]["file_check"])
        self.assertIn(
            "Nightly file check: none on record",
            summary.summary_text(WEDNESDAY, counts),
        )

    def test_copies_waiting_are_shown(self):
        with mock.patch(
            "fighthealthinsurance.shared_copy_retries.copies_waiting", return_value=3
        ):
            counts = summary.summary_counts(WEDNESDAY)
        self.assertEqual(counts["now"]["copies_waiting"], 3)
        self.assertIn(
            "Copies waiting to be made again now: 3",
            summary.summary_text(WEDNESDAY, counts),
        )


@override_settings(PROFESSIONAL_SIGNUP_NOTIFICATION_EMAILS=STAFF)
class AQuietWeekWithStorageTroubleStillSendsTest(TestCase):
    def test_a_missing_file_alone_waits_for_monday(self):
        tuesday = MONDAY + datetime.timedelta(days=1)
        dropped(MONDAY, SharedPlanDocumentsDay.FILE_CHECK_MISSING, 1)
        self.assertFalse(summary.send_summary_if_due(tuesday))
        self.assertEqual(mail.outbox, [])

    def test_a_missing_file_makes_a_quiet_monday_the_whole_summary(self):
        dropped(
            MONDAY - datetime.timedelta(days=1),
            SharedPlanDocumentsDay.FILE_CHECK_MISSING,
            1,
        )
        self.assertTrue(summary.send_summary_if_due(MONDAY))
        (message,) = mail.outbox
        self.assertEqual(message.subject, summary.SUBJECT)
        self.assertIn("Nightly file check of", message.body)

    def test_a_whole_check_leaves_the_week_quiet(self):
        dropped(
            WEDNESDAY - datetime.timedelta(days=1),
            SharedPlanDocumentsDay.FILE_CHECK_WHOLE,
            12,
        )
        self.assertFalse(summary.send_summary_if_due(WEDNESDAY))

    def test_a_file_refused_for_want_of_storage_sends_the_summary(self):
        dropped(
            WEDNESDAY - datetime.timedelta(days=2),
            SharedPlanDocumentsDay.NO_BUCKET_OPT_IN,
            1,
        )
        self.assertTrue(summary.send_summary_if_due(WEDNESDAY))

    def test_an_appeal_plan_file_storage_lacked_sends_the_summary(self):
        for name in (
            SharedPlanDocumentsDay.NO_BUCKET_APPEAL_PLAN,
            SharedPlanDocumentsDay.BUCKET_UNKNOWN_APPEAL_PLAN,
        ):
            with self.subTest(name=name):
                SharedPlanDocumentsDay.objects.all().delete()
                mail.outbox.clear()
                dropped(WEDNESDAY - datetime.timedelta(days=2), name, 1)
                self.assertTrue(summary.send_summary_if_due(WEDNESDAY))
                (message,) = mail.outbox
                self.assertIn("Appeal plan files kept", message.body)

    def test_a_missing_appeal_plan_file_makes_a_quiet_monday_the_whole_summary(self):
        day = MONDAY - datetime.timedelta(days=1)
        dropped(day, SharedPlanDocumentsDay.FILE_CHECK_WHOLE, 3)
        dropped(day, SharedPlanDocumentsDay.FILE_CHECK_APPEAL_WHOLE, 18)
        dropped(day, SharedPlanDocumentsDay.FILE_CHECK_APPEAL_MISSING, 1)
        self.assertTrue(summary.send_summary_if_due(MONDAY))
        (message,) = mail.outbox
        self.assertEqual(message.subject, summary.SUBJECT)
        block = message.body.split("Appeal plan files, appeals of the last 30 days:")[1]
        self.assertEqual(block.splitlines()[1].split(), ["Whole", "18"])
        self.assertEqual(block.splitlines()[3].split(), ["Missing", "1"])

    def test_copies_waiting_send_the_summary(self):
        with mock.patch(
            "fighthealthinsurance.shared_copy_retries.copies_waiting", return_value=1
        ):
            self.assertTrue(summary.send_summary_if_due(WEDNESDAY))


class TheDashboardReadingTableTest(TestCase):
    def test_new_outcomes_and_files_read_again_have_rows(self):
        day = WEDNESDAY - datetime.timedelta(days=1)
        received(day, PolicyDocument.PROCESSING_PERSONAL, text="")
        received(day, PolicyDocument.PROCESSING_NOT_A_PLAN)
        received(day, PolicyDocument.PROCESSING_RECEIVED, text="")
        received(day, PolicyDocument.PROCESSING_RECEIVED, text="", read_attempts=1)
        counts = shared_plan_documents.dashboard_counts(WEDNESDAY)
        reading = [(row["status"], row["files"]) for row in counts["reading"]]
        self.assertEqual(reading[0], (PolicyDocument.PROCESSING_RECEIVED, 2))
        # Right under "received": the part of it waiting to be read again.
        self.assertEqual(reading[1], (shared_plan_documents.READ_AGAIN, 1))
        found = dict(reading)
        self.assertEqual(found[PolicyDocument.PROCESSING_PERSONAL], 1)
        self.assertEqual(found[PolicyDocument.PROCESSING_NOT_A_PLAN], 1)
