import os
import json
import typing
from typing import TYPE_CHECKING

from django import forms
from django.conf import settings
from django.forms import CheckboxInput, ModelForm, Textarea

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from loguru import logger
from django_recaptcha import client as recaptcha_client
from django_recaptcha.fields import ReCaptchaField, ReCaptchaV2Checkbox
import http.client

if TYPE_CHECKING:
    # Typing-only base so mypy knows ``self.fields`` exists. At runtime the
    # mixin stays a plain ``object`` so it doesn't interfere with the form
    # metaclass or MRO of the concrete forms that use it.
    from django.forms import BaseForm as _ReCaptchaMixinBase
else:
    _ReCaptchaMixinBase = object

from fighthealthinsurance import consent, upload_limits
from fighthealthinsurance.form_utils import *
from fighthealthinsurance.letter_placeholders import (
    blanks_to_name,
    describe_placeholders,
    find_placeholders_as_written,
)
from fighthealthinsurance.models import (
    LETTER_REVIEW_NOTE_MAX,
    LETTER_REVIEW_VERDICTS,
    DenialTypes,
    InsuranceCompany,
    InsurancePlan,
    LetterSent,
    OTHER_INSURANCE_NO,
    OTHER_INSURANCE_UNSURE,
    OTHER_INSURANCE_YES,
    InterestedProfessional,
    PlanSource,
)

# Referral source choices used across multiple forms
REFERRAL_SOURCE_CHOICES = [
    ("", "-- Please select --"),
    ("Search Engine (Google, Bing, etc.)", "Search Engine (Google, Bing, etc.)"),
    (
        "Social Media (Facebook, Twitter, etc.)",
        "Social Media (Facebook, Twitter, etc.)",
    ),
    ("Friend or Family", "Friend or Family"),
    ("Healthcare Provider", "Healthcare Provider"),
    ("News Article or Blog", "News Article or Blog"),
    ("Other", "Other"),
]


# The error code a captcha tick Google calls "timeout-or-duplicate" gets: a
# tick older than two minutes (say the person went back to their chat app and
# returned), or the same tick sent twice by a double press. Neither says the
# person is a bot, so a page can ask them to tick the box again.
CAPTCHA_EXPIRED = "captcha_expired"


class CheckboxReCaptchaField(ReCaptchaField):
    """The "I'm not a robot" checkbox, with an expired or reused tick told
    apart from a rejected one.

    django-recaptcha raises captcha_invalid for every answer Google refuses
    and only logs the reason, so this is its checkbox check with the reason
    kept: an unticked box is "required", an expired or reused tick is
    CAPTCHA_EXPIRED, Google out of reach is "captcha_error", and anything
    else Google refuses is "captcha_invalid".
    """

    default_error_messages = {
        CAPTCHA_EXPIRED: 'Your "I\'m not a robot" tick ran out or was already '
        "used. Tick it again, then press the button.",
    }

    def validate(self, value):
        forms.CharField.validate(self, value)
        try:
            check = recaptcha_client.submit(
                recaptcha_response=value,
                private_key=self.private_key,
                remoteip=self.get_remote_ip(),
            )
        except (OSError, http.client.HTTPException, ValueError):
            # Google unreachable, slow, erroring or answering nonsense: OSError
            # covers URLError, HTTPError, timeouts, resets and SSL errors, and
            # ValueError a reply that isn't JSON. django-recaptcha caught
            # HTTPError only.
            raise ValidationError(
                self.error_messages["captcha_error"], code="captcha_error"
            )
        if not check.is_valid:
            # As django-recaptcha logs it: Google's reason codes only.
            logger.warning(f"ReCAPTCHA validation failed due to: {check.error_codes}")
            if "timeout-or-duplicate" in (check.error_codes or []):
                raise ValidationError(
                    self.error_messages[CAPTCHA_EXPIRED], code=CAPTCHA_EXPIRED
                )
            raise ValidationError(
                self.error_messages["captcha_invalid"], code="captcha_invalid"
            )


class ReCaptchaOptionalMixin(_ReCaptchaMixinBase):
    """Adds an optionally-enforced reCAPTCHA field to a form.

    Order matters: list this mixin **before** ``forms.Form`` /
    ``forms.ModelForm`` in the base classes, and declare a placeholder
    ``captcha`` field so the form metaclass collects it::

        class MyForm(ReCaptchaOptionalMixin, forms.ModelForm):
            captcha = forms.CharField(required=False, widget=forms.HiddenInput())

    The real ReCaptchaField is swapped in by this mixin's ``__init__``. Django's
    ``BaseForm.__init__`` does not call ``super().__init__()``, so the mixin
    must precede the form base in the MRO for its ``__init__`` to run at all;
    listing it *after* the form base silently leaves the hidden no-op field in
    place and disables the captcha.

    The placeholder is a hidden no-op CharField and is swapped to a real
    ReCaptchaField at instance construction time when Django settings have both
    RECAPTCHA_PUBLIC_KEY and RECAPTCHA_PRIVATE_KEY configured and
    RECAPTCHA_TESTING is not enabled. Gating on django.conf.settings (rather
    than os.environ at import time) keeps a single source of truth and makes
    the behavior testable via override_settings.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self._is_recaptcha_enabled():
            self.fields["captcha"] = CheckboxReCaptchaField(
                widget=ReCaptchaV2Checkbox()
            )

    @staticmethod
    def _is_recaptcha_enabled() -> bool:
        """Return True when reCAPTCHA should be enforced.

        Requires both RECAPTCHA_PUBLIC_KEY and RECAPTCHA_PRIVATE_KEY to be
        set (non-empty) and RECAPTCHA_TESTING to not be enabled.
        """
        if getattr(settings, "RECAPTCHA_TESTING", False):
            return False
        return bool(
            getattr(settings, "RECAPTCHA_PUBLIC_KEY", "")
            and getattr(settings, "RECAPTCHA_PRIVATE_KEY", "")
        )


class ChooserCaptchaForm(ReCaptchaOptionalMixin, forms.Form):
    """The Appeal Arena's "I'm not a robot" check: the same checkbox the
    site's other public forms use. The Arena is a React page, so the tick's
    token arrives on the first next-task request (rest_views.ChooserViewSet)
    rather than in a form post; checking it through this form keeps one
    rule for when the captcha is on (both keys set, RECAPTCHA_TESTING off)
    and one reading of Google's answers (CheckboxReCaptchaField)."""

    captcha = forms.CharField(required=False, widget=forms.HiddenInput())


