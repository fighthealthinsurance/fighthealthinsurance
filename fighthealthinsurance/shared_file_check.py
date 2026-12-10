"""The nightly check that every shared plan document still has its file,
and that recent appeal plan files have theirs.

Each shared file that should have a stored copy (shared from a file, not
removed) is looked for in the object store, the backend that outlasts the
pods (storage_health.bucket_backends). Each store is listed once
(storage_health.stored_sizes: a billed request per thousand objects, not
two per file as the check used to make), with no key: nothing is read or
decrypted, no text is looked at, and no row is changed. The listing gives
each copy's size, and a Fernet token's length alone says whether it can
be whole (ml_document_extraction.encrypted_length_is_whole). Each file is
counted as one of:

- whole: the size its recorded upload size gives;
- no size recorded: a whole token's length, from a file shared before
  sizes were recorded (stored_size);
- cut short: not a whole token's length;
- wrong size: a whole token's length, but not the size its upload gives;
- missing: no object store holds it;
- unknown: no object store is in the write path, or one could not be
  listed within MAX_SECONDS (a listing stuck from an earlier night holds
  the store's one listing slot, storage_health.file_check_sizes);
- not checked: past the check's bound of MAX_FILES files, or none, when
  MAX_SECONDS was spent before the listing started.

After the shared files, the plan files of appeals from the last
APPEAL_FILE_DAYS days (PlanDocuments, by the appeal's date, newest first)
are looked for in the same listing, inside the same bound, and counted
apart: whole, cut short, missing, unknown or not checked. They record no
upload size, so none is counted as the wrong size.

The counts are kept for the day in SharedPlanDocumentsDay, for staff, and
said in one log line each. The hourly plan documents sweep runs the check once a
UTC day (run_file_check_if_due); check_shared_files runs it by hand.
"""

import datetime
import time
from typing import Optional

from django.utils import timezone
from loguru import logger

from fighthealthinsurance.models import (
    PlanDocuments,
    PolicyDocument,
    SharedPlanDocumentsDay,
)

#: The most files one check looks for, and how long its listings may take
#: together: past the first, the rest are counted as not checked; past the
#: second, the stores not yet answered are unknown. The listing costs the
#: same however many files are looked for; the bound keeps the names held in
#: memory in check. The time ends inside the plan documents worker's
#: shutdown drain.
MAX_FILES = 20000
MAX_SECONDS = 180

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
    listings: list[Optional[dict[str, int]]], name: str, stored_size: Optional[int]
) -> str:
    """A file's verdict from each store's listing (None for a store that
    could not be listed); the first store that holds it decides."""
    from fighthealthinsurance.ml.ml_document_extraction import (
        encrypted_length_is_whole,
        encrypted_size,
    )

    unsure = False
    for sizes in listings:
        if sizes is None:
            unsure = True
            continue
        length = sizes.get(name)
        if length is None:
            continue
        if not encrypted_length_is_whole(length):
            return Day.FILE_CHECK_CUT_SHORT
        if stored_size is None:
            return Day.FILE_CHECK_NO_SIZE
        if length != encrypted_size(stored_size):
            return Day.FILE_CHECK_WRONG_SIZE
        return Day.FILE_CHECK_WHOLE
    return Day.FILE_CHECK_UNKNOWN if unsure else Day.FILE_CHECK_MISSING


def _list_stores(
    backends: list, names: list[str], started: float
) -> list[Optional[dict[str, int]]]:
    """Each store's sizes for ``names``, or None where it could not be
    listed before MAX_SECONDS from ``started`` ran out."""
    from fighthealthinsurance.storage_health import file_check_sizes

    listings: list[Optional[dict[str, int]]] = []
    for backend in backends:
        left = MAX_SECONDS - (time.monotonic() - started)
        if left <= 0:
            listings.append(None)
            continue
        try:
            listings.append(file_check_sizes(backend, left, names))
        except Exception as e:
            logger.warning(f"File check could not list a store: {type(e).__name__}")
            listings.append(None)
    return listings


def check_shared_files() -> dict[str, int]:
    """What the object store holds for each shared file, as counts by
    verdict (module docstring). Reads only; changes no row."""
    from fighthealthinsurance.storage_health import bucket_backends

    counts = {
        name: 0 for name in (*Day.FILE_CHECK_COUNTS, *Day.FILE_CHECK_APPEAL_COUNTS)
    }
    backends = bucket_backends()
    started = time.monotonic()
    shared = list(_files_to_check()[:MAX_FILES])
    room = MAX_FILES - len(shared)
    appeal = list(_appeal_files_to_check()[:room]) if room > 0 else []
    # Counted once, not read row by row; a file removed meanwhile is not
    # among them.
    counts[Day.FILE_CHECK_NOT_CHECKED] = max(0, _files_to_check().count() - len(shared))
    counts[Day.FILE_CHECK_APPEAL_NOT_CHECKED] = max(
        0, _appeal_files_to_check().count() - len(appeal)
    )
    if not backends:
        logger.error("File check: no object store is in the write path")
        counts[Day.FILE_CHECK_UNKNOWN] += len(shared)
        counts[Day.FILE_CHECK_APPEAL_UNKNOWN] += len(appeal)
    elif MAX_SECONDS - (time.monotonic() - started) <= 0:
        counts[Day.FILE_CHECK_NOT_CHECKED] += len(shared)
        counts[Day.FILE_CHECK_APPEAL_NOT_CHECKED] += len(appeal)
    else:
        names = [name for _, name, _ in shared] + [name for _, name in appeal]
        listings = _list_stores(backends, names, started)
        for _, name, stored_size in shared:
            counts[_verdict(listings, name, stored_size)] += 1
        for _, name in appeal:
            counts[_APPEAL_COUNT[_verdict(listings, name, None)]] += 1
    for said, kinds, prefix in (
        ("Shared plan document", Day.FILE_CHECK_COUNTS, "file_check_"),
        ("Appeal plan", Day.FILE_CHECK_APPEAL_COUNTS, "file_check_appeal_"),
    ):
        logger.info(
            f"{said} file check: "
            + ", ".join(f"{name[len(prefix):]} {counts[name]}" for name in kinds)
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
