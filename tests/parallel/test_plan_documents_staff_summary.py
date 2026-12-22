"""The staff summary of shared plan documents (plan_documents_summary).

One look a UTC day. Monday's sends the week's summary: the verdict first,
what needs a look marked at the top, every other count that is not zero
under its heading, as HTML with a plain text part. Any other day's sends a
short email only when a count that should be zero is new or has grown since
the last look, so a number staff were told is not sent again. Counts only.
"""

import datetime
import uuid
from unittest import mock

from django.core import mail
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory, TestCase, override_settings
from django.utils import timezone
from django.utils.html import escape

from fighthealthinsurance import plan_documents_summary as summary
from fighthealthinsurance import shared_plan_documents
from fighthealthinsurance.models import (
    PlanSponsor,
    PolicyDocument,
    SharedPlanDocumentsDay,
)

Day = SharedPlanDocumentsDay
PLAN_TEXT = "Summary Plan Description, Crumpler Cooperative Gold PPO. " * 10
STAFF = [
    "staff-one@fighthealthinsurance.example",
    "staff-two@fighthealthinsurance.example",
]
MONDAY = datetime.date(2026, 11, 9)
SUNDAY = MONDAY - datetime.timedelta(days=1)
TUESDAY = MONDAY + datetime.timedelta(days=1)
WEDNESDAY = MONDAY + datetime.timedelta(days=2)
THURSDAY = MONDAY + datetime.timedelta(days=3)
# The week's summary counts the 7 days up to the Sunday before its Monday.
NEXT_MONDAY = MONDAY + datetime.timedelta(days=7)
COPIES_WAITING = "fighthealthinsurance.shared_copy_retries.copies_waiting"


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


def stuck(day: datetime.date) -> PolicyDocument:
    """A file received on ``day`` whose first reading has not happened."""
    return received(day, PolicyDocument.PROCESSING_RECEIVED, text="")


def counted(day: datetime.date, name: str, count: int) -> None:
    Day.objects.update_or_create(day=day, name=name, defaults={"count": count})


def looked(day: datetime.date, **found: int) -> None:
    """``day``'s look finished, having found nothing standing but for
    ``found`` (a standing count's key and its level)."""
    counted(day, Day.STAFF_SUMMARY, 1)
    counted(day, Day.STAFF_SUMMARY_DONE, 1)
    for key, level in found.items():
        counted(day, summary._told_name(key), level)


def checked(day: datetime.date, **found: int) -> None:
    """The nightly file check ran on ``day``: every file whole, but for
    ``found`` (a file check count's name and how many)."""
    counted(day, Day.FILE_CHECK_WHOLE, 40)
    for name, count in found.items():
        counted(day, name, count)


def look(today: datetime.date):
    """Take ``today``'s look; the email it sent, or None."""
    mail.outbox.clear()
    sent = summary.send_summary_if_due(today)
    assert sent == bool(mail.outbox)
    return mail.outbox[0] if sent else None


def html_of(message) -> str:
    ((html, kind),) = message.alternatives
    assert kind == "text/html"
    return str(html)


def section(body: str, heading: str) -> list[str]:
    """The rows of the plain text part under ``heading``."""
    lines = body.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith(heading))
    rows = []
    for line in lines[start + 1 :]:
        if not line.strip():
            break
        rows.append(line)
    return rows


