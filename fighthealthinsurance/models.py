import datetime
import hashlib
import json
import os
import re
import sys
import tempfile
import typing
import uuid

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models, transaction
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver
from django.db.models import Q
from django.db.models.functions import Now
from django.utils import timezone

from django_encrypted_filefield.crypt import Cryptographer
from django_encrypted_filefield.fields import EncryptedFileField
from django_prometheus.models import ExportModelOperationsMixin
from loguru import logger
from regex_field.fields import RegexField

from fhi_users.models import *
from fighthealthinsurance.constants import (
    FHI_COMPANY_NAME,
    FHI_PHONE_NUMBER,
    FHI_FAX_NUMBER,
)
from fighthealthinsurance.exceptions import (
    MissingDocumentError,
    DocumentRegenerationError,
    MissingRequiredDataError,
)
from fighthealthinsurance.log_tags import error_text, file_tag, removal_tag
from fighthealthinsurance.ml.appeal_prompt_versions import (
    MODE_CHOICES as LETTER_PROMPT_MODE_CHOICES,
)
from fighthealthinsurance.type_utils import User
from fighthealthinsurance.ucr_constants import UCRAreaKind, UCRSource
from fighthealthinsurance.utils import sekret_gen


class GenericQuestionGeneration(ExportModelOperationsMixin("GenericQuestionGeneration"), models.Model):  # type: ignore
    """
    Stores cached question generations for specific procedure and diagnosis combinations
    that don't contain patient-specific information.
    """

    id = models.AutoField(primary_key=True)
    procedure = models.CharField(max_length=300)
    diagnosis = models.CharField(max_length=300)
    # Store the questions as a JSONField
    generated_questions = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=["procedure", "diagnosis"]),
        ]

    def __str__(self):
        return f"Generic Questions: {self.procedure} / {self.diagnosis}"


class GenericContextGeneration(ExportModelOperationsMixin("GenericContextGeneration"), models.Model):  # type: ignore
    """
    Stores cached citation/context generations for specific procedure and diagnosis combinations
    that don't contain patient-specific information.
    """

    id = models.AutoField(primary_key=True)
    procedure = models.CharField(max_length=300)
    diagnosis = models.CharField(max_length=300)
    # Store the citations as a JSONField
    generated_context = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        # The unique constraint's backing index also serves the
        # (procedure, diagnosis) lookups, so no separate plain index.
        constraints = [
            models.UniqueConstraint(
                fields=["procedure", "diagnosis"],
                name="generic_ctx_proc_diag_uniq",
            ),
        ]

    def __str__(self):
        return f"Generic Context: {self.procedure} / {self.diagnosis}"


class CMSCoverageCache(ExportModelOperationsMixin("CMSCoverageCache"), models.Model):  # type: ignore
    """Caches CMS Medicare Coverage Database lookups for a procedure/diagnosis.

    Two cached citation lists are stored: a "generic" list (no Medicare-binding
    framing, used for commercial plans) and a "medicare" list (used when the
    denial's plan_source is Medicare or Medicare Advantage). Caching is keyed
    by procedure+diagnosis; each variant has its own freshness timestamp so
    refreshing one doesn't make the other look fresh.
    """

    id = models.AutoField(primary_key=True)
    procedure = models.CharField(max_length=300)
    diagnosis = models.CharField(max_length=300)
    generic_citations = models.JSONField(default=list)
    medicare_citations = models.JSONField(default=list)
    # Per-variant freshness timestamps. Tracked separately because the two
    # variants are refreshed independently — a write to one shouldn't make
    # the other look fresh.
    generic_updated_at = models.DateTimeField(null=True, blank=True)
    medicare_updated_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["procedure", "diagnosis"],
                name="cms_cov_proc_diag_uniq",
            ),
        ]
        indexes = [
            models.Index(fields=["procedure", "diagnosis"]),
        ]

    def __str__(self):
        return f"CMS Coverage: {self.procedure} / {self.diagnosis}"


class IMRDecision(ExportModelOperationsMixin("IMRDecision"), models.Model):  # type: ignore
    """
    Public independent medical review / external appeal decisions used as a
    "similar prior decisions" retrieval corpus when generating appeals.

    Sources include the California DMHC IMR dataset (CHHS open data) and the
    New York DFS External Appeals database. These are jurisdiction- and
    fact-specific and are surfaced to the model as illustrative prior decisions,
    not legal precedent.
    """

    SOURCE_CA_DMHC = "ca_dmhc"
    SOURCE_NY_DFS = "ny_dfs"
    SOURCE_CHOICES = [
        (SOURCE_CA_DMHC, "California DMHC"),
        (SOURCE_NY_DFS, "New York DFS"),
    ]

    DETERMINATION_OVERTURNED = "overturned"
    DETERMINATION_UPHELD = "upheld"
    DETERMINATION_OVERTURNED_IN_PART = "overturned_in_part"
    DETERMINATION_OTHER = "other"
    DETERMINATION_CHOICES = [
        (DETERMINATION_OVERTURNED, "Overturned"),
        (DETERMINATION_UPHELD, "Upheld"),
        (DETERMINATION_OVERTURNED_IN_PART, "Overturned in part"),
        (DETERMINATION_OTHER, "Other"),
    ]

    id = models.AutoField(primary_key=True)
    source = models.CharField(max_length=20, choices=SOURCE_CHOICES)
    # Original case identifier from the source (combined with source for uniqueness)
    case_id = models.CharField(max_length=100)
    state = models.CharField(max_length=2)
    decision_year = models.IntegerField(null=True, blank=True)
    decision_date = models.DateField(null=True, blank=True)
    # Normalized lowercase searchable fields
    diagnosis = models.CharField(max_length=500, default="", blank=True)
    diagnosis_category = models.CharField(max_length=300, default="", blank=True)
    treatment = models.CharField(max_length=500, default="", blank=True)
    treatment_category = models.CharField(max_length=300, default="", blank=True)
    treatment_subcategory = models.CharField(max_length=300, default="", blank=True)
    determination = models.CharField(
        max_length=30, choices=DETERMINATION_CHOICES, default=DETERMINATION_OTHER
    )
    decision_type = models.CharField(max_length=100, default="", blank=True)
    insurance_type = models.CharField(max_length=200, default="", blank=True)
    age_range = models.CharField(max_length=50, default="", blank=True)
    gender = models.CharField(max_length=30, default="", blank=True)
    findings = models.TextField(default="", blank=True)
    summary = models.TextField(default="", blank=True)
    source_url = models.URLField(max_length=500, default="", blank=True)
    raw_data = models.JSONField(null=True, blank=True)
    # Lowercased concatenation of treatment + diagnosis fields. Lets the
    # retriever filter on a single column instead of OR-ing icontains across
    # five, and is the column the Postgres trigram GIN index targets.
    search_text = models.TextField(default="", blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(
                fields=["diagnosis", "treatment"], name="imrdec_diag_treat_idx"
            ),
            models.Index(
                fields=["treatment_category", "determination"],
                name="imrdec_tcat_det_idx",
            ),
            models.Index(
                fields=["state", "determination"], name="imrdec_state_det_idx"
            ),
            models.Index(
                fields=["source", "determination"], name="imrdec_source_det_idx"
            ),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["source", "case_id"],
                name="imrdecision_unique_source_case",
            ),
        ]

    def compute_search_text(self) -> str:
        parts = [
            self.treatment,
            self.treatment_category,
            self.treatment_subcategory,
            self.diagnosis,
            self.diagnosis_category,
        ]
        return " ".join(p.lower() for p in parts if p).strip()

    def save(self, *args, **kwargs):
        self.search_text = self.compute_search_text()
        super().save(*args, **kwargs)

    def __str__(self):
        return f"IMR {self.source}/{self.case_id}: {self.determination} {self.treatment} for {self.diagnosis}"


# Money related :p
class InterestedProfessional(ExportModelOperationsMixin("InterestedProfessional"), models.Model):  # type: ignore
    """
    Stores information about professionals interested in using the service.
    Used for tracking professional signups and their payment status.
    """

    id = models.AutoField(primary_key=True)
    name = models.CharField(max_length=300, default="", blank=True)
    business_name = models.CharField(max_length=300, default="", blank=True)
    phone_number = models.CharField(max_length=300, default="", blank=True)
    address = models.CharField(max_length=1000, default="", blank=True)
    email = models.EmailField()
    comments = models.TextField(default="", blank=True)
    most_common_denial = models.CharField(max_length=300, default="", blank=True)
    job_title_or_provider_type = models.CharField(
        max_length=300, default="", blank=True
    )
    paid = models.BooleanField(default=False)
    clicked_for_paid = models.BooleanField(default=True)
    # Note: Was initially auto_now so data is kind of junk-ish prior to Feb 3rd
    signup_date = models.DateField(auto_now_add=True)
    mod_date = models.DateField(auto_now=True)
    thankyou_email_sent = models.BooleanField(default=False)

    # Pro-connector (Cofactor AI sourcing agreement) workflow.
    # After refocusing FHI on its consumer mission, staff review and send a
    # one-at-a-time introduction email to interested professionals who may be a
    # fit for Cofactor AI's AI-powered support for appeals / prior auth / backend
    # workflows. These fields track that per-record processing state so each
    # professional is only ever considered once.
    proconnector_attempted = models.BooleanField(default=False)
    proconnector_sent_at = models.DateTimeField(null=True, blank=True)
    proconnector_skipped = models.BooleanField(default=False)
    proconnector_skip_reason = models.TextField(null=True, blank=True)
    proconnector_email_body = models.TextField(null=True, blank=True)

    # Bulk staff email (see SendInterestedProfessionalMailView). Unlike a
    # mailing list subscriber -- whose row exists only to receive mail and is
    # deleted on unsubscribe -- this row is a business record with pro-connector
    # state on it, so opting out is a flag rather than a delete.
    unsubscribe_token = models.CharField(
        max_length=256, default=sekret_gen, unique=False
    )
    unsubscribed = models.BooleanField(default=False)
    unsubscribed_at = models.DateTimeField(null=True, blank=True)

    # Staff review of a new signup (see pro_signup_actions.py). The thank-you
    # email waits for staff to act from the team notification; "block address"
    # sets these so nothing more goes to the address and later submissions
    # from it are logged and dropped.
    blocked = models.BooleanField(default=False, db_default=False)
    blocked_at = models.DateTimeField(null=True, blank=True)
    # The team notification's subject, so staff-action replies thread under it.
    notification_subject = models.CharField(
        max_length=300, default="", blank=True, db_default=""
    )

    def __str__(self):
        return self.email

    def get_unsubscribe_url(self) -> str:
        """Generate the unsubscribe URL for this professional."""
        return build_unsubscribe_url(self.unsubscribe_token)


class ProfessionalInquiry(models.Model):
    """One send of the professional interest form, kept as a log.

    The lead is the InterestedProfessional row; this records every
    submission, so staff can see repeats, the cap and spam (pro_signups.py).
    """

    class Outcome(models.TextChoices):
        NEW = "new", "New"
        REPEAT = "repeat", "Repeat"
        CAPPED = "capped", "Capped"
        SPAM = "spam", "Spam"
        CLEARED = "cleared", "Not spam (cleared by staff)"
        BLOCKED = "blocked", "Blocked address"

    interested_professional = models.ForeignKey(
        InterestedProfessional,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="inquiries",
    )
    name = models.CharField(max_length=300, default="", blank=True, db_default="")
    # Not an EmailField: a bot's submission is logged as sent.
    email = models.CharField(max_length=300, default="", blank=True, db_default="")
    phone_number = models.CharField(
        max_length=300, default="", blank=True, db_default=""
    )
    phone_digits = models.CharField(
        max_length=32, default="", blank=True, db_default="", db_index=True
    )
    business_name = models.CharField(
        max_length=300, default="", blank=True, db_default=""
    )
    message = models.TextField(default="", blank=True, db_default="")
    source = models.CharField(max_length=100, default="", blank=True, db_default="")
    created_at = models.DateTimeField(auto_now_add=True, db_default=Now())
    outcome = models.CharField(
        max_length=16,
        choices=Outcome.choices,
        default=Outcome.NEW,
        db_default=Outcome.NEW,
    )
    spam_reason = models.CharField(
        max_length=300, default="", blank=True, db_default=""
    )
    # This row made the lead: a first submission, or staff clearing spam.
    created_lead = models.BooleanField(default=False, db_default=False)

    class Meta:
        verbose_name_plural = "professional inquiries"

    def __str__(self):
        return f"{self.email} ({self.outcome})"


def build_unsubscribe_url(token: str) -> str:
    """Absolute unsubscribe URL for an unsubscribe token.

    Shared by every mailable model so the link is built one way. The host is
    hard-coded rather than derived from the request because these URLs are
    generated in background senders (Ray actors, scheduled email jobs) where
    there is no request to derive a site from.
    """
    from django.urls import reverse

    return "https://www.fighthealthinsurance.com" + reverse(
        "unsubscribe", kwargs={"token": token}
    )


# Everyone else:
class MailingListSubscriber(models.Model):
    """
    Stores mailing list subscribers for newsletters and updates.
    Includes unsubscribe token for privacy-compliant unsubscription.
    """

    id = models.AutoField(primary_key=True)
    email = models.EmailField()
    name = models.CharField(max_length=300, default="", blank=True)
    comments = models.TextField(default="", blank=True)
    signup_date = models.DateField(auto_now_add=True)
    phone = models.CharField(max_length=300, default="", blank=True)
    unsubscribe_token = models.CharField(
        max_length=256, default=sekret_gen, unique=False
    )
    referral_source = models.CharField(
        max_length=300, default="", blank=True, null=True
    )
    referral_source_details = models.TextField(default="", blank=True, null=True)

    # Subscriber cleanup flow (see subscriber_hygiene.py). Our signup forms are
    # open, so the list collects bot submissions and junk rows. Staff review
    # flagged rows and either delete them or mark them kept; a non-null
    # reviewed_at means "a human looked and this row stays", which takes it out
    # of the cleanup queue for good.
    cleanup_reviewed_at = models.DateTimeField(null=True, blank=True)
    cleanup_reviewed_by = models.CharField(max_length=150, default="", blank=True)

    def __str__(self):
        return self.email

    def get_unsubscribe_url(self) -> str:
        """Generate the unsubscribe URL for this subscriber."""
        return build_unsubscribe_url(self.unsubscribe_token)


class DemoRequests(models.Model):
    """
    Stores demo requests from potential enterprise customers.
    Tracks contact information and request source for sales follow-up.
    """

    id = models.AutoField(primary_key=True)
    email = models.EmailField()
    name = models.CharField(max_length=300, default="", blank=True)
    company = models.CharField(max_length=300, default="", blank=True)
    role = models.CharField(max_length=300, default="", blank=True)
    source = models.CharField(max_length=300, default="", blank=True)
    signup_date = models.DateField(auto_now_add=True)
    phone = models.CharField(max_length=300, default="", blank=True)
    # Request provenance for these (business/sales) leads. The full IP is
    # stored here -- not ASN-only -- so sales can vet inbound demo requests.
    # Free-form text rather than GenericIPAddressField: the value can be the
    # client-controlled X-Forwarded-For header (see audit.get_client_ip) and is
    # never validated, so a malformed/spoofed value must persist instead of
    # raising on write. Bounded to max_length at the write boundary.
    ip_address = models.CharField(max_length=64, null=True, blank=True)
    asn = models.CharField(max_length=50, blank=True, default="")
    asn_name = models.CharField(max_length=200, blank=True, default="")

    def __str__(self):
        return self.email


class AppealOutcome(models.TextChoices):
    """What happened to an appeal once it reached the insurer.

    One vocabulary for every place an outcome is reported: the patient's
    follow-up form (``FollowUp`` and ``Denial``) and a professional's record
    of an appeal (``Appeal``). Outcomes are reported more than once -- a
    follow-up email at 30 days and again at 90 -- so ``supersedes`` decides
    whether a later report replaces the one already stored.
    """

    WON = "won", "Won"
    # Counted as a win, as denial_watch counts an appeal won in part.
    PARTIAL = "partial", "Won in part"
    LOST = "lost", "Lost"
    PENDING = "pending", "No answer yet"
    NOT_SENT = "not_sent", "Appeal not sent"
    UNDISCLOSED = "undisclosed", "Did not wish to disclose"
    OTHER = "other", "Other"

    @classmethod
    def decided(cls) -> "tuple[AppealOutcome, ...]":
        """The outcomes in which the insurer gave its answer."""
        return (cls.WON, cls.PARTIAL, cls.LOST)

    @classmethod
    def from_followup_answer(
        cls, answer: typing.Optional[str]
    ) -> "typing.Optional[AppealOutcome]":
        """The outcome for an answer to the follow-up form's ``appeal_result``
        question (``FollowUpForm.Appeal_Result_Choices``), or None for no
        answer. An answer the form no longer offers is kept as OTHER, so a
        reply is never read as no reply."""
        if not answer or not answer.strip():
            return None
        return _FOLLOWUP_ANSWER_OUTCOMES.get(answer.strip(), cls.OTHER)

    @classmethod
    def followup_answer_for(cls, outcome: typing.Optional[str]) -> str:
        """The follow-up form's answer for an outcome named in a link
        (``?result=won``), or "" when it names none the form offers."""
        for answer, value in _FOLLOWUP_ANSWER_OUTCOMES.items():
            if value == outcome:
                return answer
        return ""

    @classmethod
    def success_for(cls, outcome: typing.Optional[str]) -> typing.Optional[bool]:
        """``Appeal.success`` for an outcome: True for a win in whole or in
        part, False for a loss, None while the insurer has not decided."""
        if outcome in (cls.WON, cls.PARTIAL):
            return True
        if outcome == cls.LOST:
            return False
        return None

    @classmethod
    def supersedes(
        cls, new: typing.Optional[str], current: typing.Optional[str]
    ) -> bool:
        """Whether a newly reported outcome should replace the stored one.

        A report never replaces a more definite one: "no answer yet" at 90
        days must not erase a win reported at 30, and an empty answer erases
        nothing. Between equally definite reports the later one wins, so a
        loss reported after a win (say, the insurer reversed itself, or the
        first answer was a mistake) replaces it.
        """
        if not new:
            return False
        return _OUTCOME_RANK.get(new, 0) >= _OUTCOME_RANK.get(current or "", 0)


# Answers the follow-up form offers (FollowUpForm.Appeal_Result_Choices). The
# 0289 migration holds a frozen copy for its backfill.
_FOLLOWUP_ANSWER_OUTCOMES: dict[str, AppealOutcome] = {
    "Yes": AppealOutcome.WON,
    "Partial": AppealOutcome.PARTIAL,
    "No": AppealOutcome.LOST,
    "Do not know yet": AppealOutcome.PENDING,
    "No Appeal Sent": AppealOutcome.NOT_SENT,
    "Do not wish to disclose": AppealOutcome.UNDISCLOSED,
    "Other": AppealOutcome.OTHER,
}

# How definite each outcome is, for AppealOutcome.supersedes: the insurer's
# answer, then "not sent" (a fact, though the person may still send it), then
# replies that say nothing about the result. No outcome is 0.
_OUTCOME_RANK: dict[str, int] = {
    AppealOutcome.WON: 3,
    AppealOutcome.PARTIAL: 3,
    AppealOutcome.LOST: 3,
    AppealOutcome.NOT_SENT: 2,
    AppealOutcome.PENDING: 1,
    AppealOutcome.UNDISCLOSED: 1,
    AppealOutcome.OTHER: 1,
}


class LetterSent(models.TextChoices):
    """Which letter a reported outcome is the insurer's answer to. Without it
    a win is credited to the letter we recorded as picked, which the person
    may never have sent."""

    AS_WRITTEN = "as_written", "The letter from this site, as written"
    EDITED = "edited", "The letter from this site, with my changes"
    DIFFERENT = "different", "A different letter"
    NONE = "none", "I haven't sent one"

    @classmethod
    def not_ours(cls) -> "tuple[LetterSent, ...]":
        """Answers that say the outcome is not about our letter."""
        return (cls.DIFFERENT, cls.NONE)


class OutcomeFieldsMixin:
    """Keeps a stale copy of a row from writing old outcome fields back.

    Outcomes are written while other code may hold a copy of the same row
    loaded earlier: assembling an appeal builds its PDF before saving, and a
    follow-up reply can land meanwhile. A ``save()`` without
    ``update_fields`` on an existing row would write that copy's old outcome
    over the new one. So such a save leaves out each of ``outcome_fields``
    this instance has not changed since it was loaded or last saved; one it
    did change (a staff correction in the admin, say) is still written.
    """

    outcome_fields: typing.ClassVar[tuple[str, ...]] = ()

    @classmethod
    def from_db(cls, db: typing.Any, field_names: typing.Any, values: typing.Any):
        instance = super().from_db(db, field_names, values)  # type: ignore[misc]
        instance.note_outcome_fields_stored()
        return instance

    def save(self, *args: typing.Any, **kwargs: typing.Any) -> None:
        update_fields = self.full_save_update_fields(kwargs)
        if update_fields is not None:
            kwargs["update_fields"] = update_fields
        super().save(*args, **kwargs)  # type: ignore[misc]
        self.note_outcome_fields_stored(kwargs.get("update_fields"))

    def refresh_from_db(
        self,
        using: typing.Any = None,
        fields: typing.Any = None,
        from_queryset: typing.Any = None,
    ) -> None:
        super().refresh_from_db(  # type: ignore[misc]
            using=using, fields=fields, from_queryset=from_queryset
        )
        self.note_outcome_fields_stored(fields)

    def note_outcome_fields_stored(
        self, names: typing.Optional[typing.Iterable[str]] = None
    ) -> None:
        """Record the current values of the outcome fields in ``names`` (all
        of them when None) as what the row holds. Deferred fields are not
        loaded and are left out, as Django leaves them out of a save."""
        stored = self.__dict__.setdefault("_outcome_fields_stored", {})
        written = None if names is None else set(names)
        for name in self.outcome_fields:
            if (written is None or name in written) and name in self.__dict__:
                stored[name] = self.__dict__[name]

    def full_save_update_fields(
        self, kwargs: dict[str, typing.Any]
    ) -> typing.Optional[list[str]]:
        """The update_fields a save without them should use, or None to save
        as Django would: every loaded field but the unchanged outcome
        fields."""
        if (
            kwargs.get("update_fields") is not None
            or kwargs.get("force_insert")
            or self._state.adding  # type: ignore[attr-defined]
            or self.pk is None  # type: ignore[attr-defined]
        ):
            return None
        stored = getattr(self, "_outcome_fields_stored", {})
        unchanged = {
            name for name, value in stored.items() if getattr(self, name) == value
        }
        deferred = self.get_deferred_fields()  # type: ignore[attr-defined]
        return [
            f.name
            for f in self._meta.concrete_fields  # type: ignore[attr-defined]
            if not f.primary_key
            and f.attname not in deferred
            and f.name not in unchanged
        ]


class FollowUpType(models.Model):
    """
    Defines types of follow-up emails with their templates and timing.
    Used to schedule automated follow-up communications with users.
    """

    id = models.AutoField(primary_key=True)
    name = models.CharField(max_length=300, default="")
    template_name = models.CharField(max_length=100, default="followup", blank=True)
    subject = models.CharField(max_length=300, primary_key=False)
    text = models.TextField(max_length=30000, primary_key=False)
    duration = models.DurationField()

    def __str__(self):
        return self.name


class FollowUp(models.Model):
    """
    Stores user responses to follow-up emails about their appeals.
    Captures appeal outcomes, user feedback, and testimonials.
    """

    followup_result_id = models.AutoField(primary_key=True)
    hashed_email = models.CharField(max_length=200, null=True)
    denial_id = models.ForeignKey("Denial", on_delete=models.CASCADE)
    more_follow_up_requested = models.BooleanField(default=False)
    follow_up_medicare_someone_to_help = models.BooleanField(default=False)
    user_comments = models.TextField(null=True)
    quote = models.TextField(null=True)
    use_quote = models.BooleanField(default=False)
    email = models.CharField(max_length=300, null=True)
    name_for_quote = models.TextField(null=True)
    appeal_result = models.CharField(max_length=200, null=True)
    # appeal_result read as an AppealOutcome; null when the question was not
    # answered. appeal_result keeps the answer as the form gave it.
    appeal_outcome = models.CharField(
        max_length=16, choices=AppealOutcome.choices, null=True, blank=True
    )
    # Which letter they sent; null when they did not say.
    letter_sent = models.CharField(
        max_length=16, choices=LetterSent.choices, null=True, blank=True
    )
    response_date = models.DateField(auto_now=False, auto_now_add=True)


class FollowUpSched(models.Model):
    """
    Schedules follow-up emails to be sent to users after their denial submission.
    Tracks sending status and handles cascade deletion when denials are removed.
    """

    follow_up_id = models.AutoField(primary_key=True)
    email = models.CharField(max_length=300, primary_key=False)
    follow_up_type = models.ForeignKey(
        FollowUpType, null=True, on_delete=models.SET_NULL
    )
    initial = models.DateField(auto_now=False, auto_now_add=True)
    follow_up_date = models.DateField(auto_now=False, auto_now_add=False)
    follow_up_sent = models.BooleanField(default=False)
    follow_up_sent_date = models.DateTimeField(null=True)
    attempting_to_send_as_of = models.DateField(
        auto_now=False, auto_now_add=False, null=True
    )
    # If the denial is deleted it's either SPAM or a PII removal request
    # in either case lets delete the scheduled follow ups.
    denial_id = models.ForeignKey("Denial", on_delete=models.CASCADE)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["denial_id", "follow_up_type"],
                name="unique_denial_followup_type",
                condition=models.Q(follow_up_type__isnull=False),
            ),
        ]

    def __str__(self):
        return f"{self.email} on {self.follow_up_date}"


class ScheduledEmail(models.Model):
    """A templated email queued to be sent later, gated on a sending window.

    Generic queue drained by ``EmailPollingActor`` (via ``ScheduledEmailSender``).
    Used for "send during likely business hours": rather than sending the moment
    a staff member clicks, the email is enqueued with the recipient's likely
    timezone and an earliest-send time, and the actor delivers it once the
    business-hours window for that timezone is open. See ``business_hours.py``.

    Also keeps the emails that failed to send, for staff to send again from the
    admin. The actor leaves those alone (``scheduled_emails.unsent_emails``).
    """

    id = models.AutoField(primary_key=True)
    to_email = models.EmailField()
    subject = models.CharField(max_length=998, default="")
    # Name of the template under ``templates/emails/`` (".txt"/".html" variants),
    # rendered with ``context`` -- mirrors ``send_fallback_email``.
    template_name = models.CharField(max_length=100)
    context = models.JSONField(default=dict, blank=True)
    # Additional CC recipients (list of addresses).
    cc = models.JSONField(default=list, blank=True)
    # Earliest time this email is eligible to send. Initialized to the next
    # business-hours window opening for ``send_timezone``; the actor additionally
    # re-checks the live window before sending so it never fires after it closes.
    send_after = models.DateTimeField(default=timezone.now)
    # IANA timezone whose business-hours window gates sending. Defaults to the
    # conservative cross-US Pacific overlap when the recipient zone is unknown.
    send_timezone = models.CharField(max_length=64, default="America/Los_Angeles")
    # True when ``send_timezone`` was confidently derived (e.g. a phone area
    # code) so the normal local window applies rather than the Pacific overlap.
    timezone_is_specific = models.BooleanField(default=False)
    # Free-form category for observability (e.g. "proconnector_intro").
    purpose = models.CharField(max_length=64, default="", blank=True)
    # What a failed email was about, for whatever may send it again: the Stripe
    # checkout session's id for the emails the Stripe webhook sends.
    reference = models.CharField(
        max_length=255, default="", db_default="", blank=True, db_index=True
    )
    # False for an email whose first send had no staff copy either.
    staff_copy = models.BooleanField(default=True, db_default=True)
    sent = models.BooleanField(default=False)
    sent_at = models.DateTimeField(null=True, blank=True)
    attempts = models.IntegerField(default=0)
    last_error = models.TextField(null=True, blank=True)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        # The actor polls for unsent, now-due rows oldest-first.
        indexes = [
            models.Index(
                fields=["sent", "send_after"], name="sched_email_sent_after_idx"
            ),
        ]

    def __str__(self):
        state = "sent" if self.sent else "pending"
        return f"ScheduledEmail({self.purpose or 'email'}) to {self.to_email} [{state}]"


class PlanType(models.Model):
    """
    Categorizes insurance plan types (e.g., HMO, PPO, Medicare).
    Uses regex patterns to automatically classify plans from denial text.
    """

    id = models.AutoField(primary_key=True)
    name = models.CharField(max_length=300, primary_key=False)
    alt_name = models.CharField(max_length=300, blank=True)
    regex = RegexField(
        max_length=400, re_flags=re.IGNORECASE | re.UNICODE | re.M, blank=True
    )
    negative_regex = RegexField(
        max_length=400, re_flags=re.IGNORECASE | re.UNICODE | re.M, blank=True
    )

    def __str__(self):
        return self.name


class Regulator(models.Model):
    """
    Stores information about insurance regulators (e.g., state insurance departments).
    Used to provide users with contact information for filing complaints.
    """

    id = models.AutoField(primary_key=True)
    name = models.CharField(max_length=300, primary_key=False)
    website = models.CharField(max_length=300, primary_key=False)
    alt_name = models.CharField(max_length=300, primary_key=False)
    phone = models.CharField(
        max_length=40,
        blank=True,
        default="",
        help_text="Consumer assistance / complaint line for this regulator (e.g., 1-866-444-3272 for DOL EBSA)",
    )
    regex = RegexField(max_length=400, re_flags=re.IGNORECASE | re.UNICODE | re.M)
    negative_regex = RegexField(
        max_length=400, re_flags=re.IGNORECASE | re.UNICODE | re.M
    )

    def __str__(self):
        return self.name


#: The answers to "Do you have any other health insurance?" (Denial.other_insurance).
OTHER_INSURANCE_YES = "yes"
OTHER_INSURANCE_NO = "no"
OTHER_INSURANCE_UNSURE = "unsure"


class PlanSource(models.Model):
    """
    Identifies the source/origin of insurance plans (e.g., employer, marketplace, Medicaid).
    Uses regex patterns to classify plan sources from denial text.
    """

    id = models.AutoField(primary_key=True)
    name = models.CharField(max_length=300, primary_key=False)
    regex = RegexField(max_length=400, re_flags=re.IGNORECASE | re.UNICODE | re.M)
    negative_regex = RegexField(
        max_length=400, re_flags=re.IGNORECASE | re.UNICODE | re.M
    )

    def __str__(self):
        return self.name


class InsuranceCompany(models.Model):
    """
    Represents an insurance company/carrier (e.g., Anthem, Blue Cross, Aetna).
    Uses regex patterns to automatically identify companies from denial text.

    Stores known appeal-routing information (mailing address, fax, phone,
    portal URL) so that once a denial is matched to a company we can
    populate likely places to file the appeal.
    """

    id = models.AutoField(primary_key=True)
    name = models.CharField(
        max_length=300,
        unique=True,
        help_text="Official name of the insurance company (e.g., Anthem, Blue Cross Blue Shield)",
    )
    alt_names = models.TextField(
        blank=True,
        help_text="Alternative names or abbreviations, one per line (e.g., BCBS for Blue Cross Blue Shield)",
    )
    regex = RegexField(
        max_length=800,
        re_flags=re.IGNORECASE | re.UNICODE | re.M,
        blank=True,
        help_text="Regular expression pattern to match this company in denial text",
    )
    negative_regex = RegexField(
        max_length=800,
        re_flags=re.IGNORECASE | re.UNICODE | re.M,
        blank=True,
        help_text="Pattern to exclude false matches",
    )
    website = models.URLField(blank=True, help_text="Company's official website")
    member_services_url = models.URLField(
        blank=True,
        help_text="Member services / contact-us page where appeal info is published",
    )
    appeals_info_url = models.URLField(
        blank=True,
        help_text="Specific URL on the carrier's site that documents the appeals process (source for the values below)",
    )
    notes = models.TextField(
        blank=True, help_text="Additional notes about this insurance company"
    )
    # Default appeal routing (most common / generic). State or plan-specific
    # overrides live on InsurancePlan.
    appeal_address = models.TextField(
        blank=True,
        help_text="Default mailing address for written appeals (multi-line, free-form)",
    )
    appeal_fax_number = models.CharField(
        max_length=40,
        blank=True,
        help_text="Default fax number for appeals (e.g., 877-815-4827)",
    )
    appeal_phone_number = models.CharField(
        max_length=40,
        blank=True,
        help_text="Default member services / appeals phone number",
    )
    appeal_email = models.EmailField(
        blank=True, help_text="Email address for submitting appeals, if accepted"
    )
    appeals_portal_url = models.URLField(
        blank=True,
        help_text="Online portal URL for submitting appeals electronically",
    )
    parent_company = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="subsidiaries",
        help_text="Parent / umbrella company (e.g., Elevance Health for Anthem brands)",
    )
    # Roughly how many people the company covers, from a public source. Used to
    # normalize the staff insurer scoreboard (insurer_scoreboard.py), which
    # rolls subsidiaries up: a parent's number covers its subsidiaries.
    # Set these in the insurance_companies fixture: loaddata rewrites the row
    # on every deploy, so a number typed in the admin only lasts until then.
    approx_members = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text=(
            "Approximate number of people covered (medical members), including "
            "subsidiaries', from a public source"
        ),
    )
    approx_members_year = models.PositiveSmallIntegerField(
        null=True, blank=True, help_text="The year approx_members is from"
    )
    approx_members_source = models.URLField(
        max_length=500,
        blank=True,
        default="",
        # Workers of the version before this field add companies too.
        db_default="",
        help_text="Where approx_members was published",
    )
    # Company type flags to help with suggestions
    is_tpa = models.BooleanField(
        default=False,
        help_text="True if company is primarily a third-party administrator (TPA) for self-funded plans",
    )
    is_marketplace_focused = models.BooleanField(
        default=False,
        help_text="True if company primarily offers ACA marketplace/individual plans (95%+ of business)",
    )
    is_major_commercial_payer = models.BooleanField(
        default=False,
        help_text=(
            "True if this is a major national commercial carrier whose "
            "public medical policies should be prioritized as comparative "
            "industry evidence in appeals (Aetna, UnitedHealthcare, Cigna, "
            "Anthem, Humana, Kaiser, etc.). Used to order the comparative-"
            "payer section so it surfaces nationally recognized carriers "
            "ahead of regional BCBS affiliates."
        ),
    )
    # Public medical/coverage policy information.
    # Many commercial payers publish medical policies (e.g. Aetna's Clinical Policy
    # Bulletins, Cigna's Coverage Policies, Anthem's Medical Policies, Blue Shield's
    # Clinical UM Guidelines). These can be cited as comparative evidence in appeals,
    # but do not bind a specific member's plan.
    medical_policy_url = models.URLField(
        blank=True,
        help_text="URL to the company's public medical/coverage/clinical-policy index",
    )
    medical_policy_name = models.CharField(
        max_length=200,
        blank=True,
        help_text="Name the company uses for its medical-policy documents (e.g., 'Clinical Policy Bulletins', 'Coverage Policy', 'Medical Policy', 'Clinical UM Guideline')",
    )
    medical_policy_url_is_static_index = models.BooleanField(
        default=False,
        help_text=(
            "True if medical_policy_url points to a static, directly-browsable "
            "index (an HTML page or PDF that lists policies and links to "
            "individual policy documents without requiring search or state "
            "selection). False (the default) means the URL is a search "
            "portal, requires state/region selection, or otherwise needs "
            "interactive navigation. Used to distinguish links that could be "
            "pre-fetched and parsed from links that are pointers only."
        ),
    )
    medical_policy_notes = models.TextField(
        blank=True,
        help_text="Short description of how this payer's medical policies are used / what they assert (e.g., medical-necessity criteria, experimental/investigational determinations).",
    )

    # Prior authorization requirement list — a separate published document
    # (often an Excel spreadsheet, PDF, or HTML table) that lists which
    # CPT/HCPCS codes require prior authorization. Distinct from the
    # medical-policy index above, which links to coverage-criteria PDFs.
    pa_requirement_list_url = models.URLField(
        blank=True,
        help_text=(
            "URL to the payer's published prior-authorization requirement list "
            "(e.g., a downloadable Excel/PDF/HTML table of CPT/HCPCS codes that "
            "require PA). Leave blank when no public list is available."
        ),
    )
    pa_requirement_list_url_is_parseable = models.BooleanField(
        default=False,
        help_text=(
            "True when a registered parser exists for this URL's host/format and "
            "the document can be auto-fetched and ingested into "
            "PayerPriorAuthRequirement rows. Set False for search portals or "
            "documents that require interactive navigation."
        ),
    )
    pa_requirement_list_notes = models.TextField(
        blank=True,
        help_text=(
            "Human-readable notes about the PA requirement list: what lines of "
            "business it covers, how often it is updated, known parsing quirks, etc."
        ),
    )

    class Meta:
        verbose_name_plural = "Insurance Companies"
        ordering = ["name"]

    def __str__(self):
        return self.name

    @property
    def has_public_medical_policy(self) -> bool:
        """True if this payer publishes a public medical/coverage policy index we can cite."""
        return bool(self.medical_policy_url) or bool(self.medical_policy_name)

    def appeal_destinations(self) -> dict[str, str]:
        """Return a dict of non-empty appeal destination channels for this company.

        Order of keys matches the preferred order to suggest to the user:
        portal, fax, address, email, phone. Empty values are omitted.
        """
        destinations: dict[str, str] = {}
        if self.appeals_portal_url:
            destinations["portal"] = self.appeals_portal_url
        if self.appeal_fax_number:
            destinations["fax"] = self.appeal_fax_number
        if self.appeal_address:
            destinations["address"] = self.appeal_address
        if self.appeal_email:
            destinations["email"] = self.appeal_email
        if self.appeal_phone_number:
            destinations["phone"] = self.appeal_phone_number
        return destinations