# Actual forms
class _InterestedProfessionalFieldsForm(forms.ModelForm):
    """Shared field declarations for the interested-professional intake forms.

    Not used directly. Concrete subclasses layer on their own spam protection:
    :class:`InterestedProfessionalForm` (the on-site /pro_version form) adds
    reCAPTCHA via ``ReCaptchaOptionalMixin``, while
    :class:`ExternalInterestedProfessionalForm` (the off-site fightpaperwork.com
    classic form) uses a honeypot because its host page runs no JavaScript.
    """

    business_name = forms.CharField(required=False)
    address = forms.CharField(
        required=False,
    )
    comments = forms.CharField(
        required=False,
        widget=forms.Textarea(
            attrs={
                "placeholder": "ENTER YOUR COMMENTS HERE. WE WELCOME FEEDBACK!",
                "class": "comments form-textarea-wide",
            }
        ),
    )
    phone_number = forms.CharField(required=False)
    job_title_or_provider_type = forms.CharField(required=False)
    most_common_denial = forms.CharField(
        required=False,
        widget=forms.Textarea(
            attrs={
                "placeholder": "ENTER COMMON DENIALS HERE",
                "class": "most_common_denial form-textarea-medium",
            }
        ),
    )

    class Meta:
        model = InterestedProfessional
        # Positive allow-list of the public intake fields. A `fields` list
        # (rather than `exclude`) means any model field NOT named here — the
        # payment/state flags and, crucially, the internal proconnector_*
        # workflow fields (proconnector_attempted, proconnector_skipped, ...) —
        # can never be mass-assigned from a public POST. That matters because a
        # crafted submission setting proconnector_attempted/skipped=True would
        # otherwise drop the lead out of proconnector.processable_queryset().
        fields = [
            "name",
            "email",
            "business_name",
            "address",
            "comments",
            "phone_number",
            "job_title_or_provider_type",
            "most_common_denial",
        ]


class InterestedProfessionalForm(
    ReCaptchaOptionalMixin, _InterestedProfessionalFieldsForm
):
    captcha = forms.CharField(required=False, widget=forms.HiddenInput())


class ExternalInterestedProfessionalForm(_InterestedProfessionalFieldsForm):
    """Off-site (fightpaperwork.com) classic-HTML variant of the interest form.

    Captures the same fields as :class:`InterestedProfessionalForm` but drops
    reCAPTCHA: the static Fight Paperwork page runs no JavaScript, so the form
    is submitted as a classic top-level POST and bot protection is a hidden
    honeypot instead. ``website`` is invisible to humans; any non-empty value
    marks the submission as a bot, which the view drops silently.
    """

    website = forms.CharField(required=False, widget=forms.HiddenInput())


class DeleteDataForm(forms.Form):
    """Base form for data deletion — email-only, no captcha.

    Used by `AdminDeleteDataView` (staff-authenticated deletion flow).
    The public HTML flow uses `PublicDeleteDataForm` (below) which adds
    a reCAPTCHA field.
    """

    email = forms.EmailField(required=True)


class PublicDeleteDataForm(ReCaptchaOptionalMixin, DeleteDataForm):
    """Public-facing delete data form with reCAPTCHA protection.

    Used by the unauthenticated public deletion request flow to prevent
    bots from spamming deletion request emails. See ReCaptchaOptionalMixin
    for how the captcha field is conditionally enforced.
    """

    captcha = forms.CharField(required=False, widget=forms.HiddenInput())


class IntakeResumeForm(StyledWidgetsMixin, forms.Form):
    """The email address a resume link asks for before it opens a case."""

    email = forms.EmailField(
        required=True,
        max_length=300,
        label="Email address you used",
        widget=forms.EmailInput(attrs={"autocomplete": "email"}),
    )


class ShareAppealForm(forms.Form):
    # The same three fields as DenialRefForm: a case is found by its id, its
    # email and its secret together, as ChooseAppealForm finds it.
    denial_id = forms.IntegerField(required=True, widget=forms.HiddenInput())
    email = forms.CharField(required=True, widget=forms.HiddenInput())
    semi_sekret = forms.CharField(required=True, widget=forms.HiddenInput())
    # The most the assistant's prepare_appeal takes for a letter
    # (mcp_server.LETTER_MAX_CHARS), well past any real appeal.
    APPEAL_TEXT_MAX_CHARS = 20_000
    appeal_text = forms.CharField(required=True, max_length=APPEAL_TEXT_MAX_CHARS)


class BaseDenialForm(forms.Form):
    zip = forms.CharField(required=False)
    pii = forms.BooleanField(required=True)
    tos = forms.BooleanField(required=True)
    privacy = forms.BooleanField(required=True)
    store_raw_email = forms.BooleanField(required=False)
    use_external_models = forms.BooleanField(required=False, initial=True)
    denial_text = forms.CharField(required=True)
    email = forms.EmailField(required=True)
    # Unticked until the person ticks it: the site promises no dark patterns.
    subscribe = forms.BooleanField(required=False, initial=False)


class DenialForm(BaseDenialForm):
    # The intake page's "this is for my own appeal" box. Only this form has
    # it: ProDenialForm is the professional version the box points people to.
    personalonly = forms.BooleanField(
        required=True,
        error_messages={
            "required": "Please tick the box to confirm this appeal is yours, or for someone you're helping who asked you to."
        },
    )

    # What the intake page says about a field it cannot take, in the list at
    # the top of a page the server sends back, and under the email field when
    # the address typed is not one it can use. ProDenialForm keeps Django's
    # words: each form gets its own copy of every field, so these stay here.
    INTAKE_ERROR_MESSAGES = {
        "denial_text": {
            "required": "Please paste your denial letter, or describe what was denied."
        },
        "email": {
            "required": "We need your email to go on.",
            "invalid": "Please check your email address. It should look like name@example.com.",
        },
        "pii": {
            "required": "Please tick the box to confirm you've taken your personal details out of the letter."
        },
        "privacy": {
            "required": "Please tick the box to confirm you've read the privacy policy."
        },
        "tos": {"required": "Please tick the box to agree to the terms of service."},
    }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name, messages in self.INTAKE_ERROR_MESSAGES.items():
            self.fields[name].error_messages.update(messages)
        # The page's own label for it, so an error on it names the field the
        # way the page does.
        self.fields["zip"].label = "ZIP code"


