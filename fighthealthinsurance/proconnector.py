"""Pro-connector (Cofactor AI sourcing agreement) workflow helpers.

Fight Health Insurance initially launched a professional product (Fight
Paperwork) but has since refocused on its consumer mission. Under a sourcing
agreement, FHI introduces interested professionals who may benefit from Cofactor
AI's AI-powered support for appeals, prior authorization, and related backend
workflows.

This module builds the introduction email -- optionally personalized by an
(external) LLM and always falling back to a safe approved base template -- and
sends it with the professional contact address CC'd (the copy asks the recipient
to reach out to that address to schedule a demo or learn more). A Cofactor AI CC
can be enabled per-deployment via COFACTOR_CC_EMAIL but is off by default. Staff
review and edit every draft before it is sent; nothing here sends
automatically.

There are two versions of the email. The processing queue sends the one above
to the signup backlog: a re-engagement note that leaves Cofactor AI off the
thread unless the professional replies to us. The one-press intro for a *new*
signup (``new_signup=True``, launched from the signup notification email)
instead says "Let me introduce you to" a named Cofactor AI contact
(COFACTOR_INTRO_CONTACT) and CCs that contact. With that setting blank the
new-signup version is off and refuses to send.

Wording constraints (enforced by ``_is_safe_intro_draft``):
  * Never describe Cofactor AI as a "partner" or say FHI "partnered" with them.
    We are NOT announcing a partnership; this is a sourcing agreement to
    introduce interested professionals.
  * Always include the plain-language compensation disclosure.
"""

import re
import urllib.parse
from email.utils import parseaddr
from typing import Any, Iterable, Optional

from asgiref.sync import async_to_sync
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db.models import Case, IntegerField, Q, QuerySet, Value, When
from django.db.models.functions import Lower
from django.utils import timezone

from loguru import logger

from fighthealthinsurance.email_utils import (
    INTERNAL_TEST_EMAILS,
    SPAM_EMAIL_TLDS,
    is_blocked_email,
    is_sendable_email,
)
from fighthealthinsurance.ml import llm_usage
from fighthealthinsurance.ml.ml_inference import infer_with_fallback
from fighthealthinsurance.ml.ml_router import ml_router
from fighthealthinsurance.models import InterestedProfessional, ScheduledEmail
from fighthealthinsurance.scheduled_emails import enqueue_scheduled_email
from fighthealthinsurance.utils import send_fallback_email

# Fallback CC address when no professional/support email setting is configured.
DEFAULT_PROFESSIONAL_CC_EMAIL = "professional@fighthealthinsurance.com"

# COFACTOR_CC_EMAIL value that explicitly disables the Cofactor AI CC. The CC
# is already off when the setting is unset/empty (the default); the sentinel is
# kept so a deployment can spell out "off" rather than relying on a blank
# looking intentional (see get_cofactor_cc_email).
CC_DISABLED_SENTINEL = "none"

# How the new-signup email refers to its Cofactor contact when the configured
# COFACTOR_INTRO_CONTACT is a bare address with no display name.
UNNAMED_COFACTOR_CONTACT = "the Cofactor AI team"

# Obvious test / spam signups we never introduce. These are filtered out of the
# processing queue and the CSV export entirely (never shown, never counted)
# rather than skipped, so they don't clutter the staff workflow. Includes FHI's
# own internal test accounts (mirroring charts' signup-analytics exclusion) so
# outreach and the export never target ourselves. The lists themselves live in
# email_utils so the subscriber cleanup flow flags the same addresses/TLDs.
FILTERED_EMAILS: frozenset[str] = INTERNAL_TEST_EMAILS

# Known personal / free-email provider domains. Professionals using a business
# or organizational domain tend to be the strongest fit for Cofactor AI, so the
# processing queue prioritizes them; these personal domains are still processed,
# just later in the order (see get_next_interested_professional). This is purely
# a sort signal -- nobody is excluded.
PERSONAL_EMAIL_DOMAINS: frozenset[str] = frozenset(
    {
        "gmail.com",
        "googlemail.com",
        "outlook.com",
        "hotmail.com",
        "hotmail.co.uk",
        "live.com",
        "msn.com",
        "yahoo.com",
        "yahoo.co.uk",
        "ymail.com",
        "rocketmail.com",
        "aol.com",
        "icloud.com",
        "me.com",
        "mac.com",
        "proton.me",
        "protonmail.com",
        "pm.me",
        "gmx.com",
        "gmx.net",
        "mail.com",
        "zoho.com",
        "yandex.com",
        "fastmail.com",
        "comcast.net",
        "verizon.net",
        "att.net",
        "sbcglobal.net",
        "bellsouth.net",
        "cox.net",
    }
)

PROCONNECTOR_INTRO_SUBJECT = (
    "An introduction to Cofactor AI from Fight Health Insurance"
)

# Leading word of the printable letter's document title. Browsers seed the
# "Save as PDF" file name from the title, so the title is what staff end up
# with on disk (see build_letter_document_title).
LETTER_TITLE_PREFIX = "Letter"

# Per-part cap on the letter title, so a very long practice name still yields a
# manageable file name.
LETTER_TITLE_PART_MAX_LEN = 60

# Characters that are illegal or awkward in a file name on common platforms;
# browsers substitute their own placeholder for these, so we replace them with
# a space first.
_UNSAFE_TITLE_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')

# The approved base email. Staff can edit it before sending, the AI draft is
# personalized from it, and it is the always-safe fallback when AI drafting is
# unavailable or produces unsafe output. ``{greeting_name}`` is filled with the
# professional's name or a neutral greeting when the name is missing.
BASE_INTRO_EMAIL = """Dear {greeting_name},

Thank you so much for your interest in the professional version of Fight Health Insurance.

We're excited to introduce you to Cofactor AI. After our initial work launching Fight Paperwork, we've refocused Fight Health Insurance on our consumer mission, and we now have a sourcing agreement with Cofactor AI to introduce interested professionals who may benefit from their AI-powered support for appeals, prior authorization, and related backend workflows.

As part of this sourcing agreement, Fight Health Insurance may receive compensation if you choose to work with Cofactor AI; that support helps us continue our consumer-focused mission.

We've spent a lot of time talking with the Cofactor AI team, and they've built some truly impressive AI agents for appeals and administrative tasks. We think they may be a strong fit for the kinds of professional workflows many of you reached out to us about.

To schedule a demo or learn more, reach out to {contact_email} and we'll get the process started.

Thank you again for your interest and for trusting us with this work.

Sincerely,

Holden Karau, Melanie Warrick, and the Fight Health Insurance team"""


