"""The nightly check that every shared plan document still has its file,
and that recent appeal plan files have theirs.

Each shared file that should have a stored copy (shared from a file, not
removed) is looked for in the object store, the backend that outlasts the
pods (storage_health.bucket_backends): the store is asked for the copy's
size and its last few bytes (a ranged read, never the whole file), each
look bounded by SECONDS_PER_FILE, with no key: nothing is decrypted, no
text is looked at, and no row is changed. Each file is counted as one of:

- whole: a whole encrypted token, the size its recorded upload size gives;
- no size recorded: a whole token, from a file shared before sizes were
  recorded (stored_size);
- cut short: not a whole token's shape
  (ml_document_extraction.encrypted_copy_looks_whole);
- wrong size: whole in shape, but not the size its upload gives;
- missing: no object store holds it;
- unknown: no object store is in the write path, or one could not answer;
- not checked: past the check's bound of MAX_FILES files or MAX_SECONDS.

After the shared files, the plan files of appeals from the last
APPEAL_FILE_DAYS days (PlanDocuments, by the appeal's date, newest first)
are looked for the same way, inside the same bounds, and counted apart:
whole, cut short, missing, unknown or not checked. The first of these
looks that stalls ends them, the rest counted not checked. They wait on
slots of their own (storage_health.appeal_file_look), so a stalled one
never takes a slot from a shared file's check. They record no upload
size, so none is counted as the wrong size.

The counts are kept for the day in SharedPlanDocumentsDay, for staff, and
said in one log line each. The hourly plan documents sweep runs the check once a
UTC day (run_file_check_if_due); check_shared_files runs it by hand.
"""

import datetime
import functools
import time
from typing import Optional

from django.utils import timezone
from loguru import logger

from fighthealthinsurance.models import (
    PlanDocuments,
    PolicyDocument,
    SharedPlanDocumentsDay,
)

#: The most files one check reads, and how long it may take: past either,
#: the rest are counted as not checked. The time ends inside the plan
#: documents worker's shutdown drain.
MAX_FILES = 1000
MAX_SECONDS = 180
#: The longest one file's look in the object store may take; a stalled one
#: is counted unknown and the check goes on.
SECONDS_PER_FILE = 20.0

#: Appeal plan files are checked for appeals this recent.
APPEAL_FILE_DAYS = 30

Day = SharedPlanDocumentsDay

#: A shared file's verdict, as counted for an appeal plan file.
_APPEAL_COUNT = {
    Day.FILE_CHECK_WHOLE: Day.FILE_CHECK_APPEAL_WHOLE,
    Day.FILE_CHECK_NO_SIZE: Day.FILE_CHECK_APPEAL_WHOLE,
    Day.FILE_CHECK_CUT_SHORT: Day.FILE_CHECK_APPEAL_CUT_SHORT,
    Day.FILE_CHECK_MISSING: Day.FILE_CHECK_APPEAL_MISSING,
    Day.FILE_CHECK_UNKNOWN: Day.FILE_CHECK_APPEAL_UNKNOWN,
}


def _files_to_check():
    return (
        PolicyDocument.objects.filter(
            source__in=PolicyDocument.SHARED_FILE_SOURCES,
            document_enc__isnull=False,
        )
        .exclude(document_enc="")
        .exclude(processing_status=PolicyDocument.PROCESSING_REMOVED)
        .order_by("shared_at", "id")
        .values_list("pk", "document_enc", "stored_size")
    )


def _appeal_files_to_check():
    since = timezone.now().date() - datetime.timedelta(days=APPEAL_FILE_DAYS)
    return (
        PlanDocuments.objects.filter(
            plan_document_enc__isnull=False, denial__date__gte=since
        )
        .exclude(plan_document_enc="")
        .order_by("-denial__date", "-pk")
        .values_list("pk", "plan_document_enc")
    )


