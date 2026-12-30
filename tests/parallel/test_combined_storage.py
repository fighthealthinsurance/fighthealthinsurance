"""Tests for fighthealthinsurance.combined_storage.CombinedStorage.

CombinedStorage wraps multiple Django Storage backends, trying each in turn on
open / url / exists, and acting on all of them on save and delete.
This test suite exercises the failover semantics with MagicMock-backed
`Storage` instances, plus temporary-directory backends for delete.
"""

import os
import tempfile
import threading
from unittest import TestCase
from unittest.mock import MagicMock, call, patch

from django.core.files.base import ContentFile, File
from django.core.files.storage import FileSystemStorage, Storage

from fighthealthinsurance.combined_storage import (
    NAME_TOKEN_LENGTH,
    CombinedStorage,
    unique_name,
)
from fighthealthinsurance.log_tags import file_tag


def _make_storage() -> MagicMock:
    """Build a `Storage` mock with the methods CombinedStorage calls."""
    return MagicMock(spec=Storage)


def _make_file() -> File:
    """Return a concrete `File` instance acceptable to CombinedStorage.open."""
    return File(ContentFile(b"hello"), name="hello.txt")


class TestCombinedStorageInit(TestCase):
    def test_init_filters_out_none_backends(self):
        backend = _make_storage()
        storage = CombinedStorage(None, backend, None)
        self.assertEqual(storage.backends, [backend])

    def test_init_preserves_order(self):
        # Order matters: it defines failover order for every other method.
        a = _make_storage()
        b = _make_storage()
        c = _make_storage()
        storage = CombinedStorage(a, b, c)
        self.assertEqual(storage.backends, [a, b, c])


class TestCombinedStorageReconnect(TestCase):
    """A backend that could not be set up at the start joins once it can be."""

    def _storage(self, connect, due=True):
        storage = CombinedStorage(_make_storage(), connect=connect)
        if due:
            storage._last_connect = float("-inf")
        return storage

    def test_a_backend_that_answers_joins_the_others_once(self):
        late = _make_storage()
        connect = MagicMock(return_value=late)
        storage = self._storage(connect)
        storage.reconnect()
        storage._last_connect = float("-inf")
        storage.reconnect()
        self.assertEqual((storage.backends[1:], connect.call_count), ([late], 1))

    def test_it_is_not_tried_before_a_try_is_due(self):
        connect = MagicMock(return_value=_make_storage())
        self._storage(connect, due=False).reconnect()
        connect.assert_not_called()

    def test_a_try_that_raises_is_tried_again_later(self):
        late = _make_storage()
        storage = self._storage(MagicMock(side_effect=[OSError("down"), late]))
        storage.reconnect()
        self.assertEqual(len(storage.backends), 1)
        storage._last_connect = float("-inf")
        storage.reconnect()
        self.assertEqual(storage.backends[1:], [late])

    def test_a_save_starts_a_try_without_waiting_for_it(self):
        release, tried, finished = (threading.Event() for _ in range(3))
        self.addCleanup(release.set)

        def slow_connect():
            tried.set()
            release.wait(5)
            finished.set()

        storage = self._storage(slow_connect)
        storage.backends[0].save.return_value = "a.txt"
        self.assertEqual(storage.save("a.txt", _make_file()), "a.txt")
        # Set by now if the save had waited for the connection.
        self.assertFalse(finished.is_set())
        self.assertTrue(tried.wait(10))

    def test_a_delete_reaches_a_backend_that_can_be_set_up_again(self):
        late = _make_storage()
        storage = self._storage(MagicMock(return_value=late))
        storage.delete("a.txt")
        late.delete.assert_called_once_with("a.txt")

    def test_a_delete_waits_for_a_try_under_way(self):
        late, trying, release = _make_storage(), threading.Event(), threading.Event()

        def connect():
            trying.set()
            release.wait(10)
            return late

        storage = self._storage(connect)
        storage._reconnect_in_background()
        self.assertTrue(trying.wait(10))
        timer = threading.Timer(0.2, release.set)
        timer.start()
        self.addCleanup(timer.join)
        storage.delete("a.txt")
        late.delete.assert_called_once_with("a.txt")

    def test_a_delete_that_a_missing_backend_skips_is_logged(self):
        storage = self._storage(MagicMock(return_value=None))
        with patch("fighthealthinsurance.combined_storage.logger.warning") as warning:
            storage.delete("a.txt")
        self.assertIn("is not deleted", warning.call_args.args[0])


