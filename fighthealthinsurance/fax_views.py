import secrets
from typing import Optional
from urllib.parse import urlencode

from django.conf import settings
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.cache import add_never_cache_headers
from django.utils.decorators import method_decorator
from django.views import View, generic
from django.views.decorators.cache import never_cache

import stripe
from loguru import logger

from fighthealthinsurance import common_view_logic, forms as core_forms
from fighthealthinsurance.exceptions import AppealAssemblyError
from fighthealthinsurance.generate_appeal import *
from fighthealthinsurance.helpers.fax_helpers import (
    FAX_RESEND_WINDOW,
    MAX_RESENDS_PER_NUMBER,
    RESEND_DELIVERED,
    RESEND_IN_PROGRESS,
    DirectFaxRefused,
    FaxHelperResults,
    SendFaxHelper,
)
from fighthealthinsurance.models import *
from fighthealthinsurance.stripe_utils import get_or_create_price
from fighthealthinsurance.views import (
    DENIAL_REF_QUERY_PARAM,
    add_pubmed_article_fields,
    build_back_url,
    fax_cancel_ref_choices,
    issue_fax_cancel_ref,
    resolve_fax_cancel_ref,
)

# What the fax links keep in the session for the pages they redirect to,
# whose addresses carry no ids (FaxFollowUpLinkView, SendFaxView).
# The follow-up links opened, as [ref, fax pk] pairs, the newest last.
FAX_FOLLOWUP_SESSION_KEY = "fax_followup"
FAX_SENT_SESSION_KEY = "fax_sent"  # what SendFaxHelper.remote_send_fax returned
# How many follow-up links the session keeps, so each page's form still
# re-sends its own fax when one browser opens several.
FAX_FOLLOWUPS_KEPT = 10


def _fax_link_headers(response: HttpResponse) -> HttpResponse:
    """For a response at an address that carries a fax's (uuid, hashed_email)
    pair, the redirect a known pair gets or the 404: never cached, and no
    referrer."""
    response["Referrer-Policy"] = "no-referrer"
    add_never_cache_headers(response)
    return response


def fax_link_not_found(request) -> HttpResponse:
    """The site's 404 page, without the analytics tags base.html would add.

    For a pair that matches no fax, and (error_views.page_not_found) for an
    address under the fax links' paths that matches no route. It is the one
    page that renders at an address holding a pair, and that pair may be a
    real one changed a little, such as by a ")" a mail client added.
    """
    response = render(request, "404.html", {"no_third_party_scripts": True}, status=404)
    return _fax_link_headers(response)


def _known_fax(kwargs) -> Optional[FaxesToSend]:
    """The fax a link's (uuid, hashed_email) pair names, or None."""
    return FaxesToSend.objects.filter(
        uuid=str(kwargs["uuid"]), hashed_email=kwargs["hashed_email"]
    ).first()


def _followups_opened(session) -> list:
    """The follow-up links this session opened, as [ref, fax pk] pairs, the
    newest last."""
    opened = session.get(FAX_FOLLOWUP_SESSION_KEY)
    return list(opened) if isinstance(opened, list) else []


@method_decorator(never_cache, name="dispatch")
class FaxFollowUpLinkView(View):
    """The address in the fax follow-up email, which carries the fax's (uuid,
    hashed_email) pair.

    It keeps the fax in the session and redirects to the follow-up page
    (FaxFollowUpView), whose address carries nothing. So the pair is never
    the address of a page that renders, where the analytics tags would
    report it, and is not left in the back and forward history. An unknown
    pair is a 404.
    """

    def get(self, request, **kwargs):
        fax = _known_fax(kwargs)
        if fax is None:
            return fax_link_not_found(request)
        # Opening the link lets this browser re-send the fax, so the session
        # gets a fresh key, as when intake_resume_views opens a case: a
        # session id set in the browser beforehand never gains the fax.
        request.session.cycle_key()
        # The fax gets a random ref, which the page's form posts back, so a
        # form re-sends the fax it was shown for even after this browser
        # opens another link. Kept even when the fax went through or is past
        # its window, so the page says so, rather than showing a fax another
        # link opened earlier.
        opened = _followups_opened(request.session)
        opened.append([secrets.token_urlsafe(16), fax.pk])
        request.session[FAX_FOLLOWUP_SESSION_KEY] = opened[-FAX_FOLLOWUPS_KEPT:]
        return _fax_link_headers(redirect("fax-followup-page"))

    # A re-send form rendered before the follow-up page moved posts here. It
    # gets the same redirect, to the page with the form for its fax.
    post = get


