"""Shared, orchestrator-agnostic fax-send steps.

These functions hold the actual fax-sending business logic so that the Ray
``FaxActor`` and the Temporal fax activities run *identical* code rather than
two drifting copies. Each function operates on a loaded ``FaxesToSend``
instance; callers that only hold the opaque ``(hashed_email, uuid)`` identifiers
use :func:`load_fax` first.

Only the hashed email + uuid ever need to cross an orchestration boundary, so no
PHI is handed to Ray or written into Temporal workflow history -- the document,
destination, and patient details are re-hydrated from the database inside each
step.
"""

import asyncio
import os
from typing import TYPE_CHECKING, Optional, Union
from uuid import UUID

from django.conf import settings
from django.core.mail import send_mail
from django.urls import reverse
from django.utils import timezone

from loguru import logger

from fighthealthinsurance.fax_status import (
    FAILURE_BUSY,
    FAILURE_DISCONNECTED,
    FAILURE_INVALID_NUMBER,
    FAILURE_NO_ANSWER,
    FAILURE_OUR_SIDE,
    FAILURE_VOICE,
    REMOTE_LINE_FAILURES,
    STATUS_ALREADY_SENT,
    STATUS_MISSING_DENIAL,
    STATUS_MISSING_DESTINATION,
    STATUS_NOT_FOUND,
    STATUS_OK,
)
from fighthealthinsurance.fax_number_check import NonFaxNumber, lookup_non_fax_number
from fighthealthinsurance.fax_utils import FaxSendReport, flexible_fax_magic
from fighthealthinsurance.utils import (
    build_fallback_email,
    describe_error_for_logging,
    get_env_variable,
)

if TYPE_CHECKING:
    from fighthealthinsurance.models import FaxesToSend


def fax_followup_subject(
    fax_success: bool, missing_destination: bool, direct: bool = False
) -> str:
    """The patient's follow-up subject says how the fax went, as its body
    does (emails/fax_followup.txt). A direct fax (FaxesToSend.direct) is a
    document the person uploaded, not an appeal we wrote, so its subject
    doesn't call it one."""
    what = "fax" if direct else "appeal fax"
    if fax_success:
        return f"Your {what} was sent"
    if missing_destination:
        return "We need a fax number to send your " + ("fax" if direct else "appeal")
    return f"There may have been a problem sending your {what}"


# What support reads about a failure reason (fax_status.FAILURE_*).
FAILURE_REASON_SUMMARIES = {
    FAILURE_VOICE: "answered by a person or phone menu, not a fax machine (likely a voice line)",
    FAILURE_DISCONNECTED: "number disconnected / not in service",
    FAILURE_INVALID_NUMBER: "number refused as invalid before dialing",
    FAILURE_BUSY: "line busy",
    FAILURE_NO_ANSWER: "no answer",
    FAILURE_OUR_SIDE: "our fax system (backend login / modem / document / timeout)",
}


def known_non_fax_number(fax) -> Optional[NonFaxNumber]:
    """The known voice line / dead number this fax is going to, or None.

    Best-effort: a lookup error only costs the note, never the send."""
    try:
        return lookup_non_fax_number(fax.destination)
    except Exception:
        logger.opt(exception=True).warning("Known non-fax number lookup failed")
        return None


def failure_note(fax, non_fax: Optional[NonFaxNumber]) -> tuple[str, str]:
    """(status label, one line for support) saying whose problem a failed
    fax most likely is: the number, the far end's line, or our fax system.
    ("", "") when nothing points either way."""
    if non_fax is not None:
        return (
            "likely wrong number",
            f"{fax.destination} is a known {non_fax.kind} number"
            + (f" ({non_fax.label})" if non_fax.label else "")
            + ": almost certainly a wrong number, not a fax problem to investigate.",
        )
    reason = getattr(fax, "failure_reason", None)
    if reason in (FAILURE_VOICE, FAILURE_DISCONNECTED, FAILURE_INVALID_NUMBER):
        return (
            "likely wrong number",
            f"The fax line reported: {FAILURE_REASON_SUMMARIES[reason]}. Probably "
            "a wrong number, not our fax system; consider adding it in the "
            "admin under Known non fax numbers if it keeps coming up.",
        )
    if reason in REMOTE_LINE_FAILURES:
        return (
            "remote line",
            f"The fax line reported: {FAILURE_REASON_SUMMARIES[reason]}. Probably "
            "the other end, not our fax system; a resend usually works.",
        )
    if reason == FAILURE_OUR_SIDE:
        return (
            "likely OUR fax system",
            "This looks like a problem on our side, not the number: worth "
            "investigating (see what the backend said).",
        )
    return ("", "")