class TheCountsTest(TestCase):
    def test_each_kind_of_file_is_counted(self):
        yesterday = NEXT_MONDAY - datetime.timedelta(days=1)
        received(yesterday, company="Crumpler Cooperative")
        received(yesterday)  # read, naming no company
        received(yesterday, PolicyDocument.PROCESSING_UNREADABLE, text="")
        stuck(yesterday)
        counted(yesterday, Day.DROPPED_REFUSED, 2)
        counts = summary.summary_counts(NEXT_MONDAY)["week"]
        self.assertEqual(
            counts,
            {
                **{key: 0 for key, _ in summary.FIELDS},
                "received": 4,
                "read": 2,
                "read_through_work": 2,
                "unreadable": 1,
                "unreadable_no_reason": 1,
                "no_company": 1,
                "dropped_refused": 2,
            },
        )

    def test_a_company_only_the_person_typed_is_its_own_count(self):
        yesterday = NEXT_MONDAY - datetime.timedelta(days=1)
        doc = received(yesterday, company="Crumpler Cooperative")
        PolicyDocument.objects.filter(pk=doc.pk).update(plan_sponsor_source="person")
        counts = summary.summary_counts(NEXT_MONDAY)["week"]
        self.assertEqual((counts["no_company"], counts["company_typed"]), (0, 1))

    def test_the_week_is_the_7_days_up_to_yesterday(self):
        received(NEXT_MONDAY - datetime.timedelta(days=1))
        received(NEXT_MONDAY - datetime.timedelta(days=5))
        received(NEXT_MONDAY - datetime.timedelta(days=7))
        received(NEXT_MONDAY - datetime.timedelta(days=8))  # before the week
        received(NEXT_MONDAY)  # today: next week's
        counted(NEXT_MONDAY - datetime.timedelta(days=3), Day.DROPPED_OVER_BUDGET, 4)
        counted(NEXT_MONDAY - datetime.timedelta(days=9), Day.DROPPED_OVER_BUDGET, 9)
        counts = summary.summary_counts(NEXT_MONDAY)["week"]
        self.assertEqual((counts["received"], counts["dropped_over_budget"]), (3, 4))

    def test_copies_left_out_are_counted_by_why(self):
        yesterday = NEXT_MONDAY - datetime.timedelta(days=1)
        for count, name in enumerate(Day.DROPPED, start=1):
            counted(yesterday, name, count)
        counts = summary.summary_counts(NEXT_MONDAY)["week"]
        self.assertEqual([counts[name] for name in Day.DROPPED], [1, 2, 3, 4])

    def test_removed_files_and_spam_are_left_out(self):
        yesterday = NEXT_MONDAY - datetime.timedelta(days=1)
        received(yesterday, PolicyDocument.PROCESSING_REMOVED, text="")
        received(yesterday, PolicyDocument.PROCESSING_SPAM)
        self.assertEqual(summary.summary_counts(NEXT_MONDAY)["week"]["received"], 0)

    def test_links_and_other_uploads_are_not_files_shared(self):
        yesterday = NEXT_MONDAY - datetime.timedelta(days=1)
        received(yesterday, source=PolicyDocument.SOURCE_EXPLAIN_POLICY)
        self.assertEqual(summary.summary_counts(NEXT_MONDAY)["week"]["received"], 0)

    def test_each_reason_a_file_was_not_readable_is_counted(self):
        yesterday = NEXT_MONDAY - datetime.timedelta(days=1)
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
        counts = summary.summary_counts(NEXT_MONDAY)["week"]
        self.assertEqual(counts["unreadable"], 4)
        self.assertEqual(counts["unreadable_garbled_text"], 2)
        self.assertEqual(counts["unreadable_cannot_open"], 1)
        self.assertEqual(counts["unreadable_no_reason"], 1)
        self.assertEqual(counts["unreadable_ocr_unavailable"], 0)

    def test_personal_papers_and_not_a_plan_are_their_own_counts(self):
        yesterday = NEXT_MONDAY - datetime.timedelta(days=1)
        received(yesterday, PolicyDocument.PROCESSING_PERSONAL, text="")
        received(yesterday, PolicyDocument.PROCESSING_NOT_A_PLAN)
        counts = summary.summary_counts(NEXT_MONDAY)["week"]
        self.assertEqual(
            (counts["received"], counts["personal"], counts["not_a_plan"]),
            (2, 1, 1),
        )
        self.assertEqual((counts["read"], counts["unreadable"]), (0, 0))

    def test_a_file_waiting_to_be_read_again_is_not_a_stuck_reading(self):
        received(
            NEXT_MONDAY - datetime.timedelta(days=1),
            PolicyDocument.PROCESSING_RECEIVED,
            text="",
            read_attempts=2,
            unreadable_reason=PolicyDocument.UNREADABLE_DID_NOT_FINISH,
        )
        counts = summary.summary_counts(NEXT_MONDAY)
        now = counts["now"]
        self.assertEqual((now[summary.STUCK], now[summary.READ_AGAIN]), (0, 1))
        # Still waiting, so not counted as not readable, whatever its reason.
        self.assertEqual(counts["week"]["unreadable"], 0)

    def test_a_failed_reading_waits_to_be_read_again_whenever_the_file_came(self):
        for day in (NEXT_MONDAY - datetime.timedelta(days=40), NEXT_MONDAY):
            received(day, PolicyDocument.PROCESSING_RECEIVED, text="", read_attempts=1)
        counts = summary.summary_counts(NEXT_MONDAY)
        self.assertEqual(counts["now"][summary.READ_AGAIN], 2)

    def test_a_stuck_reading_is_counted_however_long_ago_the_file_came(self):
        stuck(NEXT_MONDAY - datetime.timedelta(days=40))
        stuck(NEXT_MONDAY - datetime.timedelta(days=1))
        stuck(NEXT_MONDAY)  # today's: its reading may still be under way
        counts = summary.summary_counts(NEXT_MONDAY)
        self.assertEqual(counts["now"][summary.STUCK], 2)

    def test_the_last_file_check_is_the_one_counted(self):
        older = NEXT_MONDAY - datetime.timedelta(days=2)
        latest = NEXT_MONDAY - datetime.timedelta(days=1)
        counted(older, Day.FILE_CHECK_MISSING, 9)
        checked(latest, **{Day.FILE_CHECK_MISSING: 1, Day.FILE_CHECK_APPEAL_WHOLE: 18})
        check = summary.summary_counts(NEXT_MONDAY)["now"]["file_check"]
        self.assertEqual(check["day"], latest)
        self.assertEqual(check["counts"][Day.FILE_CHECK_WHOLE], 40)
        self.assertEqual(check["counts"][Day.FILE_CHECK_MISSING], 1)
        self.assertEqual(check["counts"][Day.FILE_CHECK_CUT_SHORT], 0)
        self.assertEqual(check["counts"][Day.FILE_CHECK_APPEAL_WHOLE], 18)

    def test_every_standing_count_has_a_row_to_be_kept_in(self):
        names = tuple(summary._told_name(key) for key, _ in summary.STANDING_PROBLEMS)
        self.assertEqual(names, Day.STAFF_SUMMARY_TOLD)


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
            SharedPlanDocumentsDay.STAFF_SUMMARY_DONE,
            *SharedPlanDocumentsDay.STAFF_SUMMARY_TOLD,
        )
        for name in names:
            counted(yesterday, name, 1)
        shared_plan_documents._drop_past_address_rows(timezone.now().date())
        self.assertEqual(
            SharedPlanDocumentsDay.objects.filter(day=yesterday).count(), len(names)
        )