class TestCombinedStorageOpen(TestCase):
    def test_open_returns_from_first_successful_backend(self):
        file_obj = _make_file()
        first = _make_storage()
        first.open.return_value = file_obj
        second = _make_storage()

        storage = CombinedStorage(first, second)
        result = storage.open("foo.txt", "rb")

        self.assertIs(result, file_obj)
        first.open.assert_called_once_with("foo.txt", mode="rb")
        second.open.assert_not_called()

    def test_open_falls_through_on_exception(self):
        file_obj = _make_file()
        first = _make_storage()
        first.open.side_effect = IOError("boom")
        second = _make_storage()
        second.open.return_value = file_obj

        storage = CombinedStorage(first, second)
        result = storage.open("foo.txt", "rb")

        self.assertIs(result, file_obj)
        first.open.assert_called_once_with("foo.txt", mode="rb")
        second.open.assert_called_once_with("foo.txt", mode="rb")

    def test_open_raises_last_error_when_all_fail(self):
        first = _make_storage()
        first.open.side_effect = IOError("first")
        second = _make_storage()
        last_error = RuntimeError("last")
        second.open.side_effect = last_error

        storage = CombinedStorage(first, second)
        with self.assertRaises(RuntimeError) as ctx:
            storage.open("foo.txt", "rb")
        self.assertIs(ctx.exception, last_error)

    def test_open_rejects_non_file_return(self):
        # open() has an internal assert that the backend's return value is a
        # File instance; a string return should trigger fallback, not leak
        # out a bogus object.
        bad = _make_storage()
        bad.open.return_value = "not-a-file"
        good = _make_storage()
        good.open.return_value = _make_file()

        storage = CombinedStorage(bad, good)
        result = storage.open("foo.txt")
        self.assertIsInstance(result, File)
        good.open.assert_called_once()


class TestCombinedStorageSave(TestCase):
    def test_save_returns_first_successful_name_and_replicates(self):
        """save() returns the name from the first successful backend and
        saves every other backend's copy under that same name."""
        first = _make_storage()
        first.save.return_value = "stored/foo.txt"
        second = _make_storage()
        second.save.return_value = "different/name-should-be-ignored.txt"

        content = ContentFile(b"payload")
        storage = CombinedStorage(first, second)
        result = storage.save("foo.txt", content)

        self.assertEqual(result, "stored/foo.txt")
        first.save.assert_called_once()
        second.save.assert_called_once_with(
            name="stored/foo.txt", content=content, max_length=None
        )

    def test_save_asks_the_first_backend_for_a_name_of_its_own(self):
        first = _make_storage()
        first.save.return_value = "stored/foo.txt"

        CombinedStorage(first).save("foo.txt", ContentFile(b"payload"))

        asked = first.save.call_args.kwargs["name"]
        self.assertRegex(asked, rf"^foo_[A-Za-z0-9]{{{NAME_TOKEN_LENGTH}}}\.txt$")

    def test_save_uses_the_next_backends_name_when_the_first_fails(self):
        first = _make_storage()
        first.save.side_effect = IOError("first down")
        second = _make_storage()
        second.save.return_value = "stored/foo.txt"
        third = _make_storage()
        third.save.return_value = "stored/foo.txt"

        storage = CombinedStorage(first, second, third)
        storage.save("foo.txt", ContentFile(b"payload"))

        self.assertEqual(third.save.call_args.kwargs["name"], "stored/foo.txt")

    def test_save_removes_a_copy_a_later_backend_stored_under_another_name(self):
        first = _make_storage()
        first.save.return_value = "SBC.pdf"
        second = _make_storage()
        second.save.return_value = "SBC_x1y2z3Q.pdf"

        storage = CombinedStorage(first, second)
        result = storage.save("SBC.pdf", ContentFile(b"plan"))

        self.assertEqual(result, "SBC.pdf")
        second.delete.assert_called_once_with("SBC_x1y2z3Q.pdf")
        first.delete.assert_not_called()

    def test_save_warning_tags_both_files_when_a_backend_picks_another_name(self):
        first = _make_storage()
        first.save.return_value = "SBC.pdf"
        second = _make_storage()
        second.save.return_value = "SBC_x1y2z3Q.pdf"

        storage = CombinedStorage(first, second)
        with patch("fighthealthinsurance.combined_storage.logger") as log:
            storage.save("SBC.pdf", ContentFile(b"plan"))

        message = log.warning.call_args.args[0]
        self.assertIn(file_tag("SBC.pdf"), message)
        self.assertIn(file_tag("SBC_x1y2z3Q.pdf"), message)
        self.assertNotIn("SBC", message)

    def test_save_carries_on_when_a_renamed_copy_cannot_be_removed(self):
        first = _make_storage()
        first.save.return_value = "SBC.pdf"
        second = _make_storage()
        second.save.return_value = "SBC_x1y2z3Q.pdf"
        second.delete.side_effect = PermissionError("read-only mount")
        third = _make_storage()
        third.save.return_value = "SBC.pdf"

        storage = CombinedStorage(first, second, third)
        with patch("fighthealthinsurance.combined_storage.logger") as log:
            result = storage.save("SBC.pdf", ContentFile(b"plan"))

        self.assertEqual(result, "SBC.pdf")
        third.save.assert_called_once()
        self.assertIn("PermissionError", log.warning.call_args.args[0])

    def test_save_continues_through_failures(self):
        first = _make_storage()
        first.save.side_effect = IOError("first down")
        second = _make_storage()
        second.save.return_value = "fallback/foo.txt"

        storage = CombinedStorage(first, second)
        result = storage.save("foo.txt", ContentFile(b"payload"))

        self.assertEqual(result, "fallback/foo.txt")
        first.save.assert_called_once()
        second.save.assert_called_once()

    def test_save_raises_when_all_backends_fail(self):
        """If every backend fails, save() raises an Exception that surfaces
        the underlying errors."""
        first = _make_storage()
        first.save.side_effect = IOError(28, "No space left on device", "/a/foo.txt")
        second = _make_storage()
        second.save.side_effect = IOError(5, "Input/output error", "/b/foo.txt")

        storage = CombinedStorage(first, second)
        with self.assertRaises(Exception) as ctx:
            storage.save("foo.txt", ContentFile(b"payload"))
        # The error message mentions the collected errors, without the file name.
        self.assertIn("OSError: Input/output error", str(ctx.exception))
        self.assertNotIn("foo.txt", str(ctx.exception))


