import html
import base64
import hashlib
import hmac
import json
import math
import os
import random
import re
import collections
import functools
import secrets
import time
import typing
from datetime import date, datetime, time as dt_time, timedelta
from typing import TypedDict
from urllib.parse import quote, urlencode
from zoneinfo import ZoneInfo

from django import forms
from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.contrib.staticfiles.storage import staticfiles_storage
from django.core.exceptions import ImproperlyConfigured
from django.db import transaction
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseBase,
    HttpResponseForbidden,
    HttpResponseNotAllowed,
    HttpResponseRedirect,
    JsonResponse,
)
from django.shortcuts import get_object_or_404, redirect, render
from django.template.response import SimpleTemplateResponse
from django.template import loader
from django.urls import reverse
from django.utils.functional import cached_property
from django.utils.decorators import classonlymethod, method_decorator
from django.utils.safestring import mark_safe
from django.views import View, generic
from django.utils.cache import get_max_age, patch_cache_control
from django.utils.http import http_date
from django.views.decorators.cache import cache_control, cache_page
from django.views.decorators.clickjacking import xframe_options_exempt
from django.views.decorators.csrf import csrf_exempt, ensure_csrf_cookie
from django.views.decorators.http import require_http_methods
from django.views.generic.base import TemplateView
from django.utils import timezone
from django.views.generic.edit import FormView

import stripe
from django_encrypted_filefield.crypt import Cryptographer
from loguru import logger
from PIL import Image

from fighthealthinsurance import (
    insurance_company_names,
    agent_docs,
    assistant_handoff_views,
    blog,
    upload_limits,
    upload_rate_limit,
    common_view_logic,
    consent,
    intake_resume,
    shared_plan_documents,
)
from fighthealthinsurance import forms as core_forms, models
from fighthealthinsurance.form_utils import (
    YES_NO_STORED,
    YesNoNotSureField,
    append_help_text,
    from_your_letter_hint,
    yes_no_answer,
)
from fighthealthinsurance.denial_context import health_history_digest
from fighthealthinsurance.denial_history_consent import history_may_be_used
from fighthealthinsurance.structured_data import render_json_ld
from fighthealthinsurance.chat_forms import (
    SCAN_MESSAGE,
    PlanDocumentsReminderForm,
    SharePlanDocumentsForm,
    UnderstandPolicyForm,
    UserConsentForm,
)
from fighthealthinsurance.denial_context import (
    GENERATED_QUESTION_PREFIX,
    load_qa,
    merge_qa,
    qa_key_for_question,
    question_text_for_field,
)
from fighthealthinsurance.helpers.data_helpers import RemoveDataHelper
from fighthealthinsurance.helpers.stripe_helpers import StripeWebhookHelper
from fhi_users.fight_paperwork import (
    PROFESSIONAL_SUBSCRIPTION_PAYMENT_TYPE,
    UNAVAILABLE_MESSAGE,
    fight_paperwork_enabled,
    stripe_event_payment_type,
    unavailable_response,
)
from fighthealthinsurance.log_redaction import session_key_prefix_for_log
from fighthealthinsurance.ml import denial_triage, llm_usage
from fighthealthinsurance.pro_signups import record_professional_submission
from fighthealthinsurance.media_references import (
    MEDIA_REFERENCES,
    SOCIAL_MEDIA_REFERENCES,
)
from fighthealthinsurance.models import (
    DeleteToken,
    PolicyDocument,
    UsedDeleteToken,
    StripeRecoveryInfo,
)
from fighthealthinsurance.email_utils import is_blocked_email
from fighthealthinsurance.static_data import read_static_text
from fighthealthinsurance.utils import (
    avoiding_the_bills_page_enabled,
    denial_watch_page_enabled,
    is_valid_denial_id,
    ai_assistants_page_enabled,
    medicaid_eligibility_page_enabled,
    build_fallback_email,
    describe_error_for_logging,
    mask_email_for_logging,
)


def _handle_mailing_list_subscribe(form: forms.Form, source_page: str) -> None:
    """Subscribe user to mailing list if opted in. Swallows errors."""
    if not form.cleaned_data.get("subscribe"):
        return
    name = f"{form.cleaned_data.get('first_name')} {form.cleaned_data.get('last_name')}"
    try:
        email = str(form.cleaned_data.get("email", ""))
        defaults = {
            "name": name,
            "phone": form.cleaned_data.get("phone", ""),
            "comments": f"From {source_page}",
            "referral_source": form.cleaned_data.get("referral_source", ""),
            "referral_source_details": form.cleaned_data.get(
                "referral_source_details", ""
            ),
        }
        existing = (
            models.MailingListSubscriber.objects.filter(email=email)
            .order_by("-pk")
            .first()
        )
        if existing is not None:
            for field, value in defaults.items():
                setattr(existing, field, value)
            existing.save(update_fields=list(defaults.keys()))
        else:
            models.MailingListSubscriber.objects.create(email=email, **defaults)
    except Exception as e:
        logger.opt(exception=True).warning(
            f"Failed to create mailing list subscriber from {source_page}"
        )


class BlogPostMetadata(TypedDict, total=False):
    """Type definition for blog post metadata from frontmatter."""

    slug: str
    title: str
    date: str
    author: str
    description: str
    excerpt: str
    tags: list[str]
    readTime: str
    updated: str


# Insurance Bullshit Bingo phrases - humorous but factual common denial reasons
BINGO_PHRASES = [
    "Not medically necessary",
    "Out of network exception denied",
    "Experimental",
    "Prior authorization required",
    "Pre-existing condition",
    "Not covered under your plan",
    "Lacks documentation",
    "Investigational treatment",
    "Cosmetic procedure",
    "Administrative error",
    "Off-label use",
    "Step therapy required",
    "Exceeds plan limits",
    "Service not approved",
    "Missing referral",
    "Network restrictions apply",
    "Treatment not FDA-approved",
    "Alternative therapy available",
    "Claim submitted incorrectly",
    "Policy exclusion applies",
    "Needs peer review",
    "Insufficient medical evidence",
    "Out of pocket maximum met",
    "Benefit period expired",
    "Duplicate claim",
    "Timing of request",
    "Inappropriate setting",
    "Coding error",
    "Frequency limits exceeded",
    "Not a covered benefit",
    "Documentation incomplete",
    "Medical records unavailable",
    "Exceeds annual maximum",
    "Requires specialist review",
    "Outside coverage period",
    "Service bundled with another",
]


def render_ocr_error(
    request: HttpRequest, text: str, form: forms.Form
) -> HttpResponseBase:
    """Render an error page for OCR processing failures, its boxes as sent."""
    return render(
        request,
        "server_side_ocr_error.html",
        context={
            "error": text,
            "form": form,
            **_ocr_limits_context(),
        },
    )


def _ocr_limits_context() -> dict:
    """The server-OCR upload limits, for the page's hint and its script."""
    return {
        "max_ocr_files": upload_limits.MAX_OCR_FILES,
        "max_ocr_file_mb": upload_limits.megabytes(upload_limits.MAX_OCR_FILE_BYTES),
    }


def csrf_failure(request, reason="", template_name="403_csrf.html"):
    """Custom CSRF failure handler that renders a 403 page with the failure reason."""
    template = loader.get_template(template_name)
    logger.error(f"CSRF failure: {reason}")
    return HttpResponseForbidden(template.render({"reason": reason}, request))


class FollowUpView(generic.FormView):
    """View for recording follow-up outcomes on appeals via a form."""

    template_name = "followup.html"
    form_class = core_forms.FollowUpForm
    # The address opens the case, so the page and its thank-you, shown at the
    # same address, load no outside tags and pass it on to no other page.
    extra_context = {"no_third_party_scripts": True}

    def dispatch(self, request, *args, **kwargs):
        response = super().dispatch(request, *args, **kwargs)
        # Not no-referrer: the form's POST would fail Django's CSRF check.
        response["Referrer-Policy"] = "strict-origin"
        return response

    def post(self, request, *args, **kwargs):
        # Counted before any file is checked.
        files = upload_rate_limit.uploaded_files(request, "followup_documents")
        if not upload_rate_limit.take(request, files):
            form = upload_rate_limit.refused_form(
                self.form_class,
                "followup_documents",
                {**request.POST.dict(), **self.get_initial()},
                files=files,
            )
            return self.render_to_response(self.get_context_data(form=form))
        return super().post(request, *args, **kwargs)

    def get_initial(self):
        # Set the initial arguments to the form based on the URL route params.
        # Also make sure we can resolve the denial
        #
        # NOTE: Potential security issue here
        denial = common_view_logic.FollowUpHelper.fetch_denial(**self.kwargs)
        if denial is None:
            # 404, not a raw Exception/500: follow-up links live in emails for
            # months and stale ones are routine (deleted data, mangled URLs).
            from django.http import Http404

            raise Http404("Could not find denial for follow-up link")
        initial = dict(self.kwargs)
        if self.request.method == "GET":
            # The follow-up emails' answer links fill the answer in; only
            # sending the form stores it, since mail scanners open links.
            initial["appeal_result"] = models.AppealOutcome.followup_answer_for(
                self.request.GET.get("result")
            )
        return initial

    def form_valid(self, form):
        common_view_logic.FollowUpHelper.store_follow_up_result(**form.cleaned_data)
        return render(self.request, "followup_thankyou.html", self.extra_context)


def _pro_signup_redirect() -> HttpResponseRedirect:
    """The same thank-you page for every outcome, so the page can't be used
    to learn whether an address is already on file or what the filter caught."""
    return HttpResponseRedirect(reverse("pro_version_thankyou"))


def _handle_classic_pro_lead_post(
    request: HttpRequest, *, source: str, subject_prefix: str
) -> HttpResponseRedirect:
    """Process a classic (top-level, non-JS) interested-professional form POST.

    Shared by the dedicated cross-origin intake endpoint
    (:class:`ExternalProSignupView`) and the thank-you page
    (:class:`ProVersionThankYouView`), which older embeds of the static
    Fight Paperwork form still POST to directly.

    Honeypot first, read straight from the raw POST: a filled "website" field
    means a bot, so the submission is logged as spam and lands on the thank-you
    page like any other. Checking before form validation means a bot can't
    dodge the honeypot by also omitting a required field (which would
    otherwise bounce it to /pro_version and reveal the trap). A submission
    that fails validation is bounced to the on-site /pro_version form to try
    again there: the redirect is a plain GET, so the failed input and errors
    are not carried across (there is no cross-origin page to re-render errors
    into), but the on-site form gives full error display on resubmission —
    and since email is the only required field, marked required client-side
    on the known senders, this path is rare.
    """
    if request.POST.get("website", "").strip():
        bot = models.InterestedProfessional(
            **{
                field: request.POST.get(field, "")
                for field in core_forms.ExternalInterestedProfessionalForm.Meta.fields
            }
        )
        record_professional_submission(
            bot, source=source, subject_prefix=subject_prefix, honeypot=True
        )
        return _pro_signup_redirect()
    form = core_forms.ExternalInterestedProfessionalForm(request.POST)
    if not form.is_valid():
        return HttpResponseRedirect(reverse("pro_version"))
    record_professional_submission(
        form.save(commit=False), source=source, subject_prefix=subject_prefix
    )
    return _pro_signup_redirect()


class ProVersionThankYouView(TemplateView):
    """Thank you page displayed after professional version signup.

    Also accepts direct classic-form POSTs (the URLconf marks it csrf_exempt
    for exactly this reason): older deployed/cached copies of the static
    Fight Paperwork interest form submit straight to this URL, so a POST here
    must persist the lead and fan out the signup notification emails rather
    than returning 405 and silently dropping the signup. POST-redirect-GET:
    a successful submission 302s back to this page, which then renders.
    """

    template_name = "professional_thankyou.html"

    def post(self, request, *args, **kwargs):
        return _handle_classic_pro_lead_post(
            request,
            source="/pro_version_thankyou",
            subject_prefix="New pro version signup",
        )


class BRB(TemplateView):
    """Service unavailable page returning HTTP 503 status."""

    template_name = "brb.html"

    def get(self, request, *args, **kwargs):
        response = super().get(request, *args, **kwargs)
        response.status_code = 503  # Set HTTP status to 503
        return response


def mark_session_consent(session, email: str) -> None:
    """Mark consent as completed in the session and store the user's email."""
    session["consent_completed"] = True
    session["email"] = email
    session.save()


class ProVersionView(generic.FormView):
    """Landing page for the professional version.

    When settings.PRO_VERSION_AVAILABLE is True, renders an "available now"
    page with trial / learn-more CTAs. Otherwise (the default), renders the
    "new updated professional version coming soon" interest form.
    """

    template_name = "professional.html"
    form_class = core_forms.InterestedProfessionalForm

    def dispatch(self, request, *args, **kwargs):
        if getattr(settings, "PRO_VERSION_AVAILABLE", False):
            # The available-now page is read-only — surface 405 on POST/other
            # rather than silently 200-ing a submission the form path would
            # otherwise have written to the DB.
            if request.method not in ("GET", "HEAD"):
                return HttpResponseNotAllowed(["GET", "HEAD"])
            return render(request, "professional_available.html")
        return super().dispatch(request, *args, **kwargs)

    def get_success_url(self):
        return reverse("pro_version_thankyou")

    def form_valid(self, form):
        record_professional_submission(
            form.save(commit=False),
            source="/pro_version",
            subject_prefix="New pro version signup",
        )
        return _pro_signup_redirect()


class ExternalProSignupView(View):
    """Cross-origin classic-form endpoint for the interested-professional lead
    form hosted on the static Fight Paperwork site (fightpaperwork.com).

    That site is a plain-HTML shell: it can't obtain a Django CSRF token and
    runs none of our JavaScript, so a fetch()-based POST would fail silently.
    This endpoint accepts a classic top-level form POST instead — it is
    csrf_exempt (applied at the URLconf, matching ProVersionThankYouView) and,
    on success, 302-redirects the browser to the shared thank-you page. Bot
    protection is a hidden honeypot field on the form (see
    ExternalInterestedProfessionalForm), so no JavaScript or reCAPTCHA is
    needed.

    A GET, or a submission that fails validation, sends the visitor to the
    on-site /pro_version form to try again (as a plain GET redirect — see
    _handle_classic_pro_lead_post for why errors can't be carried across).
    """

    def get(self, request, *args, **kwargs):
        return HttpResponseRedirect(reverse("pro_version"))

    def post(self, request, *args, **kwargs):
        return _handle_classic_pro_lead_post(
            request,
            source="fightpaperwork.com",
            subject_prefix="New Fight Paperwork pro signup",
        )


# Whole-response cache TTL for static-ish pages (see StaticIshView). Also
# emitted as Cache-Control max-age, so it bounds CDN/browser staleness too.
# Kept short enough that an admin-posted SiteBanner (incident notice) baked
# into these cached pages shows up / comes down within ~30 minutes.
STATIC_ISH_PAGE_CACHE_SECONDS = 60 * 30


# Context values that belong to one visitor. A page cached as a whole response
# is served to everybody, so anything here has to be emptied before the render
# or the first visitor's copy becomes everyone's copy. Only formPersistence.ts
# reads these, and only to scope a form's saved values; no cached page has a
# form on it.
VISITOR_CONTEXT_KEYS = ("fhi_session_key", "fhi_request_method")


class PublicCachedPageMixin:
    """Render with nothing on the page that belongs to the visitor asking.

    ``form_persistence_context`` puts the session's denial UUID into every
    template, and ``base.html`` emits it as a meta tag. On a page wrapped in
    ``cache_page`` that tag is stored with the response: the first visitor to
    warm the entry writes their own case id into HTML that every later visitor
    is then served. Emptying the values in ``render_to_response`` rather than
    in ``get_context_data`` is deliberate, because a subclass is free to build
    its context without chaining up, and several do.
    """

    def render_to_response(self, context, **response_kwargs):  # type: ignore[no-untyped-def]
        for key in VISITOR_CONTEXT_KEYS:
            context[key] = ""
        return super().render_to_response(context, **response_kwargs)  # type: ignore[misc]


def page_day() -> tuple[date, float]:
    """Today for dated page copy, and when it ends, as a Unix timestamp.

    Honolulu, the last US time zone, like Denial Watch's own dates.
    """
    now = timezone.localtime(timezone=DENIAL_WATCH_LAST_TIME_ZONE)
    midnight = datetime.combine(
        now.date() + timedelta(days=1), dt_time.min, tzinfo=now.tzinfo
    )
    return now.date(), midnight.timestamp()


class StaticIshView(PublicCachedPageMixin, generic.TemplateView):
    """Base class for marketing/content pages cached as whole responses.

    "Static-ish": the page content itself is fixed, but pages still render
    through ``base.html`` with request context (e.g. the admin-controlled
    ``SiteBanner``), so they can't be served as plain static files. Instead the
    full response is cached per-URL for ``cache_timeout_seconds`` and marked
    ``Cache-Control: public`` with a matching ``max-age`` (honored by
    Cloudflare and browsers).

    Subclasses only set ``template_name`` (and optionally override
    ``cache_timeout_seconds`` for pages that can tolerate longer staleness).
    The cache wrapping lives here, in ``as_view``, so ``urls.py`` stays free of
    per-route decorator stacks.

    Every page shows dated copy (base.html's menu links the open enrollment
    page only in season), so a cached copy never outlives its day: the day
    is in the cache key, and max-age stops at the next midnight.
    """

    cache_timeout_seconds = STATIC_ISH_PAGE_CACHE_SECONDS

    @classonlymethod
    def as_view(  # type: ignore[override]
        cls, **initkwargs: typing.Any
    ) -> typing.Callable[..., HttpResponseBase]:
        view = super().as_view(**initkwargs)
        timeout = cls.cache_timeout_seconds

        @functools.lru_cache(maxsize=2)
        def cached_for(day: date) -> typing.Callable[..., HttpResponseBase]:
            return cache_control(public=True)(
                cache_page(timeout, key_prefix=f"day-{day.isoformat()}")(view)
            )

        @functools.wraps(view)
        def dated_view(
            request: HttpRequest, *args: typing.Any, **kwargs: typing.Any
        ) -> HttpResponseBase:
            day, midnight = page_day()
            response = cached_for(day)(request, *args, **kwargs)

            def stop_at_midnight(response: HttpResponseBase) -> None:
                # Measured when the headers go out, in case the render crossed midnight.
                seconds_left = max(0, math.ceil(midnight - time.time()))
                max_age = get_max_age(response)
                # A copy from the cache carries Age, which downstream caches subtract.
                age = int(response.get("Age") or 0)
                if max_age is not None and max_age - age > seconds_left:
                    patch_cache_control(response, max_age=age + seconds_left)
                    response["Expires"] = http_date(time.time() + seconds_left)

            # A fresh page gets its cache headers only once it renders.
            if (
                isinstance(response, SimpleTemplateResponse)
                and not response.is_rendered
            ):
                response.add_post_render_callback(stop_at_midnight)
            else:
                stop_at_midnight(response)
            return response

        return dated_view


class PatientAccessView(StaticIshView):
    """Landing page for patient access and market access teams."""

    template_name = "patient_access.html"


class IndexView(StaticIshView):
    """Homepage view."""

    template_name = "index.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        try:
            homes = next(
                k for k in owner_types_numbers()["kinds"] if k["key"] == "nursing_homes"
            )
            context["owners_home_share"] = next(
                t["share"] for t in homes["us"]["types"] if t["key"] == "for_profit"
            )
        except Exception:
            # A missing or broken data file hides the card, not the home page.
            logger.opt(exception=True).error(
                "Owner types data unavailable, so its home card is hidden"
            )
        return context


class AboutView(StaticIshView):
    """About us page."""

    template_name = "about_us.html"


class AboutAIView(StaticIshView):
    """About our AI page: which models we use and where they run, from the
    data files in static/model_transparency/."""

    template_name = "about_ai.html"

    def get_context_data(self, **kwargs):
        from fighthealthinsurance.model_transparency import load

        context = super().get_context_data(**kwargs)
        context["ai"] = load()
        return context


class HowToHelpView(StaticIshView):
    """Page describing ways to help the project."""

    template_name = "how_to_help.html"


class CoverageChangesView(StaticIshView):
    """The yearly guide to coverage changes (currently 2027), at a URL with
    no year in it. Each fall the template's content moves to the new year;
    the address stays."""

    template_name = "coverage_changes.html"


class CoverageCostsView(StaticIshView):
    """Next year's prices by kind of coverage, each number dated and labeled."""

    template_name = "coverage_costs.html"


@functools.lru_cache(maxsize=1)
def private_equity_numbers() -> dict[str, typing.Any]:
    """What Medicare providers reported about their owners, from
    static/private_equity.json (scripts/private_equity/), ready to print."""
    from fighthealthinsurance.state_help import get_state_help_by_abbreviation

    text = read_static_text("private_equity.json")
    if text is None:
        raise ImproperlyConfigured("static/private_equity.json is missing")
    bundle = json.loads(text)

    def cell(counts: dict) -> dict:
        n = counts["providers"]
        # Shares are of all providers, so a government, nonprofit or missing type counts against them.
        for_profit = 100 * counts["for_profit"] / n if n else 0
        answered = 100 * counts["answered"] / n if n else 0
        return {
            "providers": f"{n:,}",
            "for_profit": f"{round(for_profit)}%" if n else "",
            "for_profit_w": round(for_profit, 1),
            "kind_not_given": f"{counts['kind_not_given']:,}",
            "answered": f"{round(answered)}%" if n else "",
            "answered_w": round(answered, 1),
            "pe_reported": f"{counts['pe_reported']:,}",
            "reit_reported": f"{counts['reit_reported']:,}",
        }

    settings_ = []
    for s in bundle["settings"]:
        as_of = date.fromisoformat(s["as_of"])
        settings_.append(
            {
                "key": s["key"],
                "label": s["label"],
                "as_of": f"{as_of:%B} {as_of.day}, {as_of.year}",
                **cell(s["us"]),
            }
        )
    states = []
    for abbr in bundle["settings"][0]["by_state"]:
        help_ = get_state_help_by_abbreviation(abbr)
        states.append(
            {
                "abbr": abbr,
                "name": help_.name if help_ else abbr,
                "cells": [
                    {"key": s["key"], **cell(s["by_state"][abbr])}
                    for s in bundle["settings"]
                ],
            }
        )
    states.sort(key=lambda r: r["name"])
    return {"settings": settings_, "states": states}


def _year_columns(
    pairs: list[tuple[int, int]], label_top: int, tick_every: int
) -> list[dict[str, typing.Any]]:
    """Columns for a by-year chart: heights leave room above for a value,
    shown on the ``label_top`` tallest; a year tick every ``tick_every``."""
    peak = max(n for _, n in pairs) or 1
    labelled = sorted((n for _, n in pairs), reverse=True)[:label_top]
    return [
        {
            "year": year,
            "value": f"{n:,}",
            "height": round(85 * n / peak, 1),
            "show": n > 0 and n >= labelled[-1],
            "tick": year if year % tick_every == 0 else "",
        }
        for year, n in pairs
    ]


@functools.lru_cache(maxsize=1)
def private_equity_practices() -> dict[str, typing.Any]:
    """Private equity deals for doctors' practices by state and kind of care,
    from static/private_equity_practices.json (Brown University's tracker)."""
    text = read_static_text("private_equity_practices.json")
    if text is None:
        raise ImproperlyConfigured("static/private_equity_practices.json is missing")
    bundle: dict[str, typing.Any] = json.loads(text)
    top = bundle["specialties"][0]["records"]
    for s in bundle["specialties"]:
        s["width"] = round(100 * s["records"] / top, 1)
        s["records"] = f"{s['records']:,}"
    bundle["top_states"] = sorted(bundle["states"], key=lambda s: -s["records"])[:3]
    years = [(y["year"], y["records"]) for y in bundle["years"]]
    bundle["years"] = _year_columns(years, len(years), 1)
    bundle["peak_year"] = max(years, key=lambda y: y[1])[0]
    for st in bundle["states"]:
        st["records"] = f"{st['records']:,}"
    bundle["records"] = f"{bundle['records']:,}"
    return bundle