@override_settings(PROFESSIONAL_SIGNUP_NOTIFICATION_EMAILS=STAFF)
class TheWeeksSummaryTest(TestCase):
    """Monday's look sends the week: the verdict, what needs a look, then
    the rest under its headings."""

    def a_week(self):
        """A week of made-up counts with nothing wrong."""
        for _ in range(3):
            received(SUNDAY, company="Crumpler Cooperative")
        received(SUNDAY)  # read, naming no company
        received(SUNDAY, PolicyDocument.PROCESSING_NOT_A_PLAN)
        received(
            SUNDAY,
            PolicyDocument.PROCESSING_UNREADABLE,
            text="",
            unreadable_reason=PolicyDocument.UNREADABLE_GARBLED,
        )
        counted(SUNDAY, Day.DROPPED_REFUSED, 1)
        checked(SUNDAY, **{Day.FILE_CHECK_APPEAL_WHOLE: 18})

    def test_it_goes_to_the_staff_list_once(self):
        self.a_week()
        self.assertTrue(summary.send_summary_if_due(MONDAY))
        self.assertFalse(summary.send_summary_if_due(MONDAY))
        (message,) = mail.outbox
        self.assertEqual(message.to, STAFF)

    def test_with_nothing_wrong_the_subject_and_first_line_say_so(self):
        self.a_week()
        message = look(MONDAY)
        self.assertEqual(
            message.subject, "Shared plan documents this week: nothing needs a look"
        )
        self.assertEqual(message.body.splitlines()[0], "Nothing needs a look.")
        self.assertNotIn("NEEDS A LOOK", message.body)

    def test_with_something_wrong_they_say_how_many_things(self):
        self.a_week()
        counted(SUNDAY, Day.FILE_CHECK_MISSING, 2)
        counted(MONDAY - datetime.timedelta(days=3), Day.NO_BUCKET_OPT_IN, 5)
        message = look(MONDAY)
        self.assertEqual(
            message.subject, "Shared plan documents this week: 2 things need a look"
        )
        self.assertEqual(message.body.splitlines()[0], "2 things need a look.")

    def test_one_thing_is_said_as_one(self):
        self.a_week()
        stuck(SUNDAY)
        message = look(MONDAY)
        self.assertEqual(
            message.subject, "Shared plan documents this week: 1 thing needs a look"
        )
        self.assertEqual(message.body.splitlines()[0], "1 thing needs a look.")

    def test_what_needs_a_look_comes_first_and_is_marked(self):
        self.a_week()
        counted(SUNDAY, Day.FILE_CHECK_MISSING, 2)
        counted(MONDAY - datetime.timedelta(days=3), Day.NO_BUCKET_OPT_IN, 5)
        body = look(MONDAY).body
        self.assertLess(body.index("NEEDS A LOOK"), body.index("ARRIVED"))
        rows = section(body, "NEEDS A LOOK")
        self.assertEqual(
            [row.split() for row in rows],
            [
                ["!", *"Files missing from storage".split(), "2"],
                ["!", *"Copies refused: storage lacked the file".split(), "5"],
            ],
        )
        # Nothing else in the email is marked.
        marked = [line for line in body.splitlines() if line.startswith("!")]
        self.assertEqual(marked, rows)

    def test_every_count_that_should_be_zero_needs_a_look_when_it_is_not(self):
        self.a_week()
        for name, _ in summary.EVENT_PROBLEMS:
            counted(SUNDAY, name, 1)
        for name, _ in summary.FILE_CHECK_PROBLEMS:
            counted(SUNDAY, name, 1)
        stuck(SUNDAY)
        received(SUNDAY, PolicyDocument.PROCESSING_RECEIVED, text="", read_attempts=1)
        for key, _ in summary.OURS_TO_FIX:
            received(
                SUNDAY,
                PolicyDocument.PROCESSING_UNREADABLE,
                text="",
                unreadable_reason=key.removeprefix("unreadable_"),
            )
        with mock.patch(COPIES_WAITING, return_value=1):
            message = look(MONDAY)
        rows = section(message.body, "NEEDS A LOOK")
        # All but the file check not running: it ran.
        problems = (
            *summary.STANDING_PROBLEMS,
            *summary.OURS_TO_FIX,
            *summary.EVENT_PROBLEMS,
        )
        labels = [label for key, label in problems if key != summary.FILE_CHECK_STALE]
        self.assertEqual(len(rows), len(labels))
        for row, label in zip(rows, labels):
            self.assertEqual(row.split(), ["!", *label.split(), "1"])
        self.assertIn(f"{len(labels)} things need a look", message.subject)

    def test_the_rest_sits_under_four_headings(self):
        self.a_week()
        body = look(MONDAY).body
        starts = [line.split(" (")[0] for line in body.splitlines() if line]
        headings = [start for start in starts if start.isupper()]
        self.assertEqual(headings, ["ARRIVED", "READ", "NOT READABLE", "STORAGE CHECK"])
        self.assertEqual(
            [row.split() for row in section(body, "ARRIVED")],
            [
                [*"Files received".split(), "6"],
                [*"Copies left out: the file did not pass the checks".split(), "1"],
            ],
        )
        self.assertEqual(
            [row.split()[-1] for row in section(body, "READ")], ["4", "4", "1", "1"]
        )
        self.assertEqual(
            [row.split()[-1] for row in section(body, "NOT READABLE")], ["1", "1"]
        )
        self.assertIn(f"STORAGE CHECK (nightly check of {SUNDAY})", body)
        self.assertEqual(
            [row.split()[-1] for row in section(body, "STORAGE CHECK")], ["40", "18"]
        )

    def test_a_count_of_zero_is_left_out(self):
        received(SUNDAY, company="Crumpler Cooperative")
        checked(SUNDAY)
        body = look(MONDAY).body
        for line in body.splitlines()[2:]:
            self.assertNotEqual(line.split()[-1:], ["0"], line)
        # A heading with no rows goes too.
        self.assertNotIn("NOT READABLE", body)
        self.assertNotIn("A drug list", body)
        self.assertNotIn("Appeal plan files", body)

    def test_there_is_no_column_for_yesterday(self):
        self.a_week()
        message = look(MONDAY)
        self.assertNotIn("yesterday", (message.body + html_of(message)).lower())

    def test_a_week_with_no_files_still_sends_and_says_so(self):
        checked(SUNDAY)
        message = look(MONDAY)
        self.assertIn("nothing needs a look", message.subject)
        self.assertIn("No files arrived in these 7 days.", message.body)
        self.assertNotIn("ARRIVED", message.body)

    def test_the_html_part_says_what_the_text_says(self):
        self.a_week()
        counted(SUNDAY, Day.FILE_CHECK_MISSING, 2)
        message = look(MONDAY)
        html = html_of(message)
        self.assertIn("1 thing needs a look.", html)
        for heading in (
            "NEEDS A LOOK",
            "ARRIVED",
            "READ",
            "NOT READABLE",
            "STORAGE CHECK",
        ):
            for row in section(message.body, heading):
                *label, count = row.lstrip("! ").split()
                self.assertIn(escape(" ".join(label)), html)
                self.assertIn(f">{count}<", html)

    def test_the_html_part_marks_only_the_rows_that_need_a_look(self):
        self.a_week()
        counted(SUNDAY, Day.FILE_CHECK_MISSING, 2)
        html = html_of(look(MONDAY))
        self.assertEqual(html.count("<table"), 1)
        # Once in the verdict, once on the row.
        self.assertEqual(html.count(summary._WARNING_SIGN), 2)
        self.assertIn(f"{summary._WARNING_SIGN} Files missing from storage", html)

    def test_with_nothing_wrong_the_html_part_has_no_mark(self):
        self.a_week()
        html = html_of(look(MONDAY))
        self.assertNotIn(summary._WARNING_SIGN, html)
        self.assertIn(f"{summary._CHECK_MARK} Nothing needs a look.", html)

    def test_it_holds_counts_only(self):
        received(
            SUNDAY,
            company="Crumpler Cooperative",
            filename="crumpler-cooperative-sbc-2027.pdf",
            employer_name="Crumpler Cooperative",
            insurer_name="Mahoney Mutual",
            hashed_email="f" * 64,
        )
        received(
            SUNDAY,
            PolicyDocument.PROCESSING_UNREADABLE,
            text="",
            filename="scan-from-rebecca.pdf",
        )
        stuck(SUNDAY)
        checked(SUNDAY)
        message = look(MONDAY)
        everything = "\n".join((message.subject, message.body, html_of(message)))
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
        # Each row is a label and one number.
        for heading in ("NEEDS A LOOK", "ARRIVED", "READ", "NOT READABLE"):
            for row in section(message.body, heading):
                self.assertTrue(row.split()[-1].isdigit(), row)


