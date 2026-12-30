"""
Fax sending helpers for Fight Health Insurance.

Provides utilities for staging and sending appeal faxes.
"""

import asyncio
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Iterable, List, NamedTuple, Optional, Tuple

from django.conf import settings
from django.db import transaction
from django.db.models import Exists, OuterRef, Q, QuerySet
from django.utils import timezone

import ray
from channels.db import database_sync_to_async

from loguru import logger

from fighthealthinsurance.fax_actor_ref import fax_actor_ref
from fighthealthinsurance.models import Appeal, Denial, FaxesToSend
from fighthealthinsurance.temporal_client import (
    dispatch_fax_send,
    dispatch_fax_send_blocking,
)

# NOTE: unlike every other per-task Ray dispatch on a request path, the fax
# dispatches below deliberately do NOT gate on base_actor_ref.ray_cluster_available().
# Elsewhere the gate is safe because skipping costs a background refresh; here it
# would cost a fax the user paid for. SendFaxHelper.aredispatch_stranded_faxes
# picks up a lost dispatch, but only through Temporal and only after
# REQUESTED_SEND_GRACE, so it is a backstop for the rare lost send, not a
# reason to skip one.
#
# Auto-initializing a local Ray cluster to send one fax is bad. Not sending it
# is worse.

# The direct fax page (fax_views.DirectFaxView) faxes a PDF anyone uploads to
# any number, so it is held to limits the appeal fax needs no limit for: an
# open "fax this anywhere" form is a way to spam fax lines, and every page
# costs us. Each limit counts direct faxes staged in DIRECT_FAX_WINDOW. The
# one for a number also counts older faxes last tried in it: the follow-up
# link can send one to a new number, which is held to the same limits
# (SendFaxHelper.direct_resend_refusal).
DIRECT_FAX_WINDOW = timedelta(days=1)
# From one email address, and to one fax number (by its digits).
DIRECT_FAX_PER_EMAIL = 3
DIRECT_FAX_PER_NUMBER = 3
# From everyone together, unless settings.DIRECT_FAX_DAILY_LIMIT says
# otherwise: past it the page asks people to come back tomorrow.
DIRECT_FAX_DAILY_LIMIT = 100
# The longest PDF the page takes. A fax goes out in parts of
# FlexibleFaxMagic.max_pages pages, each with its own cover page.
DIRECT_FAX_MAX_PAGES = 30

# How long after a fax is staged the links that carry its (uuid,
# hashed_email) pair still act on it. The follow-up link reaches the person
# only in the email finalize_fax sends after each attempt, normally within an
# hour or two of staging (a delayed send waits an hour, and one vendor attempt
# can run 30 minutes). People answer a failed-fax or missing-number email
# within days. 30 days leaves room for a few weeks away from email, and for a
# few rounds of trying again, each of which emails the same link. Stripe's
# success link (fax_views.SendFaxView) is opened when a payment finishes, and
# a checkout stays open a day at most, so it is used well inside the window.
# Past it, the pages point the person to support.
FAX_RESEND_WINDOW = timedelta(days=30)

# Why SendFaxHelper.resend_refusal turns a re-send down.
RESEND_DELIVERED = "delivered"
RESEND_EXPIRED = "expired"
RESEND_IN_PROGRESS = "in_progress"
RESEND_LIMIT_REACHED = "limit_reached"
RESEND_DAILY_LIMIT = "daily_limit"

# How many times the follow-up link re-sends one fax to the same number. A
# number that failed this often is most likely wrong, or the machine there
# is not answering, and more tries only spend fax credits and ring the same
# line again. A different number can still be tried, and staff can still
# re-send from the fax queue.
MAX_RESENDS_PER_NUMBER = 4

# How long an attempt that has not finished may still be running: the send
# step stops at 30 minutes and finalize follows, so this leaves room to
# spare. The staff fax queue calls an older one a stale attempt.
SEND_ATTEMPT_LIVE = timedelta(hours=2)