def send_fax_status_notification(
    fax, fax_success, missing_destination, missing_denial=False, non_fax=None
):
    """Send internal notification email about fax status to support."""
    notify = get_env_variable("FAX_STATUS_NOTIFICATIONS", "true").lower() == "true"
    if not notify:
        return
    status = "SUCCESS" if fax_success else "FAILED"
    if missing_destination:
        status = "FAILED (missing destination)"
    if missing_denial:
        status = "FAILED (missing denial)"
    label, note = ("", "") if fax_success else failure_note(fax, non_fax)
    if label and not (missing_destination or missing_denial):
        status = f"FAILED ({label})"
    denial_id = getattr(fax.denial_id, "pk", None)
    body = (
        f"Fax Status: {status}\n"
        f"Fax ID: {fax.fax_id}\n"
        f"UUID: {fax.uuid}\n"
        f"Destination: {fax.destination or 'N/A'}\n"
        f"Denial ID: {denial_id}\n"
        f"Professional: {fax.professional}\n"
    )
    if not fax_success:
        reason = getattr(fax, "failure_reason", None)
        detail = getattr(fax, "failure_detail", None)
        if reason:
            body += f"Failure reason: {FAILURE_REASON_SUMMARIES.get(reason, reason)}\n"
        if detail:
            body += f"Backend said: {detail}\n"
        if note:
            body += f"Note: {note}\n"
    try:
        send_mail(
            f"Fax {status} - ID {fax.fax_id}",
            body,
            settings.DEFAULT_FROM_EMAIL,
            ["support42@fighthealthinsurance.com"],
        )
    except Exception as e:
        logger.opt(exception=True).error(
            f"Error sending fax status notification: {describe_error_for_logging(e)}"
        )


def load_fax(hashed_email: str, fax_uuid: Union[str, UUID]) -> Optional["FaxesToSend"]:
    """Look up a fax by its opaque ``(hashed_email, uuid)`` identifiers."""
    from fighthealthinsurance.models import FaxesToSend

    if not isinstance(fax_uuid, str):
        fax_uuid = str(fax_uuid)
    try:
        return (
            FaxesToSend.objects.filter(uuid=fax_uuid, hashed_email=hashed_email)
            .select_related("denial_id")
            .get()
        )
    except FaxesToSend.DoesNotExist:
        logger.warning(f"Fax not found for uuid={fax_uuid}")
        return None


def release_send_claim(fax: "FaxesToSend") -> None:
    """Undo a vendor-send claim after a failed send so it can be retried.

    Also called as its own Temporal activity after a failed workflow send: a
    worker killed mid-send (OOM, eviction) dies with the claim still True and
    no in-process ``except`` left alive to release it, which blocked every
    later resend until a human cleared the flag (observed 2026-08-30).
    """
    from fighthealthinsurance.models import FaxesToSend

    try:
        FaxesToSend.objects.filter(pk=fax.pk).update(vendor_send_completed=False)
        fax.vendor_send_completed = False
    except Exception:
        logger.opt(exception=True).error(
            f"Failed to release vendor send claim for fax uuid={fax.uuid}"
        )


def precheck_fax(fax: "FaxesToSend") -> str:
    """Validate a fax and, when ready, mark it as being attempted.

    Returns one of the ``STATUS_*`` constants. ``STATUS_OK`` means the fax has a
    denial and destination and has been stamped ``attempting_to_send_as_of`` --
    the caller should proceed to :func:`send_fax_via_vendor`.
    """
    if fax.sent and fax.fax_success:
        # Idempotency guard: never re-send a fax that already went out
        # successfully (e.g. a duplicate Temporal dispatch or resend race).
        # A *failed* attempt (sent=True, fax_success=False) may be retried,
        # matching the original FaxActor behavior.
        logger.info(f"Fax uuid={fax.uuid} already sent successfully; skipping")
        return STATUS_ALREADY_SENT
    denial = fax.denial_id
    # A direct fax is an uploaded document with no denial behind it.
    if denial is None and not fax.direct:
        logger.warning(f"Fax uuid={fax.uuid} has no denial id")
        send_fax_status_notification(fax, False, False, missing_denial=True)
        return STATUS_MISSING_DENIAL
    if fax.destination is None:
        logger.warning(f"Fax uuid={fax.uuid} has no destination")
        return STATUS_MISSING_DESTINATION
    fax.attempting_to_send_as_of = timezone.now()
    # A new attempt starts with no failure reason, so a send that dies
    # before recording one (a worker killed mid-send, say) never reports
    # the last attempt's reason as this one's.
    fax.failure_reason = None
    fax.failure_detail = None
    # Only these fields: a full save would write back a claim, number or
    # sent flag another sender or a resend changed since this row loaded.
    fax.save(
        update_fields=["attempting_to_send_as_of", "failure_reason", "failure_detail"]
    )
    return STATUS_OK