class TestCombinedStorageDelete(TestCase):
    def test_delete_calls_every_backend(self):
        first = _make_storage()
        first.delete.return_value = None
        second = _make_storage()

        storage = CombinedStorage(first, second)
        storage.delete("foo.txt")

        first.delete.assert_called_once_with("foo.txt")
        second.delete.assert_called_once_with("foo.txt")

    def test_delete_continues_past_a_backend_without_the_file(self):
        first = _make_storage()
        first.delete.side_effect = FileNotFoundError("foo.txt")
        second = _make_storage()

        storage = CombinedStorage(first, second)
        storage.delete("foo.txt")

        second.delete.assert_called_once_with("foo.txt")

    def test_delete_does_not_raise_when_another_backend_deletes_the_file(self):
        first = _make_storage()
        first.delete.side_effect = PermissionError("read-only mount")
        second = _make_storage()

        storage = CombinedStorage(first, second)
        storage.delete("foo.txt")

        second.delete.assert_called_once_with("foo.txt")

    def test_delete_logs_a_backend_failure_with_the_file_tag_and_error(self):
        first = _make_storage()
        first.delete.side_effect = PermissionError(
            13, "Permission denied", "/media/Rebecca_Crumpler_SBC.pdf"
        )
        second = _make_storage()

        storage = CombinedStorage(first, second)
        with patch("fighthealthinsurance.combined_storage.logger") as log:
            storage.delete("Rebecca_Crumpler_SBC.pdf")

        message = log.error.call_args.args[0]
        self.assertIn(file_tag("Rebecca_Crumpler_SBC.pdf"), message)
        self.assertIn("PermissionError: Permission denied", message)
        self.assertNotIn("Crumpler", message)

    def test_delete_raises_when_one_backend_has_no_copy_and_the_other_fails(self):
        first = _make_storage()
        first.delete.side_effect = FileNotFoundError("foo.txt")
        second = _make_storage()
        failure = PermissionError("read-only mount")
        second.delete.side_effect = failure

        storage = CombinedStorage(first, second)
        with self.assertRaises(PermissionError) as ctx:
            storage.delete("foo.txt")
        self.assertIs(ctx.exception, failure)

    def test_delete_does_not_raise_when_one_backend_times_out(self):
        # A store past its HTTP client's read timeout raises like any error.
        first = _make_storage()
        first.exists.side_effect = TimeoutError("read timed out")
        second = _make_storage()

        storage = CombinedStorage(first, second)
        storage.delete("foo.txt")

        second.delete.assert_called_once_with("foo.txt")

    def test_delete_raises_when_every_backend_times_out(self):
        first = _make_storage()
        first.exists.side_effect = TimeoutError("read timed out")
        second = _make_storage()
        second.exists.side_effect = TimeoutError("read timed out")

        storage = CombinedStorage(first, second)
        with self.assertRaises(TimeoutError):
            storage.delete("foo.txt")

    def test_delete_raises_last_error_when_all_fail(self):
        first = _make_storage()
        first.delete.side_effect = IOError("first")
        second = _make_storage()
        last_error = RuntimeError("last")
        second.delete.side_effect = last_error

        storage = CombinedStorage(first, second)
        with self.assertRaises(RuntimeError) as ctx:
            storage.delete("foo.txt")
        self.assertIs(ctx.exception, last_error)