def _lookup_counts(
    bundle: dict[str, typing.Any], in_states: set[str]
) -> dict[str, dict[str, typing.Any]]:
    """The lookup's counts by kind of provider, for providers in the given states only."""
    letters = {
        "hospitals": "H",
        "nursing_homes": "N",
        "hospices": "C",
        "home_health": "A",
    }
    out = {}
    for key, c in bundle["counts"].items():
        rows = [
            p
            for p in bundle["providers"]
            if p["t"] == letters[key] and p["s"] in in_states
        ]
        signs = [p for p in rows if "w" in p]
        got = {
            "label": c["label"],
            "as_of": c["as_of"],
            "listed": len(rows),
            "named": sum(1 for p in rows if p.get("f")),
            "estimated": sum(1 for p in rows if p.get("e") and not p.get("f")),
            "said_yes": sum(1 for p in rows if p.get("y")),
            "on_list": sum(1 for p in rows if "k" in p),
            "signs": len(signs),
        }
        if "history" in c:
            got["history"] = sum(1 for p in rows if "h" in p)
            got["history_only"] = sum(1 for p in rows if "h" in p and "w" not in p)
        out[key] = got
    return out


@functools.lru_cache(maxsize=1)
def private_equity_lookup_summary() -> dict[str, typing.Any]:
    """What the provider lookup holds, from static/private_equity_lookup.json:
    counts by kind of provider and the firms it names, with each one's source."""
    text = read_static_text("private_equity_lookup.json")
    if text is None:
        raise ImproperlyConfigured("static/private_equity_lookup.json is missing")
    bundle = json.loads(text)
    # The 50 states and D.C., as every count on the page: the lookup itself also lists territories.
    in_states = {st["abbr"] for st in private_equity_numbers()["states"]}
    counts = [
        {"key": key, **{k: f"{v:,}" if isinstance(v, int) else v for k, v in c.items()}}
        for key, c in _lookup_counts(bundle, in_states).items()
    ]
    how = {
        "majority": "through",
        "joint": "joint owner of",
        "minority": "minority stake in",
        "public": "shareholder in publicly traded",
    }
    firms = [
        {
            "name": f["firm"],
            "company": f["company"],
            "url": f["url"],
            "how": how.get(f.get("stake", ""), "owner or part-owner of"),
            "with": f.get("with", ""),
        }
        for f in bundle["firms"]
    ]
    yes = [p for p in bundle["providers"] if p.get("y") and p["s"] in in_states]
    yes_named = sum(1 for p in yes if p.get("f"))
    yes_estimated = sum(1 for p in yes if p.get("e") and not p.get("f"))
    said_yes = {
        "total": f"{len(yes):,}",
        "named": f"{yes_named:,}",
        "estimated": f"{yes_estimated:,}",
        "other": f"{len(yes) - yes_named - yes_estimated:,}",
    }
    deals = bundle["hospital_deals"]
    buyouts = [(year, bought) for year, bought, _ in deals["years"]]
    history = {
        "hospitals": f"{deals['hospitals']:,}",
        "buyout_rows": f"{deals['buyout_rows']:,}",
        "other_rows": f"{deals['other_rows']:,}",
        "still_held_rows": f"{deals['still_held_rows']:,}",
        "buyout_hospitals": f"{deals['buyout_hospitals']:,}",
        "no_next_rows": f"{deals['no_next_rows']:,}",
        "left_out_rows": f"{deals['left_out_rows']:,}",
        "checked_rows": f"{deals['checked_rows']:,}",
        "checked_hospital_rows": f"{deals['checked_hospital_rows']:,}",
        "checked_deals": f"{deals['checked_deals']:,}",
        "next_differs_rows": f"{deals['next_differs_rows']:,}",
        "chain_named_deals": f"{deals['chain_named_deals']:,}",
        "first_year": deals["first_year"],
        "last_year": deals["last_year"],
        "years": _year_columns(buyouts, 4, 5),
        "top_years": [
            {"year": year, "value": f"{n:,}"}
            for year, n in sorted(buyouts, key=lambda b: -b[1])[:2]
        ],
    }
    return {
        "counts": counts,
        "firms": firms,
        "said_yes": said_yes,
        "exited_pairs": bundle.get("exited_pairs", 0),
        "history": history,
        "by_state": _private_equity_by_state(bundle),
    }


def _private_equity_by_state(lookup: dict[str, typing.Any]) -> dict[str, typing.Any]:
    """For each state: providers on the lookup with a sign of private equity
    today, out of all Medicare providers of that kind (static/private_equity.json),
    beside Brown's practice records. The two are never added together."""
    from fighthealthinsurance.state_help import get_state_help_by_abbreviation

    text = read_static_text("private_equity.json")
    if text is None:
        raise ImproperlyConfigured("static/private_equity.json is missing")
    kinds = [
        (s["key"], letter, s)
        for s in json.loads(text)["settings"]
        for key, letter in (("hospitals", "H"), ("hospices", "C"), ("home_health", "A"))
        if s["key"] == key
    ]
    signs: collections.Counter = collections.Counter(
        (p["s"], p["t"])
        for p in lookup["providers"]
        if any(k in p for k in ("f", "e", "y", "k"))
    )
    practices = {s["name"]: s["records"] for s in private_equity_practices()["states"]}

    def cell(n: int, of: int) -> dict[str, typing.Any]:
        share = 100 * n / of if of else 0
        return {
            "n": f"{n:,}",
            "of": f"{of:,}",
            "share": f"{round(share)}%" if of else "",
            "share_value": share,
        }

    rows = []
    for abbr in kinds[0][2]["by_state"]:
        help_ = get_state_help_by_abbreviation(abbr)
        name = help_.name if help_ else abbr
        counts = [
            (signs[(abbr, letter)], s["by_state"][abbr]["providers"])
            for _, letter, s in kinds
        ]
        rows.append(
            {
                "abbr": abbr,
                "name": name,
                "cells": [cell(n, of) for n, of in counts],
                "all": cell(sum(n for n, _ in counts), sum(of for _, of in counts)),
                "practices": practices.get(name, "0"),
            }
        )
    rows.sort(key=lambda r: r["name"])
    # National rows add up the state rows, so territories on the lookup stay out.
    us_signs = {
        letter: sum(signs[(abbr, letter)] for abbr in s["by_state"])
        for _, letter, s in kinds
    }
    us = cell(
        sum(us_signs.values()),
        sum(s["us"]["providers"] for _, _, s in kinds),
    )
    return {
        "labels": [s["label"] for _, _, s in kinds],
        "rows": rows,
        "us": us,
        "us_kinds": [
            {
                "label": s["label"],
                **cell(us_signs[letter], s["us"]["providers"]),
            }
            for _, letter, s in kinds
        ],
    }


class PrivateEquityView(StaticIshView):
    """Private equity in health care: the published estimates, each with its
    source and how sure it is, and what Medicare's ownership files show."""

    template_name = "private_equity.html"

    def get_context_data(self, **kwargs: typing.Any) -> dict[str, typing.Any]:
        context = super().get_context_data(**kwargs)
        context["pe"] = private_equity_numbers()
        context["pe_lookup"] = private_equity_lookup_summary()
        context["pe_practices"] = private_equity_practices()
        return context


OWNER_TYPES = (
    ("government", "Government"),
    ("nonprofit", "Nonprofit"),
    ("for_profit", "For-profit"),
)


def _owner_type_row(counts: dict[str, int]) -> dict[str, typing.Any]:
    """One kind of care in one place: each owner type as a count and a share
    of all providers there, with the for-profit part that shows a sign of
    private equity when the bundle assesses one."""
    n = counts["providers"]

    def part(count: int) -> dict[str, typing.Any]:
        share = 100 * count / n if n else 0
        text = "0%" if not count else "under 1%" if share < 1 else f"{share:.0f}%"
        return {"count": f"{count:,}", "share": text, "width": f"{share:.2f}"}

    row: dict[str, typing.Any] = {
        "providers": f"{n:,}",
        "types": [
            {"key": key, "label": label, **part(counts[key])}
            for key, label in OWNER_TYPES
        ],
        "other": part(counts["unclear"] + counts["not_given"]),
        "sign": None,
    }
    # The tile's headline: the largest owner type here.
    row["top"] = max(row["types"], key=lambda kind: counts[kind["key"]]) if n else None
    row["rest"] = ", ".join(
        f"{k['label']} {k['share']}" for k in row["types"] if k is not row["top"]
    )
    if "for_profit_with_sign" in counts:
        signed, for_profit = counts["for_profit_with_sign"], counts["for_profit"]
        of_for_profit = 100 * signed / for_profit if for_profit else 0
        row["sign"] = {
            **part(signed),
            "of_for_profit": (
                "0%"
                if not signed
                else "under 1%" if of_for_profit < 1 else f"{of_for_profit:.0f}%"
            ),
            "elsewhere": f"{counts['other_with_sign']:,}",
            # The hatched part's width inside the for-profit segment.
            "part": f"{of_for_profit:.2f}",
        }
    return row


@functools.lru_cache(maxsize=1)
def owner_types_numbers() -> dict[str, typing.Any]:
    """Government, nonprofit and for-profit providers by kind of care, for the
    country and each state, from static/owner_types.json, ready to print."""
    from fighthealthinsurance.state_help import get_state_help_by_abbreviation

    text = read_static_text("owner_types.json")
    if text is None:
        raise ImproperlyConfigured("static/owner_types.json is missing")
    settings_ = json.loads(text)["settings"]
    names = {}
    for abbreviation in settings_[0]["by_state"]:
        state = get_state_help_by_abbreviation(abbreviation)
        names[abbreviation] = state.name if state else abbreviation
    states = sorted(names.items(), key=lambda kv: kv[1])
    kinds = []
    for s in settings_:
        read = s["government_read"]
        kinds.append(
            {
                "key": s["key"],
                "label": s["label"],
                "as_of": date.fromisoformat(s["as_of"]).strftime("%B %Y"),
                "us": _owner_type_row(s["us"]),
                "government_from_field": f"{read['from_field']:,}",
                "government_from_text": f"{read['from_text']:,}",
            }
        )
    return {
        "kinds": kinds,
        "states": [{"abbreviation": a, "name": n} for a, n in states],
        # Changes when the files do, so a browser fetches the new lookup files.
        "lookup_version": json.loads(
            read_static_text("owner_lookup/version.json") or "{}"
        ).get("version", ""),
        # What the state picker redraws from: the same rows, one per state.
        "by_place": {
            "US": {s["key"]: _owner_type_row(s["us"]) for s in settings_},
            **{
                a: {s["key"]: _owner_type_row(s["by_state"][a]) for s in settings_}
                for a, _ in states
            },
        },
    }


class WhoOwnsCareView(StaticIshView):
    """Who owns care: government, nonprofit and for-profit providers by kind
    of care and state, what research found, and what to check."""

    template_name = "who_owns_care.html"

    def get_context_data(self, **kwargs: typing.Any) -> dict[str, typing.Any]:
        context = super().get_context_data(**kwargs)
        context["oc"] = owner_types_numbers()
        context["pe_lookup"] = private_equity_lookup_summary()
        return context


class StagedPageView(StaticIshView):
    """A page that serves 404 until ``page_enabled`` says it is live.

    The check wraps the cached view, not ``get``, for the reasons
    MedicaidEligibilityView gives: switching the page off takes effect at
    once even with a cached 200, and OPTIONS can't find the route either.
    """

    @staticmethod
    def page_enabled() -> bool:
        raise NotImplementedError

    @classonlymethod
    def as_view(  # type: ignore[override]
        cls, **initkwargs: typing.Any
    ) -> typing.Callable[..., HttpResponseBase]:
        cached_view = super().as_view(**initkwargs)

        @functools.wraps(cached_view)
        def view(
            request: HttpRequest, *args: typing.Any, **kwargs: typing.Any
        ) -> HttpResponseBase:
            if not cls.page_enabled():
                raise Http404("This page is not available yet.")
            return cached_view(request, *args, **kwargs)

        return view


class AvoidingTheBillsView(StagedPageView):
    """Avoiding the Bills, the insurance navigation page: staying in network
    before care, the rules and letters for when a network fails you, care
    that charges by income, and which hospitals report a private equity
    owner. Very early, so staged behind AVOIDING_THE_BILLS_PAGE_ENABLED; its
    rules and letters live in avoiding_bills."""

    template_name = "avoiding_the_bills.html"

    @staticmethod
    def page_enabled() -> bool:
        return avoiding_the_bills_page_enabled()

    def get_context_data(self, **kwargs):
        from fighthealthinsurance import avoiding_bills
        from fighthealthinsurance.hospital_ownership import load_ownership

        context = super().get_context_data(**kwargs)
        context["page_title"] = avoiding_bills.PAGE_TITLE
        context["protections"] = avoiding_bills.PROTECTIONS
        context["call_script"] = avoiding_bills.CALL_SCRIPT
        context["evidence_checklist"] = avoiding_bills.EVIDENCE_CHECKLIST
        context["reminders"] = avoiding_bills.REMINDERS
        # Keyed for the template: a hyphen can't appear in a template lookup.
        context["letters"] = {
            slug.replace("-", "_"): letter
            for slug, letter in avoiding_bills.letters_by_slug().items()
        }
        context["chat_slug"] = avoiding_bills.CHAT_SLUG
        context["emergency_rules"] = avoiding_bills.EMERGENCY_RULES
        context["lower_cost_care"] = avoiding_bills.LOWER_COST_CARE
        context["health_center_finder_url"] = avoiding_bills.HEALTH_CENTER_FINDER_URL
        context["ownership"] = load_ownership()
        return context


class Turning26View(StaticIshView):
    """SEO page for young adults aging off a parent's health insurance at 26."""

    template_name = "turning_26.html"


class MedicaidEligibilityView(StaticIshView):
    """Landing page for the AI-assisted Medicaid/Medicare eligibility check.

    Staged behind MEDICAID_ELIGIBILITY_PAGE_ENABLED: the route always exists
    so reverse() and templates never break, but the page 404s until the flag
    is flipped -- and both states are testable with override_settings.

    The check wraps ``as_view`` OUTSIDE StaticIshView's cache_page, rather
    than living in ``get``, for two reasons: Django serves a cached response
    before the view ever runs, so an in-view check could not switch the page
    back OFF once a 200 had been cached (the direction that matters for a
    staged experimental page); and ``View.options`` answers 200 without
    dispatching to ``get``, which left the route enumerable when disabled.
    """

    template_name = "medicaid_eligibility.html"

    @classonlymethod
    def as_view(  # type: ignore[override]
        cls, **initkwargs: typing.Any
    ) -> typing.Callable[..., HttpResponseBase]:
        cached_view = super().as_view(**initkwargs)

        @functools.wraps(cached_view)
        def view(
            request: HttpRequest, *args: typing.Any, **kwargs: typing.Any
        ) -> HttpResponseBase:
            if not medicaid_eligibility_page_enabled():
                from django.http import Http404

                raise Http404("This page is not available yet.")
            return cached_view(request, *args, **kwargs)

        # functools.wraps keeps view_class / view_initkwargs / __name__ that
        # Django attaches to the as_view callable and that middleware and
        # URL introspection read.
        return view


class AiAssistantsView(StaticIshView):
    """How to connect Claude or ChatGPT to the MCP server. 404 while the
    server is off, checked outside the page cache like MedicaidEligibilityView."""

    template_name = "ai_assistants.html"

    def get_context_data(self, **kwargs: typing.Any) -> dict[str, typing.Any]:
        from fighthealthinsurance.assistant_drafts import draft_in_chat_enabled
        from fighthealthinsurance.mcp_server import prepare_appeal_enabled

        context = super().get_context_data(**kwargs)
        context["prepare_appeal_on"] = prepare_appeal_enabled()
        context["chat_path_on"] = draft_in_chat_enabled() and bool(
            getattr(settings, "MCP_HANDOFF_V2_ENABLED", False)
        )
        return context

    @classonlymethod
    def as_view(  # type: ignore[override]
        cls, **initkwargs: typing.Any
    ) -> typing.Callable[..., HttpResponseBase]:
        cached_view = super().as_view(**initkwargs)

        @functools.wraps(cached_view)
        def view(
            request: HttpRequest, *args: typing.Any, **kwargs: typing.Any
        ) -> HttpResponseBase:
            if not ai_assistants_page_enabled():
                from django.http import Http404

                raise Http404("This page is not available yet.")
            return cached_view(request, *args, **kwargs)

        return view


@functools.lru_cache(maxsize=1)
def _denial_watch_data() -> dict:
    """The page's numbers, from static/denial_watch.json (read once per process)."""
    text = read_static_text("denial_watch.json")
    if text is None:
        raise ImproperlyConfigured("static/denial_watch.json is missing")
    data: dict = json.loads(text)
    return data


@functools.lru_cache(maxsize=1)
def denial_watch_every_state() -> dict[str, typing.Any]:
    """The every-state chart: each state with an in-network denial rate.

    The map's HealthCare.gov states ("cms") run highest first; grey states' own
    insurer reports ("state") and CMS's last year for states that left
    ("earlier") follow in a list of their own, on the same scale, so they
    aren't ranked against the map's year. Those two show only here and in a
    grey state's readout.
    """
    from fighthealthinsurance.state_help import get_state_help_by_abbreviation

    data = _denial_watch_data()
    year = data["trend"][-1]["year"]
    rows: list[dict[str, typing.Any]] = [
        {"code": s, "rate": v["rate"], "year": year, "group": "cms", "source": "CMS"}
        for s, v in data["states"].items()
    ]
    rows += [
        {
            "code": s,
            "rate": v["rate"],
            "year": v["year"],
            "group": "state",
            "source": v["publisher"],
        }
        for s, v in data.get("state_reports", {}).items()
    ]
    rows += [
        {
            "code": s,
            "rate": v["rate"],
            "year": v["year"],
            "group": "earlier",
            "source": "CMS",
        }
        for s, v in data.get("earlier", {}).items()
    ]
    top = max(r["rate"] for r in rows)
    for r in rows:
        state = get_state_help_by_abbreviation(r["code"])
        r["name"] = state.name if state else r["code"]
        r["pct"] = f"{r['rate'] * 100:.1f}%"
        r["width"] = f"{r['rate'] / top * 100:.1f}"
    # The other five go by kind of record, then name: by rate would rank them again.
    return {
        "rows": sorted(
            (r for r in rows if r["group"] == "cms"),
            key=lambda r: (-r["rate"], r["name"]),
        ),
        "others": sorted(
            (r for r in rows if r["group"] != "cms"),
            key=lambda r: (r["group"] != "state", r["name"]),
        ),
        "year": year,
    }


@functools.lru_cache(maxsize=1)
def denial_watch_teaser() -> dict[str, typing.Any]:
    """The home page's numbers: the latest year's in-network denial rate on
    HealthCare.gov plans, as "1 in N", its average denials a day, and the
    latest open enrollment's marketplace plan picks."""
    data = _denial_watch_data()
    latest = data["trend"][-1]
    per_day = round(latest["in_denied"] / latest["days"])
    picks = max(data["marketplace"]["picks"], key=lambda p: p["y"])
    return {
        "one_in": round(1 / latest["in_rate"]),
        "year": latest["year"],
        "per_day": per_day,
        "per_day_text": f"{per_day:,}",
        "picks_year": picks["y"],
        "picks_text": f"{picks['n'] / 1e6:.1f}M",
    }


# The coverage donut in its own units: the centre, the ring's outer and inner radius, and how far the marketplace slice stands out.
COVERAGE_MIX_DONUT = dict(c=100.0, outer=92.0, inner=60.0, pop=6.0)


# The slices named on the ring, beside a tick; the list names the rest.
COVERAGE_MIX_RING_NAMES = {
    "job": "Job-based",
    "medicare": "Medicare",
    "medicaid_chip": "Medicaid or CHIP",
    "uninsured": "Uninsured",
}


def _donut_xy(r: float, share: float) -> tuple[float, float]:
    a = 2 * math.pi * share / 100
    c = COVERAGE_MIX_DONUT["c"]
    return c + r * math.sin(a), c - r * math.cos(a)


def _donut_label(mid: float, name: str, pct: str) -> dict[str, typing.Any]:
    """A ring label at a slice's middle: a tick out from the ring, then the
    name and share beside it, to the side the slice faces, or under or over
    it near 6 or 12 o'clock."""
    outer = COVERAGE_MIX_DONUT["outer"]
    x1, y1 = _donut_xy(outer + 3, mid)
    x2, y2 = _donut_xy(outer + 12, mid)
    side = math.sin(2 * math.pi * mid / 100)
    if abs(side) > 0.3:
        anchor = "start" if side > 0 else "end"
        x, y = x2 + (4 if side > 0 else -4), y2 - 2
    else:
        anchor = "middle"
        below = math.cos(2 * math.pi * mid / 100) < 0
        x, y = x2, (y2 + 12 if below else y2 - 18)
    return dict(
        name=name,
        pct=pct,
        tick=f"{x1:.2f} {y1:.2f} {x2:.2f} {y2:.2f}".split(),
        x=f"{x:.2f}",
        y=f"{y:.2f}",
        anchor=anchor,
    )


def _donut_point(r: float, share: float) -> str:
    """The point at radius r, share percent of the way round clockwise from 12 o'clock."""
    a = 2 * math.pi * share / 100
    c = COVERAGE_MIX_DONUT["c"]
    return f"{c + r * math.sin(a):.2f} {c - r * math.cos(a):.2f}"


def _donut_slice(start: float, share: float, outer: float, inner: float) -> str:
    """An SVG path for the ring between inner and outer, from start to start + share, both in percent of the circle."""
    big = 1 if share > 50 else 0
    end = start + share
    return (
        f"M {_donut_point(outer, start)} A {outer:g} {outer:g} 0 {big} 1 {_donut_point(outer, end)} "
        f"L {_donut_point(inner, end)} A {inner:g} {inner:g} 0 {big} 0 {_donut_point(inner, start)} Z"
    )


@functools.lru_cache(maxsize=1)
def denial_watch_coverage_mix() -> dict[str, typing.Any]:
    """Where people get coverage, the donut both pages draw without the script.

    Each slice's share as words and as a ring path. The ring turns so the
    marketplace slice starts at 12 o'clock and the rest follow clockwise in
    the list's order, and that slice stands out past the ring on both sides.
    The largest slices also carry a label on the ring (ring).
    """
    mix = _denial_watch_data()["coverage_mix"]
    keys = [r["k"] for r in mix["rows"]]
    turn = -sum(r["pct"] for r in mix["rows"][: keys.index("marketplace")])
    d = COVERAGE_MIX_DONUT
    rows, start = [], turn
    for r in mix["rows"]:
        out = d["outer"] + d["pop"] if r["k"] == "marketplace" else d["outer"]
        inner = d["inner"] - d["pop"] if r["k"] == "marketplace" else d["inner"]
        pct = f"{r['pct']:.1f}%"
        name = COVERAGE_MIX_RING_NAMES.get(r["k"])
        rows.append(
            dict(
                k=r["k"],
                css=r["k"].replace("_", "-"),
                label=r["label"],
                pct=pct,
                path=_donut_slice(start, r["pct"], out, inner),
                ring=_donut_label(start + r["pct"] / 2, name, pct) if name else None,
            )
        )
        start += r["pct"]
    marketplace = next(r for r in mix["rows"] if r["k"] == "marketplace")
    return {
        "rows": rows,
        "marketplace": next(r for r in rows if r["k"] == "marketplace"),
        "in_100": round(marketplace["pct"]),
    }


def open_enrollment_population(data: dict[str, typing.Any]) -> dict[str, typing.Any]:
    """Each February's marketplace coverage beside the people under 65 on the
    July 1 before it, with each one's change since the first February, for
    the population chart's label and year table."""
    mk = data["marketplace"]
    under_65 = {r["y"]: r["n"] for r in data["population"]["under_65"]}
    first = mk["feb"][0]
    base_n, base_pop = first["n"], under_65[first["y"] - 1]

    def change(x: float) -> str:
        return f"{'+' if x >= 0 else ''}{x * 100:.1f}%"

    rows = []
    for r in mk["feb"]:
        pop = under_65[r["y"] - 1]
        rows.append(
            dict(
                y=r["y"],
                prelim=r["y"] == mk["prelim"],
                n=f"{r['n']:,}",
                pop=f"{pop:,}",
                per100=f"{100 * r['n'] / pop:.1f}",
                n_chg=change(r["n"] / base_n - 1),
                pop_chg=change(pop / base_pop - 1),
            )
        )
    return {"rows": rows, "first": rows[0], "last": rows[-1]}