@method_decorator(never_cache, name="dispatch")
class FaxFollowUpView(generic.FormView):
    """The fax follow-up page: send the fax again, to the same number or a
    corrected one.

    The page shows the form for the fax of the link this session opened
    last, with that link's ref in the form's fax_ref field. The page says
    which fax that is, by the day it was sent and the number on file, and
    the number fills the fax number box. A POST re-sends
    the fax its ref names in this session, and a ref the session doesn't
    hold sends nothing. With no fax, the page says how to open it. A fax
    that went through, one staged more than FAX_RESEND_WINDOW ago, or one
    with a send still under way gets a page that says so in place of the
    form, and a POST for it sends nothing. A number the fax was already
    re-sent to MAX_RESENDS_PER_NUMBER times is a form error, so the person
    can try a different number, and so is a new number that a daily limit
    stops a direct fax going to (SendFaxHelper.direct_resend_refusal).
    """

    template_name = "faxfollowup.html"
    form_class = core_forms.FaxResendForm
    fax: FaxesToSend
    fax_ref: str

    def dispatch(self, request, *args, **kwargs):
        opened = _followups_opened(request.session)
        if request.method == "POST":
            ref = request.POST.get("fax_ref")
        else:
            ref = opened[-1][0] if opened else None
        fax_id = dict(opened).get(ref) if ref else None
        fax = (
            FaxesToSend.objects.filter(pk=fax_id).first()
            if isinstance(fax_id, int)
            else None
        )
        if fax is None:
            return self.in_place_of_the_form({"missing": True}, status=404)
        self.fax = fax
        self.fax_ref = ref
        refusal = SendFaxHelper.resend_refusal(fax)
        if refusal is not None:
            return self.refused(refusal)
        return super().dispatch(request, *args, **kwargs)

    def in_place_of_the_form(self, context, status: int) -> HttpResponse:
        return render(
            self.request,
            self.template_name,
            {"resend_days": FAX_RESEND_WINDOW.days, **context},
            status=status,
        )

    def refused(self, refusal: str) -> HttpResponse:
        delivered = refusal == RESEND_DELIVERED
        in_progress = refusal == RESEND_IN_PROGRESS
        return self.in_place_of_the_form(
            {
                "refused": refusal,
                "delivered": delivered,
                "in_progress": in_progress,
                "direct": self.fax.direct,
            },
            # A link past its window is a dead link, a 404 as in
            # intake_resume_views; a delivered fax, or one still being
            # sent, is a plain answer.
            status=200 if delivered or in_progress else 404,
        )

    def on_file_number_used_up(self) -> bool:
        """Whether the number on file was already re-sent to
        MAX_RESENDS_PER_NUMBER times."""
        return bool(self.fax.destination) and SendFaxHelper.resend_limit_reached(
            self.fax, self.fax.destination
        )

    def get_initial(self):
        # The number on file fills the fax number box, so a form for some
        # other fax than the one the person has in mind shows a number they
        # don't expect. Not once it can't be re-sent to: then the box asks
        # for a different one.
        fax_phone = None if self.on_file_number_used_up() else self.fax.destination
        return {"fax_ref": self.fax_ref, "fax_phone": fax_phone}

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "direct": self.fax.direct}

    def get_context_data(self, **kwargs):
        # Which fax the form is for, in the person's own details: the day
        # they sent it and the number on file. Nothing from the letter.
        # And, when the number on file is one we know is a voice line, a
        # word saying so: that is the usual reason a fax lands here.
        from fighthealthinsurance.fax_send_core import known_non_fax_number

        return super().get_context_data(
            fax_date=self.fax.date,
            fax_number=self.fax.destination,
            number_used_up=self.on_file_number_used_up(),
            max_resends=MAX_RESENDS_PER_NUMBER,
            direct=self.fax.direct,
            known_non_fax=known_non_fax_number(self.fax),
            # Why the last send failed, as the fax line told us; only for a
            # send that did fail.
            failure_reason=(
                self.fax.failure_reason
                if self.fax.sent and not self.fax.fax_success
                else None
            ),
            **kwargs,
        )

    def number_used_up(self, form):
        # A direct fax may not be to an insurer.
        check = (
            "check the number"
            if self.fax.direct
            else "check the number with your insurance company"
        )
        form.add_error(
            "fax_phone",
            f"We've already re-sent this fax to that number "
            f"{MAX_RESENDS_PER_NUMBER} times, so we can't send it there again. "
            f"Please {check} and enter a different one, or email "
            "support42@fighthealthinsurance.com.",
        )
        return self.form_invalid(form)

    def daily_limit_reached(self, form, refusal: str):
        form.add_error("fax_phone", refusal)
        return self.form_invalid(form)

    def form_valid(self, form):
        fax_phone = form.cleaned_data["fax_phone"]
        if SendFaxHelper.resend_limit_reached(self.fax, fax_phone):
            return self.number_used_up(form)
        daily_limit = SendFaxHelper.direct_resend_refusal(self.fax, fax_phone)
        if daily_limit is not None:
            return self.daily_limit_reached(form, daily_limit)
        sent = SendFaxHelper.resend(
            fax_phone=fax_phone,
            uuid=str(self.fax.uuid),
            hashed_email=self.fax.hashed_email,
        )
        if not sent:
            # Delivered, past the window, a send under way since dispatch
            # looked, or another submit used up the number's last try or the
            # day's last direct fax. No refusal now means that send has just
            # finished.
            self.fax.refresh_from_db()
            refusal = SendFaxHelper.resend_refusal(self.fax)
            if refusal is None and SendFaxHelper.resend_limit_reached(
                self.fax, fax_phone
            ):
                return self.number_used_up(form)
            if refusal is None:
                daily_limit = SendFaxHelper.direct_resend_refusal(self.fax, fax_phone)
                if daily_limit is not None:
                    return self.daily_limit_reached(form, daily_limit)
            return self.refused(refusal or RESEND_IN_PROGRESS)
        return render(
            self.request,
            "fax_followup_thankyou.html",
            {"fax_date": self.fax.date, "fax_number": fax_phone},
        )