# The new-signup version of the email: a direct introduction to a named Cofactor
# AI contact who is CC'd and picks up the thread. Same sourcing-agreement
# framing and compensation disclosure as the base email. ``{cofactor_contact}``
# is the contact's name ("the Cofactor AI team" when the configured contact has
# no display name), ``{copied_introduction}`` the phrase introducing them as
# copied (see _copied_introduction), and ``{contact_email}`` the FHI
# professional address.
NEW_SIGNUP_INTRO_EMAIL = """Dear {greeting_name},

Thank you so much for your interest in the professional version of Fight Health Insurance. Let me introduce you to {copied_introduction}.

After our initial work launching Fight Paperwork, we've refocused Fight Health Insurance on our consumer mission, and we now have a sourcing agreement with Cofactor AI to introduce interested professionals who may benefit from their AI-powered support for appeals, prior authorization, and related backend workflows.

As part of this sourcing agreement, Fight Health Insurance may receive compensation if you choose to work with Cofactor AI; that support helps us continue our consumer-focused mission.

We've spent a lot of time talking with the Cofactor AI team, and they've built some truly impressive AI agents for appeals and administrative tasks. We think they may be a strong fit for the kinds of professional workflows many of you reached out to us about.

To schedule a demo or learn more, just reply all and {cofactor_contact} can take it from there. You can also reach us any time at {contact_email}.

Thank you again for your interest and for trusting us with this work.

Sincerely,

Holden Karau, Melanie Warrick, and the Fight Health Insurance team"""


# The print-only physical letter. Same warm framing, compensation disclosure,
# and call to action as the email, just formatted to be mailed.
# ``{greeting_name}`` is the recipient's name (or a neutral greeting) and
# ``{contact_email}`` is the professional contact address they should reach
# out to.
#
# The body and the closing live in separate constants so the printable
# letter view can render each body paragraph as its own element and keep
# the closing -- the valediction plus the signature line -- together as one
# unbreakable block: on a letter that runs onto a second page a page break
# must never land between "Sincerely," and the names under it.
# :func:`build_intro_letter_blocks` is what assembles them for the view.
BASE_INTRO_LETTER_BODY = """Dear {greeting_name},

Thank you so much for your interest in the professional version of Fight Health Insurance.

We'd like to introduce you to Cofactor AI. After our initial work launching Fight Paperwork, we've refocused Fight Health Insurance on our consumer mission, and we now have a sourcing agreement with Cofactor AI to introduce interested professionals who may benefit from their AI-powered support for appeals, prior authorization, and related backend workflows.

As part of this sourcing agreement, Fight Health Insurance may receive compensation if you choose to work with Cofactor AI; that support helps us continue our consumer-focused mission.

We've spent a lot of time talking with the Cofactor AI team, and they've built some truly impressive AI agents for appeals and administrative tasks. We think they may be a strong fit for the kinds of professional workflows many of you reached out to us about.

To schedule a demo or learn more, reach out to {contact_email} and we'll get the process started.

Thank you again for your interest and for trusting us with this work."""

BASE_INTRO_LETTER_CLOSING = "Sincerely,"

BASE_INTRO_LETTER_SIGNATURE = (
    "Holden Karau, Melanie Warrick, and the Fight Health Insurance team"
)


# Hard rules shared by both intro versions' system prompts.
_INTRO_SHARED_RULES = (
    "- Do NOT call Cofactor AI a 'partner' and do NOT say FHI 'partnered' with "
    "them. Use 'sourcing agreement' or 'agreement to introduce interested "
    "professionals' instead. We are NOT announcing a partnership.\n"
    "- Include a brief, plain-language disclosure that FHI may receive "
    "compensation if the recipient chooses to work with Cofactor AI, and that "
    "this support helps FHI continue its consumer-focused mission. Do NOT "
    "include exact financial terms.\n"
    "- Do NOT imply FHI is transferring customer obligations, providing "
    "professional services through Cofactor AI, or jointly delivering services "
    "with Cofactor AI.\n"
    "- Do NOT invent facts about the recipient. Personalize only from the "
    "provided known information; if a detail is missing, simply leave it out.\n"
    "- Keep the warm tone, overall structure, and the sign-off. Output only the "
    "email body (no subject line and no commentary)."
)


def _intro_system_prompt(call_to_action_rule: str) -> str:
    """System prompt for AI-personalizing an intro email.

    The two email versions differ only in who is on the thread, so they share
    every rule but the call-to-action one.
    """
    return (
        "You are an assistant for Fight Health Insurance (FHI) drafting a warm, "
        "professional, concise introduction email to a healthcare professional "
        "who expressed interest in FHI's professional product. FHI has "
        "refocused on its consumer mission and has a SOURCING AGREEMENT to "
        "introduce interested professionals to Cofactor AI.\n\n"
        "Hard rules:\n"
        f"- {call_to_action_rule}\n" + _INTRO_SHARED_RULES
    )


INTRO_SYSTEM_PROMPT = _intro_system_prompt(
    "Keep the call to action from the base email unchanged: to schedule a "
    "demo or learn more, the recipient should reach out to the contact email "
    "address given there. Do NOT say Cofactor AI is CC'd or copied on the "
    "email, and do NOT change or drop the contact address."
)

NEW_SIGNUP_INTRO_SYSTEM_PROMPT = _intro_system_prompt(
    "Keep the 'Let me introduce you to ...' introduction and the call to "
    "action from the base email unchanged, including the Cofactor AI contact "
    "it names as copied on the email and the contact email address it gives. "
    "Do NOT say anyone else is CC'd or copied, and do NOT change or drop the "
    "Cofactor AI contact or the contact address."
)


def get_professional_cc_email() -> str:
    """CC address for intro emails: the configured ``PROFESSIONAL_CC_EMAIL``
    setting if set, otherwise the ``professional@`` default."""
    value = getattr(settings, "PROFESSIONAL_CC_EMAIL", None)
    return str(value) if value else DEFAULT_PROFESSIONAL_CC_EMAIL


def _setting_str(name: str) -> str:
    """A string setting with surrounding whitespace removed; ``""`` when the
    setting is absent or ``None``."""
    value = getattr(settings, name, None)
    return str(value).strip() if value is not None else ""