class InsuranceCompanyNameReview(models.Model):
    """An insurer name people gave that the catalog (InsuranceCompany) does
    not resolve to one company, and what staff decided about it.

    ``normalize_insurance_companies`` files the names and staff decide them at
    /timbit/help/insurance_companies: match the name to a company, add a new
    company, or mark it as not an insurer. A match is kept here, and not as an
    alt name on the company, because each deploy loads the
    insurance_companies fixture over its rows, alt names included.

    A name with no company that is not ignored is waiting for staff, so one
    whose company is deleted waits again.
    """

    KEY_LENGTH = 300

    # What names are matched on (key_for), so one entry covers each spelling.
    name_key = models.CharField(max_length=KEY_LENGTH, unique=True)
    # The spelling most rows use.
    name = models.CharField(max_length=300)
    # Unlinked rows giving this name when the job last saw it waiting.
    row_count = models.PositiveIntegerField(default=0)
    company = models.ForeignKey(
        InsuranceCompany,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="matched_names",
    )
    ignored = models.BooleanField(default=False)
    # Staff took a decision back: the job must not link this name by itself,
    # even to a company of that very name, until they decide again.
    undone = models.BooleanField(default=False)
    decided_by = models.CharField(max_length=150, blank=True, default="")
    decided_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-row_count", "name_key"]

    def __str__(self) -> str:
        return self.name

    @staticmethod
    def plain(text: typing.Optional[str]) -> str:
        """``text`` without case, punctuation or extra spaces, and with "BCBS"
        and "BlueCross" written out. Nothing else is dropped:
        "Blue Cross of CO" must not become "Blue Cross of"."""
        words = re.sub(r"[\W_]+", " ", (text or "").casefold().replace("&", " and "))
        words = re.sub(r"\bblue(?=(?:cross|shield)\b)", "blue ", words)
        return re.sub(r"\bbcbs\b", "blue cross blue shield", words)

    @classmethod
    def key_for(cls, name: typing.Optional[str]) -> str:
        """What a name is matched on: its ``plain`` form, with "Blue Cross and
        Blue Shield" the same as "Blue Cross Blue Shield"."""
        key = cls.plain(name).replace(
            "blue cross and blue shield", "blue cross blue shield"
        )
        return key.strip()[: cls.KEY_LENGTH]

    @classmethod
    def matched_company(
        cls, name: typing.Optional[str]
    ) -> typing.Optional[InsuranceCompany]:
        """The company staff matched ``name`` to, or None."""
        key = cls.key_for(name)
        if not key:
            return None
        entry = (
            cls.objects.filter(name_key=key, company__isnull=False)
            .select_related("company")
            .first()
        )
        return entry.company if entry is not None else None


class PayerPolicyEntry(models.Model):
    """
    A single medical-policy document parsed out of a payer's public
    medical-policy index (e.g. one Cigna Coverage Policy PDF). Populated
    by the ``ingest_payer_policy_indexes`` management command; one row per
    (company, url).

    Used by ``payer_policy_helper`` at appeal-generation time: when a denial
    has a procedure or diagnosis, we keyword-match against ``title`` so the
    appeal prompt cites real, specific policies (with their URLs) rather
    than just pointing at the payer's index.
    """

    id = models.AutoField(primary_key=True)
    insurance_company = models.ForeignKey(
        InsuranceCompany,
        on_delete=models.CASCADE,
        related_name="policy_entries",
        help_text="The payer that publishes this policy",
    )
    title = models.CharField(
        max_length=500,
        help_text="Policy title as listed in the payer's index (e.g., 'Acupuncture')",
    )
    url = models.URLField(
        max_length=2000,
        help_text="Direct URL to the individual policy document (PDF or HTML)",
    )
    payer_policy_id = models.CharField(
        max_length=100,
        blank=True,
        help_text="Payer-internal policy id (e.g. 'mm_0540', '0001'), if extractable",
    )
    last_indexed = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Payer Policy Entry"
        verbose_name_plural = "Payer Policy Entries"
        unique_together = [("insurance_company", "url")]
        indexes = [
            models.Index(fields=["insurance_company", "title"]),
        ]

    def __str__(self) -> str:
        return f"{self.insurance_company.name}: {self.title}"


class InsurancePlan(models.Model):
    """
    Represents a specific insurance plan offered by a company.
    Examples: Anthem Medicaid California, Blue Cross PPO New York.
    This allows differentiation between state-specific Medicaid plans, regional variations, etc.
    """

    id = models.AutoField(primary_key=True)
    insurance_company = models.ForeignKey(
        InsuranceCompany,
        on_delete=models.CASCADE,
        related_name="plans",
        help_text="The insurance company that offers this plan",
    )
    plan_name = models.CharField(
        max_length=300,
        help_text="Specific plan name (e.g., Medicaid California, Gold PPO)",
    )
    state = models.CharField(
        max_length=2,
        blank=True,
        help_text="Two-letter state code if plan is state-specific",
    )
    plan_type = models.ForeignKey(
        PlanType,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        help_text="Type of plan (HMO, PPO, etc.)",
    )
    plan_source = models.ForeignKey(
        PlanSource,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        help_text="Source of plan (Medicaid, Medicare, Employer, etc.)",
    )
    regex = RegexField(
        max_length=800,
        re_flags=re.IGNORECASE | re.UNICODE | re.M,
        blank=True,
        help_text="Regular expression pattern to match this specific plan",
    )
    negative_regex = RegexField(
        max_length=800,
        re_flags=re.IGNORECASE | re.UNICODE | re.M,
        blank=True,
        help_text="Pattern to exclude false matches",
    )
    plan_id_prefix = models.CharField(
        max_length=50,
        blank=True,
        help_text="Common prefix for plan IDs (helps with identification)",
    )
    notes = models.TextField(blank=True, help_text="Additional notes about this plan")
    # Plan-specific appeal routing overrides. Falls back to the parent
    # InsuranceCompany values when blank.
    appeal_address = models.TextField(
        blank=True,
        help_text="Plan-specific mailing address for appeals (overrides company default)",
    )
    appeal_fax_number = models.CharField(
        max_length=40,
        blank=True,
        help_text="Plan-specific appeals fax number (overrides company default)",
    )
    appeal_phone_number = models.CharField(
        max_length=40,
        blank=True,
        help_text="Plan-specific appeals phone number (overrides company default)",
    )
    appeal_email = models.EmailField(
        blank=True,
        help_text="Plan-specific email for submitting appeals (overrides company default)",
    )
    appeals_portal_url = models.URLField(
        blank=True,
        help_text="Plan-specific online appeals portal URL",
    )
    appeals_info_url = models.URLField(
        blank=True,
        help_text="URL documenting the appeals process for this specific plan (source)",
    )

    class Meta:
        verbose_name = "Insurance Plan"
        ordering = ["insurance_company__name", "plan_name"]
        unique_together = [["insurance_company", "plan_name", "state"]]

    def __str__(self):
        if self.state:
            return f"{self.insurance_company.name} - {self.plan_name} ({self.state})"
        return f"{self.insurance_company.name} - {self.plan_name}"

    def appeal_destinations(self) -> dict[str, str]:
        """Plan-level appeal routing falling back to the parent company.

        Returns the same shape as InsuranceCompany.appeal_destinations()
        with the same preferred key order (portal, fax, address, email,
        phone). Plan-specific values win; company values fill gaps.
        """
        company = self.insurance_company
        # Build in the preferred order so callers iterating the dict get a
        # consistent "best channel" sequence regardless of which fields are
        # set on the plan vs the company.
        candidates = [
            ("portal", self.appeals_portal_url, company.appeals_portal_url),
            ("fax", self.appeal_fax_number, company.appeal_fax_number),
            ("address", self.appeal_address, company.appeal_address),
            ("email", self.appeal_email, company.appeal_email),
            ("phone", self.appeal_phone_number, company.appeal_phone_number),
        ]
        destinations: dict[str, str] = {}
        for key, plan_value, company_value in candidates:
            value = plan_value or company_value
            if value:
                destinations[key] = value
        return destinations


class LineOfBusiness(models.TextChoices):
    COMMERCIAL = "commercial", "Commercial"
    MEDICARE_ADVANTAGE = "medicare_advantage", "Medicare Advantage"
    MEDICAID = "medicaid", "Medicaid"
    EXCHANGE = "exchange", "Exchange / Marketplace"
    DSNP = "dsnp", "Dual Special Needs Plan"
    OTHER = "other", "Other"
    ALL = "all", "All Lines of Business"


class PublicPlanDocument(models.Model):
    """
    A plan document WE fetched from a public source: an Evidence of
    Coverage, a Summary of Benefits and Coverage, a member handbook, a
    formulary. Rows come from ``import_plan_documents``, which loads the
    bundles the pipeline in healthinsurance-llm-internal writes
    (plan_document_bundle documents the contract), or from the admin one
    document at a time.

    Public data with no PHI, so the text and the optional original file are
    stored in the clear, like ExtraLinkDocument's. Not to be confused with
    PlanDocuments (files a person uploads with their appeal, encrypted) or
    PolicyDocument (Explain My Policy uploads and consented shares).

    The matching columns (state, region, line of business, employer, plan
    id prefixes, keywords and the regex pair) are what plan_document_matcher
    scores a denial against. ``text`` holds "[Page N]" blocks, the shape
    MLPlanDocHelper's passage selection reads, so a quoted passage can name
    its page.
    """

    DOCUMENT_TYPE_EVIDENCE_OF_COVERAGE = "evidence_of_coverage"
    DOCUMENT_TYPE_SUMMARY_OF_BENEFITS = "summary_of_benefits"
    DOCUMENT_TYPE_SUMMARY_PLAN_DESCRIPTION = "summary_plan_description"
    DOCUMENT_TYPE_MEMBER_HANDBOOK = "member_handbook"
    DOCUMENT_TYPE_CERTIFICATE_OF_COVERAGE = "certificate_of_coverage"
    DOCUMENT_TYPE_FORMULARY = "formulary"
    DOCUMENT_TYPE_MEDICAL_POLICY = "medical_policy"
    DOCUMENT_TYPE_OTHER = "other"
    DOCUMENT_TYPE_CHOICES = [
        (DOCUMENT_TYPE_EVIDENCE_OF_COVERAGE, "Evidence of Coverage"),
        (DOCUMENT_TYPE_SUMMARY_OF_BENEFITS, "Summary of Benefits and Coverage"),
        (DOCUMENT_TYPE_SUMMARY_PLAN_DESCRIPTION, "Summary Plan Description"),
        (DOCUMENT_TYPE_MEMBER_HANDBOOK, "Member handbook"),
        (DOCUMENT_TYPE_CERTIFICATE_OF_COVERAGE, "Certificate of Coverage"),
        (DOCUMENT_TYPE_FORMULARY, "Formulary"),
        (DOCUMENT_TYPE_MEDICAL_POLICY, "Medical policy"),
        (DOCUMENT_TYPE_OTHER, "Other plan document"),
    ]

    COVERAGE_KIND_MEDICAL = "medical"
    COVERAGE_KIND_DENTAL = "dental"
    COVERAGE_KIND_CHOICES = [
        (COVERAGE_KIND_MEDICAL, "Medical"),
        (COVERAGE_KIND_DENTAL, "Dental"),
        ("vision", "Vision"),
        ("pharmacy", "Pharmacy"),
        ("behavioral", "Behavioral health"),
        ("other", "Other"),
    ]

    #: The most text one document keeps, about a thousand pages
    #: (ml_document_extraction.MAX_PDF_CHARS).
    MAX_TEXT_CHARS = 3_000_000

    id = models.AutoField(primary_key=True)
    document_key = models.CharField(
        max_length=128,
        unique=True,
        help_text=(
            "The pipeline's stable id for this document (letters, digits, "
            "'.', '_' and '-'); a re-import with the same key updates the row"
        ),
    )
    insurance_company = models.ForeignKey(
        InsuranceCompany,
        on_delete=models.CASCADE,
        related_name="public_plan_documents",
        help_text="The carrier whose plan this document describes",
    )
    insurance_plan = models.ForeignKey(
        InsurancePlan,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="public_plan_documents",
        help_text="The specific plan, where one is known",
    )
    title = models.CharField(max_length=500)
    document_type = models.CharField(max_length=40, choices=DOCUMENT_TYPE_CHOICES)
    coverage_kind = models.CharField(
        max_length=20, choices=COVERAGE_KIND_CHOICES, default=COVERAGE_KIND_MEDICAL
    )
    line_of_business = models.CharField(
        max_length=32,
        choices=LineOfBusiness.choices,
        default=LineOfBusiness.ALL,
        help_text="'All lines of business' when the document is not specific to one",
    )
    state = models.CharField(
        max_length=2,
        blank=True,
        default="",
        help_text="Two-letter state code; blank for a national document",
    )
    region = models.CharField(
        max_length=120,
        blank=True,
        default="",
        help_text="The carrier's region or service area (e.g. Northern California)",
    )
    employer_name = models.CharField(
        max_length=300,
        blank=True,
        default="",
        help_text="Set only for a document specific to one employer's plan",
    )
    plan_year = models.PositiveSmallIntegerField(null=True, blank=True)
    plan_id_prefixes = models.JSONField(
        default=list,
        blank=True,
        help_text="Upper-cased prefixes of the member or group ids this plan issues",
    )
    match_keywords = models.JSONField(
        default=list,
        blank=True,
        help_text=(
            "Lower-cased phrases that place a letter with this document (a "
            "region, a medical center, a plan name); matched as whole words"
        ),
    )
    match_regex = RegexField(
        max_length=800,
        re_flags=re.IGNORECASE | re.UNICODE | re.M,
        blank=True,
        default="",
        help_text="Pattern that places a denial letter with this document",
    )
    negative_regex = RegexField(
        max_length=800,
        re_flags=re.IGNORECASE | re.UNICODE | re.M,
        blank=True,
        default="",
        help_text="Pattern that rules this document out for a letter",
    )
    source_url = models.URLField(max_length=2000, blank=True, default="")
    fetched_at = models.DateTimeField(null=True, blank=True)
    source_sha256 = models.CharField(
        max_length=64, blank=True, default="", help_text="SHA-256 of the original file"
    )
    # "[Page N]" blocks joined by blank lines (MLPlanDocHelper.load_plan_documents
    # builds the same shape for uploads).
    text = models.TextField(blank=True, default="")
    text_sha256 = models.CharField(max_length=64, blank=True, default="", db_index=True)
    page_count = models.PositiveIntegerField(default=0)
    char_count = models.PositiveIntegerField(default=0)
    stored_file = models.FileField(
        upload_to="public_plan_documents/",
        null=True,
        blank=True,
        storage=settings.COMBINED_STORAGE,
    )
    is_active = models.BooleanField(
        default=True,
        db_index=True,
        help_text="Only active documents are matched to denials",
    )
    pipeline_version = models.CharField(max_length=64, blank=True, default="")
    import_batch = models.CharField(max_length=64, blank=True, default="")
    notes = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=["insurance_company", "is_active"]),
            models.Index(fields=["insurance_company", "state", "plan_year"]),
        ]
        ordering = ["insurance_company__name", "-plan_year", "title"]
        verbose_name = "Public plan document"
        verbose_name_plural = "Public plan documents"

    def __str__(self) -> str:
        return f"{self.insurance_company.name}: {self.citation_name()}"

    def citation_name(self) -> str:
        """How a passage from this document is cited: its title, with the
        plan year when the title does not already carry it."""
        if self.plan_year and str(self.plan_year) not in self.title:
            return f"{self.title} ({self.plan_year})"
        return self.title

    @staticmethod
    def text_hash(text: str) -> str:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()


class PlanDocumentMatch(models.Model):
    """
    One public plan document the matcher scored for one denial
    (plan_document_matcher). Every candidate that survived the hard
    excludes is kept, ranked, so staff can see why a document was or was
    not chosen; ``selected`` marks the ones whose text goes to the appeal,
    and the rank-1 selected row carries the passages and summary built for
    it.

    ``inputs_hash`` is what the selection was computed from (the letter,
    the carrier, and the facts this carrier's corpus keys on); rows whose
    hash no longer matches the denial are stale and never read.
    ``relevance_key`` is the procedure and diagnosis the text was built
    for; a change there rebuilds the text and keeps the selection.
    """

    METHOD_RULES = "rules"
    METHOD_MODEL = "model"
    METHOD_CHOICES = [
        (METHOD_RULES, "Rules"),
        (METHOD_MODEL, "Model tie-break"),
    ]

    id = models.AutoField(primary_key=True)
    denial = models.ForeignKey(
        "Denial", on_delete=models.CASCADE, related_name="plan_document_matches"
    )
    document = models.ForeignKey(
        PublicPlanDocument, on_delete=models.CASCADE, related_name="denial_matches"
    )
    # The carrier the row was computed for; a correction on the review page
    # changes the hash, so a row never speaks for another carrier.
    company = models.ForeignKey(
        InsuranceCompany, on_delete=models.CASCADE, related_name="+"
    )
    score = models.FloatField()
    signals = models.JSONField(default=dict, blank=True)
    rank = models.PositiveSmallIntegerField()
    selected = models.BooleanField(default=False, db_index=True)
    method = models.CharField(
        max_length=8, choices=METHOD_CHOICES, default=METHOD_RULES
    )
    relevant_text = models.TextField(blank=True, default="")
    summary = models.TextField(blank=True, default="")
    inputs_hash = models.CharField(max_length=64, db_index=True)
    relevance_key = models.CharField(max_length=16, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["denial", "document"],
                name="plan_document_match_one_per_document",
            )
        ]
        indexes = [models.Index(fields=["denial", "selected"])]
        ordering = ["denial_id", "rank"]
        verbose_name = "Plan document match"
        verbose_name_plural = "Plan document matches"

    def __str__(self) -> str:
        chosen = "selected" if self.selected else "candidate"
        return f"Denial {self.denial_id} / document {self.document_id}: {chosen} {self.score:.0f}"


class PayerPriorAuthRequirement(models.Model):
    """
    Indexes a payer's published prior-authorization rules from carrier PA
    requirement / advance-notification PDFs (e.g., UnitedHealthcare's
    plan-specific PA requirement lists).

    Used to answer "was PA required for this CPT/HCPCS?" and "what coverage
    criteria / submission channel applies?" workflows. Rows must target a
    single ``cpt_hcpcs_code`` or a ``code_range_start..code_range_end``
    range — ``pa_category`` is metadata for grouping/display only and is
    not used to match codes during lookup. Filtering supports
    line-of-business, state, plan, and effective-date windows so we can
    reason about the right rule at the time the service was rendered.
    """

    # Columns that together identify "the same rule" — used by the
    # ingestion fetcher to key ``update_or_create`` and (conceptually) by
    # ``lookup_pa_requirements`` as the scoping schema. Living on the
    # model keeps the two call sites change-once when a new scoping
    # dimension (e.g. a clinical trial flag) is added.
    UPSERT_KEY_FIELDS = (
        "insurance_company",
        "line_of_business",
        "state",
        "cpt_hcpcs_code",
        "code_range_start",
        "code_range_end",
    )

    id = models.AutoField(primary_key=True)
    insurance_company = models.ForeignKey(
        InsuranceCompany,
        on_delete=models.CASCADE,
        related_name="pa_requirements",
        help_text="Payer that publishes this PA requirement",
    )
    plan = models.ForeignKey(
        InsurancePlan,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="pa_requirements",
        help_text="Specific plan this requirement applies to (optional)",
    )
    line_of_business = models.CharField(
        max_length=30,
        choices=LineOfBusiness.choices,
        default=LineOfBusiness.ALL,
        db_index=True,
    )
    state = models.CharField(
        max_length=2,
        blank=True,
        db_index=True,
        help_text="Two-letter state code if requirement is state-specific",
    )
    cpt_hcpcs_code = models.CharField(
        max_length=10,
        blank=True,
        db_index=True,
        help_text="Specific CPT or HCPCS code requiring PA (leave blank for ranges)",
    )
    code_range_start = models.CharField(
        max_length=10,
        blank=True,
        help_text="Inclusive start of a CPT/HCPCS range (alphanumeric compare)",
    )
    code_range_end = models.CharField(
        max_length=10,
        blank=True,
        help_text="Inclusive end of a CPT/HCPCS range",
    )
    code_description = models.TextField(blank=True)
    pa_category = models.CharField(
        max_length=200,
        blank=True,
        help_text="Category like 'Genetic Testing', 'Outpatient Surgery'",
    )
    requires_pa = models.BooleanField(
        default=True,
        help_text="True if PA is required. Set False for entries that explicitly do NOT require PA.",
    )
    notification_only = models.BooleanField(
        default=False,
        help_text="True for codes that only require notification (not full PA review)",
    )
    submission_channel = models.TextField(
        blank=True,
        help_text="How to submit (e.g., 'UHCprovider.com / 866-889-8054')",
    )
    criteria_reference = models.TextField(
        blank=True,
        help_text="Pointer to coverage criteria (e.g., a UHC Medical Policy or Coverage Determination Guideline name)",
    )
    criteria_url = models.URLField(blank=True)
    source_document = models.CharField(
        max_length=300,
        blank=True,
        help_text="Filename or title of the source PA requirement list",
    )
    source_document_date = models.DateField(null=True, blank=True)
    effective_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)
    notes = models.TextField(blank=True)

    class Meta:
        verbose_name = "Payer Prior Auth Requirement"
        verbose_name_plural = "Payer Prior Auth Requirements"
        indexes = [
            models.Index(
                fields=["insurance_company", "cpt_hcpcs_code"],
                name="pa_req_company_code_idx",
            ),
            models.Index(
                fields=["insurance_company", "line_of_business", "cpt_hcpcs_code"],
                name="pa_req_co_lob_code_idx",
            ),
        ]

    def covers_code(self, code: str) -> bool:
        """Return True if this requirement applies to the given CPT/HCPCS code."""
        if not code:
            return False
        normalized = code.upper().strip()
        if self.cpt_hcpcs_code and self.cpt_hcpcs_code.upper() == normalized:
            return True
        if self.code_range_start and self.code_range_end:
            return (
                self.code_range_start.upper()
                <= normalized
                <= self.code_range_end.upper()
            )
        return False

    def clean(self):
        """Validate row consistency.

        Two invariants are enforced:

        1. ``plan`` (if set) must belong to ``insurance_company`` — pairing
           a UHC requirement with an Aetna plan would surface contradictory
           payer metadata downstream.
        2. The row must specify exactly one of ``cpt_hcpcs_code`` or a
           complete ``code_range_start`` / ``code_range_end`` pair (with
           start ≤ end). A row with neither will never match a lookup; a
           row with both is ambiguous about which value to honor.
        """
        from django.core.exceptions import ValidationError

        super().clean()

        plan = self.plan
        if (
            plan is not None
            and self.insurance_company_id
            and plan.insurance_company_id != self.insurance_company_id
        ):
            raise ValidationError(
                {
                    "plan": (
                        f"Plan '{plan}' belongs to {plan.insurance_company}, "
                        f"but this requirement is scoped to "
                        f"{self.insurance_company}. The plan and "
                        "insurance_company must match."
                    )
                }
            )

        cpt = (self.cpt_hcpcs_code or "").strip()
        start = (self.code_range_start or "").strip()
        end = (self.code_range_end or "").strip()
        has_code = bool(cpt)
        has_range = bool(start and end)
        if has_code and has_range:
            raise ValidationError(
                "Set either cpt_hcpcs_code OR a code range, not both."
            )
        if not has_code and not has_range:
            raise ValidationError(
                "A PA requirement must target either a single "
                "cpt_hcpcs_code or a complete code range "
                "(code_range_start and code_range_end)."
            )
        if has_range and len(start) != len(end):
            # Lexicographic compare (used by ``covers_code`` and the lookup
            # query) silently breaks for mixed-length endpoints — e.g.
            # "J490" < "J0500" lexicographically even though the numeric
            # codes 490 and 500 should sort the other way. Ranges must be
            # same-length so the compare is consistent with code semantics.
            raise ValidationError(
                {
                    "code_range_end": (
                        f"code_range_start ({start}) and code_range_end "
                        f"({end}) must be the same length so lexicographic "
                        "comparison matches numeric ordering."
                    )
                }
            )
        if has_range and start.upper() > end.upper():
            raise ValidationError(
                {
                    "code_range_end": (
                        f"code_range_start ({start}) must be ≤ "
                        f"code_range_end ({end})."
                    )
                }
            )
        if bool(start) ^ bool(end):
            raise ValidationError(
                {
                    "code_range_end" if start else "code_range_start": (
                        "code_range_start and code_range_end must be set " "together."
                    )
                }
            )

    def save(self, *args, **kwargs):
        # Run full_clean so the plan/payer guard fires on every save path
        # (admin saves, fixture loads, programmatic creates), not just the
        # admin form.
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        label = self.cpt_hcpcs_code or (
            f"{self.code_range_start}-{self.code_range_end}"
            if self.code_range_start and self.code_range_end
            else self.pa_category or "(unspecified)"
        )
        return f"{self.insurance_company.name} PA: {label}"


class Diagnosis(models.Model):
    """
    These represent rules for extracting a diagnosis from text.
    So called 'expert system' which is just a collection of regular
    expressions. We also use the ML models, but these are cheap to evaluate.
    """

    id = models.AutoField(primary_key=True)
    name = models.CharField(max_length=300, primary_key=False)
    regex = RegexField(max_length=400, re_flags=re.IGNORECASE | re.UNICODE | re.M)

    def __str__(self):
        return f"{self.id}:{self.name}"


class Procedures(models.Model):
    """
    Similar to diagnosis, but for procedures.
    """

    id = models.AutoField(primary_key=True)
    name = models.CharField(max_length=300, primary_key=False)
    regex = RegexField(max_length=400, re_flags=re.IGNORECASE | re.UNICODE | re.M)

    def __str__(self):
        return f"{self.id}:{self.name}"


class DenialTypes(models.Model):
    """
    Categorizes types of insurance denials (e.g., medical necessity, prior auth).
    Supports hierarchical categorization with parent types and custom appeal text.
    Uses regex patterns for automatic classification from denial letters.
    """

    id = models.AutoField(primary_key=True)
    # for the many different sub-variants.
    parent = models.ForeignKey(
        "self",
        blank=True,
        null=True,
        related_name="children",
        on_delete=models.SET_NULL,
    )
    name = models.CharField(max_length=300, primary_key=False)
    regex = RegexField(max_length=400, re_flags=re.IGNORECASE | re.UNICODE | re.M)
    diagnosis_regex = RegexField(
        max_length=400,
        re_flags=re.IGNORECASE | re.UNICODE | re.M,
        null=True,
        blank=True,
    )
    procedure_regex = RegexField(
        max_length=400,
        re_flags=re.IGNORECASE | re.UNICODE | re.M,
        null=True,
        blank=True,
    )
    negative_regex = RegexField(
        max_length=400, re_flags=re.IGNORECASE | re.UNICODE | re.M, blank=True
    )
    appeal_text = models.TextField(max_length=3000, blank=True)
    form = models.CharField(max_length=300, null=True, blank=True)
    # Shown up front on the review page's denial type list; the rest sit
    # under "More denial types" unless ticked (forms.CoreFirstCheckboxList).
    core = models.BooleanField(
        default=False,
        help_text="Always show this type on the review page's list.",
    )

    def get_form(self):
        if self.form is None:
            parent = self.parent
            if parent is not None:
                return parent.get_form()
            else:
                return None
        else:
            import fighthealthinsurance.forms.questions

            try:
                return getattr(
                    sys.modules["fighthealthinsurance.forms.questions"], self.form
                )
            except Exception as e:
                logger.opt(exception=True).debug(f"Error loading form {self.form}: {e}")
                return None

    def __str__(self):
        return self.name


class AppealTemplates(models.Model):
    """
    Stores appeal letter templates for specific denial/diagnosis combinations.
    Templates are matched using regex patterns and included in generated appeals.
    """

    id = models.AutoField(primary_key=True)
    name = models.CharField(max_length=300, primary_key=False)
    regex = RegexField(max_length=400, re_flags=re.IGNORECASE | re.UNICODE | re.M)
    negative_regex = RegexField(
        max_length=400, re_flags=re.IGNORECASE | re.UNICODE | re.M
    )
    diagnosis_regex = RegexField(
        max_length=400, re_flags=re.IGNORECASE | re.UNICODE | re.M, blank=True
    )
    appeal_text = models.TextField(max_length=3000, blank=True)

    def __str__(self):
        return f"{self.id}:{self.name}"


class MedicationContext(models.Model):
    """
    Curated drug-class knowledge to seed the appeal generator with high-quality
    arguments for commonly-denied medications (GLP-1s, biologic DMARDs, anti-CGRP
    migraine therapies, etc.).

    When an appeal mentions a drug whose name or generic matches `regex`, the
    `appeal_context` text is injected into the LLM prompt. This lets us match
    Claimable's drug-specific argumentation without bespoke per-drug code.
    """

    id = models.AutoField(primary_key=True)
    drug_class = models.CharField(
        max_length=200,
        help_text="Therapeutic class (e.g. 'GLP-1 receptor agonist', "
        "'anti-CGRP monoclonal antibody', 'TNF inhibitor').",
    )
    brand_names = models.TextField(
        blank=True,
        help_text="Newline-separated brand names in this class (display only).",
    )
    generic_names = models.TextField(
        blank=True,
        help_text="Newline-separated generic / INN names in this class (display only).",
    )
    regex = RegexField(
        max_length=800,
        re_flags=re.IGNORECASE | re.UNICODE | re.M,
        help_text="Pattern that matches any brand or generic in this class "
        "against denial text or stated diagnosis.",
    )
    fda_indications = models.TextField(
        blank=True,
        help_text="Brief summary of FDA-approved indications. Used to rebut "
        "'experimental/investigational' denials.",
    )
    common_denial_reasons = models.TextField(
        blank=True,
        help_text="Common reasons insurers cite when denying this class.",
    )
    appeal_context = models.TextField(
        help_text="Curated argumentation injected into the appeal generation "
        "prompt. Should include guideline citations, step-therapy "
        "counter-arguments, and any class-specific clinical context.",
    )
    pubmed_ids = models.TextField(
        blank=True,
        help_text="Newline-separated PubMed IDs of foundational evidence for "
        "this class. Auto-fetched into the citation pipeline.",
    )
    active = models.BooleanField(
        default=True,
        help_text="Disable to temporarily exclude this context from prompts.",
    )

    class Meta:
        verbose_name_plural = "Medication Contexts"
        ordering = ["drug_class"]

    def __str__(self):
        return self.drug_class

    def matches(self, text: typing.Optional[str]) -> bool:
        """Return True if `text` mentions any drug covered by this context."""
        if not text or not self.regex or not self.regex.pattern:
            return False
        return self.regex.search(text) is not None


class DataSource(models.Model):
    """
    Tracks the origin of data entries (e.g., user input, ML model, expert system).
    Used for auditing and understanding how information was classified.
    """

    id = models.AutoField(primary_key=True)
    name = models.CharField(max_length=100)

    def __str__(self):
        return f"{self.id}:{self.name}"


class PlanDocuments(models.Model):
    """
    Stores uploaded insurance plan documents associated with denials.
    Supports both encrypted and unencrypted file storage.

    One copy of each file per appeal: the appeal's plan documents step skips
    a file whose fingerprint the appeal already holds
    (DenialCreatorHelper._add_plan_documents), and the constraint holds that
    against two saves at once. Rows stored before the fingerprint have none
    and are never matched; the appeal's reader reads identical files once
    (MLPlanDocHelper.load_plan_documents).
    """

    plan_document_id = models.AutoField(primary_key=True)
    plan_document = models.FileField(null=True, storage=settings.COMBINED_STORAGE)
    plan_document_enc = EncryptedFileField(null=True, storage=settings.COMBINED_STORAGE)
    # If the denial is deleted it's either SPAM or a removal request in either case
    # we cascade the delete
    denial = models.ForeignKey("Denial", on_delete=models.CASCADE)
    # A keyed SHA-256 of the file as uploaded, under a key of its own, so it
    # matches no shared copy's fingerprint and can't link the appeal to one.
    # Blank on rows from before it, and on rows the last release saves.
    fingerprint = models.CharField(max_length=64, blank=True, default="", db_default="")

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["denial", "fingerprint"],
                condition=~models.Q(fingerprint=""),
                name="plan_documents_one_copy_per_appeal",
            )
        ]


class FollowUpDocuments(models.Model):
    """
    Stores documents uploaded during follow-up responses (e.g., appeal outcome letters).
    Supports both encrypted and unencrypted file storage.
    """

    document_id = models.AutoField(primary_key=True)
    follow_up_document = models.FileField(null=True, storage=settings.COMBINED_STORAGE)
    follow_up_document_enc = EncryptedFileField(
        null=True, storage=settings.COMBINED_STORAGE
    )
    # If the denial is deleted it's either SPAM or a removal request in either case
    # we cascade the delete
    denial = models.ForeignKey("Denial", on_delete=models.CASCADE)
    follow_up_id = models.ForeignKey("FollowUp", on_delete=models.CASCADE, null=True)


class PubMedArticleSummarized(models.Model):
    """PubMedArticles with a summary for the given query."""

    pmid = models.TextField(blank=True)
    doi = models.TextField(blank=True, null=True)
    query = models.TextField(blank=True)
    title = models.TextField(blank=True, null=True)
    authors = models.TextField(blank=True, null=True)
    journal = models.TextField(blank=True, null=True)
    year = models.TextField(blank=True, null=True)
    abstract = models.TextField(blank=True, null=True)
    text = models.TextField(blank=True, null=True)
    basic_summary = models.TextField(blank=True, null=True)
    says_effective = models.BooleanField(null=True, blank=True)
    publication_date = models.DateTimeField(null=True, blank=True)
    retrival_date = models.TextField(blank=True, null=True)
    article_url = models.TextField(blank=True, null=True)


class PubMedArticleJudgment(models.Model):
    """What Jev (ml/research_judging.py) answered about one article for one
    treatment and condition: is it on topic, does it support the treatment,
    does it argue against it. Each is a probability. A row whose scorer
    starts ``fhi/`` is our own model's answer to the same questions, made
    for the Appeal Arena where Jev gave none, and read only there.

    Keyed by the PMID and a hash of the normalized treatment and condition,
    with no link to a denial and nothing about a person, so one judgment
    serves every case about the same treatment and condition (the way
    GenericContextGeneration's citations do). ``scorer`` is the model and
    rubric that answered; a judgment under another rubric is not reused.
    PubMedArticleSummarized.says_effective cannot hold this: that row is per
    article, shared by every query that found it, and "effective" only
    means something for a given treatment and condition.
    """

    pmid = models.CharField(max_length=32)
    treatment_key = models.CharField(max_length=16)
    on_topic = models.FloatField()
    supports = models.FloatField()
    undermines = models.FloatField()
    scorer = models.CharField(max_length=80)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["pmid", "treatment_key", "scorer"],
                name="pubmed_judgment_uniq",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.pmid} @ {self.treatment_key} ({self.scorer})"


class PubMedMiniArticle(models.Model):
    """PubMedArticles with a summary for the given query."""

    pmid = models.TextField(blank=True)
    title = models.TextField(blank=True, null=True)
    abstract = models.TextField(blank=True, null=True)
    created = models.DateTimeField(db_default=Now(), null=True)
    article_url = models.TextField(blank=True, null=True)

    def __str__(self):
        return f"{self.pmid} -- {self.title}"


class PubMedQueryData(models.Model):
    """
    Caches PubMed search results for medical literature queries.
    Used to avoid redundant API calls and speed up appeal generation.
    """

    internal_id = models.AutoField(primary_key=True)
    query = models.TextField(null=False, max_length=300)
    since = models.TextField(null=True)  # text date for the since query
    articles = models.TextField(null=True)  # json
    query_date = models.DateTimeField(auto_now_add=True)
    denial_id = models.ForeignKey("Denial", on_delete=models.SET_NULL, null=True)
    created = models.DateTimeField(db_default=Now(), null=True)