@method_decorator(never_cache, name="dispatch")
class SendFaxView(View):
    """Stripe's success address for a fax payment (StageFaxView's
    success_url), which carries the fax's (uuid, hashed_email) pair.

    It sends the fax as before (SendFaxHelper.remote_send_fax), keeps what
    happened in the session and redirects to the sent page (FaxSentView). A
    reload or the back button then shows that page without sending again,
    and the pair is never the address of a page that renders. An unknown
    pair is a 404. A link to a fax staged more than FAX_RESEND_WINDOW ago
    sends nothing.
    """

    def get(self, request, **kwargs):
        fax = _known_fax(kwargs)
        if fax is None:
            return fax_link_not_found(request)
        if SendFaxHelper.link_expired(fax):
            request.session.pop(FAX_SENT_SESSION_KEY, None)
        else:
            request.session[FAX_SENT_SESSION_KEY] = SendFaxHelper.remote_send_fax(
                **self.kwargs
            )
        return _fax_link_headers(redirect("fax-sent"))


@method_decorator(never_cache, name="dispatch")
class FaxSentView(View):
    """The page SendFaxView redirects to: thanks, or that the fax was
    already delivered. With nothing from SendFaxView in the session, it
    says where to ask about the fax."""

    def get(self, request):
        result = request.session.get(FAX_SENT_SESSION_KEY)
        if result not in ("already_sent", "dispatched"):
            return render(request, "fax_thankyou.html", {"missing": True}, status=404)
        return render(
            request, "fax_thankyou.html", {"already_sent": result == "already_sent"}
        )