class TestCombinedStorageDeleteOnDisk(TestCase):
    """save / open / delete against real directories, like the app's backends."""

    def setUp(self):
        self.dirs = [tempfile.TemporaryDirectory() for _ in range(3)]
        for d in self.dirs:
            self.addCleanup(d.cleanup)
        self.backends = [FileSystemStorage(location=d.name) for d in self.dirs]
        self.storage = CombinedStorage(*self.backends)

    def test_delete_removes_the_file_from_every_backend(self):
        name = self.storage.save("plan.pdf", ContentFile(b"plan"))
        self.assertTrue(all(b.exists(name) for b in self.backends))

        self.storage.delete(name)

        self.assertEqual([b.exists(name) for b in self.backends], [False] * 3)

    def test_delete_removes_the_other_copies_when_one_is_missing(self):
        name = self.storage.save("plan.pdf", ContentFile(b"plan"))
        self.backends[0].delete(name)

        self.storage.delete(name)

        self.assertEqual([b.exists(name) for b in self.backends], [False] * 3)

    def test_delete_raises_when_the_only_backend_with_a_copy_fails(self):
        name = self.storage.save("plan.pdf", ContentFile(b"plan"))
        self.backends[0].delete(name)
        self.backends[2].delete(name)
        failure = PermissionError(13, "Permission denied")

        with patch.object(self.backends[1], "delete", side_effect=failure):
            with self.assertRaises(PermissionError) as ctx:
                self.storage.delete(name)

        self.assertIs(ctx.exception, failure)
        self.assertTrue(self.backends[1].exists(name))

    def two_uploads_named_sbc(self):
        first = self.storage.save("SBC.pdf", ContentFile(b"first plan"))
        second = self.storage.save("SBC.pdf", ContentFile(b"second plan"))
        return first, second

    def test_a_repeated_upload_name_is_stored_under_one_name_everywhere(self):
        first, second = self.two_uploads_named_sbc()

        self.assertNotEqual(first, second)
        self.assertEqual([b.exists(second) for b in self.backends], [True] * 3)

    def test_delete_after_a_repeated_upload_name_removes_every_copy(self):
        first, second = self.two_uploads_named_sbc()

        self.storage.delete(second)

        self.assertEqual([b.listdir("")[1] for b in self.backends], [[first]] * 3)

    def test_open_falls_back_after_a_repeated_upload_name(self):
        _first, second = self.two_uploads_named_sbc()
        self.backends[0].delete(second)

        with self.storage.open(second) as f:
            self.assertEqual(f.read(), b"second plan")


class TestCombinedStorageSaveWhereALaterBackendHoldsTheName(TestCase):
    """Backend 1 (the shared bucket, in prod) already holds SBC.pdf from
    another person, and backend 0 (this pod's own disk) has never seen it."""

    def setUp(self):
        dirs = [tempfile.TemporaryDirectory() for _ in range(3)]
        for d in dirs:
            self.addCleanup(d.cleanup)
        self.backends = [FileSystemStorage(location=d.name) for d in dirs]
        self.backends[1].save("SBC.pdf", ContentFile(b"older plan"))
        self.storage = CombinedStorage(*self.backends)
        self.name = self.storage.save("SBC.pdf", ContentFile(b"new plan"))

    def test_the_new_upload_does_not_take_the_existing_name(self):
        self.assertNotEqual(self.name, "SBC.pdf")

    def test_that_backend_keeps_the_existing_file_and_the_new_one(self):
        self.assertEqual(
            sorted(self.backends[1].listdir("")[1]), sorted(["SBC.pdf", self.name])
        )

    def test_that_backends_existing_file_is_untouched(self):
        with self.backends[1].open("SBC.pdf") as f:
            self.assertEqual(f.read(), b"older plan")

    def test_every_backend_holds_the_new_file_under_the_returned_name(self):
        contents = []
        for backend in self.backends:
            with backend.open(self.name) as f:
                contents.append(f.read())
        self.assertEqual(contents, [b"new plan"] * 3)


class TestCombinedStorageSaveWhereALaterBackendHoldsTheUniqueName(TestCase):
    """The race unique_name leaves: backend 1 already holds the very name
    the save makes. That backend's file is kept, and its renamed copy of the
    new upload removed, as before unique names."""

    TOKEN = "T" * NAME_TOKEN_LENGTH

    def setUp(self):
        dirs = [tempfile.TemporaryDirectory() for _ in range(3)]
        for d in dirs:
            self.addCleanup(d.cleanup)
        self.backends = [FileSystemStorage(location=d.name) for d in dirs]
        self.taken = f"SBC_{self.TOKEN}.pdf"
        self.backends[1].save(self.taken, ContentFile(b"older plan"))
        self.storage = CombinedStorage(*self.backends)
        with patch(
            "fighthealthinsurance.combined_storage.get_random_string",
            return_value=self.TOKEN,
        ):
            self.name = self.storage.save("SBC.pdf", ContentFile(b"new plan"))

    def read(self, backend):
        with backend.open(self.name) as f:
            return f.read()

    def test_the_generated_name_is_returned(self):
        self.assertEqual(self.name, self.taken)

    def test_each_backend_holds_what_it_should_under_that_name(self):
        self.assertEqual(
            [self.read(b) for b in self.backends],
            [b"new plan", b"older plan", b"new plan"],
        )

    def test_that_backend_keeps_no_extra_copy(self):
        self.assertEqual(self.backends[1].listdir("")[1], [self.taken])


class TestUniqueName(TestCase):
    def test_keeps_the_extension_last(self):
        self.assertTrue(unique_name("SBC.pdf").endswith(".pdf"))

    def test_keeps_the_start_of_the_name(self):
        self.assertTrue(unique_name("SBC.pdf").startswith("SBC_"))

    def test_two_calls_give_two_names(self):
        self.assertNotEqual(unique_name("SBC.pdf"), unique_name("SBC.pdf"))

    def test_keeps_the_directory(self):
        self.assertTrue(
            unique_name("extralink_docs/a.pdf").startswith("extralink_docs/a_")
        )

    def test_fits_max_length(self):
        name = unique_name("x" * 200 + ".pdf", max_length=100)
        self.assertEqual((len(name), name[-4:]), (100, ".pdf"))

    def test_fits_max_length_when_the_name_part_is_used_up(self):
        name = unique_name("abc.pdf", max_length=NAME_TOKEN_LENGTH + 4)
        self.assertEqual(len(name), NAME_TOKEN_LENGTH + 4)

    def test_a_long_dotted_tail_is_not_taken_as_the_extension(self):
        tail = ".a-very-long-thing-after-a-dot"
        self.assertTrue(unique_name("report" + tail).startswith("report" + tail + "_"))