# Checked 2026-10-22. CMS set HealthCare.gov's 2027 dates, but the court ruling behind them is under appeal, so the pages link out and the season ends on the last posted day.
DENIAL_WATCH_MEDICARE_ENROLLMENT = (date(2026, 10, 15), date(2026, 12, 7))
DENIAL_WATCH_ENROLLMENT_BOX_ENDS = date(2027, 1, 15)
# Hawaii's date, so the box doesn't change hours early for the rest of the country.
DENIAL_WATCH_LAST_TIME_ZONE = ZoneInfo("Pacific/Honolulu")
# The nav marks Denial Watch "New" through this day (HealthCare.gov's deadline for January coverage).
DENIAL_WATCH_NEW_UNTIL = date(2026, 12, 15)
# The home hero announces it through this day; after that the strip under the hero carries it.
DENIAL_WATCH_HERO_UNTIL = date(2026, 11, 2)


def denial_watch_enrollment(today: date) -> dict[str, typing.Any] | None:
    """The open enrollment season on `today`, for Denial Watch's card and the
    open enrollment page, or None out of season."""
    starts, medicare_ends = DENIAL_WATCH_MEDICARE_ENROLLMENT
    if not starts <= today <= DENIAL_WATCH_ENROLLMENT_BOX_ENDS:
        return None
    return {
        "medicare": today <= medicare_ends,
        "starts": starts,
        "ends": medicare_ends,
        "plan_year": starts.year + 1,
    }


def open_enrollment_heading(enrollment: dict[str, typing.Any] | None) -> str:
    """The open enrollment page's title, which the home page's card shares."""
    if enrollment:
        return f"Open enrollment for {enrollment['plan_year']}"
    return "Signing up for marketplace coverage"


# schema.org Dataset for Denial Watch, so dataset search can find the page.
DENIAL_WATCH_DATASET = {
    "@context": "https://schema.org",
    "@type": "Dataset",
    "name": "Denial Watch: Health Coverage in America by the Numbers",
    "description": (
        "Maps and trends from public records on health coverage in America: "
        "who is insured, how often insurers deny claims and prior "
        "authorizations, how often appeals win, and what care costs. Built by "
        "Fight Health Insurance from federal and state public data."
    ),
    "url": "https://www.fighthealthinsurance.com/denial-watch",
    "creator": {"@id": "https://www.fighthealthinsurance.com/#organization"},
    "publisher": {"@id": "https://www.fighthealthinsurance.com/#organization"},
    "isAccessibleForFree": True,
    "inLanguage": "en",
    "spatialCoverage": {"@type": "Place", "name": "United States"},
    "temporalCoverage": "2020/2025",
    "keywords": [
        "health insurance claim denials",
        "insurance appeals",
        "prior authorization",
        "uninsured rate",
        "HealthCare.gov",
        "Medicare Part D drug spending",
    ],
    "variableMeasured": [
        "In-network claim denial rate",
        "Internal claim appeals",
        "Appeals won",
        "Share of people without health insurance",
        "Marketplace plan selections",
        "Medicare Part D spending by drug",
    ],
    "isBasedOn": [
        "https://www.cms.gov/marketplace/resources/data/public-use-files",
        "https://www.cms.gov/data-research/statistics-trends-reports/marketplace-products/2026-marketplace-open-enrollment-period-public-use-files",
        "https://www.census.gov/programs-surveys/sahie.html",
        "https://data.cdc.gov/d/i46a-9kgh",
        "https://data.chhs.ca.gov/dataset/independent-medical-review-imr-determinations-trend",
        "https://data.cms.gov/summary-statistics-on-use-and-payments/medicare-medicaid-spending-by-drug/medicare-part-d-spending-by-drug",
    ],
}


class DenialWatchView(StaticIshView):
    """Denial Watch: maps and trends of denials, appeals, coverage and costs.

    Built only from public data. The numbers ship as static/denial_watch.json
    (see scripts/denial_watch/), so the page never reads the database. Staged
    behind DENIAL_WATCH_PAGE_ENABLED the same way as MedicaidEligibilityView:
    the flag check wraps the cached view, so switching it off takes effect at
    once and OPTIONS can't find the route either.
    """

    template_name = "denial_watch.html"

    def page_data(self) -> dict:
        """The numbers the page's script draws from, embedded with json_script."""
        return _denial_watch_data()

    def get_context_data(self, **kwargs: typing.Any) -> dict[str, typing.Any]:
        context = super().get_context_data(**kwargs)
        context["denial_watch_data"] = self.page_data()
        context["json_ld"] = render_json_ld(DENIAL_WATCH_DATASET)
        context["every_state"] = denial_watch_every_state()
        context["coverage_mix"] = denial_watch_coverage_mix()
        context["enrollment"] = denial_watch_enrollment(
            timezone.localdate(timezone=DENIAL_WATCH_LAST_TIME_ZONE)
        )
        return context

    @classonlymethod
    def as_view(  # type: ignore[override]
        cls, **initkwargs: typing.Any
    ) -> typing.Callable[..., HttpResponseBase]:
        cached_view = super().as_view(**initkwargs)

        @functools.wraps(cached_view)
        def view(
            request: HttpRequest, *args: typing.Any, **kwargs: typing.Any
        ) -> HttpResponseBase:
            if not denial_watch_page_enabled():
                from django.http import Http404

                raise Http404("This page is not available yet.")
            return cached_view(request, *args, **kwargs)

        return view


class OpenEnrollmentView(DenialWatchView):
    """Open enrollment, split out of Denial Watch: the season's dates and
    steps, the marketplace numbers and the questions people ask. Built from
    the same bundle and staged behind the same flag."""

    template_name = "open_enrollment.html"

    def page_data(self) -> dict:
        # The page draws only the marketplace charts, so it embeds only their numbers.
        data = _denial_watch_data()
        return {
            "marketplace": data["marketplace"],
            "population": {"under_65": data["population"]["under_65"]},
        }

    def get_context_data(self, **kwargs: typing.Any) -> dict[str, typing.Any]:
        context = super().get_context_data(**kwargs)
        context["heading"] = open_enrollment_heading(context["enrollment"])
        # The year table is drawn here, not by the script, so it reads without it.
        context["enroll_history"] = [
            dict(
                y=r["y"],
                n=f"{r['n']:,}",
                fed=f"{r['fed']:,}",
                sbm=f"{r['sbm']:,}",
                pub=r["pub"],
            )
            for r in context["denial_watch_data"]["marketplace"].get("history", [])
        ]
        context["enroll_population"] = open_enrollment_population(
            context["denial_watch_data"]
        )
        return context


class PBSNewsHourView(StaticIshView):
    """Page about the PBS NewsHour feature."""

    template_name = "as_seen_on_pbs.html"


class MediaReferencesView(StaticIshView):
    """Media references / press page listing coverage of Fight Health Insurance."""

    template_name = "media_references.html"

    def get_context_data(self, **kwargs):
        """Add the list of media references to the context."""
        context = super().get_context_data(**kwargs)
        context["media_references"] = MEDIA_REFERENCES
        context["social_references"] = SOCIAL_MEDIA_REFERENCES
        return context


class BingoView(StaticIshView):
    """Insurance Bullshit Bingo page - a humorous coping resource."""

    template_name = "bingo.html"

    def get_context_data(self, **kwargs):
        """Add bingo board data to the context."""
        context = super().get_context_data(**kwargs)

        # Generate a 5x5 bingo board with random phrases
        # Use 24 phrases (excluding center which is "FREE SPACE")
        selected_phrases = random.sample(BINGO_PHRASES, min(24, len(BINGO_PHRASES)))

        # Create 5x5 grid with FREE SPACE in the center
        bingo_board = []
        phrase_index = 0
        for row in range(5):
            bingo_row = []
            for col in range(5):
                if row == 2 and col == 2:
                    # Center square is FREE SPACE
                    bingo_row.append("FREE SPACE")
                else:
                    bingo_row.append(selected_phrases[phrase_index])
                    phrase_index += 1
            bingo_board.append(bingo_row)

        context["bingo_board"] = bingo_board
        return context


class OtherResourcesView(generic.TemplateView):
    """Page showing external health policy resources including RSS feeds."""

    template_name = "other_resources.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        # The headlines come from the cache once any request has filled it;
        # on a miss the feeds are fetched together under one short budget.
        # See health_news.py. Nothing here may keep the page from rendering.
        context["rss_feeds"] = {}
        # How old the headlines are, by the oldest feed shown. None, for no
        # feeds or a feed cached before feeds carried a time, means no line.
        context["rss_fetched_at"] = None
        try:
            from fighthealthinsurance.health_news import get_health_news, oldest_fetch

            context["rss_feeds"] = get_health_news()
            context["rss_fetched_at"] = oldest_fetch(context["rss_feeds"])
        except Exception as e:
            logger.error(f"Error setting up RSS feeds: {e}")
        return context


class BlogView(StaticIshView):
    """Blog index page displaying list of blog posts."""

    template_name = "blog.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        slugs = []
        try:
            with staticfiles_storage.open("blog_posts.json", "r") as f:
                contents = f.read()
                if not isinstance(contents, str):
                    contents = contents.decode("utf-8")
                posts = json.loads(contents)
            # Extract slugs from the loaded posts
            slugs = [post.get("slug") for post in posts if post.get("slug")]
        except (FileNotFoundError, json.JSONDecodeError) as e:
            logger.error(f"Could not load or parse blog_posts.json: {e}")
            # Optionally, you could run the management command here as a fallback
            # from django.core.management import call_command
            # call_command('generate_blog_metadata')
            # and then try to load the file again.
            # For now, we'll just log the error and return an empty list.
        except Exception as e:
            logger.error(f"An unexpected error occurred while loading blog posts: {e}")
            raise

        context["blog_slugs"] = json.dumps(slugs)
        return context


class BlogPostView(StaticIshView):
    """Individual blog post page loaded from markdown files."""

    template_name = "blog_post.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        slug = kwargs.get("slug", "")
        # A made-up slug must 404, not render an empty post page.
        if not re.match(r"^[a-zA-Z0-9_-]+$", slug) or not agent_docs._static_path(
            f"blog/{slug}.md"
        ):
            raise Http404("No such blog post")

        post_info: BlogPostMetadata = {}
        for post in agent_docs._blog_posts():
            if post.get("slug") == slug:
                post_info = typing.cast(BlogPostMetadata, post)
                break
        else:
            logger.info(f"Blog post metadata not found for slug: {slug}")

        context.update(
            {
                "slug": slug,
                "post_title": post_info.get("title"),
                "post_excerpt": post_info.get("excerpt"),
                "json_ld": render_json_ld(
                    blog.blog_posting_json_ld(dict(post_info), slug)
                ),
            }
        )
        return context


class PrivacyPolicyView(StaticIshView):
    """Privacy policy page."""

    template_name = "privacy_policy.html"

    def get_context_data(self, **kwargs):
        return {"title": "Privacy Policy"}


class MHMDAView(StaticIshView):
    """My Health My Data Act consumer privacy notice page."""

    template_name = "mhmda.html"

    def get_context_data(self, **kwargs):
        return {"title": "Consumer Health Data Privacy Notice"}


class TermsOfServiceView(StaticIshView):
    """Terms of service page."""

    template_name = "tos.html"

    def get_context_data(self, **kwargs):
        return {"title": "Terms of Service"}


class ContactView(StaticIshView):
    """Contact us page."""

    template_name = "contact.html"

    def get_context_data(self, **kwargs):
        return {"title": "Contact Us"}


class FAQView(StaticIshView):
    """Frequently asked questions page."""

    template_name = "faq.html"

    def get_context_data(self, **kwargs):
        return {"title": "Frequently Asked Questions"}


class MedicaidFAQView(StaticIshView):
    """FAQ page specifically for Medicaid work requirements."""

    template_name = "faq_post.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        slug = "medicaid-work-requirements-faq"

        # Validate slug and load FAQ content from static file
        if not re.match(r"^[a-zA-Z0-9_-]+$", slug):
            logger.warning(f"Invalid slug format: {slug}")
            context.update({"slug": slug, "faq_title": None, "faq_excerpt": None})
            return context

        try:
            # Securely find the path to the FAQ markdown file.
            staticfiles_storage.path(f"faq/{slug}.md")
            context.update(
                {
                    "title": "Medicaid Work Requirements FAQ",
                    "slug": slug,
                    "faq_title": "Medicaid Work Requirements FAQ",
                    "faq_excerpt": "Frequently asked questions about Medicaid work requirements and how they may affect your healthcare coverage eligibility.",
                }
            )
        except Exception:
            logger.warning(f"FAQ markdown file not found for slug: {slug}")
            context.update({"slug": slug, "faq_title": None, "faq_excerpt": None})

        return context


class SMTPDomainFAQView(StaticIshView):
    """FAQ page about SMTP domain impersonation claims."""

    template_name = "faq_post.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        slug = "smtp-domain-snowjob"

        # Validate slug and load FAQ content from static file
        if not re.match(r"^[a-zA-Z0-9_-]+$", slug):
            logger.warning(f"Invalid slug format: {slug}")
            context.update({"slug": slug, "faq_title": None, "faq_excerpt": None})
            return context

        try:
            # Securely find the path to the FAQ markdown file.
            staticfiles_storage.path(f"faq/{slug}.md")
            context.update(
                {
                    "title": "SMTP Domain Snowjob FAQ",
                    "slug": slug,
                    "faq_title": "SMTP Domain Snowjob FAQ",
                    "faq_excerpt": "What to do when someone makes false or misleading claims about your SMTP sending domain.",
                }
            )
        except Exception:
            logger.warning(f"FAQ markdown file not found for slug: {slug}")
            context.update({"slug": slug, "faq_title": None, "faq_excerpt": None})

        return context


class ShareDenialView(View):
    """View for sharing denial information."""

    def get(self, request):
        return render(request, "share_denial.html", context={"title": "Share Denial"})


class ShareAppealView(View):
    """View for sharing appeal text with the community."""

    def get(self, request):
        return render(request, "share_appeal.html", context={"title": "Share Appeal"})

    def post(self, request):
        form = core_forms.ShareAppealForm(request.POST)
        if not form.is_valid():
            return HttpResponse(status=400)
        # The case's id, email and secret together, as ChooseAppealHelper
        # checks them. The page is the same whether or not a case matches.
        denial = models.Denial.objects.filter(
            denial_id=form.cleaned_data["denial_id"],
            hashed_email=models.Denial.get_hashed_email(form.cleaned_data["email"]),
            semi_sekret=form.cleaned_data["semi_sekret"],
        ).first()
        if denial is not None:
            denial.appeal_text = form.cleaned_data["appeal_text"]
            denial.save()
            # arbitrary_text: what is shared may never have been a draft, so
            # the model is never inferred from the denial's drafts.
            common_view_logic.mark_proposal_chosen(
                denial,
                form.cleaned_data["appeal_text"],
                editted=True,
                arbitrary_text=True,
            )
        return render(request, "thankyou.html")


DELETE_CONFIRMATION_SUBJECT = (
    "Fight Health Insurance: Confirm your data deletion request"
)


def send_delete_confirmation_email(email: str, token: str) -> None:
    """Send email asking user to confirm data deletion request."""
    params = urlencode({"token": token, "email": email}, quote_via=quote)
    confirmation_link = (
        f"https://{settings.FIGHT_HEALTH_INSURANCE_DOMAIN}/confirm-delete?{params}"
    )
    if is_blocked_email(email):
        logger.info(
            f"Skipping delete confirmation to blocked address: "
            f"{mask_email_for_logging(email)}"
        )
        return
    # To the person alone, with no staff copy: the link carries the token and
    # the address that confirm the deletion.
    build_fallback_email(
        DELETE_CONFIRMATION_SUBJECT,
        "delete_data_confirmation",
        {"confirmation_link": confirmation_link, "email": email},
        email,
    ).send()


def request_data_deletion(email: str) -> None:
    """Create a delete token for the given email and send a confirmation email."""
    hashed_email = models.Denial.get_hashed_email(email)
    # Replace any existing token for this email so only one link is live.
    DeleteToken.objects.filter(hashed_email=hashed_email).delete()
    delete_token = DeleteToken(hashed_email=hashed_email)
    delete_token.save()
    send_delete_confirmation_email(email, str(delete_token.token))


class RemoveDataView(View):
    """View for users to request deletion of their data.

    Sends a confirmation email with a secure token link instead of
    immediately deleting data, to verify email ownership.
    """

    def get(self, request):
        return render(
            request,
            "remove_data.html",
            context={
                "title": "Remove My Data",
                "form": core_forms.PublicDeleteDataForm(),
            },
        )

    def post(self, request):
        form = core_forms.PublicDeleteDataForm(request.POST)

        if form.is_valid():
            request_data_deletion(form.cleaned_data["email"])
            return render(
                request,
                "delete_data_email_sent.html",
                context={
                    "title": "Check Your Email",
                    "delete_confirmation_subject": DELETE_CONFIRMATION_SUBJECT,
                    "support_email": settings.DEFAULT_FROM_EMAIL,
                },
            )

        return render(
            request,
            "remove_data.html",
            context={
                "title": "Remove My Data",
                "form": form,
            },
        )


class ConfirmDeleteDataView(View):
    """View that handles the email confirmation link for data deletion.

    GET shows a confirmation page; POST performs the actual deletion.
    This two-step approach prevents email scanners and link prefetch
    bots from triggering deletion by following the emailed link.
    Its pages load no trackers: the link carries the email and the token.
    """

    def _error_response(self, request, error_message):
        return render(
            request,
            "remove_data.html",
            context={
                "title": "Remove My Data",
                "form": core_forms.PublicDeleteDataForm(),
                "error": error_message,
                "no_third_party_scripts": True,
            },
        )

    def _validate_token(self, token_str, email):
        """Validate token and email, return (delete_token, error_message) tuple."""
        if not token_str or not email:
            return None, "Invalid confirmation link. Please try again."
        # Normalize email for consistent hashing
        email_normalized = email.strip().lower()
        hashed_email = models.Denial.get_hashed_email(email_normalized)
        # Check if this token was already used
        if UsedDeleteToken.objects.filter(token=token_str).exists():
            return (
                None,
                "This confirmation link has already been used. "
                "Your data has been deleted. "
                "If you need to delete additional data, please request a new link.",
            )
        try:
            delete_token = DeleteToken.objects.get(
                token=token_str, hashed_email=hashed_email
            )
        except DeleteToken.DoesNotExist:
            return (
                None,
                "Invalid confirmation link. Please request a new one.",
            )
        if delete_token.expires_at < timezone.now():
            delete_token.delete()
            return None, "This confirmation link has expired. Please request a new one."
        return delete_token, None

    def get(self, request):
        token_str = request.GET.get("token")
        email = request.GET.get("email")
        delete_token, error = self._validate_token(token_str, email)
        if error:
            return self._error_response(request, error)
        # Use normalized email in the template for POST consistency
        email_normalized = email.strip().lower() if email else email
        return render(
            request,
            "confirm_delete.html",
            context={
                "title": "Confirm Data Deletion",
                "email": email_normalized,
                "token": token_str,
                "no_third_party_scripts": True,
            },
        )

    def post(self, request):
        token_str = request.POST.get("token")
        email = request.POST.get("email")
        delete_token, error = self._validate_token(token_str, email)
        if error:
            return self._error_response(request, error)
        email_normalized = email.strip().lower() if email else email
        hashed_email = models.Denial.get_hashed_email(email_normalized)
        # Commit token and deletion together so a failed deletion keeps the link usable.
        with transaction.atomic():
            # Record the token as used; if another request already recorded it, abort
            _used_token, created = UsedDeleteToken.objects.get_or_create(
                token=delete_token.token,
                defaults={"hashed_email": hashed_email},
            )
            if created:
                RemoveDataHelper.remove_data_for_email(email_normalized)
                delete_token.delete()
        if not created:
            return self._error_response(
                request,
                "This confirmation link has already been used. "
                "Your data has been deleted. "
                "If you need to delete additional data, please request a new link.",
            )
        # The browser's session holds their email too.
        request.session.flush()
        return render(
            request,
            "removed_data.html",
            context={
                "title": "Remove My Data",
                "no_third_party_scripts": True,
            },
        )


class RecommendAppeal(View):
    """View for recommending appeal templates (placeholder)."""

    def post(self, request):
        return render(request, "")


def suggest_insurers(form: forms.Form, denial: models.Denial) -> None:
    """Offer the likeliest companies as choices on the review page."""
    form.fields["insurance_company_obj"].widget.suggest(
        company.pk for company in insurance_company_names.suggestions_for(denial)
    )


def suggest_insurers_again(form: forms.Form) -> None:
    """The same, on the page a posted form comes back to with an error."""
    try:
        denial = models.Denial.objects.filter(
            denial_id=form.data.get("denial_id") or 0,
            semi_sekret=form.data.get("semi_sekret") or "",
            hashed_email=models.Denial.get_hashed_email(form.data.get("email") or ""),
        ).first()
    except (ValueError, TypeError):
        return
    if denial is not None:
        suggest_insurers(form, denial)


def review_form(
    denial,
    email: str,
    procedure,
    *,
    date_from_letter: bool,
    default_condition: str = "",
) -> core_forms.PostInferedForm:
    """The review page's form, starting from what the denial row holds.

    Every field the row has a value for starts with it, so the person checks
    what we know rather than typing it again. On the way forward from reading
    the letter (``date_from_letter``), the denial date is also read from the
    letter, on this server and with nothing sent anywhere, when the row has
    none and the letter states it plainly (see denial_triage.letter_date). A
    field filled from the letter says so under it. The way back from the next
    step comes after the person has answered this page, so it shows the row
    as they left it: a date they cleared stays blank.

    ``default_condition`` is the condition a treatment guide or an assistant
    handoff carried. It fills the diagnosis only when the row has none and
    the person did not empty it here before (form_valid keeps it).

    On the way forward the letter's triage (ml/denial_triage.suggestions)
    also pre-ticks the denial types it names and, when the row has none, the
    plan source, each marked as read from the letter. What the person leaves
    ticked is saved by find_next_steps and is what every later step reads.
    The way back shows the row as they left it, so an unticked suggestion
    stays unticked.
    """
    from_letter = []
    denial_date = denial.denial_date
    denial_types = list(denial.denial_type.all())
    plan_sources = list(denial.plan_source.all())
    if date_from_letter:
        if denial_date is None:
            denial_date = denial_triage.letter_date(
                denial.denial_text, timezone.localdate()
            )
            if denial_date is not None:
                from_letter.append("denial_date")
        suggested = denial_triage.suggestions(
            denial, min_confidence=denial_triage.SUGGEST_CONFIDENCE
        )
        if suggested.denial_type_names:
            have = {denial_type.pk for denial_type in denial_types}
            extra = [
                denial_type
                for denial_type in models.DenialTypes.objects.filter(
                    name__in=suggested.denial_type_names
                )
                if denial_type.pk not in have
            ]
            if extra:
                denial_types += extra
                from_letter.append("denial_type")
        if suggested.plan_source_name and not plan_sources:
            plan_sources = list(
                models.PlanSource.objects.filter(name=suggested.plan_source_name)[:1]
            )
            if plan_sources:
                from_letter.append("plan_source")
    form = core_forms.PostInferedForm(
        initial={
            "denial_type": denial_types,
            "denial_id": denial.denial_id,
            "email": email,
            "your_state": denial.your_state,
            "procedure": procedure,
            "diagnosis": denial.diagnosis
            or ("" if denial.cleared_on_review("diagnosis") else default_condition),
            "semi_sekret": denial.semi_sekret,
            "insurance_company": denial.insurance_company,
            "plan_id": denial.plan_id,
            "claim_id": denial.claim_id,
            "date_of_service": denial.date_of_service,
            "employer_name": denial.employer_name,
            "other_insurance": denial.other_insurance,
            "other_plan_source": denial.other_plan_source_id,
            "other_insurance_company": denial.other_insurance_company,
            "denial_date": denial_date,
            "plan_source": plan_sources,
            "insurance_company_obj": denial.insurance_company_obj_id,
            "insurance_plan_obj": denial.insurance_plan_obj_id,
            "denial_type_text": denial.denial_type_text,
        }
    )
    suggest_insurers(form, denial)
    form.initial["shown_filled"] = " ".join(
        name for name in core_forms.REVIEW_CLEARABLE_FIELDS if form.initial[name]
    )
    if from_letter:
        hint = from_your_letter_hint()
        for name in from_letter:
            append_help_text(form.fields[name], hint)
    # The appeal deadline the letter appears to give, beside the date it is
    # counted from; empty unless TYPESAFE_DEADLINE_SHOW_ENABLED is on and the
    # triage is confident, current and still ahead.
    deadline_note = denial_triage.deadline_sentence_if_enabled(
        denial, timezone.localdate()
    )
    if deadline_note:
        append_help_text(form.fields["denial_date"], deadline_note)
    return form


