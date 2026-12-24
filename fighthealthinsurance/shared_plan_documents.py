"""Plan documents people share with us for research.

Each shared file is one encrypted PolicyDocument marked with where it came
from (``source``) and the date of the agreement it was shared under. This
module stores them, with a fingerprint of each file so repeats can be
counted, and holds the limits every way in shares: a signed timestamp that
each upload form carries, a daily budget per visitor and for everyone, and a
daily count of share page submissions per address (take_share_place).
The share page has its own budget for everyone, and copies shared from other
pages have theirs, so neither uses the other's room. A budget for everyone is
taken in one conditional database update (reserve), so shares landing at the
same moment can't all fit in the same room.

People share here in three ways: the share page, and the opt-in box on
Explain Policy and on the appeal's plan documents step, which shares a copy
of what was uploaded there. The share page also takes links to public pages
with the plan's documents: one row each, with no file and the link stored
encrypted, that nothing reads or fetches and no budget counts. A removal request deletes a person's shared
files and links and keeps what they told us about the plan
(remove_shared_documents).
"""

import datetime
import hashlib
import hmac
import re
import time
import uuid
from collections import Counter
from typing import Any, Callable, Mapping, NamedTuple, Optional, Sequence
from urllib.parse import urlsplit, urlunsplit

from django.conf import settings
from django.core import signing
from django.core.cache import cache
from django.core.files.uploadedfile import UploadedFile
from django.db import IntegrityError, transaction
from django.db.models import Case, Count, F, PositiveIntegerField, Q, QuerySet, When
from django.db.models.functions import Greatest
from django.http import HttpRequest
from django.utils import timezone
from loguru import logger

from fighthealthinsurance import consent, temporal_client
from fighthealthinsurance.chat_forms import policy_document_extension
from fighthealthinsurance.models import (
    PolicyDocument,
    PolicyDocumentAnalysis,
    SharedPlanDocumentsDay,
    delete_policy_document_file_on_commit,
)

# ---- The signed timestamp on each upload form --------------------------------

_RENDER_SALT = "fhi.share-plan-documents.v1"
#: A person needs longer than this to choose files; a script often doesn't.
RENDER_MIN_SECONDS = 3
#: A page left open longer than this is sent again.
RENDER_MAX_AGE_SECONDS = 2 * 24 * 60 * 60
TRY_AGAIN = "Please choose your files and press Share again."


def render_token(at: Optional[float] = None) -> str:
    """A signed note of when the form was drawn, for its hidden "rendered"."""
    return signing.dumps(int(time.time() if at is None else at), salt=_RENDER_SALT)


def render_token_ok(value: Optional[str]) -> bool:
    """True when ``value`` is a token we signed, at least RENDER_MIN_SECONDS
    and at most RENDER_MAX_AGE_SECONDS old."""
    try:
        rendered_at = signing.loads(
            value or "", salt=_RENDER_SALT, max_age=RENDER_MAX_AGE_SECONDS
        )
    except signing.BadSignature:
        return False
    if not isinstance(rendered_at, int):
        return False
    age = time.time() - rendered_at
    return RENDER_MIN_SECONDS <= age <= RENDER_MAX_AGE_SECONDS


# ---- How much may be shared in a day ----------------------------------------

_SESSION_KEY = "shared_plan_documents_today"
SESSION_LIMIT_MESSAGE = (
    "You've shared a lot today. Thank you! Please share the rest tomorrow."
)
DAILY_LIMIT_MESSAGE = "We've had a lot of documents today. Please try again tomorrow."


def _session_files_per_day() -> int:
    return int(getattr(settings, "SHARED_PLAN_DOCUMENTS_SESSION_DAILY_FILES", 200))


def _session_bytes_per_day() -> int:
    return int(getattr(settings, "SHARED_PLAN_DOCUMENTS_SESSION_DAILY_BYTES", 1024**3))


def _files_per_day() -> int:
    return int(getattr(settings, "SHARED_PLAN_DOCUMENTS_DAILY_FILES", 1000))


def _links_per_day() -> int:
    return int(getattr(settings, "SHARED_PLAN_DOCUMENTS_DAILY_LINKS", 200))


def _opt_in_files_per_day() -> int:
    return int(getattr(settings, "SHARED_PLAN_DOCUMENTS_OPT_IN_DAILY_FILES", 1000))


def _budget(source: str) -> tuple[str, int]:
    """The budget for everyone that shares from ``source`` count against,
    and its daily limit: the share page's, or the one for opt-in copies."""
    if source == PolicyDocument.SOURCE_SHARED:
        return SharedPlanDocumentsDay.FILES, _files_per_day()
    return SharedPlanDocumentsDay.OPT_IN_FILES, _opt_in_files_per_day()


def _today() -> str:
    return timezone.now().date().isoformat()


def _used_today(request: HttpRequest) -> dict[str, int]:
    used = request.session.get(_SESSION_KEY)
    if not isinstance(used, dict) or used.get("day") != _today():
        return {"files": 0, "bytes": 0}
    return {"files": int(used.get("files", 0)), "bytes": int(used.get("bytes", 0))}


def _taken_today(name: str) -> int:
    """How much of today's ``name`` budget for everyone has been taken."""
    used = (
        SharedPlanDocumentsDay.objects.filter(day=timezone.now().date(), name=name)
        .values_list("count", flat=True)
        .first()
    )
    return used or 0


def shared_today(source: str = PolicyDocument.SOURCE_SHARED) -> int:
    """Files counted since midnight UTC against the budget for everyone that
    ``source`` shares from: the share page's by default."""
    return _taken_today(_budget(source)[0])


def reserve(
    name: str, amount: int, limit: int, day: Optional[datetime.date] = None
) -> Optional[datetime.date]:
    """Take ``amount`` from today's ``name`` budget of ``limit`` (or
    ``day``'s). Returns the day it was taken from, or None when it doesn't
    fit. The check and the count are one update, so every pod sees the same
    room."""
    day = day or timezone.now().date()
    if amount > limit:
        return None
    SharedPlanDocumentsDay.objects.get_or_create(day=day, name=name)
    taken = SharedPlanDocumentsDay.objects.filter(
        day=day, name=name, count__lte=limit - amount
    ).update(count=F("count") + amount)
    return day if taken else None


def give_back(name: str, amount: int, day: datetime.date) -> None:
    """Return what reserve took, when what it was for didn't happen."""
    SharedPlanDocumentsDay.objects.filter(day=day, name=name).update(
        count=Greatest(F("count") - amount, 0, output_field=PositiveIntegerField())
    )


class OverDailyBudget(Exception):
    """Today's budget for everyone has no room for these files."""


def daily_limit_problem(
    request: HttpRequest,
    files: Sequence[UploadedFile],
    source: str = PolicyDocument.SOURCE_SHARED,
) -> Optional[str]:
    """None when ``files`` fit today's budgets, else what to tell the person.

    The visitor's own budget is generous for a person with many documents.
    The budget for everyone that ``source`` counts against is shared by
    every visitor.
    """
    used = _used_today(request)
    size = sum(f.size or 0 for f in files)
    if (
        used["files"] + len(files) > _session_files_per_day()
        or used["bytes"] + size > _session_bytes_per_day()
    ):
        return SESSION_LIMIT_MESSAGE
    name, limit = _budget(source)
    if _taken_today(name) + len(files) > limit:
        return DAILY_LIMIT_MESSAGE
    return None


def note_shared(request: HttpRequest, files: Sequence[UploadedFile]) -> None:
    """Count ``files`` against this visitor's budget for today."""
    used = _used_today(request)
    request.session[_SESSION_KEY] = {
        "day": _today(),
        "files": used["files"] + len(files),
        "bytes": used["bytes"] + sum(f.size or 0 for f in files),
    }


# ---- How many shares one address may send in a day --------------------------

# Counted the way the assistant terms page counts agreements
# (assistant_ip_limit): Cloudflare's address, an IPv6 address by its /64,
# kept only as a keyed digest of the address and the day. Each address's
# count is a row of the share page's daily counts, named by that digest.
_PER_ADDRESS_LABEL = b"fhi-shared-plan-documents-per-ip-v1"
_BUDGET_NAMES = (
    SharedPlanDocumentsDay.FILES,
    SharedPlanDocumentsDay.LINKS,
    SharedPlanDocumentsDay.OPT_IN_FILES,
    SharedPlanDocumentsDay.REMINDERS,
    *SharedPlanDocumentsDay.DROPPED,
    SharedPlanDocumentsDay.STAFF_SUMMARY,
    SharedPlanDocumentsDay.STAFF_SUMMARY_TRIES,
    SharedPlanDocumentsDay.STAFF_SUMMARY_DONE,
    *SharedPlanDocumentsDay.STAFF_SUMMARY_TOLD,
    SharedPlanDocumentsDay.FILE_CHECK,
    *SharedPlanDocumentsDay.FILE_CHECK_COUNTS,
    SharedPlanDocumentsDay.NO_BUCKET_SHARE_PAGE,
    SharedPlanDocumentsDay.NO_BUCKET_OPT_IN,
    SharedPlanDocumentsDay.NO_BUCKET_APPEAL_PLAN,
    SharedPlanDocumentsDay.BUCKET_UNKNOWN_APPEAL_PLAN,
    *SharedPlanDocumentsDay.FILE_CHECK_APPEAL_COUNTS,
)