class TestCombinedStorageUrl(TestCase):
    def test_url_returns_from_first_successful_backend(self):
        first = _make_storage()
        first.url.return_value = "https://first.example/foo"
        second = _make_storage()

        storage = CombinedStorage(first, second)
        self.assertEqual(storage.url("foo"), "https://first.example/foo")
        second.url.assert_not_called()

    def test_url_falls_through_on_exception(self):
        first = _make_storage()
        first.url.side_effect = IOError("first")
        second = _make_storage()
        second.url.return_value = "https://second.example/foo"

        storage = CombinedStorage(first, second)
        self.assertEqual(storage.url("foo"), "https://second.example/foo")

    def test_url_raises_last_error_when_all_backends_fail(self):
        """Regression: url() previously forgot to record the backend error
        and raised a misleading "No backends?" exception when every backend
        failed. It should now surface the actual last error."""
        first = _make_storage()
        first.url.side_effect = IOError("first")
        second = _make_storage()
        last_error = RuntimeError("last")
        second.url.side_effect = last_error

        storage = CombinedStorage(first, second)
        with self.assertRaises(RuntimeError) as ctx:
            storage.url("foo")
        self.assertIs(ctx.exception, last_error)

    def test_url_raises_when_no_backends_configured(self):
        """url() raises when CombinedStorage was constructed with zero
        backends (the None-filtering path can land here)."""
        storage = CombinedStorage(None, None)
        with self.assertRaises(Exception):
            storage.url("foo")


class TestCombinedStorageExists(TestCase):
    def test_exists_returns_true_on_first_match(self):
        """exists() short-circuits the first time a backend reports True."""
        first = _make_storage()
        first.exists.return_value = False
        second = _make_storage()
        second.exists.return_value = True
        third = _make_storage()

        storage = CombinedStorage(first, second, third)
        self.assertTrue(storage.exists("foo.txt"))
        first.exists.assert_called_once_with(name="foo.txt")
        second.exists.assert_called_once_with(name="foo.txt")
        third.exists.assert_not_called()

    def test_exists_returns_false_when_no_backend_matches(self):
        """exists() returns False when every backend responds False and no
        backend raises."""
        first = _make_storage()
        first.exists.return_value = False
        second = _make_storage()
        second.exists.return_value = False

        storage = CombinedStorage(first, second)
        self.assertFalse(storage.exists("foo.txt"))
        self.assertEqual(
            first.exists.call_args_list + second.exists.call_args_list,
            [call(name="foo.txt"), call(name="foo.txt")],
        )


class TestCombinedStorageFailedSave(TestCase):
    """A write that fails part way (a store past its HTTP client's timeout, a
    full disk) must not leave a partial file behind under the name every
    reader will open -- but it must never delete a pre-existing document
    that merely shares the name."""

    def _failing_storage(self) -> MagicMock:
        failing = _make_storage()
        failing.save.side_effect = TimeoutError("read timed out")
        return failing

    def test_a_failed_write_to_a_free_name_removes_its_partial_copy(self):
        failing = self._failing_storage()
        # The name is free before the write (so the write targets exactly it),
        # then the partial file exists when removal checks.
        failing.exists.side_effect = [False, True]
        fast = _make_storage()
        fast.save.return_value = "foo.txt"

        storage = CombinedStorage(failing, fast)
        result = storage.save("foo.txt", ContentFile(b"payload"))

        self.assertEqual(result, "foo.txt")
        # The partial copy is under the name the failing backend was asked to write.
        failing.delete.assert_called_once_with(failing.save.call_args.kwargs["name"])
        fast.save.assert_called_once()

    def test_a_failed_write_to_a_taken_name_keeps_the_existing_file(self):
        """The name already holds a different document, so FileSystemStorage
        would have written the partial under an alternative name we can't see;
        the pre-existing file at the requested name must not be deleted."""
        failing = self._failing_storage()
        failing.exists.return_value = True  # the name is taken before the write
        fast = _make_storage()
        fast.save.return_value = "foo.txt"

        storage = CombinedStorage(failing, fast)
        result = storage.save("foo.txt", ContentFile(b"payload"))

        self.assertEqual(result, "foo.txt")
        failing.delete.assert_not_called()

    def test_a_failed_write_whose_name_cannot_be_checked_keeps_whatever_is_there(self):
        failing = self._failing_storage()
        failing.exists.side_effect = TimeoutError("read timed out")
        fast = _make_storage()
        fast.save.return_value = "foo.txt"

        storage = CombinedStorage(failing, fast)
        storage.save("foo.txt", ContentFile(b"payload"))

        failing.delete.assert_not_called()

    def test_a_successful_write_removes_nothing(self):
        first = _make_storage()
        first.save.return_value = "foo.txt"
        first.exists.return_value = False
        second = _make_storage()
        second.save.return_value = "foo.txt"
        second.exists.return_value = False

        storage = CombinedStorage(first, second)
        storage.save("foo.txt", ContentFile(b"payload"))

        first.delete.assert_not_called()
        second.delete.assert_not_called()