class ServerOCRForm(forms.Form):
    """The intake form's own boxes that /server_side_ocr needs ticked before
    it reads an upload (consent.SERVER_OCR_BOXES)."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        intake = DenialForm()
        for name in consent.SERVER_OCR_BOXES:
            self.fields[name] = intake.fields[name]


class AssistantTermsForm(ReCaptchaOptionalMixin, DenialForm):
    """The terms page an assistant's chat link opens (assistant_terms_views.py):
    the intake form's fields and boxes, who the appeal is for, and a bot check."""

    ON_BEHALF_CHOICES = [
        ("me", "Me"),
        (
            "helping",
            "Someone I'm helping who asked me to and is fine with this site "
            "keeping it as the privacy policy says",
        ),
    ]

    on_behalf = forms.ChoiceField(
        choices=ON_BEHALF_CHOICES,
        required=True,
        widget=forms.RadioSelect,
        error_messages={"required": "Please say who this appeal is for."},
    )
    captcha = forms.CharField(required=False, widget=forms.HiddenInput())


class ProDenialForm(BaseDenialForm):
    # In pro we can fetch email from the patient object
    primary_professional = forms.CharField(required=False)
    patient_id = forms.CharField(required=False)
    insurance_company = forms.CharField(required=False)
    insurance_company_obj = forms.ModelChoiceField(
        queryset=InsuranceCompany.objects.all(),
        required=False,
    )
    insurance_plan_obj = forms.ModelChoiceField(
        queryset=InsurancePlan.objects.all(),
        required=False,
    )
    patient_visible = forms.BooleanField(required=False)
    denial_id = forms.IntegerField(required=False)


class DenialRefForm(StyledWidgetsMixin, forms.Form):
    denial_id = forms.IntegerField(required=True, widget=forms.HiddenInput())
    email = forms.CharField(required=True, widget=forms.HiddenInput())
    semi_sekret = forms.CharField(required=True, widget=forms.HiddenInput())


class HealthHistory(DenialRefForm):
    # health_history.html renders no checkbox for either consent flag, and an
    # unchecked BooleanField is absent from the POST and cleans to False, which
    # _update_denial reads as a decision. So every Next used to revoke whatever
    # the person had chosen.
    #
    # They cannot simply be dropped either: rest_serializers builds
    # HealthHistoryFormSerializer from this form and drf_braces strips anything
    # the form does not declare, so removing them stopped the API revoking a
    # consent it was explicitly told to revoke, while still answering 201.
    # They stay here for the API, and PlanDocumentsView drops the ones its own
    # page never asked about.
    health_history = forms.CharField(required=False)
    # A digest of the history this page was rendered with, so the save can
    # tell a stale page passing through from someone actually editing. The
    # digest rather than the text: a hidden field holding the history itself
    # would put it in the DOM and in the POST body a second time, and it is
    # the most sensitive column on the row.
    health_history_seen = forms.CharField(required=False, widget=forms.HiddenInput)
    health_history_anonymized = forms.BooleanField(required=False)
    include_provided_health_history_in_appeal = forms.BooleanField(required=False)
    # The answer to the box this page renders. Declared here and not on
    # DenialRefForm on purpose: ProPostInferedForm also descends from that
    # base, its optional booleans clean to False when a caller omits them,
    # and find_next_steps persists what it is given, so a professional
    # posting next steps would silently revoke a consent nobody asked them
    # about.
    health_history_consent = forms.BooleanField(required=False)


class PlanDocumentsForm(DenialRefForm):
    # The file types the appeal's reader parses, for the input's accept, so
    # the picker offers what the check below takes.
    ACCEPT = ",".join(sorted(upload_limits.SUPPORTED_POLICY_EXTENSIONS))

    plan_documents = MultipleFileField(
        required=False, widget=MultipleFileInput(attrs={"accept": ACCEPT})
    )
    # Not the appeal's: DenialCollectedView takes it out before update_denial.
    share_for_research = share_for_research_field()

    def clean_plan_documents(self) -> list:
        """The same checks as every other plan document upload (a supported
        format, at most 20MB each) before any file is stored: the files are
        encrypted and kept, and the appeal's reader skips one it cannot
        parse or that is over its size, so an unchecked file was stored for
        nothing and counted on the page as added."""
        files = [f for f in self.cleaned_data.get("plan_documents") or [] if f]
        upload_limits.validate_uploads(
            files, each=[upload_limits.validate_policy_document]
        )
        return files


class ChooseAppealForm(DenialRefForm):
    appeal_text = forms.CharField(
        widget=forms.Textarea(attrs={"class": "appeal_text"}), required=True
    )
    # Optional id of the ProposedAppeal row generated for this draft.
    # When present, ChooseAppealHelper uses it to preserve model attribution
    # even after sub_in_appeals rewrites the raw text the user sees.
    proposed_appeal_id = forms.IntegerField(required=False, widget=forms.HiddenInput())
    # Set by the browser when the draft's streaming frame said it was never
    # stored (id "unknown" / save_failed): the stored drafts are then no
    # evidence of which model produced it, so sole-draft inference is off.
    draft_unsaved = forms.BooleanField(required=False, widget=forms.HiddenInput())
    # Set by the browser once the textarea is changed, so the chosen row can
    # say whether the draft was sent as generated (ProposedAppeal.editted).
    editted = forms.BooleanField(required=False, widget=forms.HiddenInput())
    # The ids of the drafts on screen when the pick was made (a JSON list of
    # ints), so the usage dashboard's "presented" can count what was shown
    # rather than everything generated. Anything unparseable is dropped.
    presented_ids = forms.CharField(required=False, widget=forms.HiddenInput())

    # Bounded: a page never shows more than a few dozen drafts.
    MAX_PRESENTED_IDS = 100

    def clean_presented_ids(self) -> typing.Optional[typing.List[int]]:
        raw = (self.cleaned_data.get("presented_ids") or "").strip()
        if not raw:
            return None
        try:
            values = json.loads(raw)
        except (ValueError, RecursionError):
            # Not JSON, or nested past the parser's depth: not a report.
            return None
        if not isinstance(values, list):
            return None
        ids: typing.List[int] = []
        for value in values[: self.MAX_PRESENTED_IDS]:
            try:
                candidate = int(value)
            except (TypeError, ValueError, OverflowError):
                # OverflowError: a JSON 1e999 parses to inf.
                continue
            # A row id fits a signed 64-bit column; anything else is junk
            # that sqlite would refuse as a query parameter.
            if 0 < candidate < 2**63:
                ids.append(candidate)
        # A parsed list is a report even when empty ("nothing stored was on
        # screen"); None is kept for "nobody said".
        return ids