class CategorizeReview(View):
    """View for the categorize/review page that supports GET for back navigation."""

    def get(self, request):
        """Handle GET requests for back navigation to categorize/review page."""
        denial_ref = denial_ref_from_query(request)
        denial_id = denial_ref.get("denial_id")
        email = denial_ref.get("email")
        semi_sekret = denial_ref.get("semi_sekret")

        if not denial_id or not email or not semi_sekret:
            return unresolved_denial_ref_response(request)

        # Validate denial exists
        try:
            denial = models.Denial.objects.get(
                denial_id=denial_id, semi_sekret=semi_sekret
            )
        # ValueError/TypeError: a mangled back-nav URL with a non-integer
        # denial_id raises from the field's to_python -- same recovery as a
        # missing denial, not a 500.
        except (models.Denial.DoesNotExist, ValueError, TypeError):
            return unresolved_denial_ref_response(request)

        # Check for microsite default procedure in session
        procedure = denial.procedure
        default_procedure = request.session.get("default_procedure", "")
        microsite_title = request.session.get("microsite_title", "")
        used_default_procedure = False

        if (
            not procedure
            and default_procedure
            and not denial.cleared_on_review("procedure")
        ):
            procedure = default_procedure
            used_default_procedure = True

        form = review_form(
            denial,
            email,
            procedure,
            date_from_letter=False,
            default_condition=request.session.get("default_condition", ""),
        )

        context = {
            "post_infered_form": form,
            "upload_more": True,
            "current_step": 5,
            "back_url": build_back_url(request, "dvc", denial_id, email, semi_sekret),
            "back_label": "Back to plan documents",
        }

        # Add microsite prefill note if applicable
        if used_default_procedure and microsite_title:
            context["microsite_prefill_note"] = True
            context["microsite_title"] = microsite_title
            context["default_procedure"] = default_procedure

        return render(
            request,
            "categorize.html",
            context=context,
        )


class FindNextSteps(View):
    """View for determining and displaying next steps after denial categorization."""

    def get(self, request):
        """Handle GET requests for back navigation to outside_help/questions page."""
        denial_ref = denial_ref_from_query(request)
        denial_id = denial_ref.get("denial_id")
        email = denial_ref.get("email")
        semi_sekret = denial_ref.get("semi_sekret")

        if not denial_id or not email or not semi_sekret:
            return unresolved_denial_ref_response(request)

        # Validate denial exists
        try:
            denial = models.Denial.objects.get(
                denial_id=denial_id, semi_sekret=semi_sekret
            )
        # ValueError/TypeError: a mangled back-nav URL with a non-integer
        # denial_id raises from the field's to_python -- same recovery as a
        # missing denial, not a 500.
        except (models.Denial.DoesNotExist, ValueError, TypeError):
            return unresolved_denial_ref_response(request)

        # Get the next step info based on denial
        next_step_info = (
            common_view_logic.FindNextStepsHelper.find_next_steps_for_denial(
                denial, email
            )
        )
        denial_ref_form = core_forms.DenialRefForm(
            initial={
                "denial_id": denial_id,
                "email": email,
                "semi_sekret": semi_sekret,
            }
        )
        return render(
            request,
            "outside_help.html",
            context={
                "outside_help_details": next_step_info.outside_help_details,
                "combined": next_step_info.combined_form,
                "questions_outcome": next_step_info.questions_outcome,
                "denial_form": denial_ref_form,
                "pharmacy_suggestion": next_step_info.pharmacy_coupon_suggestion,
                "financial_assistance": next_step_info.financial_assistance,
                "appeal_deadline_note": next_step_info.appeal_deadline_note,
                "answers_action": next_step_info.answers_action,
                "current_step": 6,
                "back_url": build_back_url(
                    request, "categorize_review", denial_id, email, semi_sekret
                ),
                "back_label": "Back to review",
            },
        )

    @llm_usage.http_entry()
    def post(self, request):
        form = core_forms.PostInferedForm(request.POST)
        if form.is_valid():
            denial_id = form.cleaned_data["denial_id"]
            email = form.cleaned_data["email"]

            try:
                next_step_info = common_view_logic.FindNextStepsHelper.find_next_steps(
                    **form.cleaned_data
                )
            except models.Denial.DoesNotExist:
                # Stale/mismatched (denial_id, email, semi_sekret) -- e.g. a
                # resubmitted old tab, or data deleted between steps. This
                # used to 500 on the loading page, a hard dead end with no
                # back link; recover the same way the GET path does.
                logger.warning(
                    f"FindNextSteps: no denial for id {denial_id} with "
                    f"supplied email/semi_sekret; redirecting to scan"
                )
                return redirect("scan")
            intake_resume.note_step(denial_id, "find_next_steps")
            denial_ref_form = core_forms.DenialRefForm(
                initial={
                    "denial_id": denial_id,
                    "email": email,
                    "semi_sekret": next_step_info.semi_sekret,
                }
            )
            return render(
                request,
                "outside_help.html",
                context={
                    "outside_help_details": next_step_info.outside_help_details,
                    "combined": next_step_info.combined_form,
                    "questions_outcome": next_step_info.questions_outcome,
                    "denial_form": denial_ref_form,
                    "pharmacy_suggestion": next_step_info.pharmacy_coupon_suggestion,
                    "financial_assistance": next_step_info.financial_assistance,
                    "appeal_deadline_note": next_step_info.appeal_deadline_note,
                    "answers_action": next_step_info.answers_action,
                    "current_step": 6,
                    "back_url": build_back_url(
                        request,
                        "categorize_review",
                        denial_id,
                        email,
                        next_step_info.semi_sekret,
                    ),
                    "back_label": "Back to review",
                },
            )

        # If not valid take the user back.
        suggest_insurers_again(form)
        # Keep the navigation chain alive on the re-render: without back_url
        # the template's only offer is "Start over with a new denial", turning
        # a fixable validation error (e.g. an expired captcha) into a restart.
        _ref = request.POST
        _back = None
        if _ref.get("denial_id") and _ref.get("email") and _ref.get("semi_sekret"):
            _back = build_back_url(
                request, "dvc", _ref["denial_id"], _ref["email"], _ref["semi_sekret"]
            )
        return render(
            request,
            "categorize.html",
            context={
                "post_infered_form": form,
                "upload_more": True,
                "current_step": 5,
                "back_url": _back,
                "back_label": "Back to plan documents",
            },
        )


class GenerateAppealLoading(View):
    """Interim loading screen in front of generate_appeal while the optional
    follow-up round (ml/followup_questions.py) could still be asked: that
    check waits on models before the next page can render."""

    def post(self, request):
        form = core_forms.DenialRefForm(request.POST)
        if not form.is_valid():
            # The same recovery as GenerateAppeal.post.
            logger.debug(f"GenerateAppealLoading: invalid ref form {form.errors}")
            return redirect("scan")
        return render(
            request,
            "find_next_steps_loading.html",
            context={
                "payload": request.POST,
                "next_action": "generate_appeal",
                "loading_title": "Checking Your Answers",
                "loading_message": (
                    "Checking whether we have what we need for your appeal..."
                ),
                "slow_message": (
                    "This one is taking longer than usual. We are asking whether "
                    "your answers leave anything your appeal needs. The page "
                    "moves on by itself as soon as we know, and your appeal is "
                    "written either way."
                ),
                "current_step": 6,
                "back_url": build_back_url(
                    request,
                    "find_next_steps",
                    form.cleaned_data["denial_id"],
                    form.cleaned_data["email"],
                    form.cleaned_data["semi_sekret"],
                ),
                "back_label": "Back to questions",
            },
        )


class FindNextStepsLoading(View):
    """Interim loading screen before the questions page is rendered."""

    def post(self, request):
        form = core_forms.PostInferedLoadingForm(request.POST)
        if not form.is_valid():
            suggest_insurers_again(form)
            # Same navigation-preserving re-render as FindNextSteps.post.
            _ref = request.POST
            _back = None
            if _ref.get("denial_id") and _ref.get("email") and _ref.get("semi_sekret"):
                _back = build_back_url(
                    request,
                    "dvc",
                    _ref["denial_id"],
                    _ref["email"],
                    _ref["semi_sekret"],
                )
            return render(
                request,
                "categorize.html",
                context={
                    "post_infered_form": form,
                    "upload_more": True,
                    "current_step": 5,
                    "back_url": _back,
                    "back_label": "Back to plan documents",
                },
            )

        return render(
            request,
            "find_next_steps_loading.html",
            context={
                "payload": request.POST,
                "current_step": 6,
                "back_url": build_back_url(
                    request,
                    "categorize_review",
                    form.cleaned_data["denial_id"],
                    form.cleaned_data["email"],
                    form.cleaned_data["semi_sekret"],
                ),
                "back_label": "Back to review",
            },
        )


def add_pubmed_article_fields(
    fax_form, candidate_articles, chosen_pmids: typing.Optional[set[str]] = None
) -> None:
    """Offer up to six PubMed articles on the fax form, one box each.

    Every box starts ticked on the first visit, except an article Jev judged
    off topic or against the treatment (``judged_drop``, set by
    candidate_articles), which is offered unticked. ``chosen_pmids`` is for
    the page a cancelled fax payment returns to: it ticks only the articles
    the person had left ticked, so sending again sends what they chose.
    """
    if candidate_articles is None:
        return
    for article in candidate_articles[0:6]:
        pmid = article.pmid or ""
        if not pmid:
            # fax_views.form_valid round-trips the pmid through the key
            # `pubmed_<pmid>`; without a pmid the submission is useless
            # and empty keys collide across articles.
            continue
        title = article.title or ""
        link = f"https://www.ncbi.nlm.nih.gov/pubmed/{quote(pmid, safe='')}"
        label = mark_safe(
            f"Include Summary* of PubMed Article "
            f"<a href='{link}'>{html.escape(title)} -- {html.escape(pmid)}</a>"
        )
        fax_form.fields["pubmed_" + pmid] = forms.BooleanField(
            label=label,
            required=False,
            initial=(
                not getattr(article, "judged_drop", False)
                if chosen_pmids is None
                else pmid in chosen_pmids
            ),
        )


class ChooseAppeal(View):
    """View for selecting and finalizing appeal text before sending."""

    @staticmethod
    def _appeals_page_for(request) -> typing.Optional[str]:
        """The appeals page of the case this post names, if that case exists.

        Someone who emptied the letter before choosing it still has their
        drafts, so they go back to those rather than to a new upload.
        """
        ref = core_forms.DenialRefForm(request.POST)
        if not ref.is_valid():
            return None
        denial_id = ref.cleaned_data["denial_id"]
        email = ref.cleaned_data["email"]
        semi_sekret = ref.cleaned_data["semi_sekret"]
        if not models.Denial.objects.filter(
            denial_id=denial_id,
            hashed_email=models.Denial.get_hashed_email(email),
            semi_sekret=semi_sekret,
        ).exists():
            return None
        return build_back_url(request, "generate_appeal", denial_id, email, semi_sekret)

    def post(self, request):
        form = core_forms.ChooseAppealForm(request.POST)

        if not form.is_valid():
            # A bare `return` was a 500 ("view didn't return an
            # HttpResponse"). This fires for real users: clearing the appeal
            # textarea before submitting makes appeal_text fail validation.
            logger.debug(f"ChooseAppeal: invalid form {form.errors}")
            return redirect(self._appeals_page_for(request) or "scan")

        (
            appeal_fax_number,
            insurance_company,
            candidate_articles,
        ) = common_view_logic.ChooseAppealHelper.choose_appeal(**form.cleaned_data)

        appeal_info_extracted = ""
        fax_form = core_forms.FaxForm(
            initial={
                "denial_id": form.cleaned_data["denial_id"],
                "email": form.cleaned_data["email"],
                "semi_sekret": form.cleaned_data["semi_sekret"],
                "fax_phone": appeal_fax_number,
                "insurance_company": insurance_company,
            }
        )
        # Add the possible articles for inclusion
        add_pubmed_article_fields(fax_form, candidate_articles)

        # choose_appeal hands back the fax details, not the denial, so the
        # regulator-letters callout reads the row itself. A denial the triple
        # does not name (None) leaves the callout at its normal size.
        from fighthealthinsurance.escalation_addresses import (
            regulator_escalation_reasons,
        )

        denial = common_view_logic.get_denial_for_action(
            form.cleaned_data["denial_id"],
            form.cleaned_data["email"],
            form.cleaned_data["semi_sekret"],
        )
        regulator_reasons = (
            regulator_escalation_reasons(denial) if denial is not None else []
        )

        return render(
            request,
            "appeal.html",
            context={
                "regulator_reasons": regulator_reasons,
                "appeal": form.cleaned_data["appeal_text"],
                "user_email": form.cleaned_data["email"],
                "denial_id": form.cleaned_data["denial_id"],
                "semi_sekret": form.cleaned_data["semi_sekret"],
                "follow_up_path": denial and denial.follow_up_path(),
                "appeal_info_extract": appeal_info_extracted,
                "fax_form": fax_form,
                "current_step": 8,
                "back_url": build_back_url(
                    request,
                    "generate_appeal",
                    form.cleaned_data["denial_id"],
                    form.cleaned_data["email"],
                    form.cleaned_data["semi_sekret"],
                ),
                "back_label": "Back to appeals",
                "fhi_always_restore": True,  # Always restore PII from localStorage
            },
        )


class GenerateAppeal(View):
    """View for generating appeal letters using ML models."""

    @staticmethod
    def _yes_no_answers(
        denial, posted: typing.Mapping[str, typing.Any]
    ) -> dict[str, str]:
        """What to store for each yes/no question the page rendered.

        "Yes" or "No" for a question the person answered, and "" for "Not
        sure" (or nothing posted at all, as an older page with checkboxes
        sends for an unticked box). A blank is never stored: it withdraws
        whatever was stored before, so an answer taken back to "Not sure"
        stops reaching the appeal prompt, which reads ``qa_context`` as
        prose. That is the fix for an unticked box being stored as "False"
        and telling the model ``in_network:False`` for someone who did not
        know.

        Nothing is excluded by name: the page itself is the ownership
        boundary. ``in_network`` is the one reserved key that is also a
        question here, and ``InsuranceQuestions.__init__`` removes that
        field whenever the review step owns it (``prof_pov``).
        """
        try:
            question_forms = (
                common_view_logic.FindNextStepsHelper._build_question_forms(denial)
            )
            answers: dict[str, str] = {}
            for question_form in question_forms:
                for name, field in question_form.fields.items():
                    if not isinstance(field, YesNoNotSureField):
                        continue
                    answer = yes_no_answer(posted.get(name))
                    answers[name] = "" if answer is None else YES_NO_STORED[answer]
            return answers
        except Exception as e:
            logger.opt(exception=True).warning(
                f"Could not read the yes/no answers for denial "
                f"{getattr(denial, 'denial_id', '?')}: {e}"
            )
            return {}

    @staticmethod
    def _superseded_answers(denial, posted: dict[str, str]) -> list[str]:
        """Answer keys the question forms say this post makes stale
        (``InsuranceQuestions.superseded_answers``)."""
        try:
            stale: list[str] = []
            question_forms = (
                common_view_logic.FindNextStepsHelper._build_question_forms(denial)
            )
            for question_form in question_forms:
                superseded = getattr(question_form, "superseded_answers", None)
                if callable(superseded):
                    stale.extend(superseded(posted))
            return stale
        except Exception as e:
            logger.opt(exception=True).warning(
                f"Could not work out which answers were superseded for "
                f"denial {getattr(denial, 'denial_id', '?')}: {e}"
            )
            return []

    @staticmethod
    def _appeals_context(
        *, request, denial, denial_id: str, email: str, semi_sekret: str, elems: dict
    ) -> dict:
        from fighthealthinsurance.escalation_addresses import (
            regulator_escalation_reasons,
        )

        return {
            # Raw dict; appeals.html serializes it with |json_script. The old
            # json.dumps + {% autoescape off %} pair let any user-typed answer
            # containing "</script>" terminate the inline script and freeze
            # the page on the spinner forever.
            "form_context": elems,
            "user_email": email,
            "denial_id": denial_id,
            "semi_sekret": semi_sekret,
            "current_step": 7,
            "use_external": denial.use_external,
            # Why a regulator should hear about this denial, if anything says
            # so; the regulator-letters callout grows when there is a reason.
            "regulator_reasons": regulator_escalation_reasons(denial),
            "back_url": build_back_url(
                request, "find_next_steps", denial_id, email, semi_sekret
            ),
            "back_label": "Back to questions",
        }

    def get(self, request):
        """Handle GET requests for back navigation to appeals page."""
        denial_ref = denial_ref_from_query(request)
        denial_id = denial_ref.get("denial_id")
        email = denial_ref.get("email")
        semi_sekret = denial_ref.get("semi_sekret")

        if not denial_id or not email or not semi_sekret:
            return unresolved_denial_ref_response(request)

        # Validate denial exists
        try:
            denial = models.Denial.objects.get(
                denial_id=denial_id, semi_sekret=semi_sekret
            )
        # ValueError/TypeError: a mangled back-nav URL with a non-integer
        # denial_id raises from the field's to_python -- same recovery as a
        # missing denial, not a 500.
        except (models.Denial.DoesNotExist, ValueError, TypeError):
            return unresolved_denial_ref_response(request)

        # Build form context from denial
        elems = {
            "denial_id": denial_id,
            "email": email,
            "semi_sekret": semi_sekret,
        }

        return render(
            request,
            "appeals.html",
            context=self._appeals_context(
                request=request,
                denial=denial,
                denial_id=denial_id,
                email=email,
                semi_sekret=semi_sekret,
                elems=elems,
            ),
        )

    def post(self, request):
        form = core_forms.DenialRefForm(request.POST)
        if not form.is_valid():
            # Same recovery as the GET path: a bare `return` here was a 500
            # ("view didn't return an HttpResponse") that dead-ended the flow
            # right before appeal generation.
            logger.debug(f"GenerateAppeal: invalid ref form {form.errors}")
            return redirect("scan")

        logger.debug("Finishing up prior to appeal gen.")
        denial_id = form.cleaned_data["denial_id"]
        email = form.cleaned_data["email"]
        try:
            denial = models.Denial.objects.filter(
                denial_id=denial_id,
                hashed_email=models.Denial.get_hashed_email(email),
                semi_sekret=form.cleaned_data["semi_sekret"],
            ).get()
        except models.Denial.DoesNotExist:
            # Stale/mismatched (denial_id, email, semi_sekret) triple -- e.g.
            # a resubmitted old tab. The GET path redirects; a 500 here
            # blocked generation for exactly the user most likely to retry.
            logger.warning(
                f"GenerateAppeal: no denial for id {denial_id} with supplied "
                f"email/semi_sekret; redirecting to scan"
            )
            return redirect("scan")

        # We copy _most_ of the input over for the form context
        elems = dict(request.POST)
        # Query dict is of lists
        elems = dict((k, v[0]) for k, v in elems.items())
        try:
            # The follow-ups after the generated set, so a positional key
            # from an older page still resolves against the generated set.
            generated_questions: list = list(
                denial.generated_questions or []
            ) + common_view_logic.FindNextStepsHelper.followup_rows(denial)
            restricted = [
                "csrfmiddlewaretoken",
                "denial_id",
                "email",
                "semi_sekret",
                "questionnaire",
            ]
            updates: dict[str, str] = {}
            for k, v in elems.items():
                key = k
                # Per-key guard: one unmappable key (a question that is no
                # longer on the denial, a malformed key) must lose only ITS
                # mapping, not every answer the person just typed.
                if k.startswith(GENERATED_QUESTION_PREFIX):
                    question = question_text_for_field(k, generated_questions)
                    if question is None:
                        logger.warning(
                            f"Could not map answer key {k!r} for denial "
                            f"{denial_id}; keeping it under its raw name"
                        )
                    else:
                        key = qa_key_for_question(question)
                if isinstance(v, list):
                    v = v[0]
                    elems[k] = v
                if key in restricted:
                    continue
                updates[key] = v
            yes_no = self._yes_no_answers(denial, posted=elems)
            updates.update(yes_no)
            # This page posts every field it rendered, so a blank where an
            # answer was stored is the person clearing it. merge_qa drops
            # blanks on its own, which is right for the sparse posts other
            # pages send and wrong here.
            stored = load_qa(denial)
            withdrawn = [
                k for k, v in updates.items() if not str(v).strip() and k in stored
            ]
            # An answer once filed under the raw field name (the question was
            # unmappable at the time) shadows the canonical key on Back and
            # survives a clear. Whatever the person does to a question now
            # also retires that older copy.
            for raw in elems:
                if not raw.startswith(GENERATED_QUESTION_PREFIX) or raw not in stored:
                    continue
                question = question_text_for_field(raw, generated_questions)
                if question is not None and raw != qa_key_for_question(question):
                    withdrawn.append(raw)
            # Answers this page's own answers make stale (a hidden box that
            # still posted, an older form's keys): withdrawn, not saved.
            for key in self._superseded_answers(denial, posted=elems):
                updates.pop(key, None)
                withdrawn.append(key)
            # A yes or no taken back to "Not sure" takes the sentence it
            # derived with it ("This is an urgent claim."). Nothing stored
            # answers that question any more, so a background run would not
            # know to withdraw the sentence; the next generation derives it
            # again from whatever the remaining answers still support.
            if any(k in yes_no for k in withdrawn):
                withdrawn.append("medical_context")
            merge_qa(denial, updates, source="appeal_form_post", withdraw=withdrawn)
            denial.save(update_fields=["qa_context"])
        except Exception as e:
            logger.warning(
                f"Error updating qa_context for denial {denial_id} "
                f"keys={sorted(elems.keys())}: {e}"
            )

        # The optional follow-up round (ml/followup_questions.py): when the
        # answers just saved leave something an appeal needs, ask for it
        # before generating.
        followups = common_view_logic.FindNextStepsHelper.followups_after_answers(
            denial, posted=elems.keys()
        )
        if followups:
            return self._render_followups(request, form, denial, followups)

        elems.pop("csrfmiddlewaretoken", None)
        return render(
            request,
            "appeals.html",
            context=self._appeals_context(
                request=request,
                denial=denial,
                denial_id=form.cleaned_data["denial_id"],
                email=form.cleaned_data["email"],
                semi_sekret=form.cleaned_data["semi_sekret"],
                elems=elems,
            ),
        )

    @staticmethod
    def _render_followups(request, form, denial, followups) -> HttpResponse:
        """The follow-up page. It posts back here with everything the
        questions page posted carried along unchanged, so this view saves
        the whole questionnaire again (with the follow-ups' answers added)
        and the appeal is generated from all of it."""
        helper = common_view_logic.FindNextStepsHelper
        followup_form = helper.generated_questions_form(followups, load_qa(denial))
        rendered = set(followup_form.fields)
        carried = [
            (key, value)
            for key, values in request.POST.lists()
            if key != "csrfmiddlewaretoken" and key not in rendered
            for value in values
        ]
        denial_id = form.cleaned_data["denial_id"]
        email = form.cleaned_data["email"]
        semi_sekret = form.cleaned_data["semi_sekret"]
        return render(
            request,
            "followup_questions.html",
            context={
                "followup_form": followup_form,
                "carried": carried,
                "current_step": 6,
                "back_url": build_back_url(
                    request, "find_next_steps", denial_id, email, semi_sekret
                ),
                "back_label": "Back to questions",
            },
        )