class SharePlace(NamedTuple):
    name: str
    day: datetime.date


def _shares_per_address() -> int:
    return int(getattr(settings, "SHARED_PLAN_DOCUMENTS_DAILY_SHARES_PER_ADDRESS", 10))


def take_share_place(request: HttpRequest) -> Optional[SharePlace]:
    """Count one share, of files, links or both, from this visitor's address
    today, or None when the address has had its shares for the day. Earlier
    days' address rows are deleted first, so none outlives its day."""
    from fighthealthinsurance import assistant_ip_limit, client_network

    today = timezone.now().date()
    _drop_past_address_rows(today)
    name = client_network.period_key(
        _PER_ADDRESS_LABEL, today.isoformat(), assistant_ip_limit.address_of(request)
    )
    day = reserve(name, 1, _shares_per_address())
    return SharePlace(name, day) if day else None


def _drop_past_address_rows(today: datetime.date) -> None:
    SharedPlanDocumentsDay.objects.filter(day__lt=today).exclude(
        name__in=_BUDGET_NAMES
    ).delete()


def give_back_share_place(place: SharePlace) -> None:
    """Return the place of a share that wasn't saved."""
    give_back(place.name, 1, place.day)


# Posts with files from one address, counted before any file is read, so
# slow checks can't be repeated without end. Kept apart from the shares: a
# refused upload takes an attempt, never a share.
_ATTEMPTS_LABEL = b"fhi-shared-plan-documents-attempts-v1"
ATTEMPTS_PREFIX = "attempts-"


def _attempts_per_address() -> int:
    return int(
        getattr(settings, "SHARED_PLAN_DOCUMENTS_DAILY_ATTEMPTS_PER_ADDRESS", 30)
    )


def take_upload_attempt(request: HttpRequest) -> bool:
    """Count one post with files from this visitor's address today. False
    when the address has used today's attempts. Never given back."""
    from fighthealthinsurance import assistant_ip_limit, client_network

    today = timezone.now().date()
    _drop_past_address_rows(today)
    digest = client_network.period_key(
        _ATTEMPTS_LABEL, today.isoformat(), assistant_ip_limit.address_of(request)
    )
    name = (ATTEMPTS_PREFIX + digest)[:64]
    return reserve(name, 1, _attempts_per_address()) is not None


# ---- Storing shared files ---------------------------------------------------

# Name the SECRET_KEY sub-keys, so these digests match no other feature's.
_FINGERPRINT_LABEL = b"fhi.shared-plan-document-fingerprint.v1"
_LINK_FINGERPRINT_LABEL = b"fhi.shared-plan-document-link-fingerprint.v1"


def _keyed_digest(label: bytes) -> "hmac.HMAC":
    secret = settings.SECRET_KEY
    if isinstance(secret, str):
        secret = secret.encode("utf-8")
    key = hmac.new(secret, label, hashlib.sha256).digest()
    return hmac.new(key, digestmod=hashlib.sha256)


def file_fingerprint(file: UploadedFile, label: bytes) -> str:
    """A keyed SHA-256 of the file's contents under the SECRET_KEY sub-key
    named by ``label``, the same for the same file and label.

    Keyed, so someone holding a file can't check it against our table
    without our key. Reads in chunks and leaves the file rewound.
    """
    digest = _keyed_digest(label)
    for chunk in file.chunks():
        digest.update(chunk)
    file.seek(0)
    return digest.hexdigest()


def fingerprint(file: UploadedFile) -> str:
    """A shared file's fingerprint (file_fingerprint), for counting repeats."""
    return file_fingerprint(file, _FINGERPRINT_LABEL)


def appeal_copy_key(source: str, hashed_email: Optional[str], digest: str) -> str:
    """The key that lets one address keep one shared copy of one file from
    its appeals (PolicyDocument.appeal_copy_key); "" for any other row."""
    if source != PolicyDocument.SOURCE_SHARED_APPEAL or not hashed_email or not digest:
        return ""
    return hashlib.sha256(f"{hashed_email}:{digest}".encode()).hexdigest()


def link_fingerprint(link: str) -> str:
    """A keyed SHA-256 of a shared link, the same for the same page however
    it was typed: the scheme and site in lower case, with no #part and no
    slash at the end. The link itself is stored encrypted, which differs on
    every save, so repeats are found by this."""
    parts = urlsplit(link.strip())
    normal = urlunsplit(
        (
            parts.scheme.lower(),
            parts.netloc.lower(),
            parts.path.rstrip("/"),
            parts.query,
            "",
        )
    )
    digest = _keyed_digest(_LINK_FINGERPRINT_LABEL)
    digest.update(normal.encode("utf-8"))
    return digest.hexdigest()


class NoBucketCopy(Exception):
    """A shared file was stored only on a pod's own disk, which empties on
    restart, so the save does not count."""


def _require_bucket_copy(doc: PolicyDocument) -> None:
    # Only where it is on (SHARED_FILES_NEED_BUCKET_COPY): the other
    # backends' copies are on pod disks, and a save that leaves only those
    # would be lost on the next restart, quietly.
    if not getattr(settings, "SHARED_FILES_NEED_BUCKET_COPY", False):
        return
    from fighthealthinsurance.storage_health import bucket_backends, has_bucket_copy

    name = doc.document_enc.name
    if not bucket_backends():
        if _object_store_configured():
            # Configured, but its client failed at startup: the file would
            # be on pod disks only.
            logger.error(
                f"The object store is configured but not running; shared file "
                f"{doc.pk} not saved"
            )
            raise NoBucketCopy()
        # A setup with no object store at all would refuse every share on
        # the site; it saves as before, and says so loudly.
        logger.error(f"No object store is configured; shared file {doc.pk} kept anyway")
        return
    if not has_bucket_copy(name):
        logger.error(f"Shared file {doc.pk} has no bucket copy; not saved")
        _remove_bucket_copies(name)
        raise NoBucketCopy()


def note_appeal_plan_file_copies(files: Sequence[tuple[Any, str]]) -> None:
    """Look for the bucket copies of an upload's appeal plan files (row id,
    stored name): the other backends' copies are on pod disks. Files without
    one, or whose store could not answer, are tried again in the background
    (bucket_copy_repair), and staff are told of those still without one
    after that, or at once where the repair is off. The upload is kept
    either way. Never raises."""
    try:
        from fighthealthinsurance import bucket_copy_repair

        missing, unknown, connected = _without_bucket_copy(files)
        if not missing and not unknown:
            return
        if bucket_copy_repair.repair_in_background(
            [*missing, *unknown], _tell_staff_of_bucket_copies
        ):
            logger.warning(
                f"{len(missing) + len(unknown)} appeal plan file(s) have no "
                "confirmed bucket copy yet; trying again in the background"
            )
            return
        _say_bucket_copies(missing, unknown, connected)
    except Exception as e:
        logger.warning(
            f"Could not check an appeal plan file's bucket copy: {type(e).__name__}"
        )


def _tell_staff_of_bucket_copies(files: Sequence[tuple[Any, str]]) -> None:
    """Say which of ``files`` still have no bucket copy, and apart from them
    those deleted meanwhile whose copy could not be removed. Never raises."""
    try:
        from fighthealthinsurance.bucket_copy_repair import still_kept

        kept = []
        for file in files:
            try:
                row_kept = still_kept(*file)
            except Exception as e:
                # Not known to be deleted, so still reported if it is missing.
                logger.warning(f"Could not look up a plan file: {type(e).__name__}")
                row_kept = True
            if row_kept:
                kept.append(file)
            else:
                _say_deleted_copy_left(*file)
        _say_bucket_copies(*_without_bucket_copy(kept))
    except Exception as e:
        logger.warning(
            f"Could not check an appeal plan file's bucket copy: {type(e).__name__}"
        )