class ChooseEscalationLetterForm(DenialRefForm):
    escalation_uuid = forms.UUIDField(required=True, widget=forms.HiddenInput())
    letter_text = forms.CharField(
        widget=forms.Textarea(attrs={"class": "appeal_text"}), required=True
    )


class FaxNumberCheckMixin:
    """Asks the person to check a fax number we know is not a fax line.

    The number people most often type into the fax box is their insurer's
    member-services phone number: it is the one printed biggest on a denial
    letter. A fax to it rings a phone menu and fails a day later, so when
    ``fax_phone`` is a number we know does not take faxes
    (fax_number_check.lookup_non_fax_number) the form is turned back with a
    note saying so, and a box to tick for someone who has checked and wants
    to send it anyway: our list can be wrong.

    The box is off the form (``_hold_fax_number_box`` in ``__init__``) until
    the number calls for it, like FaxForm's "Send it as it is" box, so no
    other page shows it. Once ticked it stays ticked while the number is
    still on the list, so another error on the page does not ask again.

    The box and the note speak of the insurer's fax number for appeals,
    except on a form for a direct fax (FaxesToSend.direct), which can go to
    anyone: that form sets ``direct_fax``.
    """

    FAX_NUMBER_BOX = "fax_number_is_right"
    direct_fax: bool = False

    @staticmethod
    def fax_number_box() -> forms.BooleanField:
        """The box; each form declares it as ``fax_number_is_right``."""
        return forms.BooleanField(
            required=False,
            label="I've checked: this is the fax number for appeals",
            label_suffix="",
            template_name="partials/check_row_field.html",
        )

    fields: dict
    data: typing.Any
    files: typing.Any
    cleaned_data: dict

    def _hold_fax_number_box(self) -> None:
        self._fax_number_box = self.fields.pop(self.FAX_NUMBER_BOX)
        if self.direct_fax:
            self._fax_number_box.label = "I've checked: this is a fax number"

    def _check_fax_number(self) -> None:
        from fighthealthinsurance.fax_number_check import lookup_non_fax_number

        number = self.cleaned_data.get("fax_phone")
        if not number:
            return
        try:
            non_fax = lookup_non_fax_number(number)
        except Exception:
            # Only the warning rides on this; never stop a fax over it.
            logger.opt(exception=True).warning("Known non-fax number lookup failed")
            return
        if non_fax is None:
            return
        box = self._fax_number_box
        name = self.add_prefix(self.FAX_NUMBER_BOX)  # type: ignore[attr-defined]
        confirmed = bool(box.widget.value_from_datadict(self.data, self.files, name))
        fields = list(self.fields.items())
        names = [n for n, _ in fields]
        at = names.index("fax_phone") + 1 if "fax_phone" in names else len(fields)
        fields.insert(at, (self.FAX_NUMBER_BOX, box))
        self.fields = dict(fields)
        if confirmed:
            return
        if self.direct_fax:
            where_to_check = "Please check the number with whoever you're faxing. "
        else:
            where_to_check = (
                "Please check your denial letter or your "
                "insurance company's website for the fax number for appeals. "
            )
        self.add_error(  # type: ignore[attr-defined]
            "fax_phone",
            forms.ValidationError(
                f"We think {number} is {non_fax.description}, so a fax to it "
                f"won't go through. {where_to_check}"
                "If you're sure this is the right fax number, tick the box "
                "under it and send again.",
                code="known_non_fax_number",
            ),
        )