# Staging starts a send within seconds, so a request this old with no
# attempt never started sending.
REQUESTED_SEND_GRACE = timedelta(minutes=15)

# How recent a stranded fax aredispatch_stranded_faxes sends on its own: long
# enough to ride out a weekend outage. An older request may no longer be
# wanted, so it waits on the staff fax queue for a person to decide.
REDISPATCH_WINDOW = timedelta(days=3)

# The most faxes one aredispatch_stranded_faxes pass sends again.
REDISPATCH_BATCH = 50

# How long one Temporal connect, or one workflow start, may take in that pass.
REDISPATCH_START_TIMEOUT = timedelta(seconds=15)

# How long after a send starts its sender may still be running: the send
# step's 30-minute limit, SendFaxWorkflow's 35-minute ZOMBIE_DRAIN, and ten
# minutes to spare. The staff resend waits this long before it takes over.
STAFF_RESEND_AFTER = timedelta(minutes=75)


def _no_send_running(now: datetime) -> Q:
    """Rows no send may still be running for: nothing holds the vendor-send
    claim, and the last attempt finished, none started, or it started more
    than SEND_ATTEMPT_LIVE ago. The update in SendFaxHelper.resend uses it;
    SendFaxHelper.send_in_progress is the same rule for a loaded row."""
    return Q(vendor_send_completed=False) & (
        Q(sent=True)
        | Q(attempting_to_send_as_of__isnull=True)
        | Q(attempting_to_send_as_of__lt=now - SEND_ATTEMPT_LIVE)
    )


def _dispatch_or_ray_fax(
    hashed_email: str, fax_uuid: str, force_restart: bool = False
) -> None:
    """Send a fax via Temporal when enabled, otherwise via the Ray fax actor.

    Keeps a single switch point: when ``TEMPORAL_ENABLED`` is set the send runs
    as a durable ``SendFaxWorkflow``; otherwise (or if dispatch fails) it falls
    back to the existing non-blocking Ray ``do_send_fax`` call. ``force_restart``
    (an explicit resend) supersedes any in-flight workflow for this fax.
    """
    if not dispatch_fax_send(hashed_email, str(fax_uuid), force_restart=force_restart):
        try:
            fax_actor_ref.get.do_send_fax.remote(hashed_email, str(fax_uuid))
        except Exception:
            # First use of the handle; see BaseActorRef.invalidate.
            fax_actor_ref.invalidate()
            raise


def _blocking_dispatch_or_ray_fax(hashed_email: str, fax_uuid: str) -> bool:
    """Send a fax and block until it finishes, via Temporal when enabled else Ray.

    Returns whether it was confirmed sent. False can also mean a Temporal send
    that is still running after the longest wait."""
    sent = dispatch_fax_send_blocking(hashed_email, str(fax_uuid))
    if sent is None:
        try:
            sent = ray.get(
                fax_actor_ref.get.do_send_fax.remote(hashed_email, str(fax_uuid))
            )
        except Exception:
            fax_actor_ref.invalidate()
            raise
    return bool(sent)


class FaxBatchResult(NamedTuple):
    """How a blocking batch went: the sends tried, and those confirmed sent."""

    tried: int
    sent: int


class DirectFaxRefused(Exception):
    """A daily limit turned a direct fax down; the message is for the page."""


@dataclass
class FaxHelperResults:
    """Results from staging a fax for sending."""

    uuid: str
    hashed_email: str