@override_settings(PROFESSIONAL_SIGNUP_NOTIFICATION_EMAILS=STAFF)
class WhatIsStillOpenTest(TestCase):
    """In the week's summary a standing count staff know of, and no worse
    this week, is still open: set apart, and no part of what needs a
    look."""

    LAST_MONDAY = MONDAY - datetime.timedelta(days=7)
    MISSING = "Files missing from storage"

    def a_week_of_looks(self, **found: int):
        """Every look of the week found ``found`` standing, and so does
        the nightly file check Monday's look reads."""
        for back in range(1, 8):
            looked(MONDAY - datetime.timedelta(days=back), **found)
        checked(SUNDAY, **found)

    def test_a_count_no_worse_this_week_is_still_open(self):
        self.a_week_of_looks(**{Day.FILE_CHECK_MISSING: 2})
        body = look(MONDAY).body
        self.assertNotIn("NEEDS A LOOK", body)
        self.assertEqual(
            [row.split() for row in section(body, "STILL OPEN")],
            [[*self.MISSING.split(), "2"]],
        )

    def test_the_subject_and_first_line_say_nothing_new_and_how_many_open(self):
        self.a_week_of_looks(
            **{Day.FILE_CHECK_MISSING: 2, Day.FILE_CHECK_WRONG_SIZE: 1}
        )
        message = look(MONDAY)
        self.assertEqual(
            message.subject,
            "Shared plan documents this week: nothing new needs a look, "
            "2 still open",
        )
        self.assertEqual(
            message.body.splitlines()[0], "Nothing new needs a look, 2 still open."
        )

    def test_what_is_still_open_sits_under_what_needs_a_look(self):
        self.a_week_of_looks(**{Day.FILE_CHECK_MISSING: 2})
        received(SUNDAY)
        counted(SUNDAY, Day.NO_BUCKET_OPT_IN, 1)
        message = look(MONDAY)
        body = message.body
        self.assertLess(body.index("NEEDS A LOOK"), body.index("STILL OPEN"))
        self.assertLess(body.index("STILL OPEN"), body.index("ARRIVED"))
        self.assertIn("STILL OPEN (known, and no worse this week)", body)
        self.assertEqual(
            message.subject,
            "Shared plan documents this week: 1 new thing needs a look, "
            "1 still open",
        )

    def test_a_row_still_open_is_not_marked(self):
        self.a_week_of_looks(**{Day.FILE_CHECK_MISSING: 2})
        message = look(MONDAY)
        self.assertFalse(
            [line for line in message.body.splitlines() if line.startswith("!")]
        )
        html = html_of(message)
        self.assertNotIn(summary._WARNING_SIGN, html)
        self.assertNotIn(summary._TONES[summary.NEEDS_A_LOOK][1], html)
        self.assertIn(summary._TONES[summary.STILL_OPEN][1], html)
        self.assertIn(f"{summary._CHECK_MARK} Nothing new needs a look", html)
        self.assertIn(", 1 still open</span>.", html)
        self.assertIn("STILL OPEN", html)
        self.assertIn(self.MISSING, html)

    def test_a_count_that_grew_this_week_needs_a_look(self):
        self.a_week_of_looks(**{Day.FILE_CHECK_MISSING: 2})
        counted(SUNDAY, Day.FILE_CHECK_MISSING, 3)
        message = look(MONDAY)
        self.assertNotIn("STILL OPEN", message.body)
        self.assertEqual(
            [row.split() for row in section(message.body, "NEEDS A LOOK")],
            [["!", *self.MISSING.split(), "3", "(was", "2)"]],
        )
        self.assertIn("this week: 1 thing needs a look", message.subject)

    def test_a_count_that_grew_in_the_week_and_was_told_needs_a_look(self):
        # Thursday's look found it grown and sent the same-day email.
        self.a_week_of_looks(**{Day.FILE_CHECK_MISSING: 3})
        for back in (5, 6, 7):
            looked(
                MONDAY - datetime.timedelta(days=back), **{Day.FILE_CHECK_MISSING: 2}
            )
        rows = section(look(MONDAY).body, "NEEDS A LOOK")
        self.assertEqual(rows[0].split()[-3:], ["3", "(was", "2)"])

    def test_a_count_new_this_week_needs_a_look(self):
        self.a_week_of_looks()
        counted(SUNDAY, Day.FILE_CHECK_MISSING, 2)
        message = look(MONDAY)
        self.assertNotIn("STILL OPEN", message.body)
        self.assertEqual(
            section(message.body, "NEEDS A LOOK")[0].split(),
            ["!", *self.MISSING.split(), "2"],
        )

    def test_a_count_that_went_and_came_back_this_week_needs_a_look(self):
        self.a_week_of_looks(**{Day.FILE_CHECK_MISSING: 2})
        Day.objects.filter(
            day=THURSDAY - datetime.timedelta(days=7),
            name=summary._told_name(Day.FILE_CHECK_MISSING),
        ).delete()
        message = look(MONDAY)
        self.assertNotIn("STILL OPEN", message.body)
        self.assertEqual(
            section(message.body, "NEEDS A LOOK")[0].split(),
            ["!", *self.MISSING.split(), "2"],
        )

    def test_a_count_that_fell_is_still_open_and_says_what_it_was(self):
        self.a_week_of_looks(**{Day.FILE_CHECK_MISSING: 2})
        looked(self.LAST_MONDAY, **{Day.FILE_CHECK_MISSING: 5})
        body = look(MONDAY).body
        self.assertNotIn("NEEDS A LOOK", body)
        self.assertEqual(
            [row.split() for row in section(body, "STILL OPEN")],
            [[*self.MISSING.split(), "2", "(was", "5)"]],
        )

    def test_with_no_look_in_the_week_every_standing_count_needs_a_look(self):
        checked(SUNDAY, **{Day.FILE_CHECK_MISSING: 2})
        stuck(SUNDAY)
        message = look(MONDAY)
        self.assertNotIn("STILL OPEN", message.body)
        self.assertEqual(len(section(message.body, "NEEDS A LOOK")), 2)
        self.assertIn("this week: 2 things need a look", message.subject)

    def test_a_look_older_than_the_week_is_not_asked(self):
        looked(
            self.LAST_MONDAY - datetime.timedelta(days=1),
            **{Day.FILE_CHECK_MISSING: 2},
        )
        checked(SUNDAY, **{Day.FILE_CHECK_MISSING: 2})
        self.assertNotIn("STILL OPEN", look(MONDAY).body)

    def test_a_look_cut_off_is_not_asked(self):
        self.a_week_of_looks(**{Day.FILE_CHECK_MISSING: 2})
        Day.objects.filter(name=Day.STAFF_SUMMARY_DONE).delete()
        message = look(MONDAY)
        self.assertNotIn("STILL OPEN", message.body)
        self.assertEqual(len(section(message.body, "NEEDS A LOOK")), 1)

    def test_what_happened_this_week_needs_a_look_though_told_that_day(self):
        # A day counter is an event of the week, told or not.
        self.a_week_of_looks()
        counted(MONDAY - datetime.timedelta(days=4), Day.DROPPED_NOT_SAVED, 1)
        message = look(MONDAY)
        self.assertEqual(len(section(message.body, "NEEDS A LOOK")), 1)
        self.assertIn("this week: 1 thing needs a look", message.subject)

    def test_every_standing_count_can_be_still_open(self):
        found = {key: 1 for key, _ in summary.STANDING_PROBLEMS}
        del found[summary.FILE_CHECK_STALE]  # the check ran
        self.a_week_of_looks(
            **{name: 1 for name, _ in summary.FILE_CHECK_PROBLEMS},
        )
        for back in range(1, 8):
            looked(MONDAY - datetime.timedelta(days=back), **found)
        stuck(SUNDAY)
        received(SUNDAY, PolicyDocument.PROCESSING_RECEIVED, text="", read_attempts=1)
        with mock.patch(COPIES_WAITING, return_value=1):
            message = look(MONDAY)
        self.assertNotIn("NEEDS A LOOK", message.body)
        self.assertEqual(len(section(message.body, "STILL OPEN")), len(found))
        self.assertIn(f"{len(found)} still open", message.subject)

    def test_a_file_check_that_still_has_not_run_is_still_open(self):
        for back in range(1, 8):
            looked(
                MONDAY - datetime.timedelta(days=back),
                **{summary.FILE_CHECK_STALE: 1},
            )
        body = look(MONDAY).body
        self.assertNotIn("NEEDS A LOOK", body)
        self.assertEqual(
            section(body, "STILL OPEN")[0].strip(),
            "The nightly file check did not run (none on record)",
        )

    def test_the_day_after_a_count_still_open_sends_nothing(self):
        self.a_week_of_looks(**{Day.FILE_CHECK_MISSING: 2})
        look(MONDAY)
        checked(MONDAY, **{Day.FILE_CHECK_MISSING: 2})
        self.assertIsNone(look(TUESDAY))

    def test_the_day_after_a_count_still_open_grows_sends_the_same_day_email(self):
        self.a_week_of_looks(**{Day.FILE_CHECK_MISSING: 2})
        look(MONDAY)
        checked(MONDAY, **{Day.FILE_CHECK_MISSING: 3})
        message = look(TUESDAY)
        self.assertEqual(
            message.subject, "Shared plan documents today: 1 thing needs a look"
        )
        self.assertEqual(
            section(message.body, "NEEDS A LOOK")[0].split()[-3:],
            ["3", "(was", "2)"],
        )

    def test_the_verdict(self):
        for things, still_open, said in (
            (0, 0, "Nothing needs a look"),
            (1, 0, "1 thing needs a look"),
            (3, 0, "3 things need a look"),
            (0, 1, "Nothing new needs a look, 1 still open"),
            (1, 2, "1 new thing needs a look, 2 still open"),
            (3, 2, "3 new things need a look, 2 still open"),
        ):
            self.assertEqual(summary.verdict(things, still_open), said)


