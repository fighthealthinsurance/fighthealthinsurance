"""Puts an appeal's plan files into the object store when their save did not.

CombinedStorage.save() passes when any backend takes the file, so an upload
can end with copies only on this pod's own disks: no other pod can read them
and a restart loses them. Only this process's pod has the bytes, so the copy
is made from here, on a thread of its own, a few times over a couple of
minutes. Staff are told (``report``) only of the files still not there.

The bytes are copied as stored (encrypted). A file whose row is gone, or no
longer names it, is never put back. A pod that stops part way says nothing;
the nightly file check (shared_file_check) counts what it left.
"""

import threading
from typing import Any, Callable, Optional, Sequence

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage
from django.db import connections
from loguru import logger

from fighthealthinsurance import storage_health
from fighthealthinsurance.combined_storage import CombinedStorage
from fighthealthinsurance.log_tags import error_text, file_tag

#: A plan file: its PlanDocuments id and stored name.
StoredFile = tuple[Any, str]

#: Uploads repaired at once in one process. Past it, staff are told at once.
MAX_REPAIRS = 8
_slots = threading.BoundedSemaphore(MAX_REPAIRS)


def retry_delays() -> Sequence[float]:
    """Seconds to wait before each try; none turns the repair off."""
    return tuple(getattr(settings, "BUCKET_COPY_RETRY_DELAYS_S", ()))


def repair_in_background(
    files: Sequence[StoredFile], report: Callable[[list[StoredFile]], None]
) -> bool:
    """Try to give each of ``files`` its bucket copy, then call ``report``
    with those still without one, if any. False, with nothing started, when
    the repair is off or no thread is to be had: the caller reports."""
    delays = retry_delays()
    if not delays or not _slots.acquire(blocking=False):
        return False

    def run() -> None:
        try:
            repair(files, report, delays)
        finally:
            _slots.release()
            connections.close_all()

    try:
        threading.Thread(target=run, name="bucket-copy-repair", daemon=True).start()
    except BaseException as e:
        _slots.release()
        if not isinstance(e, Exception):
            raise
        return False
    return True


def repair(
    files: Sequence[StoredFile],
    report: Callable[[list[StoredFile]], None],
    delays: Sequence[float],
) -> None:
    left = list(files)
    for delay in delays:
        threading.Event().wait(delay)
        left = [f for f in left if not _settled(*f)]
        # No connection is held through the next wait.
        connections.close_all()
        if not left:
            logger.info(
                f"{len(files)} appeal plan file(s) have their bucket copy, or are gone"
            )
            return
    report(left)


def _settled(plan_document_id: Any, name: str) -> bool:
    """Whether the file needs nothing more: the bucket holds it, now or
    after this try, or its row is gone and the bucket has no copy left. Never
    raises."""
    try:
        storage = storage_health.stored_file_storage()
        if storage is None:
            return False
        storage.reconnect()
        state = storage_health.bucket_copy_state(name, storage)
        if not still_kept(plan_document_id, name):
            # An earlier try may have written it as it was being deleted, and
            # failed to remove it again. Nothing else ever would.
            if state == storage_health.COPY_HELD:
                _remove(storage, name)
                state = storage_health.bucket_copy_state(name, storage)
            return state in (
                storage_health.COPY_MISSING,
                storage_health.NO_OBJECT_STORE,
            )
        if state == storage_health.COPY_HELD:
            return True
        if state != storage_health.COPY_MISSING:
            return False  # No store, or one not answering: nothing to write to.
        content = _bytes_on_disk(storage, name)
        if content is None:
            logger.warning(f"No local copy of {file_tag(name)} to put in the bucket")
            return False
        return _put(storage, plan_document_id, name, content)
    except Exception as e:
        logger.warning(f"Could not put {file_tag(name)} in the bucket: {error_text(e)}")
        return False


def still_kept(plan_document_id: Any, name: str) -> bool:
    """Whether the row is there and still names this file."""
    from fighthealthinsurance.models import PlanDocuments

    return PlanDocuments.objects.filter(
        pk=plan_document_id, plan_document_enc=name
    ).exists()


def _bytes_on_disk(storage: CombinedStorage, name: str) -> Optional[bytes]:
    for backend in storage.backends:
        if not isinstance(backend, FileSystemStorage):
            continue
        try:
            with backend.open(name, "rb") as stored:
                return bytes(stored.read())
        except FileNotFoundError:
            continue
        except OSError as e:
            logger.warning(f"Could not read {file_tag(name)}: {error_text(e)}")
    return None


def _remove(storage: CombinedStorage, name: str) -> None:
    for backend in storage.backends:
        if not isinstance(backend, FileSystemStorage):
            backend.delete(name)


def _put(
    storage: CombinedStorage, plan_document_id: Any, name: str, content: bytes
) -> bool:
    for backend in storage.backends:
        if isinstance(backend, FileSystemStorage):
            continue
        saved_as = backend.save(name, ContentFile(content))
        if saved_as != name:
            # No row records the other name, so nothing would ever delete it.
            try:
                backend.delete(saved_as)
            except Exception as e:
                logger.warning(
                    f"{file_tag(name)} was also stored as {file_tag(saved_as)}, "
                    f"which could not be removed: {error_text(e)}"
                )
        elif not still_kept(plan_document_id, name):
            # Deleted while it was being copied: the deletion wins.
            backend.delete(name)
            return True
    return storage_health.bucket_copy_state(name, storage) == storage_health.COPY_HELD