class SendFaxHelper:
    """Helper class for sending appeal faxes."""

    @classmethod
    def stage_appeal_as_fax(
        cls,
        appeal: Appeal,
        email: str,
        professional: bool = False,
        fax_number: Optional[str] = None,
        health_history: Optional[str] = None,
        name: Optional[str] = None,
        insurance_company: Optional[str] = None,
    ) -> FaxHelperResults:
        """
        Stage an appeal to be sent as a fax.

        Args:
            appeal: The appeal to send
            email: Email address associated with the appeal
            professional: Whether this is from a professional user
            fax_number: Optional override fax number
            health_history: The health history the person chose to send,
                kept so a rebuilt document still includes it
            name: The name the document's cover was built with, kept so a
                rebuilt document carries it too
            insurance_company: The insurer the document's cover was
                addressed to, kept for the same reason

        Returns:
            FaxHelperResults with uuid and hashed_email

        Raises:
            Exception: If appeal has no denial or no appeal text
        """
        denial = appeal.for_denial
        if denial is None:
            raise Exception("No denial")
        appeal_fax_number = denial.appeal_fax_number
        hashed_email = Denial.get_hashed_email(email)
        # The appeal's row is locked while its document is read and the fax
        # row that shares it is stored: assembling the appeal again takes the
        # same lock before it replaces the document and deletes the old one
        # (create_or_update_appeal), so the fax never names a deleted file.
        # The letter and articles are read from the same locked row, so a
        # rebuilt document matches the one the fax shares.
        with transaction.atomic():
            current = (
                Appeal.objects.select_for_update().filter(pk=appeal.pk).first()
                or appeal
            )
            appeal_text = current.appeal_text
            if not appeal_text:
                raise Exception("No appeal text")
            fts = FaxesToSend.objects.create(
                # Asked to send, paid or not: how the staff page finds a failed dispatch.
                paid=True,
                pmids=current.pubmed_ids_json,
                hashed_email=hashed_email,
                appeal_text=appeal_text,
                health_history=health_history,
                email=email,
                name=name,
                insurance_company=(insurance_company or "")[:300] or None,
                denial_id=denial,
                combined_document_enc=current.document_enc,
                destination=appeal_fax_number or fax_number,
                professional=professional,
            )
        # We call str on fts.uuid since it's a UUID object but when persisted it's a string
        _dispatch_or_ray_fax(fts.hashed_email, str(fts.uuid))
        # Linked only once a sender has the fax: stranded_faxes takes only
        # linked faxes, so one whose staging showed an error is never sent.
        try:
            appeal.fax = fts
            # Only this field: a full save would write back the document
            # this copy of the row was read with, over a newer one.
            appeal.save(update_fields=["fax", "mod_date"])
        except Exception:
            logger.opt(exception=True).error(
                f"Could not link its appeal to fax uuid={fts.uuid}"
            )
        return FaxHelperResults(uuid=str(fts.uuid), hashed_email=hashed_email)

    @classmethod
    def direct_fax_refusal(
        cls, email: str, fax_number: str, exclude_pk: Optional[int] = None
    ) -> Optional[str]:
        """Why the direct fax page can't take another fax from ``email`` to
        ``fax_number`` right now, in words for the page, or None when it can.
        See DIRECT_FAX_PER_EMAIL, DIRECT_FAX_PER_NUMBER and
        DIRECT_FAX_DAILY_LIMIT. ``exclude_pk`` is the asking request's own
        row (stage_direct_fax's reservation, or the fax direct_resend_refusal
        is asked about), which is not counted against it."""
        cutoff = timezone.now() - DIRECT_FAX_WINDOW
        direct = FaxesToSend.objects.filter(direct=True)
        if exclude_pk is not None:
            direct = direct.exclude(pk=exclude_pk)
        recent = direct.filter(date__gte=cutoff)
        daily_limit = getattr(
            settings, "DIRECT_FAX_DAILY_LIMIT", DIRECT_FAX_DAILY_LIMIT
        )
        if recent.count() >= daily_limit:
            return (
                "We've sent as many faxes from this page today as we can. "
                "Please try again tomorrow."
            )
        hashed_email = Denial.get_hashed_email(email)
        if recent.filter(hashed_email=hashed_email).count() >= DIRECT_FAX_PER_EMAIL:
            return (
                f"You've sent {DIRECT_FAX_PER_EMAIL} faxes from this page "
                "today, the most we can send for one person in a day. Please "
                "try again tomorrow."
            )
        key = cls.resend_number_key(fax_number)
        # An older fax tried again today reached this number today too.
        tried = direct.filter(
            Q(date__gte=cutoff) | Q(attempting_to_send_as_of__gte=cutoff)
        )
        to_number = sum(
            1
            for destination in tried.values_list("destination", flat=True)
            if cls.resend_number_key(destination) == key
        )
        if to_number >= DIRECT_FAX_PER_NUMBER:
            return (
                f"We've already sent {DIRECT_FAX_PER_NUMBER} faxes to that "
                "number today. Please try again tomorrow."
            )
        return None

    @classmethod
    def direct_resend_refusal(
        cls, fax: FaxesToSend, fax_phone: Optional[str]
    ) -> Optional[str]:
        """Why the follow-up link can't send this direct fax to ``fax_phone``
        today, in words for the page, or None when it can.

        A new number is held to the direct fax page's own daily limits
        (direct_fax_refusal). Trying the number on file again is left to
        MAX_RESENDS_PER_NUMBER, and an appeal fax has no daily limit."""
        if not fax.direct or cls.resend_number_key(fax_phone) == cls.resend_number_key(
            fax.destination
        ):
            return None
        return cls.direct_fax_refusal(fax.email, fax_phone or "", exclude_pk=fax.pk)

    @classmethod
    def stage_direct_fax(
        cls, document: bytes, email: str, fax_number: str, name: str
    ) -> FaxHelperResults:
        """Stage an uploaded PDF as a direct fax (FaxesToSend.direct) and
        start sending it, or raise DirectFaxRefused when a daily limit is
        reached (direct_fax_refusal).

        The limits are checked after the fax's row is created, so the row is
        the request's reservation. Run outside a transaction, as views are
        (ATOMIC_REQUESTS is off), each row is committed before its own count
        runs, so of several requests at once the one past a limit always
        counts enough rows to be refused; checking before creating let them
        all through together (review). The worst case is the other way:
        requests racing for the last place may all be refused.

        The fax is marked asked-to-send (paid) only once a sender has it, as
        stage_appeal_as_fax links its appeal only then: stranded_faxes takes
        only those, so a fax whose staging raised to the person is never
        sent behind their back. On a failed dispatch the row and its
        document are deleted, and the error raised.
        """
        from django.core.files.base import ContentFile

        fts = FaxesToSend.objects.create(
            paid=False,
            direct=True,
            hashed_email=Denial.get_hashed_email(email),
            email=email,
            name=name,
            # Required on the model; a direct fax has no letter, only the PDF.
            appeal_text="",
            destination=fax_number,
        )
        refusal = cls.direct_fax_refusal(email, fax_number, exclude_pk=fts.pk)
        if refusal is not None:
            fts.delete()
            raise DirectFaxRefused(refusal)
        try:
            # The field encrypts what it stores.
            fts.combined_document_enc.save(
                f"direct_fax_{fts.uuid}.pdf", ContentFile(document), save=False
            )
            fts.save(update_fields=["combined_document_enc"])
            _dispatch_or_ray_fax(fts.hashed_email, str(fts.uuid))
        except Exception:
            fts.delete()
            raise
        FaxesToSend.objects.filter(pk=fts.pk).update(paid=True)
        return FaxHelperResults(uuid=str(fts.uuid), hashed_email=fts.hashed_email)

    @classmethod
    def _requested_unsent_faxes(cls, now: datetime) -> QuerySet[FaxesToSend]:
        """The unsent faxes someone asked to send (paid, or should_send),
        staged more than REQUESTED_SEND_GRACE ago, oldest first.

        Only faxes an appeal links (staging links it once a sender has the
        fax, so not one whose staging showed the person an error). A fax
        staged again for the same denial is left to the newer one, which is
        how a retry after an error looks, whichever code staged it. A direct
        fax (FaxesToSend.direct) has no appeal or denial and is taken once
        staging marked it paid.
        """
        return (
            FaxesToSend.objects.filter(Q(paid=True) | Q(should_send=True))
            # A direct fax has no appeal; it is marked paid only once a
            # sender has it (stage_direct_fax).
            .filter(
                Q(Exists(Appeal.objects.filter(fax=OuterRef("pk")))) | Q(direct=True)
            )
            # Precheck stops on a fax with no denial without marking it, so
            # it would come back every pass; a direct fax needs none.
            .filter(Q(denial_id__isnull=False) | Q(direct=True))
            .filter(
                ~Exists(
                    FaxesToSend.objects.filter(
                        denial_id=OuterRef("denial_id"), fax_id__gt=OuterRef("fax_id")
                    )
                )
            )
            .filter(sent=False, date__lt=now - REQUESTED_SEND_GRACE)
            .order_by("date")
        )

    @classmethod
    def staff_sendable_faxes(cls) -> QuerySet[FaxesToSend]:
        """The faxes the staff fax page sends, by address or by number.

        Those someone asked to send that no send may still be running for,
        staged inside FAX_RESEND_WINDOW. An older request may no longer be
        wanted, so staff resend those one at a time from the fax queue.
        """
        now = timezone.now()
        return cls._requested_unsent_faxes(now).filter(
            _no_send_running(now), date__gte=now - FAX_RESEND_WINDOW
        )

    @classmethod
    def _blocking_send_each(cls, faxes: QuerySet[FaxesToSend]) -> FaxBatchResult:
        """Send these staff_sendable_faxes one after another."""
        tried = sent = 0
        for pk, hashed_email, uuid in list(
            faxes.values_list("pk", "hashed_email", "uuid")
        ):
            # Each send takes minutes. By its turn a fax may have been
            # replaced by a newer one, or picked up by another sender.
            if not cls.staff_sendable_faxes().filter(pk=pk).exists():
                continue
            tried += 1
            if _blocking_dispatch_or_ray_fax(hashed_email, str(uuid)):
                sent += 1
        return FaxBatchResult(tried=tried, sent=sent)

    @classmethod
    def blocking_dosend_target(cls, email: str) -> FaxBatchResult:
        """
        Send a specific email's staff_sendable_faxes, blocking until complete.

        Args:
            email: Email address to send faxes for

        Returns:
            How many were tried, and how many were confirmed sent
        """
        return cls._blocking_send_each(
            cls.staff_sendable_faxes().filter(email__iexact=email)
        )

    @classmethod
    def blocking_dosend_all(cls, count: int) -> FaxBatchResult:
        """
        Send the oldest staff_sendable_faxes, blocking until complete.

        Args:
            count: Maximum number of faxes to send

        Returns:
            How many were tried, and how many were confirmed sent
        """
        return cls._blocking_send_each(cls.staff_sendable_faxes()[:count])

    @classmethod
    def resend_refusal(cls, fax: FaxesToSend) -> Optional[str]:
        """
        Why the follow-up link can't re-send this fax, or None when it can.

        A fax that went through stays sent (RESEND_DELIVERED), and a fax
        staged more than FAX_RESEND_WINDOW ago can't be re-sent from its
        link (RESEND_EXPIRED). While a send may still be running, the fax
        waits for it (RESEND_IN_PROGRESS). A failed fax, or one with no
        number, inside the window can be re-sent.
        """
        if fax.sent and fax.fax_success:
            return RESEND_DELIVERED
        if cls.link_expired(fax):
            return RESEND_EXPIRED
        if cls.send_in_progress(fax):
            return RESEND_IN_PROGRESS
        return None

    @classmethod
    def send_in_progress(cls, fax: FaxesToSend) -> bool:
        """Whether a send may still be running for this fax: one holds the
        vendor-send claim, or one started within SEND_ATTEMPT_LIVE and has
        not finished. The same rule as _no_send_running."""
        if fax.vendor_send_completed:
            return True
        started = fax.attempting_to_send_as_of
        return (
            not fax.sent
            and started is not None
            and timezone.now() - started < SEND_ATTEMPT_LIVE
        )

    @classmethod
    def link_expired(cls, fax: FaxesToSend) -> bool:
        """Whether the fax was staged more than FAX_RESEND_WINDOW ago, so the
        links that carry its pair no longer act on it."""
        return timezone.now() - fax.date > FAX_RESEND_WINDOW

    @staticmethod
    def resend_number_key(fax_phone: Optional[str]) -> str:
        """The key resends_by_number counts a number under: its digits, less
        a leading US 1, so "(555) 123-4567" and "1-555-123-4567" are one
        number. Text with no digits counts as itself."""
        digits = re.sub(r"\D", "", fax_phone or "")
        if len(digits) == 11 and digits.startswith("1"):
            digits = digits[1:]
        return digits or (fax_phone or "").strip()

    @classmethod
    def resends_to(cls, fax: FaxesToSend, fax_phone: Optional[str]) -> int:
        """How many times the follow-up link has re-sent this fax to
        fax_phone."""
        counts = fax.resends_by_number
        if not isinstance(counts, dict):
            return 0
        count = counts.get(cls.resend_number_key(fax_phone), 0)
        return count if isinstance(count, int) else 0

    @classmethod
    def resend_limit_reached(cls, fax: FaxesToSend, fax_phone: Optional[str]) -> bool:
        """Whether the follow-up link has already re-sent this fax to
        fax_phone MAX_RESENDS_PER_NUMBER times."""
        return cls.resends_to(fax, fax_phone) >= MAX_RESENDS_PER_NUMBER

    @classmethod
    def resend(cls, fax_phone: str, uuid: str, hashed_email: str) -> bool:
        """
        Resend a fax to a new phone number.

        Args:
            fax_phone: New destination fax number
            uuid: UUID of the fax to resend
            hashed_email: Hashed email for lookup

        Returns:
            True if resend was initiated, False when resend_refusal turns it
            down (the fax was delivered, is older than FAX_RESEND_WINDOW, or
            a send may still be running for it), when it was already
            re-sent to fax_phone MAX_RESENDS_PER_NUMBER times, or when a
            daily limit stops a direct fax (direct_resend_refusal)
        """
        # The row is locked from the count check to the write, so two
        # submits can't both count against the same last try.
        with transaction.atomic():
            f = (
                FaxesToSend.objects.select_for_update()
                .filter(hashed_email=hashed_email, uuid=uuid)
                .get()
            )
            refusal = cls.resend_refusal(f)
            if refusal is None and cls.resend_limit_reached(f, fax_phone):
                refusal = RESEND_LIMIT_REACHED
            if refusal is None and cls.direct_resend_refusal(f, fax_phone):
                refusal = RESEND_DAILY_LIMIT
            if refusal is not None:
                logger.info(f"Fax uuid={uuid} not re-sent: {refusal}")
                return False
            counts = (
                dict(f.resends_by_number)
                if isinstance(f.resends_by_number, dict)
                else {}
            )
            counts[cls.resend_number_key(fax_phone)] = cls.resends_to(f, fax_phone) + 1
            # One conditional update that also marks the attempt, so a send
            # that started since the check above, or a second submit before
            # this one's precheck, can't overlap it. Precheck marks it again
            # as it runs.
            now = timezone.now()
            started = (
                FaxesToSend.objects.filter(pk=f.pk)
                .filter(_no_send_running(now))
                .update(
                    destination=fax_phone,
                    should_send=True,
                    sent=False,
                    attempting_to_send_as_of=now,
                    resends_by_number=counts,
                )
            )
        if not started:
            logger.info(f"Fax uuid={uuid} not re-sent: {RESEND_IN_PROGRESS}")
            return False
        # force_restart supersedes any workflow still open for this fax so the
        # corrected destination is not dropped by a run already past its send
        # step (which would never re-read the new number).
        try:
            _dispatch_or_ray_fax(hashed_email, uuid, force_restart=True)
        except Exception:
            # Nothing started, so nothing is under way: unmark the attempt.
            # The count stays: the fax is left unsent with should_send, so
            # the stranded-fax redispatch or the Ray sweep can still send it
            # to this number, and that send must use up one of its tries.
            FaxesToSend.objects.filter(pk=f.pk, attempting_to_send_as_of=now).update(
                attempting_to_send_as_of=None
            )
            raise
        return True

    @classmethod
    def remote_send_fax(cls, hashed_email: str, uuid: str) -> str:
        """
        Send a fax using ray non-blocking.

        Args:
            hashed_email: Hashed email for the fax
            uuid: UUID of the fax to send

        Returns:
            ``"already_sent"`` if the fax already went out successfully (so the
            caller can confirm receipt instead of silently re-rendering a
            "sending" page), otherwise ``"dispatched"``.
        """
        f = FaxesToSend.objects.filter(hashed_email=hashed_email, uuid=uuid).get()
        if f.sent and f.fax_success:
            # Idempotent request -- e.g. a browser refresh/prefetch of the Stripe
            # success page re-hitting this GET. The fax already went out; don't
            # re-dispatch, and tell the caller so it can show a real confirmation
            # rather than an identical "thank you, sending" page.
            logger.info(
                f"Fax uuid={uuid} already sent successfully; confirming receipt"
            )
            return "already_sent"
        # Mark fax as to be sent just in case ray doesn't follow through
        f.should_send = True
        f.paid = True
        # Only these fields, so a claim taken since the load isn't undone.
        f.save(update_fields=["should_send", "paid"])
        _dispatch_or_ray_fax(hashed_email, uuid)
        return "dispatched"

    @classmethod
    def stranded_faxes(cls) -> List[Tuple[str, str]]:
        """The (hashed_email, uuid) of each fax whose dispatch was lost,
        oldest first.

        A requested fax still unsent (_requested_unsent_faxes), with no
        attempt started and no claim held, never reached a sender: its
        Temporal start failed and the Ray fallback failed or was lost. Only
        those staged inside REDISPATCH_WINDOW, and at most REDISPATCH_BATCH
        of them.
        """
        now = timezone.now()
        stranded = (
            cls._requested_unsent_faxes(now)
            .filter(
                attempting_to_send_as_of__isnull=True,
                vendor_send_completed=False,
                date__gte=now - REDISPATCH_WINDOW,
            )
            .values_list("hashed_email", "uuid")[:REDISPATCH_BATCH]
        )
        return [(hashed_email, str(fax_uuid)) for hashed_email, fax_uuid in stranded]

    @classmethod
    async def aredispatch_stranded_faxes(cls) -> int:
        """Start a SendFaxWorkflow for each stranded fax; returns how many
        have a run, the ones already open included.

        Temporal only: a start uses the fax's own workflow id, so a fax that
        matches again on a later pass while its run is open starts nothing
        new. A Ray send has no such guard and could be queued twice, so with
        Temporal off nothing is sent, and a start that fails waits for the
        next pass.
        """
        if not getattr(settings, "TEMPORAL_ENABLED", False):
            return 0
        stranded = await database_sync_to_async(cls.stranded_faxes)()
        if not stranded:
            return 0
        return await _astart_fax_sends(stranded)


async def _astart_fax_sends(faxes: Iterable[Tuple[str, str]]) -> int:
    """Start a SendFaxWorkflow for each (hashed_email, uuid), each connect
    and start bounded by REDISPATCH_START_TIMEOUT; returns how many have a
    run. A run already open for a fax counts and is left alone."""
    from temporalio.exceptions import WorkflowAlreadyStartedError

    from fighthealthinsurance.temporal_client import (
        get_temporal_client,
        start_send_fax_workflow,
    )

    limit = REDISPATCH_START_TIMEOUT.total_seconds()
    client = await asyncio.wait_for(get_temporal_client(), limit)
    held = 0
    for hashed_email, fax_uuid in faxes:
        try:
            await asyncio.wait_for(
                start_send_fax_workflow(
                    hashed_email,
                    fax_uuid,
                    client=client,
                    rpc_timeout=REDISPATCH_START_TIMEOUT,
                ),
                limit,
            )
        except WorkflowAlreadyStartedError:
            pass
        except Exception:
            logger.opt(exception=True).warning(
                f"Could not start a send for stranded fax uuid={fax_uuid}"
            )
            continue
        held += 1
    return held
