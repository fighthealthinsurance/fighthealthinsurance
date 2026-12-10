import os
import shutil
import tempfile
from typing import IO, Any, List, Optional

from django.core.files.base import File
from django.core.files.storage import FileSystemStorage, Storage
from django.utils.crypto import get_random_string

from loguru import logger
from stopit import ThreadingTimeout as Timeout

from fighthealthinsurance.log_tags import error_text, file_tag

#: How long one backend may take to store a file: this long for any file,
#: and this much longer for each megabyte, so a large upload on a slow volume
#: is not cut off mid-write. stopit only interrupts between Python
#: statements, so a backend blocked in one system call is not stopped by it.
SAVE_TIMEOUT_SECONDS = 6.0
SAVE_SECONDS_PER_MEGABYTE = 1.0

#: open() keeps a local copy of a file it had to fetch from an object store
#: only while the local disk keeps at least this much room, both of them, so
#: the copies never push a node into disk pressure.
CACHE_MIN_FREE_BYTES = 2 * 1024 * 1024 * 1024
CACHE_MIN_FREE_FRACTION = 0.15
#: The chunk a fetched file is copied to the local disk in.
CACHE_COPY_CHUNK = 1024 * 1024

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


def save_timeout_seconds(content: Any) -> float:
    """The time one backend gets to store ``content``, by its size when it has one."""
    try:
        size = content.size
    except Exception:
        size = None
    if not isinstance(size, (int, float)) or size <= 0:
        return SAVE_TIMEOUT_SECONDS
    return SAVE_TIMEOUT_SECONDS + SAVE_SECONDS_PER_MEGABYTE * size / (1024 * 1024)


