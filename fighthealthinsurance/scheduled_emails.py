"""Queue + sender for emails deferred to the recipient's likely business hours.

``enqueue_scheduled_email`` records a templated email plus the timezone window
that gates it (see ``business_hours.py``). ``ScheduledEmailSender`` is driven by
``EmailPollingActor`` to deliver due emails once their window is open, mirroring
the existing ``FollowUpEmailSender`` pattern.

The same table keeps the emails that failed to send: ``send_fallback_email``
records one with ``queue_unsent_email``, and a scheduled email that ran out of
attempts stays as one. Nothing sends those by itself. Staff do from
/timbit/help/unsent_emails or the admin (Scheduled emails, "Not sent"), or
Stripe does by sending the event again.
"""

import datetime
from typing import Any, Optional
from urllib.parse import parse_qs, urlsplit

from django.contrib import messages
from django.db import transaction
from django.db.models import QuerySet
from django.utils import timezone

from loguru import logger

from fighthealthinsurance.business_hours import (
    is_within_business_hours,
    next_business_hours_start,
    resolve_send_timezone,
)
from fighthealthinsurance.email_utils import is_blocked_email
from fighthealthinsurance.followup_emails import AsyncEmailSenderMixin
from fighthealthinsurance.models import ScheduledEmail
from fighthealthinsurance.utils import (
    describe_error_for_logging,
    mask_email_for_logging,
    send_fallback_email,
)

# Retry backoff for a scheduled email whose send raised: exponential per attempt
# (1h, 2h, 4h, ... capped) so a permanently-broken row doesn't churn the queue
# at a fixed interval until it gives up.
_INITIAL_SEND_RETRY_BACKOFF = datetime.timedelta(hours=1)
_MAX_SEND_RETRY_BACKOFF = datetime.timedelta(hours=24)
# Stop retrying after this many failed attempts so a permanently-broken row
# doesn't churn the queue forever. An unsent row at or past it waits for staff.
MAX_SEND_ATTEMPTS = 8
# Soft-claim window: when a poller picks up a due row it pushes ``send_after``
# this far out *before* the external send, so a second concurrent poller won't
# also grab it. If the sender dies mid-send the row simply becomes eligible
# again after this hour rather than being lost or double-sent.
_SOFT_CLAIM_TTL = datetime.timedelta(hours=1)
# The most staff can send again at once: each can take several seconds to fail,
# and the page waits for them all.
SEND_AGAIN_LIMIT = 20


def enqueue_scheduled_email(
    *,
    to_email: str,
    subject: str,
    template_name: str,
    context: Optional[dict] = None,
    cc: Optional[list[str]] = None,
    phone: Optional[str] = None,
    purpose: str = "",
) -> ScheduledEmail:
    """Queue a templated email to be sent during the recipient's business hours.

    The recipient's timezone is inferred from ``phone`` when possible (otherwise
    the conservative cross-US Pacific overlap is used), and ``send_after`` is set
    to the next opening of that window.
    """
    tz_name, is_specific = resolve_send_timezone(phone)
    send_after = next_business_hours_start(tz_name, is_specific)
    return ScheduledEmail.objects.create(
        to_email=to_email,
        subject=subject,
        template_name=template_name,
        context=context or {},
        cc=list(cc or []),
        send_after=send_after,
        send_timezone=tz_name,
        timezone_is_specific=is_specific,
        purpose=purpose,
    )


def queue_unsent_email(
    *,
    to_email: str,
    subject: str,
    template_name: str,
    context: Optional[dict],
    error: Exception,
    cc: Optional[list[str]] = None,
    reference: str = "",
    staff_copy: bool = True,
) -> None:
    """Keep an email that failed to send, for ``send_again``. Never raises: the
    caller is already handling the failed send."""
    try:
        # Its own savepoint, so a failure here can't spoil a caller's transaction.
        with transaction.atomic():
            queued = ScheduledEmail.objects.create(
                to_email=to_email,
                subject=subject,
                template_name=template_name,
                context=context or {},
                cc=list(cc or []),
                # Out of attempts from the start, so the poller leaves it alone.
                attempts=MAX_SEND_ATTEMPTS,
                last_error=str(error)[:2000],
                reference=reference,
                staff_copy=staff_copy,
            )
        logger.info(
            f"Email '{template_name}' kept as scheduled email {queued.pk} "
            "for staff to send again"
        )
    except Exception as e:
        logger.opt(exception=True).error(
            f"Email '{template_name}' was not sent and could not be kept: "
            f"{describe_error_for_logging(e, to_email)}"
        )