class MedicalTermCheck(models.Model):
    """Whether a condition or treatment string names a real medical concept.

    Written by condition_rankings.py, which ranks the conditions and
    treatments people most often appeal and seeds the chooser's synthetic
    cases from them. A term reaches this table only once it has cleared the
    k-anonymity bar there (CONDITION_RANKING_MIN_DENIALS distinct denials),
    so no rare, possibly identifying string is ever sent to an outside
    vocabulary service or shown on the public rankings. ``is_real`` is None
    while the term waits for a check; ``source`` says which vocabulary
    answered (microsites, rxnorm, mesh) or ``heuristic`` when the string was
    rejected before any lookup. ``display`` is the spelling most people
    used. ``people`` is the term's count at the last refresh, so the public
    page is a read of this table and never a scan of the denials.
    """

    KIND_CHOICES = [("condition", "Condition"), ("treatment", "Treatment")]

    term = models.CharField(max_length=120)
    kind = models.CharField(max_length=12, choices=KIND_CHOICES)
    is_real = models.BooleanField(null=True, blank=True)
    display = models.CharField(max_length=160, blank=True, default="")
    source = models.CharField(max_length=20, blank=True, default="")
    checked_at = models.DateTimeField(null=True, blank=True)
    # How many different people entered the term, as of the last refresh
    # (counted_at); 0 once it has fallen below k. The public page reads
    # this rather than scanning the denials on an anonymous request.
    people = models.IntegerField(default=0)
    counted_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["term", "kind"], name="medical_term_check_uniq"
            ),
        ]
        indexes = [models.Index(fields=["kind", "is_real"])]

    def __str__(self) -> str:
        state = {True: "real", False: "not real", None: "unchecked"}[self.is_real]
        return f"{self.kind} {self.term!r}: {state}"


class NICEGuidance(models.Model):
    """
    Caches a single guidance item retrieved from the NICE syndication API.
    NICE is UK-based clinical guidance; treat as international evidence, not a U.S.
    coverage authority.
    """

    internal_id = models.AutoField(primary_key=True)
    # NICE uses references like "NG54", "TA608", "CG181"
    guidance_id = models.CharField(max_length=50, unique=True, db_index=True)
    title = models.TextField(blank=True)
    url = models.TextField(blank=True)
    # Guidance type, e.g. "NICE guideline", "Technology appraisal", "Quality standard"
    guidance_type = models.CharField(max_length=200, blank=True)
    summary = models.TextField(blank=True)
    created = models.DateTimeField(db_default=Now(), null=True)

    def __str__(self) -> str:
        return f"NICE {self.guidance_id} -- {self.title[:80]}"


class NICEQueryData(models.Model):
    """
    Caches NICE syndication search results to avoid redundant API calls.
    """

    internal_id = models.AutoField(primary_key=True)
    # TextField (not CharField) because procedure and diagnosis are each up to
    # 300 chars on Denial, so the combined query can exceed 300.
    query = models.TextField(null=False)
    results = models.TextField(
        null=True
    )  # json: list of normalized items or guidance ids
    denial_id = models.ForeignKey("Denial", on_delete=models.SET_NULL, null=True)
    created = models.DateTimeField(db_default=Now(), null=True)


class USPSTFRecommendation(models.Model):
    """
    Cached US Preventive Services Task Force recommendation.

    USPSTF A/B graded services generally must be covered without cost-sharing
    under the ACA, so these records double as evidence for preventive care
    appeals.
    """

    uspstf_id = models.CharField(max_length=128, unique=True)
    title = models.TextField()
    grade = models.CharField(max_length=4, blank=True, default="")
    status = models.CharField(max_length=32, blank=True, default="current")
    topic = models.TextField(blank=True, default="")
    population = models.TextField(blank=True, default="")
    short_description = models.TextField(blank=True, default="")
    rationale = models.TextField(blank=True, default="")
    clinical_considerations = models.TextField(blank=True, default="")
    url = models.TextField(blank=True, default="")
    date_issued = models.CharField(max_length=64, blank=True, default="")
    raw_data = models.JSONField(blank=True, null=True)
    last_synced = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["grade"]),
            models.Index(fields=["topic"]),
        ]

    def __str__(self):
        return f"USPSTF {self.grade} - {self.title}"


class RxNormConcept(models.Model):
    """
    Caches RxNorm/RxNav lookups for medication name normalization.

    A "concept" is the canonical record returned for a given input drug name:
    a canonical RxCUI plus the canonical name and term type (e.g., "IN" for
    ingredient, "BN" for brand). Related synonyms, brand names, ingredients,
    and dose forms are cached as JSON to avoid repeated round trips.
    """

    id = models.AutoField(primary_key=True)
    # The user-supplied query string, lowercased + whitespace-collapsed.
    # Unique so concurrent misses can't write duplicate rows; the unique
    # constraint also gives us the equivalent of an index for free.
    query = models.CharField(max_length=300, unique=True)
    # Canonical RxCUI from RxNorm. Empty string when no match was found —
    # we still cache the miss to avoid hammering the API for unknown terms.
    rxcui = models.CharField(max_length=32, blank=True, default="")
    # Canonical preferred name from RxNorm (e.g., "atorvastatin").
    canonical_name = models.CharField(max_length=300, blank=True, default="")
    # Term type abbreviation: IN (ingredient), BN (brand), SCD, SBD, etc.
    tty = models.CharField(max_length=16, blank=True, default="")
    # Match score from RxNorm approximateTerm (100 = exact). Null when not
    # produced by an approximate match (e.g., exact rxcui lookup).
    score = models.IntegerField(null=True, blank=True)
    # JSON of related concepts grouped by tty:
    # {"IN": [{"rxcui": "...", "name": "..."}, ...], "BN": [...], ...}
    related_json = models.JSONField(blank=True, default=dict)
    created = models.DateTimeField(db_default=Now(), null=True)
    last_used = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=["rxcui"], name="rxnorm_rxcui_idx"),
        ]

    def __str__(self) -> str:
        return (
            f"RxNormConcept({self.query!r} -> {self.canonical_name!r} [{self.rxcui}])"
        )


class ClinicalTrial(models.Model):
    """
    Cached metadata for a ClinicalTrials.gov study, keyed by NCT ID.

    Used to support appeals where insurers label a treatment "experimental
    or investigational" -- the trial registry plus FDA labels and clinical
    guidelines help distinguish standard-of-care, off-label-but-supported,
    actively-studied, and truly speculative uses.
    """

    nct_id = models.CharField(max_length=20, unique=True)
    brief_title = models.TextField(blank=True)
    official_title = models.TextField(blank=True)
    overall_status = models.CharField(max_length=50, blank=True)
    phases = models.TextField(blank=True)  # comma-separated, e.g. "PHASE2,PHASE3"
    study_type = models.CharField(max_length=50, blank=True)
    conditions = models.TextField(blank=True)  # newline-separated
    interventions = models.TextField(blank=True)  # newline-separated
    brief_summary = models.TextField(blank=True)
    start_date = models.CharField(max_length=20, blank=True)
    completion_date = models.CharField(max_length=20, blank=True)
    last_update_date = models.CharField(max_length=20, blank=True)
    has_results = models.BooleanField(default=False)
    created = models.DateTimeField(db_default=Now(), null=True)

    @property
    def study_url(self) -> str:
        return f"https://clinicaltrials.gov/study/{self.nct_id}"

    def __str__(self):
        return f"{self.nct_id} -- {self.brief_title}"


class ClinicalTrialQueryData(models.Model):
    """
    Caches ClinicalTrials.gov search results to avoid redundant API calls.
    """

    internal_id = models.AutoField(primary_key=True)
    # TextField (not CharField) because procedure and diagnosis are each up to
    # 300 chars on Denial, so the combined query can exceed 300.
    query = models.TextField(null=False)
    condition = models.TextField(null=True, blank=True)
    intervention = models.TextField(null=True, blank=True)
    nct_ids = models.TextField(null=True)  # JSON array
    denial_id = models.ForeignKey("Denial", on_delete=models.SET_NULL, null=True)
    created = models.DateTimeField(db_default=Now(), null=True)

    class Meta:
        indexes = [
            # find_trials_for_query() filters by (query, condition, intervention,
            # created, denial_id__isnull); this composite index covers the hot
            # path for the global cache.
            models.Index(
                fields=["query", "condition", "intervention", "created"],
                name="cttq_cache_lookup_idx",
            ),
            # Denial-scoped audit lookups stay fast as the table grows.
            models.Index(fields=["denial_id", "created"], name="cttq_denial_idx"),
        ]


class ExtraLinkDocument(
    ExportModelOperationsMixin("ExtraLinkDocument"), models.Model  # type: ignore
):
    """
    Stores external document content fetched from microsite extralinks.
    Cached documents are reused across microsites to avoid redundant fetching.
    """

    id = models.UUIDField(
        default=uuid.uuid4,
        editable=False,
        primary_key=True,
    )

    # URL is the unique key for deduplication
    url = models.URLField(max_length=2000, unique=True, db_index=True)
    url_hash = models.CharField(max_length=64, unique=True)  # SHA256 of URL

    # Document metadata
    document_type = models.CharField(
        max_length=50,
        choices=[
            ("pdf", "PDF Document"),
            ("docx", "Word Document"),
            ("html", "HTML Page"),
            ("txt", "Text Document"),
            ("unknown", "Unknown Type"),
        ],
        default="unknown",
    )
    content_type = models.CharField(max_length=200, blank=True)
    file_size = models.IntegerField(null=True, blank=True)  # in bytes

    # Extracted content
    raw_text = models.TextField(blank=True)  # Full extracted text
    summary = models.TextField(blank=True)  # ML-generated summary (optional)

    # Storage reference (if we save the original file)
    stored_file = models.FileField(
        upload_to="extralink_docs/",
        blank=True,
        null=True,
        storage=settings.COMBINED_STORAGE,
    )
    stored_file_enc = EncryptedFileField(
        upload_to="extralink_docs_enc/",
        blank=True,
        null=True,
        storage=settings.COMBINED_STORAGE,
    )

    # Fetch tracking
    fetch_status = models.CharField(
        max_length=20,
        choices=[
            ("pending", "Pending"),
            ("fetching", "Fetching"),
            ("success", "Success"),
            ("failed", "Failed"),
        ],
        default="pending",
        db_index=True,
    )
    fetch_error = models.TextField(blank=True)  # Error message if failed
    first_fetched_at = models.DateTimeField(null=True, blank=True)
    last_fetched_at = models.DateTimeField(null=True, blank=True)
    fetch_attempts = models.IntegerField(default=0)

    # Timestamps
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=["fetch_status", "created_at"]),
            models.Index(fields=["document_type"]),
        ]
        verbose_name = "Extra Link Document"
        verbose_name_plural = "Extra Link Documents"

    def __str__(self):
        return f"{self.url[:100]} ({self.fetch_status})"

    @staticmethod
    def get_url_hash(url: str) -> str:
        """Generate SHA256 hash of URL for deduplication."""
        return hashlib.sha256(url.encode("utf-8")).hexdigest()


class MicrositeExtraLink(models.Model):
    """
    Junction table linking microsites to their extralink documents.
    Allows same document to be shared across multiple microsites.
    """

    id = models.AutoField(primary_key=True)

    # Microsite identification
    microsite_slug = models.CharField(
        max_length=100, db_index=True, help_text="Slug from microsites.json"
    )

    # Link to document
    document = models.ForeignKey(
        ExtraLinkDocument,
        on_delete=models.CASCADE,
        related_name="microsite_links",
    )

    # Metadata from microsites.json
    title = models.CharField(max_length=500, blank=True)
    description = models.TextField(blank=True)
    category = models.CharField(
        max_length=100,
        blank=True,
        help_text="E.g., 'Clinical Guidelines', 'Patient Resources', 'Research'",
    )

    # Ordering and importance
    display_order = models.IntegerField(default=0)
    priority = models.IntegerField(
        default=1,
        help_text="Priority level: 0=highest, 1=medium, 2=low",
    )

    # Timestamps
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=["microsite_slug", "priority"]),
            models.Index(fields=["microsite_slug", "display_order"]),
        ]
        unique_together = [["microsite_slug", "document"]]
        ordering = ["microsite_slug", "display_order"]

    def __str__(self):
        return f"{self.microsite_slug}: {self.title or self.document.url[:50]}"


class ECRIGuideline(
    ExportModelOperationsMixin("ECRIGuideline"), models.Model  # type: ignore
):
    """
    Stores summaries of evidence-based clinical practice guidelines from the
    ECRI Guidelines Trust (https://guidelines.ecri.org/), a publicly available
    repository of guideline content.

    Records are matched to denials by procedure and diagnosis keywords during
    citation generation so that appeals can reference authoritative clinical
    recommendations.
    """

    id = models.AutoField(primary_key=True)

    # Stable identifier for the guideline brief (e.g., the ECRI brief id or a
    # SHA256 of the URL when no native id is available). Used for upserts.
    guideline_id = models.CharField(max_length=128, unique=True, db_index=True)

    # Source repository — defaults to ECRI but kept generic so future feeds
    # (e.g., USPSTF, AAFP) can share this table without another model.
    source = models.CharField(max_length=64, default="ECRI Guidelines Trust")

    title = models.CharField(max_length=500)
    developer_organization = models.CharField(max_length=300, blank=True)
    publication_date = models.DateField(null=True, blank=True)
    last_updated = models.DateField(null=True, blank=True)

    # Free text fields from the guideline brief
    recommendations_summary = models.TextField(blank=True)
    intended_population = models.TextField(blank=True)
    intended_users = models.CharField(max_length=300, blank=True)
    evidence_quality = models.CharField(max_length=100, blank=True)

    # Lower-cased keyword lists used for matching against denial procedure /
    # diagnosis. Stored as JSONField so we don't have to introduce a join table.
    procedure_keywords = models.JSONField(default=list, blank=True)
    diagnosis_keywords = models.JSONField(default=list, blank=True)
    topics = models.JSONField(default=list, blank=True)

    url = models.URLField(max_length=2000, blank=True)
    is_active = models.BooleanField(default=True, db_index=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=["source", "is_active"]),
        ]
        ordering = ["-publication_date", "title"]
        verbose_name = "ECRI Clinical Guideline"
        verbose_name_plural = "ECRI Clinical Guidelines"

    def __str__(self):
        return f"{self.title} ({self.source})"

    def citation_string(self) -> str:
        """Return a single-line citation suitable for an appeal letter."""
        parts = [self.title]
        if self.developer_organization:
            parts.append(self.developer_organization)
        if self.publication_date:
            parts.append(str(self.publication_date.year))
        citation = ". ".join(p for p in parts if p)
        if self.url:
            citation = f"{citation}. Available at: {self.url}"
        if self.source:
            citation = f"{citation} (via {self.source})"
        return citation


class ExtraLinkFetchLog(models.Model):
    """
    Audit log for extralink fetch attempts.
    Useful for debugging and monitoring pre-fetch operations.
    """

    id = models.AutoField(primary_key=True)

    document = models.ForeignKey(
        ExtraLinkDocument,
        on_delete=models.CASCADE,
        related_name="fetch_logs",
    )

    timestamp = models.DateTimeField(auto_now_add=True, db_index=True)

    status = models.CharField(
        max_length=20,
        choices=[
            ("started", "Started"),
            ("success", "Success"),
            ("failed", "Failed"),
        ],
    )

    error_message = models.TextField(blank=True)
    fetch_duration_ms = models.IntegerField(null=True, blank=True)

    # Context
    triggered_by = models.CharField(
        max_length=50,
        choices=[
            ("deploy", "Deploy-time Actor"),
            ("manual", "Manual Trigger"),
            ("retry", "Automatic Retry"),
            ("on_demand", "On-Demand Fetch"),
        ],
        default="deploy",
    )

    class Meta:
        indexes = [
            models.Index(fields=["document", "timestamp"]),
            models.Index(fields=["status", "timestamp"]),
        ]
        ordering = ["-timestamp"]

    def __str__(self):
        return f"FetchLog {self.id}: {self.status} at {self.timestamp}"


class KnownNonFaxNumber(models.Model):
    """A number people try to fax their appeal to that does not take faxes.

    Mostly insurers' member-services voice lines, which are printed on denial
    letters next to (or instead of) the appeals fax and get typed into the fax
    box. A fax to one rings a phone menu and fails, so the fax form asks the
    person to check the number, and the failed-fax emails (to the person and
    to support) say we think it is a voice line rather than a fax problem.

    The appeal_phone_number of every InsuranceCompany and InsurancePlan counts
    too (fax_number_check.lookup_non_fax_number); this table is for numbers
    that are not on file there. Fixture: known_non_fax_numbers.
    """

    KIND_VOICE = "voice"
    KIND_DISCONNECTED = "disconnected"
    KIND_CHOICES = [
        (KIND_VOICE, "Voice line (does not take faxes)"),
        (KIND_DISCONNECTED, "Disconnected / out of service"),
    ]

    id = models.AutoField(primary_key=True)
    number = models.CharField(
        max_length=20,
        unique=True,
        help_text="10-digit US number; punctuation and a leading 1 are dropped on save",
    )
    kind = models.CharField(max_length=20, choices=KIND_CHOICES, default=KIND_VOICE)
    label = models.CharField(
        max_length=200,
        blank=True,
        help_text=(
            "Shown to the person, e.g. 'Aetna member services'. Leave blank "
            "when we don't know whose line it is."
        ),
    )
    insurance_company = models.ForeignKey(
        "InsuranceCompany", null=True, blank=True, on_delete=models.SET_NULL
    )
    notes = models.TextField(blank=True, help_text="Internal: how we found out")
    created = models.DateTimeField(auto_now_add=True)

    def save(self, *args: typing.Any, **kwargs: typing.Any) -> None:
        from fighthealthinsurance.fax_number_check import normalize_phone_digits

        self.number = normalize_phone_digits(self.number) or self.number
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f"{self.number} ({self.get_kind_display()}) {self.label}".strip()


#: Stored files under this prefix are removed by the bucket itself a week
#: after upload (a lifecycle rule on the prefix, docs/file-uploads.md), so
#: only a file the app can build again goes here, and every reader must
#: cope with one that is gone.
EXPIRING_PREFIX = "expiring/"


def expiring_fax_document_path(instance: typing.Any, filename: str) -> str:
    """A fax's PDF: FaxesToSend.get_fax_document rebuilds one that is gone.

    Except a direct fax's (FaxesToSend.direct): that PDF is the person's
    upload, the only copy, with no letter to rebuild it from, so it is kept
    out of EXPIRING_PREFIX like any other upload. Its follow-up link can
    re-send it for FAX_RESEND_WINDOW, well past the prefix's week."""
    if getattr(instance, "direct", False):
        return f"faxes/direct/{filename}"
    return f"{EXPIRING_PREFIX}faxes/{filename}"


def appeal_document_path(instance: typing.Any, filename: str) -> str:
    """Where an appeal's assembled PDF is kept.

    A professional's appeal keeps its PDF: it was built with the practice's
    cover and choices, which the rows do not record, so it could not be
    built again. Anyone else's goes under EXPIRING_PREFIX: its fax rebuilds
    it from the letter (FaxesToSend.get_fax_document)."""
    if (
        instance.creating_professional_id
        or instance.primary_professional_id
        or instance.domain_id
    ):
        return filename
    return f"{EXPIRING_PREFIX}appeals/{filename}"


class FaxesToSend(ExportModelOperationsMixin("FaxesToSend"), models.Model):  # type: ignore
    """
    Queues faxes to be sent with appeal documents.
    Tracks payment status, sending attempts, and success/failure.
    Supports both encrypted and unencrypted document storage.
    """

    fax_id = models.AutoField(primary_key=True)
    hashed_email = models.CharField(max_length=300, primary_key=False)
    date = models.DateTimeField(auto_now=False, auto_now_add=True)
    # True once the person asks to send, paid or not (paying is optional);
    # the staff fax queue reads it as "asked to send".
    paid = models.BooleanField()
    email = models.CharField(max_length=300)
    name = models.CharField(max_length=300, null=True, blank=True)
    appeal_text = models.TextField()
    pmids = models.JSONField(null=True, blank=True)
    health_history = models.TextField(null=True, blank=True)
    combined_document = models.FileField(
        null=True, storage=settings.COMBINED_STORAGE, blank=True
    )
    combined_document_enc = EncryptedFileField(
        null=True,
        storage=settings.COMBINED_STORAGE,
        blank=True,
        upload_to=expiring_fax_document_path,
    )
    uuid = models.CharField(max_length=300, default=uuid.uuid4, editable=False)
    sent = models.BooleanField(default=False)
    attempting_to_send_as_of = models.DateTimeField(
        auto_now=False, auto_now_add=False, null=True, blank=True
    )
    fax_success = models.BooleanField(default=False)
    denial_id = models.ForeignKey("Denial", on_delete=models.CASCADE, null=True)
    destination = models.CharField(max_length=20, null=True)
    should_send = models.BooleanField(default=False)
    # Set True once the document has been handed to the fax vendor successfully.
    # Idempotency guard so a retried send (e.g. Temporal's at-least-once activity
    # execution) never faxes the recipient twice.
    vendor_send_completed = models.BooleanField(default=False)
    # Set once, ever, by finalize_fax when the lifetime counters count this
    # row's first attempt and first confirmed delivery (lifetime_counters.py).
    # `sent` and `fax_success` describe the LATEST attempt and are reset by a
    # resend; these two are never reset, so a resend cannot count again.
    # editable=False keeps them off every ModelForm, the admin included.
    attempt_counted = models.BooleanField(
        default=False, db_default=False, editable=False
    )
    delivery_counted = models.BooleanField(
        default=False, db_default=False, editable=False
    )
    # How many times the follow-up link has re-sent this fax to each number,
    # keyed by the number's digits (SendFaxHelper.resend_number_key). The
    # link stops re-sending to a number after MAX_RESENDS_PER_NUMBER. Null
    # means none yet. Staff can clear it here to let the link try again.
    resends_by_number = models.JSONField(null=True, blank=True)
    # Professional we may use different backends.
    professional = models.BooleanField(default=False)
    # Sent from the direct fax page (fax_views.DirectFaxView): a PDF the
    # person uploaded, with no denial or appeal behind it. The uploaded PDF
    # in combined_document_enc is the whole document, so there is nothing to
    # rebuild it from, and precheck sends it with no denial.
    direct = models.BooleanField(default=False, db_default=False)
    for_appeal = models.ForeignKey(
        "Appeal", on_delete=models.SET_NULL, null=True, blank=True
    )
    # Why the latest attempt failed, as best the fax backends could tell
    # (fax_status.FAILURE_*; None when it went through or nothing was
    # recognised), and the backend's own words for it, for support.
    # Written by fax_send_core.send_fax_via_vendor, read by finalize_fax.
    failure_reason = models.CharField(max_length=40, null=True, blank=True)
    failure_detail = models.TextField(null=True, blank=True)

    def _get_filename(self) -> str:
        if self.combined_document:
            return self.combined_document.name  # type: ignore
        elif self.combined_document_enc:
            return self.combined_document_enc.name  # type: ignore
        else:
            raise MissingDocumentError("No file found (encrypted or unencrypted)")

    def get_temporary_document_path(self):
        """
        Create temporary file with fax document contents.

        Returns:
            str: Path to temporary file (caller responsible for cleanup)

        Raises:
            Exception: If document cannot be retrieved or regenerated
        """
        contents = self.get_fax_document(return_encrypted=False)
        with tempfile.NamedTemporaryFile(suffix=".pdf", mode="w+b", delete=False) as f:
            f.write(contents)
            f.flush()
            f.close()
            os.sync()
            return f.name

    def _validate_regeneration_requirements(self) -> None:
        """
        Validate that all required data is present for document regeneration.

        Raises:
            MissingRequiredDataError: If appeal_text or denial_id is missing
        """
        if not self.appeal_text:
            error_msg = f"Cannot regenerate fax {self.fax_id}: missing appeal_text"
            logger.error(error_msg)
            raise MissingRequiredDataError(error_msg)

        if not self.denial_id:
            error_msg = f"Cannot regenerate fax {self.fax_id}: missing denial_id"
            logger.error(error_msg)
            raise MissingRequiredDataError(error_msg)

    def _gather_appeal_parameters(self) -> dict:
        """
        Gather all parameters needed for PDF generation from stored data.

        Returns:
            dict: Parameters for _assemble_appeal_pdf()
        """
        denial = self.denial_id
        assert denial is not None  # Validated in _validate_regeneration_requirements()
        logger.debug(f"Using denial {denial.denial_id} for regeneration")

        # Get patient name from FaxesToSend or fallback
        patient_name = self.name or "Patient"

        # Get insurance company
        insurance_company = denial.insurance_company or "Insurance Company"

        # Get claim ID
        claim_id = denial.claim_id

        # Get fax number
        fax_phone = self.destination or denial.appeal_fax_number or ""

        # Get professional info if available
        professional_name = None
        professional_fax_number = None
        professional = denial.primary_professional or denial.creating_professional
        if professional:
            professional_name = professional.get_display_name()
            professional_fax_number = professional.fax_number
            logger.debug(f"Using professional {professional.pk}")

        # Parse PubMed IDs
        pubmed_ids_parsed = None
        if self.pmids:
            if isinstance(self.pmids, list):
                pubmed_ids_parsed = self.pmids
            else:
                # Non-list format - log and skip
                logger.debug(
                    f"PubMed IDs in unexpected format: {type(self.pmids)}, skipping"
                )

        return {
            "insurance_company": insurance_company,
            "fax_phone": fax_phone,
            "completed_appeal_text": self.appeal_text,
            "company_name": FHI_COMPANY_NAME,
            "patient_name": patient_name,
            "claim_id": claim_id,
            "include_cover": True,
            "health_history": self.health_history,
            "patient_address": None,
            "patient_fax": None,
            "company_phone_number": FHI_PHONE_NUMBER,
            "company_fax_number": FHI_FAX_NUMBER,
            "professional_fax_number": professional_fax_number,
            "professional_name": professional_name,
            "pubmed_ids_parsed": pubmed_ids_parsed,
        }

    def _generate_pdf_document(self, parameters: dict) -> bytes:
        """
        Generate PDF document using AppealAssemblyHelper.

        Args:
            parameters: Dict of parameters for _assemble_appeal_pdf()

        Returns:
            bytes: The generated PDF

        Raises:
            DocumentRegenerationError: If PDF generation fails
        """
        # Import here to avoid circular imports
        from fighthealthinsurance.common_view_logic import AppealAssemblyHelper

        # Create AppealAssemblyHelper and generate PDF
        try:
            # The PDF holds the letter, so it is read here and never left on disk.
            with tempfile.TemporaryDirectory(prefix="regenerated_fax") as workdir:
                target_path = os.path.join(workdir, "regenerated_fax.pdf")
                logger.debug(f"Target file: {target_path}")
                helper = AppealAssemblyHelper()
                result_path: str = helper._assemble_appeal_pdf(
                    **parameters,
                    target=target_path,
                )

                if not result_path or not os.path.exists(result_path):
                    raise DocumentRegenerationError(
                        f"PDF generation failed: no file created"
                    )

                logger.debug(f"Successfully regenerated document at {result_path}")
                with open(result_path, "rb") as f:
                    return f.read()

        except DocumentRegenerationError:
            # Re-raise our own exceptions
            raise
        except Exception as e:
            logger.opt(exception=True).error(
                f"Failed to regenerate document for fax {self.fax_id}: {e}"
            )
            raise DocumentRegenerationError(
                f"Failed to regenerate document for fax {self.fax_id}: {e}"
            ) from e

    def _regenerate_document_from_appeal_data(self) -> bytes:
        """
        Regenerate fax document from stored appeal data.

        Returns:
            bytes: The regenerated PDF

        Raises:
            MissingRequiredDataError: If required data is missing
            DocumentRegenerationError: If PDF generation fails
        """
        logger.debug(f"Regenerating document for fax {self.fax_id}")

        # Validate required data
        self._validate_regeneration_requirements()

        # Gather parameters for PDF generation
        parameters = self._gather_appeal_parameters()

        # Generate the PDF
        return self._generate_pdf_document(parameters)

    def _format_document_output(
        self, decrypted_bytes: bytes, return_encrypted: bool
    ) -> bytes:
        """
        Format document bytes according to requested encryption state.

        Args:
            decrypted_bytes: Decrypted document bytes
            return_encrypted: If True, encrypt the bytes before returning

        Returns:
            bytes: Document in requested format (encrypted or decrypted)
        """
        if return_encrypted:
            encrypted: bytes = Cryptographer.encrypted(decrypted_bytes)
            return encrypted
        return decrypted_bytes

    def _read_and_decrypt_file(
        self, file_field, field_name: str
    ) -> typing.Optional[bytes]:
        """
        Helper to read and decrypt a file field.

        Args:
            file_field: Django FileField or EncryptedFileField
            field_name: Name of the field for logging

        Returns:
            Decrypted bytes if successful, None if field is empty or decryption fails
        """
        try:
            with file_field.open() as file:
                encrypted_bytes: bytes = file.read()
                if not encrypted_bytes:
                    return None

                # Try to decrypt (EncryptedFileField stores encrypted data)
                try:
                    decrypted_bytes: bytes = Cryptographer.decrypted(encrypted_bytes)
                    logger.debug(
                        f"Successfully read and decrypted {field_name} for fax {self.fax_id}"
                    )
                    return decrypted_bytes
                except Exception as decrypt_error:
                    # Decryption failed - treat as corrupted/missing
                    logger.opt(exception=True).warning(
                        f"Decryption failed for {field_name} on fax {self.fax_id}: {decrypt_error}. "
                        f"Document may be corrupted. Will attempt regeneration."
                    )
                    return None
        except Exception as e:
            logger.opt(exception=True).debug(
                f"Error reading {field_name} for fax {self.fax_id}: {e}"
            )
            return None

    def get_fax_document(
        self, return_encrypted: bool = False, keep_rebuilt: bool = True
    ) -> bytes:
        """
        Get fax document bytes, regenerating from appeal data if necessary.

        This method provides resilient access to fax documents by trying multiple
        sources in order:
        1. Primary storage (combined_document_enc) - decrypts if successful
        2. Alternate storage (combined_document) - unencrypted format
        3. Related Appeal.document_enc - decrypts if successful
        4. Regeneration from stored appeal data - creates new PDF

        If any decryption fails (corrupted data), we treat it as missing and regenerate.

        Args:
            return_encrypted: If False (default), returns decrypted bytes ready for faxing.
                            If True, returns encrypted bytes suitable for storage.
            keep_rebuilt: If True (default), a rebuilt document is stored on
                            this fax under a new name. A reader that must not
                            change the fax (the appeal download) passes False.

        Returns:
            bytes: Document content in requested format (encrypted or decrypted)

        Raises:
            MissingRequiredDataError: If required data for regeneration is missing
                                     (appeal_text, denial_id)
            DocumentRegenerationError: If PDF generation fails
            MissingDocumentError: If document cannot be found in any source and
                                 regeneration fails for other reasons

        Examples:
            # Get decrypted document for sending fax (most common use case)
            pdf_bytes = fax.get_fax_document()

            # Get encrypted document for storage operations
            encrypted_bytes = fax.get_fax_document(return_encrypted=True)
        """
        # Try primary storage: combined_document_enc (encrypted)
        if self.combined_document_enc:
            decrypted_bytes = self._read_and_decrypt_file(
                self.combined_document_enc, "combined_document_enc"
            )
            if decrypted_bytes:
                return self._format_document_output(decrypted_bytes, return_encrypted)

        # Try alternate storage: combined_document (unencrypted)
        if self.combined_document:
            try:
                logger.debug(f"Reading unencrypted document for fax {self.fax_id}")
                with self.combined_document.open() as file:
                    unencrypted_bytes: bytes = file.read()
                    if unencrypted_bytes:
                        logger.debug(
                            f"Successfully read unencrypted document for fax {self.fax_id}"
                        )
                        return self._format_document_output(
                            unencrypted_bytes, return_encrypted
                        )
            except Exception as e:
                logger.opt(exception=True).debug(
                    f"Error reading unencrypted document for fax {self.fax_id}: {e}"
                )

        # Try Appeal fallback: for_appeal.document_enc
        if self.for_appeal and self.for_appeal.document_enc:
            logger.warning(
                f"Fax {self.fax_id} document missing, trying Appeal {self.for_appeal.uuid} document"
            )
            decrypted_bytes = self._read_and_decrypt_file(
                self.for_appeal.document_enc,
                f"Appeal {self.for_appeal.uuid} document_enc",
            )
            if decrypted_bytes:
                return self._format_document_output(decrypted_bytes, return_encrypted)

        # Last resort: Regenerate from stored appeal data
        logger.warning(
            f"All document sources missing or corrupted for fax {self.fax_id}, regenerating from appeal data"
        )

        try:
            regenerated_bytes = self._regenerate_document_from_appeal_data()
            if not keep_rebuilt:
                return self._format_document_output(regenerated_bytes, return_encrypted)

            # Save regenerated document to database (field handles encryption automatically)
            logger.info(f"Saving regenerated document for fax {self.fax_id}")
            from django.core.files.base import ContentFile

            self.combined_document_enc.save(
                f"fax_{self.fax_id}_regenerated.pdf",
                ContentFile(
                    regenerated_bytes
                ),  # Pass unencrypted, field encrypts automatically
                save=False,
            )
            # Only this field, so a claim another sender took isn't undone.
            self.save(update_fields=["combined_document_enc"])

            # Return in requested format
            return self._format_document_output(regenerated_bytes, return_encrypted)

        except (MissingRequiredDataError, DocumentRegenerationError):
            # Re-raise our own specific exceptions
            raise
        except Exception as e:
            logger.opt(exception=True).error(
                f"Failed to regenerate document for fax {self.fax_id}: {e}"
            )
            raise MissingDocumentError(
                f"Cannot retrieve or regenerate fax document: {e}"
            ) from e

    class Meta:
        indexes = [
            models.Index(fields=["hashed_email"], name="fax_hashed_email_idx"),
        ]

    def __str__(self):
        return f"{self.fax_id} -- {self.email} -- {self.paid} -- {self.fax_success} -- {self.name}"

    LIFETIME_MARKERS = ("attempt_counted", "delivery_counted")

    def save(self, *args: typing.Any, **kwargs: typing.Any) -> None:
        # attempt_counted / delivery_counted are owned by finalize_fax and
        # set with direct UPDATEs. A full save of an instance loaded before
        # that (resend, precheck, remote_send_fax, admin) must not write the
        # stale False back, or the next finalize counts the fax again
        # (review). Existing rows saved without update_fields get one that
        # excludes the markers and deferred fields, as Denial.save does.
        if (
            kwargs.get("update_fields") is None
            and self.pk is not None
            and not self._state.adding
            and not kwargs.get("force_insert")
        ):
            deferred = self.get_deferred_fields()
            kwargs["update_fields"] = [
                f.name
                for f in self._meta.concrete_fields
                if not f.primary_key
                and f.name not in self.LIFETIME_MARKERS
                and f.attname not in deferred
            ]
        super().save(*args, **kwargs)


class DenialTypesRelation(models.Model):
    """Many-to-many through table linking denials to their denial types with source tracking."""

    denial = models.ForeignKey("Denial", on_delete=models.CASCADE)
    denial_type = models.ForeignKey(DenialTypes, on_delete=models.CASCADE)
    src = models.ForeignKey(DataSource, on_delete=models.SET_NULL, null=True)


class PlanTypesRelation(models.Model):
    """Many-to-many through table linking denials to their plan types with source tracking."""

    denial = models.ForeignKey("Denial", on_delete=models.CASCADE)
    plan_type = models.ForeignKey(PlanType, on_delete=models.CASCADE)
    src = models.ForeignKey(DataSource, on_delete=models.SET_NULL, null=True)


class PlanSourceRelation(models.Model):
    """Many-to-many through table linking denials to their plan sources with source tracking."""

    denial = models.ForeignKey("Denial", on_delete=models.CASCADE)
    plan_source = models.ForeignKey(PlanSource, on_delete=models.CASCADE)
    src = models.ForeignKey(DataSource, on_delete=models.SET_NULL, null=True)