def record_send_outcome(fax: "FaxesToSend", report: Optional[FaxSendReport]) -> None:
    """Keep why the send failed (or clear it after a success) on the row,
    for finalize_fax, which may run in another process (Temporal)."""
    from fighthealthinsurance.models import FaxesToSend

    reason = report.failure_reason if report is not None else None
    detail = (report.detail or None) if report is not None else None
    fax.failure_reason = reason
    fax.failure_detail = detail
    try:
        FaxesToSend.objects.filter(pk=fax.pk).update(
            failure_reason=reason, failure_detail=detail
        )
    except Exception:
        # Only the note in the follow-up emails rides on this.
        logger.opt(exception=True).warning(
            f"Could not record the failure reason for fax uuid={fax.uuid}"
        )


# send_fax_via_vendor outcomes. NOT_OWNER means another sender holds the
# vendor-send claim: the caller must not finalize the fax or release the claim
# (the owner's flow does both) -- reporting it as success recorded phantom
# deliveries when the owner later failed (PR #959 review).
SEND_OK = "sent"
SEND_FAILED = "failed"
SEND_NOT_OWNER = "not_owner"


def send_fax_via_vendor(fax: "FaxesToSend") -> str:
    """Send the fax document through the vendor; returns SEND_OK / SEND_FAILED / SEND_NOT_OWNER.

    Concurrency-safe via an atomic claim: a single conditional UPDATE flips
    ``vendor_send_completed`` False->True, and only the caller that wins the flip
    transmits. A concurrent or later caller (a retry after a crash, or a second
    orchestrator) sees the claim and short-circuits, so a fax is never sent
    twice. A genuinely failed send releases the claim so it can be retried.

    Transport errors are *not* swallowed here -- they propagate so the caller can
    record the outcome. The Temporal workflow catches the resulting
    ``ActivityError`` and finalizes the fax as a failed send (the send activity is
    ``maximum_attempts=1``, so a slow transmission is never retried concurrently);
    the Ray orchestrator in :func:`do_send_fax_object` likewise catches them and
    finalizes as failure, matching the prior actor behavior. The released claim is
    what lets a later explicit resend transmit again.
    """
    from fighthealthinsurance.models import FaxesToSend

    if fax.vendor_send_completed:
        # Fast path: this fax already went to the vendor. The atomic claim below
        # is the authoritative guard against a concurrent sender; this in-memory
        # check just avoids a needless DB round-trip on a sequential retry.
        logger.info(f"Fax uuid={fax.uuid} already handed to vendor; not re-sending")
        return SEND_OK if (fax.sent and fax.fax_success) else SEND_NOT_OWNER
    destination = fax.destination
    if destination is None:
        # precheck_fax already screens this out; guard here too so a direct
        # caller can't crash the vendor send on a missing fax number.
        logger.warning(f"Fax uuid={fax.uuid} has no destination at send time")
        return SEND_FAILED
    # Atomically claim the right to send. The conditional UPDATE flips
    # vendor_send_completed False->True for exactly one caller; any concurrent
    # sender (a Ray delayed sweep racing the Temporal timer, or a Ray fallback
    # racing a Temporal run whose start-ack was lost) loses the claim and returns
    # without re-transmitting. A plain in-memory read of the flag was a TOCTOU
    # race -- the multi-minute vendor call sits between check and write, so two
    # senders both saw False and both faxed the insurer.
    # Assemble the document BEFORE taking the claim. Assembly (PubMed PDF
    # fetches + pandoc) is the memory-hungry phase -- it OOM-killed the worker
    # on 2026-08-30 -- and a death here used to strand the claim without a fax
    # ever reaching the vendor. Assembling first means a crash in this phase
    # leaves the claim untouched and a retry can proceed. Worst case two
    # concurrent senders both assemble (wasted work); the claim below still
    # guarantees only one transmits.
    # get_temporary_document_path leaves cleanup to the caller (delete=False),
    # so remove the temp file on both success and failure paths.
    report = FaxSendReport()
    try:
        document_path = fax.get_temporary_document_path()
    except Exception as e:
        # The document could not be read or rebuilt: our end, not the number.
        report.note(f"{type(e).__name__}: {e}", FAILURE_OUR_SIDE, classify=False)
        record_send_outcome(fax, report)
        raise
    try:
        claimed = FaxesToSend.objects.filter(
            pk=fax.pk, vendor_send_completed=False
        ).update(vendor_send_completed=True)
    except Exception:
        # The document must not outlive a failed claim attempt (PR #959 review).
        try:
            os.unlink(document_path)
        except OSError:
            pass
        raise
    if not claimed:
        logger.info(f"Fax uuid={fax.uuid} already claimed/sent; not re-sending")
        try:
            os.unlink(document_path)
        except OSError:
            pass
        return SEND_OK if (fax.sent and fax.fax_success) else SEND_NOT_OWNER
    fax.vendor_send_completed = True
    denial = fax.denial_id
    extra = ""
    if denial is not None and denial.claim_id is not None and len(denial.claim_id) > 2:
        extra += f"This is regarding claim id {denial.claim_id}."
    if fax.name is not None and len(fax.name) > 2:
        extra += f"This fax is sent on behalf of {fax.name}."
    logger.debug(f"Kicking off fax sending for uuid={fax.uuid}")
    try:
        result = asyncio.run(
            flexible_fax_magic.send_fax(
                input_paths=[document_path],
                extra=extra,
                destination=destination,
                blocking=True,
                professional=fax.professional,
                report=report,
            )
        )
    except Exception as e:
        # The send genuinely failed before completing: release the claim so a
        # legitimate retry (the Temporal retry policy, or a Ray re-send) can send
        # again instead of short-circuiting on a marker for a fax that never
        # went out. Nothing a backend dialed raises out here (FlexibleFaxMagic
        # catches those), so this is our end: building the document, say.
        report.note(f"{type(e).__name__}: {e}", FAILURE_OUR_SIDE, classify=False)
        record_send_outcome(fax, report)
        release_send_claim(fax)
        raise
    finally:
        try:
            os.unlink(document_path)
        except OSError:
            pass
    record_send_outcome(fax, None if result else report)
    if not result:
        # Vendor reported failure without raising -- release the claim too so the
        # failed send can be retried.
        release_send_claim(fax)
    return SEND_OK if result else SEND_FAILED


