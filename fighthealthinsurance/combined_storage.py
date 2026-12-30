import os
import shutil
import tempfile
import threading
import time
from typing import IO, Any, Callable, Dict, List, Optional

from django.core.files.base import File
from django.core.files.storage import FileSystemStorage, Storage
from django.utils.crypto import get_random_string

from loguru import logger

from fighthealthinsurance.log_tags import error_text, file_tag

#: open() keeps a copy of a file it had to fetch from an object store in
#: this folder of the first local disk, apart from the copies save() writes,
#: and uses it for FETCHED_COPY_SECONDS from the fetch. delete() removes a
#: file's copy only on the pod that runs it, so a copy another pod fetched
#: can still be opened there for up to that long after a deletion. Past that
#: it is never used, but it stays on that pod's disk until the next sweep
#: there or until the pod restarts.
FETCHED_DIR = ".fetched"
FETCHED_COPY_SECONDS = 6 * 60 * 60
#: How often one process at most sweeps out copies past their time. A sweep
#: runs only when an open() finds the file on no local disk, so a pod that
#: makes no such open() sweeps nothing.
FETCHED_SWEEP_SECONDS = 10 * 60
#: A copy is kept only while the local disk keeps at least this much room,
#: both of them, so the copies never push a node into disk pressure.
CACHE_MIN_FREE_BYTES = 2 * 1024 * 1024 * 1024
CACHE_MIN_FREE_FRACTION = 0.15
#: The chunk a fetched file is copied to the local disk in.
CACHE_COPY_CHUNK = 1024 * 1024

# Held while a fetched copy takes its name and while delete() removes one,
# so a fetch that overlaps a deletion of the same file in this process
# never puts it back: _deleted_at says when each name was last deleted.
_fetch_lock = threading.Lock()
_deleted_at: Dict[str, float] = {}
_DELETED_KEPT = 1000
_last_sweep = [float("-inf")]


#: The least time between two tries at a backend that could not be set up.
RECONNECT_SECONDS = 60.0
#: The longest a delete waits for a try another thread is making.
DELETE_RECONNECT_WAIT_SECONDS = 5.0


class _FetchFailed(Exception):
    """Reading a fetched file failed part way: the store, not the disk."""


#: Length of the random part save() puts in every name it stores.
NAME_TOKEN_LENGTH = 12
#: A "suffix" longer than this is part of the name, not an extension.
MAX_KEPT_EXTENSION = 16


def unique_name(name: str, max_length: Optional[int] = None) -> str:
    """``name`` with a random part before its extension, within ``max_length``.

    The first backends are on each pod's own disk and start empty after a
    restart, so the name the first one picks says nothing about what the
    shared bucket already holds: two people's ``SBC.pdf`` would land on one
    name there, and one row would open the other's document. A fresh random
    part makes every save's name its own on every backend. The extension
    stays last, since readers pick the file type from it.
    """
    name = str(name).replace("\\", "/")
    dir_name, file_name = os.path.split(name)
    root, ext = os.path.splitext(file_name)
    if len(ext) > MAX_KEPT_EXTENSION:
        root, ext = file_name, ""
    token = get_random_string(NAME_TOKEN_LENGTH)

    def joined(file_root: str) -> str:
        stem = f"{file_root}_{token}" if file_root else token
        return os.path.join(dir_name, f"{stem}{ext}")

    candidate = joined(root)
    if max_length is not None and len(candidate) > max_length:
        excess = len(candidate) - max_length
        candidate = joined(root[:-excess] if excess < len(root) else "")
    return candidate


def correct_size(content: Any) -> None:
    """Set ``content.size`` to the bytes it really holds, when it can be measured.

    The encrypted file field hands storage its ciphertext with the size of
    the file before encryption, which is about a quarter smaller. The bucket
    backend sends exactly ``size`` bytes, so it kept only that much of the
    ciphertext, and nothing it stored could be decrypted. The disks write
    to the end and were fine, but they start empty after a restart, so
    reads fell through to the bucket's cut copy.
    """
    try:
        position = content.tell()
        content.seek(0, os.SEEK_END)
    except Exception:
        return
    # Past this point the content has moved, so a failure to put it back
    # must stop the save: a backend reading from the end would store nothing.
    actual = content.tell()
    content.seek(position)
    try:
        if getattr(content, "size", None) != actual:
            content.size = actual
    except Exception:
        logger.opt(exception=True).warning("Could not correct a stored file's size")