def _say_deleted_copy_left(plan_document_id: Any, name: str) -> None:
    """Report a deleted file's bucket copy that is, or may be, still there.
    No row names it, so no check finds it later. ``file`` is the keyed tag
    log lines use (log_tags.file_tag), never the name."""
    from fighthealthinsurance import storage_health
    from fighthealthinsurance.log_tags import file_tag
    from fighthealthinsurance.reliability_events import capture_reliability_event

    if storage_health.bucket_copy_state(name) not in (
        storage_health.COPY_HELD,
        storage_health.COPY_UNKNOWN,
    ):
        return
    logger.warning(
        f"The bucket copy of deleted appeal plan file {plan_document_id} "
        f"({file_tag(name)}) could not be removed"
    )
    capture_reliability_event(
        "appeal_plan_file_deleted_copy_left",
        plan_document_id=plan_document_id,
        file=file_tag(name),
    )


def _without_bucket_copy(
    files: Sequence[tuple[Any, str]],
) -> tuple[list[tuple[Any, str]], list[tuple[Any, str]], bool]:
    """The files the object store does not hold, those it could not answer
    for, and whether there is a store in use at all. The whole upload gets
    one EXISTS_TIMEOUT_S; once it is spent, or the store cannot say for one
    file, the rest are not asked about. A setup with no object store at all
    has nothing missing."""
    from fighthealthinsurance import storage_health

    deadline = time.monotonic() + storage_health.EXISTS_TIMEOUT_S
    missing: list[tuple[Any, str]] = []
    unknown: list[tuple[Any, str]] = []
    connected = True
    for file in files:
        left = deadline - time.monotonic()
        if unknown or left <= 0:
            unknown.append(file)
            continue
        state = storage_health.bucket_copy_state(file[1], seconds=left)
        if state == storage_health.NO_OBJECT_STORE:
            if not _object_store_configured():
                return [], [], False
            connected = False
            missing.append(file)
        elif state == storage_health.COPY_MISSING:
            missing.append(file)
        elif state == storage_health.COPY_UNKNOWN:
            unknown.append(file)
    return missing, unknown, connected


def _say_bucket_copies(
    missing: Sequence[tuple[Any, str]],
    unknown: Sequence[tuple[Any, str]],
    connected: bool,
) -> None:
    """Count and report files with no bucket copy, and apart from them,
    never as missing, those the store could not answer for. One event of
    each kind, with the first row's id and how many. A missing file's event
    says why: ``not_connected`` when the store is configured but could not
    be reached since this process started, ``write_failed`` otherwise."""
    from fighthealthinsurance.reliability_events import capture_reliability_event

    # Warnings: the event is the one alert for each.
    if missing:
        first = missing[0][0]
        logger.warning(
            f"{len(missing)} appeal plan file(s) have no bucket copy, "
            f"the first {first}"
        )
        note_count(SharedPlanDocumentsDay.NO_BUCKET_APPEAL_PLAN, len(missing))
        capture_reliability_event(
            "appeal_plan_file_no_bucket_copy",
            plan_document_id=first,
            files=len(missing),
            reason="write_failed" if connected else "not_connected",
        )
    if unknown:
        # A store that is down fails the save and this check alike.
        first = unknown[0][0]
        logger.warning(
            f"Could not tell whether {len(unknown)} appeal plan file(s) "
            f"have a bucket copy, the first {first}"
        )
        note_count(SharedPlanDocumentsDay.BUCKET_UNKNOWN_APPEAL_PLAN, len(unknown))
        capture_reliability_event(
            "appeal_plan_file_bucket_copy_unknown",
            plan_document_id=first,
            files=len(unknown),
        )


def _object_store_configured() -> bool:
    # The settings Prod builds its object store from (EXTERNAL_STORAGE_B).
    return all(
        getattr(settings, key, None)
        for key in (
            "MINIO_STORAGE_ENDPOINT",
            "MINIO_STORAGE_ACCESS_KEY",
            "MINIO_STORAGE_SECRET_KEY",
            "MINIO_STORAGE_MEDIA_BUCKET_NAME",
        )
    )


def _remove_bucket_copies(name: str) -> None:
    # The rollback's cleanup deletes only where a store says it has the file,
    # and an object store says no when it can't answer, so a copy written
    # before it stopped answering is removed outright here. The store's HTTP
    # client limits how long each delete can take.
    from fighthealthinsurance.storage_health import bucket_backends

    for backend in bucket_backends():
        try:
            backend.delete(name)
        except Exception as e:
            logger.warning(f"Could not remove a bucket copy: {type(e).__name__}")


def save_shared_documents(
    files: Sequence[UploadedFile],
    *,
    source: str,
    details: Mapping[str, Any],
    hashed_email: Optional[str],
    document_type: str = "other",
    links: Sequence[str] = (),
    contact_email: str = "",
    consent_version: Optional[datetime.date] = None,
) -> list[PolicyDocument]:
    """One encrypted PolicyDocument per file, each marked received, and one
    per link (checked by the form), marked a link and stored encrypted with
    a keyed hash of it (link_fingerprint), all in one batch, all or
    none. Only stores: no model reads the files here, and nothing ever
    fetches a link. Once the rows commit, the files' reading is started on
    Temporal when it is on (temporal_client.dispatch_shared_plan_documents),
    away from the request. Links count against a budget of their own.

    ``details`` holds what is known about the plan: plan_category,
    plan_year, state, insurer_name, insurer_name_source, employer_name, premium_amount,
    premium_period, who_is_covered, insurance_company_obj and
    insurance_plan_obj, each optional. Raises OverDailyBudget, storing
    nothing, when today's budget for everyone from ``source`` has no room
    for the files, or the links' budget has none for the links.

    With SHARED_FILES_NEED_BUCKET_COPY (on in Prod), a file counts as saved
    only once the object store holds it; otherwise the save raises
    NoBucketCopy and stores nothing, as it would for any failed save. Each
    file's size as uploaded is kept (stored_size) for the nightly file check
    (shared_file_check).

    ``contact_email`` is kept, encrypted, only for a share from the share
    page itself, never for a copy shared from another page. A typed
    employer_name that matches a company on the list links it, marked as
    the person's (plan_sponsors.link_typed_employer).
    """
    shared = {
        "source": source,
        "document_type": document_type,
        "plan_category": details.get("plan_category") or "unknown",
        "hashed_email": hashed_email or None,
        # A retried copy keeps the version its box was ticked under.
        "shared_consent_version": consent_version or consent.SHARING_VERSION,
        "shared_at": timezone.now(),
        "share_batch": uuid.uuid4(),
        "plan_year": details.get("plan_year"),
        "state": details.get("state") or "",
        "insurer_name": (details.get("insurer_name") or "").strip()[:200],
        "insurer_name_source": details.get("insurer_name_source") or "",
        "employer_name": (details.get("employer_name") or "").strip()[:200],
        "premium_amount": details.get("premium_amount"),
        "premium_period": details.get("premium_period") or "",
        "who_is_covered": details.get("who_is_covered") or "",
        "insurance_company_obj": details.get("insurance_company_obj"),
        "insurance_plan_obj": details.get("insurance_plan_obj"),
        "processing_status": PolicyDocument.PROCESSING_RECEIVED,
        "contact_email": (
            contact_email.strip()[:300]
            if source == PolicyDocument.SOURCE_SHARED
            else ""
        ),
    }
    budget, limit = _budget(source)
    day = reserve(budget, len(files), limit) if files else None
    if files and day is None:
        raise OverDailyBudget()
    links_day = (
        reserve(SharedPlanDocumentsDay.LINKS, len(links), _links_per_day())
        if links
        else None
    )
    if links and links_day is None:
        if day is not None:
            give_back(budget, len(files), day)
        raise OverDailyBudget()
    saved: list[PolicyDocument] = []
    try:
        with transaction.atomic():
            for uploaded in files:
                digest = fingerprint(uploaded)
                key = appeal_copy_key(source, hashed_email or None, digest)
                # Looked up before anything is written: no path here deletes
                # a file, so none is written that is not kept.
                standing = _copy_with_key(key)
                if (
                    standing is not None
                    and standing.processing_status
                    != PolicyDocument.PROCESSING_UNREADABLE
                ):
                    # This address shared this file from an appeal already,
                    # and that copy stands: one is enough.
                    if day is not None:
                        give_back(budget, 1, day)
                    continue
                doc = PolicyDocument(**shared)
                doc.fingerprint = digest
                doc.appeal_copy_key = key
                # A neutral name, since the person's own file name can carry theirs.
                ext = policy_document_extension(uploaded.name or "")
                uploaded.name = f"shared-{doc.id.hex}{ext}"
                doc.document_enc = uploaded
                doc.filename = uploaded.name
                doc.stored_size = uploaded.size
                saved.append(doc)
                _store_copy(doc, standing)
                _require_bucket_copy(doc)
            for link in links:
                doc = PolicyDocument(
                    **{
                        **shared,
                        "source": PolicyDocument.SOURCE_SHARED_LINK,
                        "processing_status": PolicyDocument.PROCESSING_LINK,
                    },
                    shared_link=link,
                    shared_link_fingerprint=link_fingerprint(link),
                )
                saved.append(doc)
                doc.save()
            typed_employer = str(shared["employer_name"])
            if source == PolicyDocument.SOURCE_SHARED and typed_employer:
                from fighthealthinsurance.plan_sponsors import link_typed_employer

                link_typed_employer([doc.pk for doc in saved], typed_employer)
    except Exception as e:
        if isinstance(e, NoBucketCopy):
            # Counted here, outside the rolled-back transaction.
            note_count(
                (
                    SharedPlanDocumentsDay.NO_BUCKET_SHARE_PAGE
                    if source == PolicyDocument.SOURCE_SHARED
                    else SharedPlanDocumentsDay.NO_BUCKET_OPT_IN
                ),
                len(files),
            )
        if day is not None:
            give_back(budget, len(files), day)
        if links_day is not None:
            give_back(SharedPlanDocumentsDay.LINKS, len(links), links_day)
        # The rows rolled back; their encrypted files would not.
        for doc in saved:
            if not doc.document_enc:
                continue
            try:
                doc.document_enc.delete(save=False)
            except Exception:
                logger.opt(exception=True).warning(
                    f"Failed to delete an unsaved shared file for {doc.pk}"
                )
        raise
    stored = sum(1 for doc in saved if doc.source != PolicyDocument.SOURCE_SHARED_LINK)
    logger.info(
        f"Saved {stored} shared plan document(s) and {len(links)} link(s) "
        f"from {source}"
    )
    if stored < len(files):
        logger.info(f"{len(files) - stored} cop(ies) from {source} were there already")
    if stored:
        share_batch = str(shared["share_batch"])
        # Best effort and never raises; the hourly sweep starts a lost one.
        transaction.on_commit(
            lambda: temporal_client.dispatch_shared_plan_documents(share_batch)
        )
    return saved