class CombinedStorage(Storage):
    """A combined storage backend that uses timeouts.

    save() writes every backend under one name it makes unique first
    (``unique_name``), so no backend has to pick another name for it.
    """

    backends: List[Storage]

    def __init__(self, *args: Optional[Storage]):
        self.backends = [x for x in args if x is not None]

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
        last_error: Optional[BaseException] = None
        error_list: List[BaseException] = []
        for index, backend in enumerate(self.backends):
            result: Optional[File] = None
            try:
                with Timeout(2.0) as _timeout_ctx:
                    result = backend.open(name, mode=mode)
                    assert isinstance(
                        result, File
                    ), "Opened object is not a File instance."
            except Exception as e:
                error_list.append(e)
                logger.warning(
                    f"Error opening {file_tag(name)} {mode} on backend {backend} from {self.backends}: {error_text(e)}"
                )
                last_error = e
                continue
            if result is None:
                # stopit swallows its timeout: the next backend is tried.
                continue
            if mode == "rb" and not isinstance(backend, FileSystemStorage):
                return self._keep_local_copy(name, result, backend, index)
            return result
        if last_error is not None:
            logger.error(
                f"Opening {file_tag(name)} failed on all backends -- {self.backends} w/ errors {[error_text(e) for e in error_list]} -- raising {error_text(last_error)}"
            )
            raise last_error
        else:
            raise Exception("No backends errored but still did not succeed.")

    def _keep_local_copy(
        self, name: str, fetched: File, source: Storage, source_index: int
    ) -> File:
        """``fetched``, the file as ``source`` (an object store) gave it, after
        keeping its stored bytes (still encrypted) on the first local disk
        that open() tries before ``source``, so the next open() on this pod
        reads the disk rather than fetching it again: every fetch from the
        bucket is a billed request and a download. The pod's disk empties on
        restart, and delete() removes this copy like the others. Never
        fails the open: when the copy cannot be made, the fetched file is
        handed back as it is (or fetched again, when it cannot be rewound).
        """
        cache = next(
            (
                b
                for b in self.backends[:source_index]
                if isinstance(b, FileSystemStorage)
            ),
            None,
        )
        if cache is not None:
            try:
                if self._copy_to_disk(cache, name, fetched):
                    try:
                        fetched.close()
                    except Exception:
                        pass
                    return cache.open(name, "rb")
            except Exception as e:
                logger.warning(
                    f"Could not keep a local copy of {file_tag(name)} from {source}: {error_text(e)}"
                )
        try:
            fetched.seek(0)
            return fetched
        except Exception:
            try:
                fetched.close()
            except Exception:
                pass
            return source.open(name, "rb")

    def _copy_to_disk(self, cache: FileSystemStorage, name: str, fetched: File) -> bool:
        """Write ``fetched``'s bytes under ``name`` on ``cache``. False, and
        nothing written, when the disk is too full to keep it. The bytes go
        to a temporary file first and take the name in one rename, so a
        reader never finds part of a file under it."""
        path = cache.path(name)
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
                shutil.copyfileobj(fetched, out, CACHE_COPY_CHUNK)
            mode = getattr(cache, "file_permissions_mode", None)
            if mode is not None:
                os.chmod(partial, mode)
            os.replace(partial, path)
        except BaseException:
            try:
                os.unlink(partial)
            except OSError:
                pass
            raise
        return True

    def delete(self, name: str) -> None:
        """Delete the file from every backend, since save() writes to all of them.

        A backend without a copy is fine. Each failure is logged, and the
        last one is raised only when no backend deleted the file.
        """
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
        if last_error is not None and not deleted:
            raise last_error

    def _delete_from(self, backend: Storage, name: str) -> bool:
        """Delete the backend's copy; False when it had none."""
        had = False
        with Timeout(2.0) as timeout_ctx:
            # FileSystemStorage.delete returns quietly for a missing file.
            had = backend.exists(name)
            if had:
                backend.delete(name)
        # stopit swallows the timeout, so check the context instead.
        if not timeout_ctx:
            raise TimeoutError(f"Timed out deleting {file_tag(name)} from {backend}")
        return had

    def save(
        self, name: Optional[str], content: IO[Any], max_length: Optional[int] = None
    ) -> str:
        l: Optional[str] = None
        last_error: Optional[BaseException] = None
        error_list: List[BaseException] = []
        correct_size(content)
        try:
            expected = getattr(content, "size")
        except Exception:
            expected = None
        seconds = save_timeout_seconds(content)
        wrong_size: Optional[OSError] = None
        written: List[Storage] = []
        if name:
            name = unique_name(name, max_length)
        for backend in self.backends:
            stored: Optional[str] = None
            saved = False
            target_name = name if l is None else l
            # Whether this name is already taken on the backend BEFORE we
            # write. A timed-out save never returns the name it chose, and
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
                with Timeout(seconds) as timeout_ctx:
                    # Only overwrite l if we have not yet saved but always try and save.
                    if l is None:
                        l = backend.save(
                            name=name, content=content, max_length=max_length
                        )
                    else:
                        # One name everywhere, so open() and delete() find every copy.
                        stored = backend.save(
                            name=l, content=content, max_length=max_length
                        )
                    saved = True
            except Exception as e:
                logger.warning(f"Error saving {error_text(e)} to {backend}")
                error_list.append(e)
                last_error = e
            # stopit swallows the timeout, so check the context instead. A
            # write cut off part way leaves a partial file under the name the
            # others will use, and open() returns the first copy it finds, so
            # that partial copy is removed rather than kept -- but ONLY when
            # the name was free before this write, since otherwise the bytes
            # under it are a different, pre-existing document.
            if not timeout_ctx:
                timed_out = TimeoutError(
                    f"Timed out after {seconds:g}s saving {file_tag(name or '')} to {backend}"
                )
                logger.warning(f"Error saving {error_text(timed_out)} to {backend}")
                error_list.append(timed_out)
                last_error = timed_out
                if target_name and created_here:
                    self._remove_partial_copy(backend, target_name)
                else:
                    logger.warning(
                        f"{backend} may hold a partial copy from a timed-out save of "
                        f"{file_tag(target_name or '')} under a name we cannot see; "
                        "left in place so a pre-existing document is not deleted"
                    )
                continue
            if l is not None and stored is not None and stored != l:
                self._remove_renamed_copy(backend, l, stored)
                continue
            if l is None or not saved:
                continue
            # Storage.save never overwrites, so the name it returned is a copy
            # this save made, whatever ``created_here`` found beforehand.
            written.append(backend)
            if self._wrong_size(backend, l, expected):
                short = OSError(
                    f"{backend} stored {file_tag(l)} at a size other than the {expected} bytes it was given"
                )
                logger.error(error_text(short))
                error_list.append(short)
                last_error = short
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
            with Timeout(2.0):
                stored = backend.size(name)
        except Exception as e:
            logger.debug(
                f"Could not check the size of {file_tag(name)} on {backend}: {error_text(e)}"
            )
            return False
        if not isinstance(stored, int) or isinstance(stored, bool):
            return False
        return stored != expected

    def _name_in_use(self, backend: Storage, name: Optional[str]) -> bool:
        """Whether ``name`` already names a file on ``backend``, under a short
        timeout. A name we can't check is reported in use, so a save that
        times out over it is never followed by a delete."""
        if not name:
            return True
        with Timeout(2.0) as timeout_ctx:
            in_use = backend.exists(name)
        if not timeout_ctx:
            raise TimeoutError(f"Timed out checking {file_tag(name)} on {backend}")
        return bool(in_use)

    def _remove_partial_copy(self, backend: Storage, name: Optional[str]) -> None:
        """Best effort: a file the timed-out write left behind is removed, so a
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
                with Timeout(2.0) as _timeout_ctx:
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
                with Timeout(2.0) as _timeout_ctx:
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