def _unlink_quietly(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def _close_quietly(f: File) -> None:
    try:
        f.close()
    except Exception:
        pass


class CombinedStorage(Storage):
    """Storage spread over several backends: reads fall through them in order,
    and save() and delete() act on all of them.

    Time limits are each backend's own: the object store's come from its
    HTTP client (``Prod.minio_http_client``), so a store that stops
    answering fails the call and the next backend is tried. Nothing here
    interrupts a call from outside.

    save() writes every backend under one name it makes unique first
    (``unique_name``), so no backend has to pick another name for it.

    ``connect`` is for a backend that is configured but could not be set up
    when the process started: it is called again, RECONNECT_SECONDS apart at
    least and off the calling thread, as files are saved and opened, until it
    returns the backend, which then joins the others.
    """

    backends: List[Storage]

    def __init__(
        self,
        *args: Optional[Storage],
        connect: Optional[Callable[[], Optional[Storage]]] = None,
    ):
        self.backends = [x for x in args if x is not None]
        self._connect = connect
        self._connect_lock = threading.Lock()
        self._last_connect = time.monotonic()

    def _reconnect_due(self) -> bool:
        return (
            self._connect is not None
            and time.monotonic() - self._last_connect >= RECONNECT_SECONDS
        )

    def reconnect(self, wait: float = 0) -> None:
        """Try the missing backend again if a try is due. Can take as long as
        its set-up does. When another thread is already trying, waits up to
        ``wait`` seconds for it. Never raises."""
        if not self._reconnect_due() or not self._connect_lock.acquire(timeout=wait):
            return
        try:
            if self._connect is None or not self._reconnect_due():
                return
            backend = self._connect()
            if backend is not None:
                # A new list: another thread may be going through the old one.
                # Before _connect is cleared, so that delete() never finds
                # neither the backend nor that one is missing.
                self.backends = [*self.backends, backend]
                self._connect = None
                logger.info(f"{backend} can be reached again and is back in use")
        except Exception as e:
            logger.warning(f"Could not set up a missing backend: {error_text(e)}")
        finally:
            self._last_connect = time.monotonic()
            self._connect_lock.release()

    def _reconnect_in_background(self) -> None:
        if not self._reconnect_due() or self._connect_lock.locked():
            return
        try:
            threading.Thread(
                target=self.reconnect, name="storage-reconnect", daemon=True
            ).start()
        except Exception as e:
            logger.warning(f"Could not start a storage reconnect: {error_text(e)}")

    def deconstruct(self):
        """Serialize into migrations without the wrapped backends.

        Written by hand rather than via @deconstructible, whose generated
        deconstruct() replays the constructor args -- that recorded each
        backend's root in every migration that touches a FileField
        (``FileSystemStorage(location="/external_data")``). Storage roots are
        deployment configuration, not schema, so pointing dev at a directory
        that exists there made makemigrations believe all twelve file fields
        had changed. The backends come from settings at runtime; migration
        state only needs to know the field uses this storage.
        """
        return ("fighthealthinsurance.combined_storage.CombinedStorage", [], {})

    def open(self, name: str, mode: str = "rb") -> File:
        self._reconnect_in_background()
        last_error: Optional[BaseException] = None
        error_list: List[BaseException] = []
        started = time.monotonic()
        looked_for_copy = False
        for backend in self.backends:
            remote = mode == "rb" and not isinstance(backend, FileSystemStorage)
            if remote and not looked_for_copy:
                looked_for_copy = True
                copy = self._open_fetched_copy(name)
                if copy is not None:
                    return copy
            try:
                result = backend.open(name, mode=mode)
                assert isinstance(result, File), "Opened object is not a File instance."
            except Exception as e:
                error_list.append(e)
                logger.warning(
                    f"Error opening {file_tag(name)} {mode} on backend {backend} from {self.backends}: {error_text(e)}"
                )
                last_error = e
                continue
            if remote:
                return self._keep_fetched_copy(name, result, backend, started)
            return result
        if last_error is not None:
            logger.error(
                f"Opening {file_tag(name)} failed on all backends -- {self.backends} w/ errors {[error_text(e) for e in error_list]} -- raising {error_text(last_error)}"
            )
            raise last_error
        else:
            raise Exception("No backends errored but still did not succeed.")

    def _fetched_copies(self) -> Optional[FileSystemStorage]:
        """Where fetched copies are kept: FETCHED_DIR on the first local
        disk, or None with no local disk."""
        disk = next(
            (b for b in self.backends if isinstance(b, FileSystemStorage)), None
        )
        if disk is None:
            return None
        return FileSystemStorage(location=os.path.join(disk.location, FETCHED_DIR))

    def _open_fetched_copy(self, name: str) -> Optional[File]:
        """The copy of ``name`` an earlier fetch kept, while it is within
        FETCHED_COPY_SECONDS of that fetch; None otherwise. This name's copy
        is removed when it is past its time, and the others' when a sweep is
        due. Never raises."""
        copies = self._fetched_copies()
        if copies is None:
            return None
        try:
            self._sweep_fetched(os.fspath(copies.location))
            path = copies.path(name)
            age = time.time() - os.path.getmtime(path)
        except Exception:
            return None
        if not 0 <= age <= FETCHED_COPY_SECONDS:
            _unlink_quietly(path)
            return None
        try:
            return copies.open(name, "rb")
        except Exception:
            return None

    def _keep_fetched_copy(
        self, name: str, fetched: File, source: Storage, started: float
    ) -> File:
        """``fetched``, the file as ``source`` (an object store) gave it,
        read from a copy of its stored bytes (still encrypted) kept for the
        next open() on this pod: every fetch from the bucket is a billed
        request and a download. Never fails the open over the copy: when it
        cannot be kept, the fetched file is handed back as it is (fetched
        again when it cannot be rewound). A fetch that fails part way is
        never handed back, since what it holds is only part of the file:
        the file is opened again on ``source``, and reading it raises as
        before when the store still fails."""
        copies = self._fetched_copies()
        if copies is not None:
            try:
                if self._copy_fetched(copies, name, fetched, started):
                    _close_quietly(fetched)
                    return copies.open(name, "rb")
            except _FetchFailed as e:
                logger.warning(
                    f"Fetching {file_tag(name)} from {source} failed part way: {e}; opening it again"
                )
                _close_quietly(fetched)
                return source.open(name, "rb")
            except Exception as e:
                logger.warning(
                    f"Could not keep a local copy of {file_tag(name)} from {source}: {error_text(e)}"
                )
        try:
            fetched.seek(0)
            return fetched
        except Exception:
            _close_quietly(fetched)
            return source.open(name, "rb")

    def _copy_fetched(
        self, copies: FileSystemStorage, name: str, fetched: File, started: float
    ) -> bool:
        """Copy ``fetched``'s bytes under ``name`` in ``copies``. False, and
        nothing kept, when the disk is too full or the file was deleted in
        this process since ``started``. The bytes go to a temporary file
        first and take the name in one rename, so a reader never finds part
        of a file under it. Raises _FetchFailed when reading ``fetched``
        fails."""
        path = copies.path(name)
        directory = os.path.dirname(path)
        os.makedirs(directory, exist_ok=True)
        usage = shutil.disk_usage(directory)
        if (
            usage.free < CACHE_MIN_FREE_BYTES
            or usage.free < usage.total * CACHE_MIN_FREE_FRACTION
        ):
            logger.info(
                f"Not keeping a local copy of {file_tag(name)}: the disk is too full"
            )
            return False
        fd, partial = tempfile.mkstemp(dir=directory, prefix=".fetching-")
        try:
            with os.fdopen(fd, "wb") as out:
                while True:
                    try:
                        chunk = fetched.read(CACHE_COPY_CHUNK)
                    except Exception as e:
                        raise _FetchFailed(error_text(e)) from e
                    if not chunk:
                        break
                    out.write(chunk)
            mode = getattr(copies, "file_permissions_mode", None)
            if mode is not None:
                os.chmod(partial, mode)
            with _fetch_lock:
                if _deleted_at.get(name, float("-inf")) >= started:
                    _unlink_quietly(partial)
                    return False
                os.replace(partial, path)
        except BaseException:
            _unlink_quietly(partial)
            raise
        return True

    def _sweep_fetched(self, root: str) -> None:
        """Remove fetched copies past their time, at most once every
        FETCHED_SWEEP_SECONDS in this process. Never raises."""
        now = time.monotonic()
        with _fetch_lock:
            if now - _last_sweep[0] < FETCHED_SWEEP_SECONDS:
                return
            _last_sweep[0] = now
        cutoff = time.time() - FETCHED_COPY_SECONDS
        try:
            for directory, _, files in os.walk(root):
                for file_name in files:
                    path = os.path.join(directory, file_name)
                    try:
                        if os.path.getmtime(path) < cutoff:
                            os.unlink(path)
                    except OSError:
                        pass
        except Exception as e:
            logger.warning(f"Could not sweep fetched copies: {error_text(e)}")

    def _forget_fetched_copy(self, name: str) -> None:
        """Remove this pod's fetched copy of ``name``, and keep any fetch
        still running from putting one back. Never raises."""
        with _fetch_lock:
            now = time.monotonic()
            _deleted_at[name] = now
            if len(_deleted_at) > _DELETED_KEPT:
                # Only fetches that started before a deletion need its
                # time, and none runs for an hour.
                for old in [n for n, t in _deleted_at.items() if now - t > 3600]:
                    del _deleted_at[old]
            copies = self._fetched_copies()
            if copies is None:
                return
            try:
                _unlink_quietly(copies.path(name))
            except Exception:
                pass

    def delete(self, name: str) -> None:
        """Delete the file from every backend, since save() writes to all of them.

        A backend without a copy is fine. Each failure is logged, and the
        last one is raised only when no backend deleted the file.

        A backend still missing since the start is tried first, on this
        thread, when a try is due: it may hold a copy another pod wrote.
        """
        self._forget_fetched_copy(name)
        self.reconnect(wait=DELETE_RECONNECT_WAIT_SECONDS)
        if self._connect is not None:
            logger.warning(
                f"A backend is missing, so any copy of {file_tag(name)} there "
                "is not deleted"
            )
        deleted = False
        last_error: Optional[BaseException] = None
        for backend in self.backends:
            try:
                if self._delete_from(backend, name):
                    deleted = True
            except FileNotFoundError:
                continue
            except Exception as e:
                logger.error(
                    f"Error {error_text(e)} deleting {file_tag(name)} from {backend}"
                )
                last_error = e
        # Again, now that the backends are done: an open() that began since the
        # first call could still fetch the file and keep a copy of it.
        self._forget_fetched_copy(name)
        if last_error is not None and not deleted:
            raise last_error

    def _delete_from(self, backend: Storage, name: str) -> bool:
        """Delete the backend's copy; False when it had none."""
        # FileSystemStorage.delete returns quietly for a missing file.
        had = backend.exists(name)
        if had:
            backend.delete(name)
        return bool(had)

    def save(
        self, name: Optional[str], content: IO[Any], max_length: Optional[int] = None
    ) -> str:
        l: Optional[str] = None
        error_list: List[BaseException] = []
        self._reconnect_in_background()
        correct_size(content)
        try:
            expected = getattr(content, "size")
        except Exception:
            expected = None
        wrong_size: Optional[OSError] = None
        written: List[Storage] = []
        if name:
            name = unique_name(name, max_length)
        for backend in self.backends:
            stored: Optional[str] = None
            saved = False
            target_name = name if l is None else l
            # Whether this name is already taken on the backend BEFORE we
            # write. A failed save never returns the name it chose, and
            # FileSystemStorage picks an alternative when the name is taken,
            # so this is the only way to tell a partial file we just created
            # (name was free -> the write targets exactly this name) from a
            # pre-existing document (name taken -> the write went to some
            # other name we can't see, and this one must not be touched).
            created_here = False
            try:
                created_here = not self._name_in_use(backend, target_name)
            except Exception:
                created_here = False  # Unsure: never delete.
            try:
                # Only overwrite l if we have not yet saved but always try and save.
                if l is None:
                    l = backend.save(name=name, content=content, max_length=max_length)
                else:
                    # One name everywhere, so open() and delete() find every copy.
                    stored = backend.save(
                        name=l, content=content, max_length=max_length
                    )
                saved = True
            except Exception as e:
                logger.warning(f"Error saving {error_text(e)} to {backend}")
                error_list.append(e)
            # A write that failed part way (the store timed out, the disk
            # filled) can leave a partial file under the name the others will
            # use, and open() returns the first copy it finds, so that partial
            # copy is removed rather than kept -- but ONLY when the name was
            # free before this write, since otherwise the bytes under it are a
            # different, pre-existing document.
            if not saved and target_name and created_here:
                # A store can keep the whole file and then fail its reply.
                # That copy is this save's, so it counts as saved; when it is
                # the first, its name is the one asked for, which is free
                # here and unique to this save.
                if self._holds_whole_copy(backend, target_name, expected):
                    logger.warning(
                        f"{backend} holds all of {file_tag(target_name)} though "
                        "its save failed; kept"
                    )
                    saved = True
                    l = target_name
                else:
                    self._remove_partial_copy(backend, target_name)
            elif not saved:
                logger.warning(
                    f"{backend} may hold a partial copy from a failed save of "
                    f"{file_tag(target_name or '')} under a name we cannot see; "
                    "left in place so a pre-existing document is not deleted"
                )
            if not saved:
                continue
            if l is not None and stored is not None and stored != l:
                self._remove_renamed_copy(backend, l, stored)
                continue
            if l is None or not saved:
                continue
            # Storage.save never overwrites, so the name it returned is a copy
            # this save made, whatever ``created_here`` found beforehand. A
            # copy kept after a failed save was under a name free before it.
            written.append(backend)
            if self._wrong_size(backend, l, expected):
                short = OSError(
                    f"{backend} stored {file_tag(l)} at a size other than the {expected} bytes it was given"
                )
                logger.error(error_text(short))
                error_list.append(short)
                wrong_size = short
        # A wrong size is a storage bug, not a slow disk, and the disks are
        # wiped on restart, so the save fails and removes every copy it made.
        if wrong_size is not None:
            for backend in written:
                self._remove_partial_copy(backend, l)
            raise OSError(error_text(wrong_size)) from wrong_size
        if l is None:
            errors = [error_text(e) for e in error_list]
            logger.error(
                f"Saving to all backends {self.backends} failed with {errors}!"
            )
            raise Exception(f"Failed to save to any backend w/ errors {errors}")
        else:
            return l

    def _wrong_size(self, backend: Storage, name: str, expected: Any) -> bool:
        """Whether ``backend`` reports a size under ``name`` other than the
        bytes it was given. A backend that can't say is trusted: only a
        size it reports and that differs counts against the copy."""
        if not isinstance(expected, int) or isinstance(expected, bool):
            return False
        stored = None
        try:
            stored = backend.size(name)
        except Exception as e:
            logger.debug(
                f"Could not check the size of {file_tag(name)} on {backend}: {error_text(e)}"
            )
            return False
        if not isinstance(stored, int) or isinstance(stored, bool):
            return False
        return stored != expected

    def _holds_whole_copy(self, backend: Storage, name: str, expected: Any) -> bool:
        """Whether ``backend`` is known to hold ``name`` at exactly the bytes
        it was given. Unlike _wrong_size, a backend that can't say, or a
        size not known, is a no: the caller removes what it can't confirm."""
        if not isinstance(expected, int) or isinstance(expected, bool):
            return False
        try:
            stored = backend.size(name)
            if not isinstance(stored, int) or isinstance(stored, bool):
                return False
            return stored == expected and bool(backend.exists(name))
        except Exception as e:
            logger.debug(
                f"Could not check for a whole copy of {file_tag(name)} on {backend}: {error_text(e)}"
            )
            return False

    def _name_in_use(self, backend: Storage, name: Optional[str]) -> bool:
        """Whether ``name`` already names a file on ``backend``. A name with
        no answer counts as in use (the caller treats an error that way), so a
        save that fails over it is never followed by a delete."""
        if not name:
            return True
        return bool(backend.exists(name))

    def _remove_partial_copy(self, backend: Storage, name: Optional[str]) -> None:
        """Best effort: a file the failed write left behind is removed, so a
        later open() cannot hand out part of a document as the whole."""
        if not name:
            return
        try:
            self._delete_from(backend, name)
        except Exception as e:
            logger.warning(
                f"{backend} may hold a partial copy of {file_tag(name)} that could not be removed: {error_text(e)}"
            )

    def _remove_renamed_copy(self, backend: Storage, name: str, stored: str) -> None:
        """No row records the other name, so nothing would ever delete that copy.

        The backend's existing file under the shared name is left alone.
        """
        try:
            self._delete_from(backend, stored)
        except Exception as e:
            logger.warning(
                f"{backend} stored {file_tag(name)} as {file_tag(stored)} and could not remove it: {error_text(e)}"
            )
            return
        logger.warning(
            f"{backend} stored {file_tag(name)} as {file_tag(stored)}; removed {file_tag(stored)}"
        )

    def url(self, name: Optional[str]) -> str:
        last_error: Optional[BaseException] = None
        for backend in self.backends:
            try:
                return backend.url(name)
            except Exception as e:
                logger.error(f"Error getting URL {error_text(e)} from {backend}")
                last_error = e
        if last_error is not None:
            raise last_error
        else:
            raise Exception("No backends?")

    def exists(self, name: str) -> bool:
        last_error: Optional[BaseException] = None
        for backend in self.backends:
            try:
                r = backend.exists(name=name)
                if r:
                    return r
            except Exception as e:
                logger.error(
                    f"Error {error_text(e)} checking {file_tag(name)} on {backend}"
                )
                last_error = e
        if last_error is not None:
            raise last_error
        else:
            return False