def _copy_with_key(key: str) -> Optional[PolicyDocument]:
    """The stored copy that holds ``key`` (appeal_copy_key), if any."""
    if not key:
        return None
    return (
        PolicyDocument.objects.filter(appeal_copy_key=key)
        .only("pk", "processing_status")
        .first()
    )


def _store_copy(doc: PolicyDocument, unreadable: Optional[PolicyDocument]) -> None:
    """Store ``doc`` (its file and its row), in a savepoint of its own.

    With ``unreadable``, the stored copy of the same file that could not be
    read: it gives this copy its key first, in the same savepoint, so the
    insert never meets it, and only while it still could not be read. It
    keeps its own file and its scrambled email, so a removal request finds
    both rows, and the counts take the file once (one_row_per_file).

    Another request storing the same copy at the same moment makes the
    insert meet the key: the file is written by then, so the row is stored
    without the key, counted once by its fingerprint, and nothing is
    deleted. Any other refusal raises."""
    key = doc.appeal_copy_key
    try:
        with transaction.atomic():
            if unreadable is not None:
                PolicyDocument.objects.filter(
                    pk=unreadable.pk,
                    appeal_copy_key=key,
                    processing_status=PolicyDocument.PROCESSING_UNREADABLE,
                ).update(appeal_copy_key="")
            doc.save()
    except IntegrityError:
        if not key or not PolicyDocument.objects.filter(appeal_copy_key=key).exists():
            raise
        logger.info(f"Shared document {doc.pk} was stored at the same time as another")
        doc.appeal_copy_key = ""
        # The file was written by the first try: the row takes it as it is.
        with transaction.atomic():
            doc.save()


def match_insurer(insurer_name: str) -> Any:
    """The catalog's InsuranceCompany for a typed name, or None. Uses the
    strict name matcher, which needs no model call."""
    from fighthealthinsurance.pa_requirements import (
        resolve_insurance_company_by_name,
    )

    if not insurer_name.strip():
        return None
    try:
        return resolve_insurance_company_by_name(insurer_name.strip())
    except Exception:
        logger.opt(exception=True).warning("Could not match a shared insurer name")
        return None


# ---- Copies shared by ticking the box on another page -----------------------


def note_dropped(reason: str, files: int) -> None:
    """Count ``files`` opted-in copies left out today for ``reason`` (one of
    SharedPlanDocumentsDay.DROPPED), for the staff summary. Counts only, no
    file or person. Never raises."""
    note_count(reason, files)


def note_count(name: str, files: int) -> None:
    """Add ``files`` to today's ``name`` count (a SharedPlanDocumentsDay
    name kept through the prune). Counts only. Never raises."""
    if files <= 0:
        return
    try:
        day = timezone.now().date()
        SharedPlanDocumentsDay.objects.get_or_create(day=day, name=name)
        SharedPlanDocumentsDay.objects.filter(day=day, name=name).update(
            count=F("count") + files
        )
    except Exception:
        logger.opt(exception=True).warning("Could not count shared copies")


def _new_copies(
    files: Sequence[UploadedFile], already_shared: Optional[set[str]]
) -> int:
    """How many of ``files`` would be new copies: with ``already_shared``,
    not in it and not a repeat of an earlier one, as share_opt_in_copies
    leaves those out."""
    if already_shared is None:
        return len(files)
    seen = set(already_shared)
    new = 0
    for uploaded in files:
        digest = fingerprint(uploaded)
        if digest not in seen:
            seen.add(digest)
            new += 1
    return new


def share_opt_in_copies(
    request: HttpRequest,
    files: Sequence[UploadedFile],
    *,
    source: str,
    details: Mapping[str, Any],
    hashed_email: Optional[str],
    document_type: str = "other",
    already_shared: Optional[set[str]] = None,
    origin_of: Optional[Callable[[UploadedFile], Any]] = None,
) -> list[PolicyDocument]:
    """Shared copies of files a person also ticked the box to share, made
    once the page's own work is saved, as rows of their own.

    With ``origin_of`` (a file's own row on the page it came from), a copy
    whose save fails is held to be made again later from that row
    (shared_copy_retries) rather than dropped.

    Only files that pass validate_shared_document are shared, within today's
    budgets; the rest are left out without a word, since the page they came
    from has already done what it was for. Never raises, for the same reason.
    With ``already_shared`` (fingerprints), a passing file whose fingerprint
    is in it, or that repeats one passed earlier in ``files``, is left out
    too.
    """
    from django.core.exceptions import ValidationError

    from fighthealthinsurance.chat_forms import validate_shared_document

    pending = 0
    try:
        candidates = [uploaded for uploaded in files if uploaded]
        if not candidates:
            return []
        pending = len(candidates)
        # Before the closer look, which opens each PDF in a child process: a
        # visitor with no room left today for even the smallest file pays for
        # none of that. The check after it stays the one that counts.
        smallest = min(candidates, key=lambda f: f.size or 0)
        if daily_limit_problem(request, [smallest], source=source):
            logger.info(f"Left opted-in files from {source} unshared: over budget")
            note_dropped(
                SharedPlanDocumentsDay.DROPPED_OVER_BUDGET,
                _new_copies(candidates, already_shared),
            )
            return []
        passing: list[UploadedFile] = []
        for uploaded in candidates:
            try:
                validate_shared_document(uploaded)
            except ValidationError:
                continue
            passing.append(uploaded)
        if len(passing) < len(candidates):
            logger.info(
                f"Left {len(candidates) - len(passing)} opted-in file(s) from {source} "
                "unshared: they failed the closer look"
            )
            note_dropped(
                SharedPlanDocumentsDay.DROPPED_REFUSED, len(candidates) - len(passing)
            )
        pending = len(passing)
        if already_shared is not None:
            # After the closer look, so a copy that fails it never stands in
            # for one that passes.
            fresh: list[UploadedFile] = []
            for uploaded in passing:
                digest = fingerprint(uploaded)
                if digest in already_shared:
                    continue
                already_shared.add(digest)
                fresh.append(uploaded)
            passing = fresh
            # A repeat of a copy already shared is not dropped: it is there.
            pending = len(passing)
        if not passing:
            return []
        if daily_limit_problem(request, passing, source=source):
            logger.info(f"Left opted-in files from {source} unshared: over budget")
            note_dropped(SharedPlanDocumentsDay.DROPPED_OVER_BUDGET, pending)
            return []
        from fighthealthinsurance.shared_copy_retries import (
            hold_for_retry,
            origins_for,
        )

        # Found before the save: a failed save can close the uploads.
        origins = origins_for(passing, origin_of) if origin_of is not None else []
        try:
            saved = save_shared_documents(
                passing,
                source=source,
                details=details,
                hashed_email=hashed_email,
                document_type=document_type,
            )
        except OverDailyBudget:
            raise
        except Exception as e:
            logger.error(
                f"Failed to save opted-in shared copies from {source}: "
                f"{type(e).__name__}"
            )
            held = hold_for_retry(origins, source=source, hashed_email=hashed_email)
            note_dropped(SharedPlanDocumentsDay.DROPPED_NOT_SAVED, pending - held)
            return []
        # Only the files stored: each took the name of its new row. A copy
        # already there was not written and used no room.
        stored = {doc.filename for doc in saved if doc.filename}
        note_shared(request, [f for f in passing if f.name in stored])
        return saved
    except OverDailyBudget:
        logger.info(f"Left opted-in files from {source} unshared: over budget")
        note_dropped(SharedPlanDocumentsDay.DROPPED_OVER_BUDGET, pending)
        return []
    except Exception:
        logger.opt(exception=True).error(
            f"Failed to save opted-in shared copies from {source}"
        )
        note_dropped(SharedPlanDocumentsDay.DROPPED_NOT_SAVED, pending)
        return []