DOCUMENT = b"%PDF-1.4 Evidence of Coverage, Crumpler Mutual Gold PPO. " * 40


class Bucket(Storage):
    """An in-memory store that reports sizes. With ``fails``, a save raises
    after storing ``lands`` bytes of what it was given: all of them by
    default, none for 0. ``size_error`` is what asking a size raises.
    ``saw`` is what the ``watching`` store held when this one was written."""

    def __init__(
        self, fails=None, lands=None, size_error=None, sizes=True, watching=None
    ):
        self.files = {}
        self.fails = fails
        self.lands = lands
        self.size_error = size_error
        self.sizes = sizes
        self.watching = watching
        self.saw = None

    def _save(self, name, content):
        if self.watching is not None:
            self.saw = dict(self.watching.files)
        content.seek(0)
        data = content.read()
        if self.fails is None:
            self.files[name] = data
            return name
        if self.lands != 0:
            self.files[name] = data[: self.lands]
        raise self.fails

    def exists(self, name):
        return name in self.files

    def size(self, name):
        if self.size_error is not None:
            raise self.size_error
        return len(self.files[name]) if self.sizes else None

    def delete(self, name):
        self.files.pop(name, None)

    def _open(self, name, mode="rb"):
        return ContentFile(self.files[name], name=name)


class Short(Bucket):
    """A store whose save returns as usual but kept ten bytes too few."""

    def _save(self, name, content):
        name = super()._save(name, content)
        self.files[name] = self.files[name][:-10]
        return name


def _reply_lost() -> Exception:
    """The store kept the file; the client never read its answer."""
    return TimeoutError("read timed out")