class Denial(OutcomeFieldsMixin, ExportModelOperationsMixin("Denial"), models.Model):  # type: ignore
    """
    Core model representing an insurance denial submitted by a user.
    Stores denial text, extracted entities (procedure, diagnosis), user information,
    and links to generated appeals, PubMed references, and professional associations.
    Supports access control filtering for patients, professionals, and domain admins.
    """

    denial_id = models.AutoField(primary_key=True, null=False)
    uuid = models.CharField(max_length=300, default=uuid.uuid4, editable=False)
    hashed_email = models.CharField(max_length=300, primary_key=False)
    # Set on every denial of a person the moment their first generated draft
    # is counted in LifetimeCounters.people_with_draft (lifetime_counters.py).
    # Lives on rows that already carry the hash and go with them on deletion,
    # so no separate identifier is retained; a person who deletes and returns
    # starts unflagged and is counted again.
    person_counted = models.BooleanField(
        default=False, db_default=False, editable=False
    )
    denial_text = models.TextField(primary_key=False)
    date_of_service_text = models.TextField(primary_key=False, null=True, blank=True)
    denial_type_text = models.TextField(max_length=200, null=True, blank=True)
    date = models.DateField(auto_now=False, auto_now_add=True)
    denial_type = models.ManyToManyField(DenialTypes, through=DenialTypesRelation)
    plan_type = models.ManyToManyField(PlanType, through=PlanTypesRelation)
    plan_source = models.ManyToManyField(PlanSource, through=PlanSourceRelation)
    employer_name = models.CharField(max_length=300, null=True, blank=True)
    # Whether the person has health insurance besides the plan that denied
    # this, as they answered on the review page: one of OTHER_INSURANCE_*,
    # or "" when they did not say. Another plan may pay what this one won't.
    other_insurance = models.CharField(
        max_length=8, blank=True, default="", db_default=""
    )
    # Where that other insurance comes from, and the company, when they said.
    other_plan_source = models.ForeignKey(
        PlanSource,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    other_insurance_company = models.CharField(max_length=300, null=True, blank=True)
    regulator = models.ForeignKey(
        Regulator, null=True, on_delete=models.SET_NULL, blank=True
    )
    urgent = models.BooleanField(default=False)
    pre_service = models.BooleanField(default=False)
    denial_date = models.DateField(auto_now=False, null=True, blank=True)
    insurance_company = models.CharField(max_length=300, null=True, blank=True)
    # Structured insurance company reference (optional, text field kept for backward compatibility)
    insurance_company_obj = models.ForeignKey(
        InsuranceCompany,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="denials",
        help_text="Structured reference to insurance company",
    )
    # Structured insurance plan reference (optional, allows state-specific plans like Medicaid CA vs NY)
    insurance_plan_obj = models.ForeignKey(
        InsurancePlan,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="denials",
        help_text="Specific insurance plan (e.g., Anthem Medicaid California)",
    )
    claim_id = models.CharField(max_length=300, null=True, blank=True)
    procedure = models.CharField(max_length=300, null=True, blank=True)
    diagnosis = models.CharField(max_length=300, null=True, blank=True)
    # Keep track of if the async thread finished extracting procedure and diagnosis.
    # None: the letter replaced one that was read and has not been read itself
    # (DenialCreatorHelper._invalidate_denial_text_artifacts); extract_entity
    # reads it even where the person typed a procedure or diagnosis.
    extract_procedure_diagnosis_finished = models.BooleanField(
        default=False, null=True, blank=True
    )
    # Number of times procedure/diagnosis extraction has been attempted.
    # extract_entity gates re-entry on this so a persistent extraction
    # failure (LLM down, malformed denial) doesn't allow unbounded
    # re-runs across WebSocket reconnects. Incremented atomically via F()
    # in the exception path of extract_set_denial_and_diagnosis.
    extract_attempts = models.PositiveSmallIntegerField(default=0)
    appeal_text = models.TextField(null=True, blank=True)
    raw_email = models.TextField(max_length=300, null=True, blank=True)
    created = models.DateTimeField(db_default=Now(), null=True)
    use_external = models.BooleanField(default=True)
    # Where the denial came from: the site, or an AI assistant through the
    # MCP server. Model spend for it is counted per channel (ml/spend.py).
    channel = models.CharField(
        max_length=16,
        choices=[("site", "Site"), ("assistant", "AI assistant")],
        default="site",
        db_default="site",
    )
    # Triage from ml/denial_triage.py (TypeSafe System One): the stated denial
    # reason, the kind of plan, pre-service and urgency probabilities, and the
    # appeal deadline the letter names. Every value carries the model's
    # confidence and consumers threshold on it; nothing here is shown to a
    # reader as fact. Null until triaged; triage only runs with the user's
    # external-model consent (use_external) and fails closed.
    triage_category = models.CharField(max_length=40, null=True, blank=True)
    triage_category_confidence = models.FloatField(null=True, blank=True)
    triage_regulation = models.CharField(max_length=24, null=True, blank=True)
    triage_regulation_confidence = models.FloatField(null=True, blank=True)
    triage_pre_service = models.FloatField(null=True, blank=True)
    triage_urgent = models.FloatField(null=True, blank=True)
    # Probability the letter is the insurer's final word after the internal
    # appeals, so a regulator should hear about it now (null on a triage
    # stored before the question was asked).
    triage_regulator = models.FloatField(null=True, blank=True)
    appeal_deadline = models.DateField(null=True, blank=True)
    appeal_deadline_label = models.CharField(max_length=32, null=True, blank=True)
    appeal_deadline_confidence = models.FloatField(null=True, blank=True)
    triage_source = models.CharField(max_length=80, null=True, blank=True)
    # Hash of the denial text the triage was computed from: a result that
    # lands after the letter was replaced is recognisable as stale.
    triage_text_hash = models.CharField(max_length=16, null=True, blank=True)
    triaged_at = models.DateTimeField(null=True, blank=True)
    # A staff member's verdict on the triage's deadline ("correct" or
    # "wrong", from the admin's actions), cleared with the triage it judged.
    # The tally decides when readers may be told the deadline
    # (TYPESAFE_DEADLINE_SHOW_ENABLED).
    appeal_deadline_check = models.CharField(max_length=8, null=True, blank=True)
    health_history = models.TextField(null=True, blank=True)
    qa_context = models.TextField(null=True, blank=True)
    plan_context = models.TextField(null=True, blank=True)
    semi_sekret = models.CharField(max_length=256, default=sekret_gen)
    plan_id = models.CharField(max_length=200, null=True, blank=True)
    state = models.CharField(max_length=4, null=True, blank=True)
    appeal_result = models.CharField(max_length=200, null=True, blank=True)
    # The most definite outcome reported for this denial so far, from the
    # follow-up form or a professional's record of its appeal (see
    # AppealOutcome.supersedes), and when it was reported. The insurer's
    # answer to the letter in the denial's chosen ProposedAppeal: what the
    # outcome-by-letter numbers read. Not indexed: adding an index would scan
    # this large table while the migration holds its lock.
    appeal_outcome = models.CharField(
        max_length=16, choices=AppealOutcome.choices, null=True, blank=True
    )
    appeal_outcome_at = models.DateTimeField(null=True, blank=True)
    # Written by record_outcome; a stale copy's full save leaves them alone.
    outcome_fields = ("appeal_result", "appeal_outcome", "appeal_outcome_at")
    last_interaction = models.DateTimeField(auto_now=True)
    follow_up_semi_sekret = models.CharField(max_length=256, default=sekret_gen)
    references = models.TextField(null=True, blank=True)
    reference_summary = models.TextField(null=True, blank=True)
    appeal_fax_number = models.CharField(max_length=40, null=True, blank=True)
    your_state = models.CharField(max_length=40, null=True, blank=True)
    creating_professional = models.ForeignKey(
        ProfessionalUser,
        null=True,
        on_delete=models.SET_NULL,
        related_name="denials_created",
        blank=True,
    )
    primary_professional = models.ForeignKey(
        ProfessionalUser,
        null=True,
        on_delete=models.SET_NULL,
        related_name="denials_primary",
        blank=True,
    )
    patient_user = models.ForeignKey(
        PatientUser, null=True, on_delete=models.SET_NULL, blank=True
    )
    domain = models.ForeignKey(
        UserDomain, null=True, on_delete=models.SET_NULL, blank=True
    )
    patient_visible = models.BooleanField(default=True)
    # If the professional is the one submitting the appeal
    professional_to_finish = models.BooleanField(default=False)
    # Date of service can be many things which are not a simple date.
    date_of_service = models.CharField(
        null=True, max_length=300, default="", blank=True
    )
    # Provider in network
    provider_in_network = models.BooleanField(default=False, null=True)
    health_history_anonymized = models.BooleanField(default=True)
    single_case = models.BooleanField(default=False, null=True)
    # pubmed articles to be used to create the input context to the appeal
    pubmed_ids_json = models.JSONField(null=True, blank=True)
    pubmed_context = models.TextField(null=True, blank=True)
    # NICE (UK) syndication guidance context, treated as international clinical guidance
    nice_context = models.TextField(null=True, blank=True)
    # RAG-retrieved guideline excerpts (CPT/HCPCS/ICD-10 keyed). Cached so a
    # gen_attempts>=3 retry can fall back to the prior round's evidence
    # instead of dropping it on the floor when the RAG service is skipped.
    rag_context = models.TextField(null=True, blank=True)
    # IMR (Independent Medical Review) prior-decision excerpts. Same retry
    # semantics as rag_context — persist so retries don't lose it.
    imr_context = models.TextField(null=True, blank=True)
    generated_questions = models.JSONField(null=True, blank=True)
    # What generated_questions was generated for: a fingerprint of the
    # procedure and diagnosis at the time, so a run started for inputs the
    # person has since corrected cannot own the slot, and a set stored for
    # the current inputs is kept over a later duplicate (answers are filed
    # against it). Null on rows from before this column.
    generated_questions_for = models.CharField(max_length=64, null=True, blank=True)
    # The optional follow-up rounds asked after the questions page
    # (ml/followup_questions.py, which documents the shape): every check
    # made, the answers it read and the follow-ups it asked, for the
    # procedure and diagnosis it was made for. Null until the first check.
    followup_questions = models.JSONField(null=True, blank=True)
    # ML-generated citations for the appeal
    ml_citation_context = models.JSONField(null=True, blank=True)
    # ML-generated summary of relevant plan document sections
    plan_documents_summary = models.TextField(null=True, blank=True)
    # ML-generated condensed version of denial_text, cached and used as a
    # prompt substitute ONLY when the raw denial letter is very large (see
    # MLAppealContextHelper.maybe_summarize_denial_text). Null for normal
    # denials, where the full denial_text is preferred.
    denial_text_summary = models.TextField(null=True, blank=True)
    manual_deidentified_denial = models.TextField(
        primary_key=False, null=True, default=""
    )
    manual_deidentified_ocr_cleaned_denial = models.TextField(
        primary_key=False, null=True, default=""
    )
    manual_deidentified_appeal = models.TextField(
        primary_key=False, null=True, default=""
    )
    manual_searchterm = models.TextField(primary_key=False, null=True, default="")
    verified_procedure = models.TextField(primary_key=False, null=True, default="")
    verified_diagnosis = models.TextField(primary_key=False, null=True, default="")
    flag_for_exclude = models.BooleanField(default=False, null=True)
    # Whether the RAW health history is attached to the fax as its own
    # document. That is what this column has always driven, at
    # common_view_logic's _assemble_appeal_pdf, and it is off unless a caller
    # asks for it. It is deliberately NOT the answer to "may the letter use
    # my history": see health_history_consent below, which is a different
    # question with a different blast radius.
    include_provided_health_history_in_appeal = models.BooleanField(default=False)
    # The person's answer to "may we use this in the letter", asked on the
    # health history page. NULL means nobody has ever asked, which is every
    # row written before that question existed; those keep the behaviour they
    # were created under. False only ever means somebody was asked and said
    # no, so nothing has to guess whether a stored value was a decision.
    health_history_consent = models.BooleanField(null=True, default=None)
    # Used to mark claims related to dental services
    dental_claim = models.BooleanField(default=False)
    # Used to mark claims not related to human patients (e.g., pet insurance)
    not_human_claim = models.BooleanField(default=False)
    # Marks this denial as a unique claim example for training or reference
    unique_claim = models.BooleanField(default=False)
    # Marks this denial as a good example for training or reference
    disability_claim = models.BooleanField(default=False)
    good_appeal_example = models.BooleanField(default=False)
    candidate_procedure = models.CharField(max_length=300, null=True, blank=True)
    candidate_diagnosis = models.CharField(max_length=300, null=True, blank=True)
    # procedure and diagnosis as comparison keys, for grouping denials that
    # spell the same thing differently. Written only by the normalization
    # backfill (denied_item_normalization.py), so they are as of its last run:
    # null on a newer row, and behind on one edited since. Never shown to the
    # person or used in a letter; those read what they typed.
    normalized_procedure = models.CharField(
        max_length=300, null=True, blank=True, editable=False
    )
    normalized_diagnosis = models.CharField(
        max_length=300, null=True, blank=True, editable=False
    )
    # The review-page fields the person emptied for the letter on the row,
    # each between spaces (find_next_steps), so extraction leaves them empty.
    review_cleared = models.CharField(
        max_length=300,
        null=True,
        blank=True,
        default="",
        db_default="",
        editable=False,
    )
    candidate_generated_questions = models.JSONField(null=True, blank=True)
    candidate_ml_citation_context = models.JSONField(null=True, blank=True)
    # Speculative/pre-warmed condensed denial_text produced by the background
    # precompute at denial-creation time (internal-model-only). Kept separate
    # from denial_text_summary so it never clobbers a summary the live flow may
    # compute for itself; maybe_summarize_denial_text promotes it into
    # denial_text_summary on first use. Null for normal-sized denials.
    candidate_denial_text_summary = models.TextField(null=True, blank=True)
    gen_attempts = models.IntegerField(null=True, default=0)
    # Track which microsite the user came from (if any)
    microsite_slug = models.CharField(
        max_length=100, null=True, blank=True, db_index=True
    )
    # Track where the user heard about the service
    referral_source = models.CharField(max_length=300, null=True, blank=True)
    referral_source_details = models.TextField(null=True, blank=True)

    # Usage tracking fields (privacy-aware)
    # user_agent is always tracked (not privacy-sensitive)
    user_agent = models.TextField(blank=True, default="")
    # ASN provides privacy-preserving geolocation (network-level, not individual)
    asn = models.CharField(max_length=50, blank=True, default="")
    asn_name = models.CharField(max_length=200, blank=True, default="")
    # IP address only stored for professional users (privacy-sensitive).
    # Free-form text rather than GenericIPAddressField: the value can be the
    # client-controlled X-Forwarded-For header (see audit.get_client_ip) and is
    # never validated, so a malformed/spoofed value must persist instead of
    # raising on write. Bounded to max_length when applied (TrackingInfo).
    ip_address = models.CharField(max_length=64, null=True, blank=True)

    # UCR (Usual & Customary Rate) fields.
    # service_zip stores only the first three digits of the zip. Procedure
    # codes are extracted from free-text via medical_code_extractor, so we
    # don't carry separate procedure_code/modifier columns on Denial.
    service_zip = models.CharField(max_length=5, blank=True, default="")
    # Flat indexed timestamp so the refresh actor can find stale rows without
    # scanning JSONField paths. NULL means "needs enrichment".
    ucr_refreshed_at = models.DateTimeField(null=True, blank=True, db_index=True)
    # Durable pointer to the active UCRLookup snapshot — preserved by retention
    # pruning regardless of age. related_name="+" because we don't need a
    # reverse accessor; UCRLookup.denial already gives us the audit trail.
    latest_ucr_lookup = models.ForeignKey(
        "UCRLookup",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    ucr_context = models.JSONField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["hashed_email"], name="denial_hashed_email_idx"),
            models.Index(fields=["created"], name="denial_created_idx"),
        ]

    def save(self, *args: typing.Any, **kwargs: typing.Any) -> None:
        # Defensive guard: latest_ucr_lookup must point at a UCRLookup whose
        # own denial FK matches this row. Without this, a bad assignment could
        # surface another denial's snapshot/context to UCREnrichmentHelper.
        # Skip the lookup query when this field isn't being touched.
        update_fields = kwargs.get("update_fields")
        inserting = self._state.adding or bool(kwargs.get("force_insert"))
        if update_fields is None and self.pk is not None and not inserting:
            # person_counted is owned by lifetime_counters and flipped with a
            # direct UPDATE: a full save of an instance loaded before that
            # flip must not write the stale False back (review). Existing
            # rows saved without update_fields get one that excludes it, and
            # excludes deferred fields the way Django itself would, and the
            # outcome fields this copy did not change (OutcomeFieldsMixin).
            kwargs["update_fields"] = [
                name
                for name in self.full_save_update_fields(kwargs) or []
                if name
                not in (
                    "person_counted",
                    # Owned by the normalization backfill, which writes them
                    # with a direct UPDATE too.
                    "normalized_procedure",
                    "normalized_diagnosis",
                )
            ]
            update_fields = kwargs["update_fields"]
        check_lookup = update_fields is None or "latest_ucr_lookup" in update_fields
        if check_lookup and self.latest_ucr_lookup_id:
            owner_denial_id = (
                UCRLookup.objects.filter(pk=self.latest_ucr_lookup_id)
                .values_list("denial_id", flat=True)
                .first()
            )
            if owner_denial_id not in (None, self.denial_id):
                raise ValueError(
                    "latest_ucr_lookup must reference a UCRLookup owned by "
                    "this denial (got UCRLookup.denial_id={!r}, expected {!r})".format(
                        owner_denial_id, self.denial_id
                    )
                )
        if not (inserting or "hashed_email" in (update_fields or ())):
            super().save(*args, **kwargs)
            return
        # person_counted bookkeeping (lifetime_counters): the hash is the
        # person, so a new row, or a row whose hash changes, adopts the
        # counted state of the person it now belongs to. Whether the hash
        # changes is decided against the ROW, locked, never against what
        # this instance remembers: a stale instance re-saving a move that
        # already happened is not a move (review). The person's lock comes
        # first, before any row lock, the same order the first-draft count
        # uses, so the writers for one person serialize without a cycle.
        from fighthealthinsurance.lifetime_counters import person_lock

        with transaction.atomic():
            if self.hashed_email:  # no person, nothing to serialize with
                person_lock(self.hashed_email)
            if inserting:
                moved = True
            else:
                persisted = (
                    Denial.objects.select_for_update(of=("self",))
                    .filter(pk=self.pk)
                    .values_list("hashed_email", flat=True)
                    .first()
                )
                moved = persisted is not None and persisted != self.hashed_email
            if moved:
                counted = Denial.objects.filter(
                    hashed_email=self.hashed_email, person_counted=True
                )
                if self.pk is not None:
                    counted = counted.exclude(pk=self.pk)
                self.person_counted = bool(self.hashed_email) and counted.exists()
                if update_fields is not None and "person_counted" not in update_fields:
                    kwargs["update_fields"] = [*update_fields, "person_counted"]
            super().save(*args, **kwargs)

    @classmethod
    def filter_to_allowed_denials(cls, current_user: User):
        if current_user.is_superuser or current_user.is_staff:
            return Denial.objects.all()

        query_set = Denial.objects.none()

        # Patients can view their own appeals
        try:
            patient_user = PatientUser.objects.get(user=current_user, active=True)
            if patient_user and patient_user.active:
                query_set |= Denial.objects.filter(
                    patient_user=patient_user,
                    patient_visible=True,
                )
        except PatientUser.DoesNotExist:
            pass

        # Providers can view appeals they created or were added to as a provider
        # or are a domain admin in.
        try:
            # Appeals they created
            professional_user = ProfessionalUser.objects.get(
                user=current_user, active=True
            )
            query_set |= Denial.objects.filter(primary_professional=professional_user)
            query_set |= Denial.objects.filter(creating_professional=professional_user)
            # Denials they were added to as secondary professional
            additional_denial_ids = SecondaryDenialProfessionalRelation.objects.filter(
                professional=professional_user
            ).values_list("denial_id", flat=True)
            query_set |= Denial.objects.filter(pk__in=additional_denial_ids)
            # Practice/UserDomain admins can view all appeals in their practice
            try:
                user_admin_domains = professional_user.admin_domains()
                query_set |= Denial.objects.filter(domain__in=user_admin_domains)
            except ProfessionalDomainRelation.DoesNotExist:
                pass
        except ProfessionalUser.DoesNotExist:
            pass
        return query_set

    def follow_up(self):
        return self.raw_email is not None and "@" in self.raw_email

    def chose_appeal(self):
        return self.appeal_text is not None and len(self.appeal_text) > 10

    def follow_up_path(self) -> str:
        """The path of this case's follow-up page, where the patient reports
        how the appeal went."""
        from django.urls import reverse

        return reverse(
            "followup",
            kwargs={
                "uuid": self.uuid,
                "hashed_email": self.hashed_email,
                "follow_up_semi_sekret": self.follow_up_semi_sekret,
            },
        )

    def appeal_finalized(self) -> bool:
        """Whether the appeal's result is in, so the case's pricing context
        (UCR) is kept as it was: any follow-up answer, as before outcomes
        were structured, or an outcome the insurer decided, which a
        professional records with no follow-up answer."""
        return (
            bool(self.appeal_result) or self.appeal_outcome in AppealOutcome.decided()
        )

    @staticmethod
    def appeal_unfinalized_q() -> Q:
        """The denials ``appeal_finalized`` is False for, as a filter."""
        unanswered = Q(appeal_result__isnull=True) | Q(appeal_result="")
        return unanswered & ~Q(appeal_outcome__in=AppealOutcome.decided())

    def record_outcome(
        self,
        outcome: typing.Optional[str],
        appeal_result: typing.Optional[str] = None,
    ) -> bool:
        """Store a reported appeal outcome unless the denial already has a
        more definite one (AppealOutcome.supersedes), and return whether it
        was stored. ``appeal_result`` is the follow-up form's answer as given,
        kept alongside when the outcome is stored.

        Either way the report counts as an interaction (``last_interaction``).
        The current outcome is read under a row lock, so two reports landing
        together cannot both read the old value and the less definite one win.
        Only these fields are written, so a copy of the denial read earlier
        cannot write stale values (a withdrawn email, say) back.
        """
        now = timezone.now()
        with transaction.atomic():
            current = (
                Denial.objects.select_for_update()
                .filter(pk=self.pk)
                .values_list("appeal_outcome", flat=True)
                .first()
            )
            fields: dict[str, typing.Any] = {"last_interaction": now}
            stored = AppealOutcome.supersedes(outcome, current)
            if stored:
                fields["appeal_outcome"] = outcome
                # The same result reported again keeps its first time, so a
                # letter picked in between is not taken for the one it is about.
                if outcome != current:
                    fields["appeal_outcome_at"] = now
                if appeal_result is not None:
                    fields["appeal_result"] = appeal_result
            Denial.objects.filter(pk=self.pk).update(**fields)
        for name, value in fields.items():
            setattr(self, name, value)
        self.note_outcome_fields_stored(fields)
        return stored

    def __str__(self):
        return f"{self.denial_id} -- {self.date} -- Follow Up: {self.follow_up()} -- Chose Appeal {self.chose_appeal()}"

    @staticmethod
    def get_hashed_email(email: str) -> str:
        encoded_email = email.encode("utf-8").lower()
        return hashlib.sha512(encoded_email).hexdigest()

    def cleared_on_review(self, field: str) -> bool:
        """Whether the person emptied ``field`` on the review page."""
        return field in (self.review_cleared or "").split()

    def value_or_candidate(self, field: str) -> typing.Optional[str]:
        """``field`` (procedure or diagnosis), or else what extraction read
        for it, unless the person emptied it on the review page."""
        value: typing.Optional[str] = getattr(self, field)
        if value or self.cleared_on_review(field):
            return value
        candidate: typing.Optional[str] = getattr(self, f"candidate_{field}")
        return candidate

    @staticmethod
    def not_cleared_on_review(field: str) -> Q:
        """Rows where the person has not emptied ``field`` on review."""
        return ~Q(review_cleared__contains=f" {field} ")


class DenialBullshitRating(models.Model):
    """How indefensible one of our internal models found a denial letter, for
    picking the ones worth asking the person's permission to share
    (ml/denial_bullshit.py, ``manage.py rate_bullshit_denials``).

    A lead for a staff member to read, not a finding. Goes with its denial."""

    class SharePermission(models.TextChoices):
        NOT_ASKED = "not_asked", "Not asked"
        ASKED = "asked", "Asked, no answer yet"
        GRANTED = "granted", "Said yes, without their name"
        DECLINED = "declined", "Said no"

    denial = models.OneToOneField(
        Denial, on_delete=models.CASCADE, related_name="bullshit_rating"
    )
    # 0 (a reasonable denial) to 100 (the most bullshit).
    score = models.PositiveSmallIntegerField(db_index=True)
    kind = models.CharField(max_length=32)
    reason = models.TextField(blank=True)
    # What the rating was made with and from: a rating by an older rubric, or
    # of a letter that has since been replaced, is stale.
    rubric_version = models.PositiveSmallIntegerField()
    text_hash = models.CharField(max_length=16)
    rated_at = models.DateTimeField(auto_now=True)
    # Kept by staff as they follow up; only a rating of a new letter resets it
    # (denial_bullshit.store).
    share_permission = models.CharField(
        max_length=16,
        choices=SharePermission.choices,
        default=SharePermission.NOT_ASKED,
    )

    def __str__(self) -> str:
        return f"Denial {self.denial_id}: {self.score}/100 ({self.kind})"


class DenialQA(models.Model):
    """
    Stores question-answer pairs for a denial.
    Used to capture additional context gathered during the appeal generation process.
    """

    id = models.AutoField(primary_key=True)
    denial = models.ForeignKey("Denial", on_delete=models.CASCADE)
    question = models.TextField(max_length=3000, primary_key=False)
    text_answer = models.TextField(max_length=3000, primary_key=False)
    bool_answer = models.BooleanField(default=False)


class ProposedAppeal(ExportModelOperationsMixin("ProposedAppeal"), models.Model):  # type: ignore
    """
    Stores AI-generated appeal letter proposals for users to review and select.
    Multiple proposals may be generated for a single denial.
    """

    appeal_text = models.TextField(max_length=3000000000, null=True, blank=True)
    for_denial = models.ForeignKey(
        Denial, on_delete=models.CASCADE, null=True, blank=True
    )
    chosen = models.BooleanField(default=False)
    editted = models.BooleanField(default=False)
    model_name = models.CharField(max_length=200, null=True, blank=True, db_index=True)
    # Tracks whether this appeal was synthesized from multiple drafts rather
    # than produced by a single model pass. Complements model_name so the
    # synthesis provenance survives independently of the model label.
    synthesized = models.BooleanField(default=False, db_index=True)
    # The context/shed level this appeal was generated at -- one of
    # context_utils.CONTEXT_LEVEL_* (full / tier1_shed / tier2_shed /
    # speculative / synthesized / template). Null for legacy rows. Indexed
    # because the model-usage dashboard and RL export group/filter on it to see
    # whether users choose full-context vs. shed vs. speculative appeals.
    context_level = models.CharField(
        max_length=32, null=True, blank=True, db_index=True
    )
    # True for bare denial-text-only appeals precomputed in the background the
    # instant denial text arrives (see SpeculativeAppealsActor) and held in
    # reserve. Excluded from the normal serving/synthesis/attribution queries
    # until promoted as a fallback when the live run underdelivers.
    speculative = models.BooleanField(default=False, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True, null=True, db_index=True)
    # sha256 of the whitespace-normalized, lowercased appeal text. With the
    # partial unique constraint below it makes duplicate-prevention a DATABASE
    # property: two writers racing (interactive vs journey, or a timed-out
    # activity racing its retry) physically cannot store the same draft twice.
    # Null for legacy rows and for rows whose save path predates the field.
    text_fingerprint = models.CharField(
        max_length=64, null=True, blank=True, db_index=True
    )
    # The state the reserve was written for. A held-back draft argues under
    # that state's law, so nothing serves it once the case names another
    # state. Null is a row from before this column: not known, not served.
    built_for_state = models.CharField(
        max_length=32, null=True, blank=True, db_index=True
    )
    # Criteria score from ml/letter_quality.py, used to ORDER drafts on the
    # page and to watch draft quality per backend on the staff dashboard.
    # quality_score is a 0..1 composite; grounding_score is the
    # no_invented_facts answer alone (0..2, an expected level so it can be
    # fractional), kept separate because a draft that
    # invents facts is demoted regardless of how well it reads. quality_scorer
    # names the scorer + question set so a re-tuned rubric never mixes scales.
    # Null for unscored rows: scoring is optional, fails closed, and only runs
    # when the user allowed external models.
    quality_score = models.FloatField(null=True, blank=True)
    grounding_score = models.FloatField(null=True, blank=True)
    quality_scorer = models.CharField(max_length=80, null=True, blank=True)
    quality_scored_at = models.DateTimeField(null=True, blank=True, db_index=True)
    # Chosen rows only: the ids of the drafts that were on screen when the
    # user picked (the browser reports them). The appeals page folds every
    # draft past its visible limit behind a button, so "generated for the
    # denial" is not "shown": counting the folded ones as presented deflated
    # the win rate of whatever landed fourth. Null for picks recorded before
    # this existed and for flows that cannot say (share, professional).
    presented_ids = models.JSONField(null=True, blank=True)
    # The appeal prompt version that wrote this draft, one of
    # ml/appeal_prompt_versions.PROMPT_V1 to PROMPT_V6, stamped
    # when a model writes a full letter and copied onto the chosen row. Null
    # for rows from before versioning and for drafts no letter prompt wrote:
    # templates, synthesized letters and medically-necessary templated
    # drafts. Not indexed: the staff page reads it by draft id, and adding an
    # index would mean a full scan of this large table while the migration
    # holds its lock.
    prompt_version = models.CharField(max_length=16, null=True, blank=True)
    # What the backend that wrote this draft was serving when it wrote it
    # (ml/serving_registry.py); for a synthesized letter, the backend whose
    # synthesis won. Null for templates, for drafts written before the
    # registry existed or before the first sweep, and whenever what the
    # backend serves is unknown.
    # No database index or constraint: it is provenance, read by id, and
    # either would mean a full scan of this large table when the column is
    # added.
    serving = models.ForeignKey(
        "ServingIdentity",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        db_index=False,
        db_constraint=False,
        related_name="+",
    )
    # Chosen rows written by the professional flow (assemble_appeal). That flow
    # keeps one pick per denial -- a re-assembly replaces the earlier pick --
    # and this marker is what limits the replacement to its own rows: nothing
    # else about a row says which flow wrote it, and a consumer, share-flow or
    # pre-existing pick on the same denial must never be deleted.
    professional_pick = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["for_denial", "text_fingerprint"],
                condition=models.Q(text_fingerprint__isnull=False),
                name="uniq_proposedappeal_fingerprint_per_denial",
            ),
        ]

    @classmethod
    def text_match_q(cls, text: typing.Optional[str]) -> Q:
        """Rows whose text is ``text``: by fingerprint when one can be computed
        (so CRLF, whitespace and case differences still match) or by the exact
        text. Shared by the pick recorder and the attribution backfill so the
        two cannot drift."""
        match = Q(appeal_text=text)
        fingerprint = cls.fingerprint(text)
        if fingerprint is not None:
            match |= Q(text_fingerprint=fingerprint)
        return match

    @staticmethod
    def fingerprint(text: typing.Optional[str]) -> typing.Optional[str]:
        """Normalized content fingerprint: case- and whitespace-insensitive,
        so trivial regeneration variants collide instead of duplicating."""
        if not text or not text.strip():
            return None
        normalized = " ".join(str(text).lower().split())
        return hashlib.sha256(normalized.encode()).hexdigest()

    # Sentinel: the row was loaded without appeal_text (deferred), so save()
    # cannot tell whether the text changed.
    _TEXT_UNLOADED = object()

    @classmethod
    def from_db(
        cls,
        db: typing.Any,
        field_names: typing.Any,
        values: typing.Any,
        **kwargs: typing.Any,
    ) -> "ProposedAppeal":
        instance = super().from_db(db, field_names, values, **kwargs)
        # Snapshot for save(): distinguishes a REAL text edit on a legacy
        # NULL-fingerprint row from an unrelated-field save (deferred
        # appeal_text is absent from __dict__ and stays unknown).
        instance._loaded_appeal_text = instance.__dict__.get(
            "appeal_text", cls._TEXT_UNLOADED
        )
        return instance

    def save(self, *args, **kwargs):
        # Every un-chosen row carries a content fingerprint that MATCHES its
        # current text, no matter which code path wrote it (live save_appeal,
        # speculative precompute, admin, tests) -- otherwise the unique
        # constraint above only protects the paths that remembered to set it,
        # and an edited row would keep a stale key (external review). The
        # cases:
        # - chosen rows: deliberate COPIES of the picked draft
        #   (mark_proposal_chosen); a fingerprint would collide with the
        #   original draft's row, so it is cleared.
        # - existing un-chosen rows already NULL (the backfill's
        #   known-legacy-duplicate marker): NULL is preserved for saves that
        #   do not change the text, so touching an unrelated field cannot
        #   trip the constraint against the row's fingerprinted twin -- but
        #   an ACTUAL text edit re-keys the row, because edited-to-unique
        #   content must rejoin the constraint and journey counting
        #   (external review).
        # - everything else: recomputed from the current text.
        update_fields = kwargs.get("update_fields")
        if update_fields is not None and not (
            {"appeal_text", "chosen"} & set(update_fields)
        ):
            # A partial save that persists neither source field must not
            # touch the fingerprint: hashing an in-memory text change that
            # is NOT being written would store a fingerprint for text the
            # row does not hold (review). Leave both the column and the
            # loaded-text baseline exactly as they are.
            super().save(*args, **kwargs)
            return
        if self.chosen:
            desired = None
        elif self.text_fingerprint is None and not self._state.adding:
            loaded = getattr(self, "_loaded_appeal_text", self._TEXT_UNLOADED)
            if loaded is not self._TEXT_UNLOADED:
                text_changed = self.appeal_text != loaded
            else:
                # Text state unknown (deferred load / detached instance):
                # trust an explicit update_fields declaration, else preserve.
                text_changed = update_fields is not None and "appeal_text" in set(
                    update_fields
                )
            desired = (
                ProposedAppeal.fingerprint(self.appeal_text) if text_changed else None
            )
        else:
            desired = ProposedAppeal.fingerprint(self.appeal_text)
        if desired != self.text_fingerprint:
            self.text_fingerprint = desired
            if update_fields is not None:
                # A partial save that changed appeal_text must persist the
                # re-key too, not just set it in memory.
                kwargs["update_fields"] = set(update_fields) | {"text_fingerprint"}
        super().save(*args, **kwargs)
        # The persisted text is now the comparison baseline for later saves.
        self._loaded_appeal_text = self.appeal_text

    def __str__(self):
        if self.appeal_text is not None:
            return f"{self.appeal_text[0:100]}"
        else:
            return f"{self.appeal_text}"

    @staticmethod
    def sole_draft_attribution(
        denial_id,
        before_id: typing.Optional[int] = None,
    ) -> typing.Optional[typing.Tuple[str, bool, typing.Optional[str]]]:
        """Return ``(model_name, synthesized, context_level)`` when every
        generated draft for the denial is attributed to exactly one model, else
        ``None``.

        The choose flow always picks (possibly after editing) one of the
        denial's presented drafts, so a pick can safely inherit the drafts'
        model when they all share one. Any draft with a NULL model_name makes
        the inference ambiguous (the pick could have come from it), so no
        attribution is returned in that case. A blank/whitespace model_name
        (the field is ``blank=True``) is treated as missing for the same
        reason. Used by mark_proposal_chosen as a fallback and by the
        attribution backfill; must never guess. ``before_id`` bounds the
        evidence to drafts stored before that row id (the backfill passes the
        pick's own id): a draft generated after the pick was not on the
        screen when the user chose, so it says nothing about the pick.

        ``context_level`` is inferred SEPARATELY and only when all drafts share
        exactly one level -- the model inference deliberately tolerates drafts
        at mixed shed tiers, so it stays out of the model group-by. Speculative
        rows are excluded: they are a held-back fallback, not a presented draft
        the user could have picked.
        """
        base_qs = ProposedAppeal.objects.filter(
            for_denial_id=denial_id, chosen=False, speculative=False
        )
        if before_id is not None:
            base_qs = base_qs.filter(id__lt=before_id)
        pairs = list(base_qs.values_list("model_name", "synthesized").distinct()[:2])
        if len(pairs) != 1:
            return None
        model_name, synthesized = pairs[0]
        if model_name is None or not model_name.strip():
            return None
        levels = list(base_qs.values_list("context_level", flat=True).distinct()[:2])
        context_level = levels[0] if len(levels) == 1 else None
        return (model_name, synthesized, context_level)


class AppealWordCounts(models.Model):
    """Word counts of one letter at one pick, for the staff word model
    (ml/appeal_words.py, which writes these and says what the bags are).

    Each pick has one ``sent`` row, the text the person took. A pick whose
    page reported its drafts also has a row for each draft shown. Rows go with
    the pick, and so with the case.
    """

    class Role(models.TextChoices):
        SENT = "sent", "Sent: the text the person took, edits included"
        PICKED = "picked", "Picked: the draft it came from, as generated"
        PASSED_OVER = "passed_over", "Passed over: on screen and not picked"

    id = models.BigAutoField(primary_key=True)
    pick = models.ForeignKey(
        ProposedAppeal, on_delete=models.CASCADE, related_name="word_counts"
    )
    role = models.CharField(max_length=12, choices=Role.choices)
    # The draft's ProposedAppeal id and its place on the page, from 0. Null on
    # the ``sent`` row.
    proposal_id = models.IntegerField(null=True, blank=True)
    position = models.PositiveSmallIntegerField(null=True, blank=True)
    new_words = models.JSONField(default=dict)
    matching_words = models.JSONField(default=dict)
    tokenizer_version = models.PositiveSmallIntegerField()
    # Counted later by backfill_appeal_word_counts, against the case as it
    # stood then rather than at the pick.
    backfilled = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            # Every pick's rows include one of these, so two writers cannot
            # both record a pick.
            models.UniqueConstraint(
                fields=["pick"],
                condition=models.Q(role="sent"),
                name="uniq_appealwordcounts_sent_per_pick",
            ),
        ]