def share_explain_policy_copy(
    request: HttpRequest, uploaded: UploadedFile, policy_doc: PolicyDocument
) -> list[PolicyDocument]:
    """A shared copy of an Explain Policy upload whose box was ticked. The
    copy has no session key, so the chat never picks it up, and the same
    scrambled email, so a removal request finds both."""
    return share_opt_in_copies(
        request,
        [uploaded],
        source=PolicyDocument.SOURCE_SHARED_EXPLAIN,
        details={"plan_category": policy_doc.plan_category},
        hashed_email=policy_doc.hashed_email or None,
        document_type=policy_doc.document_type,
        origin_of=lambda _uploaded: policy_doc,
    )


def _shared_from_appeal(hashed_email: Optional[str]) -> set[str]:
    """The fingerprints of files this address already shared from an appeal.
    One that could not be read is left out, since reading it again may work."""
    if not hashed_email:
        return set()
    return set(
        PolicyDocument.objects.filter(
            source=PolicyDocument.SOURCE_SHARED_APPEAL,
            hashed_email=hashed_email,
        )
        .exclude(fingerprint="")
        .exclude(
            processing_status__in=(
                PolicyDocument.PROCESSING_UNREADABLE,
                PolicyDocument.PROCESSING_SPAM,
            )
        )
        .values_list("fingerprint", flat=True)
    )


#: Which row stands for a file stored as more than one: the one whose
#: reading got furthest, then the oldest. A reading that found personal
#: papers or no plan still read the file, so it stands before one that
#: could not read it.
READ_FURTHEST = Case(
    When(processing_status=PolicyDocument.PROCESSING_READY, then=0),
    When(
        processing_status__in=(
            PolicyDocument.PROCESSING_PERSONAL,
            PolicyDocument.PROCESSING_NOT_A_PLAN,
        ),
        then=1,
    ),
    When(processing_status=PolicyDocument.PROCESSING_RECEIVED, then=3),
    default=2,
)


def one_row_per_file(rows: QuerySet[PolicyDocument]) -> dict[Any, datetime.datetime]:
    """The rows that stand for the files in ``rows``, each with when its
    file first came (its oldest row's created_at): one row for each
    fingerprint (READ_FURTHEST, then the oldest), and every row with none
    (a link, a removed row, or a file stored before fingerprints). A file
    can be stored as two rows: shared twice from one appeal before the key,
    a copy that could not be read and the one sent after it, or two sent at
    the same moment."""
    standing: dict[Any, datetime.datetime] = {}
    last, current = None, None
    for pk, digest, created_at in rows.order_by(
        "fingerprint", READ_FURTHEST, "created_at", "pk"
    ).values_list("pk", "fingerprint", "created_at"):
        if digest and digest == last:
            # The same file: it came when its oldest row did.
            standing[current] = min(standing[current], created_at)
            continue
        last, current = digest, pk
        standing[pk] = created_at
    return standing


def counted_files() -> dict[Any, datetime.datetime]:
    """one_row_per_file over every shared row the counts look at (not
    removed, not spam). Every count of files takes its rows from here, so
    the dashboard, the weeks and the staff summary agree on which row is
    the file and when it came. Worked out once per page or summary, and
    passed to each count."""
    return one_row_per_file(
        PolicyDocument.objects.filter(source__in=PolicyDocument.SHARED_SOURCES).exclude(
            processing_status__in=NOT_COUNTED
        )
    )


def distinct_files(rows: QuerySet[PolicyDocument]) -> int:
    """How many different files ``rows`` hold (one_row_per_file)."""
    return len(one_row_per_file(rows))


def share_appeal_plan_documents(
    request: HttpRequest, data: Mapping[str, Any]
) -> list[PolicyDocument]:
    """Shared copies of the files added on the appeal's plan documents step
    whose box was ticked. ``data`` is that step's cleaned form. The copies
    don't point at the appeal, so deleting one leaves the other; they carry
    the denial's scrambled email, so a removal request finds both."""
    from fighthealthinsurance.models import Denial

    files = [uploaded for uploaded in data.get("plan_documents") or [] if uploaded]
    if not files:
        return []
    try:
        denial = Denial.objects.get(
            hashed_email=Denial.get_hashed_email(data["email"]),
            denial_id=data["denial_id"],
            semi_sekret=data["semi_sekret"],
        )
        details = details_from_denial(denial)
        # The appeal keeps one copy of each file (a replayed post, or the
        # same file picked again), so research gets one too.
        already_shared = _shared_from_appeal(denial.hashed_email)
    except Exception:
        logger.opt(exception=True).warning(
            "Could not read the appeal for an opted-in share"
        )
        return []
    return share_opt_in_copies(
        request,
        files,
        source=PolicyDocument.SOURCE_SHARED_APPEAL,
        details=details,
        hashed_email=denial.hashed_email,
        already_shared=already_shared,
        origin_of=lambda uploaded: _appeal_copy_of(denial, uploaded),
    )


def _appeal_copy_of(denial: Any, uploaded: UploadedFile) -> Any:
    """The appeal's own row for ``uploaded``, found by the appeal's keyed
    fingerprint (which matches no shared copy's), or None."""
    from fighthealthinsurance.common_view_logic import DenialCreatorHelper
    from fighthealthinsurance.models import PlanDocuments

    digest = file_fingerprint(
        uploaded, DenialCreatorHelper.PLAN_DOCUMENT_FINGERPRINT_LABEL
    )
    return PlanDocuments.objects.filter(denial=denial, fingerprint=digest).first()


# A plan source names the kind of plan only for these. "Employer -- Private"
# is left out: church plans are private and not under ERISA.
_PLAN_SOURCE_CATEGORIES = {
    "medicare advantage": "medicare_advantage",
    "medicare regular": "medicare_traditional",
    "medicaid": "medicaid_chip",
    "veterans affairs": "va",
    "state marketplace / affordable care act": "aca_marketplace",
    "employer -- state government": "employer_non_erisa",
    "employer -- federal government": "federal_employee",
    "employer -- other government": "employer_non_erisa",
}


def details_from_denial(denial: Any) -> dict[str, Any]:
    """What an appeal already knows about the plan, for its shared copies:
    insurer, plan, employer, state and kind of plan. Nothing about the
    person or the claim. The insurer is the denial's, marked as unchecked
    (PolicyDocument.INSURER_FROM_APPEAL)."""
    from fighthealthinsurance.state_help import get_states_sorted_by_name

    names = {
        " ".join(name.split()).lower()
        for name in denial.plan_source.values_list("name", flat=True)
    }
    categories = {_PLAN_SOURCE_CATEGORIES.get(name, "unknown") for name in names}
    plan_category = categories.pop() if len(categories) == 1 else "unknown"

    state = ""
    given = (denial.your_state or "").strip().lower()
    for known in get_states_sorted_by_name():
        if given and given in (known.abbreviation.lower(), known.name.lower()):
            state = known.abbreviation if len(known.abbreviation) == 2 else ""
            break

    company = denial.insurance_company_obj
    # "Crumpler Health's" in a letter's sentence is Crumpler Health.
    insurer_name = re.sub(r"['\u2019]s$", "", (denial.insurance_company or "").strip())
    if not insurer_name and company is not None:
        insurer_name = company.name
    if company is None:
        company = match_insurer(insurer_name)
    return {
        "plan_category": plan_category,
        "state": state,
        "insurer_name": insurer_name,
        # The denial's insurer, until the file's reading settles it.
        "insurer_name_source": (
            PolicyDocument.INSURER_FROM_APPEAL if insurer_name else ""
        ),
        "employer_name": (denial.employer_name or "").strip(),
        "insurance_company_obj": company,
        "insurance_plan_obj": denial.insurance_plan_obj,
    }


