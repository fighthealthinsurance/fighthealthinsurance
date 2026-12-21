import asyncio
import datetime
import operator
import random
from collections import defaultdict
from functools import reduce
from typing import Any, Optional

from channels.db import database_sync_to_async
from django.conf import settings
from django.db.models import Q, QuerySet
from django.urls import reverse
from django.utils import timezone

from loguru import logger

from fighthealthinsurance.escalation_addresses import appeal_level
from fighthealthinsurance.models import Denial, FollowUpSched, InterestedProfessional
from fighthealthinsurance.utils import mask_email_for_logging, send_fallback_email


class AsyncEmailSenderMixin:
    """Mixin providing async wrappers for email sender classes.

    Requires the subclass to implement find_candidates() and dosend().
    """

    async def afind_candidates(self) -> list[Any]:
        return await database_sync_to_async(self.find_candidates)()  # type: ignore[attr-defined, no-any-return]

    async def adosend(self, **kwargs: Any) -> bool:
        return await database_sync_to_async(self.dosend)(**kwargs)  # type: ignore[attr-defined, no-any-return]

    async def asend_all(
        self, count: Optional[int] = None, candidates: Optional[list] = None
    ) -> int:
        """Async send_all with per-email delay for rate limiting.

        Args:
            count: Maximum number of emails to send.
            candidates: Pre-fetched candidate list. If None, queries DB.
        """
        if candidates is None:
            candidates = await self.afind_candidates()
        if count is not None:
            candidates = candidates[:count]
        sent = 0
        for candidate in candidates:
            result = await self._asend_one(candidate)
            if result:
                sent += 1
                await asyncio.sleep(random.uniform(1.0, 3.0))
        return sent

    async def _asend_one(self, candidate: Any) -> bool:
        """Send to a single candidate. Override in subclass for correct kwarg."""
        raise NotImplementedError


class ThankyouEmailSender(AsyncEmailSenderMixin):
    def _find_candidates(self):
        # Not swept automatically any more: staff send each thank-you from the
        # signup notification (pro_signup_actions.py).
        return InterestedProfessional.objects.filter(
            thankyou_email_sent=False, blocked=False, unsubscribed=False
        )

    def find_candidates(
        self,
    ) -> list[InterestedProfessional]:
        candidates = self._find_candidates()
        # Grab the top 100 candidates.
        return list(candidates[0:100])

    def send_all(self, count: Optional[int] = None) -> int:
        candidates = self._find_candidates()
        selected_candidates = candidates
        if count is not None:
            selected_candidates = candidates[:count]
        return len(
            list(map(lambda f: self.dosend(interested_pro=f), selected_candidates))
        )

    def dosend(
        self,
        email: Optional[str] = None,
        interested_pro: Optional[InterestedProfessional] = None,
    ) -> bool:
        if email is not None:
            interested_pro = InterestedProfessional.objects.filter(email=email)[0]
        if interested_pro is None:
            return False
        email = interested_pro.email
        context = {
            "name": interested_pro.name,
        }

        try:
            send_fallback_email(
                template_name="professional_thankyou",
                subject="Thanks for your interest in our professional version",
                context=context,
                to_email=email,
            )
            interested_pro.thankyou_email_sent = True
            # Update only: a sign-up removed during the send must stay removed.
            InterestedProfessional.objects.filter(pk=interested_pro.pk).update(
                thankyou_email_sent=True, mod_date=datetime.date.today()
            )
            return True
        except Exception as e:
            # Only the type: SMTP refusals carry the full address in their text.
            logger.warning(
                f"Failed to send thank you email to {mask_email_for_logging(email)}: "
                f"{type(e).__name__}"
            )
            return False

    async def _asend_one(self, candidate: Any) -> bool:
        return await self.adosend(interested_pro=candidate)


def withdrawn_follow_ups() -> QuerySet[FollowUpSched]:
    """Follow-up rows still holding an address their case no longer keeps."""
    return FollowUpSched.objects.filter(
        Q(denial_id__raw_email__isnull=True) | Q(denial_id__raw_email="")
    ).exclude(email="")