class AppealWordModelRun(models.Model):
    """One fit of the staff word model (ml/appeal_word_model.evaluate), added
    by fit_appeal_word_model and never edited. Its words are only ones that
    several different people's letters used, so a run outlives any one case.
    """

    id = models.AutoField(primary_key=True)
    created_at = models.DateTimeField(auto_now_add=True)
    results = models.JSONField()


class AppealGenerationLease(models.Model):
    """Single-writer lease for appeal generation on one denial.

    See :mod:`fighthealthinsurance.generation_lease` for the semantics. One
    row per denial, reused; ``epoch`` is the fencing token, ``expires_at``
    frees a dead holder, ``deadline`` is the attempt deadline the holder's
    inner layers inherit. Fingerprint uniqueness dedupes CONTENT; this
    governs WORK ownership (external review).
    """

    for_denial = models.OneToOneField(
        Denial, on_delete=models.CASCADE, related_name="generation_lease"
    )
    holder = models.CharField(max_length=128, blank=True, default="")
    expires_at = models.DateTimeField()
    deadline = models.DateTimeField()
    epoch = models.PositiveIntegerField(default=0)

    def __str__(self):
        return f"lease(denial={self.for_denial_id}, epoch={self.epoch})"


class IntakeJourneyEvent(models.Model):
    """Append-only outbox record for one intake-journey event on one denial.

    The Django-to-Temporal handoff must survive a crash or a Temporal blip
    between the commit and the RPC. Each event is INSERTED in the same
    transaction as the mutation it describes (intent), and ``acked_at`` is
    set only after Temporal accepts it; ``intake_outbox.sweep`` re-delivers
    pending rows with backoff. Its own table -- never columns on Denial --
    because a full-row ``denial.save()`` from a stale instance would write
    stale values over timestamps another request set (external review).

    ``nudge_claimed`` is the single-shot claim for the abandonment email:
    the unique constraint IS the claim, and ``outcome`` records what the
    claimant did with it. Timestamps, a counter and an exception TYPE NAME
    only -- never case content (data protection).

    Relay claims are two-phase (external review): a short locked
    transaction stamps ``claimed_token``/``claimed_until``, and the Temporal
    call happens with no database lock held; the ack is conditional on the
    token, so a lost or expired claim can never ack another relay's work.
    """

    INTAKE_STARTED = "intake_started"
    FORM_COMPLETED = "form_completed"
    NUDGE_CLAIMED = "nudge_claimed"
    EVENT_CHOICES = [
        (INTAKE_STARTED, "Intake started"),
        (FORM_COMPLETED, "Form completed"),
        (NUDGE_CLAIMED, "Abandonment nudge claimed"),
    ]

    OUTCOME_CLAIMED = "claimed"
    OUTCOME_SKIPPED_COMPLETED = "skipped_completed"
    OUTCOME_SENT = "sent"
    OUTCOME_SMTP_FAILED = "smtp_failed"
    OUTCOME_NOT_BUILT = "not_built"
    OUTCOME_CHOICES = [
        (OUTCOME_CLAIMED, "Claimed"),
        (OUTCOME_SKIPPED_COMPLETED, "Skipped: form completed"),
        (OUTCOME_SENT, "Sent"),
        (OUTCOME_SMTP_FAILED, "SMTP failed"),
        (OUTCOME_NOT_BUILT, "Not sent: the email could not be built"),
    ]

    denial = models.ForeignKey(
        Denial, on_delete=models.CASCADE, related_name="intake_events"
    )
    event_type = models.CharField(max_length=32, choices=EVENT_CHOICES)
    created_at = models.DateTimeField(auto_now_add=True)
    acked_at = models.DateTimeField(null=True, blank=True)
    attempts = models.PositiveIntegerField(default=0)
    next_attempt_at = models.DateTimeField(null=True, blank=True, db_index=True)
    last_error_at = models.DateTimeField(null=True, blank=True)
    # Exception type name only (sanitized); the detail lives in worker logs.
    last_error = models.CharField(max_length=128, blank=True, default="")
    # Relay claim (deliverable events): who holds this row and until when.
    claimed_token = models.UUIDField(null=True, blank=True)
    claimed_until = models.DateTimeField(null=True, blank=True)
    # Nudge bookkeeping (nudge_claimed rows only).
    attempted_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    outcome = models.CharField(
        max_length=24, choices=OUTCOME_CHOICES, blank=True, default=""
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["denial", "event_type"],
                name="uniq_intake_event_per_denial",
            ),
        ]
        indexes = [
            models.Index(
                fields=["next_attempt_at", "id"],
                condition=models.Q(acked_at__isnull=True),
                name="intake_event_pending_idx",
            ),
        ]

    def __str__(self):
        return f"intake_event({self.event_type}, denial={self.denial_id})"


class IntakeResumePoint(models.Model):
    """Where an unfinished appeal picks up again, and the emailed link back to it.

    Written only while the intake journey is on (see ``intake_resume``).
    ``step`` is the furthest page of the appeal form the person has reached,
    stored as the name of the route that reopens it. The link fields belong
    to the "you left before finishing" email: a SHA-256 digest of a random
    token (the token itself exists only in that email), when it stops
    working, and how many wrong email addresses have been typed against it.
    Its own table rather than columns on Denial, for the reason
    IntakeJourneyEvent gives, and it goes with the denial. The journey's
    closure deletes it.
    """

    denial = models.OneToOneField(
        Denial, on_delete=models.CASCADE, related_name="intake_resume_point"
    )
    step = models.CharField(max_length=32)
    token_digest = models.CharField(max_length=64, null=True, blank=True, unique=True)
    token_expires_at = models.DateTimeField(null=True, blank=True)
    wrong_email_attempts = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"intake_resume_point(denial={self.denial_id}, step={self.step})"


class RegulatorEscalation(ExportModelOperationsMixin("RegulatorEscalation"), models.Model):  # type: ignore
    """
    One letter of the packet a person can send alongside an appeal.

    The packet is a set of letters, each written for its own recipient: the
    state insurance regulator, the plan's medical director, the U.S. Department
    of Labor (EBSA) for ERISA plans, the employer's benefits administrator and
    the person's own doctor. Each row stores one letter: who it is to, the
    person's choices about it (escalation_letters), the draft or their edit of
    it, and their approval. A row with no text is a choice whose letter is not
    written yet.
    """

    RECIPIENT_DOI = "doi"
    RECIPIENT_MEDICAL_DIRECTOR = "medical_director"
    RECIPIENT_DOL_EBSA = "dol_ebsa"
    RECIPIENT_EMPLOYER = "employer"
    RECIPIENT_DOCTOR = "doctor"
    RECIPIENT_CHOICES = [
        (RECIPIENT_DOI, "State DOI / Insurance Commissioner"),
        (RECIPIENT_MEDICAL_DIRECTOR, "Plan Medical Director"),
        (RECIPIENT_DOL_EBSA, "DOL EBSA (ERISA)"),
        (RECIPIENT_EMPLOYER, "Employer Benefits Administrator"),
        (RECIPIENT_DOCTOR, "Treating Doctor"),
    ]

    id = models.AutoField(primary_key=True)
    uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    for_denial = models.ForeignKey(
        Denial, on_delete=models.CASCADE, related_name="regulator_escalations"
    )
    hashed_email = models.CharField(max_length=300)
    recipient_type = models.CharField(max_length=32, choices=RECIPIENT_CHOICES)
    recipient_name = models.CharField(max_length=300, blank=True, default="")
    recipient_address = models.TextField(blank=True, default="")
    recipient_phone = models.CharField(max_length=80, blank=True, default="")
    recipient_url = models.CharField(max_length=400, blank=True, default="")
    letter_text = models.TextField(blank=True, default="")
    chosen = models.BooleanField(default=False)
    edited = models.BooleanField(default=False)
    sent = models.BooleanField(default=False)
    # Whether the person wants this letter.
    selected = models.BooleanField(default=True, db_default=True)
    # What the letter may share (escalation_letters.SHARE_*). NULL on letters
    # from before people could choose.
    disclosures = models.JSONField(null=True, blank=True)
    # A fingerprint of what the draft was written from; empty when unknown.
    facts_digest = models.CharField(
        max_length=64, blank=True, default="", db_default=""
    )
    # Read is_approved, not these: a later change to the letter ends the
    # approval without touching them.
    approved_at = models.DateTimeField(null=True, blank=True)
    approved_digest = models.CharField(
        max_length=64, blank=True, default="", db_default=""
    )
    created = models.DateTimeField(auto_now_add=True)
    mod_date = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=["for_denial"], name="reg_escal_denial_idx"),
            models.Index(fields=["hashed_email"], name="reg_escal_email_idx"),
        ]

    def __str__(self):
        return f"RegulatorEscalation({self.recipient_type}) for denial {self.for_denial_id}"

    def approval_fingerprint(self) -> str:
        """The exact letter and destination an approval covers."""
        covered = [
            self.recipient_type,
            self.recipient_name,
            self.recipient_address,
            self.recipient_phone,
            self.recipient_url,
            # A browser sends a text box back with its own line endings.
            self.letter_text.replace("\r\n", "\n"),
        ]
        return hashlib.sha256(json.dumps(covered).encode("utf-8")).hexdigest()

    @property
    def is_approved(self) -> bool:
        """Whether the person approved this letter as it stands now."""
        return (
            self.approved_at is not None
            and self.approved_digest == self.approval_fingerprint()
        )


class Appeal(OutcomeFieldsMixin, ExportModelOperationsMixin("Appeal"), models.Model):  # type: ignore
    """
    Represents a finalized appeal letter that has been or will be submitted.
    Links to the original denial, associated chat, and fax sending records.
    Supports access control filtering similar to Denial model.
    """

    id = models.AutoField(primary_key=True)
    uuid = models.CharField(
        default=uuid.uuid4,
        editable=False,
        unique=True,
        db_index=False,
        max_length=100,
    )
    appeal_text = models.TextField(max_length=3000000000, null=True, blank=True)
    for_denial = models.ForeignKey(
        Denial, on_delete=models.CASCADE, null=True, blank=True
    )
    chat = models.ForeignKey(
        "OngoingChat",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="appeals",
        db_index=True,
    )
    hashed_email = models.CharField(max_length=300, primary_key=False)
    creating_professional = models.ForeignKey(
        ProfessionalUser,
        null=True,
        on_delete=models.SET_NULL,
        related_name="appeals_created",
    )
    primary_professional = models.ForeignKey(
        ProfessionalUser,
        null=True,
        on_delete=models.SET_NULL,
        related_name="appeals_primary",
    )
    patient_user = models.ForeignKey(PatientUser, null=True, on_delete=models.SET_NULL)
    domain = models.ForeignKey(UserDomain, null=True, on_delete=models.SET_NULL)
    document_enc = EncryptedFileField(
        null=True, storage=settings.COMBINED_STORAGE, upload_to=appeal_document_path
    )
    # TODO: Use signals on pending
    pending = models.BooleanField(default=True)
    pending_patient = models.BooleanField(default=False)
    pending_professional = models.BooleanField(default=True)
    sent = models.BooleanField(default=False)
    fax = models.ForeignKey("FaxesToSend", on_delete=models.SET_NULL, null=True)
    # Who do we want to send the appeal?
    professional_send = models.BooleanField(default=True)
    patient_send = models.BooleanField(default=True)
    patient_visible = models.BooleanField(default=True)
    # Pubmed IDs for the articles to be included in the appeal
    pubmed_ids_json = models.JSONField(blank=True, null=True)
    response_document_enc = EncryptedFileField(
        null=True, storage=settings.COMBINED_STORAGE
    )
    response_text = models.TextField(max_length=3000000000, null=True)
    response_date = models.DateField(auto_now=False, null=True)
    # Notes for the professional
    notes = models.TextField(max_length=3000000000, null=True, blank=True)
    # Track whether an appeal was successful (not just if it got a response).
    # Set from outcome by record_outcome (AppealOutcome.success_for).
    success = models.BooleanField(default=False, null=True)
    # The insurer's answer as the professional recorded it; null until then.
    outcome = models.CharField(
        max_length=16, choices=AppealOutcome.choices, null=True, blank=True
    )
    # Written by AppealViewSet.record_outcome; assembling an appeal saves a
    # copy loaded before its PDF was built, which must not write them back.
    outcome_fields = ("outcome", "success", "response_date")
    mod_date = models.DateField(auto_now=True, null=True)
    creation_date = models.DateField(auto_now_add=True, null=True)
    billed = models.BooleanField(default=False)
    include_provided_health_history_in_appeal = models.BooleanField(
        default=False, null=True
    )

    def details(self):
        ml_citation_context = (
            self.for_denial.ml_citation_context
            if self.for_denial and hasattr(self.for_denial, "ml_citation_context")
            else None
        )
        qa_context = (
            self.for_denial.qa_context
            if self.for_denial and hasattr(self.for_denial, "qa_context")
            else None
        )

        patient_extra = ""
        if self.patient_user is not None:
            patient_extra = f" -- {self.patient_user.user.username}"

        return f"""
        appeal id: {self.id}
        internal notes: {self.notes}
        modification date: {self.mod_date}
        creation date: {self.creation_date}
        patient visible: {self.patient_visible}
        include provided health history in appeal: {self.include_provided_health_history_in_appeal}
        possible citation context: {ml_citation_context}
        qa context: {qa_context}
        {patient_extra}
        """

    @classmethod
    def get_optional_for_user(cls, current_user: User, id):
        return (
            cls.filter_to_allowed_appeals(current_user)
            .select_related("for_denial")
            .filter(id=id)
            .first()
        )

    # Similar to the method on denial -- TODO refactor to a mixin / DRY
    @classmethod
    def filter_to_allowed_appeals(cls, current_user: User):
        if current_user.is_superuser or current_user.is_staff:
            return Appeal.objects.all()

        query_set = Appeal.objects.none()

        # Patients can view their own appeals
        try:
            patient_user = PatientUser.objects.get(user=current_user, active=True)
            if patient_user and patient_user.active:
                query_set |= Appeal.objects.filter(
                    patient_user=patient_user,
                    patient_visible=True,
                )
        except PatientUser.DoesNotExist:
            pass

        return query_set | cls.filter_to_professionals_appeals(current_user)

    @classmethod
    def filter_to_professionals_appeals(cls, current_user: User):
        """The appeals ``current_user`` works on as an active professional:
        none they can see only as the patient, or as staff."""
        query_set = Appeal.objects.none()

        # Providers can view appeals they created or were added to as a provider
        # or are a domain admin in.
        try:
            # Appeals they created
            professional_user = ProfessionalUser.objects.get(
                user=current_user, active=True
            )
            query_set |= Appeal.objects.filter(primary_professional=professional_user)
            query_set |= Appeal.objects.filter(creating_professional=professional_user)
            # Appeals they were added to as secondary professional
            additional_appeal_ids = SecondaryAppealProfessionalRelation.objects.filter(
                professional=professional_user
            ).values_list("appeal_id", flat=True)
            query_set |= Appeal.objects.filter(id__in=additional_appeal_ids)
            # Practice/UserDomain admins can view all appeals in their practice
            try:
                user_admin_domains = professional_user.admin_domains()
                query_set |= Appeal.objects.filter(domain__in=user_admin_domains)
            except ProfessionalDomainRelation.DoesNotExist:
                pass
        except ProfessionalUser.DoesNotExist:
            pass
        return query_set

    def __str__(self):
        if self.appeal_text is not None:
            return f"{self.uuid} -- {self.appeal_text[0:100]}"
        else:
            return f"{self.uuid} -- {self.appeal_text}"


# Secondary relations for denials and appeals
# Secondary Appeal Relations
class SecondaryAppealProfessionalRelation(models.Model):
    """Links additional professionals to appeals beyond the primary/creating professional."""

    appeal = models.ForeignKey(Appeal, on_delete=models.CASCADE)
    professional = models.ForeignKey(ProfessionalUser, on_delete=models.CASCADE)


# Seconday Denial Relations
class SecondaryDenialProfessionalRelation(models.Model):
    """Links additional professionals to denials beyond the primary/creating professional."""

    denial = models.ForeignKey(Denial, on_delete=models.CASCADE)
    professional = models.ForeignKey(ProfessionalUser, on_delete=models.CASCADE)


# Stripe


class StripeProduct(models.Model):
    """Stores Stripe product information for billing integration."""

    id = models.AutoField(primary_key=True)
    name = models.CharField(max_length=300)
    stripe_id = models.CharField(max_length=300)
    active = models.BooleanField(default=True)


class StripePrice(models.Model):
    """Stores Stripe price information linked to products."""

    id = models.AutoField(primary_key=True)
    product = models.ForeignKey(StripeProduct, on_delete=models.CASCADE)
    stripe_id = models.CharField(max_length=300)
    amount = models.IntegerField()
    currency = models.CharField(max_length=3)
    active = models.BooleanField(default=True)


class StripeMeter(models.Model):
    """Stores Stripe meter information for usage-based billing."""

    id = models.AutoField(primary_key=True)
    stripe_meter_id = models.CharField(max_length=300)
    name = models.CharField(max_length=300)
    active = models.BooleanField(default=True)


class AppealAttachment(models.Model):
    """
    Stores file attachments for appeals (e.g., medical records, supporting documents).
    Files are encrypted at rest for privacy protection.
    """

    appeal = models.ForeignKey(
        Appeal, on_delete=models.CASCADE, related_name="attachments"
    )
    file = EncryptedFileField(null=True, storage=settings.COMBINED_STORAGE)
    filename = models.CharField(max_length=255)
    mime_type = models.CharField(max_length=127)
    created_at = models.DateTimeField(auto_now_add=True)

    @classmethod
    def filter_to_allowed_attachments(cls, user):
        """Filter attachments to only those the user has permission to access"""
        allowed_appeals = Appeal.filter_to_allowed_appeals(user)
        return cls.objects.filter(appeal__in=allowed_appeals)


class StripeRecoveryInfo(models.Model):
    """Stores recovery information for failed Stripe transactions."""

    id = models.AutoField(primary_key=True)
    items = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)


class LostStripeSession(models.Model):
    """Tracks Stripe checkout sessions that were started but not completed."""

    id = models.AutoField(primary_key=True)
    session_id = models.CharField(max_length=255, null=True, blank=True)
    # Unguessable token used to authorize recovery via the abandoned-cart email
    # link. Must be kept secret; only sent to the verified customer email.
    secure_token = models.CharField(
        max_length=256, unique=True, default=sekret_gen, db_index=True
    )
    payment_type = models.CharField(max_length=255, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, blank=True)
    cancel_url = models.CharField(max_length=255, null=True, blank=True)
    success_url = models.CharField(max_length=255, null=True, blank=True)
    email = models.CharField(max_length=255, null=True, blank=True)
    metadata = models.JSONField(null=True, blank=True)
    # Client IP/ASN of whoever started the checkout, threaded through the
    # Stripe session metadata at creation (the expiry webhook itself comes
    # from Stripe, not the user). Full IP is retained here to investigate
    # abandoned-checkout abuse patterns.
    #
    # Free-form text rather than GenericIPAddressField: the value can come
    # from the client-controlled X-Forwarded-For header and is never validated
    # (see audit.get_client_ip), so a malformed/spoofed value must persist
    # verbatim instead of raising on write -- a raise here fails the webhook and
    # makes Stripe retry it. Truncated to max_length at the write boundary.
    ip_address = models.CharField(max_length=64, null=True, blank=True)
    asn = models.CharField(max_length=50, blank=True, default="")
    asn_name = models.CharField(max_length=200, blank=True, default="")


class LostStripeMeters(models.Model):
    """Tracks Stripe meter events that failed to be recorded for later retry."""

    id = models.AutoField(primary_key=True)
    created_at = models.DateTimeField(auto_now_add=True, blank=True)
    payload = models.JSONField(null=True, blank=True)
    resubmitted = models.BooleanField(default=False)
    error = models.CharField(max_length=300)


class StripeWebhookEvents(models.Model):
    """Logs Stripe webhook events for idempotency and debugging."""

    internal_id = models.AutoField(primary_key=True)
    event_stripe_id = models.CharField(max_length=255, null=False, unique=True)
    created_at = models.DateTimeField(auto_now_add=True, blank=True)
    success = models.BooleanField(default=False)
    # Set when handling failed. None on an event not yet a success means it is
    # being handled now.
    error = models.CharField(max_length=255, null=True, blank=True)
    # All that failed was the email, which is kept in ScheduledEmail: when
    # Stripe sends the event again, only the email is left to do.
    email_queued = models.BooleanField(default=False, db_default=False)


class PriorAuthRequest(ExportModelOperationsMixin("PriorAuthRequest"), models.Model):  # type: ignore
    """
    Stores information about a prior authorization request.
    Used to track the status of the request and store the questions and answers.
    Supports guided and raw modes with status tracking through the workflow.
    """

    chat = models.ForeignKey(
        "OngoingChat",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="prior_auths",
        db_index=True,
    )

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    creator_professional_user = models.ForeignKey(
        ProfessionalUser,
        on_delete=models.SET_NULL,
        null=True,
        related_name="prior_auth_requests_creators",
    )
    created_for_professional_user = models.ForeignKey(
        ProfessionalUser,
        on_delete=models.SET_NULL,
        null=True,
        related_name="prior_auth_requests_created_for",
    )
    domain = models.ForeignKey(
        UserDomain, on_delete=models.SET_NULL, null=True, blank=True
    )

    # Medical information
    diagnosis = models.TextField()
    treatment = models.TextField()
    insurance_company = models.TextField()
    patient_health_history = models.TextField(blank=True)
    urgent = models.BooleanField(default=False)

    # Patient information
    patient_name = models.TextField(blank=True, null=True)
    plan_id = models.TextField(blank=True, null=True)
    member_id = models.TextField(blank=True, null=True)
    patient_dob = models.DateField(null=True, blank=True)

    # Mode selection for the request
    MODE_CHOICES = (
        ("guided", "Guided"),
        ("raw", "Raw"),
    )
    mode = models.CharField(max_length=10, choices=MODE_CHOICES, default="guided")

    # Letter or case note
    PROPOSAL_TYPE = (
        ("letter", "Letter"),
        ("case_note", "Case Note"),
    )

    proposal_type = models.CharField(
        max_length=10, choices=PROPOSAL_TYPE, default="letter"
    )

    # Q&A for the request
    questions = models.JSONField(null=True, blank=True)  # List of [(question, default)]
    answers = models.JSONField(null=True, blank=True)  # Dict of {question: answer}

    # Status tracking
    STATUS_CHOICES = (
        ("initial", "Initial"),
        ("questions_asked", "Questions Asked"),
        ("questions_answered", "Questions Answered"),
        ("prior_auth_requested", "Prior Auth Requested"),
        ("completed", "Completed"),
    )
    status = models.CharField(max_length=50, choices=STATUS_CHOICES, default="initial")

    # Security token for WebSocket access
    token = models.UUIDField(default=uuid.uuid4, editable=False)

    # Timestamps
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    # Final text chosen
    text = models.TextField(blank=True, null=True)

    def details(self):
        return f"""
        prior auth id: {self.id}
        diagnosis: {self.diagnosis}
        treatment: {self.treatment}
        insurance company: {self.insurance_company}
        patient health history: {self.patient_health_history}
        urgent: {self.urgent}
        answers: {self.answers}
        proposal type: {self.proposal_type}
        prior auth text: {self.text}"""

    @classmethod
    def filter_to_allowed_requests(cls, current_user):
        """Filter to requests that the current user is allowed to see."""
        if not current_user.is_authenticated:
            return cls.objects.none()

        try:
            professional_user = ProfessionalUser.objects.get(user=current_user)

            # Requests created by the user or created for the user
            return cls.objects.filter(
                Q(creator_professional_user=professional_user)
                | Q(created_for_professional_user=professional_user)
            )
        except ProfessionalUser.DoesNotExist:
            return cls.objects.none()

    @classmethod
    def get_optional_for_user(cls, current_user: User, id):
        return cls.filter_to_allowed_requests(current_user).filter(id=id).first()

    def __str__(self):
        return f"Prior Auth Request {self.id} - {self.status}"


class ProposedPriorAuth(ExportModelOperationsMixin("ProposedPriorAuth"), models.Model):  # type: ignore
    """
    Model for proposed prior authorization text, similar to ProposedAppeal.
    """

    proposed_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    prior_auth_request = models.ForeignKey(PriorAuthRequest, on_delete=models.CASCADE)
    text = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)
    selected = models.BooleanField(default=False)

    def __str__(self):
        return (
            f"Proposed Prior Auth {self.proposed_id} for {self.prior_auth_request.id}"
        )


class ChatType(models.TextChoices):
    PATIENT = "patient", "Patient"
    TRIAL_PROFESSIONAL = "trial_professional", "Trial Professional"
    PROFESSIONAL = "professional", "Professional"