def get_cofactor_cc_email() -> Optional[str]:
    """Cofactor AI's CC address for intro emails, or ``None`` when turned off.

    OFF by default: the intro copy asks the recipient to reach out to the
    professional contact address, so nothing in the email depends on Cofactor
    AI being CC'd. A deployment that wants the CC sets ``COFACTOR_CC_EMAIL``
    to an address; unset/empty and the explicit ``"none"`` sentinel (any case)
    both mean no CC.
    """
    cleaned = _setting_str("COFACTOR_CC_EMAIL")
    if not cleaned or cleaned.lower() == CC_DISABLED_SENTINEL:
        return None
    return cleaned


def cofactor_cc_problem() -> Optional[str]:
    """Reason the configured Cofactor CC address is unusable, or ``None``.

    A typo'd (no ``@``) or blocked-domain ``COFACTOR_CC_EMAIL`` is *silently*
    dropped from the CC list by ``send_fallback_email``, which then reports a
    successful send -- so a deployment that explicitly enabled the CC would
    believe Cofactor AI received the intro when they never did. Real sends fail
    closed on this instead (see :func:`_intro_cc_recipients`). The CC being off
    (the default, or the ``"none"`` sentinel) is a choice, not a problem, so
    that returns ``None``.
    """
    address = get_cofactor_cc_email()
    if address is None or is_sendable_email(address):
        return None
    return (
        f"COFACTOR_CC_EMAIL is set to '{address}', which is not a sendable "
        f"address, so Cofactor AI would be silently dropped from the CC. Fix the "
        f"setting, or unset it (or set it to '{CC_DISABLED_SENTINEL}') to send "
        f"intros without CC'ing Cofactor AI."
    )


def get_cofactor_intro_contact() -> Optional[str]:
    """The Cofactor AI contact that new-signup intros introduce and CC, or
    ``None`` when new-signup intros are off.

    The ``COFACTOR_INTRO_CONTACT`` setting in ``"Name <address>"`` form (a bare
    address works too; the email then introduces "the Cofactor AI team").
    Unset/empty and the ``"none"`` sentinel mean off, as for
    ``COFACTOR_CC_EMAIL``. The contact comes only from the environment.
    """
    cleaned = _setting_str("COFACTOR_INTRO_CONTACT")
    if not cleaned or cleaned.lower() == CC_DISABLED_SENTINEL:
        return None
    return cleaned


# Staff-facing reason the new-signup intro can't send while it's off.
NEW_SIGNUP_INTRO_OFF = (
    "New-signup introductions are turned off because no Cofactor AI contact "
    "is set (COFACTOR_INTRO_CONTACT), so this page can't send. Use the full "
    "Pro Connector workflow instead, or set the contact to turn this on."
)


def cofactor_intro_contact_problem() -> Optional[str]:
    """Reason the configured new-signup Cofactor contact is unusable, or ``None``.

    Same hazard as :func:`cofactor_cc_problem`: ``send_fallback_email`` would
    silently drop a malformed or blocked CC and report success, sending an
    email that tells the professional the contact is copied when they aren't.
    New-signup sends fail closed on this instead (see
    :func:`_intro_cc_recipients`).

    The parsed address must be a real address, not just contain an ``@``:
    ``parseaddr`` hands back the whole string for values like ``"Name
    addr@host"`` (missing angle brackets) or a quoted ``"Name <addr>"``, which
    the blocked-domain check alone would wave through and the mail backend
    would then mangle or reject at send time.
    """
    contact = get_cofactor_intro_contact()
    if contact is None:
        return NEW_SIGNUP_INTRO_OFF
    address = parseaddr(contact)[1]
    try:
        validate_email(address)
    except ValidationError:
        address = ""
    if address and is_sendable_email(address):
        return None
    return (
        f"COFACTOR_INTRO_CONTACT is set to '{contact}', which is not a sendable "
        "address (expected 'Name <address>'), so the Cofactor AI contact this "
        "introduction names would be silently dropped from the CC. Fix the "
        "setting before sending."
    )


def intro_cc_problem(*, new_signup: bool = False) -> Optional[str]:
    """First CC misconfiguration blocking this version of the intro, or ``None``.

    The backlog version only depends on the optional ``COFACTOR_CC_EMAIL``; the
    new-signup version also needs its named Cofactor contact to be sendable.
    """
    problem = cofactor_cc_problem()
    if problem is None and new_signup:
        problem = cofactor_intro_contact_problem()
    return problem


def _greeting_name(pro: InterestedProfessional) -> str:
    """Name for the salutation, or a neutral greeting when unknown."""
    name = (pro.name or "").strip()
    return name if name else "there"


def _intro_format_kwargs(pro: InterestedProfessional) -> dict[str, str]:
    """Placeholders shared by every rendering of the intro email and letter.

    Kept in one place so a new placeholder is added to the templates and to
    their renderers together; otherwise whichever renderer was missed raises
    ``KeyError`` the first time it runs.
    """
    return {
        "greeting_name": _greeting_name(pro),
        "contact_email": get_professional_cc_email(),
    }


def build_base_intro_email(pro: InterestedProfessional) -> str:
    """Render the approved base email for ``pro`` (the always-safe fallback)."""
    return BASE_INTRO_EMAIL.format(**_intro_format_kwargs(pro))


def _cofactor_intro_contact_name() -> Optional[str]:
    """Display name of the new-signup Cofactor contact, or ``None`` for a bare
    address (the email then refers to :data:`UNNAMED_COFACTOR_CONTACT`)."""
    contact = get_cofactor_intro_contact()
    if contact is None:
        return None
    return parseaddr(contact)[0].strip() or None


def _copied_introduction() -> str:
    """The exact introduction-and-copy phrase of the new-signup email, e.g.
    ``"Rebecca Lee Crumpler at Cofactor AI (copied on this email)"``.

    Shared by the template rendering and the AI-draft guard, so the guard can
    require the phrase itself rather than its words scattered through the text.
    """
    name = _cofactor_intro_contact_name()
    who = f"{name} at Cofactor AI" if name else UNNAMED_COFACTOR_CONTACT
    return f"{who} (copied on this email)"


def build_new_signup_intro_email(pro: InterestedProfessional) -> str:
    """Render the approved new-signup email for ``pro``, introducing the
    configured Cofactor AI contact by name (the always-safe fallback for the
    one-press new-signup intro)."""
    return NEW_SIGNUP_INTRO_EMAIL.format(
        **_intro_format_kwargs(pro),
        cofactor_contact=_cofactor_intro_contact_name() or UNNAMED_COFACTOR_CONTACT,
        copied_introduction=_copied_introduction(),
    )