@override_settings(PROFESSIONAL_SIGNUP_NOTIFICATION_EMAILS=STAFF)
class WhichDaySendsTheWeekTest(TestCase):
    def test_a_day_with_nothing_new_sends_nothing(self):
        received(TUESDAY)
        looked(TUESDAY)
        checked(TUESDAY)
        self.assertIsNone(look(WEDNESDAY))

    def test_after_mondays_no_other_day_sends_the_week(self):
        checked(SUNDAY)
        self.assertIsNotNone(look(MONDAY))
        for day in (TUESDAY, WEDNESDAY, THURSDAY):
            checked(day - datetime.timedelta(days=1))
            self.assertIsNone(look(day))

    def test_a_monday_that_did_not_finish_sends_the_week_on_tuesday(self):
        looked(SUNDAY)
        checked(MONDAY)
        message = look(TUESDAY)
        self.assertIn("this week", message.subject)
        self.assertIn(f"the 7 days up to {SUNDAY}", message.body)
        checked(TUESDAY)
        self.assertIsNone(look(WEDNESDAY))

    def test_a_late_week_still_counts_the_monday_before(self):
        # Monday's look did not finish, so Tuesday's sends the week. The
        # Monday before is in that week: the last summary ended on its eve.
        received(MONDAY - datetime.timedelta(days=7))
        looked(SUNDAY)
        checked(MONDAY)
        self.assertNotIn("No files arrived", look(TUESDAY).body)

    def test_with_no_finished_look_on_record_the_week_is_sent(self):
        # A day claimed by the daily summary this replaces is no finished look.
        counted(TUESDAY, Day.STAFF_SUMMARY, 1)
        checked(TUESDAY)
        self.assertIn("this week", look(WEDNESDAY).subject)

    def test_a_look_that_did_not_finish_is_not_the_last_look(self):
        looked(SUNDAY)
        counted(MONDAY, Day.STAFF_SUMMARY, 1)  # claimed, then cut off
        self.assertEqual(summary.last_look(TUESDAY), SUNDAY)

    def test_a_look_that_finishes_is_the_last_look(self):
        checked(SUNDAY)
        look(MONDAY)
        self.assertEqual(summary.last_look(TUESDAY), MONDAY)

    def test_a_send_that_fails_does_not_finish_the_look(self):
        with mock.patch(
            "django.core.mail.EmailMultiAlternatives.send", side_effect=OSError
        ), mock.patch.object(summary.logger, "error"):
            summary.send_summary_if_due(MONDAY)
        self.assertIsNone(summary.last_look(TUESDAY))