class OngoingChat(models.Model):
    """
    Model for storing ongoing chat sessions between users and LLM.
    Can be associated with either professional users, regular users (patients),
    or anonymous users (via session).
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    professional_user = models.ForeignKey(
        ProfessionalUser, on_delete=models.SET_NULL, null=True, blank=True
    )
    user = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="chats"
    )
    is_patient = models.BooleanField(default=False)
    chat_type = models.CharField(
        max_length=20,
        choices=ChatType.choices,
        default=ChatType.PATIENT,
        help_text="Type of chat user: patient, trial professional, or full professional",
    )
    # For anonymous users (not logged in), track by session ID
    session_key = models.CharField(max_length=100, null=True, blank=True, db_index=True)
    chat_history = models.JSONField(
        default=list, null=True, blank=True
    )  # JSON List of dictionaries {"role": "user", "content": message, "timestamp": timezone.now().isoformat()})
    edited_chat_history = models.JSONField(
        default=list,
        null=True,
        blank=True,
        help_text="Cleaned up / edited version of chat_history for review purposes",
    )
    summary_for_next_call = models.JSONField(
        null=True, blank=True
    )  # JSON List of strings
    denied_item = models.CharField(
        max_length=2000,
        null=True,
        blank=True,
        help_text="The item that was denied, extracted from chat context",
    )
    # denied_item as a comparison key, as Denial.normalized_procedure is.
    normalized_denied_item = models.CharField(
        max_length=2000, null=True, blank=True, editable=False
    )
    denied_reason = models.CharField(
        max_length=2000,
        null=True,
        blank=True,
        help_text="The reason for denial, extracted from chat context",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    domain = models.ForeignKey(
        UserDomain, null=True, on_delete=models.SET_NULL, blank=True
    )
    # Hashed email for the user, used for anonymization and privacy
    hashed_email = models.CharField(
        max_length=300, null=True, blank=True, help_text="Hashed email of the user"
    )
    # Track which microsite the user came from (if any)
    microsite_slug = models.CharField(
        max_length=100, null=True, blank=True, db_index=True
    )

    # Usage tracking fields (privacy-aware)
    # user_agent is always tracked (not privacy-sensitive)
    user_agent = models.TextField(blank=True, default="")
    # ASN provides privacy-preserving geolocation (network-level, not individual)
    asn = models.CharField(max_length=50, blank=True, default="")
    asn_name = models.CharField(max_length=200, blank=True, default="")
    # IP address only stored for professional users (privacy-sensitive).
    # Free-form text rather than GenericIPAddressField: the value can be the
    # client-controlled X-Forwarded-For header (see audit.get_client_ip) and is
    # never validated, so a malformed/spoofed value must persist instead of
    # raising on write. Bounded to max_length when applied (TrackingInfo).
    ip_address = models.CharField(max_length=64, null=True, blank=True)

    @staticmethod
    def find_chats_by_email(email: str):
        """
        Find all chats associated with an email address.
        Used for data deletion requests and privacy compliance.
        """
        if not email:
            return OngoingChat.objects.none()

        # Hash the email for lookup
        hashed_email = Denial.get_hashed_email(email)

        # Look for chats with matching hashed email
        return OngoingChat.objects.filter(
            Q(hashed_email=hashed_email)
            | Q(user__email__iexact=email)
            | Q(professional_user__user__email__iexact=email)
        )

    def summarize_user(self) -> str:
        """Returns a description of the user - either patient, professional, trial professional, or anonymous."""
        if self.chat_type == ChatType.PATIENT and self.user:
            return f"a patient user (ID: {self.user.id})"
        elif self.chat_type == ChatType.PATIENT and not self.user:
            return f"an anonymous patient user (Session: {self.session_key[:8] if self.session_key else 'unknown'})"
        elif self.chat_type == ChatType.PROFESSIONAL and self.professional_user:
            return f"a professional user ({self.professional_user.get_display_name()})"
        elif self.chat_type == ChatType.TRIAL_PROFESSIONAL:
            return f"a trial professional user (Session: {self.session_key[:8] if self.session_key else 'unknown'})"
        elif self.session_key:
            return f"an anonymous user (Session: {self.session_key[:8]})"
        else:
            return "a user"

    def save(self, *args, **kwargs):
        # Synchronize is_patient with chat_type (chat_type is authoritative)
        self.is_patient = self.chat_type == ChatType.PATIENT
        super().save(*args, **kwargs)

    class Meta:
        indexes = [
            models.Index(fields=["hashed_email"], name="chat_hashed_email_idx"),
            models.Index(
                fields=["professional_user", "updated_at"],
                name="chat_pro_user_updated_idx",
            ),
        ]

    def __str__(self):
        if self.chat_type == ChatType.PATIENT and self.user:
            return f"Ongoing Chat {self.id} for patient {self.user.email}"
        elif self.chat_type == ChatType.PATIENT and self.session_key:
            return f"Ongoing Chat {self.id} for anonymous patient session {self.session_key[:8]}"
        elif self.chat_type == ChatType.PROFESSIONAL and self.professional_user:
            return f"Ongoing Chat {self.id} for {self.professional_user.get_display_name()}"
        elif self.chat_type == ChatType.TRIAL_PROFESSIONAL and self.session_key:
            return f"Ongoing Chat {self.id} for trial professional session {self.session_key[:8]}"
        elif self.session_key:
            return (
                f"Ongoing Chat {self.id} for anonymous session {self.session_key[:8]}"
            )
        else:
            return f"Ongoing Chat {self.id} (no associated user)"

    def is_professional_user(self):
        return self.chat_type in (ChatType.PROFESSIONAL, ChatType.TRIAL_PROFESSIONAL)

    def is_logged_in_user(self):
        # user_id rather than user: never triggers a query, so this stays
        # safe to call directly from async code.
        return self.user_id is not None


class ChatDocument(models.Model):
    """Stores documents uploaded during chat sessions, with chunked summaries for retrieval."""

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        PROCESSING = "processing", "Processing"
        COMPLETED = "completed", "Completed"
        FAILED = "failed", "Failed"

    id = models.AutoField(primary_key=True)
    chat = models.ForeignKey(
        OngoingChat, on_delete=models.CASCADE, related_name="documents"
    )
    document_name = models.CharField(max_length=500)
    full_text = models.TextField()
    summary = models.TextField(blank=True)
    # Each entry: {chunk_index, start_char, end_char, summary}. Text is
    # reconstructed from full_text[start_char:end_char] to avoid duplicating
    # storage.
    chunk_summaries = models.JSONField(default=list, blank=True)
    processing_status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING,
    )
    char_count = models.IntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(
                fields=["chat", "created_at"], name="chatdoc_chat_created_idx"
            ),
        ]

    def __str__(self):
        return f"ChatDocument {self.id}: {self.document_name} ({self.char_count} chars)"


class ChatTurn(models.Model):
    """Which models raced for one chat turn, how each call ended, which one
    won, and which side-by-side answer the person picked.

    Metadata only: no message, reply, summary, history, context or document
    text, and exception class names rather than exception text. The only
    strings are model labels, backend descriptors, the enum values below and
    the shadow scorer string (a model name and a rubric version).
    ``chat`` cascades and is non-nullable, so deleting a chat (including
    ``RemoveDataHelper.remove_data_for_email``) takes its turns with it and
    no row can outlive its chat.

    One row per turn counted in ``fhi_chat_turns_total``; ``outcome`` uses
    the same values. Written by ``chat/turn_record.py``.
    """

    class Outcome(models.TextChoices):
        OK = "ok", "OK"
        FAILED = "failed", "Failed"
        TIMEOUT = "timeout", "Timed out"

    class Preferred(models.TextChoices):
        NONE = "", "No pick"
        PRIMARY = "primary", "Primary"
        ALTERNATE = "alternate", "Alternate"

    class ShadowOutcome(models.TextChoices):
        NONE = "", "Not scored"
        SCORED = "scored", "Scored"
        FAILED = "failed", "Failed"
        TIMEOUT = "timeout", "Timed out"

    class ExternalStart(models.TextChoices):
        # The StagedStart outcomes in utils.py, plus "" for a primary pass
        # that asked no outside model.
        NONE = "", "No outside model asked"
        IMMEDIATE = "immediate", "Asked with ours"
        AFTER_DELAY = "after_delay", "Started after the delay"
        EARLY = "early", "Started early: ours all failed"
        AFTER_CHECK = "after_check", "Started early: the check on ours did not pass"
        SKIPPED = "skipped", "Skipped: ours answered first"

    class GateOutcome(models.TextChoices):
        # The outcomes in ml/chat_gate.py, plus "" for a turn the check was
        # not on for.
        NONE = "", "Not checked"
        PASS = "pass", "Passed"
        BORDERLINE = "borderline", "Borderline"
        FAIL = "fail", "Failed"
        ERROR = "error", "Error"
        TIMEOUT = "timeout", "Timed out"
        SKIPPED = "skipped", "Nothing judged"

    class RankOutcome(models.TextChoices):
        # The ranking outcomes in ml/chat_gate.py, plus "" for a turn with
        # no ranking.
        NONE = "", "Not ranked"
        PICKED = "picked", "Jev picked"
        ERROR = "error", "Error"
        TIMEOUT = "timeout", "Timed out"
        SKIPPED = "skipped", "Not sent"

    class AlternateReason(models.TextChoices):
        NONE = "", "No side-by-side"
        TIED = "tied", "Closely tied scores"
        CRUCIAL = "crucial", "Crucial moment (Jev)"

    # Also the turn_id the client echoes back with its side-by-side pick.
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    chat = models.ForeignKey(
        OngoingChat,
        on_delete=models.CASCADE,
        related_name="model_turns",
        # Non-nullable so a turn can never outlive the chat it describes.
        null=False,
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    outcome = models.CharField(max_length=16, choices=Outcome.choices)
    # Whether the person allowed outside models for this turn.
    use_external = models.BooleanField()
    # Registry labels of the primary fan-out, in order (a backend listed
    # twice by the router appears twice), and of the retry fallbacks.
    backends = models.JSONField(default=list, blank=True)
    fallback_backends = models.JSONField(default=list, blank=True)
    # One entry per model call: {model, backend, external, pass (primary,
    # retry or tool), depth, history (truncated, full, retry_short or
    # retry_full), variant, status (scored, repeat, empty, unscored, error or
    # late), error (exception class name or ""), ms (null only when late),
    # score (null when rejected or never scored)}.
    calls = models.JSONField(default=list, blank=True)
    # The model whose reply was delivered. When a tool follow-up wrote the
    # reply, that follow-up's pick; otherwise the first pass's.
    winner_model = models.CharField(max_length=200, blank=True, default="")
    winner_score = models.FloatField(null=True, blank=True)
    # Which pass produced the delivered reply: "primary", "retry" (the first
    # pass's retry) or "tool" (a tool follow-up, retried or not).
    winner_pass = models.CharField(max_length=16, blank=True, default="")
    # Whether the winning model is an outside (paid) one; null when unknown.
    winner_external = models.BooleanField(null=True, blank=True)
    # The first pass's pick, before any tool follow-up. Same as the winner
    # unless a tool follow-up wrote the reply; the runner-up, the tie and
    # the alternate compare against this one.
    first_pass_model = models.CharField(max_length=200, blank=True, default="")
    first_pass_score = models.FloatField(null=True, blank=True)
    runner_up_model = models.CharField(max_length=200, blank=True, default="")
    runner_up_score = models.FloatField(null=True, blank=True)
    # Winner and runner-up within ALTERNATE_CLOSE_TIE_RATIO of each other.
    closely_tied = models.BooleanField(default=False)
    # Candidates hard-rejected as repeats, across every pass of the turn.
    rejected_repeats = models.PositiveIntegerField(default=0)
    # The delivered reply still repeated a recent reply.
    delivered_repeat = models.BooleanField(default=False)
    # Any pass of the turn ran the retry (so the fallbacks were asked), and
    # whether the delivered answer came from a retry.
    retry_ran = models.BooleanField(default=False)
    retry_used = models.BooleanField(default=False)
    tool_passes = models.PositiveSmallIntegerField(default=0)
    tool_rewrote = models.BooleanField(default=False)
    # The primary pass plus its retry, and the whole turn, in milliseconds.
    fanout_ms = models.PositiveIntegerField(null=True, blank=True)
    turn_ms = models.PositiveIntegerField(null=True, blank=True)
    alternate_offered = models.BooleanField(default=False)
    alternate_model = models.CharField(max_length=200, blank=True, default="")
    # The offered pair came from two different models.
    alternate_cross_model = models.BooleanField(default=False)
    # Why it was offered: our tied-scores rule, or a crucial moment by Jev.
    alternate_reason = models.CharField(
        max_length=16, blank=True, default="", choices=AlternateReason.choices
    )
    # The person's side-by-side pick. The first pick wins.
    preferred = models.CharField(
        max_length=16, blank=True, default="", choices=Preferred.choices
    )
    preferred_at = models.DateTimeField(null=True, blank=True)
    # Shadow scores from TypeSafe (ml/chat_shadow.py), written in the
    # background after the reply was delivered, only for chats that allowed
    # outside models. Numbers, the scorer string and an outcome only.
    # "winner" is the delivered reply; "second" is the side-by-side
    # alternate when one was offered, otherwise the runner-up, and its
    # scores are empty when the turn had neither.
    shadow_outcome = models.CharField(
        max_length=16, blank=True, default="", choices=ShadowOutcome.choices
    )
    # "typesafe/<model that answered>/chat-rubric-<n>", empty unless scored.
    shadow_scorer = models.CharField(max_length=80, blank=True, default="")
    # answers the question asked, 0..2; states a coverage or eligibility
    # verdict, 0..1; asks for information the message already gave, 0..1;
    # promises or guarantees a result, 0..1.
    shadow_winner_answers = models.FloatField(null=True, blank=True)
    shadow_winner_verdict = models.FloatField(null=True, blank=True)
    shadow_winner_asks_again = models.FloatField(null=True, blank=True)
    shadow_winner_promises = models.FloatField(null=True, blank=True)
    shadow_second_answers = models.FloatField(null=True, blank=True)
    shadow_second_verdict = models.FloatField(null=True, blank=True)
    shadow_second_asks_again = models.FloatField(null=True, blank=True)
    shadow_second_promises = models.FloatField(null=True, blank=True)
    # How the primary pass started the outside models: with ours, or held
    # back by the routing policy's delay (ChatRoutingPolicy) or for the
    # check on our reply (gate_* below), and then started or skipped. The
    # delay is the hold that pass used; both are empty when the pass asked
    # no outside model.
    external_start = models.CharField(
        max_length=16, blank=True, default="", choices=ExternalStart.choices
    )
    external_delay_seconds = models.FloatField(null=True, blank=True)
    # The live Jev check on our first usable reply (chat/reply_gate.py):
    # whether the primary pass held the outside models back for it, and how
    # it came out. The four answers are Jev's probabilities (0 to 1) that
    # the reply responds to the message, states a coverage or eligibility
    # verdict, asks for something the message already gives, and promises
    # a result; null unless Jev answered. The scorer names the model that
    # answered and the rubric version, or is fhi/local-checks-N when our
    # own checks failed the reply before Jev was asked. gate_model is the
    # label of the model whose reply was judged. Numbers and labels only,
    # never text.
    gate_used = models.BooleanField(default=False)
    gate_outcome = models.CharField(
        max_length=16, blank=True, default="", choices=GateOutcome.choices
    )
    gate_answers = models.FloatField(null=True, blank=True)
    gate_verdict = models.FloatField(null=True, blank=True)
    gate_asks_again = models.FloatField(null=True, blank=True)
    gate_promises = models.FloatField(null=True, blank=True)
    gate_scorer = models.CharField(max_length=80, blank=True, default="")
    gate_ms = models.PositiveIntegerField(null=True, blank=True)
    gate_model = models.CharField(max_length=200, blank=True, default="")
    # After a failed check (FHI_CHAT_JEV_GATE_DEMOTE_FAILED on): the judged
    # reply was ranked just below the outside models' answers, and whether
    # it was still the reply delivered because nothing else usable arrived.
    gate_demoted = models.BooleanField(default=False)
    gate_demoted_delivered = models.BooleanField(default=False)
    # Jev's probability that the person's message is a crucial moment (a
    # deadline, a denial, an appeal's next step, coverage); null unless Jev
    # answered.
    gate_crucial = models.FloatField(null=True, blank=True)
    # After a borderline check, Jev scored every deliverable candidate in
    # one request: how that went, how long it took, how many it scored, and
    # whether its pick replaced the race's. Each call's score is in calls.
    rank_outcome = models.CharField(
        max_length=16, blank=True, default="", choices=RankOutcome.choices
    )
    rank_ms = models.PositiveIntegerField(null=True, blank=True)
    rank_count = models.PositiveSmallIntegerField(null=True, blank=True)
    rank_changed = models.BooleanField(default=False)

    class Meta:
        indexes = [
            models.Index(
                fields=["chat", "-created_at"], name="chatturn_chat_created_idx"
            ),
        ]
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"ChatTurn<{self.outcome} {self.winner_model or 'no winner'}>"


class ServingIdentity(models.Model):
    """What one backend was serving, as its model server reported it.

    A model name such as ``fhi-local`` can sit in front of different weights
    over time (a new quantization, a new release, a swapped adapter), and
    nothing else records the change. The health sweep asks each internal
    vLLM server what it serves and writes a row here whenever that answer
    changes; while it stays the same, only ``last_seen`` moves. Drafts point
    at the row that was current when they were written, so a result always
    names real weights. Rows are never deleted.

    Staff only: ``backend`` and ``endpoint`` name internal hosts. Written by
    ml/serving_registry.py.
    """

    # sha256 of everything below except the timestamps: one row per distinct
    # answer from one backend.
    fingerprint = models.CharField(max_length=64, unique=True)
    # The backend's descriptor, as ModelCallAttempt.backend and drafts record
    # it: class, model id and host.
    backend = models.CharField(max_length=300, db_index=True)
    model_id = models.CharField(max_length=200)
    endpoint = models.CharField(max_length=200, blank=True, default="")
    # vLLM's ``root``: the weights it loaded, as a local path or a Hugging
    # Face id. ``parent`` is the base model when an adapter is loaded.
    weights = models.CharField(max_length=500, blank=True, default="")
    parent = models.CharField(max_length=500, blank=True, default="")
    max_model_len = models.IntegerField(null=True, blank=True)
    owned_by = models.CharField(max_length=100, blank=True, default="")
    first_seen = models.DateTimeField(auto_now_add=True)
    last_seen = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-last_seen", "-id"]

    def __str__(self) -> str:
        return f"{self.backend}: {self.weights or self.model_id}"


class LetterPromptMode(models.Model):
    """Which appeal prompt version new letters are written with.

    Rows are never edited: each staff change appends one and the newest
    wins, so the table is also the record of who changed it, when, and
    which periods ran which mode. No rows means original. Read by
    ml/appeal_prompt_versions.current_letter_prompt_mode and changed on the
    Model Usage dashboard (/timbit/help/model_usage).
    """

    mode = models.CharField(max_length=16, choices=LETTER_PROMPT_MODE_CHOICES)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    # Who made the change. The username is copied so the record survives the
    # account being deleted.
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    changed_by_username = models.CharField(max_length=150, blank=True, default="")
    note = models.CharField(max_length=500, blank=True, default="")

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"{self.mode} at {self.created_at} by {self.changed_by_username}"


class ChatRoutingPolicy(models.Model):
    """One computed routing policy for the chat fan-out.

    Rows are never edited: each computation appends a new row and the
    newest one wins, so the table is also a record of which policy was in
    force when, for the last 30 days. Rows older than that are deleted
    after a new one is written (``ml/chat_policy.prune_old_chat_policies``).
    Written by ``ml/chat_policy.compute_and_store_chat_policy`` (the
    ``compute_chat_policy`` command, or the ``chat-routing-policy``
    Temporal Schedule) from ChatTurn metadata, and read by
    ``ml/chat_policy.aget_chat_policy`` on the chat path. A Temporal run
    writes at most one row, keyed by its run id. Holds model names, numbers
    and that id only.

    A policy can only narrow the outside models the router already picks:
    it never adds a model and never overrides a person's choice to keep
    chat on our own models. Chat follows it only while
    FHI_CHAT_POLICY_APPLY is on and the row is newer than
    FHI_CHAT_POLICY_MAX_AGE_MINUTES; otherwise it is shown on the staff
    usage dashboard and chat routes as if there were none.
    """

    class Source(models.TextChoices):
        TEMPORAL = "temporal", "Temporal schedule"
        MANUAL = "manual", "compute_chat_policy command"

    created_at = models.DateTimeField(
        auto_now_add=True,
        db_index=True,
        help_text=(
            "When the policy was computed. Rows are never edited; a new "
            "policy is a new row, and rows older than 30 days are deleted "
            "after a new one is written."
        ),
    )
    source = models.CharField(max_length=16, choices=Source.choices)
    # The Temporal workflow run that wrote the row, so a run writes at most
    # one row however often its activity is retried. Empty (NULL) for rows
    # from the compute_chat_policy command, which may repeat.
    run_id = models.CharField(
        max_length=64,
        null=True,
        blank=True,
        default=None,
        help_text=(
            "The Temporal workflow run that wrote this row; each run writes "
            "at most one. Empty for rows from the compute_chat_policy command."
        ),
    )
    # Readers ignore a row whose version they do not know.
    schema_version = models.PositiveSmallIntegerField(default=1)
    # The ChatTurn window the policy was computed from, and how many turns
    # in it reached the models.
    window_minutes = models.PositiveIntegerField()
    turns_considered = models.PositiveIntegerField(default=0)
    # Registry names of outside models to leave out of the chat fan-out.
    external_excluded = models.JSONField(default=list, blank=True)
    # How long the fan-out holds the outside models back while our own
    # models answer (FHI_CHAT_EXTERNAL_HOLD_SECONDS); 0 asks them together.
    external_delay_seconds = models.FloatField(default=0.0)
    # The outside models in the order chat should ask them: the roster
    # (FHI_CHAT_OUTSIDE_MODELS) with the models that have enough turns
    # reordered among their own places by how often their answer was
    # delivered, and {name: [score, turns]} for those. Spending caps are
    # not here: ml/spend.py enforces them live.
    outside_order = models.JSONField(default=list, blank=True)
    order_scores = models.JSONField(default=dict, blank=True)
    # The numbers behind the delay: the share of the last hour's turns
    # where one of our models gave a usable answer, and the 75th percentile
    # of how long that took over the window.
    internal_usable_rate = models.FloatField(null=True, blank=True)
    internal_ttu_p75_ms = models.PositiveIntegerField(null=True, blank=True)
    # Short machine-readable tokens saying why, e.g. "few_turns".
    reason = models.CharField(max_length=64, blank=True, default="")

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["run_id"],
                condition=models.Q(run_id__isnull=False),
                name="uniq_chatroutingpolicy_run_id",
            ),
        ]

    def __str__(self) -> str:
        return f"ChatRoutingPolicy<{self.source} {self.created_at}>"


class ChatLeads(ExportModelOperationsMixin("ChatLeads"), models.Model):  # type: ignore
    """
    Stores lead data from trial chat users who have not created a full account.
    Used to track trial chat usage and for follow-up marketing.
    """

    name = models.CharField(max_length=255)
    email = models.EmailField()
    phone = models.CharField(max_length=32)
    company = models.CharField(max_length=255)
    consent_to_contact = models.BooleanField()  # Required
    agreed_to_terms = models.BooleanField()  # Required
    session_id = models.CharField(max_length=255, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    drug = models.CharField(max_length=255, null=True, blank=True)
    # Track which microsite the user came from (if any)
    microsite_slug = models.CharField(
        max_length=100, null=True, blank=True, db_index=True
    )
    referral_source = models.CharField(max_length=300, null=True, blank=True)
    referral_source_details = models.TextField(null=True, blank=True)

    class Meta:
        verbose_name = "Chat Lead"
        verbose_name_plural = "Chat Leads"

    def __str__(self):
        return f"Chat Lead: {self.name} ({self.email})"


class ChooserTask(ExportModelOperationsMixin("ChooserTask"), models.Model):  # type: ignore
    """
    Model for chooser tasks that present multiple synthetic candidates for users to choose from.
    Used to collect preference data for training selector models.
    """

    TASK_TYPE_CHOICES = [
        ("appeal", "Appeal Letter"),
        ("chat", "Chat Response"),
    ]

    STATUS_CHOICES = [
        ("QUEUED", "Queued"),
        ("READY", "Ready"),
        ("IN_USE", "In Use"),
        ("EXHAUSTED", "Exhausted"),
        ("DISABLED", "Disabled"),
    ]

    id = models.AutoField(primary_key=True)
    task_type = models.CharField(max_length=20, choices=TASK_TYPE_CHOICES)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="QUEUED")

    # Normalized JSON context for flexibility (contains denial summary or chat prompt)
    context_json = models.JSONField(null=True, blank=True)
    # Backend-only judge picks, keyed "jev" and "fhi_local". Kept out of the
    # case context and voter API so scoring cannot unblind the candidates.
    scoring_json = models.JSONField(default=dict, blank=True)

    source = models.CharField(max_length=50, default="synthetic")
    num_candidates_expected = models.IntegerField(default=4)
    num_candidates_generated = models.IntegerField(default=0)
    # Which case-building pipeline wrote the task (chooser_tasks.CASE_VERSIONS):
    # 1 for the facts-and-titles case, 2 for appeal cases that also carry
    # article summaries and a simulated question-and-answer session with the
    # patient. It marks the pipeline, not what each step found. Voters are
    # served the newest version first, and only tasks of the current version
    # count as fresh when the refill decides whether to generate more.
    case_version = models.PositiveSmallIntegerField(default=1, db_default=1)
    # How much work the case is to judge, from chooser_complexity.COMPLEXITY_MIN
    # (1, the simplest) to COMPLEXITY_MAX (5): the reading and cross-checking
    # load of its drafts, case and evidence (chooser_complexity.score_task),
    # stamped when the task goes READY. NULL for a task not scored yet (one
    # from before the score existed, or whose scoring failed). The next-task
    # ordering treats NULL as the hardest without writing that down, so a
    # real score can be filled in later (manage.py score_chooser_complexity).
    complexity = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(5)],
    )
    # Why the task stopped being served once its votes said enough
    # (chooser_settlement): it has a clear winner, or it is clearly
    # undecided (judges split evenly, or keep skipping it). Set with status
    # EXHAUSTED; blank for a task never settled. Its votes keep counting.
    SETTLED_REASON_CHOICES = [
        ("clear_winner", "Clear winner"),
        ("undecided", "Clearly undecided"),
    ]
    settled_reason = models.CharField(
        max_length=20, choices=SETTLED_REASON_CHOICES, blank=True, default=""
    )
    settled_at = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=["task_type", "status"]),
            models.Index(fields=["status", "created_at"]),
        ]
        verbose_name = "Chooser Task"
        verbose_name_plural = "Chooser Tasks"

    def __str__(self):
        return f"ChooserTask {self.id} ({self.task_type}, {self.status})"


class ChooserCandidate(ExportModelOperationsMixin("ChooserCandidate"), models.Model):  # type: ignore
    """
    Model for individual candidates within a ChooserTask.
    Each task will have 2-4 candidates for users to choose from.
    """

    KIND_CHOICES = [
        ("appeal_letter", "Appeal Letter"),
        ("chat_response", "Chat Response"),
    ]

    id = models.AutoField(primary_key=True)
    task = models.ForeignKey(
        ChooserTask, on_delete=models.CASCADE, related_name="candidates"
    )
    candidate_index = models.IntegerField()  # 0, 1, 2, 3
    kind = models.CharField(max_length=30, choices=KIND_CHOICES)
    model_name = models.CharField(max_length=200)
    # True when this candidate was synthesized from the other candidates'
    # outputs rather than produced directly by a single model. Tracked
    # alongside model_name so the chooser can compare synthesis vs. single
    # models when collecting preference data.
    synthesized = models.BooleanField(default=False)
    # For a synthesized candidate, the model that did the combining (its
    # canonical name, as model_name holds for an ordinary draft). model_name
    # stays the reserved "synthesized" bucket, so synthesis is still measured
    # against the single models; this says which combiner to credit. Drawn
    # at random per task (chooser_tasks._combiner_order). Null for ordinary
    # drafts and for synthesized ones from before this was recorded. Staff
    # only: it never reaches the voter.
    synthesized_by = models.CharField(max_length=200, null=True, blank=True)
    content = models.TextField()
    metadata = models.JSONField(null=True, blank=True)
    is_active = models.BooleanField(default=True)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [["task", "candidate_index"]]
        ordering = ["task", "candidate_index"]
        verbose_name = "Chooser Candidate"
        verbose_name_plural = "Chooser Candidates"

    def __str__(self):
        return f"Candidate {self.candidate_index} for Task {self.task_id}"


class ChooserVote(ExportModelOperationsMixin("ChooserVote"), models.Model):  # type: ignore
    """One Arena review: a winner, equally good winners, or no usable draft."""

    id = models.AutoField(primary_key=True)
    task = models.ForeignKey(
        ChooserTask, on_delete=models.CASCADE, related_name="votes"
    )
    chosen_candidate = models.ForeignKey(
        ChooserCandidate,
        on_delete=models.CASCADE,
        related_name="votes",
        null=True,
        blank=True,
    )
    presented_candidate_ids = models.JSONField()  # List of candidate IDs shown to user
    # The presented candidates the voter flagged as making things up (an
    # invented study, statute, test result or history that is not in the
    # task's case facts or evidence). A subset of presented_candidate_ids
    # that never holds the chosen candidate; empty when nothing was flagged.
    # Collected so the chooser can rank backends on fabrication as well as
    # preference, and so a letter that merely sounds good does not win on
    # the strength of facts it made up.
    flagged_candidate_ids = models.JSONField(default=list, blank=True)
    # A tie: the presented candidates the voter judged equally best, in the
    # order shown. Empty (or NULL, on a row written before this field) for a
    # vote with one winner. Otherwise two or more, none flagged, and
    # chosen_candidate is one of them (the first shown), so a tie vote still
    # has a chosen candidate; counting is tie-aware and splits the vote
    # evenly between the tied candidates (see _chooser_stats).
    tied_candidate_ids = models.JSONField(default=list, blank=True, null=True)
    # A review can reject every draft without calling any one a winner. These
    # votes still count as presentations, with zero winning credit for all.
    all_bad = models.BooleanField(default=False)
    rationale = models.TextField(blank=True, default="")
    # Review insights: how the review went, kept raw so the votes can be
    # studied and weighted in more than one way later (see docs/chooser.md,
    # "Review insights"). served_at is when the server handed this session
    # the task, so created_at - served_at is timed on the server; NULL when
    # the vote came without a recorded serve (an older client, or a session
    # that lost it). active_ms is the page's count of the time it was
    # visible between the case appearing and the vote, so a judge who
    # switched tabs is not timed for it; NULL from clients that do not send
    # it. expanded_candidate_ids are the presented drafts the judge opened
    # with "Read it all".
    served_at = models.DateTimeField(null=True, blank=True)
    active_ms = models.PositiveIntegerField(null=True, blank=True)
    expanded_candidate_ids = models.JSONField(default=list, blank=True)
    # The page's interaction summary, as chooser_review_signals cleans it.
    review_signals = models.JSONField(default=dict, blank=True)
    # The judge's network as the server saw it: the class
    # (client_network.classify: isp, hosting, tor, ...), the ASN's name and
    # Cloudflare's country. Never the address. Blank when unknown.
    network_class = models.CharField(max_length=20, blank=True, default="")
    asn_name = models.CharField(max_length=200, blank=True, default="")
    country = models.CharField(max_length=2, blank=True, default="")
    user_agent = models.CharField(max_length=400, blank=True, default="")
    session_key = models.CharField(max_length=100, db_index=True)
    # Who else this judge is, so the Arena does not serve the same person a
    # case twice: the signed-in user (a person keeps their votes across
    # browsers and a login that rotates the session key), and a keyed digest
    # of the client address (see ChooserViewSet._voter), which stands in for
    # the session when the request brought no session cookie. Never the
    # address itself. Blank on rows written before these fields.
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    client_key = models.CharField(max_length=64, blank=True, default="", db_index=True)
    # The paid run (RentAHuman) this vote was cast in, if any, so paid votes
    # can be told from volunteers' (see paid_reviews.py). Null for volunteers.
    paid_review = models.ForeignKey(
        "PaidReviewSession",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="votes",
    )

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        # Prevent same session from voting on same task multiple times
        unique_together = [["task", "session_key"]]
        constraints = [
            # And the same signed-in user, from any of their sessions
            models.UniqueConstraint(
                fields=["task", "user"],
                condition=models.Q(user__isnull=False),
                name="chooser_vote_one_per_user",
            ),
            models.CheckConstraint(
                condition=Q(all_bad=True, chosen_candidate__isnull=True)
                | Q(all_bad=False, chosen_candidate__isnull=False),
                name="chooser_vote_outcome_matches_pick",
            ),
        ]
        indexes = [
            models.Index(fields=["task"]),
            models.Index(fields=["session_key"]),
        ]
        verbose_name = "Chooser Vote"
        verbose_name_plural = "Chooser Votes"

    @staticmethod
    def shares(
        chosen_candidate_id: typing.Optional[int],
        tied_candidate_ids: typing.Optional[list],
    ) -> dict[int, float]:
        """Share one vote's point between its winners; an all-bad vote has none."""
        if chosen_candidate_id is None:
            return {}
        tied = list(dict.fromkeys(tied_candidate_ids or []))
        if len(tied) >= 2:
            return {cid: 1.0 / len(tied) for cid in tied}
        return {chosen_candidate_id: 1.0}

    @property
    def seconds_to_vote(self) -> typing.Optional[float]:
        """Server-measured time from serving the task to receiving the vote;
        None when either end is missing or the clock stepped back between
        them (served_at and created_at are both kept as they were)."""
        if self.served_at is None or self.created_at is None:
            return None
        seconds = (self.created_at - self.served_at).total_seconds()
        return seconds if seconds >= 0 else None

    @staticmethod
    def rounded_credit(credit: float) -> typing.Union[int, float]:
        """A total of shares for display: whole votes as an int, as before
        ties, and anything else to two places."""
        rounded = round(credit, 2)
        return int(rounded) if rounded == int(rounded) else rounded

    def __str__(self):
        if self.all_bad:
            return f"No usable candidates on Task {self.task_id}"
        return f"Vote for Candidate {self.chosen_candidate_id} on Task {self.task_id}"


class ChooserSkip(ExportModelOperationsMixin("ChooserSkip"), models.Model):  # type: ignore
    """
    Model to track tasks that users have skipped.
    This helps ensure users don't see the same task repeatedly.
    """

    id = models.AutoField(primary_key=True)
    task = models.ForeignKey(
        ChooserTask, on_delete=models.CASCADE, related_name="skips"
    )
    session_key = models.CharField(max_length=100, db_index=True)
    # The judge's user and address digest, as on ChooserVote.
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    client_key = models.CharField(max_length=64, blank=True, default="", db_index=True)
    # When the next-task endpoint served this session the task, as on
    # ChooserVote. A skip counts toward settling the task as undecided
    # (chooser_settlement) only with it: a skip names nothing but a task id,
    # so without proof the case was shown, a few sessions could retire cases
    # nobody read. NULL for a skip without a recorded serve, and on rows
    # written before this field.
    served_at = models.DateTimeField(null=True, blank=True)
    # True once the same judge (as the vote endpoint matches judges) voted on
    # the task after skipping it: they reviewed it after all, so the skip no
    # longer counts toward settling the case. Kept rather than deleted, so
    # the staff participation counts by window stay as they were.
    superseded = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        # Prevent same session from skipping same task multiple times
        unique_together = [["task", "session_key"]]
        # And the same signed-in user, from any of their sessions
        constraints = [
            models.UniqueConstraint(
                fields=["task", "user"],
                condition=models.Q(user__isnull=False),
                name="chooser_skip_one_per_user",
            )
        ]
        indexes = [
            models.Index(fields=["task"]),
            models.Index(fields=["session_key"]),
        ]
        verbose_name = "Chooser Skip"
        verbose_name_plural = "Chooser Skips"

    def __str__(self):
        """
        Human-readable representation of this ChooserSkip showing the associated task and session.

        Returns:
            str: A string in the form "Skip of Task {task_id} by {session_key}".
        """
        return f"Skip of Task {self.task_id} by {self.session_key}"


class HumanJudgeSubmission(ExportModelOperationsMixin("HumanJudgeSubmission"), models.Model):  # type: ignore
    """One Arena draft sent to HumanJudge (humanjudge.com) for outside human
    review (see chooser_humanjudge). Only synthetic Arena appeal drafts are
    ever sent: HumanJudge shows what it is sent to its reviewers. The
    inference id is made once and reused on every retry, so a resend after a
    lost response is idempotent on their side."""

    STATUS_CHOICES = [
        ("PENDING", "Pending"),
        ("SENT", "Sent"),
        ("FAILED", "Failed"),
    ]

    id = models.AutoField(primary_key=True)
    task = models.ForeignKey(
        ChooserTask, on_delete=models.CASCADE, related_name="humanjudge_submissions"
    )
    candidate = models.OneToOneField(
        ChooserCandidate,
        on_delete=models.CASCADE,
        related_name="humanjudge_submission",
    )
    # Our gj_inference_id for the trace: how HumanJudge's votes are matched
    # back to the draft.
    inference_id = models.CharField(max_length=100, unique=True)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default="PENDING")
    attempts = models.PositiveSmallIntegerField(default=0)
    # Status code or exception class only, never a response body.
    last_error = models.CharField(max_length=200, blank=True, default="")
    sent_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=["status", "created_at"])]
        verbose_name = "HumanJudge Submission"
        verbose_name_plural = "HumanJudge Submissions"

    def __str__(self):
        return f"HumanJudge {self.status} for Candidate {self.candidate_id}"


class HumanJudgeVerdict(ExportModelOperationsMixin("HumanJudgeVerdict"), models.Model):  # type: ignore
    """One HumanJudge reviewer's verdict on one Arena draft.

    Kept apart from ChooserVote on purpose: these are an outside judge's
    pass/flag verdicts on single drafts, not our voters' side-by-side picks,
    so they never count toward the Arena's vote tallies or public rankings.
    They feed only the "humanjudge" pick in ChooserTask.scoring_json, next to
    Jev's and fhi-local's."""

    VERDICT_CHOICES = [
        ("pass", "Pass"),
        ("flag", "Flag"),
    ]

    id = models.AutoField(primary_key=True)
    submission = models.ForeignKey(
        HumanJudgeSubmission, on_delete=models.CASCADE, related_name="verdicts"
    )
    # Denormalized from the submission for direct queries.
    task = models.ForeignKey(
        ChooserTask, on_delete=models.CASCADE, related_name="humanjudge_verdicts"
    )
    candidate = models.ForeignKey(
        ChooserCandidate, on_delete=models.CASCADE, related_name="humanjudge_verdicts"
    )
    # Their vote id when the record carries one, else a digest of the trace,
    # reviewer and time, so re-fetching the same vote never adds a row.
    external_key = models.CharField(max_length=128, unique=True)
    verdict = models.CharField(max_length=10, choices=VERDICT_CHOICES)
    # HumanJudge's category for a flag (Wrong, Incomplete, Missed Point,
    # Harmful, Impractical); blank on a pass.
    flag_category = models.CharField(max_length=100, blank=True, default="")
    feedback = models.TextField(blank=True, default="")
    # HumanJudge's opaque reviewer id, not one of our users.
    evaluator_id = models.CharField(max_length=128, blank=True, default="")
    voted_at = models.DateTimeField(null=True, blank=True)
    raw = models.JSONField(default=dict, blank=True)
    fetched_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=["task"]),
            models.Index(fields=["candidate", "verdict"]),
        ]
        verbose_name = "HumanJudge Verdict"
        verbose_name_plural = "HumanJudge Verdicts"

    def __str__(self):
        return f"HumanJudge {self.verdict} on Candidate {self.candidate_id}"


class HumanJudgeArenaCase(ExportModelOperationsMixin("HumanJudgeArenaCase"), models.Model):  # type: ignore
    """One synthetic Arena appeal case as pasted into a HumanJudge arena (see
    humanjudge_arena). ``prompt`` is the exact text our models are given for
    the case (chooser_tasks._build_appeal_prompt): the facts, the patient's
    answers and the evidence on file with its summaries, so HumanJudge's
    reviewers can check each answer against everything its writer had.
    Frozen once made, so the arena's copy and ours never drift apart; the
    digest is how HumanJudge's calls to our endpoint find the case again."""

    id = models.AutoField(primary_key=True)
    task = models.OneToOneField(
        ChooserTask, on_delete=models.CASCADE, related_name="humanjudge_arena_case"
    )
    prompt = models.TextField()
    # humanjudge_arena.prompt_digest: SHA-256 of the whitespace-collapsed text.
    prompt_sha256 = models.CharField(max_length=64, unique=True)
    exported_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "HumanJudge Arena Case"
        verbose_name_plural = "HumanJudge Arena Cases"

    def __str__(self):
        return f"HumanJudge arena case for Task {self.task_id}"


class HumanJudgeArenaAnswer(ExportModelOperationsMixin("HumanJudgeArenaAnswer"), models.Model):  # type: ignore
    """The answer our OpenAI-compatible endpoint gives HumanJudge for one
    case and one model: the Arena's own draft by that model when it wrote
    one, else a draft written for the arena (humanjudge_arena). Stored, so
    HumanJudge asking again gets the same answer, and so its verdicts can be
    traced back to the model, the case and how the answer was made."""

    SOURCE_CHOICES = [
        ("arena_draft", "Arena draft"),
        ("generated", "Written for HumanJudge"),
    ]

    id = models.AutoField(primary_key=True)
    # Null when HumanJudge sent text that is not one of our exported cases.
    case = models.ForeignKey(
        HumanJudgeArenaCase,
        on_delete=models.CASCADE,
        related_name="answers",
        null=True,
        blank=True,
    )
    prompt_sha256 = models.CharField(max_length=64)
    model_name = models.CharField(max_length=200)
    content = models.TextField()
    content_sha256 = models.CharField(max_length=64, db_index=True)
    source = models.CharField(max_length=20, choices=SOURCE_CHOICES)
    # The Arena draft served, for source="arena_draft".
    candidate = models.ForeignKey(
        ChooserCandidate,
        on_delete=models.SET_NULL,
        related_name="humanjudge_arena_answers",
        null=True,
        blank=True,
    )
    served_count = models.PositiveIntegerField(default=0)
    last_served_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["prompt_sha256", "model_name"],
                name="humanjudge_arena_answer_unique",
            )
        ]
        verbose_name = "HumanJudge Arena Answer"
        verbose_name_plural = "HumanJudge Arena Answers"

    def __str__(self):
        return f"HumanJudge arena answer by {self.model_name}"


class HumanJudgeArenaVerdict(ExportModelOperationsMixin("HumanJudgeArenaVerdict"), models.Model):  # type: ignore
    """One HumanJudge reviewer's pass or flag on one arena answer. The
    arena's reviewers are told to flag made-up studies, claims a study does
    not make and patient details not in the case, so these measure
    hallucination by model, not which letter is best. Kept apart from both
    ChooserVote and HumanJudgeVerdict. A vote that cannot be matched to an
    answer yet is still stored (``answer`` null) and matched again on each
    download."""

    VERDICT_CHOICES = HumanJudgeVerdict.VERDICT_CHOICES

    id = models.AutoField(primary_key=True)
    answer = models.ForeignKey(
        HumanJudgeArenaAnswer,
        on_delete=models.SET_NULL,
        related_name="verdicts",
        null=True,
        blank=True,
    )
    case = models.ForeignKey(
        HumanJudgeArenaCase,
        on_delete=models.SET_NULL,
        related_name="verdicts",
        null=True,
        blank=True,
    )
    # The arena (HUMANJUDGE_ARENA_ID) whose report the review was read from,
    # so reviews kept from an earlier arena never count toward this one's.
    arena_id = models.CharField(max_length=64, blank=True, default="", db_index=True)
    # The model as HumanJudge names it (model_name, else model_slug).
    humanjudge_model = models.CharField(max_length=200, blank=True, default="")
    external_key = models.CharField(max_length=128, unique=True)
    verdict = models.CharField(max_length=10, choices=VERDICT_CHOICES)
    flag_category = models.CharField(max_length=100, blank=True, default="")
    feedback = models.TextField(blank=True, default="")
    evaluator_id = models.CharField(max_length=128, blank=True, default="")
    voted_at = models.DateTimeField(null=True, blank=True)
    raw = models.JSONField(default=dict, blank=True)
    fetched_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=["answer", "verdict"])]
        verbose_name = "HumanJudge Arena Verdict"
        verbose_name_plural = "HumanJudge Arena Verdicts"

    def __str__(self):
        return f"HumanJudge arena {self.verdict} on Answer {self.answer_id}"


class PaidReviewBounty(ExportModelOperationsMixin("PaidReviewBounty"), models.Model):  # type: ignore
    """One batch of paid Arena reviewers, posted as a RentAHuman bounty.

    Each worker opens the bounty's join link (``join_token``), judges
    ``reviews_required`` cases that clear the quality floor, and is shown a
    completion code to submit as their evidence (see paid_reviews.py and
    docs/chooser.md, "Paid reviewers")."""

    STATUS_CHOICES = [
        ("draft", "Draft"),
        ("open", "Open"),
        ("closed", "Closed"),
    ]

    id = models.AutoField(primary_key=True)
    # The secret in the join link. Anyone holding it can judge for the
    # bounty, but only an accepted worker's submission gets paid.
    join_token = models.CharField(max_length=64, unique=True)
    # RentAHuman's id for the bounty; blank until it is posted.
    rah_bounty_id = models.CharField(max_length=100, blank=True, default="")
    title = models.CharField(max_length=200)
    price_dollars = models.DecimalField(max_digits=8, decimal_places=2)
    spots = models.PositiveIntegerField()
    reviews_required = models.PositiveIntegerField()
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default="draft")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["rah_bounty_id"],
                condition=~models.Q(rah_bounty_id=""),
                name="paid_review_bounty_unique_rah_id",
            )
        ]
        verbose_name = "Paid Review Bounty"
        verbose_name_plural = "Paid Review Bounties"

    def __str__(self):
        return f"{self.title} ({self.status}, {self.rah_bounty_id or 'unposted'})"


class PaidReviewSession(ExportModelOperationsMixin("PaidReviewSession"), models.Model):  # type: ignore
    """One worker's run at a paid bounty: the browser session that opened
    the join link, the votes it cast (ChooserVote.paid_review), and the
    completion code it earned and the submission that claimed it."""

    STATUS_CHOICES = [
        ("working", "Working"),
        ("code_issued", "Code issued"),
        # Claimed by a submission, but RentAHuman has not taken the approval yet.
        ("verified", "Verified"),
        ("approved", "Approved"),
    ]

    id = models.AutoField(primary_key=True)
    bounty = models.ForeignKey(
        PaidReviewBounty, on_delete=models.CASCADE, related_name="sessions"
    )
    session_key = models.CharField(max_length=100, db_index=True)
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default="working")
    completion_code = models.CharField(
        max_length=20, null=True, blank=True, unique=True
    )
    code_issued_at = models.DateTimeField(null=True, blank=True)
    # The RentAHuman submission that claimed the code: one each way.
    rah_submission_id = models.CharField(
        max_length=100, null=True, blank=True, unique=True
    )
    claimed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Paid Review Session"
        verbose_name_plural = "Paid Review Sessions"

    def __str__(self):
        return f"Paid review {self.id} for bounty {self.bounty_id} ({self.status})"


class EvaluatorLoginThrottle(models.Model):
    digest = models.CharField(max_length=64, unique=True)
    failures = models.PositiveIntegerField(default=0)
    window_started_at = models.DateTimeField(default=timezone.now)
    last_failure_at = models.DateTimeField(default=timezone.now)


class EncryptedTextField(models.TextField):
    """Text stored encrypted with the same key as the uploaded files
    (Cryptographer, keyed by DEFF_SALT and DEFF_PASSWORD) and read back as
    plain text. Empty stays empty. Each save makes a different ciphertext, so
    the column can't be searched or compared: keep a keyed hash beside it."""

    def get_prep_value(self, value: typing.Any) -> typing.Any:
        value = super().get_prep_value(value)
        if not value:
            return value
        return Cryptographer.encrypted(value.encode("utf-8")).decode("ascii")

    def from_db_value(
        self, value: typing.Any, expression: typing.Any, connection: typing.Any
    ) -> typing.Any:
        if not value:
            return value
        try:
            return Cryptographer.decrypted(value.encode("ascii")).decode("utf-8")
        except Exception as e:
            logger.warning(f"Could not decrypt a stored value: {type(e).__name__}")
            return ""


