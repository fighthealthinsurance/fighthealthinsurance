"""One address keeps one shared copy of one file from its appeals, and the
staff counts show each stored file once. No path here deletes a file.

A file shared from an appeal was sometimes stored as two rows, seconds
apart: two requests each looked for an earlier copy before either had saved
one. Now a copy from an appeal carries a key, a hash of the person's
scrambled email and the file's fingerprint, that the database keeps unique,
and the key is looked up before anything is written. A copy that stands
means nothing is written and the day's budget is given back. A copy that
could not be read gives its key to the new copy, which is stored as a row
of its own; the old row keeps its file and its address, so a removal finds
both. Two copies stored at the same moment are both kept, the second
without the key. The counts take each file once: its reading from the row
read furthest, its day from the first.
"""

import datetime
import importlib
import uuid
from unittest.mock import patch

from django.apps import apps
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from fighthealthinsurance import shared_plan_documents as shared
from fighthealthinsurance.models import (
    Denial,
    PolicyDocument,
    SharedPlanDocumentsDay,
)
from fighthealthinsurance.plan_documents_summary import window_counts
from tests.plan_text_samples import PLAN_TEXT

EMAIL = "rebecca.crumpler@example.com"
OTHER_EMAIL = "mary.mahoney@example.com"
APPEAL = PolicyDocument.SOURCE_SHARED_APPEAL
READY = PolicyDocument.PROCESSING_READY
RECEIVED = PolicyDocument.PROCESSING_RECEIVED
UNREADABLE = PolicyDocument.PROCESSING_UNREADABLE


def upload(content=b"Summary of Benefits: what this plan covers.", name="plan.txt"):
    return SimpleUploadedFile(name, content)


def copy(*files, email=EMAIL, source=APPEAL):
    """A save as the appeal step makes it, past the look for an earlier copy:
    what a second request does when it looked before the first had saved."""
    return shared.save_shared_documents(
        list(files) or [upload()],
        source=source,
        details={},
        hashed_email=Denial.get_hashed_email(email),
    )


class _FilesTest(TransactionTestCase):
    def tearDown(self):
        # Rows go with the test; their stored files would not.
        for doc in PolicyDocument.objects.all():
            if doc.document_enc:
                doc.document_enc.delete(save=False)


def _storage():
    return PolicyDocument._meta.get_field("document_enc").storage


def _opt_in(request):
    with patch("fighthealthinsurance.chat_forms.validate_shared_document"):
        return shared.share_opt_in_copies(
            request,
            [upload()],
            source=APPEAL,
            details={},
            hashed_email=Denial.get_hashed_email(EMAIL),
            already_shared=set(),
        )


def _request():
    from django.test import RequestFactory

    request = RequestFactory().post("/")
    request.session = {}
    return request


def _unreadable(doc):
    PolicyDocument.objects.filter(pk=doc.pk).update(
        processing_status=UNREADABLE,
        unreadable_reason=PolicyDocument.UNREADABLE_FILE_NOT_READ,
    )


class ACopyThatStandsIsNotWrittenAgainTest(_FilesTest):
    def test_the_first_copy_is_stored_with_its_key(self):
        (doc,) = copy()
        self.assertEqual(len(doc.appeal_copy_key), 64)

    def test_a_second_copy_of_the_same_file_is_not_stored(self):
        copy()
        self.assertEqual((copy(), PolicyDocument.objects.count()), ([], 1))

    def test_nothing_is_written_for_it(self):
        copy()
        with patch.object(_storage(), "save", wraps=_storage().save) as save:
            copy()
        save.assert_not_called()

    def test_its_place_in_the_days_budget_is_given_back(self):
        copy()
        copy()
        today = SharedPlanDocumentsDay.objects.filter(day=timezone.now().date())
        counts = dict(today.values_list("name", "count"))
        self.assertEqual(max(counts.values()), 1)

    def test_it_uses_none_of_the_visitors_allowance(self):
        request = _request()
        copy()
        self.assertEqual((_opt_in(request), shared._used_today(request)["files"]), ([], 0))

    def test_other_files_in_the_same_save_are_still_stored(self):
        copy()
        saved = copy(upload(), upload(b"Evidence of Coverage: another file."))
        self.assertEqual((len(saved), PolicyDocument.objects.count()), (1, 2))

    def test_another_address_keeps_its_own_copy(self):
        copy()
        self.assertEqual(len(copy(email=OTHER_EMAIL)), 1)

    def test_the_share_page_is_not_held_to_one_copy(self):
        copy(source=PolicyDocument.SOURCE_SHARED)
        (again,) = copy(source=PolicyDocument.SOURCE_SHARED)
        self.assertEqual(again.appeal_copy_key, "")

    def test_a_copy_that_was_read_keeps_its_own_file(self):
        (doc,) = copy()
        PolicyDocument.objects.filter(pk=doc.pk).update(processing_status=READY)
        copy()
        self.assertEqual(
            (
                PolicyDocument.objects.count(),
                PolicyDocument.objects.get(pk=doc.pk).document_enc.name,
                PolicyDocument.objects.get(pk=doc.pk).processing_status,
            ),
            (1, doc.document_enc.name, READY),
        )

    def test_after_removal_the_file_can_be_shared_again(self):
        (doc,) = copy()
        PolicyDocument.objects.filter(pk=doc.pk).update(insurer_name="Mahoney Mutual")
        shared.remove_shared_documents(Denial.get_hashed_email(EMAIL))
        doc.refresh_from_db()
        self.assertEqual((doc.appeal_copy_key, len(copy())), ("", 1))