@override_settings(PROFESSIONAL_SIGNUP_NOTIFICATION_EMAILS=STAFF)
class TheSameDayEmailTest(TestCase):
    """Between Mondays, an email goes only on a day when a count that
    should be zero is new or has grown since the last look."""

    def setUp(self):
        looked(TUESDAY)
        checked(TUESDAY)

    def test_a_day_counter_that_becomes_nonzero_sends_that_day(self):
        counted(TUESDAY, Day.NO_BUCKET_OPT_IN, 1)
        message = look(WEDNESDAY)
        self.assertEqual(message.to, STAFF)
        self.assertEqual(
            message.subject, "Shared plan documents today: 1 thing needs a look"
        )
        self.assertEqual(message.body.splitlines()[0], "1 thing needs a look.")
        self.assertEqual(
            [row.split() for row in section(message.body, "NEEDS A LOOK")],
            [["!", *"Copies refused: storage lacked the file".split(), "1"]],
        )

    def test_every_count_that_should_be_zero_sends_when_it_becomes_nonzero(self):
        def a_day_counter(name):
            return lambda: counted(TUESDAY, name, 1)

        def a_file_check_count(name):
            return lambda: counted(TUESDAY, name, 1)

        def no_file_check():
            Day.objects.filter(name__in=Day.FILE_CHECK_COUNTS).delete()

        problems = {
            **{name: a_day_counter(name) for name, _ in summary.EVENT_PROBLEMS},
            **{
                name: a_file_check_count(name)
                for name, _ in summary.FILE_CHECK_PROBLEMS
            },
            summary.STUCK: lambda: stuck(TUESDAY),
            summary.READ_AGAIN: lambda: received(
                TUESDAY, PolicyDocument.PROCESSING_RECEIVED, text="", read_attempts=1
            ),
            summary.FILE_CHECK_STALE: no_file_check,
            summary.COPIES_WAITING: lambda: None,
        }
        labels = dict((*summary.EVENT_PROBLEMS, *summary.STANDING_PROBLEMS))
        self.assertEqual(set(problems), set(labels))
        for key, happen in problems.items():
            with self.subTest(key=key):
                Day.objects.all().delete()
                PolicyDocument.objects.all().delete()
                self.setUp()
                happen()
                waiting = 1 if key == summary.COPIES_WAITING else 0
                with mock.patch(COPIES_WAITING, return_value=waiting):
                    message = look(WEDNESDAY)
                (row,) = section(message.body, "NEEDS A LOOK")
                self.assertTrue(row.startswith(f"! {labels[key]}"), row)
                # Told once: the next day it stands as it was, and is quiet.
                if key != summary.FILE_CHECK_STALE:
                    checked(WEDNESDAY, **dict(self.file_check(TUESDAY)))
                with mock.patch(COPIES_WAITING, return_value=waiting):
                    self.assertIsNone(look(THURSDAY))

    def file_check(self, day):
        return Day.objects.filter(
            day=day, name__in=(*Day.FILE_CHECK_COUNTS, *Day.FILE_CHECK_APPEAL_COUNTS)
        ).values_list("name", "count")

    def test_it_names_only_the_counts_that_changed(self):
        received(TUESDAY, company="Crumpler Cooperative")
        received(TUESDAY, PolicyDocument.PROCESSING_UNREADABLE, text="")
        counted(TUESDAY, Day.DROPPED_REFUSED, 3)
        counted(TUESDAY, Day.FILE_CHECK_CUT_SHORT, 1)
        message = look(WEDNESDAY)
        body = message.body
        self.assertEqual(len(section(body, "NEEDS A LOOK")), 1)
        for text in ("ARRIVED", "READ", "STORAGE CHECK", "Files received", "whole"):
            self.assertNotIn(text, body)
            self.assertNotIn(text, html_of(message))
        self.assertIn(f"since the last look on {TUESDAY}", body)

    def test_a_number_staff_were_told_is_not_sent_again(self):
        Day.objects.all().delete()
        checked(SUNDAY, **{Day.FILE_CHECK_MISSING: 2})
        self.assertIn("1 thing needs a look", look(MONDAY).subject)
        for day in (TUESDAY, WEDNESDAY, THURSDAY):
            # Each night's check finds the same two files missing.
            checked(day - datetime.timedelta(days=1), **{Day.FILE_CHECK_MISSING: 2})
            self.assertIsNone(look(day))

    def test_a_number_that_grows_is_sent_with_what_it_was(self):
        Day.objects.all().delete()
        checked(SUNDAY, **{Day.FILE_CHECK_MISSING: 2})
        look(MONDAY)
        checked(MONDAY, **{Day.FILE_CHECK_MISSING: 3})
        message = look(TUESDAY)
        self.assertEqual(
            section(message.body, "NEEDS A LOOK")[0].split(),
            ["!", *"Files missing from storage".split(), "3", "(was", "2)"],
        )
        self.assertIn("(was 2)", html_of(message))

    def test_a_number_that_falls_and_grows_again_is_sent(self):
        Day.objects.all().delete()
        checked(SUNDAY, **{Day.FILE_CHECK_MISSING: 2})
        look(MONDAY)
        checked(MONDAY, **{Day.FILE_CHECK_MISSING: 1})
        self.assertIsNone(look(TUESDAY))
        checked(TUESDAY, **{Day.FILE_CHECK_MISSING: 2})
        row = section(look(WEDNESDAY).body, "NEEDS A LOOK")[0]
        self.assertEqual(row.split()[-3:], ["2", "(was", "1)"])

    def test_a_day_counter_the_last_look_counted_is_not_new(self):
        # Tuesday's look counted the days up to Monday.
        counted(MONDAY, Day.DROPPED_NOT_SAVED, 4)
        self.assertIsNone(look(WEDNESDAY))

    def test_a_look_cut_off_part_way_is_made_up_by_the_next(self):
        Day.objects.filter(day=TUESDAY, name=Day.STAFF_SUMMARY_DONE).delete()
        looked(MONDAY)
        # Tuesday's look claimed its day and was cut off before it told
        # staff of Monday's count.
        counted(MONDAY, Day.NO_BUCKET_APPEAL_PLAN, 2)
        row = section(look(WEDNESDAY).body, "NEEDS A LOOK")[0]
        self.assertEqual(row.split()[-1], "2")

    def test_days_no_look_was_taken_on_are_caught_up(self):
        Day.objects.filter(day=TUESDAY).delete()
        looked(MONDAY)  # and then no look on Tuesday
        checked(TUESDAY)
        counted(MONDAY, Day.DROPPED_NOT_SAVED, 4)
        counted(TUESDAY, Day.DROPPED_NOT_SAVED, 1)
        row = section(look(WEDNESDAY).body, "NEEDS A LOOK")[0]
        self.assertEqual(row.split()[-1], "5")

    def test_an_older_file_whose_reading_sticks_is_new(self):
        old = received(MONDAY - datetime.timedelta(days=20))
        self.assertIsNone(look(WEDNESDAY))
        # Staff set it to be read again, and that reading never happens.
        PolicyDocument.objects.filter(pk=old.pk).update(
            processing_status=PolicyDocument.PROCESSING_RECEIVED, cleaned_text=""
        )
        checked(WEDNESDAY)
        row = section(look(THURSDAY).body, "NEEDS A LOOK")[0]
        self.assertTrue(row.startswith("! Reading is stuck"), row)

    def test_a_reading_that_gave_up_was_told_when_it_first_failed(self):
        # Ours to fix: marked in the week's summary, and no email of its own.
        doc = received(
            TUESDAY, PolicyDocument.PROCESSING_RECEIVED, text="", read_attempts=1
        )
        self.assertIn("Readings that failed", look(WEDNESDAY).body)
        PolicyDocument.objects.filter(pk=doc.pk).update(
            processing_status=PolicyDocument.PROCESSING_UNREADABLE,
            unreadable_reason=PolicyDocument.UNREADABLE_OCR_UNAVAILABLE,
        )
        checked(WEDNESDAY)
        self.assertIsNone(look(THURSDAY))
        checked(SUNDAY + datetime.timedelta(days=7))
        week = look(MONDAY + datetime.timedelta(days=7))
        self.assertEqual(
            section(week.body, "NEEDS A LOOK"),
            ["! Not readable: OCR could not run       1"],
        )

    def test_a_file_check_that_did_not_run_says_when_it_last_did(self):
        Day.objects.filter(name__in=Day.FILE_CHECK_COUNTS).delete()
        checked(MONDAY)
        (row,) = section(look(WEDNESDAY).body, "NEEDS A LOOK")
        self.assertEqual(
            row, f"! The nightly file check did not run (last ran {MONDAY})"
        )

    def test_a_file_check_never_run_says_none_is_on_record(self):
        Day.objects.filter(name__in=Day.FILE_CHECK_COUNTS).delete()
        (row,) = section(look(WEDNESDAY).body, "NEEDS A LOOK")
        self.assertEqual(row, "! The nightly file check did not run (none on record)")

    def test_a_send_that_fails_leaves_the_numbers_to_be_told(self):
        counted(TUESDAY, Day.FILE_CHECK_MISSING, 2)
        counted(TUESDAY, Day.NO_BUCKET_SHARE_PAGE, 1)
        with mock.patch(
            "django.core.mail.EmailMultiAlternatives.send", side_effect=OSError
        ), mock.patch.object(summary.logger, "error"):
            for _ in range(summary.MAX_TRIES_PER_DAY):
                self.assertFalse(summary.send_summary_if_due(WEDNESDAY))
        self.assertFalse(Day.objects.filter(name__in=Day.STAFF_SUMMARY_TOLD).exists())
        # Thursday's look still has both to tell: neither was told.
        checked(WEDNESDAY, **{Day.FILE_CHECK_MISSING: 2})
        rows = section(look(THURSDAY).body, "NEEDS A LOOK")
        self.assertEqual([row.split()[-1] for row in rows], ["2", "1"])

    def test_what_older_looks_kept_is_dropped(self):
        old = WEDNESDAY - datetime.timedelta(days=summary.LOOK_BACK_DAYS + 1)
        looked(old)
        counted(old, Day.STAFF_SUMMARY_TOLD[0], 3)
        counted(TUESDAY, Day.STAFF_SUMMARY_TOLD[0], 3)
        look(WEDNESDAY)
        kept = Day.objects.filter(name=Day.STAFF_SUMMARY_TOLD[0])
        self.assertEqual([row.day for row in kept], [TUESDAY])
        done = Day.objects.filter(name=Day.STAFF_SUMMARY_DONE).order_by("day")
        self.assertEqual([row.day for row in done], [TUESDAY, WEDNESDAY])

    def test_keeping_what_was_told_never_fails_the_look(self):
        counted(TUESDAY, Day.FILE_CHECK_MISSING, 2)
        with mock.patch.object(
            Day.objects, "update_or_create", side_effect=RuntimeError
        ), mock.patch.object(summary.logger, "error") as logged:
            self.assertTrue(summary.send_summary_if_due(WEDNESDAY))
        logged.assert_called_once()
        # Not kept, so told again: never the other way.
        checked(WEDNESDAY, **{Day.FILE_CHECK_MISSING: 2})
        self.assertIsNotNone(look(THURSDAY))


