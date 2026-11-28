"""An appeal's plan file the object store does not hold is said, and kept.

The appeal's plan documents step stores each file through every backend of
the storage, and the save passes when any one takes it. The pods' own disks
empty on restart, so a file only they hold is as good as lost. The upload
still goes through; staff are told: an error line, a day's count for the
staff summary, and a reliability event with the row's id and nothing else.
A store that cannot answer is counted apart, with an event of its own
kind, never as missing. The nightly
file check (shared_file_check) also looks for the plan files of recent
appeals, and counts them.
"""

import datetime
from unittest.mock import patch

from django.core.files.storage import InMemoryStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from fighthealthinsurance import shared_file_check
from fighthealthinsurance.common_view_logic import DenialCreatorHelper
from fighthealthinsurance.models import (
    Denial,
    PlanDocuments,
    SharedPlanDocumentsDay,
)
from tests.plan_text_samples import PLAN_TEXT

Day = SharedPlanDocumentsDay
EMAIL = "mary.mahoney@example.com"
EVENT = "fighthealthinsurance.reliability_events.capture_reliability_event"
OBJECT_STORE_SET = dict(
    MINIO_STORAGE_ENDPOINT="store.example:9000",
    MINIO_STORAGE_ACCESS_KEY="key-for-tests",
    MINIO_STORAGE_SECRET_KEY="secret-for-tests",
    MINIO_STORAGE_MEDIA_BUCKET_NAME="files",
)


def _storage():
    return PlanDocuments._meta.get_field("plan_document_enc").storage


def _count(name):
    row = Day.objects.filter(day=timezone.now().date(), name=name).first()
    return row.count if row else 0


class _AppealTest(TransactionTestCase):
    """An appeal, and a bucket (an in-memory store, which is no filesystem,
    so an object store to storage_health.placement) added to the storage."""

    with_bucket = True

    def setUp(self):
        self.disks = list(_storage().backends)
        self.bucket = InMemoryStorage()
        backends = [*self.disks, self.bucket] if self.with_bucket else self.disks
        patcher = patch.object(_storage(), "backends", backends)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.denial = Denial.objects.create(
            denial_text="Your claim has been denied.",
            hashed_email=Denial.get_hashed_email(EMAIL),
        )

    def tearDown(self):
        for row in PlanDocuments.objects.all():
            if row.plan_document_enc:
                row.plan_document_enc.delete(save=False)

    def upload(self, *contents):
        files = [
            SimpleUploadedFile(f"plan{n}.txt", content)
            for n, content in enumerate(contents or (PLAN_TEXT.encode(),))
        ]
        return DenialCreatorHelper._add_plan_documents(self.denial, files)

    def on_a_disk(self, row):
        return any(disk.exists(row.plan_document_enc.name) for disk in self.disks)


class AFileTheBucketDidNotTakeTest(_AppealTest):
    def test_the_upload_is_kept_and_staff_are_told(self):
        with patch.object(self.bucket, "save", side_effect=OSError("down")), patch(
            EVENT
        ) as event, patch(
            "fighthealthinsurance.shared_plan_documents.logger.error"
        ) as error:
            self.assertEqual(self.upload(), 1)
        (row,) = PlanDocuments.objects.all()
        self.assertTrue(self.on_a_disk(row))
        self.assertFalse(self.bucket.exists(row.plan_document_enc.name))
        self.assertEqual(_count(Day.NO_BUCKET_APPEAL_PLAN), 1)
        event.assert_called_once_with(
            "appeal_plan_file_no_bucket_copy", plan_document_id=row.pk
        )
        error.assert_called_once()

    def test_what_staff_are_told_names_no_file(self):
        with patch.object(self.bucket, "save", side_effect=OSError("down")), patch(
            EVENT
        ) as event, patch(
            "fighthealthinsurance.shared_plan_documents.logger.error"
        ) as error:
            self.upload()
        (row,) = PlanDocuments.objects.all()
        said = f"{error.call_args} {event.call_args}"
        for private in ("plan0", ".txt", row.plan_document_enc.name, EMAIL):
            self.assertNotIn(private, said)

    def test_each_file_the_bucket_lacks_is_counted(self):
        with patch.object(self.bucket, "save", side_effect=OSError("down")), patch(
            EVENT
        ), patch("fighthealthinsurance.shared_plan_documents.logger.error"):
            self.assertEqual(self.upload(b"one " * 50, b"two " * 50), 2)
        self.assertEqual(_count(Day.NO_BUCKET_APPEAL_PLAN), 2)

    def test_a_file_the_bucket_holds_is_quiet(self):
        with patch(EVENT) as event:
            self.assertEqual(self.upload(), 1)
        (row,) = PlanDocuments.objects.all()
        self.assertTrue(self.bucket.exists(row.plan_document_enc.name))
        self.assertEqual(_count(Day.NO_BUCKET_APPEAL_PLAN), 0)
        self.assertEqual(_count(Day.BUCKET_UNKNOWN_APPEAL_PLAN), 0)
        event.assert_not_called()