@method_decorator(never_cache, name="dispatch")
class FaxPaymentCancelledView(View):
    """Where Stripe sends someone who cancels paying for a fax.

    Cancel used to land on the home page, with the letter the person had
    just edited gone from the screen. This gives it back, editable, from the
    staged fax the server already holds, with the fax form, print and mail.

    Pressing Fax My Appeal staged the fax and started sending it before the
    checkout page opened (SendFaxHelper.stage_appeal_as_fax), so cancelling
    the payment does not stop the fax: paying is optional. The page says so,
    and offers the fax form for a corrected copy rather than as a retry.

    The address carries only a reference that opens in the browser that
    staged the fax (views.issue_fax_cancel_ref). Anything else, a stale or
    tampered reference or one from another browser, gets a page with no
    letter on it. Never cached: the page holds the letter and the case's
    secret.
    """

    def get(self, request):
        token = request.GET.get(DENIAL_REF_QUERY_PARAM)
        ref = resolve_fax_cancel_ref(request, token)
        fax = None
        if ref is not None:
            fax_uuid, hashed_email = ref
            fax = (
                FaxesToSend.objects.filter(uuid=fax_uuid, hashed_email=hashed_email)
                .select_related("denial_id")
                .first()
            )
        denial = fax.denial_id if fax is not None else None
        if fax is None or denial is None:
            return render(request, "fax_payment_cancelled.html", status=404)
        choices = fax_cancel_ref_choices(request, token)

        if fax.sent and fax.fax_success:
            fax_status = "sent"
        elif fax.sent:
            fax_status = "failed"
        else:
            fax_status = "sending"

        fax_form = core_forms.FaxForm(
            initial={
                "denial_id": denial.denial_id,
                "email": fax.email,
                "semi_sekret": denial.semi_sekret,
                "fax_phone": fax.destination or denial.appeal_fax_number,
                # The insurer as the person typed it on the fax form, from the
                # reference or the staged fax, and whether the health history
                # went, from the reference: the staged fax keeps the history's
                # text but not the choice. The page fills their name in from
                # what this browser holds.
                "insurance_company": (
                    choices.get("insurer")
                    or fax.insurance_company
                    or denial.insurance_company
                ),
                "include_provided_health_history": choices.get(
                    "include_history", False
                ),
            }
        )
        # Only the articles the person left ticked, so a corrected copy
        # carries what the first one did.
        chosen_pmids = (
            {str(pmid) for pmid in fax.pmids} if isinstance(fax.pmids, list) else None
        )
        add_pubmed_article_fields(
            fax_form,
            common_view_logic.ChooseAppealHelper.candidate_articles(
                denial.denial_id, denial
            ),
            chosen_pmids,
        )
        return render(
            request,
            "appeal.html",
            context={
                # The draft box holds the letter that was sent, and the
                # finished-letter box starts empty, so appeal.ts builds it
                # from the draft and keeps it in step with later edits. A
                # filled finished box reads to the script as the person's own
                # edit, after which edits to the draft never reach the fax.
                "appeal": fax.appeal_text,
                "user_email": fax.email,
                "denial_id": denial.denial_id,
                "semi_sekret": denial.semi_sekret,
                "follow_up_path": denial.follow_up_path(),
                "fax_form": fax_form,
                "fax_payment_cancelled": True,
                "fax_status": fax_status,
                "current_step": 8,
                "back_url": build_back_url(
                    request,
                    "generate_appeal",
                    denial.denial_id,
                    fax.email,
                    denial.semi_sekret,
                ),
                "back_label": "Back to appeals",
                "fhi_always_restore": True,
            },
        )


def posted_fax_amount(request) -> tuple[int, Optional[str]]:
    """The pay-what-you-want fax price posted, in dollars, and an error for
    the page when it isn't a whole number from 0 to 1000 (then the amount
    is 0).

    The page's script fills fax_amount; without it, the radio button
    (fax_pwyw), and its custom box (fax_amount_custom), are read instead.
    """
    fax_pwyw_selection = request.POST.get("fax_pwyw", "0")
    fax_amount_raw = request.POST.get("fax_amount")
    if not fax_amount_raw:
        if fax_pwyw_selection == "custom":
            fax_amount_raw = request.POST.get("fax_amount_custom") or "0"
            logger.info("Using fax_amount_custom fallback (JavaScript may be disabled)")
        else:
            fax_amount_raw = fax_pwyw_selection or "0"
    try:
        fax_amount = int(fax_amount_raw)
    except (ValueError, TypeError):
        logger.warning(
            f"Invalid fax_amount received: {fax_amount_raw} (not a valid integer)"
        )
        return 0, "Invalid fax amount. Please enter a number between 0 and 1000."
    if not (0 <= fax_amount <= 1000):
        logger.warning(
            f"Invalid fax_amount received: {fax_amount} (out of valid range 0-1000)"
        )
        return 0, "Fax amount must be between 0 and 1000."
    return fax_amount, None


