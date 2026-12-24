"""An appeal's plan file the object store does not hold is said, and kept.

The appeal's plan documents step stores each file through every backend of
the storage, and the save passes when any one takes it. The pods' own disks
empty on restart, so a file only they hold is as good as lost. The upload
still goes through; staff are told: an error line, a day's count for the
staff summary, and a reliability event with the row's id and nothing else.
A store that cannot answer is counted apart, with an event of its own
kind, never as missing. All of it happens after the upload's transaction
commits, on slots of its own, so it can neither undo the upload nor slow a
shared file's save. The nightly
file check (shared_file_check) also looks for the plan files of recent
appeals, and counts them.
"""

import datetime
from unittest.mock import patch

import threading
import time

import sentry_sdk
from django.core.files.storage import InMemoryStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.utils import timezone
from loguru import logger

from fighthealthinsurance import (
    bucket_copy_repair,
    shared_file_check,
    storage_health,
)
from fighthealthinsurance.common_view_logic import DenialCreatorHelper
from fighthealthinsurance.log_tags import file_tag
from fighthealthinsurance.models import (
    Denial,
    PlanDocuments,
    PolicyDocument,
    SharedPlanDocumentsDay,
)
from fighthealthinsurance.shared_plan_documents import save_shared_documents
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
        for doc in PolicyDocument.objects.all():
            if doc.document_enc:
                doc.document_enc.delete(save=False)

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
            "fighthealthinsurance.shared_plan_documents.logger.warning"
        ) as warning:
            self.assertEqual(self.upload(), 1)
        (row,) = PlanDocuments.objects.all()
        self.assertTrue(self.on_a_disk(row))
        self.assertFalse(self.bucket.exists(row.plan_document_enc.name))
        self.assertEqual(_count(Day.NO_BUCKET_APPEAL_PLAN), 1)
        event.assert_called_once_with(
            "appeal_plan_file_no_bucket_copy",
            plan_document_id=row.pk,
            files=1,
            reason="write_failed",
        )
        # A warning, not an error: the event is the one alert.
        said = [str(call.args[0]) for call in warning.call_args_list]
        self.assertIn(
            f"1 appeal plan file(s) have no bucket copy, the first {row.pk}", said
        )

    def test_what_staff_are_told_names_no_file(self):
        # Every log line of the call and the event as it would be sent.
        for cannot_say in (False, True):
            with self.subTest(cannot_say=cannot_say):
                PlanDocuments.objects.all().delete()
                lines, levels, events = [], [], []

                def keep(message):
                    lines.append(str(message))
                    levels.append(message.record["level"].no)

                sink = logger.add(keep, level=0)
                self.addCleanup(lambda: logger.remove(sink) if sink else None)
                # No integrations: setting them up changes the loggers for
                # every test after this one.
                client = sentry_sdk.Client(
                    dsn="https://key@sentry.invalid/1",
                    default_integrations=False,
                    auto_enabling_integrations=False,
                    before_send=lambda event, hint: events.append(event),
                )
                self.addCleanup(client.close)
                self.assertFalse(sentry_sdk.get_client().is_active())
                checks = [
                    patch.object(self.bucket, "save", side_effect=OSError("down"))
                ]
                if cannot_say:
                    checks.append(
                        patch.object(
                            storage_health, "_has_copy", side_effect=OSError("down")
                        )
                    )
                with sentry_sdk.new_scope() as scope:
                    scope.set_client(client)
                    for check in checks:
                        check.start()
                    try:
                        self.upload()
                    finally:
                        for check in checks:
                            check.stop()
                logger.remove(sink)
                sink = None
                # The client lived in a scope of its own, now gone.
                self.assertFalse(sentry_sdk.get_client().is_active())
                (row,) = PlanDocuments.objects.all()
                # Error lines may reach the client as events of their own.
                # One loss, one alert: the event, and no line at error level,
                # which would be an event of its own.
                self.assertLess(max(levels), logger.level("ERROR").no)
                (event,) = events
                self.assertEqual(
                    event["contexts"]["reliability"],
                    {"plan_document_id": row.pk, "files": 1}
                    | ({} if cannot_say else {"reason": "write_failed"}),
                )
                said = "\n".join(lines) + repr(events)
                self.assertIn(f"the first {row.pk}", said)
                for private in (
                    "plan0",
                    ".txt",
                    row.plan_document_enc.name,
                    EMAIL,
                    self.denial.hashed_email,
                ):
                    self.assertNotIn(private, said)

    def test_an_upload_of_many_files_is_one_event_with_the_first_id(self):
        with patch.object(self.bucket, "save", side_effect=OSError("down")), patch(
            EVENT
        ) as event:
            self.assertEqual(self.upload(*(b"%d " % n * 50 for n in range(10))), 10)
        first = PlanDocuments.objects.order_by("pk").first()
        self.assertEqual(_count(Day.NO_BUCKET_APPEAL_PLAN), 10)
        event.assert_called_once_with(
            "appeal_plan_file_no_bucket_copy",
            plan_document_id=first.pk,
            files=10,
            reason="write_failed",
        )

    def test_each_file_the_bucket_lacks_is_counted(self):
        with patch.object(self.bucket, "save", side_effect=OSError("down")), patch(
            EVENT
        ), patch("fighthealthinsurance.shared_plan_documents.logger.warning"):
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