class ABucketThatCannotSayTest(_AppealTest):
    def test_it_is_counted_apart_and_never_as_missing(self):
        from fighthealthinsurance import storage_health

        def cannot_say(backend, name):
            raise OSError("down")

        with patch.object(storage_health, "_has_copy", cannot_say), patch(
            EVENT
        ) as event:
            self.assertEqual(self.upload(), 1)
        self.assertEqual(_count(Day.BUCKET_UNKNOWN_APPEAL_PLAN), 1)
        self.assertEqual(_count(Day.NO_BUCKET_APPEAL_PLAN), 0)
        (row,) = PlanDocuments.objects.all()
        event.assert_called_once_with(
            "appeal_plan_file_bucket_copy_unknown", plan_document_id=row.pk
        )

    def test_a_store_that_is_down_for_the_save_and_the_check_is_said(self):
        from fighthealthinsurance import storage_health

        def cannot_say(backend, name):
            raise OSError("down")

        with patch.object(
            self.bucket, "save", side_effect=OSError("down")
        ), patch.object(storage_health, "_has_copy", cannot_say), patch(EVENT) as event:
            self.assertEqual(self.upload(), 1)
        (row,) = PlanDocuments.objects.all()
        self.assertTrue(self.on_a_disk(row))
        event.assert_called_once_with(
            "appeal_plan_file_bucket_copy_unknown", plan_document_id=row.pk
        )
        self.assertNotIn(row.plan_document_enc.name, str(event.call_args))

    def test_a_bucket_that_stalls_holds_the_upload_no_longer_than_its_bound(self):
        import threading
        import time

        from fighthealthinsurance import storage_health

        release = threading.Event()
        self.addCleanup(release.set)

        def stall(backend, name):
            release.wait(30)
            return True

        with patch.object(storage_health, "EXISTS_TIMEOUT_S", 0.2), patch.object(
            storage_health, "_has_copy", stall
        ), patch(EVENT) as event:
            started = time.monotonic()
            self.assertEqual(self.upload(), 1)
            took = time.monotonic() - started
        self.assertLess(took, 5)
        self.assertEqual(_count(Day.BUCKET_UNKNOWN_APPEAL_PLAN), 1)
        self.assertEqual(
            event.call_args.args, ("appeal_plan_file_bucket_copy_unknown",)
        )

    def test_a_check_that_breaks_never_fails_the_upload(self):
        with patch(
            "fighthealthinsurance.storage_health.bucket_copy_state",
            side_effect=RuntimeError,
        ), patch(EVENT) as event:
            self.assertEqual(self.upload(), 1)
        self.assertEqual(PlanDocuments.objects.count(), 1)
        event.assert_not_called()