def fax_checkout_url(
    request,
    staged: FaxHelperResults,
    email: str,
    amount: int,
    success_url: str,
    cancel_url: str,
    product_label: str = "Appeal Fax",
) -> str:
    """A Stripe checkout page for paying ``amount`` dollars for a staged
    fax. The fax is already sending, so paying is optional."""
    stripe.api_key = settings.STRIPE_API_SECRET_KEY
    _product_id, price_id = get_or_create_price(
        product_name=f"{product_label} - ${amount}",
        amount=amount * 100,  # Convert to cents
        currency="usd",
        recurring=False,
    )
    items = [{"price": price_id, "quantity": 1}]
    stripe_recovery_info = StripeRecoveryInfo.objects.create(items=items)
    metadata: dict[str, str] = {
        "payment_type": "fax",
        "fax_request_uuid": str(staged.uuid),
        "recovery_info_id": str(stripe_recovery_info.id),
    }
    # Capture client IP/ASN into the session metadata so an expired
    # checkout can be tied back to the originating client (the expiry
    # webhook comes from Stripe, not the user).
    from fhi_users.audit import tracking_metadata_for_request

    metadata.update(tracking_metadata_for_request(request))
    checkout = stripe.checkout.Session.create(
        line_items=items,  # type: ignore
        mode="payment",  # No subscriptions
        success_url=success_url,
        cancel_url=cancel_url,
        customer_email=email,
        metadata=metadata,
    )
    if checkout.url is None:
        raise Exception("Could not create checkout url")
    return checkout.url


@method_decorator(never_cache, name="dispatch")
class DirectFaxView(generic.FormView):
    """Fax a PDF the person already has, to any number, with no appeal flow
    before it: an appeal they wrote themselves, or a form their insurer
    asked for.

    The fax goes through the same senders, retries and follow-up email as
    an appeal fax (SendFaxHelper.stage_direct_fax), and starts sending as
    soon as the form is sent: paying, pay what you want, is optional, as
    for an appeal fax. Each email address, each number, and the page as a
    whole send only so many a day (SendFaxHelper.direct_fax_refusal).
    """

    template_name = "direct_fax.html"
    form_class = core_forms.DirectFaxForm

    def get_context_data(self, **kwargs):
        from fighthealthinsurance.helpers.fax_helpers import DIRECT_FAX_PER_EMAIL

        return super().get_context_data(per_day=DIRECT_FAX_PER_EMAIL, **kwargs)

    def form_valid(self, form):
        data = form.cleaned_data
        fax_amount, amount_error = posted_fax_amount(self.request)
        if amount_error is not None:
            form.add_error(None, amount_error)
            return self.form_invalid(form)
        try:
            staged = SendFaxHelper.stage_direct_fax(
                document=form.document_bytes,
                email=data["email"],
                fax_number=data["fax_phone"],
                name=data["name"],
            )
        except DirectFaxRefused as refusal:
            form.add_error(None, str(refusal))
            return self.form_invalid(form)
        except Exception:
            logger.opt(exception=True).error("Could not stage a direct fax")
            form.add_error(
                None,
                "We couldn't start sending your fax, so nothing was sent. "
                "Please try again in a few minutes.",
            )
            return self.form_invalid(form)
        if fax_amount == 0:
            return redirect("direct-fax-sent")
        sent_url = self.request.build_absolute_uri(reverse("direct-fax-sent"))
        try:
            checkout_url = fax_checkout_url(
                self.request,
                staged,
                email=data["email"],
                amount=fax_amount,
                success_url=sent_url + "?" + urlencode({"paid": "1"}),
                # The fax is already on its way, so cancelling the payment
                # lands on the same page, which says so.
                cancel_url=sent_url,
                product_label="Fax",
            )
        except Exception:
            # The fax is already sending, so an error page here would read
            # as a failed fax, and sending the form again would fax it twice
            # (review). The sent page says payment couldn't start.
            logger.opt(exception=True).error(
                "Could not start checkout for a direct fax that is sending"
            )
            return redirect(
                reverse("direct-fax-sent") + "?" + urlencode({"payment": "unavailable"})
            )
        return redirect(checkout_url)


class DirectFaxSentView(generic.TemplateView):
    """Where the direct fax page sends someone once their fax is on its way,
    paid or not. The address carries nothing about the fax."""

    template_name = "direct_fax_sent.html"

    def get_context_data(self, **kwargs):
        return super().get_context_data(
            paid=self.request.GET.get("paid") == "1",
            payment_unavailable=self.request.GET.get("payment") == "unavailable",
            **kwargs,
        )