def clear_case_emails(denial_ids: list[int], cutoff_datetime: datetime.datetime) -> int:
    """Clear these cases' emails and their follow-up copies; returns how many.

    A case with a follow-up pending, or sent after the cutoff, keeps its
    email. That is checked as the update runs, so a round restarted after
    the sweep listed its cases is not cleared.
    """
    still_in_use = FollowUpSched.objects.filter(
        Q(follow_up_sent=False) | Q(follow_up_sent_date__gte=cutoff_datetime)
    ).values("denial_id")
    cleared = (
        Denial.objects.filter(denial_id__in=denial_ids)
        .exclude(denial_id__in=still_in_use)
        .update(raw_email=None)
    )
    FollowUpSched.objects.filter(
        denial_id__in=denial_ids, denial_id__raw_email__isnull=True
    ).update(email="")
    return cleared


class FollowUpEmailSender(AsyncEmailSenderMixin):
    def _find_due(self):
        """Base query: all unsent follow-ups that are due and not too old."""
        six_months_ago = datetime.date.today() - datetime.timedelta(days=183)
        return (
            FollowUpSched.objects.filter(follow_up_sent=False)
            .filter(follow_up_date__lte=datetime.date.today())
            .filter(initial__gte=six_months_ago)
            .select_related("follow_up_type")
            .order_by("follow_up_date")
        )

    def find_candidates(self) -> list[FollowUpSched]:
        return self.find_all_due()

    def find_all_due(self) -> list[FollowUpSched]:
        """Return every due follow-up, with no per-address dedup.

        send_all/asend_all need the complete set so that suppressed
        rows across multiple denials for the same email/type are all
        marked as sent.
        """
        return list(self._find_due())

    def _group_candidates_by_email(
        self, candidates: list[FollowUpSched]
    ) -> list[tuple[FollowUpSched, list[FollowUpSched]]]:
        """Group candidates by email, picking the best one to send per email.

        Returns a list of (best_candidate, other_candidates) tuples.
        The "best" candidate is the one with the longest follow_up_type.duration
        (e.g., 90-day > 30-day > 7-day), since it represents the most
        significant check-in milestone.
        """
        current = self.current_emails(candidates)
        groups: dict[str, list[FollowUpSched]] = defaultdict(list)
        for candidate in candidates:
            # By the case's address now, which is where the email would go.
            groups[current.get(candidate.denial_id_id, "")].append(candidate)

        result = []
        for group in groups.values():
            group.sort(
                key=lambda s: (
                    s.follow_up_type.duration
                    if s.follow_up_type and s.follow_up_type.duration
                    else datetime.timedelta(0)
                ),
                reverse=True,
            )
            best = group[0]
            others = group[1:]
            result.append((best, others))
        return result

    def _is_stale(self, follow_up_sched: FollowUpSched) -> bool:
        """Check if a follow-up is stale (a later type for same denial already sent)."""
        if follow_up_sched.follow_up_type and follow_up_sched.follow_up_type.duration:
            return FollowUpSched.objects.filter(
                denial_id=follow_up_sched.denial_id_id,
                follow_up_sent=True,
                follow_up_type__duration__gt=follow_up_sched.follow_up_type.duration,
            ).exists()
        return False

    def current_emails(self, follow_up_scheds: list[FollowUpSched]) -> dict[int, str]:
        """Each row's case's email as it is now; a case keeping none is left out."""
        denial_ids = {s.denial_id_id for s in follow_up_scheds}
        return {
            pk: (raw_email or "").strip()
            for pk, raw_email in Denial.objects.filter(pk__in=denial_ids).values_list(
                "pk", "raw_email"
            )
            if (raw_email or "").strip()
        }

    def _unchanged(
        self, follow_up_scheds: list[FollowUpSched]
    ) -> QuerySet[FollowUpSched]:
        """These rows while still unsent and due on the date they were read.

        Writing through this leaves alone a row sent, restarted or deleted
        since, so a stale copy can neither undo a restart nor re-create a
        cancelled row.
        """
        return FollowUpSched.objects.filter(
            reduce(
                operator.or_,
                (Q(pk=s.pk, follow_up_date=s.follow_up_date) for s in follow_up_scheds),
            ),
            follow_up_sent=False,
        )

    def _close_withdrawn(self, follow_up_scheds: list[FollowUpSched]) -> None:
        """Mark follow-ups handled without sending and drop their address copy."""
        if not follow_up_scheds:
            return
        self._unchanged(follow_up_scheds).update(
            follow_up_sent=True,
            follow_up_sent_date=timezone.now(),
            email="",
        )

    def _mark_as_sent_without_sending(
        self, follow_up_scheds: list[FollowUpSched]
    ) -> None:
        """Mark follow-up schedules as sent without actually sending email."""
        if not follow_up_scheds:
            return
        self._unchanged(follow_up_scheds).update(
            follow_up_sent=True,
            follow_up_sent_date=timezone.now(),
        )

    def _send_grouped(self, all_candidates: list[FollowUpSched]) -> bool:
        """Send one email for a group of candidates sharing the same address.

        Iterates candidates in priority order (longest duration first).
        Closes candidates whose case withdrew its email, skips stale ones,
        sends the first remaining one, and marks the rest as sent without
        emailing. Returns True if an email was sent.
        """
        to_suppress: list[FollowUpSched] = []
        withdrawn: list[FollowUpSched] = []
        email_sent = False
        current = self.current_emails(all_candidates)
        for candidate in all_candidates:
            if candidate.denial_id_id not in current:
                withdrawn.append(candidate)
                continue
            if email_sent:
                to_suppress.append(candidate)
                continue
            if self._is_stale(candidate):
                to_suppress.append(candidate)
                continue
            result = self.dosend(follow_up_sched=candidate, _skip_stale_check=True)
            if result:
                email_sent = True
            else:
                break
        if to_suppress:
            if email_sent:
                logger.info(
                    f"Suppressed {len(to_suppress)} follow-up(s) for "
                    f"{mask_email_for_logging(all_candidates[0].email)}"
                )
            self._mark_as_sent_without_sending(to_suppress)
        self._close_withdrawn(withdrawn)
        return email_sent

    def group_due_followups(
        self, candidates: Optional[list[FollowUpSched]] = None
    ) -> list[tuple[FollowUpSched, list[FollowUpSched]]]:
        """Group due follow-ups by email, sorted by priority (longest duration first).

        Public API for both send_all and the management command.
        """
        if candidates is None:
            candidates = self.find_all_due()
        return self._group_candidates_by_email(candidates)

    def preview_grouped_send(
        self, all_candidates: list[FollowUpSched]
    ) -> tuple[Optional[FollowUpSched], int]:
        """Preview which candidate would be sent for a group.

        Returns (candidate_to_send, suppressed_count).
        candidate_to_send is None if all candidates are stale or withdrawn.
        """
        current = self.current_emails(all_candidates)
        to_send = next(
            (
                c
                for c in all_candidates
                if c.denial_id_id in current and not self._is_stale(c)
            ),
            None,
        )
        suppressed = len(all_candidates) - (1 if to_send else 0)
        return to_send, suppressed

    def send_all(
        self,
        count: Optional[int] = None,
        candidates: Optional[list[FollowUpSched]] = None,
    ) -> int:
        if candidates is None:
            candidates = self.find_all_due()
        grouped = self._group_candidates_by_email(candidates)
        if count is not None:
            grouped = grouped[:count]
        sent = 0
        for best, others in grouped:
            if self._send_grouped([best] + others):
                sent += 1
        return sent

    def dosend(
        self,
        follow_up_sched: Optional[FollowUpSched] = None,
        email: Optional[str] = None,
        _skip_stale_check: bool = False,
    ) -> bool:
        if follow_up_sched is None and email is not None:
            follow_up_sched = FollowUpSched.objects.filter(email=email).filter(
                follow_up_sent=False
            )[0]
        elif follow_up_sched is None and email is None:
            raise Exception("One of email and follow_up_sched must be set.")
        assert follow_up_sched is not None

        # The case as it is now: its consent and address may have changed
        # since the row was read, and the row's copy may be out of date.
        denial = Denial.objects.filter(pk=follow_up_sched.denial_id_id).first()
        email = ((denial.raw_email if denial else None) or "").strip()
        if denial is None or not email:
            self._close_withdrawn([follow_up_sched])
            return False

        if not _skip_stale_check and self._is_stale(follow_up_sched):
            self._mark_as_sent_without_sending([follow_up_sched])
            return True

        selected_appeal = denial.chose_appeal()
        # Only letters the person could have seen: the email asks whether one
        # of them worked. A speculative row is written in the background as
        # soon as a denial is filed, so someone who stopped before the letters
        # has some; serving one clears the flag. With none, the email says
        # they didn't end up with a letter, which is true for them.
        generated_proposals = (
            denial.proposedappeal_set.filter(speculative=False)
            .exclude(appeal_text__isnull=True)
            .exclude(appeal_text="")
            .exists()
        )
        context = {
            "selected_appeal": selected_appeal,
            "generated_proposals": generated_proposals,
            # "first", "second" or "final" (where the appeal stands in the
            # internal appeals, as the denial letter reads), or None when
            # there's no letter to read it from: the emails then name none.
            "appeal_level": appeal_level(denial),
            "patients_union_url": settings.PATIENTS_UNION_URL,
            "followup_link": "https://www.fighthealthinsurance.com"
            + reverse(
                "followup",
                kwargs={
                    "uuid": denial.uuid,
                    "hashed_email": denial.hashed_email,
                    "follow_up_semi_sekret": denial.follow_up_semi_sekret,
                },
            ),
        }

        # Use type-specific template and subject when available,
        # fall back to generic for legacy records without a type.
        if (
            follow_up_sched.follow_up_type
            and follow_up_sched.follow_up_type.template_name
        ):
            template_name = follow_up_sched.follow_up_type.template_name
            subject = follow_up_sched.follow_up_type.subject
        else:
            template_name = "followup"
            subject = "Following up from Fight Health Insurance"

        # Claimed before sending, so two senders, or one holding a copy of a
        # row restarted or cancelled since, cannot both send it.
        claimed_at = timezone.now()
        if not self._unchanged([follow_up_sched]).update(
            follow_up_sent=True, follow_up_sent_date=claimed_at
        ):
            return False
        try:
            send_fallback_email(
                template_name=template_name,
                subject=subject,
                context=context,
                to_email=email,
            )
        except Exception as e:
            # Not sent, so the claim goes back unless the row changed since.
            FollowUpSched.objects.filter(
                pk=follow_up_sched.pk, follow_up_sent_date=claimed_at
            ).update(follow_up_sent=False, follow_up_sent_date=None)
            logger.warning(
                f"Failed to send follow-up email to {mask_email_for_logging(email)}: {e}"
            )
            return False
        follow_up_sched.follow_up_sent = True
        follow_up_sched.follow_up_sent_date = claimed_at
        return True

    async def asend_all(
        self,
        count: Optional[int] = None,
        candidates: Optional[list[FollowUpSched]] = None,
    ) -> int:
        """Async send_all with per-email grouping and rate limiting.

        Groups candidates by email address so each recipient gets at most
        one follow-up email per batch. Iterates candidates in priority order,
        skips stale ones, sends the first valid one, and marks the rest as sent.
        """
        if candidates is None:
            candidates = await database_sync_to_async(self.find_all_due)()
        grouped = await database_sync_to_async(self._group_candidates_by_email)(
            candidates
        )
        if count is not None:
            grouped = grouped[:count]
        sent = 0
        for best, others in grouped:
            result = await database_sync_to_async(self._send_grouped)([best] + others)
            if result:
                sent += 1
                await asyncio.sleep(random.uniform(1.0, 3.0))
        return sent

    async def _asend_one(self, candidate: Any) -> bool:
        return await self.adosend(follow_up_sched=candidate)