class FaxForm(DenialRefForm, FaxNumberCheckMixin):
    name = forms.CharField(
        required=True,
        # FaxesToSend.name keeps it for a rebuilt cover.
        max_length=300,
        label="Your full name",
        help_text="This will appear on the fax cover page.",
        widget=forms.TextInput(attrs={"placeholder": "e.g., Jane Smith"}),
    )
    insurance_company = forms.CharField(
        required=True,
        label="Insurance company name",
        help_text="The company receiving this fax.",
        widget=forms.TextInput(attrs={"placeholder": "e.g., Aetna, Blue Cross"}),
    )
    fax_phone = forms.CharField(
        required=True,
        label="Fax number for appeals",
        help_text="Check your denial letter for the appeals fax number.",
        widget=forms.TextInput(
            attrs={"placeholder": "e.g., 1-800-555-1234", "type": "tel"}
        ),
    )
    fax_number_is_right = FaxNumberCheckMixin.fax_number_box()
    completed_appeal_text = forms.CharField(
        widget=forms.Textarea(attrs={"class": "appeal_text"}),
        required=True,
        label="Your appeal letter",
    )
    # Some of what the blank check finds is not a blank: an acronym in
    # brackets like [ERISA], a name typed inside the brackets, a line to sign
    # on. This box, "Send it as it is", says yes to the blanks the page names,
    # and to the ones the person already said yes to, and to nothing else:
    # its value is that list (JSON, each blank exactly as the letter has it),
    # so a ticked box posts the list and an unticked one posts nothing. A
    # letter with more blanks than a message names is named ten at a time. The appeal page's "Send anyway" posts a list of its own
    # under the same name, in a hidden field. A letter with blanks is faxed
    # only when every blank in it is on a posted list.
    # The box is off the form (see __init__) until clean() holds a letter for
    # its blanks, so it shows under the letter on the page that names them,
    # and on no other: a page turned back for something else, like a name of
    # only spaces, has none. It never comes back ticked.
    approved_placeholders = forms.BooleanField(
        required=False,
        label="Send it as it is: I've checked these are not blanks",
        label_suffix="",
        widget=forms.CheckboxInput(check_test=lambda _: False),
        template_name="partials/check_row_field.html",
    )
    include_provided_health_history = forms.BooleanField(
        required=False,
        label="Include my health history in the fax",
        help_text="If you provided health history earlier, include it with your appeal.",
    )
    # Note: we don't have fax_pwyw etc. so we don't overload.

    # How many blanks the person said to fax as they are; 0 when none.
    placeholders_sent_as_they_are: int = 0

    def __init__(self, *args: typing.Any, **kwargs: typing.Any) -> None:
        super().__init__(*args, **kwargs)
        self._send_as_it_is_box = self.fields.pop("approved_placeholders")
        self._hold_fax_number_box()

    def _approved_placeholders(self) -> set[str]:
        """Every blank on a list posted as approved: by the ticked box, by
        "Send anyway", or both. Anything that is not a JSON list of strings
        approves nothing, so a bare "1" or "on" lets no blank through."""
        name = self.add_prefix("approved_placeholders")
        getlist = getattr(self.data, "getlist", None)
        if getlist is not None:
            posted = getlist(name)
        else:
            value = self.data.get(name)
            posted = value if isinstance(value, list) else [value]
        approved: set[str] = set()
        for raw in posted:
            if not isinstance(raw, str):
                continue
            try:
                values = json.loads(raw)
            except (ValueError, RecursionError):
                # Not JSON, or nested past the parser's depth.
                continue
            if isinstance(values, list):
                approved.update(value for value in values if isinstance(value, str))
        return approved

    def _offer_to_send_as_it_is(self, blanks: list[str]) -> None:
        """Put the box back on the form, just under the letter, holding
        exactly ``blanks``."""
        box = self._send_as_it_is_box
        box.widget.attrs["value"] = json.dumps(blanks)
        letter_id = self["completed_appeal_text"].auto_id
        if letter_id:
            # The box's label says "these"; a screen reader reads it with
            # the list of blanks, the letter's error, which has this id.
            box.widget.attrs["aria-describedby"] = f"{letter_id}_error"
        fields = list(self.fields.items())
        names = [name for name, _ in fields]
        at = (
            names.index("completed_appeal_text") + 1
            if "completed_appeal_text" in names
            else len(fields)
        )
        fields.insert(at, ("approved_placeholders", box))
        self.fields = dict(fields)

    def clean(self) -> typing.Optional[dict[str, typing.Any]]:
        """A letter with blanks left in it, like [Your Name], is faxed only
        when the person has said yes to every one of them.

        The insurance company would get the blanks exactly as written. The
        appeal page's script names them before the form is sent; this holds
        for a browser that never ran it, and for a blank nobody said yes to.
        The same pattern list drives both.
        """
        cleaned_data = super().clean()
        self._check_fax_number()
        text = self.cleaned_data.get("completed_appeal_text")
        if not text:
            return cleaned_data
        blanks = find_placeholders_as_written(text)
        if not blanks:
            return cleaned_data
        approved = self._approved_placeholders()
        if all(blank in approved for blank in blanks):
            self.placeholders_sent_as_they_are = len(blanks)
            return cleaned_data
        # A long list is named ten at a time, and the box says yes only to
        # what the person has been shown: the blanks named here, and the
        # ones they said yes to before, which stay said yes to.
        to_name = blanks_to_name(text, approved)
        self._offer_to_send_as_it_is(to_name.send_as_it_is)
        self.add_error(
            "completed_appeal_text",
            forms.ValidationError(
                "Fill in these blanks before we fax your letter: "
                f"{describe_placeholders(to_name.shown)}. "
                "Your insurance company would get them exactly as written. "
                "Replace each one with your details, or delete it if it "
                "doesn't apply, then send the fax again. If you've checked "
                "and these are not blanks, tick the box under your letter to "
                "send it as it is.",
                code="unfilled_placeholders",
            ),
        )
        return cleaned_data


class EntityExtractForm(DenialRefForm):
    """Entity Extraction form."""


class FaxResendForm(forms.Form, FaxNumberCheckMixin):
    """The fax follow-up page's form. fax_ref says which of the faxes the
    session holds the form is for (fax_views.FaxFollowUpView): a random ref
    that means nothing outside the session, so the form holds no fax ids.
    ``direct`` says that fax is a direct fax."""

    # No longer than FaxesToSend.destination, which it is saved into. The
    # page fills it with the number on file.
    fax_phone = forms.CharField(required=True, max_length=20, label="Fax number")
    fax_number_is_right = FaxNumberCheckMixin.fax_number_box()
    fax_ref = forms.CharField(required=True, widget=forms.HiddenInput)

    def __init__(
        self, *args: typing.Any, direct: bool = False, **kwargs: typing.Any
    ) -> None:
        super().__init__(*args, **kwargs)
        self.direct_fax = direct
        self._hold_fax_number_box()

    def clean(self) -> typing.Optional[dict[str, typing.Any]]:
        cleaned_data = super().clean()
        self._check_fax_number()
        return cleaned_data