def unsent_emails() -> QuerySet[ScheduledEmail]:
    """The emails that failed and that nothing will send by itself."""
    return ScheduledEmail.objects.filter(sent=False, attempts__gte=MAX_SEND_ATTEMPTS)


class EmailNotSentError(Exception):
    """``send_again`` had a reason not to send the email."""


class EmailOutOfDateError(EmailNotSentError):
    """What the email says stopped being true, so it must never go out."""


def _out_of_date_reason(queued: ScheduledEmail) -> Optional[str]:
    """Why a kept email no longer works, or None when it still does.

    Only an account activation email goes out of date by itself: its link holds
    a token that is deleted when it is used or a newer email replaces it
    (fhi_users.emails.send_verification_email), and that expires.
    """
    if queued.template_name != "acc_active_email":
        return None
    # Imported here: fhi_users imports this package's modules.
    from fhi_users.models import VerificationToken

    link = str((queued.context or {}).get("activation_link") or "")
    params = parse_qs(urlsplit(link).query)
    token = params.get("token", [""])[0]
    uid = params.get("uid", [""])[0]
    if (
        token
        and uid.isdecimal()
        and VerificationToken.objects.filter(
            user_id=uid, token=token, expires_at__gt=timezone.now()
        ).exists()
    ):
        return None
    return "Activation link was replaced, used or has expired"


def send_again(queued: ScheduledEmail) -> None:
    """Send one of ``unsent_emails()`` now, whatever the time of day.

    Raises if it isn't sent, and it stays in the queue. Claimed first, so staff
    and Stripe can't both send it.
    """
    now = timezone.now()
    row = ScheduledEmail.objects.filter(pk=queued.pk)
    claimed = (
        unsent_emails()
        .filter(pk=queued.pk, send_after__lte=now)
        .update(send_after=now + _SOFT_CLAIM_TTL)
    )
    if not claimed:
        raise EmailNotSentError("Already sent, or being sent now")
    queued.refresh_from_db()
    try:
        if is_blocked_email(queued.to_email):
            raise EmailNotSentError("Recipient is blocked")
        out_of_date = _out_of_date_reason(queued)
        if out_of_date:
            raise EmailOutOfDateError(out_of_date)
        _send(queued)
    except Exception as e:
        row.update(
            attempts=queued.attempts + 1, last_error=str(e)[:2000], send_after=now
        )
        raise
    row.update(sent=True, sent_at=now, attempts=queued.attempts + 1)


def send_chosen_again(request: Any, chosen: QuerySet[ScheduledEmail]) -> None:
    """Send the emails staff chose, oldest first and up to SEND_AGAIN_LIMIT,
    and tell them how it went."""
    waiting = unsent_emails().filter(pk__in=chosen.values("pk")).order_by("created")
    found = waiting.count()
    skipped = chosen.count() - found
    sent = failed = 0
    for queued in waiting[:SEND_AGAIN_LIMIT]:
        try:
            send_again(queued)
            sent += 1
        except Exception as e:
            failed += 1
            logger.warning(
                f"Scheduled email {queued.pk} was not sent again: "
                f"{describe_error_for_logging(e, queued.to_email, *(queued.cc or []))}"
            )
    if sent:
        messages.success(request, f"Sent: {sent}.")
    if failed:
        messages.error(request, f"Not sent: {failed}. Each one's last error says why.")
    if found > SEND_AGAIN_LIMIT:
        left = found - SEND_AGAIN_LIMIT
        messages.warning(request, f"Not tried yet: {left}. Run this again for them.")
    if skipped:
        messages.warning(
            request,
            f"Skipped: {skipped}, already sent or still waiting for their time.",
        )


def send_again_for(reference: str) -> None:
    """Send the unsent emails kept with this reference. Raises on the first
    that fails; does nothing when staff have sent or deleted them already.
    One that is out of date is left to staff: trying it again can't help."""
    for queued in unsent_emails_for(reference):
        try:
            send_again(queued)
        except EmailOutOfDateError as e:
            logger.info(f"Scheduled email {queued.pk} was not sent again: {e}")


def unsent_emails_for(reference: str) -> QuerySet[ScheduledEmail]:
    """The unsent emails kept with this reference; none for a blank one."""
    if not reference:
        return ScheduledEmail.objects.none()
    return unsent_emails().filter(reference=reference)