def build_intro_letter_blocks(pro: InterestedProfessional) -> dict[str, Any]:
    """The physical intro letter for ``pro``, in the blocks the print view lays out.

    Same warm framing and compensation disclosure as the email, but the
    print-specific wording: a mailed letter can't CC Cofactor AI, so it asks the
    recipient to email the professional contact address for the introduction
    instead of naming a CC.

    The split is what lets the printed page paginate like a letter rather than
    like a wall of text. ``paragraphs`` are rendered one element each so the
    browser breaks pages between them, and ``closing``/``signature`` are
    rendered as a single keep-together block so a page break can never strand a
    signature.

    Returning the whole shape from here keeps it in one place: the view passes
    this through and the template reads it, so adding a P.S. or a second
    signatory is an edit to this module rather than to three files.
    """
    body = BASE_INTRO_LETTER_BODY.format(**_intro_format_kwargs(pro))
    paragraphs = [
        stripped for stripped in map(str.strip, body.split("\n\n")) if stripped
    ]
    return {
        "paragraphs": paragraphs,
        "closing": BASE_INTRO_LETTER_CLOSING,
        "signature": BASE_INTRO_LETTER_SIGNATURE,
    }


def _letter_title_part(value: Optional[str]) -> str:
    """Clean one piece of the letter document title for use in a file name.

    Browsers turn the page title into the suggested "Save as PDF" file name, so
    characters that are illegal (or merely awkward) in a file name are replaced
    with a space, runs of whitespace collapse, and the result is capped so a
    long practice name can't produce an unwieldy name.
    """
    text = _UNSAFE_TITLE_CHARS.sub(" ", (value or "").strip())
    text = re.sub(r"\s+", " ", text)
    # Strip after the cap too: truncation can otherwise reintroduce a trailing
    # "." (invalid at the end of a Windows file name) or a dangling "-".
    return text[:LETTER_TITLE_PART_MAX_LEN].strip(" .-")


def build_letter_document_title(pro: InterestedProfessional) -> str:
    """Document title (and so print-to-PDF file name) for ``pro``'s letter.

    Staff print these in batches, so the title names the recipient and their
    organization -- ``Letter - Dr. Jane Smith - Acme Health Clinic`` rather than
    a stack of identically named files. Deliberately un-dated: letters are
    printed ahead of time and mailed later, so a date only goes stale (the
    letter body carries no date either). Falls back to the bare prefix when we
    know neither a name nor an organization.
    """
    parts: list[str] = []
    for value in (pro.name, pro.business_name):
        cleaned = _letter_title_part(value)
        # Skip a business name that just repeats the person's name. Only prior
        # name parts count as duplicates -- an organization actually named
        # "Letter" must not be swallowed by the prefix.
        if cleaned and cleaned.lower() not in {p.lower() for p in parts}:
            parts.append(cleaned)
    return " - ".join([LETTER_TITLE_PREFIX, *parts])


def build_search_links(pro: InterestedProfessional) -> dict[str, Optional[str]]:
    """Research search URLs for a professional.

    ``google``/``linkedin`` search the person's name plus organization (the
    organization is included only when present) to help staff research them.
    ``google_address`` searches for a mailing address to help staff address the
    physical intro letter (see :func:`build_address_search_link`). Each value is
    ``None`` when there is nothing to search on.
    """
    parts = [p.strip() for p in (pro.name, pro.business_name) if p and p.strip()]
    terms = " ".join(parts).strip()
    address_link = build_address_search_link(pro)
    if not terms:
        return {"google": None, "linkedin": None, "google_address": address_link}
    q = urllib.parse.quote(terms)
    return {
        "google": f"https://www.google.com/search?q={q}",
        "linkedin": f"https://www.linkedin.com/search/results/all/?keywords={q}",
        "google_address": address_link,
    }


def build_address_search_link(pro: InterestedProfessional) -> Optional[str]:
    """Google search URL to find or verify the professional's mailing address.

    When an address is already on file it is searched directly (to locate /
    verify it, e.g. on maps); otherwise the name and organization are searched
    together with the word "address" to help staff track one down for the
    physical intro letter. Returns ``None`` when there is nothing to search on.
    """
    address = (pro.address or "").strip()
    if address:
        terms = address
    else:
        parts = [p.strip() for p in (pro.name, pro.business_name) if p and p.strip()]
        if not parts:
            return None
        terms = " ".join(parts + ["address"])
    return f"https://www.google.com/search?q={urllib.parse.quote(terms)}"


def address_max_length() -> Optional[int]:
    """Storable length of the mailing address, straight from the column.

    Read from the model rather than restated as a constant so the form cap,
    the validation message, and the database always agree.
    """
    return InterestedProfessional._meta.get_field("address").max_length


def clean_address(value: Optional[str]) -> str:
    """Normalize a staff-entered mailing address for storage.

    Addresses are typed into a multi-line box, so line endings are normalized
    to ``\\n`` (browsers submit CRLF) and each line is stripped -- keeping the
    line structure a printed letter needs while leaving no stray carriage
    returns to leak into the CSV export. Surrounding whitespace goes entirely,
    because a whitespace-only address is an absent one everywhere else in this
    workflow (see :func:`build_address_search_link` and the letter view).
    """
    text = (value or "").replace("\r\n", "\n").replace("\r", "\n")
    return "\n".join(line.strip() for line in text.split("\n")).strip()


def address_problem(address: str) -> Optional[str]:
    """First problem with a staff-entered mailing address, or ``None``.

    Only length is checked: addresses are free-form (care-of lines, suites,
    international formats), so the sole rule is that the value fits the column
    -- longer input would otherwise be truncated on write by some database
    backends and silently mail a half-address. An empty address is valid; it
    means "none on file" and prints the letter's blank guide lines.
    """
    max_length = address_max_length()
    if max_length is not None and len(address) > max_length:
        return f"Address is too long (max {max_length} characters)."
    return None


def save_address(pro: InterestedProfessional, address: str) -> int:
    """Store a staff-corrected mailing address on ``pro``; returns rows updated.

    Scoped to this one record, unlike the send/skip helpers that resolve every
    signup sharing an email. Those are email-scoped because *processing state*
    must resolve duplicates so an address can never resurface in the queue; a
    mailing address is not processing state but per-signup data, and the record
    edited here is exactly the one the printable letter is rendered for. Writing
    it to duplicate signups would silently overwrite what those professionals
    submitted, for no workflow gain.

    Conditional on the record still being unprocessed, for the same reason the
    send path claims atomically (:func:`claim_email_for_send`): two staff
    sessions are handed the *same* next record, so a pk-only UPDATE lets the
    session that goes on to lose the claim -- and is redirected away without
    sending -- still overwrite the address of a record the winner has already
    introduced. Returns ``0`` when the record was processed, unsubscribed, or
    deleted in that window; the caller must not report that as a save.

    Written with an UPDATE rather than ``pro.save()`` so a staff address
    correction can never carry other stale fields from a long-open tab back
    into the row.
    """
    return InterestedProfessional.objects.filter(
        pk=pro.pk,
        proconnector_attempted=False,
        proconnector_skipped=False,
        unsubscribed=False,
    ).update(address=address)