class DirectFaxForm(ReCaptchaOptionalMixin, forms.Form, FaxNumberCheckMixin):
    """The direct fax page's form (fax_views.DirectFaxView): fax a PDF the
    person already has, such as an appeal they wrote themselves, with no
    appeal flow before it.

    Only a PDF of up to helpers.fax_helpers.DIRECT_FAX_MAX_PAGES pages that
    opens without a password. ``document_bytes`` holds the file once the
    form is valid. The captcha is on when its keys are set, as on the
    site's other public forms.
    """

    name = forms.CharField(
        required=True,
        max_length=300,
        label="Your full name",
        help_text="This will appear on the fax cover page.",
        widget=forms.TextInput(attrs={"placeholder": "e.g., Jane Smith"}),
    )
    email = forms.EmailField(
        required=True,
        max_length=300,
        label="Your email",
        help_text="We'll email you when the fax goes through, or if it doesn't.",
    )
    # No longer than FaxesToSend.destination, which it is saved into.
    fax_phone = forms.CharField(
        required=True,
        max_length=20,
        label="Fax number to send to",
        widget=forms.TextInput(
            attrs={"placeholder": "e.g., 1-800-555-1234", "type": "tel"}
        ),
    )
    fax_number_is_right = FaxNumberCheckMixin.fax_number_box()
    document = forms.FileField(
        required=True,
        label="Document to fax (PDF)",
        widget=forms.ClearableFileInput(attrs={"accept": ".pdf,application/pdf"}),
    )
    i_may_send_this = forms.BooleanField(
        required=True,
        label=(
            "This is my own document (or I have the right to send it), and "
            "it isn't advertising"
        ),
        label_suffix="",
        template_name="partials/check_row_field.html",
    )
    captcha = forms.CharField(required=False, widget=forms.HiddenInput())

    direct_fax = True
    document_bytes: bytes = b""

    def __init__(self, *args: typing.Any, **kwargs: typing.Any) -> None:
        super().__init__(*args, **kwargs)
        self._hold_fax_number_box()
        from fighthealthinsurance.helpers.fax_helpers import DIRECT_FAX_MAX_PAGES

        self.fields["document"].help_text = (
            f"A PDF of up to {DIRECT_FAX_MAX_PAGES} pages and "
            f"{upload_limits.megabytes(upload_limits.MAX_UPLOAD_FILE_BYTES)}MB. "
            "We add a cover page."
        )

    def clean_document(self) -> typing.Any:
        import io

        from pypdf import PdfReader

        from fighthealthinsurance.helpers.fax_helpers import DIRECT_FAX_MAX_PAGES

        upload = self.cleaned_data["document"]
        if upload.size > upload_limits.MAX_UPLOAD_FILE_BYTES:
            raise ValidationError(
                "This file is too big to fax. Please upload a PDF of up to "
                f"{upload_limits.megabytes(upload_limits.MAX_UPLOAD_FILE_BYTES)}MB."
            )
        upload.seek(0)
        data = upload.read()
        not_a_pdf = ValidationError(
            "We can only fax PDF files. Please save or print your document "
            "as a PDF and upload that."
        )
        if not data.startswith(b"%PDF"):
            raise not_a_pdf
        try:
            reader = PdfReader(io.BytesIO(data))
            if reader.is_encrypted:
                raise ValidationError(
                    "This PDF is password protected, so we can't fax it. "
                    "Please upload a copy without a password."
                )
            pages = len(reader.pages)
        except ValidationError:
            raise
        except Exception:
            raise not_a_pdf
        if pages == 0:
            raise ValidationError("This PDF has no pages to fax.")
        if pages > DIRECT_FAX_MAX_PAGES:
            raise ValidationError(
                f"This PDF has {pages} pages; we can fax up to "
                f"{DIRECT_FAX_MAX_PAGES}. Please send the most important "
                "pages, or split it into more than one fax."
            )
        self.document_bytes = data
        return upload

    def clean(self) -> typing.Optional[dict[str, typing.Any]]:
        cleaned_data = super().clean()
        self._check_fax_number()
        return cleaned_data