class ACopyThatCouldNotBeReadIsKeptBesideTheNewOneTest(_FilesTest):
    def setUp(self):
        (self.old,) = copy()
        self.key = self.old.appeal_copy_key
        _unreadable(self.old)

    def test_the_new_copy_is_its_own_row_and_takes_the_key(self):
        (new,) = copy()
        self.old.refresh_from_db()
        self.assertEqual(
            (PolicyDocument.objects.count(), new.appeal_copy_key, self.old.appeal_copy_key),
            (2, self.key, ""),
        )

    def test_the_old_row_keeps_its_file_and_its_address(self):
        copy()
        self.old.refresh_from_db()
        self.assertEqual(
            (
                _storage().exists(self.old.document_enc.name),
                self.old.hashed_email,
                self.old.processing_status,
            ),
            (True, Denial.get_hashed_email(EMAIL), UNREADABLE),
        )

    def test_the_new_copy_waits_to_be_read(self):
        (new,) = copy()
        self.assertEqual(new.processing_status, RECEIVED)

    def test_it_uses_the_visitors_allowance(self):
        request = _request()
        self.assertEqual(
            (len(_opt_in(request)), shared._used_today(request)["files"]), (1, 1)
        )

    def test_a_removal_finds_both_rows_and_both_files(self):
        (new,) = copy()
        names = [self.old.document_enc.name, new.document_enc.name]
        shared.remove_shared_documents(Denial.get_hashed_email(EMAIL))
        self.assertEqual(
            (
                PolicyDocument.objects.filter(
                    hashed_email=Denial.get_hashed_email(EMAIL)
                ).count(),
                [_storage().exists(name) for name in names],
            ),
            (0, [False, False]),
        )

    def test_rows_kept_for_their_plan_facts_lose_the_key_and_address(self):
        copy()
        PolicyDocument.objects.update(plan_year=2026)
        shared.remove_shared_documents(Denial.get_hashed_email(EMAIL))
        self.assertEqual(
            sorted(
                PolicyDocument.objects.values_list(
                    "processing_status", "appeal_copy_key", "hashed_email"
                )
            ),
            [(PolicyDocument.PROCESSING_REMOVED, "", None)] * 2,
        )

    def test_an_old_copy_read_meanwhile_keeps_its_key(self):
        # It was read between the look and the save: the new copy is kept
        # without the key, and the old one stands as it was.
        PolicyDocument.objects.filter(pk=self.old.pk).update(processing_status=READY)
        looked = PolicyDocument.objects.get(pk=self.old.pk)
        looked.processing_status = UNREADABLE
        with patch.object(shared, "_copy_with_key", return_value=looked):
            (new,) = copy()
        self.old.refresh_from_db()
        self.assertEqual(
            (self.old.appeal_copy_key, new.appeal_copy_key, PolicyDocument.objects.count()),
            (self.key, "", 2),
        )