def describe_known_info(pro: InterestedProfessional) -> str:
    """Plain-text summary of the known fields for the AI prompt.

    Only non-empty fields are included so the model is never tempted to fill in
    a blank. The model has no 'specialty'/'signup source' columns, so the
    closest available signal (most common denial / stated needs) is surfaced
    and anything missing is simply omitted.
    """
    candidate_fields = [
        ("Name", pro.name),
        ("Organization", pro.business_name),
        ("Role / provider type", pro.job_title_or_provider_type),
        ("Most common denial / stated needs", pro.most_common_denial),
        ("Notes", pro.comments),
    ]
    lines = [
        f"- {label}: {(value or '').strip()}"
        for label, value in candidate_fields
        if value and value.strip()
    ]
    if not lines:
        return "(No additional details beyond their email address are known.)"
    return "\n".join(lines)


def _claims_cofactor_relationship(text: str) -> bool:
    """True if the draft uses "partner" wording close to a "Cofactor" mention.

    The prohibition is specifically about describing *Cofactor AI* as a partner
    / saying FHI "partnered" with them. We flag any ``partner*`` token within a
    few words of a ``cofactor`` token (either order). Proximity matching means
    benign, unrelated uses -- a practice named "... Partners", a "billing
    partner" -- don't needlessly discard an otherwise-good draft.
    """
    tokens = re.findall(r"[a-z]+", text.lower())
    partner_positions = [i for i, t in enumerate(tokens) if t.startswith("partner")]
    if not partner_positions:
        return False
    cofactor_positions = [i for i, t in enumerate(tokens) if t == "cofactor"]
    return any(abs(p - c) <= 6 for p in partner_positions for c in cofactor_positions)


def partner_framing_problem(text: Optional[str]) -> Optional[str]:
    """Return a reason ``text`` frames Cofactor AI as a "partner", or ``None``.

    The no-"partner"/partnership rule applies to every staff-editable surface --
    the email body *and* the subject line -- so it lives in its own helper that
    both :func:`intro_wording_problem` (body) and the subject check reuse.
    """
    if _claims_cofactor_relationship((text or "").lower()):
        return (
            "Please don't describe Cofactor AI as a partner or say FHI partnered "
            "with them -- this is a sourcing agreement, not a partnership."
        )
    return None


def subject_wording_problem(subject: Optional[str]) -> Optional[str]:
    """Return a reason the *subject line* wording is disallowed, or ``None``.

    Subjects get a stricter rule than bodies: any ``partner*`` token is
    rejected outright. The body check's proximity heuristic (partner near a
    literal "cofactor") inverts on subjects -- the natural violations
    ("Announcing our new partnership") don't name Cofactor at all, while the
    benign case it protects ("... for Cardiology Partners") is rare in a
    subject and just gets a 400 with the staff edits preserved.
    """
    if re.search(r"\bpartner", (subject or "").lower()):
        return (
            "Please don't use 'partner'/'partnership' wording in the subject "
            "line -- this is a sourcing agreement, not a partnership."
        )
    return None


def intro_wording_problem(text: Optional[str]) -> Optional[str]:
    """Return a human-readable reason the intro wording is disallowed, or ``None``.

    Enforces the two hard rules that apply to *both* AI drafts and staff edits:
    Cofactor AI must not be framed as a "partner"/partnership, and the
    plain-language compensation disclosure must be present. Length/quality
    heuristics belong with the AI-draft guard (:func:`_is_safe_intro_draft`),
    not here, so a deliberately short staff edit isn't rejected for length.
    """
    partner_problem = partner_framing_problem(text)
    if partner_problem:
        return partner_problem
    if "compensat" not in (text or "").lower():  # compensation / compensated
        return (
            "The required compensation disclosure is missing -- mention that FHI "
            "may be compensated for the introduction."
        )
    return None


# Words of a display name that are no one's first name.
_NOT_NAMES = frozenset(
    {"dr", "mr", "mrs", "ms", "mx", "miss", "prof", "md", "do", "phd", "rn", "np"}
    | {"pa", "jr", "sr", "ii", "iii", "iv"}
)


def _first_names(name: str) -> list[str]:
    """What a display name's first name may be, as words: "Rebecca" for
    "Rebecca Lee", "Dr. Rebecca Lee" and "Rebecca Lee, MD", and either word
    for "Lee, Rebecca", where the comma may put the last name first.
    Punctuation is no part of a word, so a whole-word search for one can
    match ("Dr." or "Lee," never can)."""
    candidates: list[str] = []
    for part in name.split(",", 1):
        words = [w for w in re.findall(r"\w+", part) if w.lower() not in _NOT_NAMES]
        if words and words[0] not in candidates:
            candidates.append(words[0])
    return candidates


def new_signup_body_problem(body: Optional[str]) -> Optional[str]:
    """Reason an (edited) new-signup body can't go out as is, or ``None``.

    The new-signup send always CCs the configured Cofactor contact, so the body
    must at least mention them -- by first name, as a whole word -- or the
    contact receives an email that never introduces them. That catches a body
    whose introduction was deleted, a stale tab still holding a backlog-style
    draft, and a contact setting that changed between preview and send.

    Deliberately much looser than the AI-draft guard
    (:func:`_is_safe_new_signup_intro_draft`): staff may reword the
    introduction however they like ("I've cc'd Rebecca"). A bare-address
    contact has no name to look for, so nothing is checked for it.
    """
    name = _cofactor_intro_contact_name()
    if not name:
        return None
    first_names = _first_names(name)
    if not first_names or any(
        re.search(rf"\b{re.escape(first)}\b", body or "", re.IGNORECASE)
        for first in first_names
    ):
        return None
    first_name = first_names[-1]
    return (
        f"This introduction is CC'd to {name} at Cofactor AI, but the email "
        f"doesn't mention {first_name}. Keep the introduction (or mention "
        f"{first_name}) so the email matches who it goes to."
    )


def _is_safe_intro_draft(text: Optional[str]) -> bool:
    """Guard an AI draft against the two hard wording requirements.

    Rejects drafts that are too short to be a real personalization, describe
    Cofactor AI as a "partner" / claim a partnership with them, or omit the
    plain-language compensation disclosure. A rejected draft falls back to the
    always-safe base email.
    """
    if not text:
        return False
    stripped = text.strip()
    if len(stripped) < 100:
        return False
    return intro_wording_problem(stripped) is None