class GenerateEscalationPacket(View):
    """Render the regulator-letter generation page (a.k.a. escalation packet).

    Entry point for the "Want to let the regulator know what's going on?"
    flow. Validates the denial, computes the recipient list, and hands the
    page over to a streaming WebSocket-driven UI that fills in one
    editable letter per recipient.
    """

    def _build(self, request, denial_id, email, semi_sekret, picked_state=""):
        from fighthealthinsurance.escalation_addresses import (
            RECIPIENT_DOI,
            get_recipients_for_denial,
            medicaid_plan_needs_state,
            public_plan_overseer,
            state_regulator_applies,
        )
        from fighthealthinsurance.state_help import (
            get_state_help_by_abbreviation,
            get_states_sorted_by_name,
        )

        denial = common_view_logic.get_denial_for_action(denial_id, email, semi_sekret)
        if denial is None:
            # Reads the query string, so a POST with nothing in it gets the
            # plain redirect this has always returned.
            return unresolved_denial_ref_response(request)

        recipients = get_recipients_for_denial(denial)
        has_doi = any(r.recipient_type == RECIPIENT_DOI for r in recipients)
        # Medicaid needs a state to name its agency. For Medicare and the like
        # a state changes nothing, so the page doesn't ask for one.
        for_medicaid = medicaid_plan_needs_state(denial)
        wants_state = for_medicaid or (not has_doi and state_regulator_applies(denial))
        # The page's state picker posts back here. It only fills a state we
        # could not use: a stale picker from another tab never overwrites
        # one the packet already drafts for. A known state is saved on the
        # denial, both the column of record and its mirror as the review page
        # does, because the streaming backend recomputes the recipients from
        # the row.
        picked = (picked_state or "").strip().upper()
        if (
            picked
            and wants_state
            and get_state_help_by_abbreviation(picked) is not None
        ):
            denial.your_state = picked
            denial.state = picked
            denial.save(update_fields=["your_state", "state"])
            recipients = get_recipients_for_denial(denial)
            # A known state is all the page was missing.
            wants_state = False
        # No state on file means no Department of Insurance letter; offer
        # the states so the person can add one instead of losing it.
        state_choices = (
            [(s.abbreviation, s.name) for s in get_states_sorted_by_name()]
            if wants_state
            else []
        )
        recipients_for_template = [
            {
                "recipient_type": r.recipient_type,
                "name": r.name,
                "address": r.address,
                "phone": r.phone,
                "url": r.url,
                "rationale": r.rationale,
            }
            for r in recipients
        ]
        elems = {
            "denial_id": str(denial_id),
            "email": email,
            "semi_sekret": semi_sekret,
        }
        return render(
            request,
            "escalation_packet.html",
            context={
                "form_context": elems,
                "user_email": email,
                "denial_id": denial_id,
                "semi_sekret": semi_sekret,
                "recipients": recipients_for_template,
                "recipients_count": len(recipients_for_template),
                "state_choices": state_choices,
                "state_for_medicaid": for_medicaid,
                "overseer": public_plan_overseer(denial),
                "back_url": build_back_url(
                    request, "generate_appeal", denial_id, email, semi_sekret
                ),
                "back_label": "Back to your appeal",
            },
        )

    def get(self, request):
        denial_ref = denial_ref_from_query(request)
        return self._build(
            request,
            denial_ref.get("denial_id"),
            denial_ref.get("email"),
            denial_ref.get("semi_sekret"),
        )

    def post(self, request):
        return self._build(
            request,
            request.POST.get("denial_id"),
            request.POST.get("email"),
            request.POST.get("semi_sekret"),
            picked_state=request.POST.get("your_state", ""),
        )


class ChooseEscalationLetter(View):
    """Persist the user's edited regulator letter and render the review page."""

    def post(self, request):
        form = core_forms.ChooseEscalationLetterForm(request.POST)
        if not form.is_valid():
            return HttpResponseRedirect(reverse("scan"))

        cleaned = form.cleaned_data
        escalation = common_view_logic.EscalationPacketHelper.save_chosen_letter(
            escalation_uuid=cleaned["escalation_uuid"],
            denial_id=cleaned["denial_id"],
            email=cleaned["email"],
            semi_sekret=cleaned["semi_sekret"],
            letter_text=cleaned["letter_text"],
        )
        if escalation is None:
            return HttpResponseRedirect(reverse("scan"))

        from fighthealthinsurance.escalation_addresses import (
            get_recipients_for_denial,
            sanitize_http_url,
        )

        # Who we'd send this kind of letter to today. The draft can be older
        # than that: saved from a page left open, or its details not refreshed.
        current = next(
            (
                r
                for r in get_recipients_for_denial(escalation.for_denial)
                if r.recipient_type == escalation.recipient_type
                and r.name == escalation.recipient_name
            ),
            None,
        )
        address, phone, url = (
            (current.address, current.phone, current.url)
            if current
            else (
                escalation.recipient_address,
                escalation.recipient_phone,
                escalation.recipient_url,
            )
        )

        return render(
            request,
            "escalation_packet_review.html",
            context={
                "letter_text": escalation.letter_text,
                "recipient_name": escalation.recipient_name,
                "recipient_is_current": current is not None,
                "recipient_address": address,
                "recipient_phone": phone,
                # The stored URL is linkified in the template; never render
                # a non-http(s) scheme as a clickable link.
                "recipient_url": sanitize_http_url(url),
                "recipient_type": escalation.recipient_type,
                "user_email": cleaned["email"],
                "denial_id": cleaned["denial_id"],
                "semi_sekret": cleaned["semi_sekret"],
                "escalation_uuid": cleaned["escalation_uuid"],
            },
        )


class OCRView(View):
    """View for server-side OCR processing of uploaded denial documents."""

    def __init__(self):
        # Load easy ocr reader if possible
        try:
            import easyocr

            self._easy_ocr_reader = easyocr.Reader(["en"], gpu=False)
        except Exception:
            pass

    def get(self, request):
        return render(
            request,
            "server_side_ocr.html",
            context={"form": core_forms.ServerOCRForm(), **_ocr_limits_context()},
        )

    def post(self, request):
        # The boxes come first: no upload is read until they are ticked.
        form = core_forms.ServerOCRForm(request.POST)
        if not form.is_valid():
            return render(
                request,
                "server_side_ocr.html",
                context={"form": form, **_ocr_limits_context()},
            )
        consent.note_server_ocr_consent(request.session, form.cleaned_data)
        try:
            files = dict(request.FILES.lists())
            uploader = files["uploader"]
            # Before any file is read: the count and each file's size, which
            # Django measured as the files arrived, then the visitor's limit.
            # Counted before the size and count checks answer, so an upload
            # refused for them still uses up its place; their reason is the
            # one shown, being the more specific.
            refused = self.refusal(uploader)
            counted = upload_rate_limit.take(request, len(uploader))
            if refused is not None:
                return render_ocr_error(request, refused, form)
            if not counted:
                return render_ocr_error(
                    request, upload_rate_limit.refusal_message(len(uploader)), form
                )
            doc_txt = self._ocr(uploader)
            return render(
                request,
                "scrub.html",
                context={
                    "ocr_result": doc_txt,
                    # Keep the uploader visible: _ocr degrades to "" on an
                    # unreadable scan, and upload_more=False rendered that as
                    # an empty denial box with NO way to try another photo --
                    # the user's only options were retyping the whole letter
                    # or leaving.
                    "upload_more": True,
                },
            )

        except AttributeError:
            return render_ocr_error(request, "Unsupported file", form)

        except KeyError:
            return render_ocr_error(request, "Missing file", form)

    @staticmethod
    def refusal(uploads) -> typing.Optional[str]:
        """Why the upload is refused, or None when it is within the limits.

        Checked before any file is read, from the sizes Django measured as
        the files arrived."""
        if len(uploads) > upload_limits.MAX_OCR_FILES:
            return (
                f"Too many files: up to {upload_limits.MAX_OCR_FILES} images at a time."
            )
        for upload in uploads:
            size = getattr(upload, "size", None)
            if size is not None and size > upload_limits.MAX_OCR_FILE_BYTES:
                return (
                    "File too large: each image can be up to "
                    f"{upload_limits.megabytes(upload_limits.MAX_OCR_FILE_BYTES)}MB."
                )
        return None

    def _ocr(self, uploader):
        def ocr_upload(x):
            # Image.open reads only the header, so the size is known before
            # anything is decoded; an image past the pixel cap is skipped
            # rather than decoded here or by the fallback below. Checked
            # outside the fallback's try: Pillow refuses a huge image with
            # DecompressionBombError, which must not hand it to EasyOCR.
            try:
                img = Image.open(x)
            except Image.DecompressionBombError:
                logger.warning("Skipped an OCR upload over the pixel cap")
                return ""
            except Exception:
                img = None
            if img is not None and (
                img.width * img.height > upload_limits.MAX_OCR_IMAGE_PIXELS
            ):
                logger.warning("Skipped an OCR upload over the pixel cap")
                return ""
            try:
                import pytesseract

                if img is None:
                    raise ValueError("not an image Pillow can read")
                return pytesseract.image_to_string(
                    img, timeout=upload_limits.OCR_SECONDS_PER_IMAGE
                )
            except Exception as e:
                # pytesseract's timeout is a bare RuntimeError naming the
                # timeout (its TesseractError is a RuntimeError too, and that
                # one still falls back): EasyOCR has no time limit, so don't
                # hand it the image that ran out of time.
                if type(e) is RuntimeError and "timeout" in str(e).lower():
                    logger.warning("OCR timed out on an upload")
                    return ""
                easy_ocr_reader = getattr(self, "_easy_ocr_reader", None)
                if easy_ocr_reader is None:
                    # Fail closed to empty OCR text so users can continue manually.
                    return ""

                try:
                    x.seek(0)
                except Exception:
                    # Fall through and let readtext fail closed below.
                    pass

                try:
                    result = easy_ocr_reader.readtext(x.read())
                    return " ".join([text for _, text, _ in result])
                except Exception:
                    # EasyOCR can fail during inference or if stream handling is invalid.
                    return ""

        texts = map(ocr_upload, uploader)
        return "\n".join(texts)


# How long the denial a session is already working on stays reusable.
# Re-POSTing the scrub form (a reload, a back-then-resubmit, a double click)
# is the SAME denial, not a new one -- without reuse every POST minted a
# fresh Denial row AND a fresh multi-day intake journey for it. Bounded so
# that someone returning to the same browser session a day later to start a
# genuinely different denial still gets a new row.
DENIAL_SESSION_REUSE_WINDOW = timedelta(hours=24)

# The intake form's fields in the order scrub.html shows them, each with the
# id of the control a link to it lands on. A page the server sends back lists
# every error at the top of the form in this order, each a link to its field.
INTAKE_FIELD_IDS = {
    "denial_text": "denial_text",
    "email": "email",
    "zip": "store_zip",
    "pii": "pii",
    "privacy": "privacy",
    "tos": "tos",
    "personalonly": "personalonly",
    "store_raw_email": "store_raw_email",
    "use_external_models": "use_external_models",
    "subscribe": "subscribe",
}
# scrub.html also has a message under each of these fields, and the form's
# words for them say which field they are about, so the list gives them
# without the field's label.
INTAKE_FIELDS_WITH_A_MESSAGE = frozenset(
    ("denial_text", "email", "pii", "privacy", "tos", "personalonly")
)


def subscribe_from_appeal_flow(request, email) -> None:
    """Add the person to the mailing list from an intake form that ticked it."""
    # Get name from the POST data (it's not stored in cleaned_data for privacy)
    fname = request.POST.get("fname", "")
    lname = request.POST.get("lname", "")
    name = f"{fname} {lname}".strip()
    referral_source = request.POST.get("referral_source", "")
    referral_source_details = request.POST.get("referral_source_details", "")
    defaults = {
        "comments": "From appeal flow",
        "referral_source": referral_source,
        "referral_source_details": referral_source_details,
    }
    if len(name) > 2:
        defaults["name"] = name
    # Use get_or_create to avoid duplicate subscriptions
    try:
        models.MailingListSubscriber.objects.get_or_create(
            email=email,
            defaults=defaults,
        )
    except Exception as e:
        logger.debug(f"Error subscribing to mailing list: {type(e).__name__}")
        try:
            # Blank values would wipe what an existing subscriber already has.
            updates = {key: value for key, value in defaults.items() if value}
            models.MailingListSubscriber.objects.filter(email=email).update(**updates)
        except Exception as e2:
            logger.warning(f"Error updating subscriber: {type(e2).__name__}")


class InitialProcessView(generic.FormView):
    """
    Initial denial processing view that creates a denial record and begins the appeal flow.

    Handles the first step of the multi-step appeal process: collecting denial text,
    user email, and basic information. Supports microsite integration for prefilled data.
    """

    template_name = "scrub.html"
    form_class = core_forms.DenialForm

    def post(self, request, *args, **kwargs):
        # The assistant whose link filled in this form, when the form carries
        # the key render_site_form kept for it. Read here, used only by
        # form_valid: a submission sent back with an error keeps the key, and
        # the page it gets carries it, so the corrected retry still names the
        # assistant. An earlier review asked that a failed submission not
        # leave the marks for a later, different case, which is why they were
        # once cleared before validation; the key does that now, since only a
        # form carrying it can use it, never the next case the browser sends.
        self.handoff_context = assistant_handoff_views.handoff_context_for(request)
        return super().post(request, *args, **kwargs)

    def get_initial(self):
        """The choices already made for the case the Back link names, so that
        going back doesn't turn outside AI services on again, say."""
        initial = super().get_initial()
        if self.request.method == "GET":
            case = self._continued_case
            if case is not None:
                initial["use_external_models"] = case.use_external
                initial["store_raw_email"] = bool((case.raw_email or "").strip())
        return initial

    @cached_property
    def _continued_case(self) -> typing.Optional[models.Denial]:
        """The case the flow's Back link to this page names (its ?ref=, from
        build_back_url), or None for any other visit to /scan."""
        ref = denial_ref_from_query(self.request)
        if not ref or not is_valid_denial_id(ref.get("denial_id")):
            return None
        return models.Denial.objects.filter(
            denial_id=ref["denial_id"],
            semi_sekret=ref["semi_sekret"],
            hashed_email=models.Denial.get_hashed_email(ref["email"]),
        ).first()

    def get_ocr_result(self) -> typing.Optional[str]:
        if self.request.method == "POST":
            return self.request.POST.get("denial_text", None)
        return None

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        ocr_result = self.get_ocr_result() or ""
        context["upload_more"] = True

        # Hours come from the constant so the page cannot drift from the code.
        context["resume_help"] = bool(self.request.GET.get(RESUME_HELP_QUERY_PARAM))
        context["resume_help_hours"] = DENIAL_REF_IDLE_TTL_SECONDS // 3600

        # Capture microsite parameters from URL for display
        default_procedure = self.request.GET.get("default_procedure", "")
        default_condition = self.request.GET.get("default_condition", "")
        microsite_slug = self.request.GET.get("microsite_slug", "")
        microsite_title = self.request.GET.get("microsite_title", "")

        if default_procedure or default_condition:
            context["default_procedure"] = default_procedure
            context["default_condition"] = default_condition
            context["microsite_slug"] = microsite_slug
            context["microsite_title"] = microsite_title

            # If no OCR result yet, provide default denial text for users
            # coming from microsites who may not have a denial letter
            if not ocr_result:
                if default_procedure and default_condition:
                    ocr_result = f"The patient with {default_condition} was denied {default_procedure}."
                elif default_procedure:
                    ocr_result = f"The patient was denied {default_procedure}."
                elif default_condition:
                    ocr_result = (
                        f"The patient with {default_condition} was denied treatment."
                    )

        context["ocr_result"] = ocr_result

        if self.request.method == "POST":
            # A form an assistant's link filled in, sent back with an error,
            # keeps what it carried for the retry: the treatment and the
            # condition as given (blank too) and the key naming the assistant.
            if self._defaults_given():
                context["default_procedure"] = self.request.POST.get(
                    "default_procedure", ""
                )
                context["default_condition"] = self.request.POST.get(
                    "default_condition", ""
                )
                context["defaults_given"] = True
            handoff = getattr(self, "handoff_context", None)
            if handoff is not None:
                context["assistant_form"] = handoff.key
        else:
            # The flow's Back link, for a case an assistant's link brought
            # in: a key naming that assistant for this case alone.
            continued = self._continued_case
            if continued is not None:
                # The rest of what was picked for it; the form has the others.
                context["case_options"] = {
                    "referral_source": continued.referral_source or "",
                    "referral_source_details": continued.referral_source_details or "",
                }
                key = assistant_handoff_views.mark_continued_form(
                    self.request, continued
                )
                if key is not None:
                    context["assistant_form"] = key

        form = context.get("form")
        error_summary: list[dict[str, str]] = []
        if form is not None and form.is_bound:
            order = list(INTAKE_FIELD_IDS)
            for name in sorted(
                form.errors,
                key=lambda name: order.index(name) if name in order else len(order),
            ):
                field_id = INTAKE_FIELD_IDS.get(name, "")
                label = ""
                if name in form.fields and name not in INTAKE_FIELDS_WITH_A_MESSAGE:
                    label = form[name].label
                error_summary.extend(
                    {
                        "field_id": field_id,
                        "text": f"{label}: {error}" if label else error,
                    }
                    for error in form.errors[name]
                )
        context["error_summary"] = error_summary

        return context

    def get_success_url(self):
        pass

    def _reusable_session_denial(self, email) -> typing.Optional[models.Denial]:
        """The in-progress denial this POST should UPDATE instead of duplicating.

        The scrub form has no Post/Redirect/Get, so a reload re-POSTs it; the
        form also carries no denial id. The session is the only link back to
        the row the user already started, and returning it here is what keeps
        one submission == one Denial == one intake journey (a stable uuid
        makes ``intake-{uuid}`` collide, which Temporal's REJECT_DUPLICATE
        policy and the outbox's unique (denial, event_type) constraint then
        turn into no-ops, and skips the duplicate speculative precompute).

        Reuse only when ALL of these hold:

        * the session names a denial and it still exists;
        * its ``hashed_email`` matches the email on THIS submission -- a
          stale or shared session must never hand one person's denial to
          somebody else;
        * its intake journey has not been completed (no ``FORM_COMPLETED``
          event); a finished journey means the next submission is a new case;
        * it has no drafts (other than held-back reserves) and no appeal: a
          new letter on such a case would sit beside drafts written for the
          old one, whether or not the intake journey is on;
        * it was created within ``DENIAL_SESSION_REUSE_WINDOW``.

        Anything else -- including any lookup error -- returns ``None``, which
        is exactly the previous behaviour (create a fresh denial). Dedupe is
        an optimisation; it must never block a submission.
        """
        session_uuid = self.request.session.get("denial_uuid")
        if not session_uuid or not email:
            return None
        try:
            denial = models.Denial.objects.filter(uuid=str(session_uuid)).first()
            if denial is None:
                return None
            if denial.hashed_email != models.Denial.get_hashed_email(email):
                logger.debug(
                    "Session denial belongs to a different email; creating a new denial"
                )
                return None
            if models.IntakeJourneyEvent.objects.filter(
                denial=denial,
                event_type=models.IntakeJourneyEvent.FORM_COMPLETED,
            ).exists():
                logger.debug(
                    f"Denial {denial.denial_id} already completed its intake "
                    "journey; creating a new denial"
                )
                return None
            if (
                models.ProposedAppeal.objects.filter(
                    for_denial=denial, speculative=False
                ).exists()
                or models.Appeal.objects.filter(for_denial=denial).exists()
            ):
                logger.debug(
                    f"Denial {denial.denial_id} already has drafts; creating a "
                    "new denial"
                )
                return None
            # Nullable on rows predating the column, and a row with no
            # creation time cannot be shown to be recent -- so it isn't.
            created = denial.created
            if created is None or (
                timezone.now() - created > DENIAL_SESSION_REUSE_WINDOW
            ):
                logger.debug(
                    f"Denial {denial.denial_id} is outside the session reuse "
                    "window; creating a new denial"
                )
                return None
            return denial
        except Exception:
            logger.opt(exception=True).warning(
                "Failed to look up the session denial for reuse; "
                "falling back to creating a new one"
            )
            return None

    def _assistant_that_brought(self, denial_id: int) -> typing.Optional[str]:
        """The label of the assistant that brought this case in ("" when its
        link carried no name), or None when the site did.

        An assistant brought it when this form was one its link filled in
        ("Open my appeal form", or "Finish on this site instead" on the chat
        path's terms page), or the flow's Back link rendered for a case one
        brought in, and carries the key the session kept for it (post()
        reads it), and that key is not bound to another case
        (assistant_handoff_views.use_site_form, which binds it to this one).
        A form without one, a plain /scan form included, names no assistant,
        even when it reuses a case one brought in: the same email within the
        reuse window may well be a different denial. The case is still
        finished here, and the Denial's own channel stays "site": that is
        what its model spend is counted against (ml/spend.py).

        The label is what the assistant said it was (mcp_server._client_name):
        analytics only, never an identity, and nothing is allowed or trusted
        by it."""
        handoff: typing.Optional[assistant_handoff_views.SiteForm] = getattr(
            self, "handoff_context", None
        )
        if handoff is None:
            return None
        if not assistant_handoff_views.use_site_form(self.request, handoff, denial_id):
            return None
        return handoff.client

    def _defaults_given(self) -> bool:
        """Whether this form says what the treatment and condition are, blank
        meaning none: one an assistant's link filled in
        (assistant_handoff_views.DEFAULTS_GIVEN_FIELD)."""
        return (
            self.request.POST.get(assistant_handoff_views.DEFAULTS_GIVEN_FIELD) == "1"
        )

    def form_valid(self, form):
        # Legacy doesn't have denial id
        cleaned_data = form.cleaned_data
        if "denial_id" in cleaned_data:
            del cleaned_data["denial_id"]
        # The boxes are recorded against the denial below; personalonly is a
        # gate on the submission, not something the denial keeps.
        agreements = {name: cleaned_data.get(name) for name in consent.BOXES}
        cleaned_data.pop("personalonly", None)

        # Handle mailing list subscription
        if cleaned_data.get("subscribe"):
            subscribe_from_appeal_flow(self.request, cleaned_data.get("email"))

        # Get microsite slug from request if available and validate it
        microsite_slug = self.request.POST.get(
            "microsite_slug"
        ) or self.request.GET.get("microsite_slug", "")
        if microsite_slug:
            from fighthealthinsurance.microsites import is_valid_attribution_slug

            if is_valid_attribution_slug(microsite_slug):
                cleaned_data["microsite_slug"] = microsite_slug
            else:
                logger.warning(f"Invalid microsite_slug received: {microsite_slug}")

        # Capture referral source information from POST data
        referral_source = self.request.POST.get("referral_source", "")
        referral_source_details = self.request.POST.get("referral_source_details", "")
        if referral_source:
            cleaned_data["referral_source"] = referral_source
        if referral_source_details:
            cleaned_data["referral_source_details"] = referral_source_details

        from fhi_users.audit import extract_tracking_info, get_client_ip

        tracking_info = extract_tracking_info(
            request=self.request, is_professional=False
        )
        if str(cleaned_data.get("email", "")).strip().lower() == "testing@example.com":
            tracking_info.ip_address = get_client_ip(self.request)

        # Same person, same in-flight submission (reload / back-and-resubmit)
        # => update the denial they already started rather than minting a
        # duplicate row plus a duplicate intake journey.
        existing_denial = self._reusable_session_denial(cleaned_data.get("email"))
        if existing_denial is not None:
            logger.debug(
                f"Reusing in-progress denial {existing_denial.denial_id} "
                "from the session instead of creating a new one"
            )

        denial_response = common_view_logic.DenialCreatorHelper.create_or_update_denial(
            tracking_info=tracking_info,
            denial=existing_denial,
            **cleaned_data,
        )
        # After, not around, the helper: its outbox work expects no request
        # transaction, so the record is best effort and never blocks the appeal.
        brought_by = self._assistant_that_brought(denial_response.denial_id)
        consent.record_consent(
            denial_response.denial_id,
            agreements,
            channel=(
                consent.CHANNEL_SITE
                if brought_by is None
                else consent.CHANNEL_ASSISTANT
            ),
            finish_in=consent.FINISH_ON_SITE,
            assistant_client=brought_by or "",
        )

        # Store the denial ID in the session to maintain state across the multi-step form process
        # This allows the SessionRequiredMixin to verify the user is working with a valid denial
        if not is_valid_denial_id(denial_response.denial_id):
            logger.error(
                "Invalid denial_id generated in form workflow. "
                f"session_key={session_key_prefix_for_log(self.request.session.session_key)} "
                f"remote_ip={self.request.META.get('REMOTE_ADDR', 'unknown')} "
                f"denial_uuid={denial_response.uuid} denial_id={denial_response.denial_id}"
            )
            raise ValueError("Invalid denial ID generated")

        self.request.session["denial_uuid"] = str(denial_response.uuid)
        self.request.session["denial_id"] = int(denial_response.denial_id)
        # The one request that starts a case in this session: the reference
        # scheme's per-session secret and this case's email are written here,
        # ahead of any page that renders a link, so no later concurrent
        # render has to.
        _denial_ref_fernet(self.request.session, create=True)
        remember_denial_ref_email(
            self.request.session, denial_response.denial_id, cleaned_data["email"]
        )
        intake_resume.note_step(denial_response.denial_id, "hh")

        # Store microsite data in session for prefilling later in the flow
        default_procedure = self.request.POST.get(
            "default_procedure"
        ) or self.request.GET.get("default_procedure", "")
        default_condition = self.request.POST.get(
            "default_condition"
        ) or self.request.GET.get("default_condition", "")
        microsite_slug = self.request.POST.get(
            "microsite_slug"
        ) or self.request.GET.get("microsite_slug", "")
        microsite_title = self.request.POST.get(
            "microsite_title"
        ) or self.request.GET.get("microsite_title", "")

        if default_procedure or default_condition:
            self.request.session["default_procedure"] = default_procedure
            self.request.session["default_condition"] = default_condition
            self.request.session["microsite_slug"] = microsite_slug
            self.request.session["microsite_title"] = microsite_title
        elif existing_denial is None or self._defaults_given():
            # A new case started without a guide's or an assistant's
            # treatment must not inherit one from an earlier case in this
            # session. A resubmission of the same case (the flow's own Back
            # link to /scan carries no treatment) keeps it, unless its form
            # says there is none: a form an assistant's link filled in with
            # both left blank, or cleared on the terms page.
            for key in (
                "default_procedure",
                "default_condition",
                "microsite_slug",
                "microsite_title",
            ):
                self.request.session.pop(key, None)

        # A resubmission reuses the session's denial, so there can already
        # be history to show.
        stored = stored_health_history(denial_response.denial_id)
        form = core_forms.HealthHistory(
            initial={
                "denial_id": denial_response.denial_id,
                "email": cleaned_data["email"],
                "semi_sekret": denial_response.semi_sekret,
                "health_history": stored,
                "health_history_seen": health_history_digest(
                    stored, denial_response.denial_id
                ),
                # This view renders health_history.html too. Without this the
                # box comes up unticked on a resubmission and the next press
                # of Next saves that as their answer.
                "health_history_consent": stored_history_consent(
                    denial_response.denial_id
                ),
            }
        )

        return render(
            self.request,
            "health_history.html",
            context={
                "form": form,
                "next": reverse("hh"),
                "current_step": 2,
                "outside_models_on": outside_models_on(denial_response.denial_id),
                # The reference lets /scan tell the flow's own way back to
                # this case from a new visit (InitialProcessView).
                "back_url": build_back_url(
                    self.request,
                    "scan",
                    denial_response.denial_id,
                    cleaned_data["email"],
                    denial_response.semi_sekret,
                ),
            },
        )