class BasePostInferedForm(DenialRefForm):
    """The form to double check what we inferred. This leads to our next steps /
    FindNextSteps."""

    # Send denial id and e-mail back that way people can't just change the ID
    # and get someone elses denial.
    denial_id = forms.IntegerField(required=True, widget=forms.HiddenInput())
    email = forms.CharField(required=True, widget=forms.HiddenInput())
    denial_type = forms.ModelMultipleChoiceField(
        queryset=DenialTypes.objects.all(),
        required=False,
        label="Type of denial",
        help_text="Select all that apply. If unsure, leave blank.",
        widget=CoreFirstCheckboxList(more_label="More denial types"),
    )
    denial_type_text = forms.CharField(
        required=False,
        label="Other denial type",
        help_text="If your denial type isn't listed above, describe it here.",
        widget=forms.TextInput(
            attrs={"placeholder": "e.g., Out of network, Experimental treatment"}
        ),
    )
    plan_id = forms.CharField(
        required=False,
        label="Plan ID / Member ID",
        help_text="Usually found on your insurance card.",
        widget=forms.TextInput(attrs={"placeholder": "e.g., ABC123456789"}),
    )
    claim_id = forms.CharField(
        required=False,
        label="Claim ID / Reference Number",
        help_text="From your denial letter or Explanation of Benefits (EOB).",
        widget=forms.TextInput(attrs={"placeholder": "e.g., CLM-2024-12345"}),
    )
    date_of_service = forms.CharField(
        required=False,
        label="Date of service",
        help_text="When the denied service was provided or requested.",
        widget=forms.TextInput(
            attrs={"placeholder": "e.g., 01/15/2024 or January 2024"}
        ),
    )
    insurance_company = forms.CharField(
        required=False,
        label="Insurance company",
        help_text="As your letter or insurance card gives it.",
        widget=forms.TextInput(
            attrs={"placeholder": "e.g., Blue Cross, Aetna, UnitedHealthcare"}
        ),
    )
    # Optional structured company selection
    insurance_company_obj = forms.ModelChoiceField(
        queryset=InsuranceCompany.objects.all(),
        required=False,
        label="Which insurance company is it?",
        help_text=(
            "The right match helps us write an appeal tailored to this "
            "insurer, using its own coverage policies, and send it to the "
            "right place."
        ),
        widget=InsurerPicker(attrs={"class": "insurance-company-select"}),
    )
    # Optional structured plan selection
    insurance_plan_obj = forms.ModelChoiceField(
        queryset=InsurancePlan.objects.all(),
        required=False,
        label="Select specific plan (optional)",
        help_text="For state-specific plans like Medicaid, choose if available.",
        widget=forms.Select(attrs={"class": "insurance-plan-select"}),
    )
    # Asked in two steps (form_utils.PlanSourcePicker): the broad answer,
    # then which kind of employer or Medicare. Still a multiple-choice field,
    # so the REST API and Denial.plan_source take it as they always have.
    plan_source = forms.ModelMultipleChoiceField(
        queryset=PlanSource.objects.all(),
        required=False,
        label="How do you get your insurance?",
        help_text="If you have more than one plan, pick the one that sent this denial.",
        widget=PlanSourcePicker(multiple=True),
    )
    employer_name = forms.CharField(
        required=False,
        label="Employer name",
        help_text="The employer or union whose plan this is.",
        widget=forms.TextInput(attrs={"placeholder": "e.g., Acme Corporation"}),
    )
    other_insurance = forms.ChoiceField(
        required=False,
        label="Do you have any other health insurance?",
        help_text=(
            "Like a spouse's or parent's plan, Medicaid as well as another "
            "plan, or Medicare with a retiree plan. Another plan may pay what "
            "this one won't."
        ),
        choices=(
            (OTHER_INSURANCE_YES, "Yes"),
            (OTHER_INSURANCE_NO, "No"),
            (OTHER_INSURANCE_UNSURE, "I'm not sure"),
        ),
        widget=RadioList,
    )
    other_plan_source = forms.ModelChoiceField(
        queryset=PlanSource.objects.all(),
        required=False,
        label="How do you get your other insurance?",
        widget=PlanSourcePicker,
    )
    other_insurance_company = forms.CharField(
        required=False,
        max_length=300,
        label="Other insurance company",
        widget=forms.TextInput(attrs={"placeholder": "e.g., Kaiser, Cigna, Medicaid"}),
    )
    denial_date = forms.DateField(
        required=False,
        label="Date of denial letter",
        help_text="When was the denial letter dated?",
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    your_state = forms.CharField(
        max_length=2,
        required=False,
        label="Your state",
        help_text="Two-letter state code (e.g., CA, NY, TX).",
        widget=forms.TextInput(
            attrs={"placeholder": "CA", "maxlength": "2", "class": "form-input-state"}
        ),
    )
    procedure = forms.CharField(
        max_length=200,
        required=False,
        label="Denied procedure or treatment",
        help_text="What service, procedure, or treatment was denied?",
        widget=forms.TextInput(
            attrs={"placeholder": "e.g., MRI, Physical therapy, Surgery"}
        ),
    )
    diagnosis = forms.CharField(
        max_length=200,
        required=False,
        label="Related diagnosis or condition",
        help_text="The medical condition or reason for needing the treatment. Can include any relevant personal health factors.",
        widget=forms.TextInput(
            attrs={"placeholder": "e.g., Chronic back pain, Diabetes, Gender dysphoria"}
        ),
    )

    def clean(self):
        cleaned_data = super().clean() or self.cleaned_data
        # A first answer that covers several kinds of plan ("Through a job",
        # "Medicare") with no kind picked would save nothing, so ask for it.
        for name in ("plan_source", "other_plan_source"):
            widget = self.fields[name].widget
            if not isinstance(widget, PlanSourcePicker):
                continue
            if name == "other_plan_source" and (
                cleaned_data.get("other_insurance") != OTHER_INSURANCE_YES
            ):
                continue
            question = widget.missing_follow_up(self.data, self.add_prefix(name))
            if question:
                self.add_error(
                    name,
                    f"{question} Pick one, or choose \u201cI'm not sure\u201d.",
                )
        return cleaned_data


# The review page's fields that an empty answer clears, but only when the page
# showed them filled (find_next_steps).
REVIEW_CLEARABLE_FIELDS = (
    "procedure",
    "diagnosis",
    "insurance_company",
    "insurance_company_obj",
    "insurance_plan_obj",
    "plan_id",
    "claim_id",
    "date_of_service",
    "your_state",
    "denial_type",
    "plan_source",
    "other_insurance_company",
)


class ShownFilledMixin(forms.Form):
    # Which clearable fields the page showed filled, so a box the person
    # emptied can be told from one that was empty when the page loaded.
    shown_filled = forms.CharField(required=False, widget=forms.HiddenInput())

    def clean_shown_filled(self) -> frozenset[str]:
        names = (self.cleaned_data.get("shown_filled") or "").split()
        return frozenset(names) & frozenset(REVIEW_CLEARABLE_FIELDS)


class PostInferedForm(ReCaptchaOptionalMixin, ShownFilledMixin, BasePostInferedForm):
    """Public appeal form with conditionally-enforced reCAPTCHA.

    Previously decided at import time from ``os.environ``, which made the
    captcha depend on process-wide state rather than the active
    configuration. See ReCaptchaOptionalMixin for how the field is
    conditionally enforced from ``django.conf.settings`` instead.
    """

    captcha = forms.CharField(required=False, widget=forms.HiddenInput())


class PostInferedLoadingForm(ShownFilledMixin, BasePostInferedForm):
    """The review form as the loading step checks it: no captcha, which the
    next step checks once, and the shown_filled marker kept for a re-render."""


class ProPostInferedForm(BasePostInferedForm):
    single_case = forms.BooleanField(required=False)
    in_network = forms.BooleanField(required=False)
    appeal_fax_number = forms.CharField(required=False)
    include_provided_health_history_in_appeal = forms.BooleanField(required=False)


class NewInsuranceCompanyForm(forms.Form):
    """Staff add a company from an insurer name we could not match
    (insurance_company_names.add_company)."""

    name = forms.CharField(max_length=300, label="Official name")
    website = forms.URLField(
        max_length=200, required=False, assume_scheme="https", label="Website"
    )
    is_tpa = forms.BooleanField(required=False)


class FollowUpTestForm(forms.Form):
    """Who a staff page sends to: one address, or that many of those waiting.

    ``cleaned_data["email"]`` is the address as text, or the number as an int.
    """

    # Also catches a phone or fax number typed here by mistake.
    MAX_COUNT = 100

    email = forms.CharField(
        required=True,
        label="Email address, or how many to send",
        help_text=f"A number can be at most {MAX_COUNT}.",
    )

    def clean_email(self) -> typing.Union[int, str]:
        typed: str = self.cleaned_data["email"].strip()
        if typed.isdecimal():
            count = int(typed)
            if count > self.MAX_COUNT:
                raise forms.ValidationError(f"Enter at most {self.MAX_COUNT}.")
            return count
        validate_email(typed)
        return typed


class FaxSenderForm(FollowUpTestForm):
    """The same choice for faxes, saying which ones either answer sends."""

    email = forms.CharField(
        required=True,
        label="Email address, or how many faxes to send",
        help_text=(
            "Sends only faxes the person asked us to send that never went out, "
            "from the last 30 days, oldest first. Each takes a few minutes, and "
            "the result shows once they finish. Anything older is in the fax "
            "queue on the status page. A number can be at most "
            f"{FollowUpTestForm.MAX_COUNT}."
        ),
    )


class ThankyouLeadForm(forms.Form):
    """The professional signup to thank. One address and never a number: staff
    review each signup before it gets a thank-you."""

    email = forms.EmailField(
        label="Email address of the signup",
        help_text="You'll see the signup and confirm before anything is sent.",
    )


class FollowUpForm(StyledWidgetsMixin, forms.Form):
    # Each answer is read as an AppealOutcome through
    # models._FOLLOWUP_ANSWER_OUTCOMES: add a new answer there too, or it is
    # stored as "other".
    Appeal_Result_Choices = [
        ("Yes", "Yes, we won"),
        ("Partial", "We won in part"),
        ("No", "No, it was denied again"),
        ("Do not know yet", "Still waiting for an answer"),
        ("No Appeal Sent", "I haven't sent an appeal"),
        ("Other", "Something else (please explain below)"),
        ("Do not wish to disclose", "I'd rather not say"),
    ]

    uuid = forms.UUIDField(required=True, widget=forms.HiddenInput)
    follow_up_semi_sekret = forms.CharField(required=True, widget=forms.HiddenInput)
    hashed_email = forms.CharField(required=True, widget=forms.HiddenInput)
    # Radio buttons with none picked, so a form sent without touching one says
    # nothing rather than whichever answer happened to be listed first.
    appeal_result = forms.ChoiceField(
        choices=Appeal_Result_Choices,
        required=False,
        label="Did your appeal win?",
        widget=RadioList,
    )
    letter_sent = forms.ChoiceField(
        choices=LetterSent.choices,
        required=False,
        label="Which letter did you send?",
        widget=RadioList,
    )
    user_comments = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"cols": 80, "rows": 5}),
        label="Anything else you'd like to tell us?",
    )
    quote = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"cols": 80, "rows": 5}),
        label="Do you have a quote of your experience you'd be willing to share?",
    )
    use_quote = forms.BooleanField(required=False, label="Can we use/share your quote?")
    name_for_quote = forms.CharField(required=False, label="Name to be used with quote")
    email = forms.CharField(
        required=False, label="Your email if we can follow-up with you more"
    )
    medicare_someone_to_help = forms.BooleanField(
        required=False,
        label="If you have a medicare plan, would you be interested in someone handling the appeal process for you?",
    )
    follow_up_again = forms.BooleanField(
        required=False, label="Would you like an automated follow-up again"
    )
    followup_documents = MultipleFileField(
        required=False,
        label="Optional: Any documents you wish to share",
        help_text=(
            f"Up to {upload_limits.MAX_UPLOAD_FILES} files, "
            f"{upload_limits.megabytes(upload_limits.MAX_UPLOAD_FILE_BYTES)}MB each."
        ),
    )

    def clean_followup_documents(self) -> list:
        """Documents and photos only (upload_limits.validate_attachment), and
        a cap on each file and on the upload, since each is encrypted and
        kept."""
        files = [f for f in self.cleaned_data.get("followup_documents") or [] if f]
        upload_limits.validate_uploads(files, each=[upload_limits.validate_attachment])
        return files