def _is_safe_new_signup_intro_draft(text: Optional[str]) -> bool:
    """Guard an AI draft of the *new-signup* email.

    On top of :func:`_is_safe_intro_draft`, the draft must keep the email's
    "introduce you to <contact> (copied on this email)" introduction, word for
    word apart from case and spacing (see :func:`_copied_introduction`): that
    contact is CC'd on the send regardless of what the body says, so a draft
    that drops them, or stops saying they're on the thread, would go out
    contradicting its own CC line. Matching the whole phrase rather than its
    words matters for a bare-address contact, whose "the Cofactor AI team"
    also appears in an unrelated paragraph. It must also keep a call to action
    -- "reply all" or the FHI professional address -- so the recipient is still
    told how to take up the introduction. A rejected draft falls back to the
    approved new-signup email.
    """
    if not _is_safe_intro_draft(text):
        return False

    def normalized(value: str) -> str:
        return " ".join(value.lower().split())

    body = normalized(text or "")
    has_call_to_action = bool(re.search(r"reply[\s-]*all", body)) or (
        get_professional_cc_email().lower() in body
    )
    introduction = normalized(f"introduce you to {_copied_introduction()}")
    return introduction in body and has_call_to_action


@llm_usage.staff_entry("intro_email")
async def agenerate_intro_email(
    pro: InterestedProfessional, *, new_signup: bool = False
) -> str:
    """Return an AI-personalized intro draft, falling back to the base email.

    External models are preferred here because FHI's internal models are tuned
    for adversarial appeals work rather than warm outreach. Any failure -- no
    external models available, timeout, error, or output that violates the
    wording rules -- falls back to the safe approved base email.

    ``new_signup`` picks the new-signup version (a named introduction to the
    CC'd Cofactor AI contact) instead of the backlog re-engagement version.
    """
    if new_signup:
        base = build_new_signup_intro_email(pro)
        system_prompt = NEW_SIGNUP_INTRO_SYSTEM_PROMPT
        validator = _is_safe_new_signup_intro_draft
    else:
        base = build_base_intro_email(pro)
        system_prompt = INTRO_SYSTEM_PROMPT
        validator = _is_safe_intro_draft
    try:
        # best_external_models filters by availability/health; the raw
        # cost-ordered list would serially wait out (30s each) backends the
        # health sweep already knows are down.
        models = ml_router.best_external_models(limit=4)
    except Exception as e:
        logger.opt(exception=True).warning(
            f"Proconnector: external model lookup failed, using base email: {e}"
        )
        return base
    if not models:
        logger.info("Proconnector: no external models available, using base email")
        return base

    prompt = (
        "Personalize the following base email lightly for this professional, "
        "using only the known information. Do not invent anything.\n\n"
        f"Known information:\n{describe_known_info(pro)}\n\n"
        f"Base email:\n{base}\n"
    )
    # Reuse the shared model-fallback helper (timeout + per-model retry +
    # validator), pointing it at external models and our safety validator. It
    # returns the first safe draft, or None if every model fails -> base email.
    result = await infer_with_fallback(
        system_prompts=[system_prompt],
        prompt=prompt,
        temperature=0.4,
        timeout=30.0,
        label="proconnector intro",
        validator=validator,
        models=models,
        task="intro_email",
    )
    return result or base


def generate_intro_email(
    pro: InterestedProfessional, *, new_signup: bool = False
) -> str:
    """Synchronous wrapper around :func:`agenerate_intro_email` for sync views."""
    return async_to_sync(agenerate_intro_email)(pro, new_signup=new_signup)


def _dedup_addresses(addresses: Iterable[Optional[str]]) -> list[str]:
    """Drop blanks/``None`` and case-insensitive duplicates, preserving order.

    Duplicates are judged on the bare address, so ``"Name <a@b.com>"`` and
    ``"a@b.com"`` count as the same recipient (the first spelling is kept).
    """
    recipients: list[str] = []
    seen: set[str] = set()
    for addr in addresses:
        cleaned = (addr or "").strip()
        key = (parseaddr(cleaned)[1] or cleaned).lower()
        if cleaned and key not in seen:
            seen.add(key)
            recipients.append(cleaned)
    return recipients


def default_intro_cc_recipients() -> list[str]:
    """Addresses always CC'd on an intro email.

    The FHI professional contact address -- the intro copy asks the recipient to
    reach out to it, so having it on the CC keeps the thread visible to the team
    that will follow up -- plus Cofactor AI's contact when a deployment has
    enabled that CC (off by default). Both are configurable (see
    :func:`get_professional_cc_email` / :func:`get_cofactor_cc_email`), so
    they're deduplicated in case a deployment points both settings at the same
    address.
    """
    return _dedup_addresses([get_professional_cc_email(), get_cofactor_cc_email()])


def new_signup_intro_cc_recipients() -> list[str]:
    """Addresses CC'd on a new-signup intro: the defaults above plus the
    Cofactor AI contact the email introduces (see
    :func:`get_cofactor_intro_contact`)."""
    return _dedup_addresses(
        [*default_intro_cc_recipients(), get_cofactor_intro_contact()]
    )


def _intro_cc_recipients(
    extra_cc: Optional[list[str]] = None, *, new_signup: bool = False
) -> list[str]:
    """CC list for an intro email: the always-CC'd defaults (professional
    contact, Cofactor AI where enabled, and for a new signup the introduced
    Cofactor contact) first, then any caller-supplied extras, deduplicated
    case-insensitively in order.

    Raises ``ValueError`` when a configured Cofactor address is unusable (see
    :func:`intro_cc_problem`). Every real send path goes through here to build
    its CC list, so this is the chokepoint that keeps a misconfigured setting from
    quietly turning into an intro that claims a CC it doesn't have.
    """
    problem = intro_cc_problem(new_signup=new_signup)
    if problem:
        raise ValueError(problem)
    defaults = (
        new_signup_intro_cc_recipients()
        if new_signup
        else default_intro_cc_recipients()
    )
    return _dedup_addresses([*defaults, *(extra_cc or [])])