DENIAL_REF_QUERY_PARAM = "ref"


def stored_history_consent(denial_id) -> bool:
    """How the box on health_history.html should render for this case.

    Ticked unless they have been asked and said no, which is also what the
    site does with the history itself while nobody has answered.
    """
    if not denial_id:
        return True
    denial = models.Denial.objects.filter(denial_id=denial_id).first()
    if denial is None:
        return True
    return history_may_be_used(denial)


def outside_models_on(denial_id) -> typing.Optional[bool]:
    """Whether this case may use outside models, for health_history.html's
    note about long records. None when the case cannot be resolved, and the
    page then says neither."""
    if not denial_id:
        return None
    return (
        models.Denial.objects.filter(denial_id=denial_id)
        .values_list("use_external", flat=True)
        .first()
    )


def stored_health_history(denial_id) -> str:
    """What is already saved in ``Denial.health_history`` for this case.

    health_history.html renders this into its textarea. Returns "" when the
    denial cannot be resolved, so a render never fails on a stale reference.
    """
    if not denial_id:
        return ""
    denial = models.Denial.objects.filter(denial_id=denial_id).first()
    if denial is None:
        return ""
    return denial.health_history or ""


def _plan_document_limits_context() -> dict:
    """The plan-document upload limits, for the page's hint."""
    return {
        "max_files": upload_limits.MAX_UPLOAD_FILES,
        "max_file_mb": upload_limits.megabytes(upload_limits.MAX_UPLOAD_FILE_BYTES),
    }


def plan_document_count(denial_id) -> int:
    """How many plan documents are already attached to this case.

    A count rather than a list: PlanDocuments keeps no original filename, so
    there is no name to show. Returns 0 when the denial cannot be resolved.
    """
    if not denial_id:
        return 0
    return models.PlanDocuments.objects.filter(denial__denial_id=denial_id).count()


# The session holds two things for this scheme: a random per-session secret
# the reference key is derived from, and, per case, the email the later
# pages post. A reference is not stored anywhere; it is self-contained.
_DENIAL_REF_KEY_SESSION_KEY = "denial_back_ref_key"
_DENIAL_REF_EMAILS_SESSION_KEY = "denial_back_ref_emails"

# Idle lifetime, not a lifetime from first issue: every resolve and every
# re-render of a link to the same case stamps a fresh expiry, so an appeal
# worked across a day keeps one reference. Owner decision, Melanie
# 2026-09-13: one sitting plus a same-day return, and no absolute cap on top,
# because a cap puts a cliff in the middle of an active appeal. Changing this
# number applies to references minted afterwards; a reference carries its own
# minting time, so one already in a history keeps the window it was minted
# under.
DENIAL_REF_IDLE_TTL_SECONDS = 12 * 60 * 60


def session_gate_enforced() -> bool:
    """Whether ``SessionRequiredMixin`` insists on a session before rendering.

    Off in production on purpose: ``Prod`` sets ``DEBUG = False``, and only
    the test configurations set ``TESTING``. Anything that must hold in
    production therefore cannot sit behind this.
    """
    return bool(settings.DEBUG or os.environ.get("TESTING", False))


def _denial_ref_fernet(session, create: bool) -> typing.Optional[Fernet]:
    """The cipher for this session's references.

    The key is derived from the site secret and a random secret kept in this
    session, so a reference decrypts only in the browser that minted it and
    only while the site secret stands. ``create`` mints the session secret
    when there is none; resolution never creates one, a session without one
    has issued nothing.
    """
    session_secret = session.get(_DENIAL_REF_KEY_SESSION_KEY)
    if not isinstance(session_secret, str) or not session_secret:
        if not create:
            return None
        session_secret = secrets.token_urlsafe(32)
        session[_DENIAL_REF_KEY_SESSION_KEY] = session_secret
    site_secret = settings.SECRET_KEY
    if isinstance(site_secret, str):
        site_secret = site_secret.encode("utf-8")
    key = hmac.new(site_secret, session_secret.encode("utf-8"), hashlib.sha256).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def remember_denial_ref_email(session, denial_id, email: str) -> None:
    """Keep, per case, the email the later pages post.

    Written when the session is bound to a case and again, with the same
    value, whenever a link to it is rendered: a write that repeats the
    value it replaces cannot lose to a concurrent save.
    """
    if denial_id is None or not email:
        return
    emails = session.get(_DENIAL_REF_EMAILS_SESSION_KEY)
    if not isinstance(emails, dict):
        emails = {}
    if emails.get(str(denial_id)) == str(email):
        return
    emails = dict(emails)
    emails[str(denial_id)] = str(email)
    # Reassign rather than mutate in place: Django only notices a session
    # write when a top level key is set.
    session[_DENIAL_REF_EMAILS_SESSION_KEY] = emails


def denial_ref_expiry(session, token: str) -> typing.Optional[float]:
    """When a reference stops resolving, or None for one this session cannot read."""
    fernet = _denial_ref_fernet(session, create=False)
    if fernet is None or not isinstance(token, str) or not token:
        return None
    try:
        minted = fernet.extract_timestamp(token.encode("utf-8"))
    except (InvalidToken, TypeError, ValueError):
        return None
    return float(minted) + DENIAL_REF_IDLE_TTL_SECONDS


def issue_denial_ref_token(
    request, denial_id, email: str, semi_sekret: str
) -> typing.Optional[str]:
    """Mint this session's reference to one case.

    The reference is the case id and its permanent secret, encrypted with a
    key only this session can derive (``_denial_ref_fernet``), carrying its
    own minting time. Nothing about it is stored: a holder of the string in
    another session has ciphertext, and two requests minting at once cannot
    lose each other's work, because there is no shared list to save.

    Privacy note. The session keeps the email the later pages post, per case
    (``remember_denial_ref_email``), in the session store, which is base64
    JSON in django_session and is not encrypted. Once a session expires,
    SESSION_COOKIE_AGE after its last save, the daily purge in
    ``EmailPollingActor._clear_expired_sessions`` deletes its row. The case's
    ``semi_sekret`` is not in the session; it travels only inside the
    encrypted reference. Full statement in ``docs/back-link-references.md``.
    """
    if denial_id is None or not email or not semi_sekret:
        return None
    session = request.session
    fernet = _denial_ref_fernet(session, create=True)
    if fernet is None:
        return None
    remember_denial_ref_email(session, denial_id, email)
    payload = json.dumps({"d": str(denial_id), "s": str(semi_sekret)})
    return fernet.encrypt(payload.encode("utf-8")).decode("ascii")


def resolve_denial_ref_token(request, token) -> typing.Dict[str, str]:
    """Resolve a reference back to its triple, or {} if it does not.

    {} covers a string this session never issued (it will not decrypt), one
    minted more than ``DENIAL_REF_IDLE_TTL_SECONDS`` ago, anything that is
    not a string, and a case this session holds no email for. Nothing is
    written on resolution.
    """
    if not token or not isinstance(token, str):
        return {}
    session = request.session
    fernet = _denial_ref_fernet(session, create=False)
    if fernet is None:
        return {}
    try:
        raw = fernet.decrypt(token.encode("utf-8"), ttl=DENIAL_REF_IDLE_TTL_SECONDS)
        payload = json.loads(raw.decode("utf-8"))
    except (InvalidToken, TypeError, ValueError):
        return {}
    if not isinstance(payload, dict):
        return {}
    denial_id = payload.get("d")
    semi_sekret = payload.get("s")
    emails = session.get(_DENIAL_REF_EMAILS_SESSION_KEY)
    email = emails.get(str(denial_id)) if isinstance(emails, dict) else None
    if not denial_id or not semi_sekret or not email:
        return {}
    return {
        "denial_id": str(denial_id),
        "email": str(email),
        "semi_sekret": str(semi_sekret),
    }


# The way back from a cancelled fax payment is built the same way. Stripe
# holds the cancel address, and it lands in analytics and access logs once
# the person is sent back, so it carries no ids: only the staged fax's uuid
# and hashed email, encrypted with this session's key, so it opens the
# letter only in the browser that staged the fax. Nothing is stored for it.
_FAX_CANCEL_REF_KIND = "fax-cancel"

# Stripe keeps a checkout page open for up to a day, so the way back from
# it has to work for as long.
FAX_CANCEL_REF_TTL_SECONDS = 24 * 60 * 60


def issue_fax_cancel_ref(
    request,
    fax_uuid: str,
    hashed_email: str,
    *,
    include_history: bool = False,
    insurer: typing.Optional[str] = None,
) -> typing.Optional[str]:
    """Mint this session's reference to a staged fax, for Stripe's cancel_url.

    It also carries two choices from the fax form, so the page can put them
    back: whether the health history went with it (the staged fax keeps only
    the history's text), and the insurer as the person typed it. Never their
    name: the reference travels to Stripe, encrypted or not."""
    if not fax_uuid or not hashed_email:
        return None
    fernet = _denial_ref_fernet(request.session, create=True)
    if fernet is None:
        return None
    payload = json.dumps(
        {
            "k": _FAX_CANCEL_REF_KIND,
            "f": str(fax_uuid),
            "h": str(hashed_email),
            "i": bool(include_history),
            "n": (insurer or "")[:200],
        }
    )
    return fernet.encrypt(payload.encode("utf-8")).decode("ascii")


def _fax_cancel_payload(
    request, token
) -> typing.Optional[typing.Dict[str, typing.Any]]:
    """The decrypted cancel reference, or None (see resolve_fax_cancel_ref)."""
    if not token or not isinstance(token, str):
        return None
    fernet = _denial_ref_fernet(request.session, create=False)
    if fernet is None:
        return None
    try:
        raw = fernet.decrypt(token.encode("utf-8"), ttl=FAX_CANCEL_REF_TTL_SECONDS)
        payload = json.loads(raw.decode("utf-8"))
    except (InvalidToken, TypeError, ValueError):
        return None
    if not isinstance(payload, dict) or payload.get("k") != _FAX_CANCEL_REF_KIND:
        return None
    return payload


def resolve_fax_cancel_ref(request, token) -> typing.Optional[typing.Tuple[str, str]]:
    """The (fax uuid, hashed email) a cancel reference names, or None.

    None for a string this session never issued, one older than
    ``FAX_CANCEL_REF_TTL_SECONDS``, and a back link's reference, which this
    session can decrypt but which names a case, not a fax.
    """
    payload = _fax_cancel_payload(request, token)
    if payload is None:
        return None
    fax_uuid = payload.get("f")
    hashed_email = payload.get("h")
    if not isinstance(fax_uuid, str) or not isinstance(hashed_email, str):
        return None
    if not fax_uuid or not hashed_email:
        return None
    return fax_uuid, hashed_email


def fax_cancel_ref_choices(request, token) -> typing.Dict[str, typing.Any]:
    """The fax form's choices a cancel reference carries: whether the health
    history went with the fax, and the insurer as typed. Empty for anything
    resolve_fax_cancel_ref would refuse."""
    payload = _fax_cancel_payload(request, token)
    if payload is None:
        return {}
    insurer = payload.get("n")
    return {
        "include_history": payload.get("i") is True,
        "insurer": insurer if isinstance(insurer, str) and insurer else None,
    }


def denial_ref_from_query(request) -> typing.Dict[str, str]:
    """The case reference a back link carries, as a plain triple.

    Only ``?ref=`` is read. A query naming ``denial_id``, ``email`` and
    ``semi_sekret`` directly opens nothing. Nothing here touches the
    database; every caller validates the triple the way it already did, and
    sends {} to ``unresolved_denial_ref_response``.
    """
    return resolve_denial_ref_token(request, request.GET.get(DENIAL_REF_QUERY_PARAM))


RESUME_HELP_QUERY_PARAM = "resume"


def denial_ref_offered(request) -> bool:
    """Whether this request was trying to reach a case through a back link.

    Presence of the parameters, not usefulness of their values. ``?ref=`` with
    an empty value is a back link that arrived mangled, so it belongs in the
    refusal; reading it as "no link followed" lets it past into the blank form
    this scheme exists to stop serving.

    A query naming ``denial_id``, ``email`` and ``semi_sekret`` together
    counts too. No page opens a case from those, so that link gets the same
    explanation as any other that did not open one, rather than a blank step.

    A bare ``denial_id`` with no email and no secret does not count. It
    opens nothing either, but it was never a back link, so counting it would
    put "your link did not work" in front of people who followed none.
    """
    if DENIAL_REF_QUERY_PARAM in request.GET:
        return True
    return all(field in request.GET for field in ("denial_id", "email", "semi_sekret"))


def unresolved_denial_ref_response(request):
    """Where a request goes when its back link did not open a case.

    The upload page is told to explain itself, because dropping somebody
    mid-appeal on a fresh-looking form reads as "your appeal is gone". Only
    when a back link was actually followed: somebody who followed none has
    nothing to explain.
    """
    upload_url = reverse("scan")
    if not denial_ref_offered(request):
        return redirect(upload_url)
    # The page they land on offers a new appeal. Without this, the upload
    # form's session dedupe would reuse the case this session last worked
    # on, and "start a new one" would overwrite it with the new letter.
    for key in ("denial_uuid", "denial_id"):
        request.session.pop(key, None)
    return redirect(f"{upload_url}?{urlencode({RESUME_HELP_QUERY_PARAM: '1'})}")


def build_back_url(
    request, url_name: str, denial_id, email: str, semi_sekret: str
) -> str:
    """Build a back URL carrying an opaque reference to the case.

    Lets the user navigate back with the form still populated, without the
    address bar holding their email address or the case's permanent secret.
    ``request`` is needed because the reference lives in its session.
    """
    base_url = reverse(url_name)
    token = issue_denial_ref_token(request, denial_id, email, semi_sekret)
    if not token:
        # Nothing to reference; a bare link back is better than a broken one.
        return base_url
    params = urlencode({DENIAL_REF_QUERY_PARAM: token})
    return f"{base_url}?{params}"


class SessionRequiredMixin(View):
    """Verify that the current user has an active session."""

    def dispatch(self, request, *args, **kwargs):
        # Ahead of the session gate below, not behind it: the gate is off in
        # production, so an unresolvable back link would otherwise render a
        # blank step the person cannot submit, with no word about why.
        if (
            request.method == "GET"
            and denial_ref_offered(request)
            and not self.get_denial_ref_from_request()
        ):
            return unresolved_denial_ref_response(request)
        force_session = session_gate_enforced()
        if (
            force_session
            and not request.session.get("denial_uuid")
            and not request.session.get("denial_id")
        ):
            logger.debug("denial_id not in session, checking POST/GET")
            # Resolve the reference rather than reading request.GET["denial_id"]:
            # a case id in the query string does not seed the session.
            denial_id = request.POST.get("denial_id") or denial_ref_from_query(
                request
            ).get("denial_id")
            if denial_id:
                request.session["denial_id"] = denial_id
            else:
                return redirect("process")
        return super().dispatch(request, *args, **kwargs)  # type: ignore

    def get_denial_ref_from_request(self) -> dict:
        """
        Get denial ref fields from the back link's reference (on GET) or from
        the posted hidden fields (on POST).
        Also validates that the session matches if we have a session.
        Returns dict with denial_id, email, and semi_sekret.
        """
        if self.request.method == "GET":
            ref = denial_ref_from_query(self.request)
            denial_id = ref.get("denial_id")
            email = ref.get("email")
            semi_sekret = ref.get("semi_sekret")
        else:
            denial_id = self.request.POST.get("denial_id")
            email = self.request.POST.get("email")
            semi_sekret = self.request.POST.get("semi_sekret")

        if denial_id and email and semi_sekret:
            if not is_valid_denial_id(denial_id):
                logger.warning(
                    "Invalid denial_id format in request context resolution. "
                    f"session_key={session_key_prefix_for_log(self.request.session.session_key)} "
                    f"remote_ip={self.request.META.get('REMOTE_ADDR', 'unknown')} "
                    f"denial_id={denial_id}"
                )
                return {}
            # Validate the whole triple, as every save does. The id and the
            # secret alone would let a GET with someone else's email render
            # what this page now shows: the stored health history.
            try:
                denial = models.Denial.objects.get(
                    denial_id=denial_id,
                    semi_sekret=semi_sekret,
                    hashed_email=models.Denial.get_hashed_email(email),
                )
                # Check session matches if we have one
                session_denial_id = self.request.session.get("denial_id")
                if session_denial_id and str(session_denial_id) != str(denial_id):
                    logger.warning(
                        f"Session denial_id {session_denial_id} doesn't match "
                        f"request denial_id {denial_id}"
                    )
                    # Still allow it - the semi_sekret validates ownership
                return {
                    "denial_id": denial.denial_id,
                    "email": email,
                    "semi_sekret": semi_sekret,
                }
            except models.Denial.DoesNotExist:
                logger.warning(
                    "Invalid denial lookup for provided denial reference. "
                    f"session_key={session_key_prefix_for_log(self.request.session.session_key)} "
                    f"remote_ip={self.request.META.get('REMOTE_ADDR', 'unknown')} "
                    f"denial_id={denial_id}"
                )

        return {}

    def get_back_url(self, url_name: str, denial_ref: dict) -> str:
        """Build a back URL with denial ref params."""
        if denial_ref:
            return build_back_url(
                self.request,
                url_name,
                denial_ref.get("denial_id", ""),
                denial_ref.get("email", ""),
                denial_ref.get("semi_sekret", ""),
            )
        return reverse(url_name)


class EntityExtractView(SessionRequiredMixin, generic.FormView):
    """View for ML entity extraction from denial text (procedure, diagnosis, etc.)."""

    form_class = core_forms.EntityExtractForm
    template_name = "entity_extract.html"

    def get_initial(self):
        """Populate form with denial ref data from URL params for back navigation."""
        initial = super().get_initial()
        initial.update(self.get_denial_ref_from_request())
        return initial

    def get_context_data(self, **kwargs):
        """Add context needed for the template."""
        context = super().get_context_data(**kwargs)
        denial_ref = self.get_denial_ref_from_request()
        context["next"] = reverse("eev")
        context["current_step"] = 4
        context["back_url"] = self.get_back_url("dvc", denial_ref)
        context["back_label"] = "Back to plan documents"
        # form_context needed for entity fetcher JS
        context["form_context"] = denial_ref
        return context

    def form_valid(self, form):
        try:
            denial_response = common_view_logic.DenialCreatorHelper.update_denial(
                **form.cleaned_data,
            )
            # update_denial matched the row on the email hash and the secret,
            # so its id is safe to read the rest of the row by.
            denial = models.Denial.objects.get(denial_id=denial_response.denial_id)
        except models.Denial.DoesNotExist:
            # Stale ref (deleted denial / mismatched email hash): the GET
            # renders fine because the mixin validates without hashed_email,
            # so the POST is where this surfaces -- recover instead of 500ing
            # after the user already typed their data.
            logger.warning(
                "EntityExtractView: stale denial ref on POST; redirecting to scan"
            )
            return redirect("scan")
        intake_resume.note_step(denial_response.denial_id, "categorize_review")

        email = form.cleaned_data["email"]

        # Check if we have a default procedure from microsite that should be used
        procedure = denial_response.procedure
        default_procedure = self.request.session.get("default_procedure", "")
        microsite_title = self.request.session.get("microsite_title", "")
        used_default_procedure = False

        # If no procedure was extracted and we have a default from microsite, use it
        if (
            not procedure
            and default_procedure
            and not denial.cleared_on_review("procedure")
        ):
            procedure = default_procedure
            used_default_procedure = True

        new_form = review_form(
            denial,
            email,
            procedure,
            date_from_letter=True,
            default_condition=self.request.session.get("default_condition", ""),
        )

        context = {
            "post_infered_form": new_form,
            "upload_more": True,
            "current_step": 5,
            "back_url": build_back_url(
                self.request,
                "dvc",
                denial_response.denial_id,
                email,
                denial_response.semi_sekret,
            ),
            "back_label": "Back to plan documents",
        }

        # Add microsite prefill note if applicable
        if used_default_procedure and microsite_title:
            context["microsite_prefill_note"] = True
            context["microsite_title"] = microsite_title
            context["default_procedure"] = default_procedure

        return render(
            self.request,
            "categorize.html",
            context=context,
        )


