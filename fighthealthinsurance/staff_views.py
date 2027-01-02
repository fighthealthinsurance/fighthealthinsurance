import csv
import datetime
import io
import json
import statistics
import threading
import types
from urllib.parse import urlencode
from collections import Counter, defaultdict
from typing import (
    Any,
    Callable,
    Dict,
    Iterable,
    List,
    Mapping,
    Optional,
    Set,
    Tuple,
    Union,
)

from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db import connection
from django.db.models import (
    Avg,
    Count,
    F,
    IntegerField,
    Max,
    Min,
    OuterRef,
    QuerySet,
    Subquery,
    Sum,
    Value,
)
from django.db.models.functions import Coalesce, Lower
from django.http import (
    FileResponse,
    Http404,
    HttpResponse,
    HttpResponseBase,
    HttpResponseForbidden,
    StreamingHttpResponse,
)
from django.contrib import messages
from django.shortcuts import redirect, render
from django.urls import reverse
from django.db.models import Q
from django.utils import dateformat, timezone
from django.utils.decorators import method_decorator
from django.views import View, generic
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables

import ray
import requests
from dateutil.relativedelta import relativedelta
from loguru import logger
from urllib3.exceptions import ReadTimeoutError

from fighthealthinsurance import appeal_outcomes
from fighthealthinsurance import forms as core_forms
from fighthealthinsurance import experiments
from fighthealthinsurance import insurance_company_names
from fighthealthinsurance import integrations
from fighthealthinsurance import letter_review, letter_review_highlight
from fighthealthinsurance import storage_health
from fighthealthinsurance import subscriber_hygiene
from fighthealthinsurance.common_view_logic import schedule_follow_ups
from fighthealthinsurance.helpers.data_helpers import RemoveDataHelper
from fighthealthinsurance.followup_emails import (
    FollowUpEmailSender,
)
from fighthealthinsurance.forms import FollowUpTestForm, NewInsuranceCompanyForm
from fighthealthinsurance.helpers.fax_helpers import (
    REQUESTED_SEND_GRACE,
    STAFF_RESEND_AFTER,
    SendFaxHelper,
    _no_send_running,
)
from fighthealthinsurance.base_actor_ref import ray_cluster_available
from fighthealthinsurance.mailing_list_actor_ref import mailing_list_actor_ref
from fighthealthinsurance.chat.llm_client import MIN_RESPONSE_LENGTH
from fighthealthinsurance.chat.turn_record import (
    COMPLETED_STATUSES,
    STATUS_EMPTY,
    STATUS_ERROR,
    STATUS_LATE,
    STATUS_REPEAT,
    STATUS_SKIPPED,
    STATUS_UNSCORED,
)
from fighthealthinsurance.utils import (
    STAGE_AFTER_CHECK,
    STAGE_AFTER_DELAY,
    STAGE_EARLY,
    STAGE_SKIPPED,
)
from fighthealthinsurance.upload_limits import MAX_STORED_POLICY_DOCUMENT_BYTES
from fighthealthinsurance.models import (
    ChatTurn,
    ChooserCandidate,
    ChooserSkip,
    ChooserVote,
    Denial,
    InsuranceCompany,
    InterestedProfessional,
    LetterReviewItem,
    LetterReviewLabel,
    LetterReviewLabelsFrozen,
    LetterReviewPacket,
    LetterReviewReader,
    MailingListSubscriber,
    ModelBackendHealthCheckResult,
    ModelCallAttempt,
    PolicyDocument,
    ProfessionalDomainRelation,
    ProfessionalUser,
    ProposedAppeal,
    PublicPlanDocument,
    ScheduledEmail,
    UserDomain,
)
from fighthealthinsurance.email_utils import is_sendable_email
from fighthealthinsurance.business_hours import describe_send_window
from fighthealthinsurance.ml import (
    chat_gate,
    chat_shadow,
    denial_triage,
    letter_quality,
    model_query,
    followup_questions,
    research_judging,
    spend,
    typesafe,
)
from fighthealthinsurance.ml.health_status import live_problem
from fighthealthinsurance.context_utils import (
    CONTEXT_LEVEL_CHOICES,
    CONTEXT_LEVEL_TEMPLATE,
)
from fighthealthinsurance.ml.model_identity import (
    LEGACY_UNATTRIBUTED_LABEL,
    SHARED_APPEAL_LABEL,
    SYNTHESIZED_MODEL_NAME,
    TEMPLATE_MODEL_NAME,
    TEMPLATE_PICK_LABEL,
    UNKNOWN_MODEL_LABEL,
    normalize_model_label,
)
from fighthealthinsurance.proconnector import (
    NEW_SIGNUP_INTRO_OFF,
    PROCONNECTOR_INTRO_SUBJECT,
    address_max_length,
    address_problem,
    build_intro_letter_blocks,
    build_letter_document_title,
    build_search_links,
    claim_email_for_send,
    clean_address,
    cofactor_cc_problem,
    default_intro_cc_recipients,
    generate_intro_email,
    get_cofactor_cc_email,
    get_cofactor_intro_contact,
    get_next_interested_professional,
    get_professional_cc_email,
    intro_cc_problem,
    intro_wording_problem,
    mailable_interested_professionals,
    mark_email_queued,
    mark_email_sent,
    mark_email_skipped,
    new_signup_body_problem,
    new_signup_intro_cc_recipients,
    release_email_claim,
    non_spam_interested_professionals,
    queue_proconnector_intro_email,
    quick_intro_block_reason,
    save_address,
    subject_wording_problem,
    remaining_interested_professionals_count,
    send_proconnector_intro_email,
    send_proconnector_test_email,
)
from fighthealthinsurance import pro_signup_actions
from fighthealthinsurance.scheduled_emails import (
    SEND_AGAIN_LIMIT,
    send_chosen_again,
    unsent_emails,
)
from fighthealthinsurance.type_utils import User
from fighthealthinsurance.uspstf_api import cache_status
from fighthealthinsurance.utils import (
    describe_error_for_logging,
    mask_email_for_logging,
)

# Sort key standing in for a workflow row whose start time is missing, so such
# a row lands last instead of raising. Timezone-aware because everything it is
# compared against (the Temporal SDK's timestamps) is.
_UNDATED = datetime.datetime.min.replace(tzinfo=datetime.timezone.utc)


# Phoenix panel (AdminStatusView._phoenix_status): its budget, read cap,
# and the one-check-at-a-time lock with the last result it hands out.
_PHOENIX_BUDGET_S = 8.0
_PHOENIX_MAX_BODY_BYTES = 4 * 1024 * 1024
_PHOENIX_RESULT_FRESH_S = 60.0
_PHOENIX_CHECK_LOCK = threading.Lock()
_PHOENIX_LAST_RESULT: Dict[str, Any] = {}


class _PhoenixDeadline(Exception):
    """The Phoenix check ran out of its budget."""


class _PhoenixRedirect(Exception):
    """Phoenix answered 3xx; the panel never follows one."""


class _PhoenixBadResponse(Exception):
    """A Phoenix response was empty or not the expected shape."""


class _PhoenixBodyTooLarge(Exception):
    """A Phoenix response went past the read cap."""


def _log_phoenix_failure(what: str, exc: Exception) -> None:
    """Log a Phoenix failure by exception type and HTTP status only."""
    status = None
    response = getattr(exc, "response", None)
    if response is not None:
        status = getattr(response, "status_code", None)
    logger.warning(
        "Phoenix {} failed: {} (HTTP status {})", what, type(exc).__name__, status
    )


def _parse_iso(value: Any) -> Optional[datetime.datetime]:
    """An ISO 8601 timestamp from a JSON API as an aware datetime, or None.

    Phoenix writes a trailing "Z", which fromisoformat accepts from 3.11; a
    naive value is taken as UTC so it sorts against _UNDATED.
    """
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.timezone.utc)
    return parsed


class AdminDeleteDataView(generic.FormView):
    """Staff view to delete all data for a user by email address.

    Used when handling data deletion requests received via email.
    Skips the token confirmation flow since staff authentication
    serves as authorization.
    """

    template_name = "pro_domain_task.html"
    form_class = core_forms.DeleteDataForm

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["title"] = "Delete User Data"
        context["heading"] = "Delete User Data"
        context["description"] = (
            "Enter the email address of the user whose data should be deleted. "
            "This will permanently remove all associated denials, appeals, "
            "follow-ups, chats, and mailing list entries."
        )
        context["button_text"] = "Delete Data"
        return context

    def form_valid(self, form):
        email = form.cleaned_data["email"]
        masked = mask_email_for_logging(email)
        try:
            with transaction.atomic():
                RemoveDataHelper.remove_data_for_email(email)
        except Exception:
            logger.opt(exception=True).error(
                f"Staff user {self.request.user.username} failed to delete data for {masked}"
            )
            return HttpResponse(
                f"Error deleting data for {masked}. Please try again.",
                status=500,
            )
        logger.info(
            f"Staff user {self.request.user.username} deleted data for {masked}"
        )
        return HttpResponse(f"All data for {masked} has been deleted.")


@method_decorator(never_cache, name="dispatch")
class PolicyDocumentDownloadView(View):
    """A policy document's file, decrypted with the server's key, for staff
    reviewing it. Routed behind staff_member_required."""

    def get(self, request, pk) -> HttpResponseBase:
        from fighthealthinsurance.ml.ml_document_extraction import (
            read_and_decrypt_file,
        )

        # Only files shared for research; other uploads stay out of reach.
        doc = PolicyDocument.objects.filter(
            pk=pk, source__in=PolicyDocument.SHARED_FILE_SOURCES
        ).first()
        if doc is None or not doc.document_enc:
            raise Http404("No file for that policy document")
        # Bounded like every other read of these rows: nothing larger than an
        # encrypted upload at the limit should be there, and a read of a
        # whole file of any size is where the memory would go.
        content = read_and_decrypt_file(
            doc.document_enc, max_bytes=MAX_STORED_POLICY_DOCUMENT_BYTES
        )
        if not content:
            raise Http404("No file for that policy document")
        logger.info(f"Staff user {request.user.pk} downloaded policy document {pk}")
        response = FileResponse(
            io.BytesIO(content),
            as_attachment=True,
            filename=doc.filename or f"{pk}",
            content_type="application/octet-stream",
        )
        response["Content-Security-Policy"] = _NOTHING_RUNS
        return response


# A response that runs nothing and loads nothing, even if a browser renders it.
_NOTHING_RUNS = "default-src 'none'; sandbox"


def _plain_text(body: str) -> HttpResponse:
    """``body`` as plain text that a browser shows and never runs."""
    response = HttpResponse(body, content_type="text/plain; charset=utf-8")
    response["Content-Security-Policy"] = _NOTHING_RUNS
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Disposition"] = "inline"
    return response


@method_decorator(never_cache, name="dispatch")
class PolicyDocumentTextView(View):
    """A policy document's text, for staff reviewing it, as plain text that
    can't run anything. PDFs are read in a separate process with page,
    character and time limits, so the file is never parsed here; Word files
    are read here in one pass (word_text), with the same character and time
    limits. Routed behind staff_member_required."""

    MAX_PAGES = 1500
    MAX_CHARS = 3_000_000
    TIMEOUT_SECONDS = 60
    # The encrypted file is about a third bigger than the 20MB upload limit.
    MAX_STORED_BYTES = MAX_STORED_POLICY_DOCUMENT_BYTES

    def get(self, request, pk) -> HttpResponseBase:
        from fighthealthinsurance.chat_forms import policy_document_extension
        from fighthealthinsurance.ml.ml_document_extraction import (
            read_and_decrypt_file,
        )

        doc = PolicyDocument.objects.filter(
            pk=pk, source__in=PolicyDocument.SHARED_FILE_SOURCES
        ).first()
        if doc is None or not doc.document_enc:
            raise Http404("No file for that policy document")
        content = read_and_decrypt_file(
            doc.document_enc, max_bytes=self.MAX_STORED_BYTES
        )
        if not content:
            raise Http404("No file for that policy document")
        ext = policy_document_extension(doc.filename or doc.document_enc.name or "")
        text, note = self._text(ext, content)
        logger.info(f"Staff user {request.user.pk} read policy document {pk} as text")
        header = f"Policy document {pk} ({ext or 'no extension'})\n"
        if note:
            header += f"{note}\n"
        return _plain_text(header + "\n" + text)

    def _text(self, ext: str, content: bytes) -> tuple[str, str]:
        """The file's text and a note about it, such as that it was cut short."""
        if ext == ".pdf":
            return self._pdf_text(content)
        if ext == ".docx":
            return self._docx_text(content)
        return self._cut(content.decode("utf-8", "replace").strip(), "")

    def _docx_text(self, content: bytes) -> tuple[str, str]:
        from fighthealthinsurance import word_text
        from fighthealthinsurance.ml.ml_document_extraction import (
            MAX_DOCX_UNPACKED_BYTES,
        )

        text, status = word_text.docx_text(
            content, self.MAX_CHARS, self.TIMEOUT_SECONDS, MAX_DOCX_UNPACKED_BYTES
        )
        if status == word_text.UNREADABLE:
            return (
                "",
                "We couldn't read text from this Word file. Download the original.",
            )
        note = ""
        if status == word_text.PARTIAL:
            note = "Only part of this Word file is shown."
        return self._cut(text, note)

    def _pdf_text(self, content: bytes) -> tuple[str, str]:
        from asgiref.sync import async_to_sync

        from fighthealthinsurance.pdf_text import aextract_pdf_page_texts

        try:
            pages = async_to_sync(aextract_pdf_page_texts)(
                content, self.MAX_PAGES, self.MAX_CHARS, self.TIMEOUT_SECONDS
            )
        except TimeoutError:
            return "", "Reading this PDF took too long. Download the original."
        except ValueError as error:
            if "encrypted" in str(error):
                return "", "This PDF is locked with a password. Download the original."
            return "", "We couldn't read text from this PDF. Download the original."
        except Exception:
            return "", "We couldn't read text from this PDF. Download the original."
        if not any(page.strip() for page in pages):
            return self._cut("", "")
        text = "\n\n".join(
            f"[Page {number}]\n{page.strip()}"
            for number, page in enumerate(pages, start=1)
        )
        note = ""
        if len(pages) >= self.MAX_PAGES:
            note = f"Only the first {self.MAX_PAGES} pages are shown."
        return self._cut(text, note)

    def _cut(self, text: str, note: str) -> tuple[str, str]:
        if not text.strip():
            return "", note or (
                "No text found. It may be scanned pages. Download the original."
            )
        if len(text) >= self.MAX_CHARS:
            return text[: self.MAX_CHARS], (
                f"Only the first {self.MAX_CHARS:,} characters are shown."
            )
        return text, note


@method_decorator(never_cache, name="dispatch")
class PublicPlanDocumentTextView(View):
    """The text of a public plan document we fetched (PublicPlanDocument),
    as the importer stored it, served as plain text that can't run
    anything. Public data; routed behind staff_member_required all the
    same, like the other document text views."""

    def get(self, request, pk: int) -> HttpResponseBase:
        # only(): none of the regex columns, which RegexField cannot load
        # once deferred, is read here.
        doc = (
            PublicPlanDocument.objects.filter(pk=pk)
            .only(
                "pk",
                "title",
                "plan_year",
                "page_count",
                "char_count",
                "updated_at",
                "text",
            )
            .first()
        )
        if doc is None:
            raise Http404("No public plan document by that id")
        header = (
            f"Public plan document {pk}: {doc.citation_name()}\n"
            f"Pages: {doc.page_count}; characters: {doc.char_count}; "
            f"updated: {doc.updated_at:%Y-%m-%d %H:%M} UTC\n"
        )
        text = doc.text
        if len(text) > PolicyDocumentTextView.MAX_CHARS:
            text = text[: PolicyDocumentTextView.MAX_CHARS]
            header += (
                f"Showing the first {PolicyDocumentTextView.MAX_CHARS} characters.\n"
            )
        return _plain_text(header + "\n" + text)


@method_decorator(never_cache, name="dispatch")
class PolicyDocumentCleanedTextView(View):
    """A shared policy document's cleaned text: what its reading stored,
    with personal details taken out as best we could
    (plan_documents_processing). Served like the text view, as plain text
    that can't run anything. Routed behind staff_member_required."""

    NOTES = {
        PolicyDocument.PROCESSING_RECEIVED: "Not read yet.",
        PolicyDocument.PROCESSING_SPAM: (
            "Marked as potential spam: kept out of every count and never read "
            "again unless marked not spam."
        ),
        PolicyDocument.PROCESSING_UNREADABLE: (
            "No text could be read from this file. It may be scanned pages. "
            "Download the original."
        ),
        PolicyDocument.PROCESSING_PERSONAL: (
            "Read as a person's own papers (a bill, an EOB or a letter about "
            "them), so no text is kept and it is not counted as a plan. The "
            'file is kept. If it is a plan, use "It is a plan: read again".'
        ),
        PolicyDocument.PROCESSING_NOT_A_PLAN: (
            "Read, but it has no health plan words, so it is not counted as a "
            'plan. If it is one, use "It is a plan: read again".'
        ),
    }

    def get(self, request, pk) -> HttpResponseBase:
        doc = (
            PolicyDocument.objects.filter(
                pk=pk, source__in=PolicyDocument.SHARED_SOURCES
            )
            .only(
                "pk",
                "processing_status",
                "processed_at",
                "cleaned_text",
                "unreadable_reason",
            )
            .first()
        )
        if doc is None:
            raise Http404("No shared policy document by that id")
        logger.info(
            f"Staff user {request.user.pk} read policy document {pk}'s cleaned text"
        )
        status = doc.get_processing_status_display() or "Not read"
        header = f"Policy document {pk}, cleaned text\nStatus: {status}\n"
        if doc.processed_at:
            header += f"Read: {doc.processed_at:%Y-%m-%d %H:%M} UTC\n"
        note = self.NOTES.get(doc.processing_status, "")
        if note:
            header += f"{note}\n"
        if doc.unreadable_reason:
            header += f"Why: {doc.get_unreadable_reason_display()}\n"
        return _plain_text(header + "\n" + doc.cleaned_text)


class StaffDashboardView(generic.TemplateView):
    """Staff dashboard with links to all staff views."""

    template_name = "staff_dashboard.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["unsent_email_count"] = unsent_emails().count()
        # The last checks' results: nothing is called to show this page.
        ctx["integrations_needing_attention"] = integrations.needing_attention(
            integrations.integration_states()
        )
        ctx["coverage_policies"] = integrations.coverage_policy_counts()
        ctx["uspstf"] = cache_status()
        return ctx


@method_decorator(never_cache, name="dispatch")
class IntegrationsView(generic.TemplateView):
    """Staff page listing the outside services the site uses and whether each
    is set up and working (integrations.py). Opening it runs the live checks:
    the email server's login, USPSTF's key and CMS's policy lists."""

    template_name = "integrations.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        integrations.run_live_checks()
        rows = integrations.integration_states()
        ctx["title"] = "Integrations"
        ctx["generated_at"] = timezone.now()
        ctx["deployment"] = AdminStatusView._deployment_status()
        ctx["groups"] = integrations.grouped(rows)
        ctx["counts"] = integrations.summary(rows)
        return ctx


class UnsentEmailsView(View):
    """The emails that failed to send, for staff to send again
    (scheduled_emails.py). A page holds as many as can be sent at once."""

    def get(self, request) -> HttpResponse:
        page = Paginator(
            unsent_emails().order_by("-created"), SEND_AGAIN_LIMIT
        ).get_page(request.GET.get("page"))
        return render(
            request,
            "unsent_emails.html",
            {"title": "Emails That Didn't Send", "page": page},
        )

    def post(self, request) -> HttpResponse:
        # "shown" is every email that was on the page, for the button that
        # sends them all.
        field = "shown" if request.POST.get("send") == "page" else "email"
        chosen = [pk for pk in request.POST.getlist(field) if pk.isdecimal()]
        if chosen:
            send_chosen_again(request, ScheduledEmail.objects.filter(pk__in=chosen))
        else:
            messages.error(request, "Tick the emails to send first.")
        return redirect(request.get_full_path())


class ExperimentsView(generic.TemplateView):
    """Staff page listing every experimental feature flag (experiments.py)
    and whether it is on, off, or set but missing something it needs, as the
    pod serving the page loaded its settings. Settings only: no database
    and no network, and only the names of the keys it checks, never their
    values."""

    template_name = "experiments.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        rows = experiments.experiment_states()
        ctx["title"] = "Experiments"
        ctx["generated_at"] = timezone.now()
        ctx["deployment"] = AdminStatusView._deployment_status()
        ctx["groups"] = experiments.grouped(rows)
        ctx["counts"] = experiments.summary(rows)
        return ctx


class PlanDocumentsDashboardView(generic.TemplateView):
    """Staff dashboard for plan document uploads: how close the share page
    is to its goal of employer plans and at what pace
    (shared_plan_documents.goal_pace), the shares each week and where they
    came from, how far the shared files' reading is, today's budgets, the
    reminders waiting to go, and the uploads that weren't shared, the
    appeal step's and Explain Policy's. Reads only
    (shared_plan_documents.dashboard_counts); it opens no file."""

    template_name = "plan_documents_dashboard.html"

    def get_context_data(self, **kwargs):
        from fighthealthinsurance.shared_plan_documents import dashboard_counts

        ctx = super().get_context_data(**kwargs)
        today = timezone.localdate()
        ctx["title"] = "Plan Documents Dashboard"
        ctx["today"] = today
        ctx["generated_at"] = timezone.now()
        ctx["counts"] = dashboard_counts(today)
        return ctx


class InsurerScoreboardView(generic.TemplateView):
    """Staff scoreboard of the insurers behind the denials people bring us:
    colonoscopies denied in one month (``?month=YYYY-MM``), as counted and per
    million members, and the worst insurer overall (insurer_scoreboard.py)."""

    template_name = "insurer_scoreboard.html"

    def get_context_data(self, **kwargs):
        from fighthealthinsurance import insurer_scoreboard

        ctx = super().get_context_data(**kwargs)
        month = insurer_scoreboard.parse_month(
            self.request.GET.get("month")
        ) or timezone.localdate().replace(day=1)
        ctx["title"] = "Insurer Scoreboard"
        ctx["month"] = month
        ctx["previous_month"] = month - relativedelta(months=1)
        ctx["next_month"] = month + relativedelta(months=1)
        ctx["board"] = insurer_scoreboard.scoreboard(month)
        return ctx


@method_decorator(never_cache, name="dispatch")
class BullshitDenialsView(generic.TemplateView):
    """The most bullshit denials, as rated by ``rate_bullshit_denials``, from
    people who let us keep their email, so staff can ask to share them.
    ``?month=YYYY-MM`` narrows to one month."""

    template_name = "bullshit_denials.html"

    def get_context_data(self, **kwargs):
        from fighthealthinsurance import insurer_scoreboard
        from fighthealthinsurance.ml import denial_bullshit

        ctx = super().get_context_data(**kwargs)
        month = insurer_scoreboard.parse_month(self.request.GET.get("month"))
        ctx["title"] = "Most Bullshit Denials"
        ctx["month"] = month
        ctx["ratings"] = denial_bullshit.top_ratings(month)
        ctx["contactable"] = denial_bullshit.contactable_denials().count()
        return ctx


def _lifetime_counters() -> Dict[str, Any]:
    """The lifetime numbers: counters that only go up (lifetime_counters.py)
    plus the running deletion count. Raises on failure; the caller renders
    "unavailable" rather than a fabricated zero."""
    from fighthealthinsurance.models import DataRemovalTotals, LifetimeCounters

    counters = LifetimeCounters.objects.filter(pk=LifetimeCounters.SINGLETON_ID).first()
    removals = DataRemovalTotals.objects.filter(
        pk=DataRemovalTotals.SINGLETON_ID
    ).first()
    return {
        "appeals_generated": counters.appeals_generated if counters else 0,
        "people_with_draft_lifetime": counters.people_with_draft if counters else 0,
        "faxes_sent_lifetime": counters.faxes_sent if counters else 0,
        "faxes_delivered_lifetime": counters.faxes_delivered if counters else 0,
        "counting_since": counters.since if counters else None,
        "removal_requests": removals.requests if removals else 0,
        "removed_denials": removals.denials if removals else 0,
        "removals_since": removals.since if removals else None,
    }


def _sequence_value(model, column: str) -> Optional[int]:
    """The id sequence's current value: how many rows were EVER created,
    which deletion cannot lower (Melanie, 2026-09-11). Not Max(id) of the
    remaining rows, which drops the moment the newest row is deleted
    (review). Postgres and sqlite both keep such a counter; anything else
    gets None and the page says so. A rolled-back insert consumes an id, so
    this is a ceiling by a hair."""
    table = model._meta.db_table
    with connection.cursor() as cursor:
        if connection.vendor == "postgresql":
            cursor.execute("SELECT pg_get_serial_sequence(%s, %s)", [table, column])
            seq = cursor.fetchone()[0]
            if not seq:
                return None
            cursor.execute(f"SELECT last_value, is_called FROM {seq}")
            last_value, is_called = cursor.fetchone()
            return int(last_value) if is_called else 0
        if connection.vendor == "sqlite":
            cursor.execute("SELECT seq FROM sqlite_sequence WHERE name = %s", [table])
            row = cursor.fetchone()
            return int(row[0]) if row else 0
    return None


# How many of the requests waiting for staff (``waiting``) the fax queue lists.
WAITING_FAXES_LISTED = 50


def _masked_fax_number(destination: Optional[str]) -> str:
    """The last four digits of a fax number, or that there is none: enough
    to tell faxes apart and to see one the resend tool would refuse."""
    digits = "".join(ch for ch in (destination or "") if ch.isdigit())
    if not digits:
        return "none on file"
    if len(digits) <= 4:
        return "on file"
    return f"ending {digits[-4:]}"