# ---- What a removal request keeps -------------------------------------------

#: Facts about the plan, not the person, that a removal request keeps on a
#: shared row. Who it covers and how often are kept only with the premium.
PLAN_FACT_FIELDS = (
    "plan_category",
    "plan_year",
    "state",
    "insurer_name",
    "employer_name",
    "premium_amount",
    "premium_period",
    "who_is_covered",
    "insurance_company_obj",
    "insurance_plan_obj",
    "plan_sponsor",
    # How the company was found and whether staff checked it: about the
    # kept company, not the person. The quoted line is the document's own
    # text, so a removal clears it with the rest of the text.
    "plan_sponsor_source",
    "plan_sponsor_checked_at",
    "plan_sponsor_checked_by",
    # Who gave the insurer, plan year and plan type: about the kept facts.
    "insurer_name_source",
    "plan_year_source",
    "plan_category_source",
)
#: The record of the share itself, kept with the plan facts.
SHARE_RECORD_FIELDS = (
    "id",
    "document_type",
    "document_type_source",
    "source",
    "shared_consent_version",
    "shared_at",
    "created_at",
    "share_batch",
    "processed_at",
)
#: What a removal request clears on a row it keeps: the file or the link,
#: everything read from it, and what linked it to the person.
REMOVED_VALUES: dict[str, Any] = {
    "document_enc": None,
    "shared_link": "",
    "shared_link_fingerprint": "",
    "filename": "",
    "hashed_email": None,
    "session_key": None,
    "fingerprint": "",
    "appeal_copy_key": "",
    "cleaned_text": "",
    "contact_email": "",
    "plan_sponsor_evidence": "",
    "processing_status": PolicyDocument.PROCESSING_REMOVED,
    "staff_says_plan": False,
    "unreadable_reason": "",
    "read_attempts": 0,
    "read_attempted_at": None,
    "company_lookup_failures": 0,
    "stored_size": None,
}


def has_plan_facts(doc: PolicyDocument) -> bool:
    """True when the row holds a fact about the plan worth keeping."""
    return bool(
        doc.plan_category not in ("", "unknown")
        or doc.plan_year
        or doc.state
        or doc.insurer_name
        or doc.employer_name
        or doc.premium_amount is not None
        or doc.insurance_company_obj_id
        or doc.insurance_plan_obj_id
        or doc.plan_sponsor_id
    )


#: plan_sponsors.SOURCE_MODEL: a fact our model read from the file.
SOURCE_MODEL = "model"


def known_insurer_read(name: str, insurers: frozenset[str]) -> bool:
    """Whether ``name``, an insurer our model read, is one in the catalog
    (plan_sponsors.known_insurers), whole: a catalog name with more words
    after it may carry a person's name, and so may letters the matching
    drops (it keeps a-z and 0-9 only; the catalog's names are all ASCII)."""
    from fighthealthinsurance.plan_sponsors import normalize_name

    if any(c.isalnum() and not c.isascii() for c in name):
        return False
    return normalize_name(name) in insurers


def remove_shared_documents(hashed_email: str) -> None:
    """Remove-my-data for the plan documents shared with this scrambled email.

    Each file and link is deleted, with a file's cleaned text, its
    fingerprint and the scrambled email, and any copy still waiting to be
    made again (SharedCopyRetry). A row that holds facts about the
    plan (PLAN_FACT_FIELDS) keeps them and is marked removed, so no reading
    writes to it again; a row with none is deleted whole. An insurer our
    model read is a fact only when it is one we know (known_insurer_read):
    the cleaning takes out labelled details, so any other name read from the
    file may be a person's, and it goes with the text. Rows shared with no
    email, or another email, are untouched.
    """
    from fighthealthinsurance.models import SharedCopyRetry
    from fighthealthinsurance.plan_sponsors import known_insurers

    with transaction.atomic():
        # A copy still waiting to be made is never made after a removal.
        SharedCopyRetry.objects.filter(hashed_email=hashed_email).delete()
        rows = list(
            PolicyDocument.objects.filter(
                hashed_email=hashed_email,
                source__in=PolicyDocument.SHARED_SOURCES,
            )
        )
        insurers: Optional[frozenset[str]] = None
        unknown_insurer = set()
        for doc in rows:
            if doc.insurer_name and doc.insurer_name_source == SOURCE_MODEL:
                if insurers is None:
                    insurers = known_insurers()
                if not known_insurer_read(doc.insurer_name, insurers):
                    doc.insurer_name, doc.insurer_name_source = "", ""
                    unknown_insurer.add(doc.pk)
        nothing_to_keep = [doc.pk for doc in rows if not has_plan_facts(doc)]
        # The row's own delete signal takes its file.
        PolicyDocument.objects.filter(pk__in=nothing_to_keep).delete()
        for doc in rows:
            if doc.pk in nothing_to_keep:
                continue
            values = dict(REMOVED_VALUES)
            if doc.pk in unknown_insurer:
                values.update(insurer_name="", insurer_name_source="")
            if doc.premium_amount is None:
                # Without an amount these describe the household, not the plan.
                values.update(premium_period="", who_is_covered="")
            PolicyDocument.objects.filter(pk=doc.pk).update(**values)
            PolicyDocumentAnalysis.objects.filter(policy_document_id=doc.pk).delete()
            delete_policy_document_file_on_commit(doc.document_enc, doc.pk)
        if rows:
            logger.info(
                f"Removed {len(rows)} shared plan document(s): "
                f"{len(rows) - len(nothing_to_keep)} kept for their plan facts"
            )


# ---- Counting plans ---------------------------------------------------------

#: plan_sponsors.SOURCE_PERSON, here so counting imports nothing more.
SOURCE_PERSON = "person"

#: The share page's goal, in employer plans, shown through its day. It counts
#: companies: a plan counts once a shared document names its sponsor
#: (plan_sponsors) and that company is new to the list. The running count
#: appears only from GOAL_SHOWN_FROM of them, so nobody lands on "2 of 100".
#: Every kind of plan is welcome; only the goal is narrower.
GOAL_PLANS = 100
GOAL_DATE = datetime.date(2027, 1, 15)
GOAL_SHOWN_FROM = 20
#: The page's count is at most this old, and the same for every visitor.
PLAN_COUNT_SECONDS = 10 * 60
_PLAN_COUNT_KEY = "shared-plan-documents-employer-plans"


#: A share of drug lists, among the plan categories the staff counts show.
FORMULARY_KIND = PolicyDocument.DOCUMENT_TYPE_FORMULARY


class Share(NamedTuple):
    """One share (a batch of files and links), as the counts see it."""

    shared_at: datetime.datetime
    new_plan: bool
    files: int
    links: int
    plan_category: str
    plan_year: Optional[int]
    premium_answered: bool
    # How many companies (PlanSponsor) this share is the first to bring in:
    # the goal counts companies, each once.
    new_companies: int


#: Rows that count for nothing: removed at the person's request, or marked
#: potential spam by staff.
NOT_COUNTED = (PolicyDocument.PROCESSING_REMOVED, PolicyDocument.PROCESSING_SPAM)

#: The least cleaned text a shared file needs to count as a plan's document.
#: A short rate sheet clears it; a test upload is often a line.
MIN_DOCUMENT_CHARS = 200


def is_document(status: str, cleaned_text: Optional[str]) -> bool:
    """Whether a shared file's reading found a document: read and cleaned,
    with at least MIN_DOCUMENT_CHARS characters that are not spaces. A file
    with no text we could read, a scan among them, is not a plan until its
    text is read (is_unreadable); staff see it counted on its own."""
    return (
        status == PolicyDocument.PROCESSING_READY
        and len("".join((cleaned_text or "").split())) >= MIN_DOCUMENT_CHARS
    )


#: Where a shared file's reading ends when it found no text to use.
UNREADABLE_STATUSES = (PolicyDocument.PROCESSING_UNREADABLE,)

#: The reading table's row for files received and waiting to be read again
#: after a failed reading, counted inside "Received, not read yet".
READ_AGAIN = "read_again"
READ_AGAIN_LABEL = "Of those, waiting to be read again after a failed reading"


def is_unreadable(status: str, cleaned_text: Optional[str]) -> bool:
    """Whether a shared file was received but its reading found no text to
    use: counted for staff as "received but not readable", never as a plan.
    The same rule as unreadable_files, for one row in hand."""
    return status in UNREADABLE_STATUSES