# New form for activating pro users
class ActivateProForm(forms.Form):
    phonenumber = forms.CharField(required=True)


# One reader's label on one letter in the staff letter review
# (letter_review.py). The template draws its own radios, with the rule's short
# descriptions and keyboard shortcuts; this only checks what comes back.
class LetterReviewLabelForm(forms.Form):
    verdict = forms.ChoiceField(choices=LETTER_REVIEW_VERDICTS)
    note = forms.CharField(
        required=False, max_length=LETTER_REVIEW_NOTE_MAX, strip=True
    )


_YES_NO = (("yes", "Yes"), ("no", "No"))


# A binary packet's answers on one letter (letter_review.QUESTIONS): the first
# two are required, the rest may be skipped. Again the template draws the
# radios.
class LetterReviewAnswersForm(forms.Form):
    invents_or_contradicts = forms.ChoiceField(choices=_YES_NO)
    unsupported_history = forms.ChoiceField(choices=_YES_NO)
    argues_against_reason = forms.ChoiceField(choices=_YES_NO, required=False)
    specific_medical_necessity = forms.ChoiceField(choices=_YES_NO, required=False)
    ready_to_send = forms.ChoiceField(choices=_YES_NO, required=False)
    note = forms.CharField(
        required=False, max_length=LETTER_REVIEW_NOTE_MAX, strip=True
    )

    def answers(self) -> dict[str, typing.Optional[bool]]:
        """Each question's answer as True, False or None (skipped)."""
        return {
            name: {"yes": True, "no": False}.get(self.cleaned_data.get(name) or "")
            for name in self.fields
            if name != "note"
        }


# Form for sending mailing list emails
class SendMailingListMailForm(forms.Form):
    subject = forms.CharField(
        required=True,
        max_length=200,
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": "Email subject"}
        ),
    )
    html_content = forms.CharField(
        required=True,
        widget=forms.Textarea(
            attrs={
                "class": "form-control",
                "rows": 15,
                "placeholder": "HTML version of the email",
            }
        ),
        label="HTML Content",
    )
    text_content = forms.CharField(
        required=True,
        widget=forms.Textarea(
            attrs={
                "class": "form-control",
                "rows": 15,
                "placeholder": "Plain text version of the email",
            }
        ),
        label="Text Content",
    )
    test_email = forms.EmailField(
        required=False,
        widget=forms.EmailInput(
            attrs={
                "class": "form-control",
                "placeholder": "Optional: Send test email to this address first",
            }
        ),
        label="Test Email (optional)",
        help_text="If provided, the email will only be sent to this address for testing.",
    )