class WithNoObjectStoreTest(_AppealTest):
    with_bucket = False

    def test_a_setup_that_has_none_is_quiet(self):
        with patch(EVENT) as event:
            self.assertEqual(self.upload(), 1)
        self.assertEqual(_count(Day.NO_BUCKET_APPEAL_PLAN), 0)
        event.assert_not_called()

    @override_settings(**OBJECT_STORE_SET)
    def test_one_that_is_set_up_but_not_running_is_said(self):
        with patch(EVENT) as event, patch(
            "fighthealthinsurance.shared_plan_documents.logger.error"
        ):
            self.assertEqual(self.upload(), 1)
        self.assertEqual(_count(Day.NO_BUCKET_APPEAL_PLAN), 1)
        event.assert_called_once()


class TheNightlyCheckCountsAppealPlanFilesTest(_AppealTest):
    def counts(self):
        return shared_file_check.check_shared_files()

    def test_a_file_the_bucket_holds_is_whole(self):
        self.upload()
        counts = self.counts()
        self.assertEqual(counts[Day.FILE_CHECK_APPEAL_WHOLE], 1)
        self.assertEqual(sum(counts.values()), 1)

    def test_a_file_the_bucket_lacks_is_missing(self):
        with patch.object(self.bucket, "save", side_effect=OSError("down")), patch(
            EVENT
        ), patch("fighthealthinsurance.shared_plan_documents.logger.error"):
            self.upload()
        self.assertEqual(self.counts()[Day.FILE_CHECK_APPEAL_MISSING], 1)

    def test_a_cut_copy_is_cut_short(self):
        self.upload()
        (row,) = PlanDocuments.objects.all()
        name = row.plan_document_enc.name
        with self.bucket.open(name) as whole:
            cut = whole.read()[:-7]
        self.bucket.delete(name)
        from django.core.files.base import ContentFile

        self.bucket.save(name, ContentFile(cut))
        self.assertEqual(self.counts()[Day.FILE_CHECK_APPEAL_CUT_SHORT], 1)

    def test_a_bucket_that_cannot_answer_is_unknown(self):
        self.upload()
        with patch.object(self.bucket, "exists", side_effect=OSError("down")):
            self.assertEqual(self.counts()[Day.FILE_CHECK_APPEAL_UNKNOWN], 1)

    def test_an_older_appeals_files_are_left_out(self):
        self.upload()
        old = timezone.now().date() - datetime.timedelta(
            days=shared_file_check.APPEAL_FILE_DAYS + 1
        )
        Denial.objects.filter(pk=self.denial.pk).update(date=old)
        self.assertEqual(sum(self.counts().values()), 0)

    def test_files_past_the_bound_are_said_not_checked(self):
        self.upload(b"one " * 50, b"two " * 50, b"three " * 50)
        with patch.object(shared_file_check, "MAX_FILES", 2):
            counts = self.counts()
        self.assertEqual(
            (
                counts[Day.FILE_CHECK_APPEAL_WHOLE],
                counts[Day.FILE_CHECK_APPEAL_NOT_CHECKED],
            ),
            (2, 1),
        )

    def test_out_of_time_every_file_is_said_not_checked(self):
        self.upload(b"one " * 50, b"two " * 50)
        with patch.object(shared_file_check, "MAX_SECONDS", 0):
            counts = self.counts()
        self.assertEqual(counts[Day.FILE_CHECK_APPEAL_NOT_CHECKED], 2)

    def test_the_days_counts_are_kept_and_name_nothing(self):
        self.upload()
        today = timezone.now().date()
        self.assertTrue(shared_file_check.run_file_check_if_due(today))
        self.assertEqual(
            Day.objects.get(day=today, name=Day.FILE_CHECK_APPEAL_WHOLE).count, 1
        )
        for name, count in self.counts().items():
            self.assertIn(name, (*Day.FILE_CHECK_COUNTS, *Day.FILE_CHECK_APPEAL_COUNTS))
            self.assertIsInstance(count, int)

    def test_it_changes_no_row(self):
        self.upload()
        before = list(PlanDocuments.objects.values())
        self.counts()
        self.assertEqual(list(PlanDocuments.objects.values()), before)