def unreadable_files() -> QuerySet[PolicyDocument]:
    """The shared files, not removed or marked spam, that were received but
    could not be read (is_unreadable), chosen by status alone so no stored
    text is opened to count them."""
    return PolicyDocument.objects.filter(
        source__in=PolicyDocument.SHARED_FILE_SOURCES,
        processing_status__in=UNREADABLE_STATUSES,
    ).exclude(processing_status__in=NOT_COUNTED)


def typed_employer_disagreements() -> int:
    """How many shared rows, not removed or spam, name a company the reading
    or staff found that is not the employer the person typed, under its own
    name or another it goes by: the typed name is kept, for staff to
    compare."""
    from fighthealthinsurance.models import PlanSponsorOtherName
    from fighthealthinsurance.plan_sponsors import normalize_name

    rows = list(
        PolicyDocument.objects.filter(
            source__in=PolicyDocument.SHARED_SOURCES, plan_sponsor__isnull=False
        )
        .exclude(employer_name="")
        .exclude(plan_sponsor_source=SOURCE_PERSON)
        .exclude(processing_status__in=NOT_COUNTED)
        .values_list(
            "employer_name", "plan_sponsor_id", "plan_sponsor__normalized_name"
        )
    )
    other_names: dict[Any, set[str]] = {}
    for company, name in PlanSponsorOtherName.objects.filter(
        sponsor__in={company for _, company, _ in rows}
    ).values_list("sponsor_id", "normalized_name"):
        other_names.setdefault(company, set()).add(name)
    return sum(
        1
        for typed, company, found in rows
        if normalize_name(typed) not in {found, *other_names.get(company, ())}
    )


def unreadable_file_count(files: Optional[dict[Any, Any]] = None) -> int:
    """How many shared files were received but could not be read."""
    files = counted_files() if files is None else files
    # A file read from one of its two rows is not unreadable.
    return unreadable_files().filter(pk__in=list(files)).count()


def plan_shares(files: Optional[dict[Any, Any]] = None) -> list[Share]:
    """Every share still holding a file or link, oldest first, marked with
    whether it is a new plan."""
    # Each share is one plan unless every file and link in it came in an
    # earlier share. Removed rows count for nothing, and so does a file
    # until its reading finds a document (is_document): a file waiting to be
    # read, a file with no text we could read (a scan among them), and a line
    # of test text are not plans. Potential spam counts for nothing at all.
    rows = (
        PolicyDocument.objects.filter(source__in=PolicyDocument.SHARED_SOURCES)
        .exclude(processing_status__in=NOT_COUNTED)
        .order_by("shared_at", "created_at", "pk")
        .values_list(
            "pk",
            "share_batch",
            "shared_at",
            "created_at",
            "source",
            "fingerprint",
            "shared_link_fingerprint",
            "document_type",
            "plan_category",
            "plan_category_source",
            "plan_year",
            "premium_amount",
            "processing_status",
            "cleaned_text",
            "plan_sponsor_id",
            "plan_sponsor_source",
        )
    )
    batches: dict[Any, dict[str, Any]] = {}
    files = counted_files() if files is None else files
    for (
        pk,
        batch,
        shared_at,
        created_at,
        source,
        file_hash,
        link_hash,
        document_type,
        category,
        category_source,
        year,
        premium,
        status,
        cleaned_text,
        sponsor_id,
        sponsor_source,
    ) in rows:
        found = batches.setdefault(
            batch or pk,
            {
                "at": shared_at or created_at,
                "files": set(),
                "links": set(),
                "unknown": False,
                "file_count": 0,
                "link_count": 0,
                # A drug list is counted as one, whatever plan it goes with.
                "category": (
                    FORMULARY_KIND
                    if document_type == PolicyDocument.DOCUMENT_TYPE_FORMULARY
                    else category
                ),
                "year": year,
                "premium": premium is not None,
                "companies": set(),
            },
        )
        is_link = source == PolicyDocument.SOURCE_SHARED_LINK
        # A file stored as two rows (once possible from one appeal) is one,
        # counted where the row that stands for it is (counted_files).
        if pk in files:
            found["link_count" if is_link else "file_count"] += 1
        if not is_link and not is_document(status, cleaned_text):
            continue
        if not found.get("category_counted"):
            # From the first row counted: an unreadable file first says
            # nothing of what the batch is.
            found["category_counted"] = True
            found["category"] = (
                FORMULARY_KIND
                if document_type == PolicyDocument.DOCUMENT_TYPE_FORMULARY
                else category
            )
        # A company the person typed counts once a reading or staff confirms
        # it; one on a drug list, or on coverage that is not through work,
        # never (PolicyDocument.through_work).
        if (
            sponsor_id is not None
            and sponsor_source != SOURCE_PERSON
            and PolicyDocument.through_work(document_type, category, category_source)
        ):
            found["companies"].add(sponsor_id)
        digest = link_hash if is_link else file_hash
        if digest:
            found["links" if is_link else "files"].add(digest)
        else:
            found["unknown"] = True
    seen_files: set[str] = set()
    seen_links: set[str] = set()
    seen_companies: set[int] = set()
    shares = []
    for found in batches.values():
        new_plan = bool(
            found["unknown"]
            or found["files"] - seen_files
            or found["links"] - seen_links
        )
        seen_files |= found["files"]
        seen_links |= found["links"]
        new_companies = len(found["companies"] - seen_companies)
        seen_companies |= found["companies"]
        category = found["category"] or "unknown"
        shares.append(
            Share(
                shared_at=found["at"],
                new_plan=new_plan,
                files=found["file_count"],
                links=found["link_count"],
                plan_category=category,
                plan_year=found["year"],
                premium_answered=found["premium"],
                new_companies=new_companies,
            )
        )
    return shares


def distinct_plan_count() -> int:
    """How many different plans of every kind have been shared (plan_shares)."""
    return sum(1 for share in plan_shares() if share.new_plan)


def employer_plan_count() -> int:
    """How many different companies' plans have been shared, the goal's
    count: each company (PlanSponsor) once, from a document still counted.
    Counted at most once every PLAN_COUNT_SECONDS for all visitors alike."""
    count = cache.get(_PLAN_COUNT_KEY)
    if count is None:
        count = sum(share.new_companies for share in plan_shares())
        cache.set(_PLAN_COUNT_KEY, count, PLAN_COUNT_SECONDS)
    return int(count)


def goal_progress(today: datetime.date) -> Optional[dict[str, Any]]:
    """The share page's goal through its day, with the count of employer
    plans once it reaches GOAL_SHOWN_FROM, or None after the day. A count
    that fails is left off."""
    if today > GOAL_DATE:
        return None
    try:
        count: Optional[int] = employer_plan_count()
    except Exception:
        logger.opt(exception=True).warning("Could not count the shared plans")
        count = None
    if count is not None and count < GOAL_SHOWN_FROM:
        count = None
    return {
        "plans": GOAL_PLANS,
        "by": GOAL_DATE,
        "count": count,
        # How far along, for the bar: never past full.
        "percent": min(count or 0, GOAL_PLANS) * 100 // GOAL_PLANS,
    }