class TwoCopiesAtTheSameMomentTest(_FilesTest):
    def test_the_second_is_kept_without_the_key(self):
        (first,) = copy()
        # As if its look ran before the first had saved.
        with patch.object(shared, "_copy_with_key", return_value=None):
            (second,) = copy()
        self.assertEqual(
            (
                second.appeal_copy_key,
                _storage().exists(first.document_enc.name),
                _storage().exists(second.document_enc.name),
            ),
            ("", True, True),
        )

    def test_it_is_counted_once(self):
        copy()
        with patch.object(shared, "_copy_with_key", return_value=None):
            copy()
        self.assertEqual(len(shared.counted_files()), 1)

    def test_any_other_refusal_still_fails_the_save(self):
        from django.db import IntegrityError

        with patch.object(
            PolicyDocument, "save", side_effect=IntegrityError("another rule")
        ), self.assertRaises(IntegrityError):
            copy()
        self.assertEqual(PolicyDocument.objects.count(), 0)


class NoSavePathDeletesAFileTest(_FilesTest):
    def test_none_of_them_deletes(self):
        storage = _storage()
        with patch.object(storage, "delete", wraps=storage.delete) as delete:
            (old,) = copy()
            copy()  # a copy that stands
            _unreadable(old)
            copy()  # a copy that could not be read
            with patch.object(shared, "_copy_with_key", return_value=None):
                copy()  # two at the same moment
        delete.assert_not_called()
        for row in PolicyDocument.objects.all():
            with self.subTest(row.pk):
                self.assertTrue(storage.exists(row.document_enc.name))
        self.assertEqual(PolicyDocument.objects.count(), 3)


def stored(digest, status=READY, text=PLAN_TEXT * 3, **fields):
    values = {
        "source": APPEAL,
        "share_batch": uuid.uuid4(),
        "shared_at": timezone.now(),
        "fingerprint": digest,
        "processing_status": status,
        "cleaned_text": text,
    } | fields
    return PolicyDocument.objects.create(**values)


class EachFileIsCountedOnceTest(TestCase):
    """Two rows for one file, as stored before the rule."""

    def setUp(self):
        stored("a" * 64)
        stored("a" * 64)
        stored("b" * 64, status=UNREADABLE, text="")
        stored("b" * 64, status=UNREADABLE, text="")
        stored("c" * 64)
        self.today = timezone.now().date()

    def test_distinct_files_takes_each_fingerprint_once(self):
        self.assertEqual(shared.distinct_files(PolicyDocument.objects.all()), 3)

    def test_a_row_with_no_fingerprint_is_its_own_file(self):
        stored("")
        stored("")
        self.assertEqual(shared.distinct_files(PolicyDocument.objects.all()), 5)

    def test_the_dashboards_reading_table_counts_files(self):
        reading = {
            row["status"]: row["files"]
            for row in shared.dashboard_counts(self.today)["reading"]
        }
        self.assertEqual((reading[READY], reading[UNREADABLE]), (2, 1))

    def test_the_dashboards_sources_count_files(self):
        sources = {
            row["source"]: row["rows"]
            for row in shared.dashboard_counts(self.today)["sources"]
        }
        self.assertEqual(sources[APPEAL], 3)

    def test_links_are_each_their_own(self):
        for _ in range(2):
            PolicyDocument.objects.create(
                source=PolicyDocument.SOURCE_SHARED_LINK,
                share_batch=uuid.uuid4(),
                shared_at=timezone.now(),
                processing_status=PolicyDocument.PROCESSING_LINK,
                shared_link_fingerprint=uuid.uuid4().hex,
            )
        sources = {
            row["source"]: row["rows"]
            for row in shared.dashboard_counts(self.today)["sources"]
        }
        self.assertEqual(sources[PolicyDocument.SOURCE_SHARED_LINK], 2)

    def test_the_unreadable_count_takes_each_file_once(self):
        self.assertEqual(shared.unreadable_file_count(), 1)

    def test_the_weeks_count_files_once(self):
        weeks = shared.share_counts(self.today)["weeks"]
        self.assertEqual(sum(week["files"] for week in weeks), 3)

    def test_the_daily_summary_counts_files_once(self):
        counts = window_counts(self.today, self.today)
        self.assertEqual(
            (counts["received"], counts["read"], counts["unreadable"]), (3, 2, 1)
        )

    def test_a_file_read_from_one_row_and_not_the_other_is_read_everywhere(self):
        stored("d" * 64, status=UNREADABLE, text="")
        stored("d" * 64)
        reading = {
            row["status"]: row["files"]
            for row in shared.dashboard_counts(self.today)["reading"]
        }
        counts = window_counts(self.today, self.today)
        self.assertEqual(
            (reading[READY], reading[UNREADABLE], shared.unreadable_file_count()),
            (counts["read"], counts["unreadable"], counts["unreadable"]),
        )

    def test_a_file_read_as_not_a_plan_after_an_unreadable_copy_is_not_unreadable(
        self,
    ):
        stored("g" * 64, status=UNREADABLE, text="")
        stored("g" * 64, status=PolicyDocument.PROCESSING_NOT_A_PLAN)
        counts = window_counts(self.today, self.today)
        self.assertEqual(
            (shared.unreadable_file_count(), counts["unreadable"], counts["not_a_plan"]),
            (1, 1, 1),
        )

    def test_a_repeat_of_an_older_file_is_not_a_new_file_this_week(self):
        old = stored("e" * 64)
        PolicyDocument.objects.filter(pk=old.pk).update(
            created_at=timezone.now() - datetime.timedelta(days=30),
            shared_at=timezone.now() - datetime.timedelta(days=30),
        )
        stored("e" * 64)
        before = window_counts(self.today, self.today)["received"]
        weeks = shared.share_counts(self.today)["weeks"]
        self.assertEqual((before, weeks[0]["files"]), (3, 3))

    def test_the_daily_summary_takes_the_row_that_was_read(self):
        stored("d" * 64, status=UNREADABLE, text="")
        stored("d" * 64)
        counts = window_counts(self.today, self.today)
        self.assertEqual((counts["read"], counts["unreadable"]), (3, 1))