class AdminStatusView(generic.TemplateView):
    """Staff system-status dashboard.

    A one-stop live health view for on-call: which ML model backends are up,
    Ray polling-actor health, whether the Sonic fax backend can authenticate,
    queued/pending fax counts, and external storage reachability.

    Each subsystem is gathered independently and wrapped in its own error
    handling so a single failing check degrades to an error row instead of
    breaking the whole page. The model and Sonic checks make live network
    calls (bounded by timeouts), so this page is intentionally staff-only and
    a little slower than a cached endpoint.
    """

    template_name = "admin_status.html"

    # How many recent SendFaxWorkflow runs the Temporal panel lists.
    _RECENT_WORKFLOW_LIMIT = 10
    # Candidates pulled before sorting. Wider than the limit because the store
    # cannot order by start time for us (see _temporal_status), so a run that
    # started recently may sit well down the store's own ordering. Bounded so a
    # busy namespace cannot turn a status page into a full scan.
    _RECENT_WORKFLOW_SCAN = 100
    # Phoenix panel bounds. Every request shares one 8s budget, so these keep
    # the number of requests small: projects listed, datasets whose
    # experiments are read, and experiments shown. Worst case is
    # 1 + projects + 1 + datasets requests, 22 at these limits.
    _PHOENIX_PROJECT_LIMIT = 10
    _PHOENIX_DATASET_LIMIT = 10
    _PHOENIX_EXPERIMENT_LIMIT = 10
    # Traces counted per window before the panel shows "N+" instead. One page
    # of the traces endpoint (its maximum), so a count is one request.
    _PHOENIX_TRACE_COUNT_CAP = 1000

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["title"] = "System Status"
        ctx["generated_at"] = timezone.now()
        ctx["deployment"] = self._deployment_status()
        ctx["models"] = self._model_status()
        ctx["jev"] = self._jev_status()
        ctx["mcp"] = self._mcp_status()
        ctx["actors"] = self._actor_status()
        ctx["fax"] = self._fax_backend_status()
        ctx["fax_queue"] = self._fax_queue_status()
        ctx["temporal"] = self._temporal_status()
        ctx["phoenix"] = self._phoenix_status()
        # The lifetime counters are read once and feed both panels.
        counters = self._lifetime()
        ctx["fax_outcomes"] = self._fax_outcome_status(counters)
        ctx["all_time"] = self._all_time_status(counters)
        ctx["intake_funnel"] = self._intake_funnel_status()
        ctx["letter_scoring"] = self._letter_scoring_status()
        ctx["llm_usage"] = self._llm_usage_status()
        ctx["storage"] = self._storage_status()
        return ctx

    @staticmethod
    def _llm_usage_status() -> Dict[str, Any]:
        """LLM requests and tokens by where they came from and what kind of
        network (ml/llm_usage_report.py), from the shared database tables.
        Counts and labels only: no address, key or id."""
        out: Dict[str, Any] = {"ok": True, "error": None}
        try:
            from fighthealthinsurance.ml import llm_usage_report

            out.update(llm_usage_report.status_summary())
        except Exception as e:
            logger.opt(exception=True).error("Error reading LLM usage")
            out["ok"] = False
            out["error"] = type(e).__name__
        return out

    @staticmethod
    def _deployment_status() -> Dict[str, Any]:
        """Which release and environment this pod runs, from the same helpers
        the deploy-time model check stamps its rows with."""
        from fighthealthinsurance.ml import model_health_check as mhc

        deployment_id = mhc.deployment_id()
        return {
            "id": deployment_id,
            "versioned": mhc.is_versioned_deployment_id(deployment_id),
            "environment": mhc.environment_name(),
        }

    @staticmethod
    def _model_status() -> Dict[str, Any]:
        """ML model backend health: a fresh, per-backend probe plus router summary.

        Uses ``compute_model_health_details`` (a standalone check) rather than
        ``health_status.get_snapshot``. The latter, on first access, runs its
        own full refresh *and* can fire an alert email / start a background
        timer — surprising side effects to attach to rendering a status page,
        and a redundant second check pass. ``generated_at`` conveys freshness.
        """
        out: Dict[str, Any] = {"ok": True, "error": None, "details": []}
        try:
            from fighthealthinsurance.ml.health_status import (
                compute_model_health_details,
            )
            from fighthealthinsurance.ml.ml_router import ml_router

            details = compute_model_health_details()
            out["details"] = details
            # The counts are of backends that can draft. A context-only one
            # (citations) is listed but never counted: Perplexity's check
            # always passes, so with every generation backend down the page
            # read DEGRADED instead of DOWN.
            drafting = [d for d in details if not d.get("context_only")]
            out["alive"] = sum(1 for d in drafting if d["ok"])
            out["total"] = len(drafting)
            out["internal_alive"] = sum(
                1 for d in drafting if d["ok"] and not d["external"]
            )
            out["internal_total"] = sum(1 for d in drafting if not d["external"])
            out["working"] = ml_router.working()
        except Exception as e:
            logger.opt(exception=True).error("Error computing model status")
            out["ok"] = False
            out["error"] = str(e)
        return out

    @staticmethod
    def _jev_status() -> Dict[str, Any]:
        """TypeSafe's Jev on the status board: whether it is configured, the
        model and endpoint every request names, why this pod is skipping it
        right now if it is, each use's switch and last outcome, and the
        newest deploy-time probe (ModelUsageDashboardView._jev_panel). One
        level for the badge: ``not_configured`` without TYPESAFE_API_KEY,
        ``skipped`` when configured but ask() would refuse (a spent or
        paused budget, a cooldown, a refused setting), for every use
        (``skip``) or for every use whose switch is on (``uses_skip``: a
        use's own budget, such as chat's share, can be spent while the
        general one, which the test decision spends, is not), ``failing`` when
        a use's newest outcome in the window is a failure, ``ok`` when a use
        answered in the window, ``off`` when every use's switch is off, and
        ``idle`` otherwise.

        Reads rows, settings and this pod's state only; never calls
        TypeSafe. Jev is asked only from the test-decision button
        (AdminJevTestView), which this panel links to.
        """
        from django.conf import settings

        out: Dict[str, Any] = {"ok": True, "error": None}
        try:
            # Without the triage deadline tally, which this page does not
            # show and which scans every triaged denial.
            out.update(ModelUsageDashboardView._jev_panel(deadlines=False))
            out["url"] = str(getattr(settings, "TYPESAFE_API_URL", "") or "")
            out["skip"] = None if not out["key_present"] else _jev_skip_reason()
            out["uses_skip"] = None
            on_rows = [row for row in out["rows"] if row["on"]]
            levels = {row["level"] for row in on_rows}
            if not out["key_present"]:
                out["level"] = "not_configured"
            elif out["skip"]:
                out["level"] = "skipped"
            elif on_rows and all(row["skip"] for row in on_rows):
                # Every use that is on is refused for its own reason (its
                # budget), which the general skip reason above misses. Kept
                # apart from ``skip``: the test decision spends the general
                # budget, so this pod may still send that.
                out["level"] = "skipped"
                out["uses_skip"] = "; ".join(
                    dict.fromkeys(str(row["skip"]) for row in on_rows)
                )
            elif "failing" in levels:
                out["level"] = "failing"
            elif "ok" in levels:
                out["level"] = "ok"
            elif not on_rows:
                out["level"] = "off"
            else:
                out["level"] = "idle"
        except Exception as e:
            logger.opt(exception=True).error("Error computing Jev status")
            out["ok"] = False
            out["error"] = type(e).__name__
        return out

    # The MCP flags shown, and what the chat path needs besides them.
    _MCP_FLAGS = (
        "MCP_SERVER_ENABLED",
        "MCP_PREPARE_APPEAL_ENABLED",
        "MCP_HANDOFF_V2_ENABLED",
        "MCP_DRAFT_IN_CHAT_ENABLED",
        "MCP_DRAFT_IN_CHAT_PAUSED",
    )
    _MCP_CHAT_NEEDS = (
        "TEMPORAL_ENABLED",
        "TEMPORAL_APPEAL_JOURNEY_ENABLED",
        "TEMPORAL_PAYLOAD_KEY",
    )

    @classmethod
    def _mcp_status(cls) -> Dict[str, Any]:
        """The MCP server: its flags, the tools it lists, calls per tool and
        connections per app name from the shared hourly counts
        (mcp_call_counts.py), and assistant activity. Database reads and
        settings only, and counts only: no arguments, no letters, and no
        client beyond the app name it gave when connecting and a count of
        distinct names."""
        out: Dict[str, Any] = {
            "ok": True,
            "error": None,
            "on": False,
            "flags": [],
            "prepare_on": False,
            "chat_on": False,
            "tools": [],
            "tools_error": None,
            "windows": [],
            "outcomes": [],
            "calls": [],
            "protocol": [],
            "connects": [],
            "max_clients_per_hour": 0,
            "other_client": "",
            "assistant": {},
        }
        try:
            from django.conf import settings

            from fighthealthinsurance import mcp_call_counts, mcp_server
            from fighthealthinsurance.ml import spend
            from fighthealthinsurance.models import (
                AssistantDraft,
                AssistantHandoff,
                ConsentRecord,
            )

            # On or off, set or not: never a value, as one of these is a key.
            flags = []
            for name in cls._MCP_FLAGS + cls._MCP_CHAT_NEEDS:
                on = bool(getattr(settings, name, False))
                if name.endswith("_KEY"):
                    flags.append((name, on, "set" if on else "not set"))
                else:
                    flags.append((name, on, "on" if on else "off"))
            out["flags"] = flags
            out["on"] = bool(getattr(settings, "MCP_SERVER_ENABLED", False))
            out["prepare_on"] = mcp_server.prepare_appeal_enabled()
            out["chat_on"] = out["prepare_on"] and mcp_server.chat_path_enabled()

            tools: List[str] = []
            if out["on"]:
                try:
                    tools = mcp_server.registered_tool_names()
                except Exception as e:
                    logger.opt(exception=True).error("Could not list MCP tools")
                    out["tools_error"] = type(e).__name__
            out["tools"] = tools
            out["windows"] = [name for name, _ in mcp_call_counts.WINDOWS]
            out["outcomes"] = list(mcp_call_counts.OUTCOMES)
            protocol = dict(mcp_call_counts.PROTOCOL_ROWS)
            rows = mcp_call_counts.summary(tools + list(protocol))
            out["calls"] = [r for r in rows if r.tool not in protocol]
            out["protocol"] = [
                (protocol[r.tool], r) for r in rows if r.tool in protocol
            ]
            out["connects"] = mcp_call_counts.connect_summary()
            out["max_clients_per_hour"] = mcp_call_counts.MAX_CLIENTS_PER_HOUR
            out["other_client"] = mcp_call_counts.OTHER_CLIENT

            now = timezone.now()
            assistant: Dict[str, Any] = {}
            for days in (7, 30):
                recent = ConsentRecord.objects.filter(
                    accepted_at__gte=now - datetime.timedelta(days=days)
                )
                assistant[f"clients_{days}d"] = (
                    recent.exclude(assistant_client="")
                    .values("assistant_client")
                    .distinct()
                    .count()
                )
                assistant[f"consents_{days}d"] = recent.filter(
                    channel="assistant"
                ).count()
            by_status = dict(
                AssistantDraft.objects.values_list("status")
                .order_by()
                .annotate(n=Count("id"))
            )
            assistant["drafts"] = [
                (status, by_status.get(status, 0))
                for status, _ in AssistantDraft.STATUSES
            ]
            live = AssistantHandoff.objects.filter(expires_at__gt=now)
            assistant["handoffs"] = [
                ("waiting to be opened", live.filter(bound="").count()),
                ("opened in a browser", live.exclude(bound="").count()),
                (
                    "expired, not yet swept",
                    AssistantHandoff.objects.filter(expires_at__lte=now).count(),
                ),
            ]
            loaded = spend._ledger.wait_until_loaded(
                mcp_server.LEDGER_LOAD_WAIT_SECONDS
            )
            assistant["budget_left"] = spend.assistant_budget_left() if loaded else None
            out["assistant"] = assistant
        except Exception as e:
            logger.opt(exception=True).error("Error reading MCP status")
            out["ok"] = False
            out["error"] = str(e)
        return out

    @staticmethod
    def _actor_status() -> Dict[str, Any]:
        """Ray polling-actor health via the shared check_actor_health helper."""
        out: Dict[str, Any] = {
            "ok": True,
            "error": None,
            "details": [],
            "alive_actors": 0,
            "total_actors": 0,
        }
        try:
            from fighthealthinsurance.actor_health_status import check_actor_health

            out.update(check_actor_health())
        except Exception as e:
            logger.opt(exception=True).error("Error checking actor health")
            out["ok"] = False
            out["error"] = str(e)
        return out

    @staticmethod
    def _fax_backend_status() -> Dict[str, Any]:
        """Fax backend health: a live Sonic login probe, and the last modem
        check each HylaFAX backend recorded."""
        out: Dict[str, Any] = {
            "ok": True,
            "error": None,
            "backends": [],
            "sonic": {"configured": False, "active": False, "ok": False, "error": None},
        }
        try:
            from fighthealthinsurance.fax_health_status import (
                check_fax_backends_health,
            )

            out.update(check_fax_backends_health())
        except Exception as e:
            logger.opt(exception=True).error("Error checking fax backends")
            out["ok"] = False
            out["error"] = str(e)
            out["sonic"] = {
                "configured": False,
                "active": False,
                "ok": False,
                "error": str(e),
            }
        return out

    @staticmethod
    def _fax_queue_status() -> Dict[str, Any]:
        """Counts of queued / stuck / abandoned / failed faxes from FaxesToSend.

        The buckets staff act on:

        * ``ready_queued``: confirmed by the user (``should_send=True``) and
          not yet sent. The sender picks these up.
        * ``due_now``: the subset older than an hour. A non-zero value here is
          a STUCK fax -- the sender should already have taken it.
        * ``awaiting_confirmation``: unpaid consumer drafts, never confirmed
          and never attempted. Staging (fax_helpers.stage_appeal_as_fax)
          marks every fax it saves ``paid``, so these are rows saved before
          payment that nobody went on to send.
        * ``requested_never_sent``: a consumer asked to send (staging set
          ``paid`` whether or not they then paid; paying is optional) and no
          send started within REQUESTED_SEND_GRACE. Staging dispatches at
          once, so this is a dispatch that failed or never ran.
          With Temporal on, SendFaxHelper.aredispatch_stranded_faxes starts
          it again within minutes while it is younger than
          REDISPATCH_WINDOW; one that stays here failed that too, is older,
          or Temporal is off. A younger row is still starting and shows on
          no card.
        * ``in_flight``: an attempt started in the last two hours that has not
          finished. Unbounded, this counter showed rows from January whose
          ``attempting_to_send_as_of`` was never cleared (2026-09-11).
        * ``stale_attempts``: an attempt started MORE than two hours ago that
          never finished: a worker died mid-send, or a row that nothing will
          ever clear. These are the actionable leftovers, kept visible on
          purpose (review): the professional path dispatches without
          ``should_send``, so a stranded send there is not "queued" either.
        * ``failures_recent``: sent in the last week and not delivered.

        * ``requested_unpicked``: a professional's fax. That path dispatches
          without ``should_send`` (fax_helpers.stage_appeal_as_fax), so a
          requested, paid send that never reached precheck would otherwise
          sit in the "never confirmed" bucket and be called not actionable
          (review). Non-zero here is a stranded send.

        ``waiting`` is not a card: it is every request staff can send from
        here, whichever card counts it. Someone asked for it, it is past
        REQUESTED_SEND_GRACE and unsent, and no send can still be running for
        it. ``waiting_rows`` lists the newest of them with a send button.

        ``due_now`` counts only rows the sender never touched (no attempt
        timestamp): an attempted leftover is a stale attempt, not "not
        taken", so one fax never lights two red cards. ``awaiting_confirmation``
        excludes anything ever attempted, anything professional and anything
        requested. All the buckets come from ONE aggregate query so a row
        that moves bucket mid-refresh cannot be counted in two (review).
        """
        out: Dict[str, Any] = {"ok": True, "error": None}
        try:
            from fighthealthinsurance.models import FaxesToSend

            now = timezone.now()
            one_hour_ago = now - datetime.timedelta(hours=1)
            two_hours_ago = now - datetime.timedelta(hours=2)
            week_ago = now - datetime.timedelta(days=7)

            unsent = Q(sent=False)
            never_attempted = Q(attempting_to_send_as_of__isnull=True)
            live_attempt = Q(attempting_to_send_as_of__gte=two_hours_ago)
            stale_attempt = Q(attempting_to_send_as_of__lt=two_hours_ago)
            requested_never_sent = (
                unsent
                & never_attempted
                & Q(should_send=False, professional=False, paid=True)
                & Q(date__lt=now - REQUESTED_SEND_GRACE)
            )
            waiting = (
                unsent
                & (Q(paid=True) | Q(should_send=True))
                & _no_send_running(now)
                & Q(date__lt=now - REQUESTED_SEND_GRACE)
            )
            counts = FaxesToSend.objects.aggregate(
                unsent_total=Count("fax_id", filter=unsent),
                waiting=Count("fax_id", filter=waiting),
                ready_queued=Count("fax_id", filter=unsent & Q(should_send=True)),
                due_now=Count(
                    "fax_id",
                    filter=unsent
                    & never_attempted
                    & Q(should_send=True, date__lt=one_hour_ago),
                ),
                awaiting_confirmation=Count(
                    "fax_id",
                    filter=unsent
                    & never_attempted
                    & Q(should_send=False, professional=False, paid=False),
                ),
                requested_never_sent=Count("fax_id", filter=requested_never_sent),
                requested_unpicked=Count(
                    "fax_id",
                    filter=unsent
                    & never_attempted
                    & Q(should_send=False, professional=True),
                ),
                in_flight=Count("fax_id", filter=unsent & live_attempt),
                stale_attempts=Count("fax_id", filter=unsent & stale_attempt),
                failures_recent=Count(
                    "fax_id",
                    # Recent by ATTEMPT, falling back to creation for rows
                    # never stamped: the same window the Fax delivery panel
                    # uses, so the two cards cannot disagree. Keyed on
                    # creation alone, a resend of an old fax that failed
                    # again could never appear here (review).
                    filter=Q(sent=True, fax_success=False)
                    & (
                        Q(attempting_to_send_as_of__gte=week_ago)
                        | Q(date__gte=week_ago)
                    ),
                ),
            )
            out.update(counts)
            out["requested_grace_minutes"] = int(
                REQUESTED_SEND_GRACE.total_seconds() // 60
            )
            # Only these columns: never the letter, the email or the name.
            listed = (
                FaxesToSend.objects.filter(waiting)
                .order_by("-date")
                .values("uuid", "date", "destination", "attempting_to_send_as_of")[
                    :WAITING_FAXES_LISTED
                ]
            )
            out["waiting_rows"] = [
                {
                    "uuid": str(row["uuid"]),
                    "date": row["date"],
                    "last_attempt": row["attempting_to_send_as_of"],
                    "fax_number": _masked_fax_number(row["destination"]),
                }
                for row in listed
            ]
        except Exception as e:
            logger.opt(exception=True).error("Error computing fax queue status")
            out["ok"] = False
            out["error"] = str(e)
        return out

    @staticmethod
    def _lifetime() -> Optional[Dict[str, Any]]:
        """None when the counters could not be read: the panels then say
        "unavailable" rather than render a fabricated zero."""
        try:
            return _lifetime_counters()
        except Exception:
            logger.opt(exception=True).error("Error reading the lifetime counters")
            return None

    @staticmethod
    def _all_time_status(counters: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        """Lifetime totals (Melanie, 2026-09-11): counters that only go up
        (appeals generated, people with a generated draft, faxes delivered,
        deletion requests), which deleting a person's data cannot change;
        "ever created" from the id sequences as a cross-check; and what is
        still present today.
        """
        out: Dict[str, Any] = {"ok": True, "error": None}
        try:
            from fighthealthinsurance.models import Denial, FaxesToSend, ProposedAppeal

            live = Denial.objects.aggregate(
                denials=Count("denial_id"), first=Min("date")
            )
            out["denials"] = live["denials"]
            out["first_denial"] = live["first"]
            out["drafts"] = ProposedAppeal.objects.filter(chosen=False).count()
            out["denials_with_draft"] = (
                Denial.objects.filter(proposedappeal__chosen=False)
                .values("pk")
                .distinct()
                .count()
            )
            out["people_with_draft"] = (
                Denial.objects.filter(proposedappeal__chosen=False)
                .exclude(hashed_email="")
                .values("hashed_email")
                .distinct()
                .count()
            )
            out["faxes_sent"] = FaxesToSend.objects.filter(sent=True).count()
            out["faxes_delivered"] = FaxesToSend.objects.filter(
                fax_success=True
            ).count()
            out["denials_ever"] = _sequence_value(Denial, "denial_id")
            out["drafts_ever"] = _sequence_value(ProposedAppeal, "id")
            out["faxes_ever"] = _sequence_value(FaxesToSend, "fax_id")
            keys = (
                "appeals_generated",
                "people_with_draft_lifetime",
                "faxes_sent_lifetime",
                "faxes_delivered_lifetime",
                "counting_since",
                "removal_requests",
                "removed_denials",
                "removals_since",
            )
            for key in keys:
                out[key] = None if counters is None else counters[key]
        except Exception as e:
            logger.opt(exception=True).error("Error computing all-time status")
            out["ok"] = False
            out["error"] = str(e)
        return out

    @staticmethod
    def _fax_outcome_status(
        counters: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Fax delivery outcomes (last 7 days) from the database.

        The Temporal panel above shows workflow *status*, where "Completed"
        only means the workflow finished -- a failed send still completes after
        notifying the user (its Result is false). This panel answers the
        question staff actually have: did the faxes get delivered? A row that
        failed with ``vendor_send_completed`` still True cannot be re-sent by
        the normal paths until the claim is released, so it is called out.
        """
        from fighthealthinsurance.models import FaxesToSend

        try:
            since = timezone.now() - datetime.timedelta(days=7)
            # Filter on the last send attempt, not creation time: a fax created
            # weeks ago that failed today must show here (PR #959 review).
            recent = FaxesToSend.objects.filter(
                Q(attempting_to_send_as_of__gte=since) | Q(date__gte=since),
                sent=True,
            )
            # Order by attempt recency too, or an old-created fax admitted by
            # the attempt filter gets displaced from the 10-row slice below by
            # newer-created rows whose failures are actually older.
            failed_qs = recent.filter(fax_success=False).order_by(
                F("attempting_to_send_as_of").desc(nulls_last=True), "-date"
            )
            failed = [
                {
                    "uuid": str(f.uuid),
                    "date": f.date,
                    "claim_stuck": f.vendor_send_completed,
                }
                for f in failed_qs[:10]
            ]
            return {
                "sent": recent.count(),
                "delivered": recent.filter(fax_success=True).count(),
                # Melanie (2026-09-11): the number that matters over time. One
                # aggregate, so the count and the date come from one snapshot
                # (review). `date` is the row's creation time; nothing records
                # the delivery time, so the label says "oldest ... created".
                # Lifetime delivered: a counter bumped at each successful
                # finalize, untouched by deletion (lifetime_counters.py).
                "delivered_all_time": (
                    None if counters is None else counters["faxes_delivered_lifetime"]
                ),
                "failed": failed_qs.count(),
                "stuck_claims": failed_qs.filter(vendor_send_completed=True).count(),
                "recent_failures": failed,
                "error": None,
            }
        except Exception as e:
            logger.opt(exception=True).warning("Fax outcome status failed")
            return {"error": str(e)}

    @staticmethod
    def _intake_funnel_status() -> Dict[str, Any]:
        """Intake funnel (last 7 days), derived from the database: stage
        tallies only, no case content. Where do people stop between starting
        a denial submission and holding drafts?"""
        from fighthealthinsurance.models import Denial

        try:
            since = timezone.now().date() - datetime.timedelta(days=7)
            denials = Denial.objects.filter(date__gte=since)
            started = denials.count()
            attempted = denials.filter(gen_attempts__gt=0).count()
            with_drafts = (
                denials.filter(
                    proposedappeal__speculative=False,
                )
                .distinct()
                .count()
            )
            chosen = denials.filter(proposedappeal__chosen=True).distinct().count()
            return {
                "started": started,
                "attempted_generation": attempted,
                "with_drafts": with_drafts,
                "chose_appeal": chosen,
                "error": None,
            }
        except Exception as e:  # pragma: no cover - defensive dashboard path
            return {"error": str(e)}

    @staticmethod
    def _temporal_error_message(exc: Exception) -> str:
        """One operator-readable sentence for a Temporal failure.

        The strings the frontend hands back name a symptom and nothing else
        ("invalid query: operation is not supported: 'ORDER BY' clause"), which
        on a status page reads as an outage even when the cluster is perfectly
        healthy. The failures we can explain get a hint that says whose problem
        it is; anything else falls back to the exception type plus its text, so
        an unrecognised error is still attributable and never renders blank.
        """
        detail = str(exc).strip()
        lowered = detail.lower()
        if isinstance(exc, TimeoutError):
            return (
                "Temporal did not answer within the status page's 8s budget: "
                "the frontend is unreachable or overloaded. Fax dispatch may "
                "be affected -- check the temporal-frontend pods."
            )
        if "order by" in lowered:
            return (
                "Temporal rejected the status page's visibility query: this "
                "cluster keeps visibility in Postgres, and only an "
                "Elasticsearch-backed cluster accepts an ORDER BY clause. That "
                "is a bug in this page, not a fax outage -- the counts above "
                f"are still live. Detail: {detail}"
            )
        if "invalid query" in lowered or "is not supported" in lowered:
            return (
                "Temporal rejected the status page's visibility query -- a bug "
                "in this page rather than a fax outage. "
                f"Detail: {detail}"
            )
        if not detail:
            return f"{type(exc).__name__} (no detail)"
        return f"{type(exc).__name__}: {detail}"

    @staticmethod
    def _temporal_status() -> Dict[str, Any]:
        """Temporal fax orchestration: connectivity, recent SendFaxWorkflow runs.

        Answers "is Temporal up and is it doing the fax work?" from the same
        client the app dispatches through (``temporal_client``), so what this
        shows is what the web pods actually see. The Temporal Web UI is
        deliberately not exposed outside the cluster; this section carries the
        numbers on-call needs and points at the port-forward for the rest.

        Bounded: one connection plus a handful of visibility queries under a
        single timeout, so a wedged frontend degrades to an error row.
        """
        from django.conf import settings

        enabled = bool(getattr(settings, "TEMPORAL_ENABLED", False))
        out: Dict[str, Any] = {
            "ok": True,
            "error": None,
            "enabled": enabled,
            "host": getattr(settings, "TEMPORAL_HOST", None),
            "namespace": getattr(settings, "TEMPORAL_NAMESPACE", None),
            "task_queue": getattr(settings, "TEMPORAL_TASK_QUEUE", None),
            "counts": {},
            "recent": [],
            "recent_error": None,
        }
        if not enabled:
            return out
        try:
            import asyncio

            from asgiref.sync import async_to_sync

            from fighthealthinsurance.temporal_client import get_temporal_client

            since = (timezone.now() - datetime.timedelta(days=7)).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            )
            base = f"WorkflowType='SendFaxWorkflow' AND StartTime > '{since}'"
            statuses = ("Running", "Completed", "Failed", "TimedOut", "Terminated")

            async def gather() -> Dict[str, Any]:
                client = await get_temporal_client()
                counts: Dict[str, int] = {}
                for status in statuses:
                    # Running is a live state, so count every open run; the
                    # terminal states are bounded to the last seven days.
                    scope = (
                        "WorkflowType='SendFaxWorkflow'"
                        if status == "Running"
                        else base
                    )
                    result = await client.count_workflows(
                        f"{scope} AND ExecutionStatus='{status}'"
                    )
                    counts[status] = int(result.count)
                limit = AdminStatusView._RECENT_WORKFLOW_LIMIT
                scan = AdminStatusView._RECENT_WORKFLOW_SCAN
                recent: List[Dict[str, Any]] = []
                recent_error: Optional[str] = None
                try:
                    # Deliberately no ORDER BY. Visibility here is the Postgres
                    # store (k8s/temporal/values.yaml -- no Elasticsearch), and
                    # a SQL visibility store rejects the entire query with
                    # "operation is not supported: 'ORDER BY' clause".
                    #
                    # Which means the store's own order is not the one this
                    # panel wants. Temporal's default is
                    # "ClosedTime DESC NULL FIRST, StartTime DESC", so taking
                    # the first ten and sorting THOSE lets an old workflow that
                    # closed recently push out a genuinely recent one, and the
                    # panel quietly shows the wrong ten. Scan a wider bounded
                    # candidate set, then sort and slice locally.
                    #
                    # `base` and not a bare type filter: it carries the same
                    # seven-day window the counts use. Without it the scan is
                    # over ALL history, and since we can neither order in the
                    # query nor scan without a bound, a namespace with more
                    # than `scan` old runs would fill the candidate set with
                    # them and crowd out the recent ones -- the bounded scan
                    # would then reintroduce the very defect it was added to
                    # fix, and the panel and its own counts would disagree.
                    #
                    # It follows the TERMINAL counts, not the Running one:
                    # Running is deliberately unscoped above because a live
                    # run matters however old it is, but this is a "recent
                    # runs" table. A fax still open after seven days is
                    # reported by the Running count rather than listed here.
                    async for wf in client.list_workflows(
                        base,
                        page_size=scan,
                    ):
                        duration = None
                        if wf.start_time and wf.close_time:
                            duration = round(
                                (wf.close_time - wf.start_time).total_seconds()
                            )
                        recent.append(
                            {
                                "id": wf.id,
                                "status": wf.status.name if wf.status else "UNKNOWN",
                                "started": wf.start_time,
                                "closed": wf.close_time,
                                "duration_s": duration,
                            }
                        )
                        if len(recent) >= scan:
                            break
                except Exception as e:
                    # The counts are the numbers on-call actually pages on, so
                    # a listing that blows up costs the table, not the panel.
                    logger.opt(exception=True).warning(
                        "Temporal recent-workflow listing failed"
                    )
                    recent_error = AdminStatusView._temporal_error_message(e)
                # Sort the whole candidate set, THEN take the ten. Slicing
                # before sorting is what let the store's ordering decide which
                # runs the panel could even consider.
                recent.sort(key=lambda row: row["started"] or _UNDATED, reverse=True)
                recent = recent[:limit]
                return {
                    "counts": counts,
                    "recent": recent,
                    "recent_error": recent_error,
                }

            async def bounded() -> Dict[str, Any]:
                return await asyncio.wait_for(gather(), timeout=8.0)

            data = async_to_sync(bounded)()
            out["counts"] = data["counts"]
            out["recent"] = data["recent"]
            out["recent_error"] = data["recent_error"]
        except Exception as e:
            logger.opt(exception=True).warning("Temporal status check failed")
            out["ok"] = False
            out["error"] = AdminStatusView._temporal_error_message(e)
        return out

    @staticmethod
    def _phoenix_error_message(exc: Exception) -> str:
        """One operator-readable sentence for a Phoenix failure.

        Same idea as ``_temporal_error_message``, but every message here is
        fixed text chosen by error class: no exception text, URL or response
        content is ever rendered. Phoenix holds the letter eval traces only;
        nothing user-facing depends on it, and the messages say so.
        """
        if isinstance(exc, (TimeoutError, requests.Timeout, _PhoenixDeadline)):
            return (
                "Phoenix did not answer within the status page's 8s budget: "
                "the phoenix pod in fhi-eval is unreachable or overloaded. "
                "Letter evals may not be recording; appeals are unaffected."
            )
        if isinstance(exc, _PhoenixRedirect):
            return (
                "Phoenix answered with a redirect, which this page does not "
                "follow: check PHOENIX_BASE_URL points straight at the "
                "phoenix service."
            )
        if isinstance(exc, _PhoenixBodyTooLarge):
            return (
                "Phoenix sent a larger response than this page reads -- a bug "
                "in this page or a misrouted PHOENIX_BASE_URL, not an outage."
            )
        if isinstance(exc, requests.ConnectionError):
            return (
                "Could not connect to Phoenix: check the phoenix pod in "
                "fhi-eval and PHOENIX_BASE_URL. Appeals are unaffected."
            )
        if isinstance(exc, requests.HTTPError) and exc.response is not None:
            code = exc.response.status_code
            if code in (401, 403):
                return (
                    f"Phoenix refused the status page's API key (HTTP {code}): "
                    "PHOENIX_API_KEY is missing, revoked, or lacks read "
                    "access. A config problem, not a Phoenix outage."
                )
            if code >= 500:
                return (
                    f"Phoenix server error (HTTP {code}): the phoenix pod in "
                    "fhi-eval or its database is failing. Letter evals may "
                    "not be recording; appeals are unaffected."
                )
            return (
                f"Phoenix answered HTTP {code}. A 404 or 422 usually means "
                "the REST API changed under a Phoenix upgrade -- a bug in "
                "this page, not an outage."
            )
        if isinstance(exc, (_PhoenixBadResponse, ValueError)):
            return (
                "Phoenix sent an empty or unexpected response: check "
                "PHOENIX_BASE_URL points at the phoenix service, or the REST "
                "API changed under a Phoenix upgrade."
            )
        if isinstance(exc, requests.RequestException):
            return (
                "The request to Phoenix could not be made: check "
                "PHOENIX_BASE_URL and PHOENIX_API_KEY are well formed."
            )
        return f"Phoenix status check failed ({type(exc).__name__})."

    @staticmethod
    def _phoenix_status() -> Dict[str, Any]:
        """Phoenix letter eval store: per-project trace counts, recent experiments.

        Answers "are letter evals still landing in Phoenix?" from Phoenix's
        documented REST API (``/v1/projects``, ``/v1/projects/{id}/traces``,
        ``/v1/datasets``, ``/v1/datasets/{id}/experiments``). Phoenix stays
        cluster-internal and is never linked or proxied from here.

        Aggregates only, by construction. Traces are requested without spans
        and only their start times are read; of a project, its name; of an
        experiment, its name, dataset name, creation time and run counts.
        Descriptions, metadata, span contents, annotations and dataset
        examples are never copied out of a response, because they can carry
        letter text or eval answer keys.

        Bounded: one check at a time across page loads, no request started
        after the 8s deadline, and every response read under a byte cap and
        the same deadline, so a wedged Phoenix degrades to an error row.
        """
        from django.conf import settings

        enabled = bool(getattr(settings, "PHOENIX_STATUS_ENABLED", False))
        base_url = getattr(settings, "PHOENIX_BASE_URL", "") or ""
        out: Dict[str, Any] = {
            "ok": True,
            "error": None,
            "enabled": enabled,
            "base_url": base_url,
            "projects": [],
            "experiments": [],
            "experiments_error": None,
            "projects_truncated": False,
            "experiments_truncated": False,
            "count_cap": AdminStatusView._PHOENIX_TRACE_COUNT_CAP,
        }
        if not enabled:
            return out
        import time

        # One check at a time: a second page load while one runs shows the
        # last result if it is fresh, and otherwise says a check is running.
        if not _PHOENIX_CHECK_LOCK.acquire(blocking=False):
            last = _PHOENIX_LAST_RESULT.get("out")
            at = _PHOENIX_LAST_RESULT.get("at") or 0.0
            if last is not None and time.monotonic() - at < _PHOENIX_RESULT_FRESH_S:
                return dict(last)
            out["ok"] = False
            out["error"] = (
                "A Phoenix check is already running for another page load; "
                "reload in a few seconds."
            )
            return out
        try:
            deadline = time.monotonic() + _PHOENIX_BUDGET_S
            headers = {"Accept": "application/json"}
            api_key = getattr(settings, "PHOENIX_API_KEY", "") or ""
            if api_key:
                headers["Authorization"] = f"Bearer {api_key}"

            def get(path: str, params: Dict[str, Any]) -> Dict[str, Any]:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise _PhoenixDeadline()
                resp = requests.get(
                    f"{base_url}{path}",
                    params=params,
                    headers=headers,
                    timeout=remaining,
                    allow_redirects=False,
                    stream=True,
                )
                try:
                    if 300 <= resp.status_code < 400:
                        raise _PhoenixRedirect()
                    resp.raise_for_status()
                    # The socket timeout only bounds silence between bytes,
                    # so the read itself checks the deadline and a byte cap.
                    # Small chunks keep the check close; a read blocked
                    # inside one chunk is still bounded by that timeout.
                    chunks: List[bytes] = []
                    size = 0
                    try:
                        for chunk in resp.iter_content(chunk_size=8192):
                            size += len(chunk)
                            if size > _PHOENIX_MAX_BODY_BYTES:
                                raise _PhoenixBodyTooLarge()
                            if time.monotonic() > deadline:
                                raise _PhoenixDeadline()
                            chunks.append(chunk)
                    except requests.RequestException as e:
                        # requests reports a read timeout mid-body as a
                        # connection error wrapping urllib3's timeout.
                        if any(isinstance(a, ReadTimeoutError) for a in e.args):
                            raise _PhoenixDeadline() from None
                        raise
                finally:
                    resp.close()
                raw = b"".join(chunks)
                if not raw.strip():
                    raise _PhoenixBadResponse()
                body = json.loads(raw)
                # Every list endpoint used here answers {"data": [...], ...}.
                if not isinstance(body, dict) or not isinstance(body.get("data"), list):
                    raise _PhoenixBadResponse()
                return body

            def iso(when: datetime.datetime) -> str:
                return when.strftime("%Y-%m-%dT%H:%M:%SZ")

            def gather() -> Dict[str, Any]:
                now = timezone.now()
                day_ago = now - datetime.timedelta(days=1)
                cap = AdminStatusView._PHOENIX_TRACE_COUNT_CAP
                projects: List[Dict[str, Any]] = []
                # Cursors are not followed: the budget would not cover a
                # second page of everything. A list that has more behind it
                # is marked truncated on the page instead.
                body = get(
                    "/v1/projects",
                    {"limit": AdminStatusView._PHOENIX_PROJECT_LIMIT},
                )
                projects_truncated = bool(body.get("next_cursor"))
                for p in body["data"]:
                    if not isinstance(p, dict):
                        continue
                    project_id = str(p.get("id") or "")
                    if not project_id:
                        continue
                    # One query per project: a page of the last seven days of
                    # trace rows (never spans), newest first by the endpoint's
                    # default order. The 24h count and last trace time are
                    # read off the same rows. A full page with more behind it
                    # shows as "N+", and so does the 24h count when even the
                    # oldest row on the page is inside the day.
                    week = get(
                        f"/v1/projects/{project_id}/traces",
                        {
                            "start_time": iso(now - datetime.timedelta(days=7)),
                            "limit": cap,
                            "include_spans": "false",
                        },
                    )
                    starts = [
                        _parse_iso(row.get("start_time"))
                        for row in week["data"]
                        if isinstance(row, dict)
                    ]
                    more = bool(week.get("next_cursor"))
                    in_day = [t for t in starts if t and t >= day_ago]
                    day_more = more and len(in_day) == len(starts)
                    dated = [t for t in starts if t]
                    projects.append(
                        {
                            "name": str(p.get("name") or project_id),
                            "traces_24h": f"{len(in_day)}{'+' if day_more else ''}",
                            "traces_7d": f"{len(starts)}{'+' if more else ''}",
                            "last_trace": max(dated) if dated else None,
                        }
                    )
                experiments: List[Dict[str, Any]] = []
                experiments_error: Optional[str] = None
                experiments_truncated = False
                try:
                    listing = get(
                        "/v1/datasets",
                        {"limit": AdminStatusView._PHOENIX_DATASET_LIMIT},
                    )
                    experiments_truncated = bool(listing.get("next_cursor"))
                    for ds in listing["data"]:
                        if not isinstance(ds, dict):
                            continue
                        dataset_id = str(ds.get("id") or "")
                        if not dataset_id:
                            continue
                        page = get(
                            f"/v1/datasets/{dataset_id}/experiments",
                            {"limit": AdminStatusView._PHOENIX_EXPERIMENT_LIMIT},
                        )
                        if page.get("next_cursor"):
                            experiments_truncated = True
                        for ex in page["data"]:
                            if not isinstance(ex, dict):
                                continue
                            experiments.append(
                                {
                                    "name": str(ex.get("name") or ex.get("id")),
                                    "dataset": str(ds.get("name") or dataset_id),
                                    "created": _parse_iso(ex.get("created_at")),
                                    "examples": ex.get("example_count"),
                                    "succeeded": ex.get("successful_run_count"),
                                    "failed": ex.get("failed_run_count"),
                                    "missing": ex.get("missing_run_count"),
                                }
                            )
                except Exception as e:
                    # The trace counts say whether evals are landing at all,
                    # so a failed experiment listing costs the table only.
                    _log_phoenix_failure("experiment listing", e)
                    experiments_error = AdminStatusView._phoenix_error_message(e)
                experiments.sort(
                    key=lambda row: row["created"] or _UNDATED, reverse=True
                )
                return {
                    "projects": projects,
                    "projects_truncated": projects_truncated,
                    "experiments": experiments[
                        : AdminStatusView._PHOENIX_EXPERIMENT_LIMIT
                    ],
                    "experiments_truncated": experiments_truncated,
                    "experiments_error": experiments_error,
                }

            data = gather()
            out["projects"] = data["projects"]
            out["projects_truncated"] = data["projects_truncated"]
            out["experiments"] = data["experiments"]
            out["experiments_truncated"] = data["experiments_truncated"]
            out["experiments_error"] = data["experiments_error"]
        except Exception as e:
            _log_phoenix_failure("status check", e)
            out["ok"] = False
            out["error"] = AdminStatusView._phoenix_error_message(e)
        finally:
            _PHOENIX_LAST_RESULT["out"] = dict(out)
            _PHOENIX_LAST_RESULT["at"] = time.monotonic()
            _PHOENIX_CHECK_LOCK.release()
        return out

    @staticmethod
    def _scoring_failure_hint(summary: str) -> str:
        """What a recorded scoring failure most likely means, for on-call.
        The statuses TypeSafe documents (401, 422, 429, 529) each get their
        own phrase, as do 404 and 410, which say the model is gone."""
        if summary == "HTTP 402":
            return "payment required: TypeSafe credits or billing"
        if summary in ("HTTP 401", "HTTP 403"):
            return "the API key was rejected"
        if summary == "HTTP 404":
            return "TYPESAFE_MODEL unknown or retired, or a wrong TYPESAFE_API_URL"
        if summary == "HTTP 410":
            return "TYPESAFE_MODEL retired or unknown at TypeSafe"
        if summary == "HTTP 422":
            return "the request failed validation: TYPESAFE_MODEL or request shape"
        if summary == "HTTP 429":
            return "rate limited: over the TypeSafe request or token limit"
        if summary == "HTTP 529":
            return "TypeSafe was overloaded"
        if summary.startswith("HTTP 5"):
            return "TypeSafe server error"
        if summary == "timeout":
            return "no answer within TYPESAFE_TIMEOUT_SECONDS"
        if summary == "TypeSafeBudgetSpent":
            # Also what every request reads after a credit refusal paused
            # TypeSafe for the day (ml/spend.py).
            return (
                "not sent: TypeSafe's budget (FHI_SPEND_TYPESAFE_*) is spent, "
                "or it refused for credit today"
            )
        if summary == "TypeSafeCoolingDown":
            # Only a cooldown a connection failure started reads like this:
            # one an HTTP refusal started carries that status. That cooldown
            # is capped at CONNECT_COOLDOWN_SECONDS, so it lasts 2 minutes,
            # not the setting's 15-minute default.
            return (
                "not sent: TypeSafe could not be reached moments ago; asked "
                "again within 2 minutes (CONNECT_COOLDOWN_SECONDS in "
                "ml/typesafe.py), or FHI_TYPESAFE_COOLDOWN_SECONDS if lower"
            )
        if summary == "TypeSafeError":
            # ml/typesafe.py refuses before sending: a non-https URL or a
            # model setting that is not a model name.
            return "not sent: check TYPESAFE_API_URL and TYPESAFE_MODEL"
        return ""

    @staticmethod
    def _letter_scoring_status() -> Dict[str, Any]:
        """TypeSafe draft scoring (last 24h): on or off, scoring or not, and
        if not, why. Counts and a short failure summary only, no letter text.

        Built from the database, not from this process's counters: the page
        is served by whichever web pod the browser is pinned to, and the
        Temporal worker scores drafts too. The scoring call site keeps one
        ExternalServiceHealth row current; the draft rows give the counts.
        """
        out: Dict[str, Any] = {
            "ok": True,
            "error": None,
            "level": "off",
            "key_present": False,
            "flag_on": False,
            "timeout_seconds": None,
            "window_hours": 24,
            "scored": 0,
            "unscored": 0,
            "stalled": 0,
            "last_success_at": None,
            "last_failure_at": None,
            "last_failure": "",
            "last_failure_hint": "",
            "recovered": False,
        }
        try:
            from django.conf import settings

            from fighthealthinsurance.letter_quality_metrics import WINDOW
            from fighthealthinsurance.models import ExternalServiceHealth

            out["key_present"] = bool(getattr(settings, "TYPESAFE_API_KEY", None))
            out["flag_on"] = bool(
                getattr(settings, "TYPESAFE_LETTER_RANKING_ENABLED", False)
            )
            out["timeout_seconds"] = getattr(settings, "TYPESAFE_TIMEOUT_SECONDS", None)
            out["window_hours"] = int(WINDOW.total_seconds() // 3600)

            now = timezone.now()
            since = now - WINDOW
            # Only a score from the current rubric counts, as wherever scores
            # are compared: an older one is due to be redone, so its draft
            # is still waiting for a score.
            current = Q(
                quality_score__isnull=False,
                quality_scorer__startswith="typesafe/",
                quality_scorer__endswith=letter_quality._RUBRIC_SUFFIX,
            )
            # The same eligibility as the unscored count below, so the two
            # numbers describe one population and a scored draft that is
            # speculative or unconsented cannot make the level SCORING by
            # itself (review).
            # chosen=False on both: choosing a draft inserts an unscored copy
            # stamped with the pick time, which read as an eligible draft the
            # scorer had missed and flipped the badge to NOT SCORING while
            # scoring worked.
            out["scored"] = ProposedAppeal.objects.filter(
                current,
                quality_scored_at__gte=since,
                speculative=False,
                chosen=False,
                for_denial__use_external=True,
            ).count()
            # Drafts that should have been scored and were not: consented,
            # real (not speculative), old enough that a score in flight would
            # have landed, and still without a current one.
            settled = now - datetime.timedelta(seconds=letter_quality.DRAIN_SECONDS)
            eligible_unscored = ProposedAppeal.objects.filter(
                created_at__gte=since,
                created_at__lt=settled,
                speculative=False,
                chosen=False,
                for_denial__use_external=True,
            ).exclude(current)
            out["unscored"] = eligible_unscored.count()

            health = ExternalServiceHealth.objects.filter(
                service=letter_quality.SERVICE
            ).first()
            success_at = health.last_success_at if health else None
            failure_at = health.last_failure_at if health else None
            out["last_success_at"] = success_at
            out["last_failure_at"] = failure_at
            out["last_failure"] = health.last_failure if health else ""
            out["last_failure_hint"] = AdminStatusView._scoring_failure_hint(
                out["last_failure"]
            )
            out["recovered"] = bool(
                failure_at and success_at and success_at > failure_at
            )
            fresh_failure = bool(
                failure_at
                and failure_at >= since
                and (success_at is None or failure_at > success_at)
            )
            # Eligible drafts newer than the last recorded success that never
            # got a score: scoring stopped in a way the failure hook cannot
            # see (it never ran), and one older score must not keep the badge
            # green all day (review).
            stalled = eligible_unscored
            if success_at is not None:
                stalled = stalled.filter(created_at__gt=success_at)
            out["stalled"] = stalled.count()

            if not letter_quality.enabled():
                out["level"] = "off"
            elif fresh_failure:
                out["level"] = "failing"
            elif out["stalled"]:
                out["level"] = "not_scoring"
            elif out["scored"]:
                out["level"] = "scoring"
            elif out["unscored"]:
                out["level"] = "not_scoring"
            else:
                out["level"] = "idle"
        except Exception as e:
            logger.opt(exception=True).warning("Letter scoring health check failed")
            out["ok"] = False
            out["error"] = str(e)
        return out

    @staticmethod
    def _storage_status() -> Dict[str, Any]:
        """Whether the external (encrypted) storage backend is reachable.

        Every backend and recent documents' copies are on the Storage Health
        page (StorageHealthView)."""
        from django.conf import settings

        es = getattr(settings, "EXTERNAL_STORAGE", None)
        reach = storage_health.check_reachable(es)
        return {
            "ok": reach["ok"],
            "error": reach["error"],
            "location": getattr(es, "location", None),
        }


class StorageHealthView(View):
    """Staff storage health: every backend uploads are written to.

    Whether each backend answers, whether its copies leave the app's disk,
    whether recent documents have their copies, and (on POST, since it
    writes) whether a test file round-trips through each.
    The checks themselves live in storage_health.py. Every read-only check
    runs on a worker thread the page stops waiting for at its time limit,
    so a dead backend slows the page rather than hanging it, even when the
    call underneath is stuck. The write test is the exception: a write
    stuck inside one system call holds the request until it returns.
    """

    template_name = "storage_health.html"

    def get(self, request) -> HttpResponse:
        return self._render(request, self._sample_size(request.GET.get("sample")))

    def post(self, request) -> HttpResponse:
        return self._render(
            request,
            self._sample_size(request.POST.get("sample")),
            run_write_test=True,
        )

    @staticmethod
    def _sample_size(raw: Optional[str]) -> int:
        if not raw:
            return storage_health.DEFAULT_SAMPLE
        try:
            size = int(raw)
        except ValueError:
            return storage_health.DEFAULT_SAMPLE
        return max(0, min(size, storage_health.MAX_SAMPLE))

    def _render(
        self, request, sample: int, run_write_test: bool = False
    ) -> HttpResponse:
        ctx = storage_health.report(sample, run_write_test=run_write_test)
        ctx.update(
            title="Storage Health",
            generated_at=timezone.now(),
            sample_size=sample,
            more_sample=min(max(sample * 3, 10), storage_health.MAX_SAMPLE),
        )
        return render(request, self.template_name, ctx)


class AdminModelQueryView(View):
    """Staff page to send an ad-hoc prompt at one specific model backend.

    Reached from the "query" link on each row of the system status page. The
    status page answers "is this backend up?"; this answers the follow-up
    question, "what does it actually say?" -- useful for telling a backend
    that is merely slow apart from one returning refusals, empty text, or a
    credentials error, without waiting for a real appeal to route to it.

    The prompt goes straight to the chosen backend via
    ``model_query.query_model``: no router selection, no fan-out, no
    fallback to a different model, so the captured response is attributable
    to that backend. It makes a real (billable) inference call, hence
    staff-only and never triggered by simply loading the page.
    """

    template_name = "admin_model_query.html"
    unknown_ref_error = (
        "Unknown model reference. It may be from an older deployment "
        "-- pick a backend below and try again."
    )

    def get(self, request):
        ref = request.GET.get("ref") or ""
        return self._render(request, ref=ref)

    def post(self, request):
        ref = request.POST.get("ref") or ""
        prompt = (request.POST.get("prompt") or "").strip()
        system_prompt = (request.POST.get("system_prompt") or "").strip()
        temperature = model_query.clamp_temperature(request.POST.get("temperature"))
        timeout = model_query.clamp_timeout(request.POST.get("timeout"))

        result: Optional[Dict[str, Any]] = None
        error: Optional[str] = None
        model = self._lookup(ref)
        if model is None:
            error = self.unknown_ref_error
        elif not prompt:
            error = "Enter a prompt to send."
        elif len(prompt) > model_query.MAX_PROMPT_LENGTH:
            error = (
                f"Prompt is too long ({len(prompt)} characters); "
                f"the limit is {model_query.MAX_PROMPT_LENGTH}."
            )
        else:
            logger.info(
                f"Staff user {request.user.username} sending a direct query to "
                f"model {model} ({len(prompt)} chars, timeout {timeout:g}s)"
            )
            result = model_query.query_model(
                model,
                prompt,
                system_prompt=system_prompt,
                temperature=temperature,
                timeout=timeout,
            )

        return render(
            request,
            self.template_name,
            self._context(
                ref=ref,
                prompt=prompt,
                system_prompt=system_prompt,
                temperature=temperature,
                timeout=timeout,
                result=result,
                error=error,
            ),
        )

    @staticmethod
    def _lookup(ref: str):
        """Resolve a model reference, treating a broken router as "not found"
        so the page renders an error row instead of a 500."""
        try:
            return model_query.find_model_by_ref(ref)
        except Exception:
            logger.opt(exception=True).error("Error resolving model reference")
            return None

    def _render(self, request, **kwargs):
        return render(request, self.template_name, self._context(**kwargs))

    def _context(
        self,
        ref: str = "",
        prompt: str = "",
        system_prompt: str = "",
        temperature: float = model_query.DEFAULT_TEMPERATURE,
        timeout: float = model_query.DEFAULT_TIMEOUT,
        result: Optional[Dict[str, Any]] = None,
        error: Optional[str] = None,
    ) -> Dict[str, Any]:
        available: List[Dict[str, Any]] = []
        selected: Optional[Dict[str, Any]] = None
        enumeration_error: Optional[str] = None
        try:
            for candidate_ref, candidate in model_query.enumerate_queryable_models():
                described = model_query.describe_model(candidate, ref=candidate_ref)
                available.append(described)
                if candidate_ref == ref:
                    selected = described
        except Exception as e:
            logger.opt(exception=True).error("Error enumerating model backends")
            enumeration_error = str(e)

        if ref and selected is None and error is None and enumeration_error is None:
            error = self.unknown_ref_error

        return {
            "title": "Query a Model Backend",
            "ref": ref,
            "selected": selected,
            "available": available,
            "enumeration_error": enumeration_error,
            "prompt": prompt,
            "system_prompt": system_prompt,
            "temperature": temperature,
            "timeout": timeout,
            "default_system_prompt": model_query.DEFAULT_SYSTEM_PROMPT,
            "max_prompt_length": model_query.MAX_PROMPT_LENGTH,
            "max_timeout": model_query.MAX_TIMEOUT,
            "result": result,
            "error": error,
        }


# The test decision the status board's button asks Jev: a fixed sentence
# or two and one yes/no question, like the deploy-time probe
# (model_health_check.TYPESAFE_PROBE_STATE): no user data, a few dozen
# tokens. The state says what a Timbit is, so the right answer is yes.
JEV_TEST_QUESTION = "Is timbit a doughnut hole?"
JEV_TEST_STATE = (
    "A Timbit is a bite-sized ball of fried dough sold by Tim Hortons, a "
    "Canadian coffee and doughnut chain. Timbits are made from the dough "
    "cut out of the centre of a doughnut."
)
JEV_TEST_QUESTIONS = {"probe": {"type": "noul", "instructions": JEV_TEST_QUESTION}}
# A probability at or above this reads as Y.
JEV_TEST_YES_AT = 0.5
# How long the button waits for Jev's answer. Shorter than the deploy
# check's 30 s: someone is watching this one.
JEV_TEST_TIMEOUT_SECONDS = 20.0


class AdminJevTestView(View):
    """Staff page that asks TypeSafe's Jev one test decision ("Is timbit a
    doughnut hole?") and shows what came back: Y or N with the probability,
    the latency and the model that answered, or why it failed or was not
    sent (no API key, a spent budget, a cooldown, a refused setting), in the
    categories the deploy-time check uses (model_health_check.check_typesafe
    with this page's state and question).

    Reached from the Jev panel of the system status page. A GET only shows
    the question and the button; the POST makes the real (billable) call,
    counted under TypeSafe's "other" use and as a probe in the LLM usage
    metrics, so it is never made by simply loading a page.
    """

    template_name = "admin_jev_test.html"

    def get(self, request):
        return self._render(request, result=None)

    def post(self, request):
        from asgiref.sync import async_to_sync

        from fighthealthinsurance.ml import model_health_check as mhc

        entry = mhc.typesafe_entry()
        if entry.enabled:
            logger.info(
                f"Staff user {request.user.username} asking Jev the test decision"
            )
            try:
                entry = async_to_sync(mhc.check_typesafe)(
                    entry,
                    JEV_TEST_TIMEOUT_SECONDS,
                    state=JEV_TEST_STATE,
                    questions=JEV_TEST_QUESTIONS,
                )
            except Exception as e:
                # check_typesafe categorizes what ask() raises; this is a
                # failure of the check itself (the bridge, the ledger wait).
                logger.opt(exception=True).error("Jev test decision failed")
                entry.category = mhc.CATEGORY_OTHER
                entry.error = type(e).__name__
        # Without a key the entry already reads "skipped: " and why, and
        # nothing was sent.
        return self._render(request, result=entry)

    def _render(self, request, result):
        from fighthealthinsurance.ml import model_health_check as mhc

        ctx: Dict[str, Any] = {
            "title": "Jev test decision",
            "question": JEV_TEST_QUESTION,
            "state": JEV_TEST_STATE,
            "model": typesafe.model_name(),
            "key_present": typesafe.configured(),
            "yes_at": JEV_TEST_YES_AT,
            "timeout_seconds": JEV_TEST_TIMEOUT_SECONDS,
            # check_typesafe first waits this long for this pod's spend
            # ledger, before the call's own timeout starts.
            "ledger_wait_seconds": mhc.TYPESAFE_LEDGER_WAIT_SECONDS,
            "result": None,
        }
        if result is not None:
            probability = result.probability
            ctx["result"] = {
                "ok": result.ok,
                "category": result.category,
                "error": result.error,
                "hint": AdminStatusView._scoring_failure_hint(result.error),
                "latency_ms": result.latency_ms,
                "probability": probability,
                # The model TypeSafe said answered: the versioned id, even
                # when TYPESAFE_MODEL names an alias.
                "answered_model": result.answered_model,
                "answer": (
                    None
                    if probability is None
                    else ("Y" if probability >= JEV_TEST_YES_AT else "N")
                ),
            }
        return render(request, self.template_name, ctx)


class ResendStuckFaxView(View):
    """Release a stranded vendor-send claim and re-dispatch the fax.

    A fax whose worker died mid-send (OOM, eviction, node loss) leaves
    ``vendor_send_completed`` True with no in-process ``except`` alive to
    release it. ``send_fax_via_vendor`` then short-circuits on that claim
    forever, so the fax can never be retried by any normal path -- it just
    sits in the status dashboard as "STUCK". Clearing it by hand meant a
    shell on a prod pod; this is that operation, gated and audited.

    POST only, and deliberately so: a GET would let a crawler, a prefetch or
    a mis-pasted link re-fax a patient's appeal to an insurer.

    The one thing this must never do is re-send a fax that actually went
    through. A stranded claim means the send was CLAIMED, not that it
    completed -- the claim is taken before the document is handed to the
    vendor. So the guard is ``fax_success``: if the fax succeeded, refuse,
    whatever the claim says. ``precheck_fax`` enforces the same rule
    downstream, but refusing here keeps a dashboard mis-click from ever
    reaching the send path.

    Nor may it release a claim whose sender may still be dialing. It waits
    until that send finished and released the claim, or started more than
    STAFF_RESEND_AFTER ago, and otherwise says when to try again.
    """

    def post(self, request):
        from fighthealthinsurance.helpers.fax_helpers import _dispatch_or_ray_fax
        from fighthealthinsurance.models import FaxesToSend

        fax_uuid = (request.POST.get("uuid") or "").strip()
        if not fax_uuid:
            return HttpResponse("Missing uuid", status=400)
        try:
            fax = FaxesToSend.objects.get(uuid=fax_uuid)
        except (FaxesToSend.DoesNotExist, ValidationError, ValueError):
            return HttpResponse("No such fax", status=404)

        if fax.fax_success:
            # Already delivered; re-sending would fax the insurer twice.
            logger.warning(
                f"Staff resend refused for fax uuid={fax.uuid}: already successful"
            )
            return HttpResponse("Fax already sent successfully; refusing", status=409)
        if not fax.destination or not fax.destination.strip():
            # Blank and whitespace-only pass an `is None` check but precheck_fax
            # treats them as missing, so the endpoint would report a resend
            # started that could never send (external review).
            return HttpResponse("Fax has no destination", status=400)

        now = timezone.now()
        sender_stopped = (
            Q(attempting_to_send_as_of__isnull=True)
            | Q(attempting_to_send_as_of__lt=now - STAFF_RESEND_AFTER)
            | Q(sent=True, vendor_send_completed=False)
        )
        # Marking a new attempt, unsent and started now, in the same update
        # turns away a second click.
        # fax_success again here: a send may have been delivered since the
        # load above.
        taken = (
            FaxesToSend.objects.filter(pk=fax.pk, fax_success=False)
            .filter(sender_stopped)
            .update(
                vendor_send_completed=False, sent=False, attempting_to_send_as_of=now
            )
        )
        if not taken:
            current = (
                FaxesToSend.objects.filter(pk=fax.pk)
                .values("fax_success", "attempting_to_send_as_of")
                .first()
            )
            if current is None:
                return HttpResponse("No such fax", status=404)
            if current["fax_success"]:
                logger.warning(
                    f"Staff resend refused for fax uuid={fax.uuid}: already successful"
                )
                return HttpResponse(
                    "Fax already sent successfully; refusing", status=409
                )
            logger.warning(
                f"Staff resend refused for fax uuid={fax.uuid}: a send may be running"
            )
            started = current["attempting_to_send_as_of"]
            if started is None:
                return HttpResponse(
                    "A send of this fax may still be running, so nothing was sent.",
                    status=409,
                )
            minutes = int(STAFF_RESEND_AFTER.total_seconds() // 60)
            return HttpResponse(
                f"A send of this fax started at {started:%Y-%m-%d %H:%M} UTC and "
                f"may still be running, so nothing was sent. A resend can start "
                f"{minutes} minutes after a send starts: try again after "
                f"{started + STAFF_RESEND_AFTER:%H:%M} UTC.",
                status=409,
            )
        logger.info(f"Staff {request.user} resending fax uuid={fax.uuid}")
        try:
            # force_restart because this IS the explicit resend that flag is
            # for: the workflow id is deterministic per fax, so a failed send
            # whose run is still open would raise WorkflowAlreadyStartedError
            # and this recovery endpoint would answer 502 for the one case it
            # exists to handle (external review). The same Temporal-else-Ray
            # switch as staging, so a fax whose first dispatch failed can be
            # sent with Temporal off or down.
            _dispatch_or_ray_fax(fax.hashed_email, str(fax.uuid), force_restart=True)
        except Exception as e:
            logger.opt(exception=True).error(
                f"Staff resend failed to start a send for fax uuid={fax.uuid}"
            )
            # Nothing started, so the next click may try again at once.
            FaxesToSend.objects.filter(pk=fax.pk, attempting_to_send_as_of=now).update(
                attempting_to_send_as_of=None
            )
            return HttpResponse(f"Could not start send: {e}", status=502)
        return HttpResponse("Resend started")


class ScheduleFollowUps(View):
    """A view to go through and schedule any missing follow ups.

    Runs schedule_follow_ups on all denials with an email address.
    The function is idempotent (uses update_or_create and skips
    past-dated follow-ups) so it's safe to run on denials that
    already have some or all follow-ups scheduled.
    """

    def get(self, request):
        denials = Denial.objects.filter(raw_email__isnull=False).iterator()
        c = 0
        for denial in denials:
            if denial.raw_email is None:
                continue
            schedule_follow_ups(denial.raw_email, denial)
            c = c + 1
        return HttpResponse(str(c))


class FollowUpEmailSenderView(generic.FormView):
    """A view to test the follow up sender."""

    template_name = "followup_test.html"
    form_class = FollowUpTestForm

    def form_valid(self, form):
        s = FollowUpEmailSender()
        typed = form.cleaned_data["email"]
        sent: int
        if isinstance(typed, int):
            sent = s.send_all(count=typed)
        else:
            sent = s.dosend(email=typed)
        return HttpResponse(str(sent))


class ThankyouSenderView(generic.FormView):
    """Find a professional signup by address, to thank them.

    Sends nothing itself: it opens the signup's own thank-you page
    (:class:`ProSignupActionView`), which says when the thank-you can't go
    out and otherwise asks staff to confirm it.
    """

    template_name = "followup_test.html"
    form_class = core_forms.ThankyouLeadForm

    def form_valid(self, form):
        # An address can have more than one row. One that can't be thanked
        # comes first, so its page says why; otherwise the newest.
        pro = (
            InterestedProfessional.objects.filter(
                email__iexact=form.cleaned_data["email"]
            )
            .order_by("-blocked", "-unsubscribed", "-thankyou_email_sent", "-id")
            .first()
        )
        if pro is None:
            form.add_error("email", "No professional signed up with this address.")
            return self.form_invalid(form)
        return redirect("pro_signup_action", pro.id, pro_signup_actions.THANKYOU)


class ActivateProUserView(generic.FormView):
    template_name = "pro_domain_task.html"
    form_class = core_forms.ActivateProForm

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["title"] = "Activate Pro User"
        context["heading"] = "Activate Pro User Domain"
        context["description"] = "Enter the phone number of the domain to activate."
        context["button_text"] = "Activate"
        return context

    def form_valid(self, form):
        phonenumber = form.cleaned_data.get("phonenumber")
        try:
            domain = UserDomain.objects.get(visible_phone_number=phonenumber)
        except UserDomain.DoesNotExist:
            return HttpResponse(
                f"No domain found with phone number {phonenumber}", status=404
            )
        domain.active = True
        domain.save()
        # Update all professionals associated with the domain
        professionals = ProfessionalUser.objects.filter(domains__in=[domain])
        professionals.update(active=True)
        # Bulk update the auth users
        user_ids = list(professionals.values_list("user_id", flat=True))
        User.objects.filter(id__in=user_ids).update(is_active=True)
        # Bulk update domain relations
        ProfessionalDomainRelation.objects.filter(domain=domain).update(
            active_domain_relation=True,
            pending_domain_relation=False,
            suspended=False,
            rejected=False,
        )
        return HttpResponse("Pro user activated")


class EnableBetaForDomainView(generic.FormView):
    """A view to enable beta features for a user domain by phone number."""

    template_name = "pro_domain_task.html"
    form_class = core_forms.ActivateProForm

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["title"] = "Enable Beta Features"
        context["heading"] = "Enable Beta Features for Domain"
        context["description"] = (
            "Enter the phone number of the domain to enable beta features."
        )
        context["button_text"] = "Enable Beta"
        return context

    def form_valid(self, form):
        try:
            phonenumber = form.cleaned_data.get("phonenumber")
            domain = UserDomain.objects.get(visible_phone_number=phonenumber)
            with transaction.atomic():
                domain.beta = True
                domain.save()
            return HttpResponse(
                f"Beta features enabled for domain {domain.name} ({phonenumber})"
            )
        except UserDomain.DoesNotExist:
            return HttpResponse(
                f"No domain found with phone number {phonenumber}", status=404
            )
        except Exception as e:
            logger.opt(exception=True).error(
                f"Error enabling beta for domain with phone {phonenumber}: {str(e)}"
            )
            return HttpResponse(f"Error enabling beta: {str(e)}", status=500)


class FollowUpFaxSenderView(generic.FormView):
    """Send faxes people asked for that never went out: one person's, or a
    number of them (SendFaxHelper.staff_sendable_faxes)."""

    template_name = "followup_test.html"
    form_class = core_forms.FaxSenderForm

    def form_valid(self, form):
        typed = form.cleaned_data["email"]
        if isinstance(typed, int):
            result = SendFaxHelper.blocking_dosend_all(count=typed)
        else:
            result = SendFaxHelper.blocking_dosend_target(email=typed)

        if not result.tried:
            return HttpResponse(
                "No faxes to send. This page sends only faxes people asked for "
                "in the last 30 days that never went out. Older ones are in the "
                "fax queue on the status page."
            )
        message = f"Sent {result.sent} of {result.tried}."
        if result.sent < result.tried:
            message += (
                " The rest failed or may still be sending: check the fax queue "
                "on the status page before sending again."
            )
        return HttpResponse(message)


class _SendBulkMailView(generic.FormView):
    """Shared machinery for the staff broadcast-email pages.

    Subclasses pick an audience by naming the actor method that knows how to
    enumerate its recipients and supplying a recipient count for the page. Both
    audiences use the same compose form (subject + HTML + text + optional test
    address), the same Ray-backed send, and the same result reporting; only the
    recipient set and the page copy differ.
    """

    template_name = "send_bulk_email.html"
    form_class = core_forms.SendMailingListMailForm

    # Name of the MailingListActor method that sends to this audience. Looked up
    # by name so the actor handle stays a plain Ray handle.
    actor_method_name: str = ""
    # Page copy: the heading, and how recipients are described in the count box,
    # the warning, and result/error messages.
    page_title: str = ""
    audience_label: str = ""
    audience_noun: str = ""

    def recipient_count(self) -> int:
        raise NotImplementedError

    @staticmethod
    def _distinct_email_count(qs: QuerySet[Any]) -> int:
        """Count distinct (case-insensitive) email addresses in a queryset.

        Matches what the actor actually sends -- it dedupes recipients by
        lowercased address -- so the page never overstates a send because
        someone signed up twice.
        """
        return int(
            qs.annotate(_lower_email=Lower("email"))
            .values("_lower_email")
            .distinct()
            .count()
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["title"] = self.page_title
        context["audience_label"] = self.audience_label
        context["recipient_count"] = self.recipient_count()
        return context

    def form_valid(self, form):
        subject = form.cleaned_data.get("subject")
        html_content = form.cleaned_data.get("html_content")
        text_content = form.cleaned_data.get("text_content")
        test_email = form.cleaned_data.get("test_email")

        # Without a cluster to attach to, touching the actor ref would auto-init
        # a local Ray cluster in this web process just to send staff mail. Tell
        # the operator plainly instead -- this is a synchronous admin action, so
        # a clear message beats a silent cluster (and a confusing timeout).
        if not ray_cluster_available():
            logger.warning(
                f"{self.audience_noun.capitalize()} send requested but no Ray "
                "cluster is available"
            )
            return HttpResponse(
                f"No Ray cluster available; {self.audience_noun} email not sent.",
                status=503,
            )

        try:
            # Use ray actor for sending emails
            actor = mailing_list_actor_ref.get
            remote_method = getattr(actor, self.actor_method_name)
            try:
                future = remote_method.remote(
                    subject, html_content, text_content, test_email
                )
            except Exception:
                # First use of the handle; see BaseActorRef.invalidate.
                mailing_list_actor_ref.invalidate()
                raise
            sent_count, failed_count, blocked_count = ray.get(future)

            if test_email:
                masked_email = mask_email_for_logging(test_email)
                return HttpResponse(f"Test email sent successfully to {masked_email}")
            else:
                logger.info(
                    f"Staff user {self.request.user.username} sent a "
                    f"{self.audience_noun} email to {sent_count} recipients "
                    f"({failed_count} failed, {blocked_count} blocked)"
                )
                return HttpResponse(
                    f"{self.audience_label} email sent. Success: {sent_count}, "
                    f"Failed: {failed_count}, Blocked: {blocked_count}"
                )
        except Exception as e:
            logger.opt(exception=True).error(
                f"Error sending {self.audience_noun} email: {e}"
            )
            # Generic message only: exception text can carry hostnames or
            # addresses, and HttpResponse renders it unescaped. Details stay in
            # the log line above (matching ProConnectorProcessView's pattern).
            return HttpResponse(
                f"Error sending {self.audience_noun} email. The error has been "
                "logged; please try again.",
                status=500,
            )


class SendMailingListMailView(_SendBulkMailView):
    """A view to send emails to all mailing list subscribers."""

    actor_method_name = "send_mailing_list_email"
    page_title = "Send Mailing List Email"
    audience_label = "Mailing list"
    audience_noun = "mailing list"

    def recipient_count(self) -> int:
        return self._distinct_email_count(MailingListSubscriber.objects.all())


class SendInterestedProfessionalMailView(_SendBulkMailView):
    """A view to send emails to all interested professionals.

    The counterpart of the mailing-list broadcast for the professional signup
    list. Recipients are every professional signup except test/spam records and
    anyone who opted out (see ``mailable_interested_professionals``), deduped by
    address. Unlike the pro-connector workflow -- which introduces one
    professional at a time and records per-record state -- this is a one-shot
    broadcast and writes nothing back to the records, so it neither consumes nor
    disturbs the pro-connector queue.
    """

    actor_method_name = "send_interested_professional_email"
    page_title = "Send Interested Professional Email"
    audience_label = "Interested professional"
    audience_noun = "interested professional"

    def recipient_count(self) -> int:
        return self._distinct_email_count(mailable_interested_professionals())


# The context-level table's bucket for rows with no level. Its key stays
# UNKNOWN_MODEL_LABEL; only the label shown differs, because a missing level
# (rows from before levels were recorded) is not a missing model.
NO_CONTEXT_LEVEL_LABEL = "(no level recorded)"

# The combiner table's bucket for synthesized chooser drafts stored before
# the combining model was recorded (ChooserCandidate.synthesized_by).
COMBINER_NOT_RECORDED_LABEL = "(combiner not recorded)"

# What ModelAttemptRecorder stores when a call record has no model name.
ATTEMPT_UNKNOWN_MODEL = "unknown"

# Outcomes the call table gives a column each. Everything else
# (not_registered, no_prompt, all_backends_failed, and any outcome the
# pipeline adds later) is summed into "other", so a new outcome string can
# never drop out of the totals.
CALL_FAILURE_OUTCOMES = ("runt_only", "rejected_at_peek", "no_output", "error")

# The medians read at most this many ok-call durations per page load, newest
# first, so a busy month cannot turn the page into a table scan. The rolling
# windows share one read, so the shorter ones are filled before the longer
# ones lose anything; calendar periods each read an equal share of it.
CALL_DURATION_SAMPLE_CAP = 10_000

# Names on the usage tables that are buckets, not models. They have no
# backend to be healthy or retired, so their state says so instead.
PLACEHOLDER_MODEL_LABELS = frozenset(
    {
        SYNTHESIZED_MODEL_NAME,
        TEMPLATE_MODEL_NAME,
        UNKNOWN_MODEL_LABEL,
        TEMPLATE_PICK_LABEL,
        SHARED_APPEAL_LABEL,
        ATTEMPT_UNKNOWN_MODEL,
        COMBINER_NOT_RECORDED_LABEL,
    }
)


# ChatTurn call statuses the live chat table gives a column each. The rest
# ("scored") is the calls that returned a usable candidate.
CHAT_CALL_PROBLEMS = (
    STATUS_LATE,
    STATUS_UNSCORED,
    STATUS_ERROR,
    STATUS_EMPTY,
    STATUS_REPEAT,
)

# ChatTurn columns the live chat section reads. Every one is metadata: model
# labels, enums, flags, the calls list (labels, statuses, times, scores) and
# the shadow scores (numbers, the scorer string and an outcome).
CHAT_TURN_FIELDS = (
    "created_at",
    "outcome",
    "use_external",
    "backends",
    "fallback_backends",
    "calls",
    "winner_model",
    "winner_external",
    "runner_up_model",
    "retry_ran",
    "retry_used",
    "alternate_offered",
    "alternate_model",
    "alternate_cross_model",
    "preferred",
    "external_start",
    "gate_used",
    "gate_outcome",
    "gate_scorer",
    "gate_demoted_delivered",
    "gate_crucial",
    "rank_outcome",
    "rank_changed",
    "alternate_reason",
    "shadow_outcome",
    "shadow_scorer",
    "shadow_winner_answers",
    "shadow_winner_verdict",
    "shadow_winner_asks_again",
    "shadow_winner_promises",
    "shadow_second_answers",
    "shadow_second_verdict",
    "shadow_second_asks_again",
    "shadow_second_promises",
)


def _percent(part: int, whole: int) -> Optional[float]:
    """part / whole as a percentage, or None when there is no whole."""
    return part / whole * 100.0 if whole else None


def _chat_label(name: Any) -> str:
    return normalize_model_label(name) or ATTEMPT_UNKNOWN_MODEL


class _ShadowSeries:
    """The scores from one complete scorer string (the model that answered
    plus the rubric): per-model sums, the agreement counts and the picks it
    left unscored."""

    def __init__(self) -> None:
        self.newest: Optional[datetime.datetime] = None
        self.turns = 0
        self.models: Dict[str, Dict[str, Any]] = {}
        # Keyed by the person's pick: agreed / disagreed / tied.
        self.agreement: Dict[str, Counter] = {
            "primary": Counter(),
            "alternate": Counter(),
        }
        self.picks_unscored = 0

    def add_reply(
        self, model: Any, answers: Any, verdict: Any, asks_again: Any, promises: Any
    ) -> Optional[float]:
        score = chat_shadow.composite_score(answers, verdict, asks_again, promises)
        if score is None:
            return None
        label = _chat_label(model)
        row = self.models.get(label)
        if row is None:
            row = {
                "model_name": label,
                "shadow_scored": 0,
                "_answers": 0.0,
                "_verdict": 0.0,
                "_asks_again": 0.0,
                "_promises": 0.0,
                "_composite": 0.0,
            }
            self.models[label] = row
        row["shadow_scored"] += 1
        row["_answers"] += float(answers)
        row["_verdict"] += float(verdict)
        row["_asks_again"] += float(asks_again)
        row["_promises"] += float(promises)
        row["_composite"] += score
        return score

    def picks(self) -> int:
        counted = self.agreement["primary"] + self.agreement["alternate"]
        return sum(counted.values()) + self.picks_unscored


class _ShadowTally:
    """One window's chat shadow scores (ml/chat_shadow.py), fed one turn at
    a time: per-model means, and how often the answer Jev scored higher is
    the one the person picked side by side.

    One EXACT scorer, as for draft quality: the scorer string (the model
    that answered plus the rubric) of the newest turn scored under the
    current chat rubric in the window. Turns scored by any other scorer
    (another rubric, or the same rubric answered by another model version)
    are counted in ``other_scorer`` and never averaged in, so a change on
    TypeSafe's side cannot pass for a change in a backend.

    A turn's second answer belongs to the alternate's model when an
    alternate was offered, and to the runner-up's model otherwise.
    """

    def __init__(self) -> None:
        self.outcomes: Counter = Counter()
        self.series: Dict[str, _ShadowSeries] = {}
        self.other_rubric = 0
        # Picks on turns with no scores of the current rubric.
        self.picks_unscored = 0

    def add(
        self,
        created_at: Optional[datetime.datetime],
        winner: Any,
        second_model: Any,
        alternate_offered: bool,
        preferred: str,
        outcome: str,
        scorer: str,
        winner_scores: Tuple[Any, Any, Any, Any],
        second_scores: Tuple[Any, Any, Any, Any],
    ) -> None:
        if outcome:
            self.outcomes[outcome] += 1
        picked = alternate_offered and preferred in ("primary", "alternate")
        series: Optional[_ShadowSeries] = None
        if outcome == chat_shadow.SCORED:
            if chat_shadow.same_rubric(scorer):
                series = self.series.get(scorer)
                if series is None:
                    series = self.series[scorer] = _ShadowSeries()
            else:
                self.other_rubric += 1
        if series is None:
            if picked:
                self.picks_unscored += 1
            return
        series.turns += 1
        if created_at is not None and (
            series.newest is None or created_at > series.newest
        ):
            series.newest = created_at
        winner_score = series.add_reply(winner, *winner_scores) if winner else None
        second_score = series.add_reply(second_model, *second_scores)
        if not picked:
            return
        if winner_score is None or second_score is None:
            series.picks_unscored += 1
            return
        if winner_score == second_score:
            verdict = "tied"
        else:
            jev_pick = "primary" if winner_score > second_score else "alternate"
            verdict = "agreed" if jev_pick == preferred else "disagreed"
        series.agreement[preferred][verdict] += 1

    @staticmethod
    def _agreement_row(label: str, counts: Counter) -> Dict[str, Any]:
        agreed, disagreed, tied = (
            counts["agreed"],
            counts["disagreed"],
            counts["tied"],
        )
        return {
            "picked": label,
            "pairs": agreed + disagreed + tied,
            "agreed": agreed,
            "disagreed": disagreed,
            "tied": tied,
            # Ties say nothing either way, so they stay out of the rate.
            "rate": _percent(agreed, agreed + disagreed),
        }

    def _latest(self) -> Optional[str]:
        """The scorer of the newest scored turn (ties: more turns, then the
        name, so the pick never depends on row order)."""
        if not self.series:
            return None
        oldest = datetime.datetime.min.replace(tzinfo=datetime.timezone.utc)
        return max(
            self.series.items(),
            key=lambda item: (item[1].newest or oldest, item[1].turns, item[0]),
        )[0]

    def result(self) -> Dict[str, Any]:
        latest = self._latest()
        chosen = self.series[latest] if latest is not None else _ShadowSeries()
        others = [s for name, s in self.series.items() if name != latest]
        rows = []
        for row in chosen.models.values():
            n = row["shadow_scored"]
            rows.append(
                {
                    "model_name": row["model_name"],
                    "shadow_scored": n,
                    "shadow_answers": row["_answers"] / n,
                    "shadow_verdict": row["_verdict"] / n,
                    "shadow_asks_again": row["_asks_again"] / n,
                    "shadow_promises": row["_promises"] / n,
                    "shadow_composite": row["_composite"] / n,
                }
            )
        rows.sort(key=lambda r: (-r["shadow_scored"], r["model_name"]))
        total = chosen.agreement["primary"] + chosen.agreement["alternate"]
        return {
            "summary": {
                "scored": self.outcomes[chat_shadow.SCORED],
                "failed": self.outcomes[chat_shadow.FAILED],
                "timeout": self.outcomes[chat_shadow.TIMEOUT],
                "scorer": latest or "",
                "other_scorer": self.other_rubric + sum(s.turns for s in others),
                # Picks the agreement table leaves out: no scores from the
                # scorer above on both answers.
                "picks_unscored": (
                    self.picks_unscored
                    + chosen.picks_unscored
                    + sum(s.picks() for s in others)
                ),
            },
            "rows": rows,
            "agreement": [
                self._agreement_row("Primary answer", chosen.agreement["primary"]),
                self._agreement_row("Alternate answer", chosen.agreement["alternate"]),
                self._agreement_row("Either", total),
            ],
        }


class _ChatTally:
    """One window's live chat numbers, fed one ChatTurn row at a time."""

    def __init__(self) -> None:
        self.outcomes: Counter = Counter()
        self.turns = 0
        self.external_allowed = 0
        self.external_wins = 0
        self.retry_ran = 0
        self.retry_used = 0
        self.alternates = 0
        self.cross_alternates = 0
        self.picks: Counter = Counter()
        # How the primary pass started the outside models, per
        # ChatTurn.external_start value.
        self.external_starts: Counter = Counter()
        # Turns whose first pass never sent the outside models but a later
        # pass did: the retry (our reply was empty, too short or a false
        # promise) or a tool follow-up. They were not "never sent".
        self.externals_skipped_later = 0
        # The live Jev check on our reply: turns it held the outside models
        # for, by outcome, and of the fails, how many our own checks decided
        # without sending the reply to Jev; turns whose outside calls it kept
        # from being sent; and, of the OK turns where Jev failed the reply,
        # how many delivered an outside model's answer, and how many still
        # delivered our demoted reply because nothing else usable arrived.
        # Those last three leave out the fails our own checks decided, so
        # they stay a check on Jev's questions and thresholds.
        self.gate_turns = 0
        self.gate_outcomes: Counter = Counter()
        self.gate_fail_local = 0
        self.gate_saved = 0
        self.gate_fail_ok = 0
        self.gate_fail_external_wins = 0
        self.gate_fail_demoted_delivered = 0
        # The tiers: turns Jev read as crucial moments, rankings after a
        # borderline check (and how many replaced the race's pick), and
        # side-by-sides offered for a crucial moment.
        self.gate_crucial = 0
        self.rank_outcomes: Counter = Counter()
        self.rank_changed = 0
        self.alternates_crucial = 0
        self.same_model_pairs = 0
        self.same_model_picks: Counter = Counter()
        self.models: Dict[str, Dict[str, Any]] = {}
        self.durations: Dict[str, List[int]] = defaultdict(list)
        self.pairs: Dict[Tuple[str, str], Dict[str, Any]] = {}
        self.shadow = _ShadowTally()

    def _model(self, label: str) -> Dict[str, Any]:
        row = self.models.get(label)
        if row is None:
            row = {
                "model_name": label,
                "asked": 0,
                "wins": 0,
                "runner_up": 0,
                "calls": 0,
                **{status: 0 for status in CHAT_CALL_PROBLEMS},
                STATUS_SKIPPED: 0,
                "sbs_shown": 0,
                "sbs_answered": 0,
                "sbs_preferred": 0,
            }
            self.models[label] = row
        return row

    def add(self, row: Tuple[Any, ...]) -> None:
        (
            created_at,
            outcome,
            use_external,
            backends,
            fallback_backends,
            calls,
            winner,
            winner_external,
            runner_up,
            retry_ran,
            retry_used,
            alternate_offered,
            alternate,
            cross_model,
            preferred,
            external_start,
            gate_used,
            gate_outcome,
            gate_scorer,
            gate_demoted_delivered,
            gate_crucial,
            rank_outcome,
            rank_changed,
            alternate_reason,
            shadow_outcome,
            shadow_scorer,
            *shadow_scores,
        ) = row
        self.turns += 1
        self.shadow.add(
            created_at,
            winner,
            alternate if alternate_offered else runner_up,
            alternate_offered,
            preferred,
            shadow_outcome,
            shadow_scorer,
            (shadow_scores[0], shadow_scores[1], shadow_scores[2], shadow_scores[3]),
            (shadow_scores[4], shadow_scores[5], shadow_scores[6], shadow_scores[7]),
        )
        self.outcomes[outcome] += 1
        # Whether any outside call was sent on the turn, in any pass: a
        # first pass that skipped them can be followed by a retry that asks
        # them (our reply was empty, too short or a false promise).
        # The crucial side-by-side (a reserved call) is not one of the
        # turn's outside models: a pass that asked only it saved them.
        external_sent = any(
            isinstance(call, dict)
            and call.get("external") is True
            and call.get("reserved") is not True
            and call.get("status") != STATUS_SKIPPED
            for call in calls or []
        )
        if gate_used:
            self.gate_turns += 1
            self.gate_outcomes[gate_outcome] += 1
            if (
                isinstance(gate_crucial, float)
                and gate_crucial >= chat_gate.crucial_threshold()
            ):
                self.gate_crucial += 1
            if rank_outcome:
                self.rank_outcomes[rank_outcome] += 1
                if rank_changed:
                    self.rank_changed += 1
            failed_ours = chat_gate.from_our_checks(gate_scorer)
            if gate_outcome == chat_gate.FAIL and failed_ours:
                self.gate_fail_local += 1
            if (
                gate_outcome == chat_gate.PASS
                and external_start == STAGE_SKIPPED
                and not external_sent
            ):
                self.gate_saved += 1
            if (
                gate_outcome == chat_gate.FAIL
                and not failed_ours
                and outcome == ChatTurn.Outcome.OK
            ):
                self.gate_fail_ok += 1
                if winner_external is True:
                    self.gate_fail_external_wins += 1
                if gate_demoted_delivered:
                    self.gate_fail_demoted_delivered += 1
        if use_external:
            self.external_allowed += 1
        if retry_ran:
            self.retry_ran += 1
        if retry_used:
            self.retry_used += 1
        if external_start:
            self.external_starts[external_start] += 1
            if external_start == STAGE_SKIPPED and external_sent:
                self.externals_skipped_later += 1

        # A model counts as asked once per turn, however many calls it got:
        # every primary backend, and the fallbacks only when the retry ran.
        # A model whose every call on the turn was held back and never sent
        # (the routing policy's delay) was not asked.
        asked = {_chat_label(n) for n in (backends or [])}
        if retry_ran:
            asked |= {_chat_label(n) for n in (fallback_backends or [])}
        sent: Counter = Counter()
        held: Counter = Counter()
        for call in calls or []:
            if isinstance(call, dict):
                label = _chat_label(call.get("model"))
                if call.get("status") == STATUS_SKIPPED:
                    held[label] += 1
                else:
                    sent[label] += 1
        asked -= {label for label in held if not sent[label]}
        for label in asked:
            self._model(label)["asked"] += 1
        # Wins and outside-model wins go to the model whose reply was
        # delivered (winner_model): a tool follow-up's pick when one wrote
        # the reply, not the first pass's.
        winner_label = _chat_label(winner) if winner else None
        if outcome == ChatTurn.Outcome.OK and winner_label is not None:
            self._model(winner_label)["wins"] += 1
            if winner_external is True:
                self.external_wins += 1
        if runner_up:
            self._model(_chat_label(runner_up))["runner_up"] += 1

        for call in calls or []:
            if not isinstance(call, dict):
                continue
            label = _chat_label(call.get("model"))
            model_row = self._model(label)
            status = call.get("status")
            if status == STATUS_SKIPPED:
                # Never sent, so not a call.
                model_row[STATUS_SKIPPED] += 1
                continue
            model_row["calls"] += 1
            if status in CHAT_CALL_PROBLEMS:
                model_row[status] += 1
            ms = call.get("ms")
            if status in COMPLETED_STATUSES and isinstance(ms, int):
                self.durations[label].append(ms)

        if not alternate_offered:
            return
        self.alternates += 1
        if alternate_reason == ChatTurn.AlternateReason.CRUCIAL:
            self.alternates_crucial += 1
        if preferred:
            self.picks[preferred] += 1
        if not cross_model or winner_label is None or not alternate:
            # Two answers from one model say nothing about which model
            # people prefer, so these only get a count of their own.
            self.same_model_pairs += 1
            if preferred:
                self.same_model_picks[preferred] += 1
            return
        self.cross_alternates += 1
        alternate_label = _chat_label(alternate)
        pair = self.pairs.setdefault(
            (winner_label, alternate_label),
            {
                "primary_model": winner_label,
                "alternate_model": alternate_label,
                "offered": 0,
                "answered": 0,
                "primary": 0,
                "alternate": 0,
            },
        )
        pair["offered"] += 1
        for label in (winner_label, alternate_label):
            self._model(label)["sbs_shown"] += 1
        if preferred in ("primary", "alternate"):
            pair["answered"] += 1
            pair[preferred] += 1
            for label in (winner_label, alternate_label):
                self._model(label)["sbs_answered"] += 1
            picked = winner_label if preferred == "primary" else alternate_label
            self._model(picked)["sbs_preferred"] += 1

    def result(self) -> Dict[str, Any]:
        rows = list(self.models.values())
        for row in rows:
            row["win_rate"] = _percent(row["wins"], row["asked"])
            row["sbs_rate"] = _percent(row["sbs_preferred"], row["sbs_answered"])
            found = self.durations.get(row["model_name"])
            row["median_ms"] = int(round(statistics.median(found))) if found else None
        rows.sort(key=lambda r: (-r["asked"], -r["calls"], r["model_name"]))
        ok = self.outcomes[ChatTurn.Outcome.OK]
        shadow = self.shadow.result()
        return {
            "summary": {
                "turns": self.turns,
                "ok": ok,
                "failed": self.outcomes[ChatTurn.Outcome.FAILED],
                "timeout": self.outcomes[ChatTurn.Outcome.TIMEOUT],
                "external_allowed": self.external_allowed,
                "external_share": _percent(self.external_allowed, self.turns),
                "external_wins": self.external_wins,
                "external_win_share": _percent(self.external_wins, ok),
                "retry_ran": self.retry_ran,
                "retry_used": self.retry_used,
                "externals_after_delay": self.external_starts[STAGE_AFTER_DELAY],
                "externals_early": self.external_starts[STAGE_EARLY],
                "externals_after_check": self.external_starts[STAGE_AFTER_CHECK],
                # Never sent in any pass.
                "externals_skipped": self.external_starts[STAGE_SKIPPED]
                - self.externals_skipped_later,
                "externals_skipped_later": self.externals_skipped_later,
                "externals_held_back": sum(
                    self.external_starts[s]
                    for s in (
                        STAGE_AFTER_DELAY,
                        STAGE_EARLY,
                        STAGE_AFTER_CHECK,
                        STAGE_SKIPPED,
                    )
                ),
                "gate_turns": self.gate_turns,
                "gate_pass": self.gate_outcomes[chat_gate.PASS],
                "gate_borderline": self.gate_outcomes[chat_gate.BORDERLINE],
                "gate_crucial": self.gate_crucial,
                "rank_turns": sum(self.rank_outcomes.values()),
                "rank_picked": self.rank_outcomes[chat_gate.RANK_PICKED],
                "rank_changed": self.rank_changed,
                "alternates_crucial": self.alternates_crucial,
                "gate_fail": self.gate_outcomes[chat_gate.FAIL],
                "gate_fail_local": self.gate_fail_local,
                "gate_error": self.gate_outcomes[chat_gate.ERROR],
                "gate_timeout": self.gate_outcomes[chat_gate.TIMEOUT],
                "gate_skipped": self.gate_outcomes[chat_gate.SKIPPED],
                "gate_saved": self.gate_saved,
                "gate_saved_share": _percent(self.gate_saved, self.gate_turns),
                "gate_fail_ok": self.gate_fail_ok,
                "gate_fail_external_wins": self.gate_fail_external_wins,
                "gate_fail_external_win_share": _percent(
                    self.gate_fail_external_wins, self.gate_fail_ok
                ),
                "gate_fail_demoted_delivered": self.gate_fail_demoted_delivered,
                "alternates": self.alternates,
                "cross_alternates": self.cross_alternates,
                "picks": sum(self.picks.values()),
                "picked_primary": self.picks["primary"],
                "picked_alternate": self.picks["alternate"],
                "same_model_pairs": self.same_model_pairs,
                "same_model_picked_primary": self.same_model_picks["primary"],
                "same_model_picked_alternate": self.same_model_picks["alternate"],
            },
            "rows": rows,
            "side_by_side_rows": sorted(
                (r for r in rows if r["sbs_shown"]),
                key=lambda r: (-r["sbs_shown"], r["model_name"]),
            ),
            "pairs": sorted(
                self.pairs.values(),
                key=lambda p: (-p["offered"], p["primary_model"], p["alternate_model"]),
            ),
            "shadow": shadow,
            "shadow_rows": shadow["rows"],
        }


def _is_placeholder_model(name: str) -> bool:
    # "legacy-" covers legacy-unattributed and every legacy-unresolved (Class).
    return name in PLACEHOLDER_MODEL_LABELS or name.startswith("legacy-")


def _model_states(names: Iterable[str]) -> Dict[str, Dict[str, str]]:
    """Each model's state today, for the tags on the usage tables.

    Reads only what is already in memory or stored: the backend catalog and
    configuration classification (``enumerate_backend_checks``, which builds
    clients but never calls one), the router's registered instances for
    internal/external/context-only (chat-only outside models come through
    enumerate_backend_checks, which carries the router's chat instance), the
    newest stored health-check row per model, and this pod's live signals
    (``health_status.live_problem``). It never probes a backend, so the page
    stays cheap and cannot wake a model.

    Returns ``{name: {"key": ..., "category": ...}}``. ``category`` is set
    only for "failing". A health row whose category is a configuration
    verdict (retired, not configured, disabled, missing credentials, client
    init) is
    ignored for a backend that is configured now: it describes the settings
    at that run, not how the backend answered. A live problem on every
    instance of a model turns a state that is not already failing into
    "failing" with the reason, marked "(live, this pod)"; it never replaces
    a stored failure.
    """
    from fighthealthinsurance.ml import model_health_check as mhc
    from fighthealthinsurance.ml.ml_router import ml_router

    states: Dict[str, Dict[str, str]] = {}
    real: List[str] = []
    for name in sorted(set(names)):
        if _is_placeholder_model(name):
            states[name] = {"key": "placeholder"}
        else:
            real.append(name)
    if not real:
        return states

    try:
        static_results, checkable = mhc.enumerate_backend_checks()
        registered = ml_router.models_by_name
    except Exception:
        # The usage numbers do not depend on the router; a broken backend
        # config should cost the tags, not the page.
        logger.opt(exception=True).warning(
            "Could not read the model catalog for the usage dashboard"
        )
        for name in real:
            states[name] = {"key": "unavailable"}
        return states

    static_by_name = {r.model_name: r for r in static_results}
    probe_by_name = {r.model_name: instance for r, instance in checkable}
    config_categories = {
        mhc.CATEGORY_RETIRED,
        mhc.CATEGORY_NOT_CONFIGURED,
        mhc.CATEGORY_DISABLED,
        mhc.CATEGORY_MISSING_CREDENTIALS,
        mhc.CATEGORY_CLIENT_INIT,
    }
    # The newest row for each model, with no row cap shared across models:
    # under one cap, enough newer rows for other models pushed a model's last
    # check off the list and it read as never checked. created_at is
    # auto_now_add, so the highest id is the newest row. One query, and one
    # row back per model on the page.
    newest_ids = (
        ModelBackendHealthCheckResult.objects.filter(model_name__in=real)
        .order_by()
        .values("model_name")
        .annotate(newest=Max("id"))
        .values("newest")
    )
    latest: Dict[str, Tuple[bool, str]] = {
        name: (ok, category)
        for name, ok, category in ModelBackendHealthCheckResult.objects.filter(
            id__in=newest_ids
        ).values_list("model_name", "ok", "category")
    }

    for name in real:
        instances = registered.get(name) or []
        instance = instances[0] if instances else probe_by_name.get(name)
        if instance is None:
            static = static_by_name.get(name)
            if static is None:
                states[name] = {"key": "retired"}
            elif static.category == mhc.CATEGORY_RETIRED:
                states[name] = {"key": "on_retired_list"}
            elif static.category == mhc.CATEGORY_NOT_CONFIGURED:
                states[name] = {"key": "not_configured"}
            elif static.category == mhc.CATEGORY_DISABLED:
                states[name] = {"key": "disabled"}
            else:
                states[name] = {"key": "failing", "category": static.category}
            continue
        check = latest.get(name)
        if check is not None and check[1] in config_categories:
            check = None
        external = bool(getattr(instance, "external", True))
        # Several instances can share a name; the model still answers while
        # any one of them can.
        live = [live_problem(i) for i in (instances or [instance])]
        if check is not None and not check[0]:
            states[name] = {"key": "failing", "category": check[1]}
        elif all(live):
            states[name] = {"key": "failing", "category": f"{live[0]} (live, this pod)"}
        elif getattr(instance, "context_only", False):
            states[name] = {"key": "context_only"}
        elif check is None:
            states[name] = {
                "key": "external_unchecked" if external else "internal_unchecked"
            }
        else:
            states[name] = {"key": "external_ok" if external else "internal_ok"}
    return states


def _pick_counts(chosen_qs: QuerySet) -> Counter:
    """Chosen ProposedAppeal rows per reporting label, in one query.

    Named rows go under their normalized label. Rows with no model_name
    (NULL, blank or only whitespace, which normalize_model_label treats
    alike) are split with conditional counts inside the same GROUP BY:
    pre-tracking rows (created_at NULL) to LEGACY_UNATTRIBUTED_LABEL,
    template letters to TEMPLATE_PICK_LABEL, share-appeal text to
    SHARED_APPEAL_LABEL, and the rest, the real attribution misses, to
    UNKNOWN_MODEL_LABEL.
    """
    tracked = Q(created_at__isnull=False)
    template = Q(context_level=CONTEXT_LEVEL_TEMPLATE)
    counts: Counter = Counter()
    for name, total, legacy, templates, edited, edited_templates in (
        chosen_qs.order_by()
        .values_list("model_name")
        .annotate(
            total=Count("id"),
            legacy=Count("id", filter=Q(created_at__isnull=True)),
            templates=Count("id", filter=tracked & template),
            edited=Count("id", filter=tracked & Q(editted=True)),
            edited_templates=Count("id", filter=tracked & template & Q(editted=True)),
        )
        .values_list(
            "model_name",
            "total",
            "legacy",
            "templates",
            "edited",
            "edited_templates",
        )
    ):
        normalized = normalize_model_label(name)
        if normalized is not None:
            counts[normalized] += total
            continue
        shared = edited - edited_templates
        for label, n in (
            (LEGACY_UNATTRIBUTED_LABEL, legacy),
            (TEMPLATE_PICK_LABEL, templates),
            (SHARED_APPEAL_LABEL, shared),
            (UNKNOWN_MODEL_LABEL, total - legacy - templates - shared),
        ):
            if n:
                counts[label] += n
    return counts


def _merge_stats(
    chosen: Mapping[str, Union[int, float]],
    presented: Dict[str, int],
    quality: Optional[Dict[str, Dict[str, Any]]] = None,
    flagged: Optional[Dict[str, int]] = None,
) -> List[Dict[str, Any]]:
    """Combine per-model chosen + presented counts into a sorted list of dicts.

    ``win_rate`` is chosen/presented as a percentage, or ``None`` when the
    model has no presented count (no denominator — e.g. legacy chosen rows
    without presentation records). Templates render ``None`` as an em dash;
    it must never be displayed as 0.0%.

    ``flagged`` (optional, the chooser tables) is per-model counts of votes
    whose voter flagged the model's candidate as making things up;
    ``flag_rate`` is that over presented, None without a denominator.

    ``quality`` (optional) is per-model draft-quality aggregates from
    ``ml/letter_quality.py``: ``{"avg": 0..1, "scored": n, "ungrounded": n}``.
    Win rate is the lagging signal (it needs a user to pick a draft, weeks of
    them to mean anything); the quality average is the leading one, available
    the minute a backend ships. A model with no scored drafts gets ``None``
    for the average, rendered as a dash, never as 0.
    """
    quality = quality or {}
    flagged = flagged or {}
    rows: List[Dict[str, Any]] = []
    for model_name in set(chosen) | set(presented) | set(quality) | set(flagged):
        c = chosen.get(model_name, 0)
        p = presented.get(model_name, 0)
        win_rate = (c / p * 100.0) if p > 0 else None
        f = flagged.get(model_name, 0)
        q = quality.get(model_name) or {}
        rows.append(
            {
                "model_name": model_name,
                "chosen": c,
                "presented": p,
                "win_rate": win_rate,
                "flagged": f,
                "flag_rate": (f / p * 100.0) if p > 0 else None,
                "quality_avg": q.get("avg"),
                "quality_scored": int(q.get("scored") or 0),
                "quality_ungrounded": int(q.get("ungrounded") or 0),
                "quality_scorer": q.get("scorer"),
                "quality_other_scorer": int(q.get("other_scorer") or 0),
            }
        )
    rows.sort(
        key=lambda r: (
            -r["chosen"],
            -(r["win_rate"] if r["win_rate"] is not None else -1.0),
            r["model_name"],
        )
    )
    return rows


# The dashboard's views, in dropdown order. "rolling" is the default and the
# original page; the calendar views split the same numbers by month or quarter.
MODEL_USAGE_VIEWS: Tuple[Tuple[str, str], ...] = (
    ("rolling", "Rolling windows (last day, 7 days, 30 days, all time)"),
    ("monthly", "Monthly (calendar months)"),
    ("quarterly", "Quarterly (calendar quarters)"),
)
# How far back each calendar view reaches, newest first.
MODEL_USAGE_PERIODS_SHOWN = {"monthly": 12, "quarterly": 8}
# How many of those, newest first, get a live chat table. Chat turns are read
# row by row and bucketed in Python (see _chat_stats), and every listed period
# used to be read on each load, up to two years of turns; this keeps the read
# to about three months, near the rolling view's 30 days.
MODEL_USAGE_CHAT_PERIODS_SHOWN = {"monthly": 3, "quarterly": 1}

# (slug, label, since, until): one section of the dashboard. The bounds apply
# to the pick or vote time; either may be None (open), and ``until`` is
# exclusive, so a pick at a period's closing instant belongs to the next one.
UsageWindow = Tuple[str, str, Optional[datetime.datetime], Optional[datetime.datetime]]


def _window_q(
    since: Optional[datetime.datetime],
    until: Optional[datetime.datetime],
) -> Q:
    """``since <= created_at < until`` as a Q; a None bound is open. With
    both open the Q is empty, and so falsy."""
    bounds = Q()
    if since is not None:
        bounds &= Q(created_at__gte=since)
    if until is not None:
        bounds &= Q(created_at__lt=until)
    return bounds


def _within(
    qs: QuerySet,
    since: Optional[datetime.datetime],
    until: Optional[datetime.datetime],
) -> QuerySet:
    """``qs`` limited to ``since <= created_at < until``; a None bound is
    open."""
    return qs.filter(_window_q(since, until))


def _span(
    windows: List[Tuple[str, datetime.datetime, Optional[datetime.datetime]]],
) -> Tuple[datetime.datetime, Optional[datetime.datetime]]:
    """The bounds of one read covering every ``(slug, since, until)``
    window: the earliest since, and the latest until, or None (open) when
    any window runs to now."""
    since = min(w_since for _slug, w_since, _until in windows)
    untils = [w_until for _slug, _since, w_until in windows]
    until = None if None in untils else max(u for u in untils if u is not None)
    return since, until


def _in_window(
    at: datetime.datetime,
    since: datetime.datetime,
    until: Optional[datetime.datetime],
) -> bool:
    """``since <= at < until`` in Python, the same rule as ``_window_q``,
    for rows one read fetched for several windows."""
    return at >= since and (until is None or at < until)


def _calendar_windows(
    granularity: str,
    now: datetime.datetime,
    earliest: Optional[datetime.datetime],
    max_periods: int,
) -> List[UsageWindow]:
    """One window per calendar month (``"monthly"``) or quarter
    (``"quarterly"``), newest first: from the period holding ``now`` back to
    the one holding ``earliest``, at most ``max_periods``. With no
    ``earliest`` (nothing stored yet) only the current period is listed.

    Boundaries are midnight on the first day of the period in the current
    timezone (settings.TIME_ZONE). They are computed on local wall-clock dates
    and made aware one at a time, so a DST change inside a period cannot move
    a boundary. The current period is labelled "to date" and ends at ``now``,
    not at the boundary still ahead of it.
    """
    tz = timezone.get_current_timezone()
    step = 3 if granularity == "quarterly" else 1

    def period_start(moment: datetime.datetime) -> datetime.datetime:
        local = timezone.localtime(moment, tz)
        first_month = (local.month - 1) // step * step + 1
        return datetime.datetime(local.year, first_month, 1)

    current = period_start(now)
    floor = period_start(earliest) if earliest is not None else current
    windows: List[UsageWindow] = []
    for i in range(max(1, max_periods)):
        start = current - relativedelta(months=step * i)
        if i > 0 and start < floor:
            break
        end = start + relativedelta(months=step)
        to_date = i == 0
        if step == 3:
            quarter = (start.month - 1) // 3 + 1
            last_month = end - relativedelta(days=1)
            span = (
                f"{dateformat.format(start, 'M')}–"
                f"{dateformat.format(last_month, 'M')}"
            )
            suffix = ", to date" if to_date else ""
            label = f"{start.year} Q{quarter} ({span}{suffix})"
            slug = f"q-{start.year}-{quarter}"
        else:
            label = dateformat.format(start, "F Y") + (" (to date)" if to_date else "")
            slug = f"m-{start:%Y-%m}"
        windows.append(
            (
                slug,
                label,
                timezone.make_aware(start, tz),
                now if to_date else timezone.make_aware(end, tz),
            )
        )
    return windows


def _windows_ending_after(
    windows: List[UsageWindow], first: Optional[datetime.datetime]
) -> List[Tuple[str, datetime.datetime, Optional[datetime.datetime]]]:
    """The bounded ``windows`` that end after ``first``, the oldest stored
    record of a kind, as ``(slug, since, until)``. Records of that kind only
    exist from then on, so an earlier window's empty table would read as none
    happening. With no record stored, none."""
    return [
        (slug, since, until)
        for slug, _label, since, until in windows
        if since is not None and first is not None and (until is None or until > first)
    ]


def _partial_start(
    first: Optional[datetime.datetime],
    since: Optional[datetime.datetime],
    shown: bool,
) -> Optional[datetime.datetime]:
    """``first`` when a shown table's window began before it, so the table
    misses the records from before then; else None."""
    if shown and first is not None and since is not None and since < first:
        return first
    return None


def _jev_skip_reason(use: str = spend.OTHER) -> Optional[str]:
    """typesafe.skip_reason for a staff page, which must load when Jev is
    broken: an unreadable state reads as such instead of raising."""
    try:
        return typesafe.skip_reason(use)
    except Exception as e:
        logger.opt(exception=True).warning("TypeSafe skip state unreadable")
        return f"state unreadable ({type(e).__name__})"


def _jev_uses() -> List[Dict[str, Any]]:
    """Every use of TypeSafe's Jev: its label, health-row service, switch
    and spend use, whether it is on, and ``skip``: why this pod is skipping
    it right now (no API key, its switch off, or what typesafe.ask would
    refuse before sending, typesafe.skip_reason), or None. Settings and
    in-process state only; never calls TypeSafe and never raises."""
    uses = (
        (
            "Letter ranking",
            letter_quality,
            "TYPESAFE_LETTER_RANKING_ENABLED",
            spend.LETTERS,
        ),
        (
            "Denial triage",
            denial_triage,
            "TYPESAFE_DENIAL_TRIAGE_ENABLED",
            spend.TRIAGE,
        ),
        ("Chat reply check", chat_gate, "FHI_CHAT_JEV_GATE_ENABLED", spend.CHAT),
        ("Chat shadow scores", chat_shadow, "TYPESAFE_CHAT_SHADOW_ENABLED", spend.CHAT),
        (
            "Research judging",
            research_judging,
            "TYPESAFE_RESEARCH_JUDGING_ENABLED",
            spend.RESEARCH,
        ),
        (
            "Follow-up questions",
            # The round runs without Jev; this row is about its Jev half.
            types.SimpleNamespace(
                enabled=followup_questions.jev_enabled,
                SERVICE=followup_questions.SERVICE,
            ),
            "TYPESAFE_FOLLOWUP_QUESTIONS_ENABLED",
            spend.TRIAGE,
        ),
    )
    rows: List[Dict[str, Any]] = []
    for label, feature, flag, use in uses:
        # Every feature's enabled() is the key and its switch.
        on = feature.enabled()
        skip: Optional[str]
        if not typesafe.configured():
            skip = typesafe.NO_KEY
        elif not on:
            skip = f"{flag} is off"
        else:
            skip = _jev_skip_reason(use)
        rows.append(
            {
                "label": label,
                "service": feature.SERVICE,
                "flag": flag,
                "on": on,
                "skip": skip,
            }
        )
    return rows


class ModelUsageDashboardView(generic.TemplateView):
    """Staff dashboard showing which ML models users pick most often.

    A dropdown (``?view=``) picks how the numbers are split: ``rolling`` (the
    default) shows the four rolling windows below; ``monthly`` and
    ``quarterly`` show one section per calendar month or quarter, newest
    first, back to the period of the first stored draft or vote (see
    ``_calendar_windows`` and ``MODEL_USAGE_PERIODS_SHOWN``). Every section is
    computed by the same helpers, so a calendar period and a rolling window
    count a pick or vote the same way.

    Aggregates three signal sources across each section's window:
      * ProposedAppeal.chosen=True  - implicit pick from real denial flow
      * ChooserVote (kind=appeal_letter) - synthetic chooser appeal vote
      * ChooserVote (kind=chat_response) - synthetic chooser chat vote

    Time-window semantics (all timezone-aware; rolling windows are anchored
    on timezone.now(), and calendar periods run from local midnight on the
    first day of the month or quarter, the current one ending at now). Every
    section filters the pick or vote time with the half-open bound
    ``since <= t < until`` (see _window_q), so the bullets after the first
    apply to calendar periods unchanged:
      * In the rolling view, windows are rolling: "Last 1 Day" = the
        preceding 24 hours, "Last 7 Days" / "Last 30 Days" = the preceding
        7/30 days. "All Time" has no lower bound and additionally includes
        rows that predate timestamp tracking (ProposedAppeal.created_at
        NULL, pre-migration-0182), which no bounded window can include.
      * The event timestamp is the *selection* event: the chosen
        ProposedAppeal row's created_at (the pick), or ChooserVote.created_at
        (the vote). Presented counts use the same event set: for votes, the
        candidates listed on the in-window votes; for ProposedAppeal, the
        drafts generated for denials picked in the window (a draft generated
        on day 0 and picked on day 1 still counts as presented in a 1-day
        window anchored on the pick).
      * Presented counts each draft shown, once per pick it was shown on (a
        model producing several drafts on one denial is counted once per
        draft, the fan-out-neutral unit the chooser tables also use): the
        drafts the browser reported on screen at the pick, or, for a pick
        recorded without that report, every deliverable draft stored before
        it. Both paths count per pick, so a re-pick cannot push a win rate
        past 100%.

    Beside those, each bounded window shows per-model appeal-generation call
    outcomes from ModelCallAttempt and the live chat model race from
    ChatTurn (see _chat_stats); in the calendar views, only the periods that
    end after the first stored record of each, and for live chat only the
    newest of those (MODEL_USAGE_CHAT_PERIODS_SHOWN). Every model row carries
    the model's state today (see _model_states). None of it calls a model.

    All stored model names pass through normalize_model_label so historical
    object-repr values aggregate per class (without memory addresses) even
    before the backfill_model_usage_attribution command has run.
    """

    template_name = "model_usage_dashboard.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        now = timezone.now()
        view = self.request.GET.get("view") or "rolling"
        if view not in dict(MODEL_USAGE_VIEWS):
            view = "rolling"
        windows: List[UsageWindow]
        # The oldest stored call and chat turn records; the calendar views
        # only.
        first_call: Optional[datetime.datetime] = None
        first_turn: Optional[datetime.datetime] = None
        # The calendar views only: where the live chat tables start, and the
        # periods with turns stored that are past them.
        chat_since: Optional[datetime.datetime] = None
        chat_cut: Set[str] = set()
        if view == "rolling":
            windows = [
                ("global", "All Time", None, None),
                ("1d", "Last 1 Day", now - datetime.timedelta(days=1), None),
                ("7d", "Last 7 Days", now - datetime.timedelta(days=7), None),
                ("30d", "Last 30 Days", now - datetime.timedelta(days=30), None),
            ]
            # No All Time call table: call records only exist since call
            # logging began and are deleted with their denial, so an all-time
            # total would look complete while missing most of the history.
            # Leaving it out also keeps the page's largest scan bounded. The
            # live chat tables are bounded the same way: turn records start
            # when turn recording began and go with their chat.
            call_windows = [
                (slug, since, until)
                for slug, _label, since, until in windows
                if since is not None
            ]
            chat_windows = call_windows
        else:
            windows = _calendar_windows(
                view, now, self._earliest_usage(), MODEL_USAGE_PERIODS_SHOWN[view]
            )
            # Every period is bounded, but for the reason All Time has no call
            # or chat table, a period that ended before the first stored
            # record gets none either: an empty table there would read as no
            # calls.
            first_call = self._first_call_record()
            first_turn = self._first_chat_turn()
            call_windows = _windows_ending_after(windows, first_call)
            # Only the newest periods get a live chat table; see
            # MODEL_USAGE_CHAT_PERIODS_SHOWN.
            newest = max(1, MODEL_USAGE_CHAT_PERIODS_SHOWN[view])
            chat_windows = _windows_ending_after(windows[:newest], first_turn)
            chat_since = windows[:newest][-1][2]
            chat_cut = {
                slug
                for slug, _since, _until in _windows_ending_after(
                    windows[newest:], first_turn
                )
            }
        call_attempts = self._call_attempt_stats(call_windows)
        live_chat = self._chat_stats(chat_windows)
        participation = self._chooser_participation(windows)
        windows_ctx: List[Dict[str, Any]] = []
        for slug, label, since, until in windows:
            # What the window's picks reported on screen feeds both the
            # model and the context-level tables: computed once per window.
            shown_on_picks = self._shown_on_picks(self._chosen_in_window(since, until))
            proposed = self._proposed_appeal_stats(
                since, until, shown_on_picks=shown_on_picks
            )
            # One walk of the window's votes per kind feeds both its model
            # table and its combiner table.
            appeal_counts = self._chooser_vote_counts("appeal_letter", since, until)
            chat_counts = self._chooser_vote_counts("chat_response", since, until)
            chooser_appeal = self._chooser_stats(
                "appeal_letter", since, until, counts=appeal_counts
            )
            chooser_chat = self._chooser_stats(
                "chat_response", since, until, counts=chat_counts
            )
            windows_ctx.append(
                {
                    "slug": slug,
                    "label": label,
                    "proposed_appeal": proposed,
                    "context_level": self._context_level_stats(
                        since, until, shown_on_picks=shown_on_picks
                    ),
                    "prompt_versions": self._prompt_version_stats(
                        since, until, shown_on_picks=shown_on_picks
                    ),
                    "chooser_appeal": chooser_appeal,
                    "chooser_chat": chooser_chat,
                    "combiner_appeal": self._chooser_combiner_stats(
                        "appeal_letter", appeal_counts
                    ),
                    "combiner_chat": self._chooser_combiner_stats(
                        "chat_response", chat_counts
                    ),
                    "call_attempts": call_attempts.get(slug),
                    # Set on the calendar period the first stored call record
                    # falls in: its call table misses the calls before then.
                    "calls_start": _partial_start(
                        first_call, since, slug in call_attempts
                    ),
                    "live_chat": live_chat.get(slug),
                    # The same for the first stored chat turn.
                    "chat_start": _partial_start(first_turn, since, slug in live_chat),
                    "chat_cut": slug in chat_cut,
                    "totals": {
                        # Every chosen row in the window, re-picks included.
                        "picks": sum(r["chosen"] for r in proposed),
                        # Rounded: a tie splits its vote into shares, and
                        # the shares of every vote add back up to one.
                        "chooser_votes": round(
                            sum(r["chosen"] for r in chooser_appeal + chooser_chat)
                        ),
                        "chooser_skips": participation[slug]["skips"],
                        "chooser_sessions": participation[slug]["sessions"],
                    },
                    "chart_data_json": json.dumps(
                        self._chart_data(proposed, chooser_appeal, chooser_chat)
                    ),
                }
            )
        model_tables = [
            rows
            for w in windows_ctx
            for rows in (
                w["proposed_appeal"],
                w["chooser_appeal"],
                w["chooser_chat"],
                w["combiner_appeal"],
                w["combiner_chat"],
                (w["call_attempts"] or {}).get("rows", []),
                (w["live_chat"] or {}).get("rows", []),
                (w["live_chat"] or {}).get("shadow_rows", []),
            )
        ]
        states = _model_states(r["model_name"] for rows in model_tables for r in rows)
        for rows in model_tables:
            for r in rows:
                r["state"] = states[r["model_name"]]
        outcome_cases = appeal_outcomes.cases()
        for w, (_slug, _label, since, until) in zip(windows_ctx, windows):
            wins = appeal_outcomes.wins_by_model(outcome_cases, since, until)
            for r in w["proposed_appeal"]:
                r["reported_wins"], r["reported_decided"] = wins.get(
                    r["model_name"], (0, 0)
                )
        ctx["title"] = "ML Model Usage Dashboard"
        ctx["windows"] = windows_ctx
        ctx["view"] = view
        ctx["views"] = MODEL_USAGE_VIEWS
        ctx["time_zone"] = timezone.get_current_timezone_name()
        ctx["first_call"] = first_call
        ctx["first_turn"] = first_turn
        ctx["chat_since"] = chat_since
        ctx["chat_capped"] = bool(chat_cut)
        ctx["chat_shadow"] = self._chat_shadow_state()
        ctx["jev"] = self._jev_panel()
        ctx["chat_policy"] = self._chat_policy_panel()
        ctx["reply_check"] = self._reply_check_state()
        ctx["letter_prompts"] = self._letter_prompts_panel()
        ctx["llm_usage"] = self._llm_usage_panel()
        ctx["letter_prompt_saved"] = self.request.GET.get("prompt_saved") == "1"
        return ctx

    @staticmethod
    def _split_started(rows: List[Any]) -> Optional[datetime.datetime]:
        """When the newest unbroken run of random-draw rows (any mode in
        RANDOM_MODES) began, or None when the newest row draws no version
        at random. ``rows`` is newest first."""
        from fighthealthinsurance.ml.appeal_prompt_versions import RANDOM_MODES

        started = None
        for row in rows:
            if row.mode not in RANDOM_MODES:
                break
            started = row.created_at
        return started

    @classmethod
    def _letter_prompts_panel(cls) -> Dict[str, Any]:
        """The appeal prompt switch, its history, and the head-to-head of
        the current random-draw run (ml/appeal_prompt_stats.py)."""
        from fighthealthinsurance.ml.appeal_prompt_stats import (
            MIN_MIXED_PICKS,
            head_to_head,
        )
        from fighthealthinsurance.ml.appeal_prompt_versions import (
            MODE_CHOICES,
            MODE_ORIGINAL,
            MODE_VERSIONS,
            OUTPUT_CONTRACT,
            TIGHT_SYSTEM_PROMPT,
            current_letter_prompt_mode,
        )
        from fighthealthinsurance.models import LetterPromptMode

        history = list(LetterPromptMode.objects.order_by("-created_at", "-id")[:200])
        saved_mode = history[0].mode if history else MODE_ORIGINAL
        split_started = cls._split_started(history)
        pairs = None
        if split_started:
            # The pairs the current mode draws, waiting for picks or not, and
            # any other pair the run has picks for (from an earlier mode in
            # the same run).
            drawn = MODE_VERSIONS.get(saved_mode, ())
            pairs = [
                h2h
                for h2h in head_to_head(split_started)
                if h2h.picks or (h2h.first in drawn and h2h.second in drawn)
            ]
        return {
            "mode_choices": MODE_CHOICES,
            "saved_mode": saved_mode,
            "this_pod_mode": current_letter_prompt_mode(),
            "history": history[:10],
            "split_started": split_started,
            "head_to_head": pairs,
            "min_mixed_picks": MIN_MIXED_PICKS,
            "output_contract": OUTPUT_CONTRACT,
            "tight_system_prompt": TIGHT_SYSTEM_PROMPT,
        }

    def post(self, request, *args, **kwargs):
        """Change the appeal prompt setting: a new LetterPromptMode row."""
        from fighthealthinsurance.ml.appeal_prompt_versions import (
            MODE_CHOICES,
            reset_letter_prompt_mode_cache,
        )
        from fighthealthinsurance.models import LetterPromptMode

        mode = (request.POST.get("mode") or "").strip()
        if mode not in {m for m, _label in MODE_CHOICES}:
            return HttpResponse(
                "Choose one of the modes the dashboard lists.",
                status=400,
            )
        note = (request.POST.get("note") or "").strip()[:500]
        LetterPromptMode.objects.create(
            mode=mode,
            changed_by=request.user if request.user.is_authenticated else None,
            changed_by_username=getattr(request.user, "username", "") or "",
            note=note,
        )
        # This pod sees the change at once; the others within the cache time.
        reset_letter_prompt_mode_cache()
        logger.info(f"Staff {request.user} set the letter prompt mode to {mode}")
        # Back to the view (rolling or a calendar one) the form was on.
        query = "prompt_saved=1"
        view = (request.POST.get("view") or "").strip()
        if view in dict(MODEL_USAGE_VIEWS) and view != "rolling":
            query += f"&view={view}"
        return redirect(f"{request.path}?{query}#letter-prompts")

    @staticmethod
    def _service_health(
        service: str, hint: Callable[[str], str] = AdminStatusView._scoring_failure_hint
    ) -> Dict[str, Any]:
        """The last outcome a TypeSafe feature recorded on its
        ExternalServiceHealth row (a status or class name, never text), with
        ``hint`` saying what the failure most likely means. Never raises: an
        unreadable row gives empty fields and ``error``, the exception's
        class name."""
        from fighthealthinsurance.models import ExternalServiceHealth

        out: Dict[str, Any] = {
            "last_success_at": None,
            "last_failure_at": None,
            "last_failure": "",
            "last_failure_hint": "",
            "error": None,
        }
        try:
            health = ExternalServiceHealth.objects.filter(service=service).first()
        except Exception as e:
            logger.warning(f"{service} health read failed: {type(e).__name__}")
            out["error"] = type(e).__name__
            return out
        if health is not None:
            out["last_success_at"] = health.last_success_at
            out["last_failure_at"] = health.last_failure_at
            out["last_failure"] = health.last_failure
            out["last_failure_hint"] = hint(health.last_failure)
        return out

    @classmethod
    def _reply_check_state(cls) -> Dict[str, Any]:
        """Whether the live Jev check on chat replies is on now, its
        thresholds, and the last outcome it recorded on its
        ExternalServiceHealth row (a status or class name, never text)."""
        from django.conf import settings

        return {
            "on": chat_gate.enabled(),
            "max_wait_seconds": chat_gate.max_wait_seconds(),
            "timeout_seconds": chat_gate.timeout_seconds(),
            "min_answers": chat_gate.min_answers(),
            "max_problem": chat_gate.max_problem(),
            "clear_answers": chat_gate.clear_answers(),
            "clear_problem": chat_gate.clear_problem(),
            "crucial_min": chat_gate.crucial_threshold(),
            "side_by_side_model": str(
                getattr(settings, "FHI_CHAT_SIDE_BY_SIDE_MODEL", "") or ""
            ),
            "demote_failed": chat_gate.demote_failed(),
            # Our own checks, which come before Jev is asked.
            "min_response_length": MIN_RESPONSE_LENGTH,
            **cls._service_health(chat_gate.SERVICE, cls._gate_failure_hint),
        }

    @staticmethod
    def _gate_failure_hint(summary: str) -> str:
        # The check has its own, much shorter, timeout.
        if summary == "timeout":
            return "no answer within FHI_CHAT_JEV_GATE_TIMEOUT_SECONDS"
        return AdminStatusView._scoring_failure_hint(summary)

    @classmethod
    def _chat_shadow_state(cls) -> Dict[str, Any]:
        """Whether chat shadow scoring is on now, and the last outcome the
        scorer recorded on its ExternalServiceHealth row (a status or class
        name, never text)."""
        return {"on": chat_shadow.enabled(), **cls._service_health(chat_shadow.SERVICE)}

    # How recent an answer or a failure must be to set a Jev use's level.
    JEV_WINDOW = datetime.timedelta(hours=24)

    @classmethod
    def _jev_panel(cls, deadlines: bool = True) -> Dict[str, Any]:
        """Is Jev working: every use of TypeSafe's Jev on one panel, each
        with its switch, why it is skipped now if it is (_jev_uses), the
        last success and failure its health row recorded, and a level from
        those; then the newest deploy-time probe
        (ml/model_health_check.check_typesafe) and the staff tally of triage
        deadlines, which decides when readers may be told them
        (TYPESAFE_DEADLINE_SHOW_ENABLED), unless ``deadlines`` is False: the
        tally is an aggregate over every triaged denial, so a page that does
        not show it (the status page) leaves it out. TypeSafe's spend and
        any pause are in the chat routing policy panel's spend rows.

        Reads rows, settings and this pod's state only; never calls
        TypeSafe. Each part fails on its own: an unreadable part reads as an
        error, not a blank page.
        """
        since = timezone.now() - cls.JEV_WINDOW
        rows: List[Dict[str, Any]] = []
        for use in _jev_uses():
            row: Dict[str, Any] = {**use, **cls._service_health(use["service"])}
            success_at = row["last_success_at"]
            failure_at = row["last_failure_at"]
            if not row["on"]:
                row["level"] = "off"
            elif row["skip"]:
                row["level"] = "skipped"
            elif (
                failure_at
                and failure_at >= since
                and (success_at is None or failure_at > success_at)
            ):
                row["level"] = "failing"
            elif success_at is not None and success_at >= since:
                row["level"] = "ok"
            else:
                row["level"] = "idle"
            rows.append(row)

        panel: Dict[str, Any] = {
            "rows": rows,
            "window_hours": int(cls.JEV_WINDOW.total_seconds() // 3600),
            "key_present": typesafe.configured(),
            "model": typesafe.model_name(),
            "probe": None,
            "probe_error": None,
            "deadlines": None,
            "deadlines_error": None,
        }
        try:
            panel["probe"] = (
                ModelBackendHealthCheckResult.objects.filter(provider="typesafe")
                .order_by("-created_at")
                .first()
            )
        except Exception as e:
            logger.opt(exception=True).warning("Jev panel: probe unreadable")
            panel["probe_error"] = type(e).__name__
        if not deadlines:
            return panel
        try:
            panel["deadlines"] = {
                "show_on": denial_triage.deadline_show_enabled(),
                **Denial.objects.filter(
                    triage_source__startswith="typesafe/",
                    triage_source__endswith=denial_triage._RUBRIC_SUFFIX,
                    appeal_deadline_label__isnull=False,
                    appeal_deadline_confidence__gte=denial_triage.DEADLINE_CONFIDENCE_TO_SHOW,
                ).aggregate(
                    correct=Count(
                        "pk",
                        filter=Q(appeal_deadline_check=denial_triage.DEADLINE_CORRECT),
                    ),
                    wrong=Count(
                        "pk",
                        filter=Q(appeal_deadline_check=denial_triage.DEADLINE_WRONG),
                    ),
                    unlabelled=Count(
                        "pk", filter=Q(appeal_deadline_check__isnull=True)
                    ),
                ),
            }
        except Exception as e:
            logger.opt(exception=True).warning("Jev panel: deadline tally unreadable")
            panel["deadlines_error"] = type(e).__name__
        return panel

    @staticmethod
    def _llm_usage_panel() -> Dict[str, Any]:
        """The LLM usage tables (ml/llm_usage_report.py): the last 30 days
        by surface and task, model, network class and ASN, and the weekly
        network concentration. Never raises."""
        try:
            from fighthealthinsurance.ml import llm_usage_report

            return {"error": None, **llm_usage_report.dashboard_tables()}
        except Exception as e:
            logger.opt(exception=True).error("Error reading LLM usage tables")
            return {"error": type(e).__name__}

    @staticmethod
    def _chat_policy_panel() -> Dict[str, Any]:
        """The newest chat routing policy row (ChatRoutingPolicy), and
        whether chat follows it now.

        ``state`` is "none" (no row yet), "invalid" (the newest row does not
        parse), "stale" (older than FHI_CHAT_POLICY_MAX_AGE_MINUTES),
        "shadow" (fresh, but FHI_CHAT_POLICY_APPLY is off) or "applied".
        Chat routes by the default policy in every state but "applied".
        Reads one row of names and numbers; never calls a model.
        """
        from django.conf import settings

        from fighthealthinsurance.ml import chat_policy

        panel: Dict[str, Any] = {
            "state": "none",
            "apply": bool(settings.FHI_CHAT_POLICY_APPLY),
            "max_age_minutes": settings.FHI_CHAT_POLICY_MAX_AGE_MINUTES,
            "row": None,
            "policy": None,
            "usable_percent": None,
            "order_rows": [],
            "spend_rows": [],
            "paused_rows": [],
        }
        panel["spend_rows"] = ModelUsageDashboardView._spend_rows()
        panel["paused_rows"] = ModelUsageDashboardView._paused_rows()
        row = chat_policy.newest_policy_row()
        if row is None:
            return panel
        panel["row"] = row
        panel["age_minutes"] = max(
            0, int((timezone.now() - row.created_at).total_seconds() // 60)
        )
        policy = chat_policy.policy_from_row(row)
        if policy is None:
            panel["state"] = "invalid"
            return panel
        panel["policy"] = policy
        panel["usable_percent"] = (
            policy.internal_usable_rate * 100.0
            if policy.internal_usable_rate is not None
            else None
        )
        if not chat_policy.policy_is_fresh(policy):
            panel["state"] = "stale"
        elif not panel["apply"]:
            panel["state"] = "shadow"
        else:
            panel["state"] = "applied"
        panel["order_rows"] = [
            {
                "place": place,
                "model": name,
                "score_percent": (
                    policy.order_scores[name][0] * 100.0
                    if name in policy.order_scores
                    else None
                ),
                "turns": (
                    policy.order_scores[name][1]
                    if name in policy.order_scores
                    else None
                ),
            }
            for place, name in enumerate(policy.outside_order, start=1)
        ]
        return panel

    @staticmethod
    def _spend_rows() -> List[Dict[str, Any]]:
        """This month's spend per provider and use (ml/spend.py), from this
        process's copy of the counters. Names and amounts only."""
        from fighthealthinsurance.ml import spend

        try:
            summary = spend.month_summary()
        except Exception as e:
            logger.warning(f"Spend summary unavailable: {type(e).__name__}")
            return []
        return [
            {
                "counter": name,
                "amount": amount,
                "calls": spend.is_count(name),
            }
            for name, amount in summary.items()
        ]

    @staticmethod
    def _paused_rows() -> List[Dict[str, str]]:
        """Today's provider pauses (ml/spend.py), one row each. A pause
        follows a refusal for credit or quota and holds on every pod until
        the next UTC day; month_summary leaves it out, so without these rows
        the page showed a paused provider's spend and nothing else."""
        from fighthealthinsurance.ml import spend

        rows: List[Dict[str, str]] = []
        for name in spend.active_pauses():
            provider, _sep, use = name.partition(":")
            rows.append(
                {"provider": provider, "use": "every use" if use == "*" else use}
            )
        return rows

    @staticmethod
    def _earliest_usage() -> Optional[datetime.datetime]:
        """When the first stored draft, pick or vote happened. The calendar
        views start at its period instead of listing empty periods before
        the data begins. Every draft and pick is a ProposedAppeal row, so two
        MIN lookups cover all three."""
        stamps = [
            ProposedAppeal.objects.aggregate(first=Min("created_at"))["first"],
            ChooserVote.objects.aggregate(first=Min("created_at"))["first"],
        ]
        present = [s for s in stamps if s is not None]
        return min(present) if present else None

    @staticmethod
    def _first_call_record() -> Optional[datetime.datetime]:
        """When the oldest stored live call record was made, or None when
        none is stored. The calendar views give no call table to a period
        that ended before it, and flag the period it falls in as partial."""
        first: Optional[datetime.datetime] = ModelCallAttempt.objects.filter(
            run_kind="live"
        ).aggregate(first=Min("created_at"))["first"]
        return first

    @staticmethod
    def _first_chat_turn() -> Optional[datetime.datetime]:
        """When the oldest stored chat turn record was made, or None when
        none is stored. The calendar views give no live chat table to a
        period that ended before it, and flag the period it falls in as
        partial."""
        first: Optional[datetime.datetime] = ChatTurn.objects.aggregate(
            first=Min("created_at")
        )["first"]
        return first

    @staticmethod
    def _chart_data(
        proposed: List[Dict[str, Any]],
        chooser_appeal: List[Dict[str, Any]],
        chooser_chat: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """Build a CanvasJS-friendly column data structure.

        Each series plots the number its table leads with: cases picked for
        ProposedAppeal (a re-submitted case counts once) and votes won for
        the chooser tables.
        """
        labels: List[str] = []
        seen = set()
        for source in (proposed, chooser_appeal, chooser_chat):
            for row in source:
                if row["model_name"] not in seen:
                    seen.add(row["model_name"])
                    labels.append(row["model_name"])

        def series_for(rows: List[Dict[str, Any]], key: str) -> List[Dict[str, Any]]:
            by_name = {r["model_name"]: r[key] for r in rows}
            return [{"label": lbl, "y": by_name.get(lbl, 0)} for lbl in labels]

        return {
            "labels": labels,
            "series": [
                {
                    "name": "ProposedAppeal (denial flow)",
                    "color": "#1f77b4",
                    "dataPoints": series_for(proposed, "chosen"),
                },
                {
                    "name": "Chooser - Appeal",
                    "color": "#ff7f0e",
                    "dataPoints": series_for(chooser_appeal, "chosen"),
                },
                {
                    "name": "Chooser - Chat",
                    "color": "#2ca02c",
                    "dataPoints": series_for(chooser_chat, "chosen"),
                },
            ],
        }

    @staticmethod
    def _chosen_in_window(
        since: Optional[datetime.datetime],
        until: Optional[datetime.datetime] = None,
    ) -> QuerySet:
        """The picks the window covers: chosen rows, anchored on the pick."""
        return _within(ProposedAppeal.objects.filter(chosen=True), since, until)

    @staticmethod
    def _proposed_appeal_stats(
        since: Optional[datetime.datetime],
        until: Optional[datetime.datetime] = None,
        shown_on_picks: Optional[
            Tuple[Counter, Dict[int, Tuple[Optional[str], Optional[str]]]]
        ] = None,
    ) -> List[Dict[str, Any]]:
        """Per-model picks from the real denial flow, with chosen, presented
        and win_rate as #1069 defines them. Chosen NULL-model picks are split
        into buckets by _pick_counts."""
        # Keep chosen rows with model_name=NULL: mark_proposal_chosen falls
        # back to None when a pick can't be matched to a draft, and those are
        # still real picks. NULL rows predating model tracking (created_at
        # NULL, pre-migration-0182) bucket as LEGACY_UNATTRIBUTED_LABEL —
        # matching what the backfill stamps — while later rows fall under
        # UNKNOWN_MODEL_LABEL, so legacy gaps stay distinct from current
        # attribution misses.
        chosen_qs = ModelUsageDashboardView._chosen_in_window(since, until)

        # Tie the presented universe to denials picked within the window,
        # NOT to draft created_at: a draft generated on day 0 and picked on
        # day 1 should still count as presented in a 1-day window anchored on
        # the pick. Pass the subquery straight into __in so Django emits SQL
        # rather than materializing a large id list. Drafts without a
        # model_name (pre-tracking) are excluded — attributing them to any
        # bucket would fabricate a win-rate denominator — so legacy chosen
        # rows report presented=0 and an em-dash win rate.
        chosen_denial_ids = chosen_qs.values_list("for_denial_id", flat=True).distinct()
        # Exclude held-back speculative rows: they were never shown (they carry a
        # real internal model_name, so counting them would silently pad that
        # model's presented denominator and deflate its win rate). Matches the
        # speculative=False guard in _context_level_stats and the serving path.
        presented_qs = ModelUsageDashboardView._presented_before_pick(
            ProposedAppeal.objects.filter(
                chosen=False,
                model_name__isnull=False,
                speculative=False,
                for_denial_id__in=chosen_denial_ids,
            ),
            chosen_qs,
        )

        chosen = _pick_counts(chosen_qs)
        presented: Counter = Counter()
        # Presented counts each draft shown, once per draft. On one denial
        # every draft competes with every other, so the per-draft pick rate is
        # the fan-out-neutral comparison (a model contributing two of three
        # cards is picked two thirds of the time per denial but one third per
        # draft, the same as a single-card model; counting per denial would
        # reward fan-out instead), and it is the unit the chooser tables use.
        # What was shown comes from the pick itself when the browser reported
        # it (presented_ids): the appeals page folds drafts past its visible
        # limit behind a button, so the drafts generated for a denial are not
        # the drafts the user saw, and counting the folded ones charged
        # whatever landed fourth with a loss. A pick recorded without that
        # report counts every deliverable draft stored before it, once per
        # such pick (_presented_before_pick's ``times``).
        shown, identity = shown_on_picks or ModelUsageDashboardView._shown_on_picks(
            chosen_qs
        )
        for draft_id, times in shown.items():
            model_name, _level = identity.get(draft_id, (None, None))
            presented_label = normalize_model_label(model_name)
            if presented_label is not None:
                presented[presented_label] += times
        for name, count in presented_qs.values_list("model_name").annotate(
            c=Sum("times")
        ):
            presented_label = normalize_model_label(name)
            if presented_label is not None and count:
                presented[presented_label] += count
        return _merge_stats(
            dict(chosen),
            dict(presented),
            ModelUsageDashboardView._draft_quality_stats(since, until),
        )

    @staticmethod
    def _shown_on_picks(
        chosen_qs: QuerySet,
    ) -> Tuple[Counter, Dict[int, Tuple[Optional[str], Optional[str]]]]:
        """What the in-window picks reported was on screen: a Counter of draft
        id -> number of picks it was shown on, and each such draft's
        (model_name, context_level)."""
        shown: Counter = Counter()
        for ids in (
            chosen_qs.exclude(presented_ids__isnull=True)
            .values_list("presented_ids", flat=True)
            .iterator()
        ):
            if not ids:
                continue
            # A draft was on screen once per pick; a duplicated id in a
            # report must not inflate the denominator.
            shown.update({int(i) for i in ids if isinstance(i, int)})
        identity: Dict[int, Tuple[Optional[str], Optional[str]]] = {}
        ids_shown = sorted(shown)
        # The ids are query parameters, and sqlite caps those per statement
        # (Postgres far higher), so a long All Time list goes in chunks.
        for start in range(0, len(ids_shown), 500):
            for draft_id, model_name, level in ProposedAppeal.objects.filter(
                id__in=ids_shown[start : start + 500]
            ).values_list("id", "model_name", "context_level"):
                identity[draft_id] = (model_name, level)
        return shown, identity

    @staticmethod
    def _presented_before_pick(presented_qs: QuerySet, chosen_qs: QuerySet) -> QuerySet:
        """Narrow ``presented_qs`` to drafts on offer at an in-window pick that
        carried no on-screen report, annotated with ``times``: how many such
        picks on the draft's denial were made after it. Each is one
        presentation, the per-pick unit the reported path uses, so a re-pick
        counts its drafts again instead of pushing a win rate past 100%;
        picks that carry a report are counted from it instead.

        Every visit to the appeals page reruns generation, and a pick can
        land mid-stream, so a denial keeps accumulating drafts after the user
        chose. Counting those as candidates that lost deflated every model's
        win rate in proportion to how often the page was reopened, and
        charged models added later with phantom losses. Row ids are
        monotonic and the chosen copy is always written after the drafts it
        was picked from, so "id below the pick's id" means "on the screen at
        pick time" without leaning on created_at (NULL on legacy rows).
        """
        later_unreported_picks = (
            chosen_qs.filter(
                presented_ids__isnull=True,
                for_denial_id=OuterRef("for_denial_id"),
                id__gt=OuterRef("id"),
            )
            .order_by()
            .values("for_denial_id")
            .annotate(n=Count("id"))
            .values("n")
        )
        # No WHERE on ``times``: a draft with none sums to zero anyway, and
        # filtering on the annotation evaluated the correlated subquery a
        # second time per row. Callers skip zero totals.
        bounded: QuerySet = presented_qs.annotate(
            times=Coalesce(
                Subquery(later_unreported_picks, output_field=IntegerField()),
                Value(0),
            )
        )
        return bounded

    @staticmethod
    def _draft_quality_stats(
        since: Optional[datetime.datetime],
        until: Optional[datetime.datetime] = None,
    ) -> Dict[str, Dict[str, Any]]:
        """Per-model draft quality (ml/letter_quality.py) over the window.

        Every scored, non-speculative draft counts, chosen or not: this is
        about what each backend PRODUCES, not what users picked, so it is
        anchored on the draft's own created_at rather than on a later pick.
        Labels are normalized the same way as chosen/presented so the three
        line up in one row.

        One EXACT scorer per table: the provenance string of the most
        recently SCORED row (by quality_scored_at, not the draft's age: old
        drafts are rescored) in the window. Rows scored by any other scorer
        (an older rubric, or the same rubric answered by a repointed
        model) are counted in ``other_scorer`` and never averaged in, so a
        change on TypeSafe's side cannot masquerade as backend drift.
        """
        scored_qs = ProposedAppeal.objects.filter(
            quality_score__isnull=False,
            speculative=False,
            model_name__isnull=False,
        )
        scored_qs = _within(scored_qs, since, until)
        latest = None
        for candidate in (
            scored_qs.filter(
                quality_scorer__startswith="typesafe/",
                quality_scorer__endswith=letter_quality._RUBRIC_SUFFIX,
            )
            .values("quality_scorer")
            .annotate(newest=Max("quality_scored_at"))
            .order_by("-newest")
            .values_list("quality_scorer", flat=True)[:20]
        ):
            if letter_quality.same_rubric(candidate):
                latest = candidate
                break
        out: Dict[str, Dict[str, Any]] = {}
        for name, avg, scored, ungrounded in (
            (scored_qs.filter(quality_scorer=latest) if latest else scored_qs.none())
            .values_list("model_name")
            .annotate(
                avg=Avg("quality_score"),
                scored=Count("id"),
                ungrounded=Count(
                    "id",
                    filter=Q(grounding_score__lt=letter_quality.GROUNDING_DEMOTE_BELOW),
                ),
            )
            .values_list("model_name", "avg", "scored", "ungrounded")
        ):
            label = normalize_model_label(name)
            if label is None:
                continue
            bucket = out.setdefault(
                label, {"sum": 0.0, "scored": 0, "ungrounded": 0, "other_scorer": 0}
            )
            bucket["sum"] += float(avg or 0.0) * int(scored)
            bucket["scored"] += int(scored)
            bucket["ungrounded"] += int(ungrounded)
        for name, count in (
            scored_qs.exclude(quality_scorer=latest)
            .values_list("model_name")
            .annotate(c=Count("id"))
            .values_list("model_name", "c")
        ):
            label = normalize_model_label(name)
            if label is None:
                continue
            bucket = out.setdefault(
                label, {"sum": 0.0, "scored": 0, "ungrounded": 0, "other_scorer": 0}
            )
            bucket["other_scorer"] += int(count)
        for bucket in out.values():
            bucket["avg"] = (
                bucket["sum"] / bucket["scored"] if bucket["scored"] else None
            )
            bucket["scorer"] = latest
            del bucket["sum"]
        return out

    @staticmethod
    def _prompt_version_stats(
        since: Optional[datetime.datetime],
        until: Optional[datetime.datetime] = None,
        shown_on_picks: Optional[
            Tuple[Counter, Dict[int, Tuple[Optional[str], Optional[str]]]]
        ] = None,
    ) -> Dict[str, List[Dict[str, Any]]]:
        """Chosen/presented/win rate by appeal prompt version, overall and per
        model, counted exactly as the model and context-level tables count
        (per draft shown at a pick). Drafts without a version (templates,
        synthesized letters, rows from before versioning) are left out of
        both sides, and a pick of one is not counted for either version."""
        from fighthealthinsurance.ml.appeal_prompt_versions import (
            PROMPT_VERSION_CHOICES,
        )

        chosen_qs = ModelUsageDashboardView._chosen_in_window(since, until)
        chosen_denial_ids = chosen_qs.values_list("for_denial_id", flat=True).distinct()
        presented_qs = ModelUsageDashboardView._presented_before_pick(
            ProposedAppeal.objects.filter(
                chosen=False,
                speculative=False,
                prompt_version__isnull=False,
                for_denial_id__in=chosen_denial_ids,
            ).exclude(prompt_version=""),
            chosen_qs,
        )
        by_version: Counter = Counter()
        by_model: Counter = Counter()
        for version, model_name, count in (
            chosen_qs.filter(prompt_version__isnull=False)
            .exclude(prompt_version="")
            .values_list("prompt_version", "model_name")
            .annotate(c=Count("id"))
        ):
            by_version[version] += count
            by_model[f"{normalize_model_label(model_name)} · {version}"] += count
        shown_version: Counter = Counter()
        shown_model: Counter = Counter()
        shown, _identity = shown_on_picks or ModelUsageDashboardView._shown_on_picks(
            chosen_qs
        )
        ids_shown = sorted(shown)
        for start in range(0, len(ids_shown), 500):
            for draft_id, version, model_name in (
                ProposedAppeal.objects.filter(id__in=ids_shown[start : start + 500])
                .exclude(prompt_version__isnull=True)
                .exclude(prompt_version="")
                .values_list("id", "prompt_version", "model_name")
            ):
                times = shown[draft_id]
                shown_version[version] += times
                shown_model[f"{normalize_model_label(model_name)} · {version}"] += times
        for version, model_name, count in presented_qs.values_list(
            "prompt_version", "model_name"
        ).annotate(c=Sum("times")):
            if count:
                shown_version[version] += count
                shown_model[f"{normalize_model_label(model_name)} · {version}"] += count
        readable = dict(PROMPT_VERSION_CHOICES)
        version_rows = _merge_stats(dict(by_version), dict(shown_version))
        for row in version_rows:
            row["label"] = readable.get(row["model_name"], row["model_name"])
        model_rows = _merge_stats(dict(by_model), dict(shown_model))
        for row in model_rows:
            row["label"] = row["model_name"]
        return {"versions": version_rows, "models": model_rows}

    @staticmethod
    def _context_level_stats(
        since: Optional[datetime.datetime],
        until: Optional[datetime.datetime] = None,
        shown_on_picks: Optional[
            Tuple[Counter, Dict[int, Tuple[Optional[str], Optional[str]]]]
        ] = None,
    ) -> List[Dict[str, Any]]:
        """Chosen/presented/win-rate bucketed by the context/shed level the
        appeal was generated at (full / tier1_shed / tier2_shed / speculative /
        synthesized / template). Shows whether users end up choosing shed or
        speculative appeals as often as full-context ones. Speculative drafts
        that were never promoted are excluded from the presented denominator
        (they were held back, not shown).

        Rows without a level follow the model table's rules, so the two
        tables on the page agree on what a bucket means: a chosen row from
        before timestamp tracking is LEGACY_UNATTRIBUTED_LABEL, a later one is
        UNKNOWN_MODEL_LABEL, and level-less drafts are left out of the
        presented denominator rather than fabricating a win rate for the
        legacy volume."""
        chosen_qs = ModelUsageDashboardView._chosen_in_window(since, until)
        chosen_denial_ids = chosen_qs.values_list("for_denial_id", flat=True).distinct()
        presented_qs = ModelUsageDashboardView._presented_before_pick(
            ProposedAppeal.objects.filter(
                chosen=False,
                speculative=False,
                context_level__isnull=False,
                for_denial_id__in=chosen_denial_ids,
            ).exclude(context_level=""),
            chosen_qs,
        )
        chosen: Counter = Counter()
        for level, count in (
            chosen_qs.filter(context_level__isnull=False)
            .exclude(context_level="")
            .values_list("context_level")
            .annotate(c=Count("id"))
        ):
            chosen[level] += count
        no_level = chosen_qs.filter(Q(context_level__isnull=True) | Q(context_level=""))
        legacy_count = no_level.filter(created_at__isnull=True).count()
        unattributed_count = no_level.filter(created_at__isnull=False).count()
        if legacy_count:
            chosen[LEGACY_UNATTRIBUTED_LABEL] += legacy_count
        if unattributed_count:
            chosen[UNKNOWN_MODEL_LABEL] += unattributed_count
        presented: Counter = Counter()
        # Per draft shown, as the model table counts (see there): the drafts
        # the pick reported on screen when it carries them, else every
        # deliverable draft stored before the pick.
        shown, identity = shown_on_picks or ModelUsageDashboardView._shown_on_picks(
            chosen_qs
        )
        for draft_id, times in shown.items():
            _model_name, level = identity.get(draft_id, (None, None))
            if level:
                presented[level] += times
        for level, count in presented_qs.values_list("context_level").annotate(
            c=Sum("times")
        ):
            if count:
                presented[level] += count
        # _merge_stats labels the bucket key "model_name"; the value here is the
        # context level. Reusing the shared table partial (which reads
        # model_name) keeps the key -- the template passes a "Context level"
        # column header instead, and shows "label", the readable name from
        # CONTEXT_LEVEL_CHOICES, in place of the stored key.
        rows = _merge_stats(dict(chosen), dict(presented))
        readable = dict(CONTEXT_LEVEL_CHOICES)
        for row in rows:
            level = row["model_name"]
            row["label"] = (
                NO_CONTEXT_LEVEL_LABEL
                if level == UNKNOWN_MODEL_LABEL
                else readable.get(level, level)
            )
        return rows

    @staticmethod
    def _chooser_stats(
        kind: str,
        since: Optional[datetime.datetime],
        until: Optional[datetime.datetime] = None,
        source: Optional[str] = None,
        label_for: Callable[[Optional[str]], Optional[str]] = normalize_model_label,
        counts: Optional[Tuple[Counter, Counter, Counter]] = None,
    ) -> List[Dict[str, Any]]:
        # ``counts`` is the window's _chooser_vote_counts when the caller
        # already has it (the dashboard reads it for two tables).
        # ``label_for`` maps a stored model name to the row it counts under;
        # the public rankings pass one that folds "provider/model" into
        # "model", so equivalent providers of one model share a row.
        # Both chosen and presented derive from the same vote set (filtered
        # by ChooserVote.created_at), so a window's win rates compare like
        # with like: each distinct presented candidate counts once per vote,
        # while an all-bad review contributes presentations but no winner.
        # Candidate creation time is irrelevant — candidates are generated
        # ahead of votes. Filter by task rather than the nullable pick so
        # all-bad reviews stay in the denominator.
        # ``source`` limits the votes to tasks of that ChooserTask.source;
        # the public rankings pass "synthetic" so nothing built from a
        # person's case can reach them, whatever else the pool holds.
        chosen_credit, counter, flag_counter = (
            counts
            if counts is not None
            else ModelUsageDashboardView._chooser_vote_counts(
                kind, since, until, source
            )
        )
        cand_to_model = dict(
            ChooserCandidate.objects.filter(
                id__in=list(set(counter) | set(flag_counter) | set(chosen_credit)),
                kind=kind,
            ).values_list("id", "model_name")
        )
        chosen_by_label: Counter = Counter()
        for cid, credit in chosen_credit.items():
            label = label_for(cand_to_model.get(cid)) or UNKNOWN_MODEL_LABEL
            chosen_by_label[label] += credit
        chosen = {
            label: ChooserVote.rounded_credit(credit)
            for label, credit in chosen_by_label.items()
        }
        presented: Counter = Counter()
        for cid, n in counter.items():
            presented_label = label_for(cand_to_model.get(cid))
            if presented_label is not None:
                presented[presented_label] += n
        flagged: Counter = Counter()
        for cid, n in flag_counter.items():
            flagged_label = label_for(cand_to_model.get(cid))
            if flagged_label is not None:
                flagged[flagged_label] += n
        return _merge_stats(chosen, dict(presented), flagged=dict(flagged))

    @staticmethod
    def _chooser_combiner_stats(
        kind: str,
        counts: Tuple[Counter, Counter, Counter],
    ) -> List[Dict[str, Any]]:
        """Which model combines drafts best: the window's votes on the
        synthesized candidates only, by the model that did the combining
        (ChooserCandidate.synthesized_by) where the model table puts them
        all in the one "synthesized" row. Counted as that table counts:
        votes won (a tie split), votes shown in, flags. ``counts`` is the
        window's _chooser_vote_counts. A synthesized draft from before the
        combiner was recorded counts under COMBINER_NOT_RECORDED_LABEL."""
        chosen_credit, counter, flag_counter = counts
        combiner_of = {
            cid: normalize_model_label(name) or COMBINER_NOT_RECORDED_LABEL
            for cid, name in ChooserCandidate.objects.filter(
                id__in=list(set(counter) | set(flag_counter) | set(chosen_credit)),
                kind=kind,
                synthesized=True,
            ).values_list("id", "synthesized_by")
        }

        def by_combiner(per_candidate: Mapping[int, Any]) -> Counter:
            totals: Counter = Counter()
            for cid, n in per_candidate.items():
                if cid in combiner_of:
                    totals[combiner_of[cid]] += n
            return totals

        chosen = {
            label: ChooserVote.rounded_credit(credit)
            for label, credit in by_combiner(chosen_credit).items()
        }
        return _merge_stats(
            chosen,
            dict(by_combiner(counter)),
            flagged=dict(by_combiner(flag_counter)),
        )

    @staticmethod
    def _chooser_vote_counts(
        kind: str,
        since: Optional[datetime.datetime],
        until: Optional[datetime.datetime] = None,
        source: Optional[str] = None,
    ) -> Tuple[Counter, Counter, Counter]:
        """One walk of the window's ``kind`` votes, as ``(credit, shown,
        flagged)``, each keyed by candidate id; see _chooser_stats for what
        each counts."""
        task_type = {"appeal_letter": "appeal", "chat_response": "chat"}[kind]
        votes = ChooserVote.objects.filter(task__task_type=task_type)
        if source is not None:
            votes = votes.filter(task__source=source)
        chosen_qs = _within(votes, since, until)
        # Chosen: one vote's worth of credit per ordinary vote, to its chosen
        # candidate or split evenly between a tie (ChooserVote.shares). An
        # all-bad review adds presentations and no winning credit.
        chosen_credit: Counter = Counter()

        # Presented: walk votes' presented_candidate_ids JSON lists into a
        # counter. We reuse chosen_qs (same filter) and call .iterator() so
        # the All Time window doesn't load every vote into a result cache.
        # Dedupe ids within a vote: a candidate was shown once per vote
        # event, and a duplicated id (buggy/hostile client, pre-dedupe
        # historical rows) must not inflate the denominator. Counted per
        # DRAFT shown, as the page defines it: a model the refill seated
        # twice in one task is charged two presentations, which is what it
        # got (the refill fills a failed slot from a backend not yet asked,
        # and re-samples one that answered only to reach two candidates, so
        # that stays rare).
        counter: Counter = Counter()
        # Flags: the presented candidates the voter marked as making things
        # up, one per vote event like presented; a flagged id is always a
        # presented one (the vote endpoint checks), so the lookup below
        # covers both.
        flag_counter: Counter = Counter()
        for chosen_id, ids, flagged_ids, tied_ids in chosen_qs.values_list(
            "chosen_candidate_id",
            "presented_candidate_ids",
            "flagged_candidate_ids",
            "tied_candidate_ids",
        ).iterator():
            chosen_credit.update(ChooserVote.shares(chosen_id, tied_ids))
            if ids:
                counter.update(set(ids))
            if flagged_ids:
                flag_counter.update(set(flagged_ids))
        return chosen_credit, counter, flag_counter

    @staticmethod
    def _chooser_participation(
        windows: List[UsageWindow],
    ) -> Dict[str, Dict[str, int]]:
        """Chooser skips and distinct chooser sessions per window.

        A session counts if it voted or skipped in the window. Session keys
        are pseudonymous, so they stay inside the database: only the count
        comes back. Skips for every window come from one conditional
        aggregate; the session count needs a UNION per window.
        """
        # Keyed by position, not slug: a calendar slug ("m-2026-09") is not
        # an identifier.
        skips = ChooserSkip.objects.order_by().aggregate(
            **{
                f"skips_{i}": Count("id", filter=bounds) if bounds else Count("id")
                for i, bounds in enumerate(
                    _window_q(since, until) for _slug, _label, since, until in windows
                )
            }
        )
        out: Dict[str, Dict[str, int]] = {}
        for i, (slug, _label, since, until) in enumerate(windows):
            votes = _within(ChooserVote.objects.order_by(), since, until)
            skipped = _within(ChooserSkip.objects.order_by(), since, until)
            out[slug] = {
                "skips": int(skips[f"skips_{i}"] or 0),
                # UNION (not UNION ALL) drops a session seen in both tables.
                "sessions": votes.values("session_key")
                .union(skipped.values("session_key"))
                .count(),
            }
        return out

    @staticmethod
    def _call_attempt_stats(
        windows: List[Tuple[str, datetime.datetime, Optional[datetime.datetime]]],
    ) -> Dict[str, Dict[str, Any]]:
        """Per-model appeal-generation call outcomes for each bounded window,
        given as ``(slug, since, until)``; ``until`` is exclusive, or None for
        a window that runs to now.

        Live runs only: the speculative precompute runs in the background and
        nobody waits on it, so mixing it in would blur what users sat through.
        Per model: calls, ok, the four failure outcomes worth a column
        (CALL_FAILURE_OUTCOMES) and the rest as "other", the share of calls
        made at the backup or retry stages, and the median duration of ok
        calls. The median is computed in Python over bounded, newest-first
        reads (CALL_DURATION_SAMPLE_CAP rows in all) so it works the same on
        sqlite and Postgres; "median_capped" says when a read's cap cut into
        a window, and "median_cap" what that cap was.

        Only metadata columns are read. response_text is PHI and error_detail
        can carry free exception text, so neither is ever selected.
        """
        out: Dict[str, Dict[str, Any]] = {}
        if not windows:
            return out
        # .order_by() clears the model's Meta ordering (-created_at), which
        # would otherwise leak into the GROUP BY and split every group.
        live = ModelCallAttempt.objects.filter(run_kind="live").order_by()
        fallback_stage = Q(stage="backup") | Q(stage__startswith="retry_")
        for slug, since, until in windows:
            by_label: Dict[str, Dict[str, Any]] = {}
            for name, calls, ok, runt, peek, empty, error, fallback in (
                _within(live, since, until)
                .values_list("model_name")
                .annotate(
                    calls=Count("id"),
                    ok=Count("id", filter=Q(outcome="ok")),
                    runt_only=Count("id", filter=Q(outcome="runt_only")),
                    rejected_at_peek=Count("id", filter=Q(outcome="rejected_at_peek")),
                    no_output=Count("id", filter=Q(outcome="no_output")),
                    error=Count("id", filter=Q(outcome="error")),
                    fallback=Count("id", filter=fallback_stage),
                )
                .values_list(
                    "model_name",
                    "calls",
                    "ok",
                    "runt_only",
                    "rejected_at_peek",
                    "no_output",
                    "error",
                    "fallback",
                )
            ):
                label = normalize_model_label(name) or ATTEMPT_UNKNOWN_MODEL
                row = by_label.setdefault(
                    label,
                    {
                        "model_name": label,
                        "calls": 0,
                        "ok": 0,
                        "runt_only": 0,
                        "rejected_at_peek": 0,
                        "no_output": 0,
                        "error": 0,
                        "fallback": 0,
                    },
                )
                row["calls"] += calls
                row["ok"] += ok
                row["runt_only"] += runt
                row["rejected_at_peek"] += peek
                row["no_output"] += empty
                row["error"] += error
                row["fallback"] += fallback
            for row in by_label.values():
                row["other"] = (
                    row["calls"]
                    - row["ok"]
                    - sum(row[outcome] for outcome in CALL_FAILURE_OUTCOMES)
                )
                row["fallback_share"] = row["fallback"] / row["calls"] * 100.0
            out[slug] = {
                "rows": sorted(
                    by_label.values(), key=lambda r: (-r["calls"], r["model_name"])
                ),
                "median_capped": False,
            }

        # Windows that run to now nest, so one newest-first read serves them
        # all. Bounded windows (calendar periods) don't: one read would spend
        # the whole cap on the newest periods and leave the older ones with
        # no medians at all, so each gets a read of its own.
        open_ended = [w for w in windows if w[2] is None]
        reads = ([open_ended] if open_ended else []) + [
            [w] for w in windows if w[2] is not None
        ]
        cap = max(1, CALL_DURATION_SAMPLE_CAP // len(reads))
        ok_calls = live.filter(outcome="ok", duration_ms__isnull=False)
        for read in reads:
            ModelUsageDashboardView._fill_duration_medians(out, ok_calls, read, cap)
        return out

    @staticmethod
    def _fill_duration_medians(
        out: Dict[str, Dict[str, Any]],
        ok_calls: QuerySet,
        windows: List[Tuple[str, datetime.datetime, Optional[datetime.datetime]]],
        cap: int,
    ) -> None:
        """Set each row's median ok-call duration for ``windows`` from one
        newest-first read of at most ``cap`` calls spanning them all."""
        since, until = _span(windows)
        samples = list(
            _within(ok_calls, since, until)
            .order_by("-created_at")
            .values_list("model_name", "duration_ms", "created_at")[:cap]
        )
        capped = len(samples) >= cap
        oldest = samples[-1][2] if samples else None
        for slug, w_since, w_until in windows:
            durations: Dict[str, List[int]] = defaultdict(list)
            for name, duration_ms, created_at in samples:
                # duration_ms is never None here (filtered by the caller);
                # the check is for the type checker.
                if duration_ms is not None and _in_window(created_at, w_since, w_until):
                    label = normalize_model_label(name) or ATTEMPT_UNKNOWN_MODEL
                    durations[label].append(duration_ms)
            for row in out[slug]["rows"]:
                found = durations.get(row["model_name"])
                row["median_ms"] = (
                    int(round(statistics.median(found))) if found else None
                )
            # Newest first: a window that starts after the oldest row read
            # was read whole, so only the windows reaching past it lost rows.
            out[slug]["median_capped"] = bool(
                capped and oldest is not None and w_since <= oldest
            )
            out[slug]["median_cap"] = cap

    @staticmethod
    def _chat_stats(
        windows: List[Tuple[str, datetime.datetime, Optional[datetime.datetime]]],
    ) -> Dict[str, Dict[str, Any]]:
        """The live chat model race for each bounded window, given as
        ``(slug, since, until)``; ``until`` is exclusive, or None for a
        window that runs to now. From ChatTurn.

        One read spanning every window, bucketed in Python. Per window: a
        summary (turns by outcome, how often outside models were allowed and
        how often one's answer was delivered, retries, alternates offered
        and picks received), a row per model (turns that asked it, wins =
        OK turns that delivered its reply, win rate = wins / turns asked,
        runner-up count, calls by status and the median time of calls that
        returned, scored or not) and the side-by-side pairs.

        Side-by-side per-model numbers and pair rows count only pairs from
        two different models; a pair from one model says nothing about which
        model people prefer, so those get a count in the summary instead.
        """
        if not windows:
            return {}
        tallies = {slug: _ChatTally() for slug, _since, _until in windows}
        widest, latest = _span(windows)
        rows = (
            _within(ChatTurn.objects.all(), widest, latest)
            .order_by()
            .values_list(*CHAT_TURN_FIELDS)
        )
        for row in rows.iterator(chunk_size=500):
            created_at = row[0]
            for slug, since, until in windows:
                if _in_window(created_at, since, until):
                    tallies[slug].add(row)
        return {slug: tally.result() for slug, tally in tallies.items()}


class ModelBackendStatusView(generic.TemplateView):
    """Staff page listing every model backend the code knows about,
    configured or not.

    Per model: provider, registry and wire names, what kind of backend it is,
    its routing quality and tier, which request paths use it and in what
    role, whether it is configured, registered in the router and recognized
    by usage reporting, the latest health-check row (with the deploy and
    environment it ran under, flagged when it predates this deploy or the
    configuration has changed since), what this pod's own calls have found
    since (``health_status.live_problem``: not served, refused, unreachable,
    or its provider paused for credit; such a row is not counted healthy),
    and the last time the model produced a stored generation
    (ProposedAppeal / ChooserCandidate rows).

    A panel above the table lists each request path's models in order, with
    external models off and on. It comes from the router's own synchronous
    selectors, so it can't drift from what requests do. Router and health
    sweep state belong to the process, so the page shows the view of
    whichever pod served it.

    Loading the page never invokes a model and never waits on the network.
    The routing panel reads cached health signals, and like any routed
    request, the first read on a pod whose background health sweep hasn't
    started yet starts it; that sweep probes the backends' ``/models``
    endpoints in a background thread. Run
    ``python manage.py check_model_backends`` (or deploy) to refresh the
    health data.
    """

    template_name = "model_backend_status.html"

    # Row groups, in page order. Models this pod routes to come first, the
    # ones it can't use last.
    _GROUP_INTERNAL = 0
    _GROUP_TOP_EXTERNAL = 1
    _GROUP_EXTERNAL = 2
    _GROUP_CONTEXT_ONLY = 3
    _GROUP_BROKEN = 4
    _GROUP_OFF = 5

    def get_context_data(self, **kwargs):
        from fighthealthinsurance.ml import model_health_check as mhc
        from fighthealthinsurance.ml import routing_overview as ro

        ctx = super().get_context_data(**kwargs)

        static_results, checkable = mhc.enumerate_backend_checks()
        entries = list(static_results) + [pending for pending, _ in checkable]
        # TypeSafe (Jev) is no router backend, but the deploy check probes it
        # (check_typesafe), so it gets a row and its latest result here.
        entries.append(mhc.typesafe_entry())

        # Routing is a view of this pod's router. If reading it fails, the page
        # says so and still shows the health rows, which are what staff need
        # most when something is wrong.
        routing: Optional[ro.RoutingOverview] = None
        traits: Dict[int, Optional[ro.ModelTraits]] = {}
        try:
            routing = ro.build_routing_overview()
            for r in entries:
                traits[id(r)] = ro.row_traits(
                    r.router_instance, r.backend_cls, r.internal_name
                )
        except Exception:
            logger.opt(exception=True).warning(
                "Model backend status: could not read routing from this pod"
            )
            routing = None
            traits = {}

        names = [r.model_name for r in entries]
        latest_checks = self._latest_check_by_model(names)
        last_generation = self._last_generation_by_model(names)
        labels = {
            id(r): self._backend_label(r.router_instance)
            for r in entries
            if r.router_instance is not None
        }
        newest_per_leg, rows_by_id, serving_history = self._serving_rows(
            list(labels.values())
        )

        current_deployment = mhc.deployment_id()
        current_environment = mhc.environment_name()
        # The hourly fallback id changes on its own, so only a real release id
        # can say a row came from an earlier deploy.
        deployment_is_versioned = mhc.is_versioned_deployment_id(current_deployment)

        # TypeSafe's row says which uses this pod skips and why.
        jev_uses = _jev_uses()

        rows: List[Dict[str, Any]] = []
        for r in entries:
            check = latest_checks.get(r.model_name)
            is_jev = r.provider == mhc.TYPESAFE_PROVIDER
            # Static category from configuration classification (e.g.
            # NOT_CONFIGURED / DISABLED / FAIL_MISSING_CREDENTIALS); empty for
            # backends that need a live probe to judge.
            config_category = r.category if r.category != mhc.CATEGORY_OTHER else ""
            t = traits.get(id(r))
            routed = bool(t and t.routed)
            # Roles and rank follow the instance the router registered, since
            # two backends can share a registry name while the router picks
            # only one of them. Appeal roles come by name, as appeals route.
            rank = (
                routing.top_external_rank(r.router_instance)
                if routing and routed
                else None
            )
            stale_deployment = (
                check is not None
                and deployment_is_versioned
                and check.deployment_id != current_deployment
            )
            stale_environment = (
                check is not None and check.environment != current_environment
            )
            # The check run also persists its static classification of a
            # backend it could not probe (NOT_CONFIGURED, DISABLED). While the
            # backend is still off, that row only repeats the Config column,
            # so the page says "not checked" instead of showing it as a
            # failed check.
            show_check = check is not None and (check.enabled or r.enabled)
            # The check row is from the deploy; this is what this pod's own
            # calls have found since. Only an instance the router registered
            # has calls behind it.
            live_now = (
                live_problem(r.router_instance)
                if r.router_instance is not None
                else None
            )
            if is_jev:
                # No router instance: whether this pod would skip Jev now,
                # and why (no key, a spent or paused budget, a cooldown).
                live_now = _jev_skip_reason()
            rows.append(
                {
                    "provider": r.provider,
                    "model_name": r.model_name,
                    "internal_name": r.internal_name,
                    "enabled": r.enabled,
                    "config_category": config_category,
                    "retired": r.category == mhc.CATEGORY_RETIRED,
                    # Missing credentials and a failed client construction keep
                    # enabled=True, so they need their own flag or the page
                    # would call them enabled.
                    "config_failing": config_category in mhc.FAILURE_CATEGORIES,
                    "config_detail": r.error,
                    "ui_registered": r.ui_registered,
                    "reporting_registered": r.reporting_registered,
                    "kind": t.kind if t else "",
                    "quality": t.quality if t else None,
                    "tier": t.tier if t else "",
                    "routed": routed,
                    "roles": (
                        routing.roles_for(r.model_name, r.router_instance)
                        if routing and routed
                        else []
                    ),
                    "top_external_rank": rank,
                    "last_check": check,
                    # Informational whatever the model is now: never a failure.
                    "last_check_retired": check is not None
                    and check.category == mhc.CATEGORY_RETIRED,
                    "show_check": show_check,
                    "stale_deployment": stale_deployment,
                    "stale_environment": stale_environment,
                    "config_changed": check is not None and check.enabled != r.enabled,
                    "live_problem": live_now,
                    "live_known": r.router_instance is not None or is_jev,
                    "live_skipped": is_jev and live_now is not None,
                    "jev": is_jev,
                    "jev_uses": jev_uses if is_jev else [],
                    "last_generation": last_generation.get(r.model_name),
                    # Citations only: never a generation candidate, so its
                    # empty "Last stored generation" is not a symptom. Read
                    # off the router's traits, or off the registered instance
                    # when routing could not be read.
                    "context_only": (
                        t.kind == ro.KIND_CONTEXT_ONLY if t else r.context_only
                    ),
                    # One of chat's own outside models: never drafts either,
                    # so it has no stored generation to show.
                    "chat_only": r.chat_only,
                    "has_traits": t is not None,
                    **self._serving_cell(labels.get(id(r)), newest_per_leg, rows_by_id),
                }
            )
        rows.sort(key=self._row_order)

        ctx["title"] = "Model Backend Status"
        ctx["rows"] = rows
        ctx["serving_history"] = serving_history
        ctx["routing"] = routing
        ctx["current_deployment_id"] = current_deployment
        ctx["current_environment"] = current_environment
        ctx["deployment_is_versioned"] = deployment_is_versioned
        # "Enabled" as the Config column uses the word: missing credentials
        # and a failed client construction keep enabled=True but show a
        # failing pill there, so they are not counted as enabled here either.
        enabled_rows = [
            row for row in rows if row["enabled"] and not row["config_failing"]
        ]
        ctx["enabled_count"] = len(enabled_rows)
        # A backend this pod's calls have found dead since the deploy check
        # is not healthy, whatever that check said.
        ctx["healthy_count"] = sum(
            1
            for row in enabled_rows
            if row["last_check"] is not None
            and row["last_check"].ok
            and not row["live_problem"]
        )
        ctx["live_failing_count"] = sum(
            1 for row in enabled_rows if row["live_problem"]
        )
        return ctx

    @staticmethod
    def _backend_label(instance: Any) -> str:
        from fighthealthinsurance.generate_appeal import backend_label

        return backend_label(instance)

    @staticmethod
    def _serving_rows(
        labels: List[str],
    ) -> Tuple[Dict[str, List[Any]], Dict[int, Any], List[Any]]:
        """From the serving registry's table (ml/serving_registry.py): for
        each backend descriptor in ``labels``, the newest row per leg; those
        backends' rows by id; and the newest rows of any backend, for the
        history panel. Database reads only, like the rest of this page."""
        from fighthealthinsurance.models import ServingIdentity

        # The registry stores the descriptor cut to the column's length.
        stored = {label[:300]: label for label in labels}
        newest_per_leg: Dict[str, List[Any]] = {}
        rows_by_id: Dict[int, Any] = {}
        seen_legs: set = set()
        for row in ServingIdentity.objects.filter(backend__in=stored).order_by(
            "-last_seen", "-id"
        ):
            rows_by_id[row.pk] = row
            leg = (row.backend, row.endpoint, row.model_id)
            if leg in seen_legs:
                continue
            seen_legs.add(leg)
            newest_per_leg.setdefault(stored[row.backend], []).append(row)
        history = list(ServingIdentity.objects.order_by("-last_seen", "-id")[:100])
        return newest_per_leg, rows_by_id, history

    @staticmethod
    def _serving_cell(
        label: Optional[str],
        newest_per_leg: Dict[str, List[Any]],
        rows_by_id: Dict[int, Any],
    ) -> Dict[str, Any]:
        """The Serving column for one backend: what its legs reported in the
        latest health round this pod recorded. A leg that did not report
        then (its check failed, or this pod has recorded no round for it)
        shows its last recorded answer as history, never as current."""
        from fighthealthinsurance.ml import serving_registry

        current: List[Any] = []
        reported_at: Optional[datetime.datetime] = None
        unreported = True
        if label is not None:
            latest = serving_registry.this_round(label)
            if latest is not None:
                legs, at = latest
                if legs is not None:
                    reported_at = at
                    current = [
                        rows_by_id[i] for i in legs if i is not None and i in rows_by_id
                    ]
                    unreported = len(current) < len(legs)
        last_recorded: List[Any] = []
        if label is not None and unreported:
            reported = {(row.endpoint, row.model_id) for row in current}
            last_recorded = [
                row
                for row in newest_per_leg.get(label, [])
                if (row.endpoint, row.model_id) not in reported
            ]
        return {
            "serving": current,
            "serving_reported_at": reported_at,
            "serving_unreported": unreported,
            "serving_last_recorded": last_recorded,
        }

    @classmethod
    def _row_group(cls, row: Dict[str, Any]) -> int:
        from fighthealthinsurance.ml import routing_overview as ro

        if not row["enabled"]:
            return cls._GROUP_OFF
        if row["config_failing"]:
            return cls._GROUP_BROKEN
        if not row["has_traits"]:
            # Routing couldn't be read, so there is nothing to rank by. Keep
            # these between the routed models and the broken ones.
            return cls._GROUP_EXTERNAL
        if not row["routed"]:
            # Configured but the router didn't register it: it can't be picked.
            return cls._GROUP_BROKEN
        if row["kind"] == ro.KIND_CONTEXT_ONLY:
            return cls._GROUP_CONTEXT_ONLY
        if row["kind"] != ro.KIND_EXTERNAL:
            return cls._GROUP_INTERNAL
        if row["top_external_rank"] is not None:
            return cls._GROUP_TOP_EXTERNAL
        return cls._GROUP_EXTERNAL

    @classmethod
    def _row_order(cls, row: Dict[str, Any]) -> Tuple[int, int, int, str, str]:
        return (
            cls._row_group(row),
            row["top_external_rank"] or 0,
            -(row["quality"] or 0),
            row["provider"],
            row["model_name"],
        )

    @staticmethod
    def _latest_check_by_model(
        names: List[str],
    ) -> Dict[str, ModelBackendHealthCheckResult]:
        """Most recent health-check row per model name.

        One query finds the newest row id for each name on the page, and one
        more fetches those rows. Row ids only grow, so the highest is the
        newest. There is no cap across models: a cap on the newest rows
        overall let a model checked often push another model's older
        failing check off the page.
        """
        latest_ids = list(
            ModelBackendHealthCheckResult.objects.filter(model_name__in=names)
            .order_by()
            .values("model_name")
            .annotate(latest_id=Max("id"))
            .values_list("latest_id", flat=True)
        )
        return {
            row.model_name: row
            for row in ModelBackendHealthCheckResult.objects.filter(id__in=latest_ids)
        }

    @staticmethod
    def _last_generation_by_model(
        names: List[str],
    ) -> Dict[str, datetime.datetime]:
        """Latest stored generation per model across ProposedAppeal and
        ChooserCandidate — evidence the model was actually invoked (and its
        metadata persisted) in a real flow."""
        from django.db.models import Max

        last: Dict[str, datetime.datetime] = {}
        # .order_by() clears any Meta ordering, which would otherwise leak
        # into the GROUP BY and break the aggregation.
        # chosen=False: a chosen row is the copy written when a user PICKS a
        # draft (mark_proposal_chosen), stamped with the draft's model at
        # pick time. Counting it kept a retired backend looking alive for
        # as long as anyone kept picking its old drafts.
        for name, ts in (
            ProposedAppeal.objects.filter(model_name__in=names, chosen=False)
            .order_by()
            .values_list("model_name")
            .annotate(latest=Max("created_at"))
        ):
            if ts is not None:
                last[name] = ts
        for name, ts in (
            ChooserCandidate.objects.filter(model_name__in=names)
            .order_by()
            .values_list("model_name")
            .annotate(latest=Max("created_at"))
        ):
            if ts is not None and (name not in last or ts > last[name]):
                last[name] = ts
        return last


def _intro_action_dispatch() -> (
    Dict[str, Tuple[Callable[..., Any], Callable[[str, str], int], str]]
):
    """Send/queue dispatch shared by the pro-connector intro flows.

    Maps each accepted action to (deliver-now-or-enqueue helper, matching
    per-email mark helper, past-tense verb for logs/notices). One table so the
    full processing workflow and the quick-intro view can never disagree about
    what an action does. Built at call time, not import time, so tests (and
    anything else) patching this module's helper names still take effect.
    """
    return {
        "send": (send_proconnector_intro_email, mark_email_sent, "sent"),
        "queue": (queue_proconnector_intro_email, mark_email_queued, "queued"),
    }


class ProConnectorProcessView(View):
    """Staff workflow to introduce interested professionals to Cofactor AI.

    After refocusing FHI on its consumer mission, we have a sourcing agreement
    to introduce interested professionals (who may be a fit) to Cofactor AI.
    This view shows one unprocessed ``InterestedProfessional`` at a time with all
    known details, research links, and an AI-drafted (editable) intro email.
    Staff either send the (edited) email -- which CCs the professional contact
    address and records the send -- queue it to go out during the recipient's
    likely business hours, or skip the record. Any of those actions advances to
    the next unprocessed record. Staff can also send a TEST-marked copy of the
    draft to a test address first; that emails nobody else, records nothing on
    the record, and stays on the same record. Nothing is sent automatically.

    The professional's mailing address is editable here too: signups rarely
    include one, so staff look it up (the page offers an address search link)
    and save it on the record, which is the recipient address the printable
    intro letter prints. Saving an address stays on the current record; every
    other action persists a pending address edit on its way past, so the lookup
    is never lost to whichever button is pressed next.
    """

    template_name = "proconnector.html"

    def _render_record(
        self,
        request,
        pro: InterestedProfessional,
        *,
        draft: Optional[str] = None,
        subject: Optional[str] = None,
        skip_reason: str = "",
        test_email: Optional[str] = None,
        address: Optional[str] = None,
        error: Optional[str] = None,
        notice: Optional[str] = None,
        status: int = 200,
    ) -> HttpResponse:
        """Render the processing page for a single record.

        ``draft`` is generated via AI only when not supplied so that re-renders
        after a validation/send error preserve the staff member's edits.
        ``test_email`` similarly falls back to whatever was posted (preserving
        the field across validation errors), then to the staff member's own
        address so the "send test" button works without retyping it.
        ``address`` defaults to what is on the record: every POST persists a
        valid address edit before dispatching (see :meth:`post`), so error
        re-renders show the saved value without each call site passing it --
        only a *rejected* address is passed back explicitly, so staff can fix
        the text they typed rather than the text they replaced.
        """
        if draft is None:
            draft = generate_intro_email(pro)
        if test_email is None:
            test_email = (request.POST.get("test_email") or "").strip() or (
                getattr(request.user, "email", "") or ""
            )
        if address is None:
            address = pro.address or ""
        links = build_search_links(pro)
        context = {
            "title": "Pro Connector",
            "pro": pro,
            "email_body": draft,
            "subject": subject or PROCONNECTOR_INTRO_SUBJECT,
            # The email CCs both the professional contact address and Cofactor
            # AI; the printable letter can only name the professional contact.
            # cofactor_cc_email is None when the Cofactor CC is disabled, so the
            # template doesn't promise a CC that isn't happening.
            "cc_emails": default_intro_cc_recipients(),
            "cofactor_cc_email": get_cofactor_cc_email(),
            "cofactor_cc_problem": cofactor_cc_problem(),
            "contact_email": get_professional_cc_email(),
            "google_search_url": links["google"],
            "linkedin_search_url": links["linkedin"],
            "google_address_search_url": links["google_address"],
            "skip_reason": skip_reason,
            "test_email": test_email,
            # The mailing address is editable here (and only here) so staff can
            # record what the address lookup turns up; the printable letter
            # reads it straight off the record.
            "address": address,
            "address_max_length": address_max_length(),
            "error": error,
            "notice": notice,
            "remaining_count": remaining_interested_professionals_count(),
            "send_window_hint": describe_send_window(pro.phone_number),
        }
        return render(request, self.template_name, context, status=status)

    def get(self, request) -> HttpResponse:
        pro = get_next_interested_professional()
        if pro is None:
            return render(
                request,
                self.template_name,
                {"title": "Pro Connector", "pro": None, "remaining_count": 0},
            )
        return self._render_record(request, pro)

    def post(self, request) -> HttpResponse:
        action = request.POST.get("action")
        pro_id = request.POST.get("interested_professional_id")
        pro = None
        if pro_id:
            try:
                pro = InterestedProfessional.objects.filter(pk=int(pro_id)).first()
            except (TypeError, ValueError):
                pro = None
        if pro is None:
            # The record vanished (deleted, bad id, or already processed in
            # another tab). Just advance to whatever is next.
            return redirect("proconnector_process")

        if pro.proconnector_attempted or pro.proconnector_skipped or pro.unsubscribed:
            # Already processed (stale tab, back button, or double submit) or
            # unsubscribed while the record sat open in a tab. Don't send or
            # overwrite; just advance. claim_email_for_send re-checks all three
            # atomically, so this is UX, not the safety net.
            return redirect("proconnector_process")

        # Persist an edited mailing address before dispatching, whichever button
        # was pressed: send/queue/skip advance to the next record, so an address
        # staff looked up and typed would otherwise be silently discarded by the
        # very actions they reach for next. Only the address is written here --
        # nothing about this claims or processes the record.
        address_response = self._save_submitted_address(request, pro)
        if address_response is not None:
            return address_response

        if action == "save_address":
            # Stay on this record: the point of saving an address is to then
            # print the letter for the professional in front of you.
            return self._render_record(
                request,
                pro,
                **self._posted_edits(request),
                notice=(
                    "Mailing address saved; the printable letter will use it."
                    if pro.address
                    else "Mailing address cleared; the letter will print blank "
                    "guide lines to write one on."
                ),
            )

        if action == "skip":
            skip_reason = (request.POST.get("skip_reason") or "").strip()
            # Resolve every signup sharing this email so duplicates don't return.
            # Conditional on still-unprocessed: if another session already
            # sent/queued it, mark returns 0 and we just advance rather than
            # forcing a contradictory sent+skipped state.
            if mark_email_skipped(pro.email, skip_reason) == 0:
                return redirect("proconnector_process")
            logger.info(
                f"Staff user {request.user.username} skipped pro-connector intro for "
                f"InterestedProfessional {pro.id} ({mask_email_for_logging(pro.email)})"
            )
            return redirect("proconnector_process")

        # "send_test" previews the draft in a real inbox: it emails only the
        # staff-supplied test address with TEST markers and never touches the
        # record, so the intro still shows as unsent and stays in the queue.
        if action == "send_test":
            return self._handle_send_test(request, pro)

        # "send" delivers now; "queue" defers to the recipient's likely business
        # hours. They share validation and edit-preserving error handling.
        dispatch = _intro_action_dispatch()
        if action in dispatch:
            validated = self._validated_intro(request, pro)
            if isinstance(validated, HttpResponse):
                return validated
            body, subject, skip_reason = validated
            deliver, mark, verb = dispatch[action]
            failed_msg = f"Failed to {action} the email."
            # Atomically claim the address before sending. Two staff sessions are
            # handed the same next record, so without this both could pass the
            # already-processed check above and double-send; losing the claim
            # means another request already handled it, so just advance.
            if claim_email_for_send(pro.email) == 0:
                return redirect("proconnector_process")
            try:
                deliver(pro, subject=subject, body=body)
            except Exception as e:
                logger.opt(exception=True).error(
                    f"Failed to {action} pro-connector intro to "
                    f"{mask_email_for_logging(pro.email)}: "
                    f"{describe_error_for_logging(e, pro.email)}"
                )
                # Release the claim so staff can retry the record. Keep the
                # exception detail in the logs (above) and show a generic message
                # so internal details aren't surfaced in the UI.
                release_email_claim(pro.email)
                return self._render_record(
                    request,
                    pro,
                    draft=body,
                    subject=subject,
                    skip_reason=skip_reason,
                    error=f"{failed_msg} The error has been logged; please try again.",
                    status=500,
                )
            # Record on every signup sharing this email so duplicate records are
            # resolved together and never resurface in the queue.
            mark(pro.email, body)
            logger.info(
                f"Staff user {request.user.username} {verb} pro-connector intro to "
                f"InterestedProfessional {pro.id} ({mask_email_for_logging(pro.email)})"
            )
            return redirect("proconnector_process")

        # Unknown / missing action -- re-render the current record.
        return self._render_record(request, pro, error="Unknown action.", status=400)

    @staticmethod
    def _posted_edits(request) -> Dict[str, Any]:
        """The staff member's typed intro fields, for an edit-preserving re-render.

        The body is passed through unstripped, and as ``None`` when the field is
        absent from the POST entirely, so :meth:`_render_record` pays for a
        fresh AI draft only when there was genuinely nothing typed to preserve.
        """
        return {
            "draft": request.POST.get("email_body"),
            "subject": (request.POST.get("subject") or "").strip()
            or PROCONNECTOR_INTRO_SUBJECT,
            "skip_reason": (request.POST.get("skip_reason") or "").strip(),
        }

    def _save_submitted_address(
        self, request, pro: InterestedProfessional
    ) -> Optional[HttpResponse]:
        """Store the posted mailing address on ``pro``, or return an error page.

        Returns ``None`` when there is nothing to do or the address was saved,
        an error ``HttpResponse`` (this record re-rendered, every edit
        preserved, including the rejected address itself) when the address will
        not fit the column, and a redirect to the next record when the write is
        lost -- the record was processed, unsubscribed, or deleted between the
        eligibility guard in :meth:`post` and the UPDATE. ``pro.address`` is
        updated in memory on a successful write, so the same request's address
        lookup link, "known information" table, and letter card all reflect
        what was just saved.
        """
        posted = request.POST.get("address")
        if posted is None:
            # No address field in the POST at all (an older tab, a scripted
            # submit). Leave whatever is on the record alone.
            return None
        address = clean_address(posted)
        problem = address_problem(address)
        if problem is not None:
            return self._render_record(
                request,
                pro,
                **self._posted_edits(request),
                address=posted,
                error=problem,
                status=400,
            )
        if address != (pro.address or ""):
            if save_address(pro, address) == 0:
                # Another session processed (or deleted) the record in the
                # window since the guard above. Advance rather than claim a
                # save that did not happen -- whichever action was pressed
                # would lose its own claim moments later anyway.
                return redirect("proconnector_process")
            pro.address = address
        return None

    @staticmethod
    def _intro_form_problem(body: str, subject: str) -> Optional[str]:
        """First problem with the editable intro fields, or ``None``.

        Shared by the real send/queue path and the test-send path so a draft
        that previews cleanly is exactly one that can be sent: same empty-body
        rule, same wording rules -- partner framing (body *or* subject) and the
        required compensation disclosure -- run against the *final* (possibly
        hand-edited) values, not just the AI draft, and the same length cap
        matching the scheduled-email column so the immediate and queued paths
        behave identically.
        """
        subject_max = ScheduledEmail._meta.get_field("subject").max_length
        if not body:
            return "Email body cannot be empty."
        if subject_max is not None and len(subject) > subject_max:
            return f"Subject is too long (max {subject_max} characters)."
        return intro_wording_problem(body) or subject_wording_problem(subject)

    def _validated_intro(
        self, request, pro: InterestedProfessional
    ) -> Union[Tuple[str, str, str], HttpResponse]:
        """Validate the submitted intro for send/queue.

        Returns ``(body, subject, skip_reason)`` when valid, or an error
        ``HttpResponse`` (re-rendering the record with the staff edits preserved)
        when the shared form checks fail (see :meth:`_intro_form_problem`) or
        the recipient address is unsendable.
        """
        body = (request.POST.get("email_body") or "").strip()
        subject = (
            request.POST.get("subject") or ""
        ).strip() or PROCONNECTOR_INTRO_SUBJECT
        skip_reason = (request.POST.get("skip_reason") or "").strip()
        error = _intro_send_problem(pro, body, subject)
        if error:
            return self._render_record(
                request,
                pro,
                draft=body or request.POST.get("email_body", ""),
                subject=subject,
                skip_reason=skip_reason,
                error=error,
                status=400,
            )
        return body, subject, skip_reason

    def _handle_send_test(self, request, pro: InterestedProfessional) -> HttpResponse:
        """Send a TEST-marked preview of the draft to the staff-supplied address.

        Runs the same form validation as a real send (so a draft that previews
        cleanly is exactly one that can be sent) but gates on the *test*
        address being sendable -- the professional is not emailed -- and never
        writes to the record: no claim, no attempted/sent/body updates, so the
        intro stays unsent and remains in the queue. Success re-renders the
        same record (edits preserved) rather than advancing.
        """
        body = (request.POST.get("email_body") or "").strip()
        subject = (
            request.POST.get("subject") or ""
        ).strip() or PROCONNECTOR_INTRO_SUBJECT
        skip_reason = (request.POST.get("skip_reason") or "").strip()
        test_email = (request.POST.get("test_email") or "").strip()
        error = self._intro_form_problem(body, subject)
        if error is None:
            if not test_email:
                error = "Enter a test email address to send the test to."
            elif not is_sendable_email(test_email):
                error = f"{test_email} is not a sendable address; cannot send the test."
        if error:
            return self._render_record(
                request,
                pro,
                draft=body or request.POST.get("email_body", ""),
                subject=subject,
                skip_reason=skip_reason,
                error=error,
                status=400,
            )
        try:
            send_proconnector_test_email(
                pro, subject=subject, body=body, test_email=test_email
            )
        except Exception as e:
            logger.opt(exception=True).error(
                f"Failed to send pro-connector TEST intro for "
                f"InterestedProfessional {pro.id} to "
                f"{mask_email_for_logging(test_email)}: "
                f"{describe_error_for_logging(e, test_email)}"
            )
            return self._render_record(
                request,
                pro,
                draft=body,
                subject=subject,
                skip_reason=skip_reason,
                error=(
                    "Failed to send the test email. The error has been logged; "
                    "please try again."
                ),
                status=500,
            )
        logger.info(
            f"Staff user {request.user.username} sent pro-connector TEST intro for "
            f"InterestedProfessional {pro.id} ({mask_email_for_logging(pro.email)}) "
            f"to {mask_email_for_logging(test_email)}"
        )
        return self._render_record(
            request,
            pro,
            draft=body,
            subject=subject,
            skip_reason=skip_reason,
            notice=(
                f"Test email sent to {test_email}. Nothing was recorded on this "
                "record -- the real intro has NOT been sent."
            ),
        )


def _intro_send_problem(
    pro: InterestedProfessional, body: str, subject: str, *, new_signup: bool = False
) -> Optional[str]:
    """First problem blocking a *real* send/queue of the intro to ``pro``, or
    ``None``.

    The full pre-claim validation chain shared by every real-send path (the
    processing workflow's ``_validated_intro`` and the quick-intro view), so a
    rule added for one can never silently miss the other: the editable-field
    rules (:meth:`ProConnectorProcessView._intro_form_problem`), then the
    recipient being sendable, then the Cofactor CC configuration -- the latter
    because a misconfigured CC makes the send helpers raise, and checking
    before the record is claimed means staff see the actual reason and the
    record stays in the queue for a retry once the setting is fixed.
    ``new_signup`` also checks that the body mentions the Cofactor contact the
    new-signup version CCs (:func:`new_signup_body_problem`) and that contact's
    configuration.
    """
    problem = ProConnectorProcessView._intro_form_problem(body, subject)
    if problem is not None:
        return problem
    if not is_sendable_email(pro.email):
        return f"{pro.email} is not a sendable address; cannot send."
    if new_signup:
        problem = new_signup_body_problem(body)
        if problem is not None:
            return problem
    return intro_cc_problem(new_signup=new_signup)


class ProConnectorLetterView(View):
    """Print-friendly physical intro letter for an interested professional.

    A companion to :class:`ProConnectorProcessView`: for professionals worth
    reaching by mail in addition to email, this renders the Cofactor AI
    introduction as a physical business letter that staff open, print, and mail.
    It shares the email's call to action -- reach out to the professional
    contact address to schedule a demo or learn more -- just formatted as a
    letter. This view only renders the letter; it
    never claims, sends, or records anything on the professional's record, so it
    can be opened without affecting the processing queue.
    """

    template_name = "proconnector_letter.html"

    def get(self, request, pro_id: int) -> HttpResponse:
        pro = InterestedProfessional.objects.filter(pk=pro_id).first()
        if pro is None:
            # Bad / stale id (deleted record, hand-edited URL). Send staff back
            # to the processing page rather than 404 on a transient link.
            return redirect("proconnector_process")
        context = {
            # Browsers seed the print-to-PDF file name from the page title, so
            # this names the recipient and their organization; staff printing a
            # batch get distinguishable files instead of a stack of identical
            # ones.
            "title": build_letter_document_title(pro),
            "pro": pro,
            # The letter's blocks, laid out by the template so the printed page
            # paginates like a letter -- see build_intro_letter_blocks.
            "letter": build_intro_letter_blocks(pro),
            # Stripped here because a whitespace-only address is an absent one:
            # it must reach the guide lines, the way the address lookup on the
            # processing page already treats it (see build_address_search_link).
            "recipient_address": (pro.address or "").strip(),
            "contact_email": get_professional_cc_email(),
        }
        return render(request, self.template_name, context)


class ProConnectorQuickIntroView(View):
    """One-press Cofactor AI introduction for a specific interested professional.

    Linked (as a button) from the team notification email each new
    interested-professional signup sends: staff press it, land here behind the
    staff login, and confirm with a single press -- the intro email is drafted
    automatically (AI-personalized, falling back to the approved new-signup
    email) and sent and recorded like a send from the full processing workflow
    (:class:`ProConnectorProcessView`). Unlike that workflow, which re-engages
    the signup backlog without involving Cofactor AI, this is the new-signup
    version: it says "Let me introduce you to" the named Cofactor AI contact
    and CCs them (``new_signup=True`` throughout). The GET only previews the
    draft; the send itself is a POST, so mail scanners prefetching the email's
    links can never trigger an introduction.

    The same eligibility rules as the processing queue apply (see
    :func:`quick_intro_block_reason`): an already-sent/queued/skipped record,
    an unsubscribed professional, or a filtered test/spam signup gets a status
    page instead of a send button, so the email link can't bypass the queue.
    """

    template_name = "proconnector_quick_intro.html"

    def _render(
        self,
        request,
        pro: InterestedProfessional,
        *,
        draft: Optional[str] = None,
        error: Optional[str] = None,
        notice: Optional[str] = None,
        status: int = 200,
    ) -> HttpResponse:
        """Render the quick-intro page for ``pro``.

        The AI draft is only generated when the record is actually sendable
        (no block reason) and no ``draft`` was supplied -- re-renders after an
        error preserve the posted body, and blocked records (including
        just-sent ones) show their stored state instead of paying for a fresh
        draft.
        """
        block_reason = quick_intro_block_reason(pro)
        # Off: show why instead of the form, and skip the model call.
        intro_off = get_cofactor_intro_contact() is None
        if draft is None and block_reason is None and not intro_off:
            draft = generate_intro_email(pro, new_signup=True)
        context = {
            "title": "Quick Cofactor AI Introduction",
            "pro": pro,
            "block_reason": block_reason,
            "intro_off": NEW_SIGNUP_INTRO_OFF if intro_off else None,
            "email_body": draft,
            "subject": PROCONNECTOR_INTRO_SUBJECT,
            "cc_emails": new_signup_intro_cc_recipients(),
            "cofactor_cc_problem": intro_cc_problem(new_signup=True),
            "error": error,
            "notice": notice,
            "send_window_hint": describe_send_window(pro.phone_number),
        }
        return render(request, self.template_name, context, status=status)

    def get(self, request, pro_id: int) -> HttpResponse:
        pro = InterestedProfessional.objects.filter(pk=pro_id).first()
        if pro is None:
            # Bad / stale id (deleted record, hand-edited URL). Send staff to
            # the processing queue rather than 404 on a link from an email.
            return redirect("proconnector_process")
        return self._render(request, pro)

    def post(self, request, pro_id: int) -> HttpResponse:
        pro = InterestedProfessional.objects.filter(pk=pro_id).first()
        if pro is None:
            return redirect("proconnector_process")
        action = request.POST.get("action")
        body = (request.POST.get("email_body") or "").strip()
        dispatch = _intro_action_dispatch()
        if action not in dispatch:
            # No default action: a POST that lost the submit button's value (a
            # scripted form.submit(), a mangled resubmission) must fail safe,
            # never fall through to an irreversible send.
            return self._render(
                request, pro, draft=body, error="Unknown action.", status=400
            )
        if quick_intro_block_reason(pro) is not None:
            # Already handled (double press, another session, an unsubscribe)
            # or filtered; the render shows the reason instead of a button.
            # claim_email_for_send below re-checks atomically -- this is UX.
            return self._render(request, pro)
        # The previewed draft round-trips through the (editable) form, so what
        # was shown (or hand-edited) is exactly what is sent. An empty body is
        # rejected like the full workflow's -- never auto-drafted -- so content
        # nobody reviewed can never go out.
        subject = PROCONNECTOR_INTRO_SUBJECT
        error = _intro_send_problem(pro, body, subject, new_signup=True)
        if error:
            return self._render(request, pro, draft=body, error=error, status=400)

        deliver, mark, verb = dispatch[action]
        # Atomically claim the address (shared with the processing workflow) so
        # a double press here, or a concurrent send from the queue view, can
        # never double-introduce; losing the claim means someone else just
        # handled it.
        if claim_email_for_send(pro.email) == 0:
            # Re-fetch for the freshest state; the notice tells staff this
            # press did nothing even in the narrow race where the competing
            # send failed and released the claim (block reason gone again).
            pro = InterestedProfessional.objects.filter(pk=pro_id).first()
            if pro is None:
                return redirect("proconnector_process")
            return self._render(
                request,
                pro,
                draft=body,
                notice=(
                    "This press made no changes -- the record was just "
                    "handled in another session. Its current state is shown "
                    "below."
                ),
            )
        try:
            deliver(pro, subject=subject, body=body, new_signup=True)
        except Exception as e:
            logger.opt(exception=True).error(
                f"Failed to {action} quick pro-connector intro to "
                f"{mask_email_for_logging(pro.email)}: "
                f"{describe_error_for_logging(e, pro.email)}"
            )
            release_email_claim(pro.email)
            return self._render(
                request,
                pro,
                draft=body,
                error=(
                    f"Failed to {action} the email. The error has been "
                    "logged; please try again."
                ),
                status=500,
            )
        mark(pro.email, body)
        logger.info(
            f"Staff user {request.user.username} {verb} pro-connector intro to "
            f"InterestedProfessional {pro.id} ({mask_email_for_logging(pro.email)}) "
            "via the quick-intro flow"
        )
        staff = pro_signup_actions.staff_display_name(request.user)
        pro_signup_actions.post_to_signup_thread(
            pro,
            (
                f"{staff} sent the Cofactor AI introduction to {pro.email}."
                if action == "send"
                else (
                    f"{staff} queued the Cofactor AI introduction to {pro.email} "
                    "to send during their likely business hours."
                )
            ),
        )
        # Re-fetch rather than refresh_from_db(): a concurrent delete of the
        # record must not 500 after an email that already went out.
        pro = InterestedProfessional.objects.filter(pk=pro_id).first()
        if pro is None:
            return redirect("proconnector_process")
        notice = (
            f"Introduction sent to {pro.email}."
            if action == "send"
            else (
                f"Introduction queued to send to {pro.email} during their "
                "likely business hours."
            )
        )
        return self._render(request, pro, notice=notice)


class ProSignupActionView(View):
    """One staff action on a new professional signup: thank them, or block.

    Linked (as buttons) from the team notification each new signup sends,
    beside the Cofactor AI introduction (:class:`ProConnectorQuickIntroView`).
    The GET shows the signup and a confirm button; the action itself is a
    POST, so a mail scanner prefetching the email's links can never send a
    thank-you or block anyone. A done action replies to the notification's
    thread so the other admins on the inbox know (see pro_signup_actions.py).
    """

    template_name = "pro_signup_action.html"

    TITLES = {
        pro_signup_actions.THANKYOU: "Send the thank-you email",
        pro_signup_actions.BLOCK: "Block this address",
    }

    def _render(
        self,
        request,
        pro: InterestedProfessional,
        action: str,
        *,
        notice: Optional[str] = None,
        error: Optional[str] = None,
        status: int = 200,
    ) -> HttpResponse:
        context = {
            "title": self.TITLES[action],
            "pro": pro,
            "action": action,
            "block_reason": pro_signup_actions.action_block_reason(pro, action),
            "notice": notice,
            "error": error,
        }
        return render(request, self.template_name, context, status=status)

    def _load(self, pro_id: int, action: str) -> Optional[InterestedProfessional]:
        if action not in pro_signup_actions.ACTIONS:
            raise Http404("Unknown signup action")
        return InterestedProfessional.objects.filter(pk=pro_id).first()

    def get(self, request, pro_id: int, action: str) -> HttpResponse:
        pro = self._load(pro_id, action)
        if pro is None:
            # A stale link from an email (deleted record): the queue, not a 404.
            return redirect("proconnector_process")
        return self._render(request, pro, action)

    def post(self, request, pro_id: int, action: str) -> HttpResponse:
        pro = self._load(pro_id, action)
        if pro is None:
            return redirect("proconnector_process")
        if pro_signup_actions.action_block_reason(pro, action) is not None:
            # Already handled (double press, another admin); the page says why.
            return self._render(request, pro, action)
        staff = pro_signup_actions.staff_display_name(request.user)
        if action == pro_signup_actions.THANKYOU:
            if not pro_signup_actions.send_thankyou(pro):
                pro = InterestedProfessional.objects.filter(pk=pro_id).first()
                if pro is None:
                    # Deleted since it was loaded: nothing was sent.
                    return redirect("proconnector_process")
                if pro.thankyou_email_sent or pro.blocked or pro.unsubscribed:
                    # Lost the claim to a concurrent press; nothing was sent.
                    return self._render(request, pro, action)
                return self._render(
                    request,
                    pro,
                    action,
                    error=(
                        "The thank-you email failed to send. The error has "
                        "been logged; please try again."
                    ),
                    status=500,
                )
            note = f"{staff} sent the thank-you email to {pro.email}."
            notice = f"Thank-you email sent to {pro.email}."
        else:
            if not pro_signup_actions.block_address(pro):
                pro = InterestedProfessional.objects.filter(pk=pro_id).first()
                if pro is None:
                    return redirect("proconnector_process")
                return self._render(request, pro, action)
            note = (
                f"{staff} blocked {pro.email}. Nothing more will be sent to it, "
                "and later submissions from it will be dropped."
            )
            notice = f"{pro.email} is blocked."
        logger.info(
            f"Staff user {request.user.username} took pro signup action "
            f"{action!r} on InterestedProfessional {pro.id} "
            f"({mask_email_for_logging(pro.email)})"
        )
        pro_signup_actions.post_to_signup_thread(pro, note)
        # Re-fetch rather than refresh_from_db(): a concurrent delete of the
        # record must not 500 after an action that already happened.
        pro = InterestedProfessional.objects.filter(pk=pro_id).first()
        if pro is None:
            return redirect("proconnector_process")
        return self._render(request, pro, action, notice=notice)


class InsuranceCompanyNamesView(View):
    """Insurer names we could not match to one company, for staff to match to
    a company, add as a new one, or mark as not an insurer
    (insurance_company_names; ``normalize_insurance_companies`` fills it)."""

    template_name = "insurance_company_names.html"
    page_size = 25

    def get(self, request) -> HttpResponse:
        page = Paginator(
            insurance_company_names.waiting_names(), self.page_size
        ).get_page(request.GET.get("page"))
        decided = Paginator(
            insurance_company_names.decided_names().order_by("-decided_at", "pk"),
            self.page_size,
        ).get_page(request.GET.get("decided"))
        matcher = insurance_company_names.CompanyMatcher()
        return render(
            request,
            self.template_name,
            {
                "title": "Insurance Company Names",
                "page": page,
                "rows": [
                    {"entry": entry, "suggestions": matcher.suggestions(entry.name)}
                    for entry in page.object_list
                ],
                "companies": matcher.companies.values(),
                "decided": decided,
            },
        )

    def post(self, request) -> HttpResponse:
        try:
            done = self._act(request)
        except insurance_company_names.NameDecisionError as e:
            messages.error(request, str(e))
        else:
            messages.success(request, done)
        return redirect(request.get_full_path())

    @staticmethod
    def _act(request) -> str:
        """Do what the form asks and say what was done. Logs who did it and to
        which row, never the name, which a person typed."""
        refused = insurance_company_names.NameDecisionError
        action = request.POST.get("action")
        actor = request.user.get_username()
        try:
            entry_id = int(request.POST.get("entry", ""))
        except ValueError:
            raise refused("Pick a name first.")

        if action == "match":
            company_id = request.POST.get("company", "")
            company = (
                InsuranceCompany.objects.filter(pk=company_id).first()
                if company_id.isdecimal()
                else None
            )
            if company is None:
                raise refused("Choose a company to match the name to.")
            linked = insurance_company_names.match_to_company(entry_id, company, actor)
            done = f"Matched to {company.name}; {linked} row(s) linked."
        elif action == "add":
            form = NewInsuranceCompanyForm(request.POST)
            if not form.is_valid():
                raise refused(
                    "The company was not added. "
                    + " ".join(
                        f"{form.fields[field].label}: {' '.join(map(str, errors))}"
                        for field, errors in form.errors.items()
                    )
                )
            company, linked = insurance_company_names.add_company(
                entry_id, actor, **form.cleaned_data
            )
            done = f"Added {company.name}; {linked} row(s) linked."
        elif action == "ignore":
            insurance_company_names.ignore_name(entry_id, actor)
            done = "Marked as not an insurer."
        elif action == "undo":
            unlinked = insurance_company_names.undo_decision(
                entry_id, request.POST.get("decided_at", "")
            )
            done = f"Decision undone; {unlinked} row(s) unlinked."
        else:
            raise refused("Unknown action.")
        logger.info(f"Staff user {actor}: insurer name {entry_id}, {action}")
        return done


class SubscriberCleanupView(View):
    """Staff review queue for junk / suspicious mailing list subscribers.

    Our signup forms are open, so the list collects bot submissions (URLs in the
    name field), unmailable addresses, and case-variant duplicates of the same
    mailbox. This page shows every flagged row with the reasons it was flagged,
    and offers three actions:

      * delete the checked rows,
      * keep the checked rows (marks them reviewed so they stop showing up), or
      * delete every row carrying an auto-cleanable reason (needs the confirm box).

    Only unambiguous junk is auto-cleanable; review-only signals (spam TLD, role
    account, alias duplicate, ...) are never part of the bulk delete. The
    analysis is shared with ``python manage.py cleanup_subscribers``.

    Lead tables (chat leads, demo requests, interested professionals) are scanned
    too when asked, but strictly read-only -- those rows belong to other flows.
    """

    template_name = "subscriber_cleanup.html"
    page_size = 100

    def get(self, request) -> HttpResponse:
        return self._render(request)

    def post(self, request) -> HttpResponse:
        action = request.POST.get("action")
        actor = getattr(request.user, "username", "") or ""

        if action in ("delete_selected", "keep_selected"):
            # Act only on rows the queue is showing right now: a stale tab or a
            # crafted request must not delete or hide a clean subscriber, or a
            # row someone else already reviewed.
            queue = {
                f.record.pk for f in subscriber_hygiene.scan_subscribers().findings
            }
            selected = [pk for pk in self._selected_ids(request) if pk in queue]
            if not selected:
                return self._render(
                    request, error="No subscribers in the queue were selected."
                )
            if action == "delete_selected":
                # whole_addresses_only: deleting one copy of an address while
                # another stays would kill the unsubscribe link mailed from the
                # deleted copy; tick every copy to remove an address.
                deleted = subscriber_hygiene.delete_subscribers(
                    selected,
                    actor=actor,
                    unreviewed_only=True,
                    whole_addresses_only=True,
                )
                logger.info(
                    f"Staff user {actor} deleted {deleted} mailing list "
                    "subscriber(s) from the cleanup queue"
                )
                messages.success(request, self._deleted_message(deleted, len(selected)))
            else:
                kept = subscriber_hygiene.mark_subscribers_reviewed(
                    selected, actor=actor
                )
                messages.success(
                    request,
                    f"Marked {kept} subscriber(s) as reviewed; they will stay.",
                )
            return redirect(request.get_full_path())

        if action == "delete_auto":
            if request.POST.get("confirm") != "yes":
                return self._render(
                    request,
                    error="Check the confirmation box to delete every "
                    "auto-cleanable row.",
                )
            # Re-scan rather than trusting ids from the form: the page may be
            # stale, and this action is a bulk delete. unreviewed_only re-checks
            # at delete time, so a row kept in another tab since the scan stays.
            result = subscriber_hygiene.scan_subscribers()
            ids = [f.record.pk for f in result.auto_cleanable_findings]
            # whole_addresses_only re-checks the address groups at delete time,
            # so a clean signup that landed after the scan still holds back the
            # junk copy of its address.
            deleted = subscriber_hygiene.delete_subscribers(
                ids, actor=actor, unreviewed_only=True, whole_addresses_only=True
            )
            logger.info(
                f"Staff user {actor} bulk-deleted {deleted} auto-cleanable "
                "mailing list subscriber(s)"
            )
            messages.success(request, self._deleted_message(deleted, len(ids)))
            # Redirect so a refresh re-runs the GET, not the bulk delete.
            return redirect(request.get_full_path())

        return self._render(request, error=f"Unknown action: {action}", status=400)

    @staticmethod
    def _deleted_message(deleted: int, requested: int) -> str:
        message = f"Deleted {deleted} subscriber(s)."
        skipped = requested - deleted
        if skipped > 0:
            message += (
                f" Kept {skipped}: reviewed since the page loaded, or another "
                "copy of the same address stays (tick every copy to remove an "
                "address)."
            )
        return message

    @staticmethod
    def _selected_ids(request) -> List[int]:
        ids = []
        for raw in request.POST.getlist("subscriber_id"):
            try:
                ids.append(int(raw))
            except (TypeError, ValueError):
                continue
        return ids

    def _render(
        self,
        request,
        *,
        error: Optional[str] = None,
        status: int = 200,
    ) -> HttpResponse:
        include_leads = request.GET.get("include_leads") == "1"
        result = subscriber_hygiene.scan_subscribers()
        # Auto-cleanable rows first so the deletable junk is what staff sees on
        # page one, then oldest-first within each bucket.
        findings = sorted(
            result.findings, key=lambda f: (not f.auto_cleanable, f.record.pk)
        )
        try:
            page_number = max(1, int(request.GET.get("page", 1)))
        except (TypeError, ValueError):
            page_number = 1
        total_pages = max(1, -(-len(findings) // self.page_size))
        # Clamp: deleting the last rows of the last page leaves ?page=N past
        # the end, which would show an empty page with no way back.
        page_number = min(page_number, total_pages)
        start = (page_number - 1) * self.page_size
        page = findings[start : start + self.page_size]

        context: Dict[str, Any] = {
            "title": "Subscriber Cleanup",
            "error": error,
            "scanned": result.scanned,
            "flagged_count": result.flagged_count,
            "auto_cleanable_count": len(result.auto_cleanable_findings),
            "summary": [
                {
                    "code": code,
                    "label": subscriber_hygiene.REASONS[code].label,
                    "description": subscriber_hygiene.REASONS[code].description,
                    "auto_cleanable": subscriber_hygiene.REASONS[code].auto_cleanable,
                    "count": count,
                }
                for code, count in result.counts_by_code().items()
            ],
            "rows": [
                {
                    "id": f.record.pk,
                    "email": f.record.email,
                    "name": f.record.name,
                    "phone": f.record.phone,
                    "comments": f.record.comments,
                    "signup_date": f.record.created,
                    "auto_cleanable": f.auto_cleanable,
                    "bulk_hold": f.bulk_hold,
                    "reasons": [
                        {
                            "code": code,
                            "label": subscriber_hygiene.REASONS[code].label,
                            "detail": f.details.get(code, ""),
                            "auto_cleanable": code
                            in subscriber_hygiene.AUTO_CLEANABLE_CODES,
                        }
                        for code in f.codes
                    ],
                }
                for f in page
            ],
            "page_number": page_number,
            "total_pages": total_pages,
            "include_leads": include_leads,
            "lead_results": self._lead_results() if include_leads else [],
        }
        return render(request, self.template_name, context, status=status)

    @staticmethod
    def _lead_results() -> List[Dict[str, Any]]:
        """Summaries of the read-only lead-table scans, or [] if they fail.

        The lead tables are an optional extra on this page; a failure scanning
        them must not take down the subscriber queue staff came here for.
        """
        try:
            return [
                {
                    "source": other.source,
                    "scanned": other.scanned,
                    "flagged": other.flagged_count,
                    "counts": [
                        {
                            "code": code,
                            "label": subscriber_hygiene.REASONS[code].label,
                            "count": count,
                        }
                        for code, count in other.counts_by_code().items()
                    ],
                }
                for other in subscriber_hygiene.scan_other_contact_tables()
            ]
        except Exception:
            logger.opt(exception=True).error(
                "Subscriber cleanup: lead-table scan failed"
            )
            return []


class _CSVEcho:
    """A file-like object that returns each written row, for CSV streaming."""

    def write(self, value: str) -> str:
        return value


def _csv_safe(value: Any) -> str:
    """Neutralize CSV formula injection in user-controlled fields.

    Spreadsheet apps (Excel/Sheets) interpret a cell beginning with =, +, -, or
    @ as a formula. They also trim leading whitespace/control characters first,
    so a payload like " =1+1" or "\\n=..." must be caught by its first
    *non-whitespace* character rather than its literal first character. Several
    exported fields come from the public, unauthenticated signup form, so prefix
    any such value with a single quote to force it to render as text. ``None``
    becomes an empty cell.
    """
    if value is None:
        return ""
    text = str(value)
    if text.lstrip()[:1] in ("=", "+", "-", "@"):
        return "'" + text
    return text


class ProConnectorExtractCSVView(View):
    """Staff CSV export of interested professionals, excluding test/spam signups.

    Dumps the info we have on each (non-filtered) interested professional --
    including pro-connector processing state -- streamed as CSV. The same
    test/spam filter used by the processing queue (testing@, .ru/.ua, names
    containing a URL) is applied here.
    """

    columns = [
        "id",
        "name",
        "email",
        "business_name",
        "phone_number",
        "address",
        "job_title_or_provider_type",
        "most_common_denial",
        "comments",
        "paid",
        "clicked_for_paid",
        "signup_date",
        "mod_date",
        "proconnector_attempted",
        "proconnector_sent_at",
        "proconnector_skipped",
        "proconnector_skip_reason",
        "unsubscribed",
        "unsubscribed_at",
    ]

    def get(self, request) -> StreamingHttpResponse:
        qs = non_spam_interested_professionals().order_by("signup_date", "id")
        writer = csv.writer(_CSVEcho())

        def rows():
            yield writer.writerow(self.columns)
            for pro in qs.iterator():
                yield writer.writerow(
                    [_csv_safe(getattr(pro, column)) for column in self.columns]
                )

        response = StreamingHttpResponse(rows(), content_type="text/csv")
        response["Content-Disposition"] = (
            'attachment; filename="interested_professionals.csv"'
        )
        return response


def _temporal_ui_request(method: str, url: str, **kwargs: Any) -> requests.Response:
    """Single seam for the proxy's upstream call (patched in tests)."""
    return requests.request(method, url, **kwargs)


class TemporalUIProxyView(View):
    """Staff-only, read-only reverse proxy for the Temporal Web UI.

    The Temporal UI is a ClusterIP service with no auth of its own, so it is
    never exposed directly. This view serves it under ``/timbit/temporal/``
    behind the same staff login as the rest of the dashboard, forwarding only
    GET/HEAD to a fixed in-cluster upstream (``settings.TEMPORAL_UI_UPSTREAM``).

    The UI runs with ``TEMPORAL_UI_PUBLIC_PATH=/timbit/temporal`` so its assets
    and API calls come back through this view, and with
    ``TEMPORAL_DISABLE_WRITE_ACTIONS`` so nothing state-changing is offered.
    GET-only means that, even with no CSRF check on the proxied paths, no
    workflow action can pass through here.
    """

    http_method_names = ["get", "head"]
    PUBLIC_PATH = "/timbit/temporal"
    # Response headers worth passing back; everything else (hop-by-hop,
    # content-length, content-encoding) is dropped since we re-stream.
    PASS_HEADERS = ("Cache-Control", "ETag", "Last-Modified", "Content-Disposition")

    def get(self, request, path: str = "") -> HttpResponseBase:
        return self._proxy(request, path)

    def head(self, request, path: str = "") -> HttpResponseBase:
        return self._proxy(request, path)

    def _proxy(self, request, path: str) -> HttpResponseBase:
        from django.conf import settings

        if request.path.rstrip("/") == self.PUBLIC_PATH and not request.path.endswith(
            "/"
        ):
            return redirect(self.PUBLIC_PATH + "/")
        if ".." in path.split("/") or path.startswith("/"):
            return HttpResponse("bad path", status=400, content_type="text/plain")

        upstream = getattr(
            settings, "TEMPORAL_UI_UPSTREAM", "http://temporal-web:8080"
        ).rstrip("/")
        url = f"{upstream}{self.PUBLIC_PATH}/{path}"
        if request.META.get("QUERY_STRING"):
            url = f"{url}?{request.META['QUERY_STRING']}"

        headers = {"Accept-Encoding": "identity"}
        for name in ("Accept", "Accept-Language", "If-None-Match", "If-Modified-Since"):
            value = request.headers.get(name)
            if value:
                headers[name] = value

        try:
            upstream_resp = _temporal_ui_request(
                request.method,
                url,
                headers=headers,
                stream=True,
                timeout=(3, 30),
                allow_redirects=False,
            )
        except requests.RequestException as e:
            logger.warning(f"Temporal UI upstream unreachable: {e}")
            return HttpResponse(
                "Temporal UI is not reachable from the web pod right now.",
                status=502,
                content_type="text/plain",
            )

        def stream():
            # Close the upstream response even if the client stops reading
            # partway: Django closes this generator on response close, which
            # runs the finally, so a pooled requests connection is never
            # left behind.
            try:
                yield from upstream_resp.iter_content(chunk_size=64 * 1024)
            finally:
                upstream_resp.close()

        response = StreamingHttpResponse(
            stream(),
            status=upstream_resp.status_code,
            content_type=upstream_resp.headers.get(
                "Content-Type", "application/octet-stream"
            ),
        )
        for name in self.PASS_HEADERS:
            if name in upstream_resp.headers:
                response[name] = upstream_resp.headers[name]
        location = upstream_resp.headers.get("Location")
        if location:
            # Keep redirects on our side of the proxy.
            response["Location"] = (
                location[len(upstream) :] if location.startswith(upstream) else location
            )
        return response


# ---------------------------------------------------------------------------
# Letter review (letter_review.py): staff label eval appeal letters, blind.
#
# Every page below is scoped to the signed-in reader. A reader reaches only
# the items assigned to them and only their own labels; anyone else, staff
# included, gets a 404 that looks the same as a packet that is not there. No
# page shows another reader's label, which other readers share a letter, a
# model name or a score (the packet carries none of those), and the pages
# address a letter by a random slug, never the eval repo's key. Labels leave
# through the superuser-only export, which stays shut to a superuser who
# reads the packet until every reader is done, or the letter_review_export
# command. Sentry never sees these pages' verdicts or notes
# (sentry_filters.py, LETTER_REVIEW_PATH_PREFIX), and neither does the ADMINS
# error email: every view here is marked sensitive_variables(), so a report
# blanks its frame and every frame under it, where letters, prompts and marks
# sit (letter_review.py marks its helpers the same way).
# ---------------------------------------------------------------------------


@method_decorator(never_cache, name="dispatch")
@method_decorator(sensitive_variables(), name="dispatch")
class LetterReviewIndexView(View):
    """The packets the signed-in staff member reads, with their own progress.

    A packet they do not read shows its name and how many letters it holds,
    and nothing else.
    """

    def get(self, request) -> HttpResponse:
        mine = {
            reader.packet_id: reader
            for reader in LetterReviewReader.objects.filter(user=request.user)
        }
        reading = []
        others = []
        superuser = request.user.is_superuser
        for packet in LetterReviewPacket.objects.order_by("-created_at", "-id"):
            reader = mine.get(packet.pk)
            if reader is None:
                total = LetterReviewItem.objects.filter(packet=packet).count()
                others.append({"packet": packet, "total": total})
                continue
            labeled, assigned = letter_review.progress(reader)
            reading.append(
                {
                    "packet": packet,
                    "labeled": labeled,
                    "assigned": assigned,
                    "started": labeled > 0,
                    "finished": assigned > 0 and labeled >= assigned,
                    # The export holds the other readers' labels too, so on a
                    # packet a superuser reads it waits for everyone.
                    "can_export": letter_review.export_open_to(request.user, packet),
                }
            )
        return render(
            request,
            "letter_review_index.html",
            {
                "reading": reading,
                "others": others,
                "superuser": superuser,
            },
        )


@method_decorator(never_cache, name="dispatch")
@method_decorator(sensitive_variables(), name="dispatch")
class LetterReviewNextView(View):
    """Send the reader to their first unlabeled letter, or to the done page."""

    def get(self, request, packet_id: int) -> HttpResponse:
        reader = letter_review.reader_or_404(packet_id, request.user)
        item = letter_review.next_unlabeled(reader)
        if item is None:
            return redirect("letter_review_done", packet_id=packet_id)
        return redirect("letter_review_item", packet_id=packet_id, slug=item.slug)


@method_decorator(never_cache, name="dispatch")
@method_decorator(sensitive_variables(), name="dispatch")
class LetterReviewMineView(View):
    """The reader's own letters by number, each with their own mark or none.

    The way back to any earlier letter in one click. It reads only this
    reader's labels, so it is as blind as the letter pages.
    """

    def get(self, request, packet_id: int) -> HttpResponse:
        reader = letter_review.reader_or_404(packet_id, request.user)
        letters = letter_review.reader_letters(reader)
        labeled = sum(1 for letter in letters if letter["done"])
        return render(
            request,
            "letter_review_mine.html",
            {
                "packet": reader.packet,
                "letters": letters,
                "labeled": labeled,
                "assigned": len(letters),
            },
        )


@method_decorator(never_cache, name="dispatch")
@method_decorator(sensitive_variables(), name="dispatch")
class LetterReviewDoneView(View):
    """Where a reader lands once every letter assigned to them has a label."""

    def get(self, request, packet_id: int) -> HttpResponse:
        reader = letter_review.reader_or_404(packet_id, request.user)
        labeled, assigned = letter_review.progress(reader)
        return render(
            request,
            "letter_review_done.html",
            {
                "packet": reader.packet,
                "labeled": labeled,
                "assigned": assigned,
                "remaining": assigned - labeled,
            },
        )


@method_decorator(never_cache, name="dispatch")
# A reader's marks and note never go into an error report: the ADMINS email
# masks them in the POST and blanks every frame's variables, where the note
# and the letter's text would otherwise sit.
@method_decorator(
    sensitive_post_parameters("verdict", "note", *letter_review.ANSWER_FIELDS),
    name="dispatch",
)
@method_decorator(sensitive_variables(), name="dispatch")
class LetterReviewItemView(View):
    """One letter, the input its writer saw, the rule, and the reader's label.

    GET shows the reader's own label pre-filled when there is one. POST saves
    it (one label per reader per letter, so a second save changes the first)
    and moves on to the reader's next unlabeled letter after this one, or to
    the next-letter redirect when none is left after it. It never lands on a
    letter already labeled, where an old mark would sit pre-checked.

    A verdict packet takes one of three verdicts. A binary packet takes yes
    or no to each question, with reading aids (letter_review_item_binary.html)
    and a break page after every BREAK_EVERY letters a reader finishes.
    """

    template_name = "letter_review_item.html"
    binary_template_name = "letter_review_item_binary.html"

    @staticmethod
    def _binary(reader: LetterReviewReader) -> bool:
        return reader.packet.form == "binary"

    @classmethod
    def _form(cls, reader: LetterReviewReader, data: Any = None, label: Any = None):
        if cls._binary(reader):
            initial: Dict[str, Any] = {}
            if label is not None:
                initial = {
                    field: {True: "yes", False: "no"}.get(getattr(label, field), "")
                    for field in letter_review.ANSWER_FIELDS
                }
                initial["note"] = label.note
            return core_forms.LetterReviewAnswersForm(data, initial=initial)
        initial = {"verdict": label.verdict, "note": label.note} if label else {}
        return core_forms.LetterReviewLabelForm(data, initial=initial)

    def _render(
        self,
        request,
        reader: LetterReviewReader,
        item: LetterReviewItem,
        form: Any,
        saved: Optional[LetterReviewLabel],
        *,
        status: int = 200,
    ) -> HttpResponse:
        place, previous_slug, next_slug = letter_review.neighbours(reader, item)
        labeled, assigned = letter_review.progress(reader)
        context: Dict[str, Any] = {
            "packet": reader.packet,
            "item": item,
            "form": form,
            "note": form["note"].value() or "",
            "note_max": letter_review.NOTE_MAX,
            "place": place,
            "assigned": assigned,
            "labeled": labeled,
            "previous_slug": previous_slug,
            "next_slug": next_slug,
            "frozen": letter_review.labels_frozen(reader.packet),
        }
        if not self._binary(reader):
            context.update(
                {
                    "selected": form["verdict"].value(),
                    "saved_label": saved.get_verdict_display() if saved else None,
                    "verdicts": letter_review.verdict_choices(),
                }
            )
            return render(request, self.template_name, context, status=status)
        context.update(
            {
                # Reading options are remembered per reader, in their browser.
                "reader_key": request.user.pk,
                "saved": saved is not None,
                "questions": [
                    {
                        "field": q.field,
                        "text": q.text,
                        "help": q.help,
                        "required": q.required,
                        "value": form[q.field].value() or "",
                    }
                    for q in letter_review.QUESTIONS
                ],
                "paragraphs": letter_review_highlight.paragraphs(
                    item.letter, item.prompt
                ),
                "highlight_rules": letter_review_highlight.RULES,
                "break_every": letter_review.BREAK_EVERY,
                "until_break": letter_review.BREAK_EVERY
                - labeled % letter_review.BREAK_EVERY,
            }
        )
        return render(request, self.binary_template_name, context, status=status)

    def get(self, request, packet_id: int, slug: str) -> HttpResponse:
        reader = letter_review.reader_or_404(packet_id, request.user)
        item = letter_review.item_or_404(reader, slug)
        label = letter_review.own_label(reader, item)
        return self._render(
            request, reader, item, self._form(reader, label=label), label
        )

    def _final(self, request, reader, item) -> HttpResponse:
        # Every reader is done: the marks are final as given.
        saved = letter_review.own_label(reader, item)
        form = self._form(reader, label=saved)
        return self._render(request, reader, item, form, saved, status=409)

    def post(self, request, packet_id: int, slug: str) -> HttpResponse:
        reader = letter_review.reader_or_404(packet_id, request.user)
        item = letter_review.item_or_404(reader, slug)
        if letter_review.labels_frozen(reader.packet):
            return self._final(request, reader, item)
        form = self._form(reader, data=request.POST)
        if not form.is_valid():
            saved = letter_review.own_label(reader, item)
            return self._render(request, reader, item, form, saved, status=400)
        binary = self._binary(reader)
        was_done = binary and letter_review.label_done(reader, item)
        try:
            if binary:
                letter_review.save_answers(
                    reader, item, form.answers(), form.cleaned_data["note"]
                )
            else:
                letter_review.save_label(
                    reader,
                    item,
                    form.cleaned_data["verdict"],
                    form.cleaned_data["note"],
                )
        except LetterReviewLabelsFrozen:
            # The last reader finished between the check above and this save.
            return self._final(request, reader, item)
        # The marks stay out of the log: the review is blind, and staff read
        # these logs. So does the eval key, which could name the writer.
        logger.info(
            f"Staff {request.user} saved a letter review label "
            f"(packet {packet_id}, item {item.pk})"
        )
        if binary and not was_done:
            labeled, assigned = letter_review.progress(reader)
            if labeled < assigned and labeled % letter_review.BREAK_EVERY == 0:
                # The break goes on from this letter, as a save would.
                url = reverse("letter_review_break", args=[packet_id])
                return redirect(f"{url}?{urlencode({'after': item.slug})}")
        following = letter_review.next_unlabeled_after(reader, item)
        if following is not None:
            return redirect(
                "letter_review_item", packet_id=packet_id, slug=following.slug
            )
        return redirect("letter_review_next", packet_id=packet_id)


@method_decorator(never_cache, name="dispatch")
@method_decorator(sensitive_variables(), name="dispatch")
class LetterReviewBreakView(View):
    """A short pause after every BREAK_EVERY letters a reader finishes, with
    their progress and the way on to their next letter."""

    def get(self, request, packet_id: int) -> HttpResponse:
        reader = letter_review.reader_or_404(packet_id, request.user)
        labeled, assigned = letter_review.progress(reader)
        # The letter just saved, if it is one of this reader's: go on from
        # there, not back to an earlier one they skipped.
        after = (
            letter_review.items_for(reader)
            .filter(slug=request.GET.get("after", ""))
            .first()
        )
        following = letter_review.next_unlabeled_after(reader, after) if after else None
        return render(
            request,
            "letter_review_break.html",
            {
                "packet": reader.packet,
                "labeled": labeled,
                "assigned": assigned,
                "break_every": letter_review.BREAK_EVERY,
                "following": following,
            },
        )


@method_decorator(never_cache, name="dispatch")
@method_decorator(sensitive_variables(), name="dispatch")
class LetterReviewExportView(View):
    """Download a packet's labels JSON. Superusers only.

    Every reader's labels are in it, so a superuser who is also a reader on
    the packet is refused until every reader has finished: until then it
    would show them the other reader's marks on the letters they share.
    """

    def get(self, request, packet_id: int) -> HttpResponse:
        if not request.user.is_superuser:
            return HttpResponseForbidden(
                "Only a superuser can export letter review labels."
            )
        packet = LetterReviewPacket.objects.filter(pk=packet_id).first()
        if packet is None:
            raise Http404("No such letter review")
        if not letter_review.export_open_to(request.user, packet):
            return HttpResponseForbidden(
                "You read this packet, and the labels hold every reader's "
                "marks, so they open once every reader has finished."
            )
        body = json.dumps(letter_review.export_labels(packet), indent=2) + "\n"
        response = HttpResponse(body, content_type="application/json")
        response["Content-Disposition"] = (
            f'attachment; filename="{letter_review.export_filename(packet)}"'
        )
        logger.info(
            f"Staff {request.user} exported letter review labels for packet "
            f"{packet.pk}"
        )
        return response