def _verdict(
    backends: list,
    name: str,
    stored_size: Optional[int],
    seconds: float,
    stalled: Optional[list] = None,
) -> str:
    from fighthealthinsurance.ml.ml_document_extraction import (
        encrypted_shape_is_whole,
        encrypted_size,
    )
    from fighthealthinsurance.storage_health import (
        _probe,
        appeal_file_look,
        stored_length_and_tail,
    )

    unsure = False
    deadline = time.monotonic() + seconds
    for backend in backends:
        # An appeal file's stores share its ``seconds``; a shared file's
        # each get them, as before.
        left = seconds if stalled is None else deadline - time.monotonic()
        if left <= 0:
            unsure = True
            break
        read = functools.partial(stored_length_and_tail, backend, name)
        try:
            if stalled is None:
                found, _ = _probe(backend, left, read)
            else:
                # Slots of its own: a stalled one never takes a shared file's.
                found = appeal_file_look(backend, left, read)
        except Exception as e:
            logger.warning(f"File check could not read a copy: {type(e).__name__}")
            unsure = True
            if stalled is not None and isinstance(e, TimeoutError):
                # No answer in time, or no slot free for the look.
                stalled.append(backend)
            continue
        if found is None:
            continue
        length, tail = found
        if not encrypted_shape_is_whole(length, tail):
            return Day.FILE_CHECK_CUT_SHORT
        if stored_size is None:
            return Day.FILE_CHECK_NO_SIZE
        if length != encrypted_size(stored_size):
            return Day.FILE_CHECK_WRONG_SIZE
        return Day.FILE_CHECK_WHOLE
    return Day.FILE_CHECK_UNKNOWN if unsure else Day.FILE_CHECK_MISSING


def check_shared_files() -> dict[str, int]:
    """What the object store holds for each shared file, as counts by
    verdict (module docstring). Reads only; changes no row."""
    from fighthealthinsurance.storage_health import bucket_backends

    counts = {
        name: 0 for name in (*Day.FILE_CHECK_COUNTS, *Day.FILE_CHECK_APPEAL_COUNTS)
    }
    backends = bucket_backends()
    started = time.monotonic()
    checked: list = []
    for pk, name, stored_size in _files_to_check().iterator(chunk_size=200):
        left = MAX_SECONDS - (time.monotonic() - started)
        if len(checked) >= MAX_FILES or left <= 0:
            # The rest are counted once, not read row by row; a file removed
            # meanwhile is not among them.
            counts[Day.FILE_CHECK_NOT_CHECKED] = (
                _files_to_check().exclude(pk__in=checked).count()
            )
            break
        checked.append(pk)
        if not backends:
            counts[Day.FILE_CHECK_UNKNOWN] += 1
            continue
        seconds = min(SECONDS_PER_FILE, left)
        counts[_verdict(backends, name, stored_size, seconds)] += 1
    # Appeal plan files share what is left of both bounds.
    appeal_checked: list = []
    for pk, name in _appeal_files_to_check().iterator(chunk_size=200):
        left = MAX_SECONDS - (time.monotonic() - started)
        if len(checked) + len(appeal_checked) >= MAX_FILES or left <= 0:
            counts[Day.FILE_CHECK_APPEAL_NOT_CHECKED] = (
                _appeal_files_to_check().exclude(pk__in=appeal_checked).count()
            )
            break
        appeal_checked.append(pk)
        if not backends:
            counts[Day.FILE_CHECK_APPEAL_UNKNOWN] += 1
            continue
        seconds = min(SECONDS_PER_FILE, left)
        stalled: list = []
        verdict = _verdict(backends, name, None, seconds, stalled=stalled)
        counts[_APPEAL_COUNT[verdict]] += 1
        if stalled:
            # A look that stalls keeps its thread and its slot: stop here,
            # so one night leaves one stuck thread at most.
            counts[Day.FILE_CHECK_APPEAL_NOT_CHECKED] = (
                _appeal_files_to_check().exclude(pk__in=appeal_checked).count()
            )
            break
    if not backends:
        logger.error("File check: no object store is in the write path")
    for said, names, prefix in (
        ("Shared plan document", Day.FILE_CHECK_COUNTS, "file_check_"),
        ("Appeal plan", Day.FILE_CHECK_APPEAL_COUNTS, "file_check_appeal_"),
    ):
        logger.info(
            f"{said} file check: "
            + ", ".join(f"{name[len(prefix):]} {counts[name]}" for name in names)
        )
    return counts


def record(day: datetime.date, counts: dict[str, int]) -> None:
    """Keep ``counts`` as the day's file check counts."""
    for name, count in counts.items():
        Day.objects.update_or_create(day=day, name=name, defaults={"count": count})


def run_file_check_if_due(today: Optional[datetime.date] = None) -> bool:
    """Run today's check unless it ran already today, and keep its counts.
    True when it ran. The day is claimed first, so two sweeps at once run
    one check; a check that raises gives the claim back."""
    from fighthealthinsurance.shared_plan_documents import give_back, reserve

    today = today or timezone.now().date()
    claimed = reserve(Day.FILE_CHECK, 1, 1)
    if claimed is None:
        return False
    try:
        record(today, check_shared_files())
    except Exception as e:
        give_back(Day.FILE_CHECK, 1, claimed)
        logger.error(f"The shared plan document file check failed: {type(e).__name__}")
        return False
    return True