def share_counts(
    today: datetime.date,
    weeks: int = 12,
    *,
    files: Optional[dict[Any, Any]] = None,
    shares: Optional[list[Share]] = None,
) -> dict[str, Any]:
    """The staff counts: shares and new plans each week (the last ``weeks``,
    newest first), the employer plans the goal counts, and the plans of
    every kind by kind, by year and by whether the premium question was
    answered. ``files`` (counted_files) and ``shares`` (plan_shares), when
    a caller has them already."""
    from fighthealthinsurance.client_network import week_start

    files = counted_files() if files is None else files
    shares = plan_shares(files) if shares is None else shares
    plans = [share for share in shares if share.new_plan]
    # Each week: shares, new plans, new companies, files and links.
    by_week: dict[datetime.date, list[int]] = {}
    for share in shares:
        week = week_start(timezone.localdate(share.shared_at))
        counts = by_week.setdefault(week, [0, 0, 0, 0, 0])
        counts[0] += 1
        counts[1] += int(share.new_plan)
        counts[2] += share.new_companies
        counts[3] += share.files
        counts[4] += share.links
    week_rows: list[dict[str, Any]] = []
    if shares:
        first = min(by_week)
        week = week_start(today)
        while week >= first and len(week_rows) < weeks:
            got = by_week.get(week, [0, 0, 0, 0, 0])
            week_rows.append(
                {
                    "week": week,
                    "shares": got[0],
                    "plans": got[1],
                    "employer_plans": got[2],
                    "files": got[3],
                    "links": got[4],
                }
            )
            week -= datetime.timedelta(days=7)
    labels = dict(PolicyDocument.PLAN_CATEGORY_CHOICES)
    labels[FORMULARY_KIND] = dict(PolicyDocument.DOCUMENT_TYPE_CHOICES)[FORMULARY_KIND]
    kinds = Counter(share.plan_category for share in plans)
    years = Counter(share.plan_year for share in plans)
    this_year, next_year = today.year, today.year + 1
    return {
        "shares": len(shares),
        "plans": len(plans),
        "employer_plans": sum(share.new_companies for share in shares),
        "goal": GOAL_PLANS,
        "goal_date": GOAL_DATE,
        "weeks": week_rows,
        "kinds": [
            {"kind": labels.get(kind, kind), "plans": n}
            for kind, n in sorted(kinds.items(), key=lambda item: (-item[1], item[0]))
        ],
        "years": [
            {"year": str(next_year), "plans": years.get(next_year, 0)},
            {"year": str(this_year), "plans": years.get(this_year, 0)},
            {
                "year": "Other years",
                "plans": sum(
                    n
                    for year, n in years.items()
                    if year is not None and year not in (this_year, next_year)
                ),
            },
            {"year": "Not given", "plans": years.get(None, 0)},
        ],
        "premium_answered": sum(1 for share in plans if share.premium_answered),
        # Received but not readable: shown to staff on its own, never a plan.
        "unreadable_files": unreadable_file_count(files),
        # The employer the person typed is not the company found.
        "typed_employer_disagreements": typed_employer_disagreements(),
    }


# ---- The staff dashboard ----------------------------------------------------

#: The pace is read off this many days of shares.
PACE_DAYS = 28


def goal_pace(
    today: datetime.date, employer_plans: int, shares: Sequence[Share]
) -> dict[str, Any]:
    """How the goal (GOAL_PLANS employer plans by GOAL_DATE) is going, for the
    staff dashboard: what is left and how long, the employer plans a week it
    takes from here, the pace of the last PACE_DAYS days, and where that
    pace lands by the day. The share page itself shows the count alone."""
    days_left = max((GOAL_DATE - today).days, 0)
    remaining = max(GOAL_PLANS - employer_plans, 0)
    since = datetime.datetime.combine(
        today - datetime.timedelta(days=PACE_DAYS),
        datetime.time.min,
        tzinfo=timezone.get_current_timezone(),
    )
    recent = sum(share.new_companies for share in shares if share.shared_at >= since)
    recent_per_week = recent * 7 / PACE_DAYS
    weeks_left = days_left / 7
    needed_per_week = remaining / weeks_left if weeks_left and remaining else 0.0
    projected = (
        employer_plans + recent_per_week * weeks_left if days_left else employer_plans
    )
    return {
        "plans": GOAL_PLANS,
        "by": GOAL_DATE,
        "count": employer_plans,
        "percent": min(employer_plans, GOAL_PLANS) * 100 // GOAL_PLANS,
        "reached": employer_plans >= GOAL_PLANS,
        "past": today > GOAL_DATE,
        "days_left": days_left,
        "remaining": remaining,
        "recent_days": PACE_DAYS,
        "recent": recent,
        "recent_per_week": round(recent_per_week, 1),
        "needed_per_week": round(needed_per_week, 1),
        "projected": int(projected),
        # On track when the recent pace carries the count to the goal in time.
        "on_track": projected >= GOAL_PLANS,
    }


def _by_week(
    days: Sequence[datetime.date], today: datetime.date, weeks: int
) -> list[dict[str, Any]]:
    """How many of ``days`` fall in each of the last ``weeks`` weeks, newest
    first, back to the week of the earliest day."""
    from fighthealthinsurance.client_network import week_start

    counts = Counter(week_start(day) for day in days if day)
    rows: list[dict[str, Any]] = []
    if counts:
        first = min(counts)
        week = week_start(today)
        while week >= first and len(rows) < weeks:
            rows.append({"week": week, "count": counts.get(week, 0)})
            week -= datetime.timedelta(days=7)
    return rows


def dashboard_counts(today: datetime.date, weeks: int = 12) -> dict[str, Any]:
    """Everything the staff plan documents dashboard shows
    (staff_views.PlanDocumentsDashboardView): the share counts
    (share_counts) with the goal's pace (goal_pace), where the shares came
    from, how far the shared files' reading is, today's budgets, the
    reminders waiting to go, and the uploads that weren't shared, the
    appeal step's (PlanDocuments) and Explain Policy's, each by week. Reads
    only; nothing here opens a file."""
    from fighthealthinsurance.models import PlanDocuments, PlanDocumentsReminder

    # Every count below takes its files from this one look at them.
    files = counted_files()
    shares = plan_shares(files)
    counts = share_counts(today, weeks=weeks, files=files, shares=shares)
    counts["goal_pace"] = goal_pace(today, counts["employer_plans"], shares)

    source_labels = dict(PolicyDocument.SOURCE_CHOICES)
    kept = PolicyDocument.objects.filter(
        source__in=PolicyDocument.SHARED_SOURCES
    ).exclude(processing_status__in=NOT_COUNTED)
    by_source: dict[str, tuple[int, int]] = {
        row["source"]: (row["shares"], row["rows"])
        for row in kept.values("source").annotate(
            rows=Count("id", filter=Q(pk__in=list(files))),
            shares=Count("share_batch", distinct=True),
        )
    }
    counts["sources"] = [
        {
            "source": source,
            "label": source_labels[source],
            "shares": by_source.get(source, (0, 0))[0],
            "rows": by_source.get(source, (0, 0))[1],
        }
        for source in PolicyDocument.SHARED_SOURCES
    ]

    status_labels = dict(PolicyDocument.PROCESSING_STATUS_CHOICES)
    by_status = {
        row["processing_status"]: row["rows"]
        for row in PolicyDocument.objects.filter(
            source__in=PolicyDocument.SHARED_FILE_SOURCES
        )
        .filter(Q(pk__in=list(files)) | Q(processing_status__in=NOT_COUNTED))
        .values("processing_status")
        .annotate(rows=Count("id"))
    }
    counts["reading"] = [
        {
            "status": status,
            "label": status_labels[status],
            "files": by_status.get(status, 0),
        }
        for status in (
            PolicyDocument.PROCESSING_RECEIVED,
            PolicyDocument.PROCESSING_READY,
            PolicyDocument.PROCESSING_UNREADABLE,
            PolicyDocument.PROCESSING_PERSONAL,
            PolicyDocument.PROCESSING_NOT_A_PLAN,
            PolicyDocument.PROCESSING_REMOVED,
            PolicyDocument.PROCESSING_SPAM,
        )
    ]
    # Of the files received and not read yet, those whose earlier reading
    # failed: the sweep reads them again later (read_attempts).
    counts["reading"].insert(
        1,
        {
            "status": READ_AGAIN,
            "label": READ_AGAIN_LABEL,
            "files": PolicyDocument.objects.filter(
                pk__in=list(files),
                source__in=PolicyDocument.SHARED_FILE_SOURCES,
                processing_status=PolicyDocument.PROCESSING_RECEIVED,
                read_attempts__gt=0,
            ).count(),
        },
    )

    counts["budgets"] = [
        {
            "label": "Files shared on the share page",
            "used": _taken_today(SharedPlanDocumentsDay.FILES),
            "limit": _files_per_day(),
        },
        {
            "label": "Copies shared by ticking the box on another page",
            "used": _taken_today(SharedPlanDocumentsDay.OPT_IN_FILES),
            "limit": _opt_in_files_per_day(),
        },
        {
            "label": "Links shared",
            "used": _taken_today(SharedPlanDocumentsDay.LINKS),
            "limit": _links_per_day(),
        },
    ]
    counts["reminders_waiting"] = PlanDocumentsReminder.objects.count()

    appeal_rows = list(PlanDocuments.objects.values_list("denial_id", "denial__date"))
    counts["appeal_uploads"] = {
        "files": len(appeal_rows),
        "cases": len({denial_id for denial_id, _ in appeal_rows}),
        "weeks": _by_week([day for _, day in appeal_rows], today, weeks),
    }
    explain_days = [
        timezone.localdate(created)
        for created in PolicyDocument.objects.filter(
            source=PolicyDocument.SOURCE_EXPLAIN_POLICY
        )
        .exclude(processing_status=PolicyDocument.PROCESSING_SPAM)
        .values_list("created_at", flat=True)
        if created
    ]
    counts["explain_uploads"] = {
        "files": len(explain_days),
        "weeks": _by_week(explain_days, today, weeks),
    }
    return counts