def send_proconnector_intro_email(
    pro: InterestedProfessional,
    subject: str,
    body: str,
    cc: Optional[list[str]] = None,
    *,
    new_signup: bool = False,
) -> None:
    """Send the (edited) intro email to ``pro`` now, always CC'ing the
    professional address (and Cofactor AI where that CC is enabled). A
    ``new_signup`` intro also CCs the Cofactor AI contact it introduces.

    The default CC list comes from :func:`default_intro_cc_recipients`; any
    caller-supplied ``cc`` is treated as *additional* recipients, deduplicated
    while preserving order. Raises on send failure -- including a blocked/unsendable recipient,
    which ``send_fallback_email`` would otherwise skip silently -- so the caller
    can avoid marking the record attempted.
    """
    if is_blocked_email(pro.email):
        # send_fallback_email silently skips blocked recipients; fail closed so
        # the caller doesn't record a send that never actually happened.
        raise ValueError("Recipient email is blocked or unsendable")
    send_fallback_email(
        subject=subject,
        template_name="proconnector_intro",
        context={"body": body, "name": pro.name},
        to_email=pro.email,
        cc=_intro_cc_recipients(cc, new_signup=new_signup),
        # Staff see that it failed and send it again from the record.
        queue_if_unsent=False,
    )


def send_proconnector_test_email(
    pro: InterestedProfessional,
    subject: str,
    body: str,
    test_email: str,
) -> None:
    """Send a *test* copy of the intro email to ``test_email`` now.

    Lets staff preview exactly how the (edited) draft renders in a real inbox
    before committing to the real send. Unlike the real send it goes only to
    the test address (the professional is NOT emailed and neither the
    professional contact address nor Cofactor AI is CC'd), the subject and body
    are clearly marked as a test, and -- critically -- nothing is written to the
    record: the intro is not marked attempted/sent, so it stays in the queue.
    Raises on a blocked test address or send failure so the caller can surface
    the problem.
    """
    if is_blocked_email(test_email):
        raise ValueError("Test email address is blocked or unsendable")
    test_banner = (
        f"[TEST] This is a test preview of the intro email for {pro.email} "
        f"(InterestedProfessional #{pro.id}). The real intro has NOT been "
        "sent and the record has NOT been marked as sent."
    )
    send_fallback_email(
        subject=f"TEST: {subject}",
        template_name="proconnector_intro",
        context={"body": f"{test_banner}\n\n{body}", "name": pro.name},
        to_email=test_email,
        queue_if_unsent=False,
    )


def queue_proconnector_intro_email(
    pro: InterestedProfessional,
    subject: str,
    body: str,
    cc: Optional[list[str]] = None,
    *,
    new_signup: bool = False,
) -> ScheduledEmail:
    """Queue the (edited) intro email to send during the recipient's likely
    business hours instead of immediately.

    Mirrors :func:`send_proconnector_intro_email` (same CC handling and blocked
    check) but enqueues a :class:`ScheduledEmail` gated on the business-hours
    window derived from the professional's phone area code -- defaulting to the
    conservative cross-US Pacific overlap when no usable phone is known (see
    ``business_hours.py``). Raises on a blocked/unsendable recipient so the
    caller can avoid marking the record attempted.
    """
    if is_blocked_email(pro.email):
        raise ValueError("Recipient email is blocked or unsendable")
    return enqueue_scheduled_email(
        to_email=pro.email,
        subject=subject,
        template_name="proconnector_intro",
        context={"body": body, "name": pro.name},
        cc=_intro_cc_recipients(cc, new_signup=new_signup),
        phone=pro.phone_number,
        purpose="proconnector_intro",
    )


def _personal_domain_q() -> Q:
    """Q matching records whose email is on a personal/free-email domain.

    Anchored on the ``@`` so e.g. ``foo@notgmail.com`` does not match
    ``gmail.com``. Kept in sync with :data:`PERSONAL_EMAIL_DOMAINS`.
    """
    q = Q()
    for domain in PERSONAL_EMAIL_DOMAINS:
        q |= Q(email__iendswith=f"@{domain}")
    return q


def _exclude_filtered(
    qs: "QuerySet[InterestedProfessional]",
) -> "QuerySet[InterestedProfessional]":
    """Drop obvious test/spam signups from a queryset.

    Shared by the processing queue and the CSV export: excludes a known test
    address, spam-associated TLDs (.ru/.ua), and records whose name field
    contains a URL ("http", catching http:// and https://) -- a reliable spam
    signal.
    """
    qs = qs.exclude(name__icontains="http")
    for email in FILTERED_EMAILS:
        qs = qs.exclude(email__iexact=email)
    for tld in SPAM_EMAIL_TLDS:
        qs = qs.exclude(email__iendswith=tld)
    return qs


def non_spam_interested_professionals() -> "QuerySet[InterestedProfessional]":
    """All interested professionals except filtered test/spam signups.

    Used by the CSV export -- includes records regardless of whether they have
    been introduced yet.
    """
    return _exclude_filtered(InterestedProfessional.objects.all())


def mailable_interested_professionals() -> "QuerySet[InterestedProfessional]":
    """Interested professionals eligible for bulk staff email.

    Same test/spam filtering as the rest of the module, minus anyone who has
    opted out. Unlike :func:`processable_queryset` this deliberately ignores
    pro-connector state: a broadcast goes to everyone who signed up, whether or
    not they have already had a Cofactor AI introduction.

    Addresses can repeat (duplicate signups), so callers sending mail must
    dedupe -- see ``dedupe_recipients_by_email``.
    """
    return _exclude_filtered(
        InterestedProfessional.objects.filter(unsubscribed=False, blocked=False)
    )


def processable_queryset() -> "QuerySet[InterestedProfessional]":
    """Interested professionals eligible for pro-connector processing.

    Excludes already attempted/skipped records, filtered test/spam signups,
    addresses staff blocked, and anyone who has unsubscribed -- an opt-out
    covers the introduction email too, not just the broadcast that carried the
    unsubscribe link.
    """
    return _exclude_filtered(
        InterestedProfessional.objects.filter(
            proconnector_attempted=False,
            proconnector_skipped=False,
            unsubscribed=False,
            blocked=False,
        )
    )