def _repair_now(files, report):
    """repair_in_background on the calling thread, with no waits: the thread
    itself would use a database connection of its own."""
    bucket_copy_repair.repair(files, report, (0, 0))
    return True


class AFileTheBucketMissedIsPutThereTest(_AppealTest):
    def setUp(self):
        super().setUp()
        for patcher in (
            patch.object(bucket_copy_repair, "repair_in_background", _repair_now),
            # It would close the test's own connection.
            patch.object(bucket_copy_repair.connections, "close_all"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def failing_saves(self, times, then=None):
        save = self.bucket.save
        left = [times]

        def flaky(name, content, max_length=None):
            if left[0] > 0:
                left[0] -= 1
                raise OSError("down")
            if then:
                then()
            return save(name, content, max_length=max_length)

        return patch.object(self.bucket, "save", flaky)

    def test_the_bucket_gets_the_same_bytes_and_no_one_is_told(self):
        with self.failing_saves(1), patch(EVENT) as event:
            self.upload()
        (row,) = PlanDocuments.objects.all()
        name = row.plan_document_enc.name
        with self.bucket.open(name) as copy, self.disks[0].open(name) as original:
            self.assertEqual(copy.read(), original.read())
        event.assert_not_called()
        self.assertEqual(_count(Day.NO_BUCKET_APPEAL_PLAN), 0)

    def test_a_later_try_can_be_the_one_that_works(self):
        with self.failing_saves(2), patch(EVENT) as event:
            self.upload()
        (row,) = PlanDocuments.objects.all()
        self.assertTrue(self.bucket.exists(row.plan_document_enc.name))
        event.assert_not_called()

    def test_staff_are_told_once_when_every_try_fails(self):
        with self.failing_saves(100), patch(EVENT) as event:
            self.upload()
        event.assert_called_once()
        self.assertEqual(_count(Day.NO_BUCKET_APPEAL_PLAN), 1)

    def test_a_file_deleted_before_the_try_is_not_put_back(self):
        storage = _storage()
        reconnect = storage.reconnect

        def delete_then_reconnect():
            PlanDocuments.objects.all().delete()
            reconnect()

        with self.failing_saves(1), patch.object(
            storage, "reconnect", delete_then_reconnect
        ), patch(EVENT) as event:
            self.upload()
        self.assertEqual(self.bucket.listdir("")[1], [])
        event.assert_not_called()

    def test_a_file_deleted_during_the_try_is_removed_again(self):
        with self.failing_saves(
            1, then=lambda: PlanDocuments.objects.all().delete()
        ), patch(EVENT) as event:
            self.upload()
        self.assertEqual(self.bucket.listdir("")[1], [])
        event.assert_not_called()


    def test_a_deleted_files_copy_that_could_not_be_removed_is_tried_again(self):
        delete = self.bucket.delete
        failures = [OSError("down")]

        def flaky_delete(name):
            if failures:
                raise failures.pop()
            delete(name)

        with self.failing_saves(
            1, then=lambda: PlanDocuments.objects.all().delete()
        ), patch.object(self.bucket, "delete", flaky_delete):
            self.upload()
        self.assertEqual(failures, [])
        self.assertEqual(self.bucket.listdir("")[1], [])


    def test_staff_are_told_of_a_deleted_files_copy_that_cannot_be_removed(self):
        with self.failing_saves(
            1, then=lambda: PlanDocuments.objects.all().delete()
        ), patch.object(self.bucket, "delete", side_effect=OSError("down")), patch(
            EVENT
        ) as event:
            self.upload()
        event.assert_called_once()
        (name,) = self.bucket.listdir("")[1]
        self.assertEqual(event.call_args.args, ("appeal_plan_file_deleted_copy_left",))
        self.assertEqual(event.call_args.kwargs["file"], file_tag(name))
        self.assertNotIn(name, str(event.call_args))


    def test_a_disk_that_cannot_be_read_leaves_the_next_one_to_try(self):
        with self.failing_saves(1), patch.object(
            self.disks[0], "open", side_effect=OSError("bad disk")
        ):
            self.upload()
        (row,) = PlanDocuments.objects.all()
        self.assertTrue(self.bucket.exists(row.plan_document_enc.name))

    def test_staff_are_told_even_when_the_rows_cannot_be_looked_up(self):
        with self.failing_saves(100), patch.object(
            bucket_copy_repair, "still_kept", side_effect=RuntimeError
        ), patch(EVENT) as event:
            self.upload()
        event.assert_called_once()
        self.assertEqual(event.call_args.args, ("appeal_plan_file_no_bucket_copy",))


class TheRepairThreadTest(SimpleTestCase):
    @override_settings(BUCKET_COPY_RETRY_DELAYS_S=())
    def test_it_is_off_with_no_delays(self):
        self.assertFalse(
            bucket_copy_repair.repair_in_background([(1, "a")], lambda left: None)
        )

    @override_settings(BUCKET_COPY_RETRY_DELAYS_S=(0,))
    def test_it_reports_what_is_left_from_its_own_thread(self):
        told = []
        done = threading.Event()

        def report(left):
            told.append((left, threading.current_thread().name))
            done.set()

        with patch.object(bucket_copy_repair, "_settled", lambda pk, name: pk == 1):
            self.assertTrue(
                bucket_copy_repair.repair_in_background([(1, "a"), (2, "b")], report)
            )
            self.assertTrue(done.wait(10))
        self.assertEqual(told, [([(2, "b")], "bucket-copy-repair")])

    @override_settings(BUCKET_COPY_RETRY_DELAYS_S=(0,))
    def test_a_thread_that_cannot_start_gives_its_slot_back(self):
        with patch.object(threading.Thread, "start", side_effect=RuntimeError):
            for _ in range(bucket_copy_repair.MAX_REPAIRS + 1):
                self.assertFalse(
                    bucket_copy_repair.repair_in_background([(1, "a")], print)
                )
        self.assertTrue(bucket_copy_repair._slots.acquire(blocking=False))
        bucket_copy_repair._slots.release()


class ABucketThatCannotSayTest(_AppealTest):
    def test_it_is_counted_apart_and_never_as_missing(self):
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
            "appeal_plan_file_bucket_copy_unknown", plan_document_id=row.pk, files=1
        )

    def test_a_store_that_is_down_for_the_save_and_the_check_is_said(self):
        def cannot_say(backend, name):
            raise OSError("down")

        with patch.object(
            self.bucket, "save", side_effect=OSError("down")
        ), patch.object(storage_health, "_has_copy", cannot_say), patch(EVENT) as event:
            self.assertEqual(self.upload(), 1)
        (row,) = PlanDocuments.objects.all()
        self.assertTrue(self.on_a_disk(row))
        event.assert_called_once_with(
            "appeal_plan_file_bucket_copy_unknown", plan_document_id=row.pk, files=1
        )
        self.assertNotIn(row.plan_document_enc.name, str(event.call_args))

    def test_once_it_cannot_say_the_rest_of_the_upload_is_not_asked_about(self):
        asked = []

        def cannot_say(backend, name):
            asked.append(name)
            raise OSError("down")

        with patch.object(storage_health, "_has_copy", cannot_say), patch(
            EVENT
        ) as event:
            self.assertEqual(self.upload(*(b"%d " % n * 50 for n in range(10))), 10)
        first = PlanDocuments.objects.order_by("pk").first()
        self.assertEqual(len(asked), 1)
        self.assertEqual(_count(Day.BUCKET_UNKNOWN_APPEAL_PLAN), 10)
        self.assertEqual(_count(Day.NO_BUCKET_APPEAL_PLAN), 0)
        event.assert_called_once_with(
            "appeal_plan_file_bucket_copy_unknown",
            plan_document_id=first.pk,
            files=10,
        )

    def test_a_whole_upload_shares_one_time_budget(self):
        # Each look answers just inside the budget; ten must not take ten.
        has_copy = storage_health._has_copy

        def slow(backend, name):
            time.sleep(0.3)
            return has_copy(backend, name)

        # Unbounded, ten looks at 0.3 s are 3 s.
        with patch.object(storage_health, "EXISTS_TIMEOUT_S", 0.4), patch.object(
            storage_health, "_has_copy", slow
        ), patch(EVENT):
            self.upload()
            started = time.monotonic()
            self.assertEqual(self.upload(*(b"%d " % n * 50 for n in range(10))), 10)
            took = time.monotonic() - started
        self.assertLess(took, 2.0)
        self.assertGreater(_count(Day.BUCKET_UNKNOWN_APPEAL_PLAN), 7)

    def test_a_bucket_that_stalls_holds_the_upload_no_longer_than_its_bound(self):
        release = threading.Event()
        self.addCleanup(release.set)

        def stall(*args, **kwargs):
            release.wait(30)
            return True

        # A disk that stalls when looked at must cost the check nothing.
        with patch.object(storage_health, "EXISTS_TIMEOUT_S", 0.2), patch.object(
            storage_health, "_has_copy", stall
        ), patch.object(storage_health, "placement", stall), patch.object(
            storage_health, "_probe", stall
        ), patch(
            EVENT
        ) as event:
            self.upload()
            started = time.monotonic()
            self.assertEqual(
                storage_health.bucket_copy_state("any-name"),
                storage_health.COPY_UNKNOWN,
            )
            took = time.monotonic() - started
        # A stalled look at a disk would be 3 s or more.
        self.assertLess(took, 2.0)
        self.assertEqual(_count(Day.BUCKET_UNKNOWN_APPEAL_PLAN), 1)
        self.assertEqual(
            event.call_args.args, ("appeal_plan_file_bucket_copy_unknown",)
        )

    def test_its_checks_take_no_slot_from_a_shared_files_check(self):
        release = threading.Event()
        self.addCleanup(release.set)
        has_copy = storage_health._has_copy

        def stall_for_appeals(backend, name):
            if name == "stuck":
                release.wait(30)
            return has_copy(backend, name)

        (shared,) = save_shared_documents(
            [SimpleUploadedFile("plan.txt", PLAN_TEXT.encode())],
            source=PolicyDocument.SOURCE_SHARED,
            details={},
            hashed_email=Denial.get_hashed_email(EMAIL),
        )
        with patch.object(storage_health, "EXISTS_TIMEOUT_S", 0.2), patch.object(
            storage_health, "_has_copy", stall_for_appeals
        ):
            for _ in range(storage_health.COPY_STATE_PROBES_PER_BACKEND):
                self.assertEqual(
                    storage_health.bucket_copy_state("stuck"),
                    storage_health.COPY_UNKNOWN,
                )
            # Every slot of its own is held: the next says so with no wait,
            # though it has 10 s to wait in.
            started = time.monotonic()
            self.assertEqual(
                storage_health.bucket_copy_state("stuck", seconds=10.0),
                storage_health.COPY_UNKNOWN,
            )
            waited = time.monotonic() - started
            self.assertTrue(storage_health.has_bucket_copy(shared.document_enc.name))
        self.assertLess(waited, 2.0)

    def test_a_thread_that_cannot_start_gives_its_slot_back(self):
        with patch.object(threading.Thread, "start", side_effect=RuntimeError):
            for _ in range(storage_health.COPY_STATE_PROBES_PER_BACKEND + 1):
                self.assertEqual(
                    storage_health.bucket_copy_state("any-name"),
                    storage_health.COPY_UNKNOWN,
                )
        self.assertEqual(
            storage_health.bucket_copy_state("any-name"), storage_health.COPY_MISSING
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

    def test_a_setup_that_has_none_is_quiet_and_looks_at_nothing(self):
        with patch(EVENT) as event, patch.object(
            storage_health, "_probe", side_effect=AssertionError
        ), patch.object(storage_health, "placement", side_effect=AssertionError):
            self.assertEqual(self.upload(), 1)
            self.assertEqual(
                storage_health.bucket_copy_state("any-name"),
                storage_health.NO_OBJECT_STORE,
            )
        self.assertEqual(_count(Day.NO_BUCKET_APPEAL_PLAN), 0)
        event.assert_not_called()

    @override_settings(**OBJECT_STORE_SET)
    def test_one_that_is_set_up_but_not_running_is_said(self):
        with patch(EVENT) as event, patch(
            "fighthealthinsurance.shared_plan_documents.logger.warning"
        ):
            self.assertEqual(self.upload(), 1)
        self.assertEqual(_count(Day.NO_BUCKET_APPEAL_PLAN), 1)
        event.assert_called_once()
        self.assertEqual(event.call_args.kwargs["reason"], "not_connected")


class TheCheckWaitsForTheUploadsCommitTest(_AppealTest):
    """Through the step's own caller, which holds one transaction."""

    def intake(self):
        DenialCreatorHelper._update_denial(
            self.denial,
            health_history="Asthma since childhood.",
            plan_documents=[SimpleUploadedFile("plan0.txt", PLAN_TEXT.encode())],
        )

    def test_a_count_whose_sql_fails_undoes_nothing(self):
        seen = []

        def broken(*args, **kwargs):
            seen.append(connection.in_atomic_block)
            with connection.cursor() as cursor:
                cursor.execute("SELECT * FROM no_such_table_for_tests")

        with patch.object(self.bucket, "save", side_effect=OSError("down")), patch(
            EVENT
        ) as event, patch.object(Day.objects, "get_or_create", broken), patch(
            "fighthealthinsurance.shared_plan_documents.logger.warning"
        ):
            self.intake()
        # The count ran, outside the upload's transaction, and failed alone.
        self.assertEqual(seen, [False])
        self.assertEqual(PlanDocuments.objects.filter(denial=self.denial).count(), 1)
        self.denial.refresh_from_db()
        self.assertEqual(self.denial.health_history, "Asthma since childhood.")
        event.assert_called_once()

    def test_nothing_is_checked_before_the_commit(self):
        states = []

        def state(name, storage=None, seconds=None):
            states.append(connection.in_atomic_block)
            return storage_health.COPY_HELD

        with patch.object(storage_health, "bucket_copy_state", state):
            self.intake()
        self.assertEqual(states, [False])

    def test_a_check_that_raises_stays_out_of_the_step_and_other_hooks_run(self):
        from django.db import transaction

        ran = []
        with patch(
            "fighthealthinsurance.shared_plan_documents.note_appeal_plan_file_copies",
            side_effect=RuntimeError("broken"),
        ) as check, patch("django.db.backends.base.base.logger.error"):
            with transaction.atomic():
                self.intake()
                transaction.on_commit(lambda: ran.append(True))
        check.assert_called_once()
        self.assertEqual(ran, [True])
        self.assertEqual(PlanDocuments.objects.filter(denial=self.denial).count(), 1)

    def test_an_upload_that_rolls_back_says_nothing(self):
        from django.db import transaction

        with patch.object(self.bucket, "save", side_effect=OSError("down")), patch(
            EVENT
        ) as event:
            with self.assertRaises(RuntimeError), transaction.atomic():
                self.upload()
                raise RuntimeError("the rest of the step failed")
        self.assertEqual(_count(Day.NO_BUCKET_APPEAL_PLAN), 0)
        event.assert_not_called()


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
        ), patch("fighthealthinsurance.shared_plan_documents.logger.warning"):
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

    def test_shared_and_appeal_files_share_one_listing(self):
        self.upload(b"one " * 50, b"two " * 50)
        save_shared_documents(
            [SimpleUploadedFile("plan.txt", PLAN_TEXT.encode())],
            source=PolicyDocument.SOURCE_SHARED,
            details={},
            hashed_email=Denial.get_hashed_email(EMAIL),
        )
        with patch.object(
            storage_health, "stored_sizes", wraps=storage_health.stored_sizes
        ) as listing:
            counts = self.counts()
        self.assertEqual(
            (
                listing.call_count,
                counts[Day.FILE_CHECK_WHOLE],
                counts[Day.FILE_CHECK_APPEAL_WHOLE],
            ),
            (1, 1, 2),
        )

    def test_a_stalled_listing_leaves_the_appeal_files_unknown(self):
        self.upload(b"one " * 50, b"two " * 50)
        release = threading.Event()
        self.addCleanup(release.set)
        with patch.object(shared_file_check, "MAX_SECONDS", 0.2), patch.object(
            storage_health, "stored_sizes", lambda backend, names: release.wait(30)
        ):
            counts = self.counts()
        self.assertEqual(counts[Day.FILE_CHECK_APPEAL_UNKNOWN], 2)

    def test_the_stores_share_the_checks_time(self):
        release = threading.Event()
        self.addCleanup(release.set)
        looked = []

        def stall(backend, names):
            looked.append(backend)
            release.wait(30)

        stores = [InMemoryStorage(), InMemoryStorage()]
        with patch.object(shared_file_check, "MAX_SECONDS", 1.0), patch.object(
            storage_health, "stored_sizes", stall
        ):
            started = time.monotonic()
            listings = shared_file_check._list_stores(stores, ["any-name"], started)
            took = time.monotonic() - started
        self.assertEqual(listings, [None, None])
        self.assertEqual(looked, stores[:1])
        # Two stores at a second each would be two.
        self.assertLess(took, 1.8)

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

    def test_shared_files_come_first_under_one_limit(self):
        save_shared_documents(
            [
                SimpleUploadedFile(f"shared{n}.txt", PLAN_TEXT.encode() + b" " * n)
                for n in range(2)
            ],
            source=PolicyDocument.SOURCE_SHARED,
            details={},
            hashed_email=Denial.get_hashed_email(EMAIL),
        )
        self.upload(b"one " * 50, b"two " * 50)
        found = {}
        for limit in (1, 2, 3, 4):
            with patch.object(shared_file_check, "MAX_FILES", limit):
                counts = self.counts()
            found[limit] = (
                counts[Day.FILE_CHECK_WHOLE],
                counts[Day.FILE_CHECK_NOT_CHECKED],
                counts[Day.FILE_CHECK_APPEAL_WHOLE],
                counts[Day.FILE_CHECK_APPEAL_NOT_CHECKED],
            )
        self.assertEqual(
            found,
            {1: (1, 1, 0, 2), 2: (2, 0, 0, 2), 3: (2, 0, 1, 1), 4: (2, 0, 2, 0)},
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