def finalize_fax(
    fax: "FaxesToSend", fax_success: bool, missing_destination: bool
) -> bool:
    """Record the send outcome and notify the user.

    Marks the fax sent (the durable, must-happen step), then best-effort sends
    the support notification and the user follow-up email / updates the appeal.
    Notification/follow-up failures are logged rather than raised so a flaky
    email never undoes an already-sent fax or triggers a re-send on retry.
    """
    email = fax.email
    # Durable state first: mark the fax sent and persist the appeal BEFORE any
    # notification. finalize runs under an unlimited retry policy, so if a write
    # here fails (e.g. a locked appeal row) the activity retries -- and because
    # the emails come *after* the writes, a retry does not re-notify. (Sending
    # the support email before an unguarded appeal.save() previously re-flooded
    # support on every retry.)
    fax.sent = True
    fax.fax_success = fax_success
    # UPDATE only, never save(): with the pk set, save() falls back to an
    # INSERT when the UPDATE matches no row, which would re-create a fax
    # that a delete-my-data request removed while this send was in flight,
    # appeal text and email included (review). Zero rows means the person
    # is gone: stop here, and send no notifications about their fax.
    # The lifetime sent/delivered counters move inside this same
    # transaction, keyed on two once-only markers on the row: finalize runs
    # under an unlimited retry policy, and a resend resets sent/fax_success,
    # so neither a retry nor a resend may count the same fax again (review).
    from django.db import transaction

    from fighthealthinsurance.models import FaxesToSend

    with transaction.atomic():
        rows = FaxesToSend.objects.filter(pk=fax.pk)
        # sent / fax_success describe the latest attempt, as they always
        # have (a resend resets them). The lifetime counters key off two
        # once-only markers instead, so a resend after a failure, or a
        # failure after a delivery, cannot count the same fax twice.
        present = bool(rows.update(sent=True, fax_success=fax_success))
        if present:
            newly_sent = bool(
                rows.filter(attempt_counted=False).update(attempt_counted=True)
            )
            newly_delivered = fax_success and bool(
                rows.filter(delivery_counted=False).update(delivery_counted=True)
            )
            from fighthealthinsurance.lifetime_counters import note_fax_events

            note_fax_events(newly_sent=newly_sent, newly_delivered=newly_delivered)
    if not present:
        logger.info(f"Fax uuid={fax.uuid} no longer exists at finalize; stopping")
        return True
    if fax.professional:
        appeal = fax.for_appeal
        if appeal is not None:
            appeal.sent = fax_success
            appeal.save(update_fields=["sent", "mod_date"])
        else:
            logger.warning(f"No appeal found for professional fax uuid={fax.uuid}")
    # Best-effort side effects: state is durable now, so these run once and must
    # never raise (a flaky email must not trigger a finalize retry / re-send).
    non_fax = None if fax_success else known_non_fax_number(fax)
    send_fax_status_notification(fax, fax_success, missing_destination, non_fax=non_fax)
    logger.debug(
        f"Fax uuid={fax.uuid} sent (success={fax_success}); checking user notification"
    )
    if fax.professional:
        return True
    from fighthealthinsurance.email_utils import is_blocked_email
    from fighthealthinsurance.scheduled_emails import queue_unsent_email

    if is_blocked_email(email):
        logger.info("Skipping fax follow-up email to blocked address")
        return True
    try:
        fax_redo_link = "https://www.fighthealthinsurance.com" + reverse(
            "fax-followup",
            kwargs={
                "hashed_email": fax.hashed_email,
                "uuid": fax.uuid,
            },
        )
        context = {
            "success": fax_success,
            "fax_redo_link": fax_redo_link,
            "missing_destination": missing_destination,
            "fax_number": fax.destination,
            # A number we know is a voice line, or one the fax line said a
            # person / phone menu answered, or that is out of service.
            "known_non_fax": (
                {"description": non_fax.description} if non_fax else None
            ),
            "failure_reason": getattr(fax, "failure_reason", None),
            "direct": fax.direct,
        }
        subject = fax_followup_subject(fax_success, missing_destination, fax.direct)
        try:
            build_fallback_email(subject, "fax_followup", context, email).send()
        except Exception as e:
            queue_unsent_email(
                to_email=email,
                subject=subject,
                template_name="fax_followup",
                context=context,
                error=e,
                staff_copy=False,
            )
            raise
        logger.info("Fax follow-up email sent")
    except Exception as e:
        logger.opt(exception=True).error(
            f"Error sending fax follow-up email: {describe_error_for_logging(e, email)}"
        )
    return True


def do_send_fax_object(fax: "FaxesToSend") -> bool:
    """Run the full precheck -> send -> finalize sequence for a loaded fax.

    Shared by the Ray ``FaxActor`` and exercised step-by-step by the Temporal
    ``SendFaxWorkflow`` (which runs each step as its own activity).
    """
    status = precheck_fax(fax)
    if status == STATUS_MISSING_DENIAL:
        return False
    if status == STATUS_MISSING_DESTINATION:
        finalize_fax(fax, False, missing_destination=True)
        return False
    if status in (STATUS_ALREADY_SENT, STATUS_NOT_FOUND):
        return False
    try:
        send_status = send_fax_via_vendor(fax)
    except Exception:
        logger.opt(exception=True).error(f"Error sending fax uuid={fax.uuid}")
        send_status = SEND_FAILED
    if send_status == SEND_NOT_OWNER:
        # Another sender owns the claim; its flow will finalize and notify.
        # Finalizing here would record an outcome for a send we did not make.
        logger.info(f"Fax uuid={fax.uuid}: claim held elsewhere; not finalizing")
        return False
    success = send_status == SEND_OK
    finalize_fax(fax, success, missing_destination=False)
    return success