class PlanDocumentsView(SessionRequiredMixin, generic.FormView):
    """View for collecting patient health history information."""

    form_class = core_forms.HealthHistory
    template_name = "health_history.html"

    def get_initial(self):
        """Populate form with denial ref data from URL params for back navigation."""
        initial = super().get_initial()
        denial_ref = self.get_denial_ref_from_request()
        initial.update(denial_ref)
        # Initial is only what an UNBOUND form shows. A bound field's value()
        # returns the submitted data, so a POST that failed validation
        # redisplays what the person just typed rather than this.
        stored = stored_health_history(denial_ref.get("denial_id"))
        initial["health_history"] = stored
        initial["health_history_seen"] = health_history_digest(
            stored, denial_ref.get("denial_id")
        )
        initial["health_history_consent"] = stored_history_consent(
            denial_ref.get("denial_id")
        )
        return initial

    def get_context_data(self, **kwargs):
        """Add context needed for the template."""
        context = super().get_context_data(**kwargs)
        context["next"] = reverse("hh")  # Form posts to itself
        context["current_step"] = 2
        # The reference lets /scan tell the flow's own way back to this case
        # from a new visit (InitialProcessView).
        denial_ref = self.get_denial_ref_from_request()
        context["back_url"] = self.get_back_url("scan", denial_ref)
        context["outside_models_on"] = outside_models_on(denial_ref.get("denial_id"))
        return context

    # The page renders a box for health_history_consent, so an unticked box
    # is an answer and is saved as one. The two older flags have no box
    # anywhere: "unticked" and "never offered" are indistinguishable in their
    # POST, and a plain Next must not decide either by omission. They stay on
    # the form because the REST serializer is built from it, and the page
    # that cannot ask drops them instead.
    UNRENDERED_CONSENT_FIELDS = (
        "health_history_anonymized",
        "include_provided_health_history_in_appeal",
    )

    def form_valid(self, form):
        submitted = dict(form.cleaned_data)
        for name in self.UNRENDERED_CONSENT_FIELDS:
            if name not in self.request.POST:
                submitted.pop(name, None)
        try:
            denial_response = common_view_logic.DenialCreatorHelper.update_denial(
                **submitted,
            )
        except models.Denial.DoesNotExist:
            logger.warning(
                "PlanDocumentsView: stale denial ref on POST; redirecting to scan"
            )
            return redirect("scan")
        intake_resume.note_step(denial_response.denial_id, "dvc")

        email = form.cleaned_data["email"]
        new_form = core_forms.PlanDocumentsForm(
            initial={
                "denial_id": denial_response.denial_id,
                "email": email,
                "semi_sekret": denial_response.semi_sekret,
            }
        )

        return render(
            self.request,
            "plan_documents.html",
            context={
                "form": new_form,
                "next": reverse("dvc"),
                "current_step": 3,
                "plan_document_count": plan_document_count(denial_response.denial_id),
                **_plan_document_limits_context(),
                "back_url": build_back_url(
                    self.request,
                    "hh",
                    denial_response.denial_id,
                    email,
                    denial_response.semi_sekret,
                ),
            },
        )


class DenialCollectedView(SessionRequiredMixin, generic.FormView):
    """View for collecting plan documents related to the denial."""

    form_class = core_forms.PlanDocumentsForm
    template_name = "plan_documents.html"

    def post(self, request, *args, **kwargs):
        # Counted before any file is checked.
        files = upload_rate_limit.uploaded_files(request, "plan_documents")
        if not upload_rate_limit.take(request, files):
            form = upload_rate_limit.refused_form(
                self.form_class, "plan_documents", request.POST, files=files
            )
            return self.render_to_response(self.get_context_data(form=form))
        return super().post(request, *args, **kwargs)

    def get_initial(self):
        """Populate form with denial ref data from URL params for back navigation."""
        initial = super().get_initial()
        initial.update(self.get_denial_ref_from_request())
        return initial

    def get_context_data(self, **kwargs):
        """Add context needed for the template."""
        context = super().get_context_data(**kwargs)
        denial_ref = self.get_denial_ref_from_request()
        context["next"] = reverse("dvc")  # Form posts to itself
        context["current_step"] = 3
        context["plan_document_count"] = plan_document_count(
            denial_ref.get("denial_id")
        )
        context.update(_plan_document_limits_context())
        context["back_url"] = self.get_back_url("hh", denial_ref)
        return context

    def form_valid(self, form):
        submitted = dict(form.cleaned_data)
        share_for_research = submitted.pop("share_for_research", False)
        # TODO: Make use of the response from this
        try:
            common_view_logic.DenialCreatorHelper.update_denial(**submitted)
        except models.Denial.DoesNotExist:
            logger.warning(
                "DenialCollectedView: stale denial ref on POST; redirecting to scan"
            )
            return redirect("scan")
        if share_for_research:
            # After the appeal's own save, so a failed share never touches it.
            shared_plan_documents.share_appeal_plan_documents(self.request, submitted)
        intake_resume.note_step(form.cleaned_data["denial_id"], "eev")

        new_form = core_forms.EntityExtractForm(
            initial={
                "denial_id": form.cleaned_data["denial_id"],
                "email": form.cleaned_data["email"],
                "semi_sekret": form.cleaned_data["semi_sekret"],
            }
        )

        return render(
            self.request,
            "entity_extract.html",
            context={
                "form": new_form,
                "next": reverse("eev"),
                "current_step": 4,
                # "dvc" (this page, plan documents), not "hh" (health
                # history): the label promises a return to the plan-documents
                # upload, and "hh" skipped it back two steps.
                "back_url": build_back_url(
                    self.request,
                    "dvc",
                    form.cleaned_data["denial_id"],
                    form.cleaned_data["email"],
                    form.cleaned_data["semi_sekret"],
                ),
                "back_label": "Forgot some plan documents?",
                # Raw dict: the template serializes it via |json_script, which
                # HTML-escapes -- never interpolate user-derived values into an
                # inline <script> directly.
                "form_context": {
                    "denial_id": str(form.cleaned_data["denial_id"]),
                    "email": form.cleaned_data["email"],
                    "semi_sekret": form.cleaned_data["semi_sekret"],
                },
            },
        )