class TestCombinedStorageSaveThatFailsAfterStoringTheFile(TestCase):
    """A store can keep the whole file and then fail its reply. That copy
    is the save's own and may be the only one that lasts, so it is kept
    and counts as saved. Anything not confirmed whole is still removed."""

    TOKEN = "T" * NAME_TOKEN_LENGTH
    NAME = f"eoc_{TOKEN}.pdf"

    def save(self, *backends, content=None):
        with patch(
            "fighthealthinsurance.combined_storage.get_random_string",
            return_value=self.TOKEN,
        ):
            return CombinedStorage(*backends).save(
                "eoc.pdf", ContentFile(DOCUMENT) if content is None else content
            )

    def test_a_whole_copy_on_a_later_backend_is_kept(self):
        disk, bucket = Bucket(), Bucket(fails=_reply_lost())
        name = self.save(disk, bucket)
        self.assertEqual(bucket.files, {name: DOCUMENT})
        self.assertEqual(disk.files, {name: DOCUMENT})

    def test_a_whole_copy_on_the_first_backend_is_kept_under_the_name_asked_for(self):
        bucket, disk = Bucket(fails=_reply_lost()), Bucket()
        name = self.save(bucket, disk)
        self.assertEqual(name, self.NAME)
        self.assertEqual(bucket.files, {self.NAME: DOCUMENT})
        self.assertEqual(disk.files, {self.NAME: DOCUMENT})

    def test_a_whole_copy_on_the_only_backend_makes_the_save_succeed(self):
        bucket = Bucket(fails=_reply_lost())
        self.assertEqual(self.save(bucket), self.NAME)
        self.assertEqual(bucket.files, {self.NAME: DOCUMENT})

    def test_the_kept_copy_can_be_opened_and_deleted_by_the_returned_name(self):
        bucket = Bucket(fails=_reply_lost())
        storage = CombinedStorage(bucket)
        name = storage.save("eoc.pdf", ContentFile(DOCUMENT))
        self.assertEqual(storage.open(name).read(), DOCUMENT)
        storage.delete(name)
        self.assertEqual(bucket.files, {})

    def test_keeping_it_is_logged_by_tag_not_by_name(self):
        with patch("fighthealthinsurance.combined_storage.logger") as log:
            self.save(Bucket(), Bucket(fails=_reply_lost()))
        kept = [c.args[0] for c in log.warning.call_args_list if "kept" in c.args[0]]
        self.assertEqual(len(kept), 1)
        self.assertIn(file_tag(self.NAME), kept[0])
        self.assertNotIn("eoc", kept[0])

    def test_a_copy_stored_in_part_is_removed(self):
        disk, bucket = Bucket(), Bucket(fails=_reply_lost(), lands=100)
        name = self.save(disk, bucket)
        self.assertEqual(bucket.files, {})
        self.assertEqual(disk.files, {name: DOCUMENT})

    def test_a_copy_stored_in_part_on_the_first_backend_is_removed(self):
        bucket, disk = Bucket(fails=_reply_lost(), lands=100), Bucket()
        name = self.save(bucket, disk)
        self.assertEqual(bucket.files, {})
        self.assertEqual(disk.files, {name: DOCUMENT})

    def test_a_copy_whose_size_check_raises_is_removed(self):
        disk = Bucket()
        bucket = Bucket(fails=_reply_lost(), size_error=TimeoutError("read timed out"))
        self.save(disk, bucket)
        self.assertEqual(bucket.files, {})

    def test_a_copy_on_a_backend_that_cannot_say_its_size_is_removed(self):
        disk, bucket = Bucket(), Bucket(fails=_reply_lost(), sizes=False)
        self.save(disk, bucket)
        self.assertEqual(bucket.files, {})

    def test_a_copy_of_content_with_no_known_size_is_removed(self):
        class NoSize(ContentFile):
            @property
            def size(self):
                raise OSError("no size")

            @size.setter
            def size(self, value):
                pass

        disk, bucket = Bucket(), Bucket(fails=_reply_lost())
        name = self.save(disk, bucket, content=NoSize(DOCUMENT))
        self.assertEqual(bucket.files, {})
        self.assertEqual(disk.files, {name: DOCUMENT})

    def test_a_copy_the_backend_no_longer_has_is_not_counted(self):
        class Forgetful(Bucket):
            def exists(self, name):
                return False

        bucket = Forgetful(fails=_reply_lost())
        with self.assertRaises(Exception):
            self.save(bucket)

    def test_when_every_backend_fails_nothing_is_left_behind(self):
        first = Bucket(fails=_reply_lost(), lands=100)
        second = Bucket(fails=OSError(5, "Input/output error"), lands=0)
        with self.assertRaises(Exception):
            self.save(first, second)
        self.assertEqual((first.files, second.files), ({}, {}))

    def test_a_kept_copy_is_removed_when_a_later_copy_is_the_wrong_size(self):
        kept = Bucket(fails=_reply_lost())
        short = Short(watching=kept)
        with self.assertRaises(OSError):
            self.save(kept, short)
        # Kept while the next store was written, gone once the save failed.
        self.assertEqual(short.saw, {self.NAME: DOCUMENT})
        self.assertEqual((kept.files, short.files), ({}, {}))

    def test_a_kept_copy_is_removed_when_an_earlier_copy_is_the_wrong_size(self):
        short, kept = Short(), Bucket(fails=_reply_lost())
        after = Bucket(watching=kept)
        with self.assertRaises(OSError):
            self.save(short, kept, after)
        self.assertEqual(after.saw, {self.NAME: DOCUMENT})
        self.assertEqual((short.files, kept.files, after.files), ({}, {}, {}))

    def test_a_file_already_under_the_name_is_left_alone_and_not_counted(self):
        # Someone else's file of the very same size sits under the name.
        other = b"x" * len(DOCUMENT)
        bucket = Bucket(fails=_reply_lost(), lands=0)
        bucket.files[self.NAME] = other
        with self.assertRaises(Exception):
            self.save(bucket)
        self.assertEqual(bucket.files, {self.NAME: other})

    def test_a_file_already_under_the_name_stays_when_another_backend_saves(self):
        other = b"x" * len(DOCUMENT)
        disk, bucket = Bucket(), Bucket(fails=_reply_lost(), lands=0)
        bucket.files[self.NAME] = other
        name = self.save(disk, bucket)
        self.assertEqual(bucket.files, {self.NAME: other})
        self.assertEqual(disk.files, {name: DOCUMENT})

    def test_an_empty_file_that_landed_is_kept(self):
        disk, bucket = Bucket(), Bucket(fails=_reply_lost())
        name = self.save(disk, bucket, content=ContentFile(b""))
        self.assertEqual(bucket.files, {name: b""})