class AFilesDayIsWhenItFirstCameTest(TestCase):
    def test_a_later_copy_being_read_never_moves_its_day(self):
        three_days_ago = timezone.now() - datetime.timedelta(days=3)
        old = stored("f" * 64, status=UNREADABLE, text="")
        PolicyDocument.objects.filter(pk=old.pk).update(created_at=three_days_ago)
        stored("f" * 64)
        today = timezone.now().date()
        came = window_counts(three_days_ago.date(), three_days_ago.date())
        self.assertEqual(
            (
                window_counts(today, today)["received"],
                came["received"],
                came["read"],
            ),
            (0, 1, 1),
        )


class TheFilesAreWorkedOutOncePerPageTest(TestCase):
    def setUp(self):
        stored("a" * 64)
        stored("a" * 64)

    def test_the_dashboard_looks_once(self):
        with patch.object(shared, "counted_files", wraps=shared.counted_files) as look:
            shared.dashboard_counts(timezone.now().date())
        self.assertEqual(look.call_count, 1)

    def test_the_daily_summary_looks_once(self):
        from fighthealthinsurance import plan_documents_summary

        with patch.object(
            plan_documents_summary, "counted_files", wraps=shared.counted_files
        ) as look:
            plan_documents_summary.summary_counts(timezone.now().date())
        self.assertEqual(look.call_count, 1)