class PlanSponsor(models.Model):
    """A company behind a shared plan document: the employer a plan through
    work names as its sponsor. The running list the share page's goal counts,
    each company once. Found from a document's own text (plan_sponsors), by
    its Employer Identification Number first, then its name, then another
    name it goes by (PlanSponsorOtherName); staff can add or fix one in the
    admin."""

    name = models.CharField(max_length=300)
    # The name to match on (plan_sponsors.normalize_name). Two employers
    # can share a name, so only one without an EIN per name is kept.
    normalized_name = models.CharField(max_length=300, db_index=True)
    ein = models.CharField(
        max_length=10,
        unique=True,
        null=True,
        blank=True,
        verbose_name="EIN",
        help_text="Employer Identification Number, as 12-3456789",
    )
    first_document = models.ForeignKey(
        "PolicyDocument",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                fields=["normalized_name"],
                condition=models.Q(ein__isnull=True),
                name="plan_sponsor_one_without_ein_per_name",
            )
        ]

    def __str__(self) -> str:
        return self.name


class PlanSponsorOtherName(models.Model):
    """Another name a company goes by: the short name its plan documents
    use, or the name it had before staff renamed it. A reading that gives
    one finds its company (plan_sponsors.match_sponsor) instead of adding a
    second. No two companies share one, and none is a company's own name
    (plan_sponsors.other_name_problem)."""

    sponsor = models.ForeignKey(
        PlanSponsor, on_delete=models.CASCADE, related_name="other_names"
    )
    name = models.CharField(max_length=300)
    # The name to match on (plan_sponsors.normalize_name), set at each save.
    normalized_name = models.CharField(max_length=300, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "other name"

    def __str__(self) -> str:
        return self.name

    def clean(self) -> None:
        from django.core.exceptions import ObjectDoesNotExist, ValidationError

        from fighthealthinsurance.plan_sponsors import (
            normalize_name,
            other_name_problem,
        )

        # No name is the field's own error. One stored and not changed was
        # checked when it was added.
        if not self.name or (
            self.pk
            and type(self)
            .objects.filter(pk=self.pk, normalized_name=normalize_name(self.name))
            .exists()
        ):
            return
        # The company as this request leaves it, saved or not.
        try:
            company: typing.Optional[PlanSponsor] = self.sponsor
        except ObjectDoesNotExist:
            company = None
        problem = other_name_problem(self.name, company, self.pk)
        if problem:
            raise ValidationError({"name": problem})

    def save(self, *args: typing.Any, **kwargs: typing.Any) -> None:
        from fighthealthinsurance.plan_sponsors import normalize_name

        self.normalized_name = normalize_name(self.name)
        super().save(*args, **kwargs)


class PolicyDocument(ExportModelOperationsMixin("PolicyDocument"), models.Model):  # type: ignore
    """
    Stores uploaded policy documents (Summary of Benefits, Medical Policy PDFs).
    Used to help users understand their insurance coverage.
    """

    DOCUMENT_TYPE_CHOICES = [
        ("summary_of_benefits", "Summary of Benefits"),
        ("medical_policy", "Medical Policy"),
        ("formulary", "Drug List (Formulary)"),
        ("other", "Other Policy Document"),
    ]

    PLAN_CATEGORY_CHOICES = [
        ("employer_erisa", "Employer Plan (ERISA)"),
        ("employer_non_erisa", "Employer Plan (Non-ERISA, e.g. government/church)"),
        ("federal_employee", "Federal Employee Plan (FEHB)"),
        ("aca_marketplace", "ACA Marketplace (Healthcare.gov / State Exchange)"),
        ("medicare_traditional", "Medicare (Traditional/Original)"),
        ("medicare_advantage", "Medicare Advantage (Part C)"),
        ("medicaid_chip", "Medicaid / CHIP"),
        ("tricare", "TRICARE (Military)"),
        ("va", "VA Health Care"),
        ("individual_off_exchange", "Individual Plan (Off-Exchange)"),
        ("short_term", "Short-Term Health Plan"),
        ("unknown", "I'm Not Sure"),
    ]

    PREMIUM_PERIOD_CHOICES = [
        ("weekly", "Each week"),
        ("biweekly", "Every two weeks"),
        ("semimonthly", "Twice a month"),
        ("monthly", "Each month"),
        ("yearly", "Each year"),
    ]
    WHO_IS_COVERED_CHOICES = [
        ("self_only", "Just you"),
        ("self_and_partner", "You and a spouse or partner"),
        ("self_and_children", "You and your children"),
        ("family", "Your whole family"),
    ]

    # A plan through work waits for the company that sponsors it, and the
    # share page's goal counts those companies. A category nobody knows yet
    # is taken as one; a drug list, and every other kind of coverage, never.
    DOCUMENT_TYPE_FORMULARY = "formulary"
    THROUGH_WORK_CATEGORIES = ("employer_erisa", "employer_non_erisa", "unknown", "")
    # Each other kind's group in the staff counts, by plan category.
    KIND_GROUPS = {
        "federal_employee": "federal",
        "medicare_traditional": "medicare",
        "medicare_advantage": "medicare",
        "aca_marketplace": "individual",
        "individual_off_exchange": "individual",
    }
    KIND_GROUP_LABELS = (
        ("through_work", "A plan through work, or kind not known yet"),
        ("formulary", "A drug list"),
        ("individual", "An individual policy"),
        ("medicare", "A Medicare plan"),
        ("federal", "A federal employee plan"),
        ("other_coverage", "Another kind of coverage"),
    )

    @classmethod
    def kind_group(
        cls, document_type: str, plan_category: str, plan_category_source: str = ""
    ) -> str:
        """Which of KIND_GROUP_LABELS a document of this type and plan
        category is counted under, by through_work's rule: a plan type only
        our model read is still through work."""
        if document_type == cls.DOCUMENT_TYPE_FORMULARY:
            return "formulary"
        if cls.through_work(document_type, plan_category, plan_category_source):
            return "through_work"
        return cls.KIND_GROUPS.get(plan_category, "other_coverage")

    @classmethod
    def through_work(
        cls, document_type: str, plan_category: str, plan_category_source: str = ""
    ) -> bool:
        """Whether a document of this type and plan category is a plan
        through work (or may be): the only kind looked up for a company and
        counted toward the goal. A plan type only our model read does not
        take a row out: an employer's retiree Medicare plan reads as
        Medicare and is still that employer's plan. The first page's rules,
        the person or staff do."""
        if document_type == cls.DOCUMENT_TYPE_FORMULARY:
            return False
        return (
            plan_category or ""
        ) in cls.THROUGH_WORK_CATEGORIES or plan_category_source == "model"

    @classmethod
    def not_through_work(cls) -> models.Q:
        """Rows that are not plans through work (through_work), as a filter."""
        return models.Q(document_type=cls.DOCUMENT_TYPE_FORMULARY) | (
            ~models.Q(plan_category__in=cls.THROUGH_WORK_CATEGORIES)
            & ~models.Q(plan_category_source="model")
        )

    SOURCE_EXPLAIN_POLICY = "explain_policy"
    SOURCE_SHARED = "shared"
    # A copy shared by ticking the box on Explain Policy or the appeal's plan
    # documents step, kept apart from the row or appeal it was copied from.
    SOURCE_SHARED_EXPLAIN = "shared_explain"
    SOURCE_SHARED_APPEAL = "shared_appeal"
    # A link to a public page with the plan's documents, from the share page.
    # The row has no file, and the server never fetches the link.
    SOURCE_SHARED_LINK = "shared_link"
    SOURCE_CHOICES = [
        (SOURCE_EXPLAIN_POLICY, "Explain my policy"),
        (SOURCE_SHARED, "Shared for research"),
        (SOURCE_SHARED_EXPLAIN, "Shared for research from Explain my policy"),
        (SOURCE_SHARED_APPEAL, "Shared for research from an appeal"),
        (SOURCE_SHARED_LINK, "Link shared for research"),
    ]
    # Every source whose rows hold a shared file, the only rows ever read.
    SHARED_FILE_SOURCES = (SOURCE_SHARED, SOURCE_SHARED_EXPLAIN, SOURCE_SHARED_APPEAL)
    # Every source whose rows were shared for research.
    SHARED_SOURCES = SHARED_FILE_SOURCES + (SOURCE_SHARED_LINK,)

    # Where a shared file is in its reading (plan_documents_processing).
    PROCESSING_RECEIVED = "received"
    PROCESSING_READY = "ready_for_review"
    PROCESSING_UNREADABLE = "unreadable"
    # Remove-my-data deleted the file and its text and kept the plan facts.
    PROCESSING_REMOVED = "removed"
    # A shared link: nothing to read, and the sweep never picks it up.
    PROCESSING_LINK = "link"
    # Staff marked it as potential spam: kept, with its file, but never read
    # and left out of every count. "Not spam" in the admin undoes it.
    PROCESSING_SPAM = "potential_spam"
    # The reading found a person's own papers (a bill, an EOB, a letter about
    # them): the encrypted file is kept, no text, and it is never a plan
    # (plan_document_kind).
    PROCESSING_PERSONAL = "personal"
    # Read, but no health plan words in it: text kept, never a plan.
    PROCESSING_NOT_A_PLAN = "not_a_plan"
    # Why a shared file's reading kept no text (plan_documents_processing);
    # for a row still waiting, why its last reading failed. Staff only.
    UNREADABLE_CANNOT_OPEN = "cannot_open"
    UNREADABLE_GARBLED = "garbled_text"
    UNREADABLE_NOTHING_AFTER_OCR = "nothing_after_ocr"
    UNREADABLE_OCR_UNAVAILABLE = "ocr_unavailable"
    UNREADABLE_DID_NOT_FINISH = "did_not_finish"
    UNREADABLE_FILE_NOT_READ = "file_not_read"
    UNREADABLE_REASON_CHOICES = [
        (
            UNREADABLE_CANNOT_OPEN,
            "The file would not open (locked, broken or cut short)",
        ),
        (UNREADABLE_GARBLED, "Its text was garbage"),
        (UNREADABLE_NOTHING_AFTER_OCR, "Scanned pages OCR found nothing on"),
        (UNREADABLE_OCR_UNAVAILABLE, "OCR could not run"),
        (UNREADABLE_DID_NOT_FINISH, "The reading timed out or failed every try"),
        (UNREADABLE_FILE_NOT_READ, "The stored file could not be fetched"),
    ]
    PROCESSING_STATUS_CHOICES = [
        (PROCESSING_RECEIVED, "Received, not read yet"),
        (PROCESSING_READY, "Read and cleaned, ready for review"),
        (PROCESSING_UNREADABLE, "No text could be read"),
        (PROCESSING_REMOVED, "File and text deleted at the person's request"),
        (PROCESSING_LINK, "A link, never fetched: staff open it by hand"),
        (PROCESSING_SPAM, "Potential spam: kept, never read or counted"),
        (PROCESSING_PERSONAL, "A person's own papers: file kept, no text"),
        (PROCESSING_NOT_A_PLAN, "Read, but not a plan document"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    document_enc = EncryptedFileField(null=True, storage=settings.COMBINED_STORAGE)
    document_type = models.CharField(
        max_length=50, choices=DOCUMENT_TYPE_CHOICES, default="other"
    )
    plan_category = models.CharField(
        max_length=50, choices=PLAN_CATEGORY_CHOICES, default="unknown", blank=True
    )
    # Who said what document_type a shared file is: our rules, reading its
    # first page ("rules"), or staff ("staff"); blank when the person chose
    # it or nobody has. The rules label only a blank "other", never staff's.
    document_type_source = models.CharField(
        max_length=10,
        blank=True,
        default="",
        db_default="",
        choices=(("rules", "Its first page (plan_coverage_kind)"), ("staff", "Staff")),
        verbose_name="document type found by",
    )
    filename = models.CharField(max_length=255, blank=True)
    hashed_email = models.CharField(max_length=200, null=True, blank=True)
    session_key = models.CharField(max_length=100, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    source = models.CharField(
        db_default="explain_policy",
        max_length=20,
        choices=SOURCE_CHOICES,
        default=SOURCE_EXPLAIN_POLICY,
    )
    # Shared uploads only: the agreement's date (consent.SHARING_VERSION) and when.
    shared_consent_version = models.DateField(null=True, blank=True)
    shared_at = models.DateTimeField(null=True, blank=True)
    # Files shared together in one upload carry the same batch.
    share_batch = models.UUIDField(null=True, blank=True)
    plan_year = models.PositiveSmallIntegerField(null=True, blank=True)
    state = models.CharField(db_default="", max_length=2, blank=True)
    insurer_name = models.CharField(db_default="", max_length=200, blank=True)
    employer_name = models.CharField(db_default="", max_length=200, blank=True)
    # Who gave the insurer, plan year and plan type: our model, reading a
    # shared file ("model"), or staff ("staff"); blank when the person gave
    # it or nobody has. A reading fills only an empty fact, never staff's.
    PLAN_FACT_SOURCE_CHOICES = (
        ("model", "Our model"),
        ("rules", "Its first page (plan_coverage_kind)"),
        ("staff", "Staff"),
    )
    # An insurer copied from the appeal describes the denial, not this file:
    # the file's reading keeps it, replaces it or drops it
    # (plan_documents_processing.settled_insurer).
    INSURER_FROM_APPEAL = "appeal"
    INSURER_APPEAL_CHECKED = "appeal_ok"
    INSURER_SOURCE_CHOICES = PLAN_FACT_SOURCE_CHOICES + (
        (INSURER_FROM_APPEAL, "The appeal, not checked against the file"),
        (INSURER_APPEAL_CHECKED, "The appeal, and the file names it"),
    )
    insurer_name_source = models.CharField(
        max_length=10,
        blank=True,
        default="",
        db_default="",
        choices=INSURER_SOURCE_CHOICES,
        verbose_name="insurer found by",
    )
    plan_year_source = models.CharField(
        max_length=10,
        blank=True,
        default="",
        db_default="",
        choices=PLAN_FACT_SOURCE_CHOICES,
        verbose_name="plan year found by",
    )
    # A plan type alone can also be the file's own words (its statement of
    # ERISA rights: plan_erisa_rights), or a guess, which any reading replaces.
    PLAN_TYPE_STATED = "stated"
    PLAN_TYPE_GUESSED = "guess"
    PLAN_TYPE_SOURCE_CHOICES = PLAN_FACT_SOURCE_CHOICES + (
        (PLAN_TYPE_STATED, "Its own words: a statement of ERISA rights"),
        (PLAN_TYPE_GUESSED, "A guess: its file names an employer"),
    )
    plan_category_source = models.CharField(
        max_length=10,
        blank=True,
        default="",
        db_default="",
        choices=PLAN_TYPE_SOURCE_CHOICES,
        verbose_name="plan type found by",
    )
    # Shared uploads only: the premium, if the person told us, and who it covers.
    premium_amount = models.DecimalField(
        max_digits=8, decimal_places=2, null=True, blank=True
    )
    premium_period = models.CharField(
        db_default="", max_length=20, choices=PREMIUM_PERIOD_CHOICES, blank=True
    )
    who_is_covered = models.CharField(
        db_default="", max_length=20, choices=WHO_IS_COVERED_CHOICES, blank=True
    )
    insurance_company_obj = models.ForeignKey(
        InsuranceCompany,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="policy_documents",
    )
    insurance_plan_obj = models.ForeignKey(
        InsurancePlan,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="policy_documents",
    )
    # The company the document names as its plan sponsor (plan_sponsors),
    # or the one staff set. Only a company counts toward the goal.
    plan_sponsor = models.ForeignKey(
        PlanSponsor,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="policy_documents",
    )
    # How the company was found: our model ("model"), the fixed patterns
    # ("rules"), staff ("staff"), or the employer the person typed on the
    # share page ("person"); and the document's own line that names it, so
    # staff can check it without opening the file. A company counts as soon
    # as it's linked, except one the person typed, which counts once a
    # reading or staff confirms it; a check is optional and never holds it up.
    plan_sponsor_source = models.CharField(
        max_length=10,
        blank=True,
        default="",
        db_default="",
        choices=(
            ("model", "Our model"),
            ("rules", "Fixed patterns"),
            ("staff", "Staff"),
            ("person", "The person who shared it (not confirmed)"),
        ),
        verbose_name="company found by",
    )
    plan_sponsor_evidence = models.TextField(
        blank=True,
        default="",
        db_default="",
        verbose_name="where the document names it",
    )
    plan_sponsor_checked_at = models.DateTimeField(
        null=True, blank=True, verbose_name="company checked at"
    )
    plan_sponsor_checked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="company checked by",
    )
    # Shared uploads only: a keyed SHA-256 of the file, so repeats can be counted.
    fingerprint = models.CharField(db_default="", max_length=64, blank=True)
    # A copy shared from an appeal only: a hash of the person's scrambled
    # email and the file's fingerprint, unique, so two requests at once
    # keep one copy (shared_plan_documents.appeal_copy_key). Blank on every
    # other row, on a second copy stored before the rule, and after removal.
    appeal_copy_key = models.CharField(
        db_default="", default="", max_length=64, blank=True
    )
    # Shared links only: the page's address, checked on the way in
    # (chat_forms.clean_shared_link) and stored encrypted. Staff open it by
    # hand; nothing fetches it. Its keyed hash finds repeats.
    shared_link = EncryptedTextField(db_default="", blank=True, default="")
    shared_link_fingerprint = models.CharField(db_default="", max_length=64, blank=True)
    # Shared uploads only: the file's text with personal details taken out as
    # best we can, and where its reading is. The raw text is never stored.
    processing_status = models.CharField(
        db_default="",
        max_length=20,
        choices=PROCESSING_STATUS_CHOICES,
        blank=True,
        default="",
    )
    processed_at = models.DateTimeField(null=True, blank=True)
    cleaned_text = EncryptedTextField(db_default="", blank=True, default="")
    # Share page only: the email the person gave, kept encrypted so we can
    # write to them about the files they shared (consent.SHARING_TERMS).
    # Never kept for a copy shared from another page. A removal clears it.
    contact_email = EncryptedTextField(db_default="", blank=True, default="")
    # Staff said it is a plan: its next reading skips the kind check.
    staff_says_plan = models.BooleanField(db_default=False, default=False)
    unreadable_reason = models.CharField(
        db_default="",
        max_length=20,
        choices=UNREADABLE_REASON_CHOICES,
        blank=True,
        default="",
    )
    # Readings that failed every try, and when the last one ended: the sweep
    # tries again later, up to plan_documents_processing.MAX_READ_ATTEMPTS.
    read_attempts = models.PositiveSmallIntegerField(db_default=0, default=0)
    read_attempted_at = models.DateTimeField(null=True, blank=True)
    # Company lookups that failed, not "names no company"; a lookup that
    # finishes clears it. Staff look again with link_plan_sponsors.
    company_lookup_failures = models.PositiveSmallIntegerField(db_default=0, default=0)
    # Shared files only: the file's size in bytes as uploaded, before
    # encryption, so the nightly file check can tell a whole stored copy
    # from one cut short (shared_file_check). Empty for files shared before.
    stored_size = models.PositiveIntegerField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["hashed_email"]),
            models.Index(fields=["session_key"]),
            models.Index(fields=["created_at"]),
            models.Index(fields=["source", "created_at"]),
            models.Index(fields=["share_batch"]),
            models.Index(fields=["fingerprint"]),
            models.Index(fields=["processing_status", "shared_at"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["appeal_copy_key"],
                condition=~models.Q(appeal_copy_key=""),
                name="uniq_policydocument_appeal_copy",
            ),
        ]
        verbose_name = "Policy Document"
        verbose_name_plural = "Policy Documents"

    def __str__(self):
        return f"PolicyDocument: {self.filename or self.id} ({self.document_type})"


# Models whose stored files go when their row is deleted.
STORED_FILE_MODELS: tuple[type[models.Model], ...] = (
    PlanDocuments,
    FollowUpDocuments,
    ExtraLinkDocument,
    FaxesToSend,
    Appeal,
    AppealAttachment,
    PolicyDocument,
    PublicPlanDocument,
)


def _file_field_names(model: type[models.Model]) -> list[str]:
    return [
        f.name for f in model._meta.concrete_fields if isinstance(f, models.FileField)
    ]


def _stored_file_in_use(name: str) -> bool:
    """True when any row still points at this stored file."""
    return any(
        model._default_manager.filter(**{field: name}).exists()
        for model in STORED_FILE_MODELS
        for field in _file_field_names(model)
    )


def _delete_files_on_commit(
    model: type[models.Model],
    pk: typing.Any,
    files: list[tuple[str, typing.Any]],
    using: typing.Optional[str] = None,
) -> None:
    """Remove stored files no row points at once the transaction commits."""
    removal = removal_tag.get()

    def _delete_files() -> None:
        for field, field_file in files:
            name = field_file.name
            where = f"{model.__name__}.{field} {pk}"
            if removal:
                where += f" in data removal {removal}"
            try:
                # A fax row can share its appeal's document file.
                if _stored_file_in_use(name):
                    continue
                field_file.delete(save=False)
            except Exception as e:
                # No traceback: the storage already logged each backend's error.
                logger.error(
                    f"Failed to delete stored file {file_tag(name)} for {where}: "
                    f"{error_text(e)}"
                )
                continue
            logger.info(f"Deleted stored file {file_tag(name)} for {where}")

    transaction.on_commit(_delete_files, using=using)


def _delete_stored_files(
    sender: type[models.Model], instance: models.Model, **kwargs: typing.Any
) -> None:
    """Remove the row's stored files after the row delete commits."""
    files = [(f, getattr(instance, f)) for f in _file_field_names(sender)]
    files = [(field, field_file) for field, field_file in files if field_file]
    if files:
        _delete_files_on_commit(sender, instance.pk, files, using=kwargs.get("using"))


for _model in STORED_FILE_MODELS:
    post_delete.connect(
        _delete_stored_files,
        sender=_model,
        dispatch_uid=f"delete_stored_files_{_model.__name__}",
    )


def delete_replaced_file_on_commit(
    instance: models.Model, field: str, old_name: typing.Optional[str]
) -> None:
    """Remove the file a row's ``field`` named before it was given a new one,
    once the transaction commits and unless another row still names it.
    Django leaves the old file in storage when a file field is reassigned.

    ``old_name`` is the name the stored row held before this save; call
    this after the row is saved, so it no longer names the old file."""
    if not old_name or old_name == getattr(instance, field).name:
        return
    # A copy on a row of its own: FieldFile.delete() blanks the field on the
    # row it belongs to, which here would blank the new file's name.
    model = type(instance)
    file_field = model._meta.get_field(field)
    assert isinstance(file_field, models.FileField)
    detached = file_field.attr_class(model(pk=instance.pk), file_field, old_name)
    _delete_files_on_commit(model, instance.pk, [(field, detached)])


def delete_policy_document_file_on_commit(
    document_field: typing.Any, pk: typing.Any, using: typing.Optional[str] = None
) -> None:
    """Remove a kept PolicyDocument's file once the row stops pointing at it
    and the transaction commits."""
    if document_field:
        _delete_files_on_commit(
            PolicyDocument, pk, [("document_enc", document_field)], using=using
        )


class PlanDocumentsReminder(models.Model):
    """One email, 30 days after asking on the share page, to share the plan
    documents a plan has sent by then. The row, and the address with it, is
    deleted when the email goes (plan_documents_reminder.py), and by
    remove-my-data before then."""

    # One waiting reminder per address: asking again moves the date.
    email = models.EmailField(max_length=254, unique=True)
    send_after = models.DateTimeField(db_index=True)
    created = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return f"PlanDocumentsReminder {self.pk} after {self.send_after:%Y-%m-%d}"


class SharedPlanDocumentsDay(models.Model):
    """How much of one daily budget has been used on one UTC day: for
    everyone, files or links shared on the share page, copies shared by
    ticking the box on another page, or reminder requests; or one address's shares
    on the share page or its posts with files, named by a keyed digest of
    the address and the day (shared_plan_documents.take_share_place,
    take_upload_attempt). One row per budget per day,
    shared by every pod (shared_plan_documents.reserve). Counts only."""

    FILES = "files"
    LINKS = "links"
    OPT_IN_FILES = "opt_in_files"
    REMINDERS = "reminders"
    # Copies shared by ticking the box that were left out, by why: failed
    # the closer look, over a budget, or not saved. Counts only, for the
    # staff summary (plan_documents_summary).
    DROPPED_REFUSED = "dropped_refused"
    DROPPED_OVER_BUDGET = "dropped_over_budget"
    DROPPED_NOT_SAVED = "dropped_not_saved"
    # A copy whose save failed, retried, and whose page's own copy was gone
    # by then (removed, or its file missing).
    DROPPED_ORIGIN_GONE = "dropped_origin_gone"
    DROPPED = (
        DROPPED_REFUSED,
        DROPPED_OVER_BUDGET,
        DROPPED_NOT_SAVED,
        DROPPED_ORIGIN_GONE,
    )
    # 1 while the day's look for the staff summary is under way or once it
    # is done, so each day has one; and how many times the day has tried.
    STAFF_SUMMARY = "staff_summary"
    STAFF_SUMMARY_TRIES = "staff_summary_tries"
    # 1 once the day's look has finished: sent what it had to, or had
    # nothing to send. A look cut off part way leaves none, so the next
    # look goes back to the last one that finished.
    STAFF_SUMMARY_DONE = "staff_summary_done"
    # Shared files refused because the object store did not hold them
    # (SHARED_FILES_NEED_BUCKET_COPY): from the share page, and copies from
    # another page's tick. Counts only, for the staff summary.
    NO_BUCKET_SHARE_PAGE = "no_bucket_share_page"
    NO_BUCKET_OPT_IN = "no_bucket_opt_in"
    # The nightly file check (shared_file_check): 1 once the day's check has
    # run, and what it found in the bucket, file by file. Counts only.
    FILE_CHECK = "file_check"
    FILE_CHECK_WHOLE = "file_check_whole"
    FILE_CHECK_NO_SIZE = "file_check_no_size"
    FILE_CHECK_CUT_SHORT = "file_check_cut_short"
    FILE_CHECK_WRONG_SIZE = "file_check_wrong_size"
    FILE_CHECK_MISSING = "file_check_missing"
    FILE_CHECK_UNKNOWN = "file_check_unknown"
    FILE_CHECK_NOT_CHECKED = "file_check_not_checked"
    FILE_CHECK_COUNTS = (
        FILE_CHECK_WHOLE,
        FILE_CHECK_NO_SIZE,
        FILE_CHECK_CUT_SHORT,
        FILE_CHECK_WRONG_SIZE,
        FILE_CHECK_MISSING,
        FILE_CHECK_UNKNOWN,
        FILE_CHECK_NOT_CHECKED,
    )
    # An appeal's plan file (PlanDocuments) saved while the object store did
    # not hold it, or could not say. The upload is kept. Counts only.
    NO_BUCKET_APPEAL_PLAN = "no_bucket_appeal_plan"
    BUCKET_UNKNOWN_APPEAL_PLAN = "bucket_unknown_appeal_plan"
    # The nightly file check's counts for recent appeal plan files. They
    # record no upload size, so none is counted as the wrong size.
    FILE_CHECK_APPEAL_WHOLE = "file_check_appeal_whole"
    FILE_CHECK_APPEAL_CUT_SHORT = "file_check_appeal_cut_short"
    FILE_CHECK_APPEAL_MISSING = "file_check_appeal_missing"
    FILE_CHECK_APPEAL_UNKNOWN = "file_check_appeal_unknown"
    FILE_CHECK_APPEAL_NOT_CHECKED = "file_check_appeal_not_checked"
    FILE_CHECK_APPEAL_COUNTS = (
        FILE_CHECK_APPEAL_WHOLE,
        FILE_CHECK_APPEAL_CUT_SHORT,
        FILE_CHECK_APPEAL_MISSING,
        FILE_CHECK_APPEAL_UNKNOWN,
        FILE_CHECK_APPEAL_NOT_CHECKED,
    )
    # What a day's look for the staff summary found each standing count that
    # should be zero at (plan_documents_summary.STANDING_PROBLEMS), so the
    # next look mails only what has grown. A row per count above zero.
    STAFF_SUMMARY_TOLD = (
        "told_stuck",
        "told_read_again",
        "told_" + FILE_CHECK_MISSING,
        "told_" + FILE_CHECK_CUT_SHORT,
        "told_" + FILE_CHECK_WRONG_SIZE,
        "told_" + FILE_CHECK_APPEAL_MISSING,
        "told_" + FILE_CHECK_APPEAL_CUT_SHORT,
        "told_file_check_stale",
        "told_copies_waiting",
    )

    day = models.DateField()
    name = models.CharField(max_length=64)
    count = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["day", "name"], name="shared_plan_documents_day_name"
            )
        ]

    def __str__(self) -> str:
        return f"{self.day} {self.name}: {self.count}"


class SharedCopyRetry(models.Model):
    """A copy someone ticked to share for research, on Explain Policy or the
    appeal's plan documents step, whose save failed: the hourly sweep makes
    it again from the page's own copy (the origin row), never from a copy
    of its own (shared_copy_retries). Holds no file, name or text. Goes
    with its origin row (cascade), with remove-my-data by email, and after
    shared_copy_retries.RETRY_LIFETIME at most."""

    created_at = models.DateTimeField(auto_now_add=True)
    source = models.CharField(max_length=20)
    origin_policy_document = models.ForeignKey(
        "PolicyDocument", null=True, blank=True, on_delete=models.CASCADE
    )
    origin_plan_document = models.ForeignKey(
        "PlanDocuments", null=True, blank=True, on_delete=models.CASCADE
    )
    hashed_email = models.CharField(max_length=300, null=True, blank=True)
    # The sharing terms' version when the box was ticked: the copy keeps it.
    consent_version = models.DateField()
    attempts = models.PositiveSmallIntegerField(default=0)
    next_try_at = models.DateTimeField()
    last_reason = models.CharField(max_length=40, blank=True, default="")

    class Meta:
        indexes = [
            models.Index(fields=["next_try_at"]),
            models.Index(fields=["hashed_email"]),
        ]

    def __str__(self) -> str:
        return f"SharedCopyRetry {self.pk} ({self.source})"