class StageFaxView(generic.FormView):
    form_class = core_forms.FaxForm
    template_name = "appeal.html"

    def get_context_data(self, **kwargs):
        try:
            ctx = super().get_context_data(**kwargs)
            # Get the form object because it's a form view.
            form = ctx.get("form")

            # Template expects `fax_form`, not `form`
            ctx["fax_form"] = form
            if self.request.method == "POST" and ctx:
                ctx.setdefault(
                    "appeal", self.request.POST.get("completed_appeal_text", "")
                )
                ctx.setdefault("denial_id", self.request.POST.get("denial_id"))
                ctx.setdefault("user_email", self.request.POST.get("email"))
                denial = common_view_logic.get_denial_for_action(
                    self.request.POST.get("denial_id"),
                    self.request.POST.get("email", ""),
                    self.request.POST.get("semi_sekret", ""),
                )
                ctx["follow_up_path"] = denial and denial.follow_up_path()
            return ctx
        except Exception as e:
            logger.exception(f"Failed to build template context for StageFaxView: {e}")
            # Return safe empty context to prevent template errors
            return {"fax_form": self.get_form()}

    def form_valid(self, form):
        logger.debug("Valid fax form received")
        form_data = form.cleaned_data
        # Before anything is staged: an error page after that would read as a
        # failed fax, and sending the form again would fax it twice.
        fax_amount, amount_error = posted_fax_amount(self.request)
        if amount_error is not None:
            form.add_error(None, amount_error)
            return self.form_invalid(form)
        # Get all of the articles the user wants to send
        pubmed_checkboxes = [
            key[len("pubmed_") :]
            for key, value in self.request.POST.items()
            if key.startswith("pubmed_") and value == "on"
        ]
        form_data["pubmed_ids_parsed"] = pubmed_checkboxes
        logger.debug(f"Pubmed IDs: {pubmed_checkboxes}")
        # Make sure the denial secret is present
        denial = Denial.objects.filter(semi_sekret=form_data["semi_sekret"]).get(
            denial_id=form_data["denial_id"]
        )
        form_data["company_name"] = (
            "Fight Health Insurance -- a service of Totally Legit Co"
        )
        form_data["include_cover"] = True
        denial.appeal_fax_number = form_data["fax_phone"] or self.request.POST.get(
            "fax_phone"
        )
        denial.save()
        try:
            appeal = common_view_logic.AppealAssemblyHelper().create_or_update_appeal(
                **form_data
            )
        except AppealAssemblyError as e:
            logger.warning(f"Fax not staged, the document could not be built: {e}")
            form.add_error(
                None,
                "We couldn't build your fax, so nothing was sent. Please try "
                "again, or print your appeal below and mail or fax it yourself.",
            )
            return self.form_invalid(form)
        staged = SendFaxHelper.stage_appeal_as_fax(
            appeal=appeal,
            email=form_data["email"],
            fax_number=form_data["fax_phone"],
            name=form_data["name"],
            insurance_company=form_data["insurance_company"],
            health_history=common_view_logic.AppealAssemblyHelper.health_history_to_send(
                denial, form_data["include_provided_health_history"]
            ),
        )
        if form.placeholders_sent_as_they_are:
            # How many, and nothing else: never the letter or the blanks.
            logger.info(
                "Fax staged with placeholders the sender confirmed: "
                f"{form.placeholders_sent_as_they_are}"
            )
        if fax_amount == 0:
            # Free fax - send immediately
            logger.debug(f"Fax amount is zero, sending directly.")
            SendFaxHelper.remote_send_fax(
                uuid=staged.uuid,
                hashed_email=staged.hashed_email,
            )
            return render(self.request, "fax_thankyou.html")

        # Cancelling brings the person back to their letter, not the home
        # page. The address names the staged fax only through a reference
        # this browser's session can open.
        cancel_path = reverse("fax_payment_cancelled")
        cancel_ref = issue_fax_cancel_ref(
            self.request,
            staged.uuid,
            staged.hashed_email,
            include_history=bool(form_data.get("include_provided_health_history")),
            insurer=form_data.get("insurance_company"),
        )
        if cancel_ref:
            cancel_path += "?" + urlencode({DENIAL_REF_QUERY_PARAM: cancel_ref})
        try:
            checkout_url = fax_checkout_url(
                self.request,
                staged,
                email=form.cleaned_data["email"],
                amount=fax_amount,
                success_url=self.request.build_absolute_uri(
                    reverse(
                        "sendfaxview",
                        kwargs={
                            "uuid": staged.uuid,
                            "hashed_email": staged.hashed_email,
                        },
                    ),
                ),
                cancel_url=self.request.build_absolute_uri(cancel_path),
            )
        except Exception:
            # The fax is already sending, as in DirectFaxView, so the page
            # says so, and that payment couldn't start.
            logger.opt(exception=True).error(
                "Could not start checkout for an appeal fax that is sending"
            )
            return render(
                self.request, "fax_thankyou.html", {"payment_unavailable": True}
            )
        return redirect(checkout_url)