class TestCombinedStorageOpenKeepsALocalCopy(TestCase):
    """A file open() had to fetch from an object store (here an in-memory
    store, which is no filesystem) is kept for a while in FETCHED_DIR on the
    local disk, so the next open on this pod does not fetch it again."""

    STORED = b"gAAAAA-stored-bytes-as-they-are" * 100

    def setUp(self):
        import fighthealthinsurance.combined_storage as combined

        from django.core.files.storage import InMemoryStorage

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.disk = FileSystemStorage(location=self.tmp.name)
        self.bucket = InMemoryStorage()
        self.name = self.bucket.save("plan_abc.pdf", ContentFile(self.STORED))
        self.storage = CombinedStorage(self.disk, self.bucket)
        self.copies = os.path.join(self.tmp.name, combined.FETCHED_DIR)
        for setting, value in (
            ("CACHE_MIN_FREE_BYTES", 0),
            ("CACHE_MIN_FREE_FRACTION", 0),
            ("CACHE_COPY_CHUNK", 64),
            ("_last_sweep", [float("-inf")]),
            ("_deleted_at", {}),
        ):
            patcher = patch.object(combined, setting, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def read(self):
        with self.storage.open(self.name, "rb") as f:
            return f.read()

    def copy_path(self):
        return os.path.join(self.copies, self.name)

    def age_the_copy(self, seconds):
        import time

        then = time.time() - seconds
        os.utime(self.copy_path(), (then, then))

    def test_the_fetched_file_is_read_whole(self):
        self.assertEqual(self.read(), self.STORED)

    def test_the_fetched_file_is_kept_as_stored(self):
        self.read()
        with open(self.copy_path(), "rb") as f:
            self.assertEqual(f.read(), self.STORED)

    def test_the_copy_is_kept_apart_from_the_disks_own_files(self):
        self.read()
        self.assertFalse(self.disk.exists(self.name))

    def test_the_next_open_does_not_fetch_it_again(self):
        self.read()
        with patch.object(self.bucket, "open", side_effect=AssertionError):
            self.assertEqual(self.read(), self.STORED)

    def test_a_copy_past_its_time_is_fetched_again(self):
        from fighthealthinsurance.combined_storage import FETCHED_COPY_SECONDS

        self.read()
        self.age_the_copy(FETCHED_COPY_SECONDS + 60)
        with patch.object(self.bucket, "open", wraps=self.bucket.open) as fetch:
            self.assertEqual(self.read(), self.STORED)
        self.assertEqual(fetch.call_count, 1)

    def test_the_sweep_removes_copies_past_their_time(self):
        old = os.path.join(self.copies, "old_xyz.pdf")
        os.makedirs(self.copies)
        with open(old, "wb") as f:
            f.write(b"old")
        os.utime(old, (0, 0))
        self.read()
        self.assertFalse(os.path.exists(old))

    def test_no_copy_is_kept_when_the_disk_is_too_full(self):
        with patch(
            "fighthealthinsurance.combined_storage.CACHE_MIN_FREE_BYTES", 1 << 62
        ):
            self.assertEqual(self.read(), self.STORED)
        self.assertFalse(os.path.exists(self.copy_path()))

    def test_a_copy_that_cannot_be_written_still_gives_the_file(self):
        with patch(
            "fighthealthinsurance.combined_storage.os.replace",
            side_effect=OSError("disk gone"),
        ):
            self.assertEqual(self.read(), self.STORED)

    def test_a_copy_that_cannot_be_written_leaves_nothing_behind(self):
        with patch(
            "fighthealthinsurance.combined_storage.os.replace",
            side_effect=OSError("disk gone"),
        ):
            self.read()
        self.assertEqual(os.listdir(self.copies), [])

    def test_a_fetch_that_fails_part_way_is_never_handed_back(self):
        stored = self.STORED

        class CutOff(File):
            # Like MinIO's spooled file: what came before the failure stays.
            reads = 0

            def read(self, *args):
                CutOff.reads += 1
                if CutOff.reads > 1:
                    raise ConnectionError("connection reset")
                return stored[:64]

        cut = CutOff(ContentFile(stored), name=self.name)
        with patch.object(
            self.bucket, "open", side_effect=[cut, File(ContentFile(stored))]
        ) as fetch:
            self.assertEqual(self.read(), stored)
        self.assertEqual(fetch.call_count, 2)
        self.assertFalse(os.path.exists(self.copy_path()))

    def test_a_fetched_file_that_cannot_be_rewound_is_fetched_again(self):
        class OneWay(File):
            def seek(self, *args):
                raise ValueError("cannot rewind")

        fetched = OneWay(ContentFile(self.STORED), name=self.name)
        with patch.object(
            self.storage, "_copy_fetched", side_effect=OSError("disk gone")
        ), patch.object(
            self.bucket, "open", side_effect=[fetched, File(ContentFile(self.STORED))]
        ) as bucket_open:
            self.assertEqual(self.read(), self.STORED)
        self.assertEqual(bucket_open.call_count, 2)

    def test_a_file_on_the_disk_is_read_from_the_disk(self):
        self.disk.save(self.name, ContentFile(self.STORED))
        with patch.object(self.bucket, "open", side_effect=AssertionError):
            self.assertEqual(self.read(), self.STORED)

    def test_with_no_local_disk_no_copy_is_kept(self):
        storage = CombinedStorage(self.bucket)
        with storage.open(self.name, "rb") as f:
            self.assertEqual(f.read(), self.STORED)
        self.assertFalse(os.path.exists(self.copies))

    def test_delete_removes_the_kept_copy(self):
        self.read()
        self.storage.delete(self.name)
        self.assertFalse(os.path.exists(self.copy_path()))

    def test_a_fetch_that_overlaps_a_deletion_keeps_no_copy(self):
        storage, name, stored = self.storage, self.name, self.STORED

        class DeletedMeanwhile(File):
            deleted = False

            def read(self, *args):
                if not DeletedMeanwhile.deleted:
                    DeletedMeanwhile.deleted = True
                    storage.delete(name)
                return super().read(*args)

        fetched = DeletedMeanwhile(ContentFile(stored), name=name)
        with patch.object(self.bucket, "open", return_value=fetched):
            with storage.open(name, "rb") as f:
                f.read()
        self.assertFalse(os.path.exists(self.copy_path()))

    def test_an_open_that_starts_during_a_deletion_keeps_no_copy(self):
        delete_from_bucket = self.bucket.delete

        def opened_just_before(name):
            self.assertEqual(self.read(), self.STORED)
            delete_from_bucket(name)

        with patch.object(self.bucket, "delete", side_effect=opened_just_before):
            self.storage.delete(self.name)
        self.assertFalse(self.bucket.exists(self.name))
        self.assertFalse(os.path.exists(self.copy_path()))