def _send(queued: ScheduledEmail) -> None:
    send_fallback_email(
        subject=queued.subject,
        template_name=queued.template_name,
        context=queued.context or {},
        to_email=queued.to_email,
        cc=queued.cc or None,
        staff_copy=queued.staff_copy,
        # It is in the queue already.
        queue_if_unsent=False,
    )


class ScheduledEmailSender(AsyncEmailSenderMixin):
    """Delivers queued ``ScheduledEmail`` rows once their window is open."""

    def find_candidates(self) -> list[ScheduledEmail]:
        """Unsent, not-given-up emails whose ``send_after`` has passed, oldest first."""
        now = timezone.now()
        return list(
            ScheduledEmail.objects.filter(
                sent=False,
                send_after__lte=now,
                attempts__lt=MAX_SEND_ATTEMPTS,
            ).order_by("send_after")[:100]
        )

    def dosend(
        self,
        scheduled_email: Optional[ScheduledEmail] = None,
        scheduled_email_id: Optional[int] = None,
    ) -> bool:
        """Send one queued email if its window is open; otherwise defer it.

        Returns ``True`` only when an email is actually sent. A row whose window
        has since closed is rescheduled to the next opening (returns ``False``),
        and a send failure is backed off and recorded (returns ``False``).
        """
        if scheduled_email is None and scheduled_email_id is not None:
            scheduled_email = ScheduledEmail.objects.filter(
                pk=scheduled_email_id
            ).first()
        if scheduled_email is None:
            return False
        se = scheduled_email
        if se.sent:
            return False

        now = timezone.now()
        # Fail closed if the recipient became blocked between enqueue time and
        # now (blocklist deploys, or a future producer without the enqueue-time
        # pre-check): send_fallback_email silently no-ops for blocked addresses,
        # which would otherwise be recorded below as a successful delivery.
        # Terminal, not retried -- the blocklist is static config.
        if is_blocked_email(se.to_email):
            se.last_error = "recipient blocked at send time"
            se.attempts = MAX_SEND_ATTEMPTS
            se.save(update_fields=["attempts", "last_error"])
            logger.warning(
                f"Scheduled email {se.pk} to blocked address "
                f"{mask_email_for_logging(se.to_email)}; giving up without sending"
            )
            return False

        # Re-check the live window: a row can become due (send_after passed) but
        # only after its window already closed for the day -> wait for next open.
        if not is_within_business_hours(now, se.send_timezone, se.timezone_is_specific):
            se.send_after = next_business_hours_start(
                se.send_timezone, se.timezone_is_specific, now=now
            )
            se.save(update_fields=["send_after"])
            return False

        # Atomically soft-claim the row before the external send so two
        # concurrent pollers can't both deliver it: push ``send_after`` an hour
        # out, conditional on the row still being due and unsent. Only the first
        # claimant matches (others now see a future ``send_after`` and skip); a
        # crash mid-send just lets the row become eligible again after the claim
        # window instead of double-sending.
        claimed = ScheduledEmail.objects.filter(
            pk=se.pk,
            sent=False,
            send_after__lte=now,
            attempts__lt=MAX_SEND_ATTEMPTS,
        ).update(send_after=now + _SOFT_CLAIM_TTL)
        if claimed == 0:
            return False
        se.refresh_from_db()

        try:
            _send(se)
        except Exception as e:
            # Exponential backoff keyed on attempts already made (1h, 2h, 4h ...
            # capped) so a broken template/backend stops churning the queue.
            retry_backoff = min(
                _INITIAL_SEND_RETRY_BACKOFF * (2**se.attempts),
                _MAX_SEND_RETRY_BACKOFF,
            )
            se.attempts = se.attempts + 1
            se.last_error = str(e)[:2000]
            # Out of attempts, it waits for staff, who can send it at once.
            gave_up = se.attempts >= MAX_SEND_ATTEMPTS
            se.send_after = now if gave_up else now + retry_backoff
            se.save(update_fields=["attempts", "last_error", "send_after"])
            logger.warning(
                f"Failed to send scheduled email {se.pk} to "
                f"{mask_email_for_logging(se.to_email)} "
                f"(attempt {se.attempts}): "
                f"{describe_error_for_logging(e, se.to_email, *(se.cc or []))}"
            )
            return False

        se.sent = True
        se.sent_at = now
        se.attempts = se.attempts + 1
        se.save(update_fields=["sent", "sent_at", "attempts"])
        return True

    async def _asend_one(self, candidate: Any) -> bool:
        return await self.adosend(scheduled_email=candidate)