class AppealFileView(View):
    """View for downloading encrypted appeal PDF documents."""

    def get(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return HttpResponse(status=401)
        appeal_uuid = kwargs.get("appeal_uuid", None)
        if appeal_uuid is None:
            return HttpResponse(status=400)
        current_user = request.user  # type: ignore
        appeal = get_object_or_404(
            models.Appeal.filter_to_allowed_appeals(current_user), uuid=appeal_uuid
        )
        if not appeal.document_enc:
            return HttpResponse(status=404)
        # The PDF is one this server assembled, so its size is ours; the
        # handle is closed once read rather than left to the collector.
        try:
            with appeal.document_enc.open() as file:
                content = Cryptographer.decrypted(file.read())
        except Exception as e:
            # A PDF under models.EXPIRING_PREFIX is gone after a week: the
            # appeal's fax builds it again, and without a fax there is none.
            if not appeal.document_enc.name.startswith(models.EXPIRING_PREFIX):
                raise
            logger.info(
                f"Appeal {appeal.uuid}'s stored PDF could not be read "
                f"({type(e).__name__}); rebuilding it from its fax"
            )
            fax = appeal.fax
            if fax is None:
                # The link is saved after the fax is dispatched and can fail
                # on its own, so a fax staged with this very PDF serves as
                # well. Only that one: a fax of another submission for the
                # same denial and letter can carry a health history this
                # one left out. The link is not saved here either: it is
                # what lets the stranded-fax sweep send a fax, which a
                # download must not decide.
                fax = models.FaxesToSend.objects.filter(
                    combined_document_enc=appeal.document_enc.name
                ).first()
            # A fax of an earlier letter, or of other articles, would rebuild
            # that document, not this one.
            if (
                fax is None
                or fax.appeal_text != appeal.appeal_text
                or (fax.pmids or []) != (appeal.pubmed_ids_json or [])
            ):
                return HttpResponse(status=404)
            try:
                # Rebuilt without storing it on the fax: renaming the fax's
                # PDF would lose the name the lookup above finds it by.
                content = fax.get_fax_document(keep_rebuilt=False)
            except Exception:
                logger.opt(exception=True).warning(
                    f"Could not rebuild the PDF of appeal {appeal.uuid}"
                )
                return HttpResponse(status=404)
        return HttpResponse(content, content_type="application/pdf")


class StripeWebhookView(View):
    """Webhook handler for Stripe payment events."""

    def post(self, request):
        try:
            return self.do_post(request)
        except Exception as e:
            logger.opt(exception=True).error(
                f"Error processing Stripe webhook: {describe_error_for_logging(e)}"
            )
            return HttpResponse(status=500)

    def do_post(self, request):
        payload = request.body
        sig_header = request.META.get("HTTP_STRIPE_SIGNATURE")

        try:
            event = stripe.Webhook.construct_event(
                payload, sig_header, settings.STRIPE_WEBHOOK_SECRET
            )
        except ValueError as e:
            logger.error(f"Invalid payload: {e}")
            return HttpResponse(status=401)
        except stripe.SignatureVerificationError as e:  # type: ignore
            logger.error(f"Invalid signature: {e}")
            return HttpResponse(status=403)

        if (
            stripe_event_payment_type(event) == PROFESSIONAL_SUBSCRIPTION_PAYMENT_TYPE
            and not fight_paperwork_enabled()
        ):
            # 200 so Stripe stops retrying; nothing is activated or emailed.
            logger.warning(
                f"Ignored Fight Paperwork subscription event {event.id} ({event.type})"
            )
            return HttpResponse(status=200)
        StripeWebhookHelper.handle_stripe_webhook(request, event)
        return HttpResponse(status=200)


# A paused Fight Paperwork checkout; matched by identity in CompletePaymentView.
_FIGHT_PAPERWORK_OFF = (UNAVAILABLE_MESSAGE, 404)


class CompletePaymentView(View):
    """View for completing payment after a Stripe checkout redirect.

    This backs the abandoned-cart recovery link (``/stripe/finish``) that is
    emailed to patients/Fight Health Insurance customers. The link is opened
    directly in a browser, so a GET redirects the visitor straight to a fresh
    Stripe checkout session (302). Programmatic callers can opt into the JSON
    payload via ``?format=json`` or by POSTing, which keeps returning
    ``{"next_url": ...}`` for the front-end checkout flows.
    """

    def get(self, request):
        """Resume an abandoned checkout from the emailed recovery link.

        Browsers are 302-redirected to Stripe. ``?format=json`` callers get
        JSON (the next URL on success, an error object on failure); every
        other client gets a friendly HTML error page when something fails.
        """
        # Computed up front so the exception handler below can honor the JSON
        # contract even when an unexpected error escapes _resolve_next_url.
        wants_json = request.GET.get("format") == "json"
        try:
            data = {
                "token": request.GET.get("token"),
                "session_id": request.GET.get("session_id"),
            }
            next_url, error = self._resolve_next_url(data)
            if error is _FIGHT_PAPERWORK_OFF:
                # Not the HTML page: it suggests starting a new checkout.
                return unavailable_response()
            if error is not None or next_url is None:
                message, status_code = error or ("An internal error occurred", 500)
                if wants_json:
                    return self._json_error_response(message, status_code)
                return self._render_error_page(request, message, status_code)
            if wants_json:
                return JsonResponse({"next_url": next_url})
            # Browser navigation from the recovery email: send the visitor
            # straight to Stripe rather than showing them raw JSON.
            return HttpResponseRedirect(next_url)
        except Exception as e:
            logger.opt(exception=True).error(
                "Error processing payment completion from GET"
            )
            if wants_json:
                return self._json_error_response("An internal error occurred", 500)
            return self._render_error_page(request, "An internal error occurred", 500)

    def post(self, request):
        """Resolve an abandoned checkout from a JSON body and return next_url."""
        try:
            try:
                data = json.loads(request.body)
            except json.JSONDecodeError:
                return self._json_error_response("Invalid JSON body", 400)
            if not isinstance(data, dict):
                return self._json_error_response("Invalid request body", 400)
            next_url, error = self._resolve_next_url(data)
            if error is not None or next_url is None:
                message, status_code = error or ("An internal error occurred", 500)
                return self._json_error_response(message, status_code)
            return JsonResponse({"next_url": next_url})
        except Exception as e:
            logger.opt(exception=True).error("Error processing payment completion")
            return self._json_error_response("An internal error occurred", 500)

    @staticmethod
    def _json_error_response(error: str, status_code: int) -> JsonResponse:
        """Return a standardized JSON error response for payment completion."""
        return JsonResponse({"error": error}, status=status_code)

    @staticmethod
    def _render_error_page(request, message: str, status_code: int) -> HttpResponse:
        """Render a friendly HTML page for browser visitors hitting an error."""
        return render(
            request,
            "stripe_finish_error.html",
            {
                "error_message": message,
                "support_email": "support42@fighthealthinsurance.com",
            },
            status=status_code,
        )

    def _resolve_next_url(
        self, data
    ) -> typing.Tuple[typing.Optional[str], typing.Optional[typing.Tuple[str, int]]]:
        """Resolve the Stripe checkout URL to resume an abandoned session.

        Returns ``(next_url, None)`` on success or ``(None, (message, status))``
        on failure so callers can render either JSON or an HTML page.
        """
        token = data.get("token")
        session_id = data.get("session_id")

        try:
            if token:
                lost_session = models.LostStripeSession.objects.get(secure_token=token)
            elif session_id:
                # Only a token resumes a checkout; a row-id link reads as expired.
                return None, ("Invalid or expired link", 400)
            else:
                return None, ("Missing token", 400)
            continue_url = lost_session.success_url
            cancel_url = lost_session.cancel_url
            payment_type = lost_session.payment_type
            if (
                payment_type == PROFESSIONAL_SUBSCRIPTION_PAYMENT_TYPE
                and not fight_paperwork_enabled()
            ):
                return None, _FIGHT_PAPERWORK_OFF
            metadata: dict[str, str] = lost_session.metadata  # type: ignore
            recovery_info_id = metadata.get("recovery_info_id")
            line_items = []
            if not recovery_info_id:
                line_items_json = metadata.get("line_items")
                if not line_items_json:
                    logger.error(f"No recovery info found in metadata {metadata}")
                    return None, ("No recovery info found in metadata", 400)
                line_items = json.loads(line_items_json)
            else:
                line_items = StripeRecoveryInfo.objects.get(id=recovery_info_id).items
            checkout_session = stripe.checkout.Session.create(
                payment_method_types=["card"],
                line_items=line_items,  # type: ignore
                mode="payment",
                success_url=continue_url or "https://www.fighthealthinsurance.com",
                cancel_url=cancel_url or "https://www.fighthealthinsurance.com",
                metadata=metadata,
            )

            return checkout_session.url, None
        except models.LostStripeSession.DoesNotExist:
            return None, ("Session not found", 400)
        except Exception as e:
            logger.opt(exception=e).error("Error in finishing payment")
            return None, ("An internal error occurred", 500)


# Funnel params forwarded from microsites / landing CTAs that must survive the
# consent round-trip back to /chat. Every hop uses this list: the consent
# redirect, ChatUserConsentView's success URL, and the hidden fields that
# chat_consent.html / chat_redirect.html render by looping over the
# ``funnel_params`` pairs -- so a param added here is forwarded everywhere.
CHAT_FUNNEL_PARAMS = (
    "default_procedure",
    "default_condition",
    "medicare",
    "microsite_slug",
    "microsite_title",
)


def _funnel_params_from(*sources) -> list:
    """(name, value) pairs for the funnel params present in the QueryDicts.

    Earlier sources win: ``_funnel_params_from(request.GET, request.POST)``
    reads GET first and falls back to POST, so the pre-consent redirect (GET
    CTA links) and the consent form round-trip (hidden POST fields) forward
    the same set -- these used to be several hand-maintained loops that
    drifted.
    """
    params = []
    for param in CHAT_FUNNEL_PARAMS:
        for source in sources:
            value = source.get(param)
            if value:
                params.append((param, value))
                break
    return params


def _with_funnel_params(url: str, request) -> str:
    """Append the funnel params present on the request (GET, then POST)."""
    params = _funnel_params_from(request.GET, request.POST)
    if params:
        url = f"{url}?{urlencode(params)}"
    return url


@ensure_csrf_cookie
def chat_interface_view(request):
    """
    Render the chat interface for all user types:
    - Authenticated professional users
    - Authenticated patient users
    - Anonymous users (session-based)

    If the user hasn't accepted the terms of service yet, redirect to the consent form.
    """
    # Check if the user completed the consent process by looking for session data
    consent_completed = request.session.get("consent_completed", False)
    email = request.session.get("email", None)

    # If the user hasn't completed the consent process, redirect to the consent form
    if not consent_completed:
        logger.debug("Chat interface: redirecting to consent form (not yet completed)")
        # Forward the funnel params: ChatUserConsentView re-emits them as
        # hidden fields and get_success_url carries them back to /chat --
        # but only when they arrive on ITS query string. A bare redirect
        # dropped them, so first-time visitors from a microsite or the
        # medicaid-eligibility landing CTA (exactly the users who have not
        # consented yet) lost their default_procedure/microsite_slug kickoff.
        return redirect(_with_funnel_params(reverse("chat_consent"), request))

    # Funnel params from the microsite / landing CTA (GET) or the consent
    # form round-trip (hidden POST fields).
    funnel = dict(_funnel_params_from(request.GET, request.POST))
    default_procedure = funnel.get("default_procedure", "")
    default_condition = funnel.get("default_condition", "")
    medicare = funnel.get("medicare", "")
    microsite_slug = funnel.get("microsite_slug", "")

    # Check for denial text from POST (from chat consent form) or session (from explain denial page)
    # Check POST first to avoid popping session unnecessarily
    denial_text = ""
    if request.method == "POST":
        denial_text = request.POST.get("denial_text", "")
    if not denial_text:
        denial_text = request.session.pop("denial_text_for_explanation", "")

    # Check for a pre-built initial message (e.g. from policy analysis redirect)
    initial_message = ""
    if request.method == "POST":
        initial_message = request.POST.get("initial_message", "")

    if not initial_message and denial_text:
        initial_message = (
            "I received this denial letter from my insurance and need help understanding it:\n\n"
            f"{denial_text}\n\n"
            "Can you explain what this means in plain English and help me understand my options?"
        )

    context = {
        "title": "Chat with FightHealthInsurance",
        "email": email,
        "default_procedure": default_procedure,
        "default_condition": default_condition,
        "medicare": medicare,
        "microsite_slug": microsite_slug,
        "initial_message": initial_message,
    }
    logger.debug(
        f"Rendering chat interface: microsite_slug={microsite_slug}, has_default_procedure={bool(default_procedure)}, has_default_condition={bool(default_condition)}, medicare={medicare}, has_initial_message={bool(initial_message)}"
    )
    return render(request, "chat_interface.html", context)


class ChatUserConsentView(FormView):
    """
    View for collecting user consent and information before using the chat interface.
    The browser keeps the name, email and address fields in localStorage, and the
    chat uses them to take those details out of messages before they are sent
    (user_info_storage.ts). Here the server keeps the email in the session with the
    consent flag, and puts the name, email, phone and referral answers on the
    mailing list only when the news box is ticked.
    """

    template_name = "chat_consent.html"
    form_class = UserConsentForm
    success_url = (
        "/chat/"  # Redirect to chat interface after successful form submission
    )

    def get_success_url(self):
        """Preserve the funnel query parameters when redirecting to chat."""
        return _with_funnel_params(self.success_url, self.request)

    def get_context_data(self, **kwargs):
        """Pass query parameters to template so they can be preserved in hidden fields."""
        context = super().get_context_data(**kwargs)
        # Funnel params rendered as hidden fields (the template loops over
        # the pairs, so a param added to CHAT_FUNNEL_PARAMS is forwarded
        # without touching the template).
        context["funnel_params"] = _funnel_params_from(self.request.GET)
        # Check if coming from explain denial
        context["explain_denial"] = self.request.GET.get("explain_denial", "") == "true"
        # Get denial text from session if available (from explain denial page)
        context["denial_text"] = self.request.session.get(
            "denial_text_for_explanation", ""
        )
        return context

    def form_valid(self, form):
        mark_session_consent(self.request.session, form.cleaned_data.get("email"))
        _handle_mailing_list_subscribe(form, "chat consent form")

        # Check if there's denial text to pass through
        denial_text = self.request.POST.get("denial_text", "")

        # If we have denial text or other params, we need to POST them to chat
        # Otherwise just redirect normally
        if (
            denial_text
            or self.request.POST.get("default_procedure")
            or self.request.POST.get("default_condition")
        ):
            # Render an auto-submit form to POST data to chat
            context = {
                "denial_text": denial_text,
                "chat_url": reverse("chat"),
                "funnel_params": _funnel_params_from(self.request.POST),
            }
            return render(self.request, "chat_redirect.html", context)

        # Nothing else from the form is saved here: the browser keeps the
        # name and address fields itself (user_info_storage.ts).
        return super().form_valid(form)

    def get(self, request, *args, **kwargs):
        # Check if the user already has a session key
        if not request.session.session_key:
            request.session.save()

        # Continue with normal form rendering
        return super().get(request, *args, **kwargs)


class PwywThanksView(PublicCachedPageMixin, generic.TemplateView):
    """Where Stripe sends the tab it opened for a pay-what-you-want payment,
    paid or cancelled. It holds nothing about the person's case: the page
    they came from is still open in their first tab, and the mixin empties
    the session's denial id that base.html would otherwise put in a meta
    tag. Not cached: the page differs by ?donation=."""

    template_name = "pwyw_thanks.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["cancelled"] = self.request.GET.get("donation") == "cancelled"
        return context


@csrf_exempt
@require_http_methods(["POST"])
def create_pwyw_checkout(request: HttpRequest) -> HttpResponse:
    """Create a Stripe checkout session for pay-what-you-want donations."""
    try:
        data = json.loads(request.body)
        amount = int(data.get("amount", 0))

        if amount <= 0:
            return HttpResponse(
                json.dumps(
                    {"success": True, "message": "Free usage - no payment needed"}
                ),
                status=200,
                content_type="application/json",
            )

        stripe.api_key = settings.STRIPE_API_SECRET_KEY

        # Stripe opens in a tab of its own (pwyw.js), so it comes back to a
        # page that only says thank you and to close the tab: the page the
        # person was on, often their appeal letter, stays open in the first
        # tab. Coming back to that page instead failed on the letter page,
        # which answers only POST, so the tab showed a blank 405 and a reload
        # did the same.
        thanks_url = request.build_absolute_uri(reverse("pwyw_thanks"))
        success_url = thanks_url + "?donation=success"
        cancel_url = thanks_url + "?donation=cancelled"

        # Persist the line items so an expired/abandoned donation checkout can
        # be rebuilt by CompletePaymentView via the recovery email link. PWYW
        # uses inline price_data (the amount is dynamic), so we store the items
        # in a StripeRecoveryInfo and reference it by id in the metadata,
        # mirroring the fax flow.
        line_items = [
            {
                "price_data": {
                    "currency": "usd",
                    "unit_amount": amount * 100,  # Convert dollars to cents
                    "product_data": {
                        "name": "Fight Health Insurance - Pay What You Want",
                        "description": "Support our mission to help people fight health insurance denials",
                    },
                },
                "quantity": 1,
            }
        ]
        recovery_info = StripeRecoveryInfo.objects.create(items=line_items)

        donation_metadata = {
            "payment_type": "donation",
            "donation_type": "pwyw",
            "source": "checkout",
            "recovery_info_id": str(recovery_info.id),
        }
        # Capture client IP/ASN so an expired/abandoned donation checkout can be
        # tied back to the originating client (the expiry webhook is from Stripe).
        from fhi_users.audit import tracking_metadata_for_request

        donation_metadata.update(tracking_metadata_for_request(request))

        # Create a checkout session with the specified amount
        checkout_session = stripe.checkout.Session.create(
            payment_method_types=["card"],
            line_items=line_items,  # type: ignore
            mode="payment",
            success_url=success_url,
            cancel_url=cancel_url,
            metadata=donation_metadata,
        )

        return HttpResponse(
            json.dumps({"success": True, "url": checkout_session.url}),
            status=200,
            content_type="application/json",
        )
    except Exception as e:
        logger.opt(exception=e).error("Error creating PWYW checkout")
        return HttpResponse(
            json.dumps({"success": False, "error": str(e)}),
            status=500,
            content_type="application/json",
        )


class UnsubscribeView(View):
    """View for handling marketing email unsubscribe requests.

    Tokens are issued by two models -- MailingListSubscriber (newsletter) and
    InterestedProfessional (bulk professional mail) -- so a token is resolved
    against both. Whichever list the link came from, the opt-out is applied to
    the address across *both*: someone clicking "unsubscribe" is asking to stop
    receiving marketing mail from us, not to be removed from one list while
    another keeps mailing them.

    The two lists opt out differently. A subscriber row exists only to receive
    mail, so it is deleted. An InterestedProfessional row is a business record
    carrying pro-connector processing state, so it is flagged instead -- which
    also means the address stays suppressed rather than being re-mailed if the
    person signs up again later.
    """

    def get(self, request: HttpRequest, token: str) -> HttpResponseBase:
        """Handle GET request to unsubscribe by token."""
        email = self._email_for_token(token)
        if email is None:
            return render(
                request,
                "unsubscribed.html",
                context={
                    "title": "Unsubscribed",
                    "email": None,
                    "error": "This unsubscribe link is invalid or has already been used.",
                },
            )
        # Match case-insensitively: addresses are stored as typed, so the same
        # person can appear as "A@x.com" on one list and "a@x.com" on the other.
        models.MailingListSubscriber.objects.filter(email__iexact=email).delete()
        models.InterestedProfessional.objects.filter(
            email__iexact=email, unsubscribed=False
        ).update(unsubscribed=True, unsubscribed_at=timezone.now())
        return render(
            request,
            "unsubscribed.html",
            context={
                "title": "Unsubscribed",
                "email": email,
            },
        )

    @staticmethod
    def _email_for_token(token: str) -> typing.Optional[str]:
        """Resolve an unsubscribe token to an email address, or None.

        ``unsubscribe_token`` is not unique on either model (a person can hold
        rows on both lists, and duplicate professional signups each get their
        own token), so this filters rather than using ``get`` -- a duplicate
        token must not turn a valid unsubscribe link into a 500.
        """
        subscriber = models.MailingListSubscriber.objects.filter(
            unsubscribe_token=token
        ).first()
        if subscriber is not None:
            return subscriber.email
        pro = models.InterestedProfessional.objects.filter(
            unsubscribe_token=token
        ).first()
        if pro is not None:
            return pro.email
        return None


@method_decorator(xframe_options_exempt, name="dispatch")
class ChooserView(TemplateView):
    """View for the Chooser (Best-Of Selection) interface.

    Allows embedding in iframes for integration with other platforms.
    """

    template_name = "chooser.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["title"] = "Help Us Improve Our Chooser"
        context["review_count"] = (
            models.ChooserVote.objects.filter(user=self.request.user).count()
            if self.request.user.is_authenticated
            else None
        )
        # The "I'm not a robot" check at the start of the Arena, on the same
        # terms as the site's other forms: the page gets the site key only
        # while the captcha is enforced (ChooserViewSet._captcha_gate).
        from django_recaptcha.constants import DEFAULT_RECAPTCHA_DOMAIN

        from fighthealthinsurance.forms import ReCaptchaOptionalMixin

        context["captcha_site_key"] = (
            getattr(settings, "RECAPTCHA_PUBLIC_KEY", "")
            if ReCaptchaOptionalMixin._is_recaptcha_enabled()
            else ""
        )
        context["recaptcha_domain"] = getattr(
            settings, "RECAPTCHA_DOMAIN", DEFAULT_RECAPTCHA_DOMAIN
        )
        # A session that has passed the check keeps its mark across reloads,
        # so the page says so and the app asks for no second tick.
        from fighthealthinsurance.rest_views import ChooserViewSet

        context["captcha_passed"] = bool(
            self.request.session.get(ChooserViewSet.CAPTCHA_SESSION_KEY)
        )
        # A worker on a paid RentAHuman run sees their progress from the
        # landing on (paid_reviews.py).
        from fighthealthinsurance import paid_reviews

        paid_run = paid_reviews.session_for(self.request)
        context["paid_review"] = (
            paid_reviews.progress(paid_run) if paid_run is not None else None
        )

        # Trigger async pre-fill of tasks so user doesn't have to wait
        from fighthealthinsurance.chooser_tasks import trigger_prefill_async

        try:
            trigger_prefill_async()
        except Exception as e:
            # Don't let pre-fill errors break page load
            pass

        return context


class MicrositeView(StaticIshView):
    """View for microsite landing pages."""

    template_name = "microsite.html"

    def get(self, request, slug, *args, **kwargs):
        from django.http import Http404
        from django.shortcuts import redirect

        from fighthealthinsurance.microsites import get_microsite

        # Canonical URLs contain "-denial"; redirect if missing
        if "-denial" not in slug:
            canonical_slug = f"{slug}-denial"
            microsite = get_microsite(canonical_slug)
            if microsite is not None:
                return redirect("microsite", slug=canonical_slug, permanent=True)

        microsite = get_microsite(slug)
        if microsite is None:
            raise Http404(f"Microsite '{slug}' not found")

        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        slug = self.kwargs.get("slug", "")

        from fighthealthinsurance.microsites import get_microsite

        microsite = get_microsite(slug)
        if microsite:
            context["microsite"] = microsite
            context["title"] = microsite.title

        return context


class MicrositeDirectoryView(StaticIshView):
    """View for the microsite directory page listing all treatment/drug-specific landing pages."""

    # A crawler-oriented directory that only changes on deploy; banner
    # freshness matters less here than on the visitor-facing pages.
    cache_timeout_seconds = 60 * 60 * 24

    template_name = "microsite_directory.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        from fighthealthinsurance.microsites import get_microsites_sorted_by_title

        context["microsites"] = get_microsites_sorted_by_title()
        context["title"] = "Treatment & Drug Resources"
        return context


class ExplainDenialView(FormView):
    """
    View for the Explain my Denial page - collects denial text with TOS consent and redirects to chat.
    This provides a simplified entry point for users to understand their denials through AI chat.
    Includes TOS agreement since we're posting data server-side.
    """

    template_name = "explain_denial.html"
    form_class = UserConsentForm

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["title"] = "Explain My Denial"
        # Preserve denial text if there was an error
        context["denial_text"] = self.request.POST.get("denial_text", "")
        return context

    def form_valid(self, form):
        """Process the form and redirect to chat with denial text."""
        denial_text = self.request.POST.get("denial_text", "").strip()

        if not denial_text:
            # Add error to form and re-render
            form.add_error(None, "Please enter your denial letter text.")
            return self.form_invalid(form)

        mark_session_consent(self.request.session, form.cleaned_data.get("email"))

        _handle_mailing_list_subscribe(form, "explain denial page")

        # Render auto-submit form to POST to chat
        context = {
            "denial_text": denial_text,
            "chat_url": reverse("chat"),
        }
        return render(self.request, "chat_redirect.html", context)


class UnderstandPolicyView(FormView):
    """
    View for the Understand My Policy page - allows users to upload insurance policy
    documents (Summary of Benefits, Medical Policy PDFs) for AI analysis.
    The AI will extract exclusions, inclusions, and appeal-relevant clauses.
    """

    template_name = "understand_policy.html"
    form_class = UnderstandPolicyForm

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["title"] = "Understand My Policy"
        return context

    def post(self, request, *args, **kwargs) -> HttpResponse:
        # Counted before any file is checked.
        files = upload_rate_limit.uploaded_files(request, "policy_document")
        if not upload_rate_limit.take(request, files):
            form = upload_rate_limit.refused_form(
                self.form_class, "policy_document", request.POST, files=files
            )
            return self.render_to_response(self.get_context_data(form=form))
        return super().post(request, *args, **kwargs)

    def form_valid(self, form) -> HttpResponse:
        """Process the uploaded policy document and redirect to chat."""
        email = form.cleaned_data.get("email")
        document_type = form.cleaned_data.get("document_type")
        plan_category = form.cleaned_data.get("plan_category", "unknown")
        user_question = form.cleaned_data.get("user_question", "")
        uploaded_file = form.cleaned_data.get("policy_document")

        if not uploaded_file:
            form.add_error("policy_document", "File upload failed.")
            return self.form_invalid(form)

        # Sanitize filename, preserving extension for downstream dispatch
        safe_filename = upload_limits.safe_filename(uploaded_file.name)
        uploaded_file.name = safe_filename

        mark_session_consent(self.request.session, email or "")

        # Create PolicyDocument record
        try:
            from fighthealthinsurance.models import Denial

            hashed_email = Denial.get_hashed_email(email) if email else ""
            if not self.request.session.session_key:
                self.request.session.save()
            session_key = self.request.session.session_key or ""

            policy_doc = PolicyDocument.objects.create(
                document_enc=uploaded_file,
                document_type=document_type,
                plan_category=plan_category,
                filename=safe_filename,
                hashed_email=hashed_email,
                session_key=session_key,
            )

            logger.info(f"Created PolicyDocument {policy_doc.id}")

            # Store the document ID in session for chat to pick up
            self.request.session["policy_document_id"] = str(policy_doc.id)
            self.request.session["policy_document_question"] = user_question

        except Exception as e:
            logger.opt(exception=True).error(f"Failed to save policy document: {e}")
            form.add_error(None, "Failed to upload document. Please try again.")
            return self.form_invalid(form)

        if form.cleaned_data.get("share_for_research"):
            shared_plan_documents.share_explain_policy_copy(
                self.request, uploaded_file, policy_doc
            )

        _handle_mailing_list_subscribe(form, "understand policy page")

        # Build initial message for chat — must match the regex in
        # chat_interface._POLICY_ANALYSIS_REGEX so the chat handler picks it up.
        doc_type_display = dict(PolicyDocument.DOCUMENT_TYPE_CHOICES).get(
            document_type, "policy document"
        )

        plan_category_display = dict(UnderstandPolicyForm.PLAN_CATEGORY_CHOICES).get(
            plan_category, ""
        )

        initial_message = f"I've uploaded my insurance {doc_type_display}.\n"

        if plan_category and plan_category != "unknown":
            initial_message += f"Plan type: {plan_category_display}\n"

        initial_message += "\n"

        normalized_question = re.sub(r"\s+", " ", user_question).strip()
        if normalized_question:
            initial_message += f"My question: {normalized_question}\n\n"

        initial_message += (
            "Please analyze this document and help me understand:\n"
            "1. What is covered (inclusions)\n"
            "2. What is NOT covered (exclusions)\n"
            "3. Any clauses that would be useful if I need to appeal a denial\n"
            "4. Key quotes I could use in an appeal letter\n"
            "5. Which regulator oversees this plan and how to file a complaint"
        )

        context = {
            "initial_message": initial_message,
            "chat_url": reverse("chat"),
        }
        return render(self.request, "chat_redirect.html", context)


def coverage_job_share() -> typing.Optional[str]:
    """The share of people with coverage only through a job, as Denial
    Watch's coverage bar shows it ("47.5%"), or None when its numbers can't
    be read."""
    try:
        return str(
            next(
                row["pct"]
                for row in denial_watch_coverage_mix()["rows"]
                if row["k"] == "job"
            )
        )
    except Exception:
        logger.opt(exception=True).error("Denial Watch's coverage numbers unavailable")
        return None


class SharePlanDocumentsView(FormView):
    """Share your plan documents: people give us their plan's documents, or
    links to them, to learn from. The upload only stores them
    (shared_plan_documents); nothing fetches a link."""

    template_name = "share_plan_documents.html"
    form_class = SharePlanDocumentsForm

    # What the thank-you note was for: files ("1", as before links), links or both.
    SHARED_FILES, SHARED_LINKS, SHARED_BOTH = "1", "links", "both"

    # The names of files saved with no text to read, for the next page only.
    SCANS_SESSION_KEY = "shared_plan_documents_scans"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["sharing_terms"] = consent.SHARING_TERMS_LINE
        context["sharing_terms_more"] = consent.SHARING_TERMS_MORE
        context["sharing_terms_fold"] = consent.SHARING_TERMS_FOLD
        context["sharing_details"] = consent.SHARING_DETAILS
        context["email_fold"] = consent.SHARING_EMAIL_FOLD
        context["email_details"] = consent.SHARING_EMAIL_DETAILS
        shared = self.request.GET.get("shared")
        context["shared_files"] = shared in (self.SHARED_FILES, self.SHARED_BOTH)
        context["shared_links"] = shared in (self.SHARED_LINKS, self.SHARED_BOTH)
        context["shared"] = context["shared_files"] or context["shared_links"]
        scans = self.request.session.pop(self.SCANS_SESSION_KEY, [])
        context["scans"] = scans if context["shared_files"] else []
        context["scan_message"] = SCAN_MESSAGE
        context["rendered"] = shared_plan_documents.render_token()
        context["max_files"] = SharePlanDocumentsForm.MAX_FILES
        context["max_total_bytes"] = SharePlanDocumentsForm.MAX_TOTAL_BYTES
        context["max_total_mb"] = SharePlanDocumentsForm.max_total_mb()
        context["too_many_message"] = SharePlanDocumentsForm.too_many_message()
        context["too_big_message"] = SharePlanDocumentsForm.too_big_message()
        context["nothing_message"] = SharePlanDocumentsForm.NOTHING_TO_SHARE
        if "reminder_form" not in context:
            context["reminder_form"] = PlanDocumentsReminderForm(
                prefix=PlanDocumentsReminderForm.PREFIX
            )
        context["reminded"] = self.request.GET.get("reminder") == "1"
        # The same count for every visitor (shared_plan_documents.employer_plan_count).
        context["goal"] = shared_plan_documents.goal_progress(
            timezone.localdate(timezone=DENIAL_WATCH_LAST_TIME_ZONE)
        )
        context["job_share"] = coverage_job_share()
        return context

    def get_success_url(self, files: bool = True, links: bool = False) -> str:
        shared = self.SHARED_LINKS if links else self.SHARED_FILES
        if files and links:
            shared = self.SHARED_BOTH
        return f"{reverse('share_plan_documents')}?shared={shared}"

    # What a refused post keeps for the person, apart from the files.
    KEPT_ON_REFUSAL = (
        "plan_links",
        "plan_category",
        "insurer_name",
        "employer_name",
        "plan_year",
        "state",
        "premium_amount",
        "premium_period",
        "who_is_covered",
        "email",
    )

    def post(self, request, *args, **kwargs) -> HttpResponse:
        # These checks come before any file is read.
        if request.POST.get("website"):
            return redirect(self.get_success_url())
        if not shared_plan_documents.render_token_ok(request.POST.get("rendered")):
            return self._refuse(shared_plan_documents.TRY_AGAIN)
        files = request.FILES.getlist("plan_documents")
        if not upload_rate_limit.take(request, len(files)):
            return self._refuse(upload_rate_limit.refusal_message(len(files)))
        problem = shared_plan_documents.daily_limit_problem(request, files)
        if problem:
            return self._refuse(problem)
        if files and not shared_plan_documents.take_upload_attempt(request):
            return self._refuse(shared_plan_documents.SESSION_LIMIT_MESSAGE)
        return super().post(request, *args, **kwargs)

    def _refuse(self, message: str) -> HttpResponse:
        kept = {name: self.request.POST.get(name, "") for name in self.KEPT_ON_REFUSAL}
        return self.render_to_response(
            self.get_context_data(
                form=SharePlanDocumentsForm(initial=kept), refused=message
            )
        )

    def form_valid(self, form) -> HttpResponse:
        place = shared_plan_documents.take_share_place(self.request)
        if place is None:
            return self._refuse(shared_plan_documents.SESSION_LIMIT_MESSAGE)
        data = form.cleaned_data
        files = data["plan_documents"]
        links = data["plan_links"]
        details = {
            name: data.get(name)
            for name in (
                "plan_category",
                "plan_year",
                "state",
                "insurer_name",
                "employer_name",
                "premium_amount",
                "premium_period",
                "who_is_covered",
            )
        }
        details["insurance_company_obj"] = shared_plan_documents.match_insurer(
            data.get("insurer_name") or ""
        )
        try:
            shared_plan_documents.save_shared_documents(
                files,
                source=PolicyDocument.SOURCE_SHARED,
                details=details,
                hashed_email=data.get("hashed_email"),
                links=links,
                contact_email=data.get("contact_email") or "",
            )
        except shared_plan_documents.OverDailyBudget:
            shared_plan_documents.give_back_share_place(place)
            return self._refuse(shared_plan_documents.DAILY_LIMIT_MESSAGE)
        except Exception:
            shared_plan_documents.give_back_share_place(place)
            logger.opt(exception=True).error("Failed to save shared plan documents")
            form.add_error(None, "We couldn't save your files. Please try again.")
            return self.form_invalid(form)
        shared_plan_documents.note_shared(self.request, files)
        # Shown once on the thank-you page: the files saved with no text to read.
        self.request.session[self.SCANS_SESSION_KEY] = form.scans
        return redirect(self.get_success_url(files=bool(files), links=bool(links)))


class PlanDocumentsReminderView(View):
    """The share page's opt-in reminder (plan_documents_reminder). Posts
    only; the page itself draws the form."""

    def get(self, request, *args, **kwargs) -> HttpResponse:
        return redirect(reverse("share_plan_documents") + "#plan-documents-reminder")

    def post(self, request, *args, **kwargs) -> HttpResponse:
        from fighthealthinsurance import plan_documents_reminder

        prefix = PlanDocumentsReminderForm.PREFIX
        done = f"{reverse('share_plan_documents')}?reminder=1#plan-documents-reminder"
        if request.POST.get(f"{prefix}-website"):
            return redirect(done)
        refused = None
        if not shared_plan_documents.render_token_ok(request.POST.get("rendered")):
            form = PlanDocumentsReminderForm(
                prefix=prefix,
                initial={"email": request.POST.get(f"{prefix}-email", "")},
            )
            refused = "Please ask for the reminder again."
        else:
            form = PlanDocumentsReminderForm(request.POST, prefix=prefix)
            if form.is_valid():
                problem = plan_documents_reminder.schedule_reminder(
                    form.cleaned_data["email"]
                )
                if problem is None:
                    return redirect(done)
                form.add_error("email", problem)
        page = SharePlanDocumentsView()
        page.setup(request, *args, **kwargs)
        return page.render_to_response(
            page.get_context_data(
                form=SharePlanDocumentsForm(),
                reminder_form=form,
                reminder_refused=refused,
            )
        )


class DenialLanguageLibraryView(StaticIshView):
    """View for the public denial language library."""

    template_name = "denial_language_library.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        # Load denial language data
        import json

        from django.contrib.staticfiles.storage import staticfiles_storage

        try:
            with staticfiles_storage.open("denial_language.json", "r") as f:
                contents = f.read()
                if not isinstance(contents, str):
                    contents = contents.decode("utf-8")
                denial_data = json.loads(contents)

            # Sort by related_appeals count (most common first)
            sorted_denials = sorted(
                denial_data.items(),
                key=lambda x: x[1].get("related_appeals", 0),
                reverse=True,
            )

            context["denial_phrases"] = sorted_denials
            context["total_phrases"] = len(denial_data)
            context["title"] = "Denial Language Library - What Your Denial Really Means"

        except Exception as e:
            logger.error(f"Error loading denial language data: {e}")
            context["denial_phrases"] = []
            context["total_phrases"] = 0
            context["title"] = "Denial Language Library"

        return context


class StateHelpIndexView(StaticIshView):
    """View for the state-by-state help index page."""

    template_name = "state_help_index.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        from fighthealthinsurance.state_help import get_states_sorted_by_name

        context["states"] = get_states_sorted_by_name()
        context["title"] = "State-by-State Health Insurance Help"
        return context


class StateHelpView(StaticIshView):
    """View for individual state help pages."""

    template_name = "state_help.html"

    def get(self, request, slug, *args, **kwargs):
        from fighthealthinsurance.state_help import get_state_help

        # Cache state lookup to avoid duplicate call in get_context_data
        self._state = get_state_help(slug)
        if self._state is None:
            from django.http import Http404

            raise Http404(f"State help page '{slug}' not found")

        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        # Use cached state from get() to avoid duplicate lookup
        state = getattr(self, "_state", None)
        if state:
            context["state"] = state
            context["title"] = f"{state.name} Health Insurance Help"

        return context


# --- Glossary -------------------------------------------------------------
# Taken from #903 and put on main's own cached page base class rather than
# the one that PR carried, so these pages get the site's caching rules and
# whatever those rules learn later, rather than a second copy of them.
class GlossaryIndexView(StaticIshView):
    """View for the health-insurance & appeals glossary index page."""

    template_name = "glossary_index.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        from fighthealthinsurance.glossary import (
            get_terms_grouped_by_letter,
            get_terms_sorted,
        )

        terms = get_terms_sorted()
        groups = get_terms_grouped_by_letter()
        context["letter_groups"] = groups
        context["active_letters"] = {letter for letter, _ in groups}
        context["term_count"] = len(terms)
        context["title"] = "Health Insurance & Appeals Glossary"

        canonical_url = self.request.build_absolute_uri(reverse("glossary_index"))
        context["canonical_url"] = canonical_url

        # JSON-LD DefinedTermSet describing the whole glossary for search engines.
        defined_terms = [
            {
                "@type": "DefinedTerm",
                "name": term.term,
                "description": term.short,
                "url": self.request.build_absolute_uri(
                    reverse("glossary_term", kwargs={"slug": term.slug})
                ),
            }
            for term in terms
        ]
        json_ld = {
            "@context": "https://schema.org",
            "@type": "DefinedTermSet",
            "name": "Health Insurance & Appeals Glossary",
            "description": (
                "Plain-language definitions of health insurance and appeals terms "
                "to help patients understand and fight coverage denials."
            ),
            "url": canonical_url,
            "hasDefinedTerm": defined_terms,
        }
        # render_json_ld emits the full <script type="application/ld+json"> tag
        # with <, >, & escaped so glossary content can't break out of it.
        context["json_ld"] = render_json_ld(json_ld)
        return context


class GlossaryView(StaticIshView):
    """View for an individual glossary term page."""

    template_name = "glossary.html"

    def get(self, request, slug, *args, **kwargs):
        from fighthealthinsurance.glossary import get_term

        # Cache the lookup so get_context_data does not repeat it.
        self._term = get_term(slug)
        if self._term is None:
            from django.http import Http404

            raise Http404(f"Glossary term '{slug}' not found")

        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        from fighthealthinsurance.glossary import get_related_terms

        term = getattr(self, "_term", None)
        if term is None:
            return context

        context["term"] = term
        context["related_terms"] = get_related_terms(term)
        context["title"] = f"{term.term}: Definition & Meaning"

        term_url = self.request.build_absolute_uri(
            reverse("glossary_term", kwargs={"slug": term.slug})
        )
        index_url = self.request.build_absolute_uri(reverse("glossary_index"))
        context["canonical_url"] = term_url

        # JSON-LD: a DefinedTerm for the entry plus a BreadcrumbList for the
        # Home > Glossary > Term trail.
        defined_term = {
            "@context": "https://schema.org",
            "@type": "DefinedTerm",
            "name": term.term,
            "description": term.definition,
            "url": term_url,
            "inDefinedTermSet": index_url,
        }
        if term.aliases:
            defined_term["alternateName"] = list(term.aliases)

        breadcrumbs = {
            "@context": "https://schema.org",
            "@type": "BreadcrumbList",
            "itemListElement": [
                {
                    "@type": "ListItem",
                    "position": 1,
                    "name": "Home",
                    "item": self.request.build_absolute_uri(reverse("root")),
                },
                {
                    "@type": "ListItem",
                    "position": 2,
                    "name": "Glossary",
                    "item": index_url,
                },
                {
                    "@type": "ListItem",
                    "position": 3,
                    "name": term.term,
                    "item": term_url,
                },
            ],
        }
        # render_json_ld escapes <, >, & so a term's definition/aliases can't
        # break out of the <script type="application/ld+json"> block.
        context["json_ld"] = render_json_ld([defined_term, breadcrumbs])
        return context