@override_settings(PROFESSIONAL_SIGNUP_NOTIFICATION_EMAILS=STAFF)
class ALookThatFailsTest(TestCase):
    def setUp(self):
        received(SUNDAY)
        checked(SUNDAY)

    @override_settings(PROFESSIONAL_SIGNUP_NOTIFICATION_EMAILS=[])
    def test_with_no_staff_list_nothing_goes_and_it_says_so(self):
        with mock.patch.object(summary.logger, "error") as logged:
            self.assertFalse(summary.send_summary_if_due(MONDAY))
        logged.assert_called_once()
        self.assertEqual(mail.outbox, [])

    def test_a_mail_failure_is_logged_and_not_raised(self):
        with mock.patch(
            "django.core.mail.EmailMultiAlternatives.send", side_effect=OSError
        ), mock.patch.object(summary.logger, "error") as logged:
            self.assertFalse(summary.send_summary_if_due(MONDAY))
        logged.assert_called_once()

    def test_a_failed_send_lets_a_later_sweep_try_again(self):
        with mock.patch(
            "django.core.mail.EmailMultiAlternatives.send", side_effect=OSError
        ), mock.patch.object(summary.logger, "error"):
            self.assertFalse(summary.send_summary_if_due(MONDAY))
        self.assertTrue(summary.send_summary_if_due(MONDAY))
        self.assertEqual(len(mail.outbox), 1)
        self.assertFalse(summary.send_summary_if_due(MONDAY))

    def test_a_count_that_raises_lets_a_later_sweep_try_again(self):
        with mock.patch.object(
            summary, "summary_counts", side_effect=RuntimeError
        ), mock.patch.object(summary.logger, "error") as logged:
            self.assertFalse(summary.send_summary_if_due(MONDAY))
        logged.assert_called_once()
        self.assertTrue(summary.send_summary_if_due(MONDAY))

    def test_a_broken_mail_setup_tries_a_few_times_a_day_then_stops(self):
        with mock.patch(
            "django.core.mail.EmailMultiAlternatives.send", side_effect=OSError
        ) as send, mock.patch.object(summary.logger, "error"):
            for _ in range(summary.MAX_TRIES_PER_DAY + 3):
                summary.send_summary_if_due(MONDAY)
        self.assertEqual(send.call_count, summary.MAX_TRIES_PER_DAY)

    def test_a_sweep_that_loses_the_claim_uses_none_of_the_days_tries(self):
        # Another sweep took the claim after this one first looked.
        summary.reserve(Day.STAFF_SUMMARY, 1, 1, day=MONDAY)
        with mock.patch.object(summary, "_taken", return_value=False):
            self.assertFalse(summary.send_summary_if_due(MONDAY))
        self.assertFalse(
            Day.objects.filter(name=Day.STAFF_SUMMARY_TRIES, count__gt=0).exists()
        )

    def test_the_day_claimed_is_the_day_looked_at(self):
        self.assertTrue(summary.send_summary_if_due(MONDAY))
        claims = Day.objects.filter(name=Day.STAFF_SUMMARY, count__gt=0)
        self.assertEqual([row.day for row in claims], [MONDAY])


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