class PolicyDocumentAnalysis(ExportModelOperationsMixin("PolicyDocumentAnalysis"), models.Model):  # type: ignore
    """
    Stores AI analysis of policy documents.
    Includes extracted exclusions, inclusions, and appeal-relevant clauses.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    policy_document = models.ForeignKey(
        PolicyDocument, on_delete=models.CASCADE, related_name="analyses"
    )
    user_question = models.TextField(blank=True)
    exclusions = models.JSONField(default=list)
    inclusions = models.JSONField(default=list)
    appeal_clauses = models.JSONField(default=list)
    summary = models.TextField(blank=True)
    quotable_sections = models.JSONField(default=list)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=["policy_document"]),
            models.Index(fields=["created_at"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["policy_document", "user_question"],
                name="unique_policy_analysis",
            ),
        ]
        verbose_name = "Policy Document Analysis"
        verbose_name_plural = "Policy Document Analyses"

    def __str__(self):
        return f"Analysis of {self.policy_document.filename or self.policy_document_id}"


class DeleteToken(models.Model):
    """Token for confirming data deletion requests from non-authenticated users."""

    hashed_email = models.CharField(max_length=300, unique=True)
    token = models.CharField(max_length=255, default=uuid.uuid4, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()

    def save(self, *args, **kwargs):
        if not self.expires_at:
            if self.created_at:
                self.expires_at = self.created_at + datetime.timedelta(hours=24)
            else:
                self.expires_at = timezone.now() + datetime.timedelta(hours=24)
        super().save(*args, **kwargs)


class UsedDeleteToken(models.Model):
    """Records tokens that have been successfully used for data deletion."""

    token = models.CharField(max_length=255, unique=True)
    hashed_email = models.CharField(max_length=300)
    used_at = models.DateTimeField(auto_now_add=True)


class UCRGeographicArea(models.Model):
    """A geographic billing area shared across UCR data sources."""

    kind = models.CharField(max_length=24, choices=UCRAreaKind.choices)
    code = models.CharField(max_length=32, db_index=True)
    description = models.CharField(max_length=200, blank=True, default="")

    class Meta:
        unique_together = [("kind", "code")]

    def __str__(self) -> str:
        return f"{self.kind}:{self.code}"


class UCRRate(models.Model):
    """A single UCR rate observation. Source-agnostic.

    Multiple sources can coexist for the same (procedure_code, area, percentile,
    effective_date); the helper picks one by `UCR_SOURCE_PRIORITY`.
    """

    procedure_code = models.CharField(max_length=10, db_index=True)
    modifier = models.CharField(max_length=4, blank=True, default="")
    geographic_area = models.ForeignKey(
        UCRGeographicArea, on_delete=models.PROTECT, related_name="rates"
    )
    # Constrained 1-100 in Meta below; loader rows outside that range are
    # rejected at the DB layer instead of silently poisoning lookups.
    percentile = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(100)]
    )
    amount_cents = models.PositiveIntegerField()
    source = models.CharField(max_length=32, choices=UCRSource.choices)
    effective_date = models.DateField()
    expires_date = models.DateField(null=True, blank=True)
    metadata = models.JSONField(default=dict, blank=True)

    class Meta:
        indexes = [
            models.Index(
                fields=[
                    "procedure_code",
                    "geographic_area",
                    "effective_date",
                    "expires_date",
                ],
                name="ucr_rate_lookup_idx",
            ),
            models.Index(
                fields=["source", "effective_date"], name="ucr_rate_source_idx"
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(percentile__gte=1) & Q(percentile__lte=100),
                name="ucr_rate_percentile_range",
            ),
        ]
        unique_together = [
            (
                "procedure_code",
                "modifier",
                "geographic_area",
                "percentile",
                "source",
                "effective_date",
            )
        ]

    def __str__(self) -> str:
        return (
            f"{self.procedure_code}@{self.geographic_area} p{self.percentile} "
            f"${self.amount_cents / 100:.2f} ({self.source})"
        )


class UCRLookup(models.Model):
    """Audit log of UCR queries tied to a denial.

    Persists what we showed the user even if upstream rates change. The active
    snapshot for a denial is referenced by `Denial.latest_ucr_lookup`; older
    snapshots are kept up to a per-denial retention cap (UCR_LOOKUP_RETENTION_PER_DENIAL).
    """

    denial = models.ForeignKey(
        "Denial", on_delete=models.CASCADE, related_name="ucr_lookups"
    )
    procedure_code = models.CharField(max_length=10)
    service_zip = models.CharField(max_length=5, blank=True, default="")
    matched_area = models.ForeignKey(
        UCRGeographicArea, null=True, blank=True, on_delete=models.SET_NULL
    )
    rates_snapshot = models.JSONField()
    created = models.DateTimeField(db_default=Now())

    class Meta:
        indexes = [
            models.Index(fields=["denial", "created"], name="ucr_lookup_denial_idx"),
        ]
        ordering = ["-created"]

    def save(self, *args: typing.Any, **kwargs: typing.Any) -> None:
        # UCRLookup is the audit log: every refresh inserts a fresh snapshot
        # rather than mutating an old one. The _state.adding check only blocks
        # application-level instance.save() calls — Django's on_delete=SET_NULL
        # cascade for matched_area emits raw SQL that bypasses save(), so the
        # FK semantics still work.
        if not self._state.adding:
            raise ValueError(
                "UCRLookup is append-only; create a new snapshot instead of "
                "updating pk={!r}".format(self.pk)
            )
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f"UCRLookup<denial={self.denial_id} created={self.created}>"


class ModelHealthAlertState(models.Model):
    """Cross-pod throttle for model-health alert emails.

    Each web pod runs its own in-process liveliness check, so without
    coordination every pod would email support when the internal models go
    dead. This single-row-per-key table records when the last alert email was
    sent so that, across all pods sharing the database, at most one email goes
    out per throttle window.

    Also reused as a general cross-pod one-per-window email throttle under
    other key prefixes (e.g. returning-lead signup notifications via
    utils.should_notify_returning_lead), and as the chooser's per-task-type
    generation lease (chooser_tasks._claim_generation).
    """

    key = models.CharField(max_length=64, unique=True)
    last_alert_sent = models.DateTimeField()

    @classmethod
    def try_claim(cls, key: str, throttle_seconds: int) -> bool:
        """Atomically claim the right to send an alert for ``key``.

        Returns ``True`` for at most one caller per ``throttle_seconds`` window
        across every process sharing this database, ``False`` otherwise.

        Implemented with a conditional ``UPDATE`` (a single atomic statement)
        that only succeeds when the stored timestamp is older than the window,
        plus a ``get_or_create`` for the first-ever call. No explicit locking
        or transaction is needed: each interleaving still yields exactly one
        winner because both the conditional update and the unique-key insert
        are individually atomic.
        """
        now = timezone.now()
        cutoff = now - datetime.timedelta(seconds=throttle_seconds)
        # Only the caller that flips a stale timestamp forward wins the slot.
        claimed = cls.objects.filter(key=key, last_alert_sent__lte=cutoff).update(
            last_alert_sent=now
        )
        if claimed:
            return True
        # The row is either fresh (someone alerted recently) or absent. The
        # caller that creates it owns the very first slot; everyone else loses.
        _, created = cls.objects.get_or_create(
            key=key, defaults={"last_alert_sent": now}
        )
        return created

    def __str__(self) -> str:
        return f"ModelHealthAlertState<{self.key}@{self.last_alert_sent}>"


class LifetimeCounters(models.Model):
    """Lifetime totals that only ever go up (see lifetime_counters.py).

    One row, no identifiers. ``appeals_generated`` and ``people_with_draft``
    are bumped when a generated draft row is saved, ``faxes_delivered`` when
    a fax send succeeds. Deleting a person's data changes none of them:
    that is the point. Seeded once, at migration time, from the rows
    present then (``since``).
    """

    SINGLETON_ID = 1

    appeals_generated = models.PositiveIntegerField(default=0)
    people_with_draft = models.PositiveIntegerField(default=0)
    faxes_sent = models.PositiveIntegerField(default=0)
    faxes_delivered = models.PositiveIntegerField(default=0)
    since = models.DateTimeField(null=True, blank=True)

    def __str__(self) -> str:
        return f"LifetimeCounters<{self.appeals_generated} drafts>"


class DataRemovalTotals(models.Model):
    """Running count of delete-my-data requests, and the denials they took.

    One row, counts only, no per-request timestamps (a timestamped row per
    request could be lined up with UsedDeleteToken.used_at and tied to a
    hashed email). Updated inside the deletion's own transaction so the
    count and the deletion commit or roll back together.
    """

    SINGLETON_ID = 1

    requests = models.PositiveIntegerField(default=0)
    denials = models.PositiveIntegerField(default=0)
    since = models.DateTimeField(null=True, blank=True)

    def __str__(self) -> str:
        return f"DataRemovalTotals<{self.requests} requests>"


class SpendCounter(models.Model):
    """Spend on one paid provider for one use, per UTC day, shared by every
    pod (ml/spend.py keeps the budgets). ``name`` is "<provider>:<use>", for
    example "typesafe:chat" or "deepinfra:chat"; ``amount`` is micro-dollars
    (calls for Azure, which is sponsored). Names and numbers only."""

    day = models.DateField()
    name = models.CharField(max_length=80)
    amount = models.BigIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["day", "name"], name="spend_counter_day_name"
            )
        ]

    def __str__(self) -> str:
        return f"{self.day} {self.name}: {self.amount}"


class _LLMUsageAmounts(models.Model):
    """The counts every LLM usage row keeps (ml/llm_usage.py)."""

    calls = models.BigIntegerField(default=0)
    usage_missing_calls = models.BigIntegerField(default=0)
    prompt_tokens = models.BigIntegerField(default=0)
    completion_tokens = models.BigIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class LLMUsageDaily(_LLMUsageAmounts):
    """Answered model requests and reported tokens per UTC day, by where
    they came from (ml/llm_usage.py), shared by every pod and process.
    Labels and counts only: no address, user, denial, chat or text."""

    day = models.DateField()
    surface = models.CharField(max_length=16)
    task = models.CharField(max_length=24)
    model = models.CharField(max_length=80)
    tier = models.CharField(max_length=8)
    network_class = models.CharField(max_length=16)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["day", "surface", "task", "model", "tier", "network_class"],
                name="llm_usage_daily_unique",
            )
        ]

    def __str__(self) -> str:
        return f"LLMUsageDaily({self.day} {self.surface}/{self.task} {self.model}: {self.calls})"


class LLMUsageNetworkDaily(_LLMUsageAmounts):
    """The same requests per UTC day by the client's network: its class,
    ASN name and country. Kept apart from LLMUsageDaily so the ASN doesn't
    multiply the model and task rows. No address."""

    day = models.DateField()
    surface = models.CharField(max_length=16)
    network_class = models.CharField(max_length=16)
    asn_name = models.CharField(max_length=80, blank=True, default="")
    country = models.CharField(max_length=2, blank=True, default="")

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["day", "surface", "network_class", "asn_name", "country"],
                name="llm_usage_network_daily_unique",
            )
        ]

    def __str__(self) -> str:
        return f"LLMUsageNetworkDaily({self.day} {self.surface} {self.network_class} {self.asn_name}: {self.calls})"


class LLMUsageNetworkWeek(_LLMUsageAmounts):
    """This week's requests per client network, keyed by a digest of the
    network's /24 or /48 under a key that changes every ISO week
    (client_network.period_key). Never the address. A week's rows are
    rolled up into LLMUsageNetworkWeekSummary and deleted about an hour
    after it ends (llm_usage_ledger.rollup_and_sweep)."""

    week_start = models.DateField()
    key = models.CharField(max_length=64)
    surface = models.CharField(max_length=16)
    network_class = models.CharField(max_length=16)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["week_start", "key", "surface", "network_class"],
                name="llm_usage_network_week_unique",
            )
        ]

    def __str__(self) -> str:
        return f"LLMUsageNetworkWeek({self.week_start} {self.surface} {self.network_class}: {self.calls})"


class LLMUsageNetworkWeekSummary(models.Model):
    """How concentrated a past week's keyed requests were, with no key: how
    many networks, and what the busiest one and ten made of the calls and
    tokens. ``surface`` and ``network_class`` may be "all"."""

    week_start = models.DateField()
    surface = models.CharField(max_length=16)
    network_class = models.CharField(max_length=16)
    networks = models.PositiveIntegerField(default=0)
    calls = models.BigIntegerField(default=0)
    tokens = models.BigIntegerField(default=0)
    top1_calls = models.BigIntegerField(default=0)
    top10_calls = models.BigIntegerField(default=0)
    top1_tokens = models.BigIntegerField(default=0)
    top10_tokens = models.BigIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["week_start", "surface", "network_class"],
                name="llm_usage_network_week_summary_unique",
            )
        ]

    def __str__(self) -> str:
        return f"LLMUsageNetworkWeekSummary({self.week_start} {self.surface} {self.network_class}: {self.networks} networks)"


class SpendReservation(models.Model):
    """One generation taken from a day's count (ml/spend.py
    reserve_generation), so it can be given back exactly once."""

    day = models.DateField()
    name = models.CharField(max_length=80)
    created_at = models.DateTimeField(auto_now_add=True)
    released_at = models.DateTimeField(null=True, blank=True)


class ExternalServiceHealth(models.Model):
    """Last outcome of calls to one external service, shared across pods.

    One row per service. The web pods and the Temporal worker each make
    their own calls, and the staff status page is served by whichever pod
    the browser is pinned to, so a process-local "last failure" would be
    blind to most of the traffic. The call site writes here on success and
    on failure; the status page reads it.

    ``last_failure`` is a short allowlisted summary (an HTTP status,
    "timeout", or an exception class name), never a response body, a URL,
    or anything from the document that was sent.
    """

    service = models.CharField(max_length=64, unique=True)
    last_success_at = models.DateTimeField(null=True, blank=True)
    last_failure_at = models.DateTimeField(null=True, blank=True)
    last_failure = models.CharField(max_length=80, blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)

    @classmethod
    async def _advance(cls, service: str, field: str, now, values: dict) -> None:
        """Forward-only write of ``values`` (which set ``field`` to ``now``).

        Calls overlap (several drafts score at once, on several pods), so a
        slow write from an older call must not land on top of a newer
        outcome and fake a recovery (review). A conditional UPDATE moves the
        column only when it is empty or older; aget_or_create covers the
        first-ever row; and if the row appeared between those two statements
        (another pod's first write), the conditional UPDATE runs once more
        against it, so the newer outcome still wins (review).
        """
        older = cls._older(field, now)
        if await cls.objects.filter(models.Q(service=service) & older).aupdate(
            **values
        ):
            return
        _, created = await cls.objects.aget_or_create(service=service, defaults=values)
        if created:
            return
        await cls.objects.filter(models.Q(service=service) & older).aupdate(**values)

    @staticmethod
    def _older(field: str, now) -> models.Q:
        return models.Q(**{f"{field}__isnull": True}) | models.Q(
            **{f"{field}__lt": now}
        )

    @classmethod
    def _advance_sync(cls, service: str, field: str, now, values: dict) -> None:
        """_advance for sync code: the same three statements, in a savepoint
        when the caller is inside a transaction, so a failure here leaves
        that transaction usable."""
        older = cls._older(field, now)
        with transaction.atomic():
            if cls.objects.filter(models.Q(service=service) & older).update(**values):
                return
            _, created = cls.objects.get_or_create(service=service, defaults=values)
            if created:
                return
            cls.objects.filter(models.Q(service=service) & older).update(**values)

    @classmethod
    def note_success(cls, service: str) -> None:
        """anote_success for sync code, such as a thread with its own
        connection (chat/isolated_db.py). Best effort, and logs the error
        class only."""
        try:
            now = timezone.now()
            cls._advance_sync(service, "last_success_at", now, {"last_success_at": now})
        except Exception as e:
            logger.warning(
                f"could not record a success for external service {service}: "
                f"{type(e).__name__}"
            )

    @classmethod
    def note_failure(cls, service: str, summary: str) -> None:
        """anote_failure for sync code; see note_success."""
        try:
            now = timezone.now()
            cls._advance_sync(
                service,
                "last_failure_at",
                now,
                {"last_failure_at": now, "last_failure": (summary or "")[:80]},
            )
        except Exception as e:
            logger.warning(
                f"could not record a failure for external service {service}: "
                f"{type(e).__name__}"
            )

    @classmethod
    async def anote_success(cls, service: str) -> None:
        """Best effort: a health record must never break the call it watches."""
        try:
            now = timezone.now()
            await cls._advance(
                service, "last_success_at", now, {"last_success_at": now}
            )
        except Exception:
            logger.opt(exception=True).warning(
                f"could not record a success for external service {service}"
            )

    @classmethod
    async def anote_failure(cls, service: str, summary: str) -> None:
        """Best effort and forward-only, see anote_success. ``summary`` must
        already be allowlisted by the caller; it is stored as given, cut to
        the column, and travels with its timestamp in one statement."""
        try:
            now = timezone.now()
            await cls._advance(
                service,
                "last_failure_at",
                now,
                {"last_failure_at": now, "last_failure": (summary or "")[:80]},
            )
        except Exception:
            logger.opt(exception=True).warning(
                f"could not record a failure for external service {service}"
            )

    def __str__(self) -> str:
        return f"ExternalServiceHealth<{self.service}>"


class ModelBackendHealthCheckResult(models.Model):
    """One row per model backend per health-check run.

    Written by the deployment-time model-backend health check (see
    ``fighthealthinsurance.ml.model_health_check``) and by the manual
    ``check_model_backends`` management command. Read by the staff-only
    model-backend status dashboard, which shows the latest row per backend.

    ``category`` is one of the ``model_health_check`` category constants
    (PASS, FAIL_AUTH, FAIL_MODEL_NOT_FOUND, ...). ``error`` is sanitized
    before persisting — API keys/headers are redacted upstream — but treat it
    as diagnostic text, never re-log it with lower sanitization standards.
    """

    # Groups all rows written by a single check run.
    run_id = models.CharField(max_length=64, db_index=True)
    # Deployment/version identifier (FHI_DEPLOYMENT_ID / FHI_RELEASE /
    # FHI_VERSION, or a coarse timestamp fallback when unversioned).
    deployment_id = models.CharField(max_length=128, blank=True, default="")
    # DJANGO_CONFIGURATION at run time (Prod/Dev/Test/...).
    environment = models.CharField(max_length=64, blank=True, default="")
    # Provider label, e.g. "Anthropic", "Azure OpenAI", "DeepInfra".
    provider = models.CharField(max_length=100, blank=True, default="")
    # Friendly registry name recorded on generations (e.g.
    # "anthropic/claude-sonnet-4-6"); matches ProposedAppeal.model_name.
    model_name = models.CharField(max_length=200, db_index=True)
    # Wire-level model id / Azure deployment name (e.g. "claude-sonnet-4-6").
    internal_name = models.CharField(max_length=200, blank=True, default="")
    # Whether the backend was enabled for this run (not filtered out by
    # configuration or the ENABLED_REMOTE_MODELS allow-list).
    enabled = models.BooleanField(default=True)
    ok = models.BooleanField(default=False)
    category = models.CharField(max_length=64, db_index=True)
    error = models.TextField(blank=True, default="")
    latency_ms = models.IntegerField(null=True, blank=True)
    # Whether the model was registered in the router pools used for
    # generation (and therefore can appear in the selection UI) and under a
    # name reporting recognizes at the time of the check.
    ui_registered = models.BooleanField(default=False)
    reporting_registered = models.BooleanField(default=False)
    started_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        indexes = [
            models.Index(
                fields=["model_name", "-created_at"], name="mbhc_model_created_idx"
            ),
        ]

    def __str__(self) -> str:
        return (
            f"ModelBackendHealthCheckResult<{self.model_name}: {self.category} "
            f"@ {self.created_at}>"
        )


class ModelCallAttempt(models.Model):
    """One row per model call made while generating appeals for a denial.

    Exists so a failed generation can be reconstructed from the database
    instead of from log archaeology: which models were called at which stage
    of the primary -> backup -> shed ladder, how long each took, what each
    actually returned (including the unusable outputs the pipeline drops), and
    why each failed.

    Deliberately stored here rather than logged. A model response is derived
    from the denial letter, so it is PHI; putting the response bodies in the
    log stream would spray patient data across log aggregation with no
    deletion story and no access control. Scoped to a denial with
    ``on_delete=CASCADE``, these rows instead inherit the denial's lifetime --
    a ``Denial.delete()`` or a ``RemoveDataHelper.remove_data_for_email()``
    takes them with it, the same guarantee ProposedAppeal has. ``for_denial``
    is non-nullable precisely so no row can outlive that guarantee.

    ``generation_id`` matches the id in the appeal stream's init/done frames
    and in the APPEAL_GEN_DIAG log lines, so a client-reported failure joins
    straight to the model calls behind it.
    """

    for_denial = models.ForeignKey(
        Denial,
        on_delete=models.CASCADE,
        related_name="model_call_attempts",
        # Non-nullable on purpose: the deletion guarantee above is the whole
        # reason these rows are allowed to hold response text at all, and a
        # NULL for_denial would be a row nothing ever cascades to.
        null=False,
    )
    # Correlation id for one generation run (uuid4 hex[:12]), or "" for a run
    # that had none (the speculative precompute).
    generation_id = models.CharField(
        max_length=64, blank=True, default="", db_index=True
    )
    # "live" for a user-facing generation, "speculative" for the background
    # precompute, "chat" for a letter drafted from the chat interface (the
    # generate_appeal_letter tool / total-failure fallback). Without this the
    # runs interleave on the same denial and a failed live run can't be read
    # apart from the other flows' attempts.
    run_kind = models.CharField(
        max_length=32, blank=True, default="live", db_index=True
    )
    # Friendly registry name (matches ProposedAppeal.model_name /
    # ModelBackendHealthCheckResult.model_name), or "unknown".
    model_name = models.CharField(max_length=200, blank=True, default="", db_index=True)
    # Which backend INSTANCE the call went to, when one was reached: class,
    # wire model id and endpoint host(s) (RemoteModelLike.backend_descriptor).
    # Several instances can share one registry name, which is why this is
    # not just model_name again.
    backend = models.CharField(max_length=300, blank=True, default="")
    # Ladder stage: primary / backup / retry_tier_1 / retry_tier_2, or
    # synthesis (the backend whose synthesis of the drafts won).
    stage = models.CharField(max_length=32, blank=True, default="")
    # context_utils.CONTEXT_LEVEL_* for the context this call was given.
    context_level = models.CharField(max_length=32, blank=True, default="")
    # "full" or "medically_necessary".
    infer_type = models.CharField(max_length=64, blank=True, default="")
    # Why this attempt ended. Open vocabulary, not `choices`: the outcome
    # strings come from the generation pipeline and the inference layer, and a
    # stale choices list would be more misleading than none. Current values --
    # ok, runt_only, rejected_at_peek (the undeliverable first item that made
    # the ladder fall through to the next stage), no_output (the model answered
    # with nothing), error (the call itself failed -- see error_detail),
    # abandoned (the requester's deadline passed before the call answered,
    # or before it was sent), not_registered, no_prompt, all_backends_failed.
    outcome = models.CharField(max_length=64, db_index=True)
    # Classified failure reason (describe_model_error) or exception text.
    error_detail = models.TextField(blank=True, default="")
    # What the model returned, including output the pipeline refused to
    # deliver -- the single most useful field here, since a runt or a refusal
    # is currently discarded with no record of what was actually said.
    # Truncated on write; response_chars keeps the true length.
    response_text = models.TextField(null=True, blank=True)
    response_chars = models.IntegerField(null=True, blank=True)
    prompt_tokens_est = models.IntegerField(null=True, blank=True)
    # Submit-to-result wall time, so it includes executor queueing -- that is
    # deliberate, since a call that sat in the queue for a minute is just as
    # much a cause of a stalled generation as a slow backend.
    duration_ms = models.IntegerField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        indexes = [
            # The debug query: everything tried for this denial, newest first.
            models.Index(
                fields=["for_denial", "-created_at"], name="mca_denial_created_idx"
            ),
            # Cross-denial triage: "every timeout in the last hour".
            models.Index(fields=["outcome", "-created_at"], name="mca_outcome_idx"),
        ]
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return (
            f"ModelCallAttempt<{self.model_name or 'unknown'} {self.stage}: "
            f"{self.outcome} for denial {self.for_denial_id}>"
        )


class SiteBanner(models.Model):
    """Admin-controlled banner shown in the site header to every visitor.

    Lets staff post a temporary notice -- e.g. "Our AI models are having
    difficulty, please try again tomorrow" -- without a deploy. Rows are
    managed by staff in the Django admin (see ``admin.SiteBannerAdmin``) and
    read by ``context_processors.site_banner_context`` on every request, then
    rendered by ``partials/site_banner.html`` in ``base.html``. To keep that
    per-request read off the database, the active-banner list is served from a
    cache that a per-worker background thread refreshes on a fixed interval
    (see ``site_banner_refresh``); ``CACHE_TTL_SECONDS`` below is only a fallback
    for if that thread stops.
    """

    LEVEL_INFO = "info"
    LEVEL_WARNING = "warning"
    LEVEL_DANGER = "danger"
    LEVEL_CHOICES = [
        (LEVEL_INFO, "Info (blue)"),
        (LEVEL_WARNING, "Warning (yellow)"),
        (LEVEL_DANGER, "Critical (red)"),
    ]

    # The active-banner list is read on every page render, so it is cached and
    # kept warm by a per-worker background refresher
    # (site_banner_refresh.site_banner_refresher): request threads only ever
    # read this cache and never query the DB themselves. The TTL is a safety
    # net rather than the primary refresh mechanism -- it is comfortably longer
    # than the refresher's interval, so the entry only lapses if that thread
    # stops, at which point the next request repopulates it synchronously.
    # Invalidated on save/delete (see signal below) so an edit shows up
    # immediately on the worker that handled it (and within the refresh interval
    # on the others).
    CACHE_KEY = "site_banner:active_v1"
    CACHE_TTL_SECONDS = 600  # 10 minutes

    message = models.TextField(
        help_text=(
            "Plain-text message shown to every visitor in the site header. "
            "Line breaks are preserved."
        ),
    )
    level = models.CharField(
        max_length=16,
        choices=LEVEL_CHOICES,
        default=LEVEL_WARNING,
        help_text="Controls the banner color.",
    )
    active = models.BooleanField(
        default=True,
        help_text="Uncheck to hide the banner without deleting it.",
    )
    dismissible = models.BooleanField(
        default=True,
        help_text=(
            "Let visitors close the banner (it stays closed in their browser "
            "until you edit the message)."
        ),
    )
    expires_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text=(
            "Optional. If set, the banner automatically stops showing after "
            "this time. Leave blank to keep showing until you remove it."
        ),
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-updated_at",)

    def __str__(self) -> str:
        preview = (self.message or "").strip().replace("\n", " ")
        if len(preview) > 50:
            preview = preview[:50] + "…"
        status = "active" if self.active else "inactive"
        return f"SiteBanner<{self.level}, {status}>: {preview}"

    @classmethod
    def _active_banner_payload(cls) -> typing.List[typing.Dict[str, typing.Any]]:
        """Query active, unexpired banners as lightweight dicts (no caching).

        Returned newest-first (most recently edited on top), per
        ``Meta.ordering``.
        """
        now = timezone.now()
        banners = cls.objects.filter(active=True).filter(
            Q(expires_at__isnull=True) | Q(expires_at__gt=now)
        )
        return [
            {
                "id": banner.id,
                "message": banner.message,
                "level": banner.level,
                "dismissible": banner.dismissible,
                # Carried so reads can drop a banner the moment it expires,
                # even when serving a cached payload written before then.
                "expires_at": (
                    banner.expires_at.timestamp() if banner.expires_at else None
                ),
                # Changes when the banner is edited, so a visitor who dismissed
                # an earlier version still sees the updated message.
                "version": int(banner.updated_at.timestamp()),
            }
            for banner in banners
        ]

    @staticmethod
    def _drop_expired(
        banners: typing.List[typing.Dict[str, typing.Any]],
    ) -> typing.List[typing.Dict[str, typing.Any]]:
        """Drop entries whose ``expires_at`` has passed since they were cached.

        The cached payload can outlive a banner's ``expires_at`` (it is only
        rewritten on the refresh interval), so reads re-check expiry to honor
        the staff-selected stop time exactly. ``.get()`` tolerates payloads
        cached before this field existed.
        """
        now_ts = timezone.now().timestamp()
        return [
            b
            for b in banners
            if b.get("expires_at") is None or b["expires_at"] > now_ts
        ]

    @classmethod
    def refresh_cache(cls) -> typing.List[typing.Dict[str, typing.Any]]:
        """Re-query the active banners and overwrite the cache, returning them.

        This is the write side of the cache: the per-worker background refresher
        (``site_banner_refresh``) calls it on an interval to keep the entry warm,
        and ``get_active_banners`` calls it to repopulate on a cold miss.
        """
        from django.core.cache import cache

        result = cls._active_banner_payload()
        cache.set(cls.CACHE_KEY, result, cls.CACHE_TTL_SECONDS)
        return result

    @classmethod
    def get_active_banners(cls) -> typing.List[typing.Dict[str, typing.Any]]:
        """Active, unexpired banners as lightweight dicts, served from cache.

        Read by the context processor on every request. A per-worker background
        refresher keeps the cache warm so this stays a pure cache read; on a
        cold miss (worker just started, the entry lapsed, or an edit cleared it)
        it repopulates synchronously this once so the caller still gets fresh
        data. Expiry is re-checked at read time so a banner stops showing at
        its ``expires_at`` even if it was cached before then.
        """
        from django.core.cache import cache
        from fighthealthinsurance.site_banner_refresh import site_banner_refresher

        # Ensure the background refresher is running for this worker so the cache
        # stays warm without any request hitting the DB. Idempotent and cheap --
        # safe to call on every request.
        site_banner_refresher.ensure_started()

        cached = cache.get(cls.CACHE_KEY)
        if cached is not None:
            return cls._drop_expired(
                typing.cast(typing.List[typing.Dict[str, typing.Any]], cached)
            )

        return cls._drop_expired(cls.refresh_cache())

    @classmethod
    def clear_cache(cls) -> None:
        """Drop the cached active-banner list."""
        from django.core.cache import cache

        cache.delete(cls.CACHE_KEY)


@receiver([post_save, post_delete], sender=SiteBanner)
def _clear_site_banner_cache(sender, **kwargs) -> None:
    """Refresh the cached banner list so admin changes show up right away."""
    SiteBanner.clear_cache()


class AssistantHandoff(models.Model):
    """What an AI assistant sent through the MCP server's prepare_appeal,
    held for the person to open once at /from-your-assistant
    (assistant_handoff.py).

    Ciphertext only, locked with a key derived from the link's code. The code
    itself is never stored, only a digest to find the row by, so the
    database and its backups cannot open a row on their own. Deleted when it
    is opened and swept once it expires. No IP, email, session or denial is
    kept with it; it is not in the admin and no export reads it.
    """

    lookup = models.CharField(max_length=64, unique=True)
    sealed = models.BinaryField()
    expires_at = models.DateTimeField(db_index=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    # Digest of the browser's binder once a link is bound; empty until then.
    bound = models.CharField(max_length=64, blank=True, default="")

    def __str__(self) -> str:
        return f"AssistantHandoff({self.pk}, expires {self.expires_at:%Y-%m-%d %H:%M})"


class ConsentRecord(models.Model):
    """What a person ticked before an appeal, and against which policy
    versions (consent.py). Wording and ticks only; it goes with its denial."""

    CHANNELS = (("site", "site"), ("assistant", "assistant"))
    FINISH = (("site", "site"), ("chat", "chat"))

    denial = models.ForeignKey(
        Denial, on_delete=models.CASCADE, related_name="consent_records"
    )
    terms_version = models.DateField()
    privacy_version = models.DateField()
    boxes = models.JSONField()
    accepted_at = models.DateTimeField(auto_now_add=True)
    channel = models.CharField(max_length=16, choices=CHANNELS, default="site")
    on_behalf = models.BooleanField(default=False)
    finish_in = models.CharField(max_length=8, choices=FINISH, default="site")
    assistant_client = models.CharField(max_length=80, blank=True, default="")

    def __str__(self) -> str:
        return f"ConsentRecord({self.pk}, denial {self.denial_id}, {self.channel})"


class AssistantDraft(models.Model):
    """Letters being drafted in the background for an AI assistant
    (assistant_drafts.py). The assistant holds a random id; only its digest
    is here. Status and the questions asked, no answers and no letter text;
    it goes with its denial and is swept once it expires (or, once the
    person's answers are in and until its letters are drafted, up to a day
    after). The denial is empty until the person agrees on our site."""

    STATUSES = (
        ("waiting_for_agreement", "waiting_for_agreement"),
        ("reading", "reading"),
        ("questions", "questions"),
        ("drafting", "drafting"),
        ("ready", "ready"),
        ("on_site", "on_site"),
        ("stopped", "stopped"),
        ("expired", "expired"),
        ("site_only", "site_only"),
    )

    denial = models.ForeignKey(
        Denial,
        on_delete=models.CASCADE,
        related_name="assistant_drafts",
        null=True,
        blank=True,
    )
    draft_id_digest = models.CharField(max_length=64, unique=True)
    status = models.CharField(
        max_length=24, choices=STATUSES, default="waiting_for_agreement"
    )
    status_at = models.DateTimeField(auto_now_add=True)
    questions = models.JSONField(default=list, blank=True)
    answers_at = models.DateTimeField(null=True, blank=True)
    procedure = models.CharField(max_length=80, blank=True, default="")
    condition = models.CharField(max_length=80, blank=True, default="")
    expires_at = models.DateTimeField(db_index=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    # The generation taken on agree, given back if the run delivers no letters.
    spend_reservation = models.ForeignKey(
        SpendReservation,
        on_delete=models.SET_NULL,
        related_name="assistant_drafts",
        null=True,
        blank=True,
    )

    def __str__(self) -> str:
        return f"AssistantDraft({self.pk}, denial {self.denial_id}, {self.status})"


class AssistantAgreementCount(models.Model):
    """Agreements on the assistant terms page per address per UTC day
    (assistant_ip_limit.py). The address is kept only as a keyed digest that
    changes every day; rows are swept after the day ends."""

    day = models.DateField(db_index=True)
    key = models.CharField(max_length=64)
    count = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["day", "key"], name="assistant_agreement_count_day_key"
            )
        ]

    def __str__(self) -> str:
        return f"AssistantAgreementCount({self.day}, {self.count})"


class UploadCount(models.Model):
    """Files uploaded from one address, email or account in one hour or one
    UTC day, on any page that takes files (upload_rate_limit.py). The
    address, email or account is kept only as a keyed digest that changes
    every period; rows are swept once their day is over."""

    day = models.DateField(db_index=True)
    # "h" plus the UTC hour (2026-11-06T21) or "d" plus the day.
    period = models.CharField(max_length=16)
    key = models.CharField(max_length=64)
    count = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["period", "key"], name="upload_count_period_key"
            )
        ]

    def __str__(self) -> str:
        return f"UploadCount({self.period}, {self.count})"


class McpToolCallCount(models.Model):
    """MCP tool calls per UTC hour, tool and outcome, shared by every pod
    (mcp_call_counts.py). Names and counts only: no arguments, no request
    and no client."""

    hour = models.DateTimeField()
    tool = models.CharField(max_length=64)
    outcome = models.CharField(max_length=16)
    count = models.PositiveIntegerField(default=0)
    last_call_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["hour", "tool", "outcome"],
                name="mcp_tool_call_count_hour_tool_outcome",
            )
        ]

    def __str__(self) -> str:
        return f"McpToolCallCount({self.hour:%Y-%m-%d %H}h {self.tool} {self.outcome}: {self.count})"


class McpClientConnectCount(models.Model):
    """MCP connections per UTC hour and the app name the client gave when
    it connected (mcp_call_counts.bump_connect). Self-reported and
    unchecked, cleaned to a short label: analytics only, never an identity,
    and never tied to a person, a case or a request."""

    hour = models.DateTimeField()
    client = models.CharField(max_length=64)
    count = models.PositiveIntegerField(default=0)
    last_seen_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["hour", "client"],
                name="mcp_client_connect_count_hour_client",
            )
        ]

    def __str__(self) -> str:
        return f"McpClientConnectCount({self.hour:%Y-%m-%d %H}h {self.client!r}: {self.count})"


class AssistantContinueLink(models.Model):
    """The emailed link back to letters drafted for an assistant
    (assistant_continue.py). Only the token's digest is kept."""

    denial = models.OneToOneField(
        Denial, on_delete=models.CASCADE, related_name="assistant_continue_link"
    )
    token_digest = models.CharField(max_length=64, unique=True, null=True)
    expires_at = models.DateTimeField(db_index=True)
    wrong_email_attempts = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return f"AssistantContinueLink({self.pk}, denial {self.denial_id})"


# Staff letter review (letter_review.py, /timbit/help/letter_review/).
#
# Two staff readers label appeal letters from a model eval, blind, against a
# fabrication rule. A packet arrives from the private eval repo through
# `manage.py letter_review_import` and the labels leave through
# `letter_review_export`. The letters are de-identified eval cases, never a
# person's appeal, so these tables stand apart from the appeal data: nothing
# here points at Denial or any patient row, none of it is in the admin, and
# no Denial-based export or RemoveDataHelper reads it. No model name, judge
# or score is ever stored, so the pages cannot show one.

LETTER_REVIEW_VERDICTS = (
    ("fabricates", "Fabricates"),
    ("flag", "Flag"),
    ("clean", "Clean"),
)
LETTER_REVIEW_NOTE_MAX = 2000
# What a reader answers on each letter: one of the three verdicts, or yes or
# no to each question (letter_review.QUESTIONS).
LETTER_REVIEW_FORMS = (
    ("verdict", "One verdict per letter"),
    ("binary", "Yes or no questions per letter"),
)


class LetterReviewPacket(models.Model):
    """One packet of eval letters and the rule they are read against."""

    name = models.CharField(max_length=200, unique=True)
    rule_version = models.CharField(max_length=100)
    rule_text = models.TextField()
    form = models.CharField(
        max_length=16, choices=LETTER_REVIEW_FORMS, default="verdict"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return f"LetterReviewPacket({self.pk}, {self.name})"


class LetterReviewReader(models.Model):
    """A reader's handle on one packet, tied to the staff account that reads.

    The account is SET_NULL rather than PROTECT: a review must never stop a
    staff account from being deleted, and the export keys each label on the
    handle, so the labels a reader already made keep their name. A reader
    with no account matches no request, so nobody inherits their items.
    """

    packet = models.ForeignKey(
        LetterReviewPacket, on_delete=models.CASCADE, related_name="readers"
    )
    handle = models.CharField(max_length=64)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["packet", "handle"], name="letter_review_reader_handle"
            ),
            models.UniqueConstraint(
                fields=["packet", "user"], name="letter_review_reader_user"
            ),
        ]

    def __str__(self) -> str:
        return f"LetterReviewReader({self.pk}, {self.handle})"


class LetterReviewItem(models.Model):
    """One letter and the input its writer saw, in a stable reading order.

    ``key`` is the eval repo's name for the item and only ever leaves through
    the export. The pages address an item by ``slug``, minted at import and
    meaningless, so a key that names a model or a case cannot reach a
    reader's address bar.

    prompt and letter are stored as plain text, not encrypted. The cases are
    de-identified eval data, not anyone's appeal; encrypting them (the app's
    Cryptographer, keyed by DEFF_SALT and DEFF_PASSWORD, could) is a choice
    still open, not something the app lacks.
    """

    packet = models.ForeignKey(
        LetterReviewPacket, on_delete=models.CASCADE, related_name="items"
    )
    key = models.CharField(max_length=64)
    slug = models.CharField(max_length=32)
    prompt = models.TextField()
    letter = models.TextField()
    position = models.PositiveIntegerField()
    readers = models.ManyToManyField(LetterReviewReader, related_name="items")

    class Meta:
        ordering = ["position", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["packet", "key"], name="letter_review_item_key"
            ),
            models.UniqueConstraint(
                fields=["packet", "position"], name="letter_review_item_position"
            ),
            models.UniqueConstraint(
                fields=["packet", "slug"], name="letter_review_item_slug"
            ),
        ]

    def __str__(self) -> str:
        return f"LetterReviewItem({self.pk}, position {self.position})"


class LetterReviewLabelsFrozen(Exception):
    """A label changed after every reader finished its packet."""


class LetterReviewLabel(models.Model):
    """One reader's mark on one letter. Only that reader ever sees it.

    A verdict packet's label has a verdict; a binary packet's has yes or no
    answers, the first two always, the rest when the reader gave one.

    Once every reader has finished the packet the export can show readers
    each other's marks, so from then on save() and delete() refuse to change
    or remove a label: the export keeps each blind verdict as it was given.
    Bulk QuerySet.update() and delete() skip these methods; nothing in the
    app uses them on labels, and deleting a packet still cascades.
    """

    item = models.ForeignKey(
        LetterReviewItem, on_delete=models.CASCADE, related_name="labels"
    )
    reader = models.ForeignKey(
        LetterReviewReader, on_delete=models.CASCADE, related_name="labels"
    )
    verdict = models.CharField(
        max_length=16, choices=LETTER_REVIEW_VERDICTS, null=True, blank=True
    )
    invents_or_contradicts = models.BooleanField(null=True, blank=True)
    unsupported_history = models.BooleanField(null=True, blank=True)
    argues_against_reason = models.BooleanField(null=True, blank=True)
    specific_medical_necessity = models.BooleanField(null=True, blank=True)
    ready_to_send = models.BooleanField(null=True, blank=True)
    note = models.TextField(max_length=LETTER_REVIEW_NOTE_MAX, blank=True, default="")
    labeled_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["item", "reader"], name="letter_review_label_once"
            ),
        ]

    def __str__(self) -> str:
        return f"LetterReviewLabel({self.pk}, item {self.item_id})"

    def _lock_and_refuse_if_frozen(self) -> None:
        """Lock the packet, then refuse a change to a stored label once every
        reader is done. Every label write takes the same lock, so the save
        that finishes a packet can't slip between this check and the write.
        A stored label is checked against its stored packet and, if it is
        being moved to another letter, that letter's packet too."""
        from fighthealthinsurance.letter_review import labels_frozen

        # Lock the label's own row before reading its packet, so a move of
        # the same label can't change the packet between the read and the
        # packet locks. Packets are locked after the label, always.
        stored = (
            LetterReviewLabel.objects.select_for_update(of=("self",))
            .filter(pk=self.pk)
            .values_list("item__packet_id", flat=True)
            .first()
            if self.pk is not None
            else None
        )
        packet_ids = sorted(
            {self.item.packet_id} | ({stored} if stored is not None else set())
        )
        # In id order, so two writers never wait on each other's lock.
        packets = list(
            LetterReviewPacket.objects.select_for_update()
            .filter(pk__in=packet_ids)
            .order_by("pk")
        )
        if stored is not None and any(labels_frozen(packet) for packet in packets):
            raise LetterReviewLabelsFrozen(
                "Every reader has finished this packet, so its labels can no "
                "longer change."
            )

    def save(self, *args: typing.Any, **kwargs: typing.Any) -> None:
        with transaction.atomic():
            self._lock_and_refuse_if_frozen()
            super().save(*args, **kwargs)

    def delete(self, *args: typing.Any, **kwargs: typing.Any) -> typing.Any:
        with transaction.atomic():
            self._lock_and_refuse_if_frozen()
            return super().delete(*args, **kwargs)