class TheMigrationKeysTheOldestCopyTest(TestCase):
    """The keying step, run as the migration runs it: with the models as
    they stand once the column is added (0283), not the current ones."""

    STEP = "fighthealthinsurance.migrations.0284_key_first_appeal_copies"

    def run_step(self):
        from django.db import connection
        from django.db.migrations.loader import MigrationLoader

        state = MigrationLoader(connection).project_state(
            ("fighthealthinsurance", "0283_policydocument_appeal_copy_key")
        )
        importlib.import_module(self.STEP).key_first_copies(state.apps, None)

    def test_only_the_oldest_copy_of_each_file_gets_the_key(self):
        hashed = Denial.get_hashed_email(EMAIL)
        first = stored("a" * 64, hashed_email=hashed)
        second = stored("a" * 64, hashed_email=hashed)
        other = stored("a" * 64, hashed_email=Denial.get_hashed_email(OTHER_EMAIL))
        no_address = stored("a" * 64)
        PolicyDocument.objects.filter(pk=first.pk).update(
            created_at=timezone.now() - datetime.timedelta(minutes=1)
        )
        self.run_step()
        for doc in (first, second, other, no_address):
            doc.refresh_from_db()
        self.assertEqual(
            (
                first.appeal_copy_key
                == shared.appeal_copy_key(APPEAL, hashed, "a" * 64),
                second.appeal_copy_key,
                bool(other.appeal_copy_key),
                no_address.appeal_copy_key,
            ),
            (True, "", True, ""),
        )

    def test_a_key_a_row_holds_already_is_left_to_it(self):
        hashed = Denial.get_hashed_email(EMAIL)
        key = shared.appeal_copy_key(APPEAL, hashed, "a" * 64)
        kept = stored("a" * 64, hashed_email=hashed, appeal_copy_key=key)
        older = stored("a" * 64, hashed_email=hashed)
        PolicyDocument.objects.filter(pk=older.pk).update(
            created_at=timezone.now() - datetime.timedelta(minutes=1)
        )
        self.run_step()
        kept.refresh_from_db()
        older.refresh_from_db()
        self.assertEqual((kept.appeal_copy_key, older.appeal_copy_key), (key, ""))

    def test_a_key_a_copy_takes_while_the_step_runs_is_left_to_it(self):
        # A new pod stores a keyed copy after the step looked at the keys.
        from contextlib import contextmanager

        from django.db import transaction

        hashed = Denial.get_hashed_email(EMAIL)
        key = shared.appeal_copy_key(APPEAL, hashed, "a" * 64)
        older = stored("a" * 64, hashed_email=hashed)
        new = []

        @contextmanager
        def atomic_after_a_new_copy():
            if not new:
                new.append(stored("a" * 64, hashed_email=hashed, appeal_copy_key=key))
            with transaction.atomic():
                yield

        class Transactions:
            atomic = staticmethod(atomic_after_a_new_copy)

        with patch.object(importlib.import_module(self.STEP), "transaction", Transactions):
            self.run_step()
        older.refresh_from_db()
        self.assertEqual(
            (older.appeal_copy_key, PolicyDocument.objects.get(pk=new[0].pk).appeal_copy_key),
            ("", key),
        )

    def test_it_keys_every_row_however_small_its_batches(self):
        rows = [
            stored(f"{n:064x}", hashed_email=Denial.get_hashed_email(EMAIL))
            for n in range(5)
        ]
        with patch.object(importlib.import_module(self.STEP), "BATCH", 2):
            self.run_step()
        self.assertTrue(
            all(
                PolicyDocument.objects.get(pk=row.pk).appeal_copy_key for row in rows
            )
        )

    def test_its_batches_are_not_one_transaction(self):
        self.assertFalse(importlib.import_module(self.STEP).Migration.atomic)


class TheConstraintStepKeepsOneRowPerKeyTest(TransactionTestCase):
    """Copies stored between the keying step and the constraint can leave a
    key on two rows: the constraint step keeps it on the oldest, then the
    constraint builds."""

    BEFORE = [("fighthealthinsurance", "0284_key_first_appeal_copies")]
    CONSTRAINT = [("fighthealthinsurance", "0285_policydocument_appeal_copy_constraint")]

    def migrate(self, targets):
        from django.db import connection
        from django.db.migrations.executor import MigrationExecutor

        executor = MigrationExecutor(connection)
        executor.migrate(targets)

    def tearDown(self):
        from django.db import connection
        from django.db.migrations.executor import MigrationExecutor

        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_duplicates_are_cleared_to_the_oldest_and_the_constraint_builds(self):
        from django.db import IntegrityError

        self.migrate(self.BEFORE)
        hashed = Denial.get_hashed_email(EMAIL)
        key = shared.appeal_copy_key(APPEAL, hashed, "a" * 64)
        oldest = stored("a" * 64, hashed_email=hashed, appeal_copy_key=key)
        later = stored("a" * 64, hashed_email=hashed, appeal_copy_key=key)
        alone = stored("b" * 64, hashed_email=hashed, appeal_copy_key="b" * 64)
        PolicyDocument.objects.filter(pk=oldest.pk).update(
            created_at=timezone.now() - datetime.timedelta(minutes=1)
        )
        self.migrate(self.CONSTRAINT)
        for doc in (oldest, later, alone):
            doc.refresh_from_db()
        self.assertEqual(
            (oldest.appeal_copy_key, later.appeal_copy_key, alone.appeal_copy_key),
            (key, "", "b" * 64),
        )
        with self.assertRaises(IntegrityError):
            stored("a" * 64, hashed_email=hashed, appeal_copy_key=key)

    def test_with_no_duplicates_it_changes_nothing(self):
        self.migrate(self.BEFORE)
        hashed = Denial.get_hashed_email(EMAIL)
        rows = [
            stored(digest, hashed_email=hashed, appeal_copy_key=digest)
            for digest in ("a" * 64, "b" * 64)
        ]
        before = list(PolicyDocument.objects.order_by("pk").values())
        self.migrate(self.CONSTRAINT)
        self.assertEqual(list(PolicyDocument.objects.order_by("pk").values()), before)
        self.assertEqual(len(rows), 2)