def quick_intro_block_reason(pro: InterestedProfessional) -> Optional[str]:
    """Human-readable reason ``pro`` can't be introduced right now, or ``None``.

    Gate for the one-press intro flow launched from the signup notification
    email (see ``ProConnectorQuickIntroView``). ``None`` means the record is
    claimable exactly as the main processing queue would see it; otherwise the
    reason distinguishes the already-processed states from records the queue
    filters out entirely, so the email button can never become a side door
    around the queue's rules (an internal test account, an unsubscribed
    professional, a double send).
    """
    if pro.blocked:
        return "This address was blocked, so the introduction cannot be sent."
    if pro.proconnector_attempted:
        if pro.proconnector_sent_at:
            return (
                "The Cofactor AI introduction was already sent on "
                f"{timezone.localtime(pro.proconnector_sent_at):%Y-%m-%d}."
            )
        return (
            "The Cofactor AI introduction was already queued to send during "
            "business hours (or a send is in flight)."
        )
    if pro.proconnector_skipped:
        reason = (pro.proconnector_skip_reason or "").strip()
        suffix = f" (reason: {reason})" if reason else ""
        return f"This record was skipped in the Pro Connector workflow{suffix}."
    if pro.unsubscribed:
        return (
            "This professional has unsubscribed from Fight Health Insurance "
            "emails, so the introduction cannot be sent."
        )
    # Probe exactly the test/spam filter (not the whole processable queryset,
    # whose attempted/skipped/unsubscribed conditions re-test the instance
    # flags above from the DB): a record claimed by a concurrent request
    # between the instance load and this query must never be mislabeled as
    # spam. The atomic claim in the send path remains the authority on races.
    if not _exclude_filtered(InterestedProfessional.objects.filter(pk=pro.pk)).exists():
        return (
            "This signup is filtered out of pro-connector processing as a "
            "test or spam address."
        )
    return None


def get_next_interested_professional() -> Optional[InterestedProfessional]:
    """Next interested professional to process, or ``None``.

    Non-personal (business / organizational) email domains are prioritized
    because they tend to be the strongest fit for Cofactor AI; personal
    free-email domains (gmail, outlook, etc.) still appear, just later. Within
    each group we go oldest-first. Records sharing an email are collapsed by
    processing them together (see mark_email_sent / mark_email_skipped), so the
    same address is never shown twice.
    """
    return (
        processable_queryset()
        .annotate(
            _personal_domain=Case(
                When(_personal_domain_q(), then=Value(1)),
                default=Value(0),
                output_field=IntegerField(),
            )
        )
        .order_by("_personal_domain", "signup_date", "id")
        .first()
    )


def remaining_interested_professionals_count() -> int:
    """Count of distinct unprocessed emails still awaiting an introduction.

    Counted by unique (case-insensitive) email since duplicate signups for the
    same address are processed as one.
    """
    return (
        processable_queryset()
        .annotate(_lower_email=Lower("email"))
        .values("_lower_email")
        .distinct()
        .count()
    )


def claim_email_for_send(email: str) -> int:
    """Atomically claim every unprocessed record sharing ``email`` for sending.

    Two staff sessions are handed the *same* next record by
    :func:`get_next_interested_professional`, so a plain "is it attempted yet?"
    check leaves a window where both pass and both send. This collapses the
    check-and-mark into a single conditional UPDATE: only the first caller flips
    ``proconnector_attempted`` and gets a non-zero count; a concurrent caller
    sees ``0`` and must skip. The same conditional guards against an
    unsubscribe landing while the record sits open in a staff tab: an
    unsubscribed (or blocked) address can't be claimed, so the send never happens. Released
    via :func:`release_email_claim` if the subsequent send/queue fails. Returns
    the number of rows claimed.
    """
    return InterestedProfessional.objects.filter(
        email__iexact=email,
        proconnector_attempted=False,
        proconnector_skipped=False,
        unsubscribed=False,
        blocked=False,
    ).update(proconnector_attempted=True)


def release_email_claim(email: str) -> int:
    """Undo a :func:`claim_email_for_send` claim after a failed send/queue.

    Scoped to *in-flight* claims only: a claim flips ``attempted`` but never
    writes ``proconnector_email_body`` (only the mark helpers do, atomically
    with ``attempted``), so ``body IS NULL`` distinguishes a mid-request claim
    from a queued or sent record sharing the address. Without that predicate a
    failed send on a later duplicate signup would resurrect a previously queued
    row -- whose ScheduledEmail is still pending -- and cause a duplicate intro.
    Returns the number of rows released back to the queue for retry.
    """
    return InterestedProfessional.objects.filter(
        email__iexact=email,
        proconnector_attempted=True,
        proconnector_sent_at__isnull=True,
        proconnector_email_body__isnull=True,
        proconnector_skipped=False,
    ).update(proconnector_attempted=False)


def mark_email_sent(email: str, body: str) -> int:
    """Mark every *non-skipped* record sharing ``email`` as sent (attempted).

    Scoped to non-skipped rows -- matching what ``claim_email_for_send``
    actually claimed -- so a separately-skipped duplicate of the same address
    isn't flipped into a contradictory skipped+sent state. The remaining
    duplicates are still resolved together, so the address never resurfaces in
    the queue. Returns the number updated.
    """
    return _mark_email_processed(email, body, delivered=True)


def mark_email_queued(email: str, body: str) -> int:
    """Mark every record sharing ``email`` as attempted (queued) with ``body``.

    Like :func:`mark_email_sent` but leaves ``proconnector_sent_at`` null: the
    intro has been handed off to the business-hours send queue but not delivered
    yet; the actual delivery time lives on the ``ScheduledEmail`` row.
    """
    return _mark_email_processed(email, body, delivered=False)


def _mark_email_processed(email: str, body: str, *, delivered: bool) -> int:
    """Shared post-send/post-queue update; ``delivered`` stamps ``sent_at``.

    Scoped to rows with no ``proconnector_email_body`` yet -- i.e. exactly the
    in-flight claims plus same-time duplicates -- so re-processing a repeat
    signup can't overwrite a previously sent/queued sibling's ``sent_at`` and
    body, which are the audit record of what was actually sent and when.
    """
    qs = InterestedProfessional.objects.filter(
        email__iexact=email,
        proconnector_email_body__isnull=True,
        proconnector_skipped=False,
    )
    if delivered:
        return qs.update(
            proconnector_attempted=True,
            proconnector_sent_at=timezone.now(),
            proconnector_email_body=body,
        )
    return qs.update(
        proconnector_attempted=True,
        proconnector_email_body=body,
    )


def mark_email_skipped(email: str, reason: Optional[str]) -> int:
    """Mark every *unprocessed* record sharing ``email`` as skipped.

    Filtered on not-yet-attempted/skipped so a concurrent send/queue (which
    claims the address via ``proconnector_attempted``) isn't clobbered into a
    contradictory sent+skipped state. Returns the number updated; ``0`` means
    another action already claimed the address, so the caller should just
    advance.
    """
    return InterestedProfessional.objects.filter(
        email__iexact=email,
        proconnector_attempted=False,
        proconnector_skipped=False,
    ).update(
        proconnector_skipped=True,
        proconnector_skip_reason=reason or None,
    )
