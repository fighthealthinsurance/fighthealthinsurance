import asyncio
import concurrent
import contextvars
import functools
import hashlib
import os
import random
import re
import smtplib
import string
import threading
import time
import unicodedata
from concurrent.futures import Future
from dataclasses import dataclass, field
from functools import reduce
from inspect import isabstract
from subprocess import CalledProcessError
from typing import (
    Any,
    AsyncIterator,
    Awaitable,
    Callable,
    Collection,
    Coroutine,
    Dict,
    Generic,
    Iterator,
    List,
    NamedTuple,
    Optional,
    Sequence,
    Set,
    TYPE_CHECKING,
    Tuple,
    TypeGuard,
    TypeVar,
    cast,
)
from email.mime.image import MIMEImage
from email.utils import formataddr
from urllib.parse import urlparse, urlunparse
from uuid import UUID

from asgiref.sync import AsyncToSync, SyncToAsync
from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.db.models import ForeignKey, Model
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.html import format_html, format_html_join

if TYPE_CHECKING:
    from fighthealthinsurance.models import InterestedProfessional

# Minimum number of meaningful characters an appeal must have to be
# considered "real" and worth delivering/saving: appeals must contain at
# least MIN_APPEAL_CHARS non-whitespace, non-control characters (see
# meaningful_appeal_length). Shared by the generation-side filter (drop runt
# outputs before save) and the streaming-side counter (so generation
# rejection and delivery counting agree). Also used by make_appeals to
# decide when to trigger the fallback path — a runt first item means the
# user gets nothing, so fall back.
MIN_APPEAL_CHARS = 15

# Minimum number of word-like tokens (see appeal_word_count) an appeal must
# have. Denials are often word-sparse -- a claim number, a date, a CPT code,
# a dollar amount -- but an appeal is a letter, so it has to say something.
# Deliberately a floor for the worst-of-the-worst (a model echoing back the
# denial's identifiers instead of writing), NOT a quality bar: real appeals
# run to a couple hundred words, so anything with fewer than two words is
# junk by any measure.
MIN_APPEAL_WORDS = 2

# A word-like token: a run of two or more letters that is not welded to a
# digit or underscore on either side. Digits, punctuation, and lone letters
# are excluded, so "99213", "$1,250.00", "11/02/2026" and the "A" in "Plan A"
# contribute nothing -- and neither do the letter prefixes inside claim,
# member, and authorization identifiers ("AB123456789", "H5521-001"), which
# would otherwise read as words in exactly the identifier-echo output this
# filter exists to reject. Ordinary hyphenated and possessive prose is
# unaffected: "well-documented" is two tokens, "patient's" is one.
_APPEAL_WORD_RE = re.compile(r"(?<!\w)[^\W\d_]{2,}(?!\w)")


def meaningful_appeal_length(text: Optional[str]) -> int:
    """Count the characters in ``text`` that actually carry content.

    Whitespace and control characters are excluded so an appeal can't meet
    the minimum-length requirement by padding with spaces, newlines, or
    non-printing control characters. A non-string returns 0.
    """
    if not isinstance(text, str):
        return 0
    return sum(
        1
        for ch in text
        # ``isspace`` covers spaces/tabs/newlines (incl. Unicode whitespace);
        # the category check drops control/format/surrogate/private-use/
        # unassigned characters (Unicode "Other", whose category starts "C").
        if not ch.isspace() and unicodedata.category(ch)[0] != "C"
    )


def _appeal_word_tokens(text: Optional[str]) -> List[Tuple[str, int]]:
    """Split ``text`` into word-like tokens (see ``_APPEAL_WORD_RE``), as
    ``(token, width)`` pairs where ``width`` is the token's length in the
    original text.

    Combining marks are dropped before matching. A mark (Unicode category M)
    attaches to the letter before it rather than being a letter itself -- Thai
    and Indic vowel and tone signs, for instance -- so leaving them in would
    break "ที่นี่ดี" into single-letter runs and score a perfectly ordinary
    appeal as wordless.

    ``width`` counts each dropped mark back onto the letter it belonged to, so
    the caller can measure a token as it was actually written. Without it the
    unspaced-script check below would shortchange exactly the scripts the mark
    handling is here for: a 24-character Thai clause strips to 9 base letters.
    Text without marks (including all English) is unaffected either way --
    every width is then the token's own length.
    """
    if not isinstance(text, str):
        return []
    chars: List[str] = []
    widths: List[int] = []
    for ch in text:
        if unicodedata.category(ch)[0] == "M":
            # A mark with no letter before it (malformed text) has nothing to
            # attach to, so it is simply dropped.
            if widths:
                widths[-1] += 1
        else:
            chars.append(ch)
            widths.append(1)
    unmarked = "".join(chars)
    return [
        (m.group(), sum(widths[m.start() : m.end()]))
        for m in _APPEAL_WORD_RE.finditer(unmarked)
    ]


def appeal_word_count(text: Optional[str]) -> int:
    """Count the word-like tokens in ``text`` (runs of two or more letters).

    Unicode-aware, so words in non-Latin scripts count too. A non-string
    returns 0.
    """
    return len(_appeal_word_tokens(text))


def appeal_has_words(text: Optional[str]) -> bool:
    """True when ``text`` says something rather than just listing values.

    An output made only of digits, punctuation, and symbols -- a model
    echoing back the claim number, the date of service, the billed amount,
    or a row of dashes -- is not a letter no matter how long it is, and
    would otherwise sail past the ``MIN_APPEAL_CHARS`` length check.
    """
    words = _appeal_word_tokens(text)
    if len(words) >= MIN_APPEAL_WORDS:
        return True
    # Scripts written without spaces (Chinese, Japanese, Thai) put a whole
    # clause in a single run, so one long run of letters is prose as well.
    # Measured on the width, i.e. the run as written, marks included.
    return any(width >= MIN_APPEAL_CHARS for _, width in words)


def is_real_appeal(x: Optional[str]) -> TypeGuard[str]:
    """True when ``x`` is a deliverable appeal: a string with at least
    ``MIN_APPEAL_CHARS`` non-whitespace, non-control characters that also
    contains actual words (see ``appeal_has_words``).

    Typed as a ``TypeGuard[str]`` so callers narrow ``Optional[str]`` to
    ``str`` inside the truthy branch (e.g. when building the streamed
    appeal payload)."""
    return (
        isinstance(x, str)
        and meaningful_appeal_length(x) >= MIN_APPEAL_CHARS
        and appeal_has_words(x)
    )


import asyncstdlib
from loguru import logger
from metapub import PubMedFetcher

from fighthealthinsurance.email_utils import is_blocked_email
from fighthealthinsurance.env_utils import *

# NCBI raises the rate limit from 3 -> 10 requests/second when an API key
# is supplied. metapub also reads this env var on its own, but pass it
# explicitly so the source of truth is visible.
_NCBI_API_KEY = os.environ.get("NCBI_API_KEY") or None
pubmed_fetcher = (
    PubMedFetcher(api_key=_NCBI_API_KEY) if _NCBI_API_KEY else PubMedFetcher()
)


def describe_unusable_appeal(text: Optional[str]) -> str:
    """Describe why ``text`` fails ``is_real_appeal``, for logging.

    The reported length is the meaningful (non-whitespace, non-control)
    count actually used by the filter. Called only on text already known to
    be unusable, so it always names one of the two rejection reasons -- too
    short, or long enough but not made of words.
    """
    length = meaningful_appeal_length(text)
    if length < MIN_APPEAL_CHARS:
        return f"too-short (len={length} < {MIN_APPEAL_CHARS} chars)"
    return (
        f"not-words (words={appeal_word_count(text)} "
        f"< {MIN_APPEAL_WORDS}, len={length})"
    )


def warn_unusable_appeal(text: Optional[str], context: str) -> None:
    """Log a warning that an undeliverable appeal is being filtered out.

    Centralizes the message format shared by the generation, streaming, and
    synthesis drop sites so a rejected appeal is reported consistently
    wherever it is dropped. ``context`` identifies the source (e.g. the model
    name, a saved-appeal id, or "synthesis output") plus the denial id.
    """
    logger.warning(
        f"Filtering out unusable appeal -- {describe_unusable_appeal(text)}: {context}"
    )


class RateLimiter:
    """
    Lightweight rate limiter for 429 backoff handling.

    In a multi-container environment, client-side RPM/RPD tracking is inaccurate
    since each container has its own counter. Instead, we rely on the API's 429
    responses as the source of truth and back off when rate limited.

    When a 429 is received, call mark_exhausted() with the Retry-After value.
    The limiter will block requests until the backoff period expires.

    Lock-free design: simple timestamp comparison is safe for this use case.
    Worst-case race (two requests both pass can_request, both get 429, both
    call mark_exhausted) is harmless - the exhaustion time just gets set twice.

    Example:
        limiter = RateLimiter(name="anthropic-claude-sonnet")
        if limiter.can_request():
            try:
                # make API call
            except RateLimitError as e:
                limiter.mark_exhausted(e.retry_after)
        else:
            # skip or fallback - currently backing off from a 429
    """

    def __init__(
        self,
        name: str = "default",
        # Legacy parameters kept for backwards compatibility but ignored
        rpm_limit: int = 30,
        rpd_limit: int = 1000,
    ):
        """
        Initialize the rate limiter.

        Args:
            name: Identifier for logging purposes
            rpm_limit: Ignored (kept for backwards compatibility)
            rpd_limit: Ignored (kept for backwards compatibility)
        """
        self.name = name

        # Exhaustion tracking - timestamp when we can resume requests
        self._exhausted_until: Optional[float] = None

        logger.debug(f"RateLimiter initialized for {name} (exhaustion-only mode)")

    def can_request(self) -> bool:
        """
        Check if a request is allowed (not in backoff period).

        Returns:
            True if request is allowed, False if backing off from a 429
        """
        now = time.time()

        # Check if we're in a backoff period from a previous 429
        exhausted_until = self._exhausted_until
        if exhausted_until is not None:
            if now < exhausted_until:
                logger.debug(
                    f"RateLimiter {self.name}: Backing off, "
                    f"resuming in {exhausted_until - now:.1f}s"
                )
                return False
            else:
                # Backoff period has passed
                logger.info(f"RateLimiter {self.name}: Backoff period ended")
                self._exhausted_until = None

        return True

    def mark_exhausted(self, retry_after_seconds: float = 60.0) -> None:
        """
        Mark the rate limiter as temporarily exhausted (backing off).

        Call this when receiving a 429 response from the API. The limiter
        will block requests until the backoff period expires.

        Args:
            retry_after_seconds: Seconds to wait before allowing requests again
                                 (typically from the Retry-After header)
        """
        self._exhausted_until = time.time() + retry_after_seconds
        logger.warning(
            f"RateLimiter {self.name}: Backing off for "
            f"{retry_after_seconds:.1f}s (429 response)"
        )

    def get_status(self) -> dict:
        """
        Get current rate limiter status for monitoring/debugging.

        Returns:
            Dict with name and exhaustion state
        """
        now = time.time()
        exhausted_until = self._exhausted_until

        return {
            "name": self.name,
            "exhausted": exhausted_until is not None and now < exhausted_until,
            "exhausted_until": exhausted_until,
            "seconds_remaining": (
                max(0.0, exhausted_until - now) if exhausted_until else 0.0
            ),
        }


U = TypeVar("U")
T = TypeVar("T")

background_tasks: set[asyncio.Task[Any]] = set()

flat_map = lambda f, xs: reduce(lambda a, b: a + b, map(f, xs))

# Some pages return 200 where it should be 404 :(
common_bad_result = [
    "The page you are trying to reach is not available. Please check the URL and try again.",
    "The requested article is not currently available on this site.",
]

maybe_bad_url_endings = re.compile("^(.*)[\\.\\:\\;\\,\\?\\>]+$")


def is_convertible_to_int(s):
    try:
        int(s)
        return True
    except ValueError:
        return False


def is_valid_denial_id(value) -> bool:
    """Return True when value represents a positive integer denial ID."""
    if value is None:
        return False
    if not is_convertible_to_int(value):
        return False
    return int(value) > 0


def ensure_message_alternation(history: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    Ensure messages alternate between user and assistant roles.
    Merges consecutive messages with the same role into a single message.

    This is important for LLM APIs that require strict user/assistant alternation.

    Args:
        history: List of chat messages with 'role' and 'content' keys

    Returns:
        List of messages with proper alternation (user/assistant/user/assistant...)
    """
    if not history:
        return []

    result: List[Dict[str, Any]] = []

    def _normalize_role(role: str) -> str:
        lr = role.lower()
        if "system" in lr:
            return "system"
        elif lr in ("agent", "assistant"):
            return "assistant"
        elif lr in ("user"):
            return "user"
        else:
            logger.debug(f"Unknown role {role}")
            return "user"

    for msg in history:
        role = msg.get("role", "unknown")
        content = msg.get("content", "")

        # Normalize role: treat 'agent', 'assistant' as 'assistant'
        normalized_role = _normalize_role(role)

        if not content:
            continue

        if result and len(result) > 0 and result[-1].get("role") == normalized_role:
            # Merge with previous message of same role
            result[-1]["content"] = result[-1]["content"] + "\n" + content
            # Preserve the most recent timestamp if available
            if "timestamp" in msg:
                result[-1]["timestamp"] = msg["timestamp"]
        else:
            # Add as new message with normalized role
            new_msg = {"role": normalized_role, "content": content}
            if "timestamp" in msg:
                new_msg["timestamp"] = msg["timestamp"]
            result.append(new_msg)

    if result and len(result) > 0 and result[0]:
        if result[0].get("role") == "assistant":
            logger.warning(
                "History starts with assistant message, inserting user placeholder "
                f"({len(result)} messages)"
            )
            result.insert(0, {"role": "user", "content": "Continuing a conversation:"})
        elif (
            result[0].get("role") == "system"
            and len(result) > 1
            and result[1]
            and result[1].get("role") == "assistant"
        ):
            logger.warning(
                "Assistant message immediately after system, inserting user "
                f"placeholder ({len(result)} messages)"
            )
            result.insert(1, {"role": "user", "content": "Continuing a conversation:"})

    return result


def mask_email_for_logging(email: Optional[str]) -> str:
    """
    Mask an email address for logging purposes to protect PII.

    Transforms: holden.karau@gmail.com -> h*****@gmail.com

    Args:
        email: The email address to mask

    Returns:
        The masked email address with only the first letter of the local part
        and the full domain visible
    """
    if email is None or not email or "@" not in email:
        return "***invalid***"

    local_part, domain = email.rsplit("@", 1)
    if len(local_part) > 0:
        masked_local = local_part[0] + "*****"
    else:
        masked_local = "*****"

    return f"{masked_local}@{domain}"


MAX_LOGGED_ERROR_CHARS = 300


def describe_error_for_logging(error: BaseException, *addresses: Optional[str]) -> str:
    """The error's type and message on one line, for a log message.

    Goes in the message itself: loguru prints the error at the very end of a
    traceback, where a copied or cut-off log loses it. Email addresses are
    masked. A mail server can also name the recipient by mailbox alone ("no
    such user jane.doe"), so pass the ``addresses`` an email was going to and
    those are masked too. An error that lists the addresses refused adds those.
    """
    if isinstance(error, smtplib.SMTPRecipientsRefused):
        addresses = (*addresses, *error.recipients)
    name = type(error).__name__
    # An SMTP error shows the server's reply as bytes, line breaks escaped.
    text = " ".join(re.sub(r"\\[rnt]", " ", str(error)).split())
    if not text:
        return name
    mailboxes = {a.rpartition("@")[0] for a in addresses if a}
    mailboxes |= {mailbox.partition("+")[0] for mailbox in mailboxes}
    personal = [r"[\w.+%-]+@[\w.-]+"] + [
        re.escape(mailbox) + r"(?!\w)"
        for mailbox in sorted(mailboxes, key=len, reverse=True)
        if mailbox
    ]
    # Matches start only where an address can, so a long unbroken string is
    # read once.
    text = re.sub(
        rf"(?<![\w.+%-])(?:{'|'.join(personal)})",
        lambda m: (mask_email_for_logging(m[0]) if "@" in m[0] else f"{m[0][0]}*****"),
        text,
        flags=re.IGNORECASE,
    )
    if len(text) > MAX_LOGGED_ERROR_CHARS:
        text = text[:MAX_LOGGED_ERROR_CHARS] + "..."
    return f"{name}: {text}"


def sanitize_url_for_display(url: str) -> str:
    """Strip sensitive URL components for safe display in status messages."""
    parsed = urlparse(url)
    hostname = parsed.hostname
    if hostname is not None:
        display_host = f"[{hostname}]" if ":" in hostname else hostname
        try:
            port = parsed.port
        except ValueError:
            port = None
        netloc = f"{display_host}:{port}" if port is not None else display_host
    else:
        netloc = parsed.netloc.rsplit("@", 1)[-1]
    return urlunparse((parsed.scheme, netloc, parsed.path, "", "", ""))


# The llama at the top of Fight Health Insurance emails (fhi_base_email.html).
FHI_LOGO_CID = "fhi-logo@fighthealthinsurance.com"
FHI_LOGO_CID_SRC = f"cid:{FHI_LOGO_CID}"
_FHI_LOGO = os.path.join("images", "better-logo-150.png")
_APP_STATIC = os.path.join(os.path.dirname(__file__), "static")


def _fhi_logo_paths() -> list[str]:
    """Where the logo is: the app's static folder in a checkout, and the
    collected copy (STATIC_ROOT) in the image, which leaves the app's static
    folder out (.dockerignore)."""
    roots = [_APP_STATIC]
    static_root = getattr(settings, "STATIC_ROOT", None)
    if static_root:
        roots.append(str(static_root))
    return [os.path.join(root, _FHI_LOGO) for root in roots]


@functools.lru_cache(maxsize=1)
def _read_fhi_logo() -> bytes:
    # Only a successful read is cached: lru_cache doesn't keep exceptions.
    for path in _fhi_logo_paths():
        if os.path.exists(path):
            with open(path, "rb") as f:
                return f.read()
    raise FileNotFoundError(_FHI_LOGO)


def _fhi_logo_png() -> Optional[bytes]:
    try:
        return _read_fhi_logo()
    except OSError:
        logger.warning("Email logo missing; sending without it")
        return None


class InlineImageEmail(EmailMultiAlternatives):
    """The text and HTML inside multipart/related, beside the images the HTML
    shows by Content-ID."""

    mixed_subtype = "related"

    def message(self, *args: Any, **kwargs: Any):
        msg = super().message(*args, **kwargs)
        if msg.get_content_subtype() == "related":
            # RFC 2387: related names the type of its first part.
            msg.set_param("type", "multipart/alternative")
        return msg


def build_fallback_email(
    subject: str,
    template_name: str,
    context,
    to_email: str,
    from_name: Optional[str] = None,
    reply_to: Optional[str] = None,
    extra_headers: Optional[Dict[str, str]] = None,
    cc: Optional[List[str]] = None,
) -> EmailMultiAlternatives:
    """Build, without sending, the message send_fallback_email sends.

    Renders emails/<template_name>.txt as the body and .html as its
    alternative, under our From, Reply-To and auto-generated headers. A
    caller that sends it directly sends to the recipient alone, with no staff
    copy and no blocked-address check: the emails carrying a private link
    (a staff copy would hold the link beside the address that opens it), and
    the fax follow-up, which checks the address itself.
    """
    text_content = render_to_string(
        f"emails/{template_name}.txt",
        context=context,
    )
    html_content: str = render_to_string(
        f"emails/{template_name}.html",
        context=context,
    )
    # Fight Health Insurance emails (fhi_base_email.html) show the logo; it
    # travels with the message.
    logo = _fhi_logo_png() if FHI_LOGO_CID_SRC in html_content else None
    if FHI_LOGO_CID_SRC in html_content and logo is None:
        # No image to send: drop the reference rather than show a broken one.
        html_content = re.sub(
            r"<img[^>]*" + re.escape(FHI_LOGO_CID_SRC) + r"[^>]*>\s*", "", html_content
        )
    # Build a From: with a display name so mailbox providers show a recognizable
    # sender (e.g. "Fight Health Insurance Support") instead of a bare address,
    # which both helps users find/trust the mail and is one of several signals
    # spam filters look at.
    display_name = from_name or "Fight Health Insurance Support"
    from_address = formataddr((display_name, settings.DEFAULT_FROM_EMAIL))
    reply_to_address = reply_to or settings.DEFAULT_FROM_EMAIL
    # Mark these as transactional auto-generated mail per RFC 3834 so providers
    # don't treat them as bulk and don't generate auto-replies back to us.
    # These are set after extra_headers so callers can't accidentally clobber
    # them.
    headers: Dict[str, str] = {}
    if extra_headers:
        headers.update(extra_headers)
    headers["Auto-Submitted"] = "auto-generated"
    headers["X-Auto-Response-Suppress"] = "All"
    email_class = EmailMultiAlternatives if logo is None else InlineImageEmail
    msg = email_class(
        subject,
        text_content,
        from_address,
        to=[to_email],
        cc=cc or None,
        reply_to=[reply_to_address],
        headers=headers,
    )
    msg.attach_alternative(html_content, "text/html")
    if logo is not None:
        # Inline, by Content-ID: a linked image waits behind "load images",
        # and Gmail drops data: URIs.
        image = MIMEImage(logo, _subtype="png")
        image.add_header("Content-ID", f"<{FHI_LOGO_CID}>")
        # No filename: some clients list a named inline image as an attachment.
        image.add_header("Content-Disposition", "inline")
        msg.attach(image)
    return msg


# Tries after the first. A mail server that drops a connection or is briefly
# busy usually takes the same message a second or two later.
EMAIL_SEND_RETRIES = 2
EMAIL_RETRY_DELAY_SECONDS = 1.0


def address_refused_for_good(error: BaseException) -> bool:
    """True when the mail server says it will never take mail for the address,
    so trying again later is no use either."""
    return isinstance(error, smtplib.SMTPRecipientsRefused) and all(
        code >= 500 for code, _ in error.recipients.values()
    )


def _mail_refused_for_good(error: OSError) -> bool:
    """True for a 5xx reply: the same message would get the same answer."""
    return address_refused_for_good(error) or (
        isinstance(error, smtplib.SMTPResponseException) and error.smtp_code >= 500
    )


def send_with_retries(msg: EmailMultiAlternatives, name: str) -> None:
    """Send ``msg``, trying EMAIL_SEND_RETRIES more times if the mail server
    drops, times out or asks us to come back. Raises the last error.

    ``name`` says in the logs which email it was; a subject can hold a
    person's name or address."""
    tries = EMAIL_SEND_RETRIES + 1
    recipients = ", ".join(mask_email_for_logging(a) for a in msg.recipients())
    for attempt in range(1, tries + 1):
        try:
            msg.send()
            return
        # Every smtplib error is an OSError, as are the socket's own.
        except OSError as e:
            final = attempt == tries or _mail_refused_for_good(e)
            # A warning even when final: the caller knows how much it matters.
            logger.warning(
                f"Email '{name}' to {recipients} "
                f"{'not sent' if final else 'will be retried'}, "
                f"try {attempt} of {tries}: "
                f"{describe_error_for_logging(e, *msg.recipients())}"
            )
            if final:
                raise
            time.sleep(EMAIL_RETRY_DELAY_SECONDS * attempt)


def send_fallback_email(
    subject: str,
    template_name: str,
    context,
    to_email: str,
    from_name: Optional[str] = None,
    reply_to: Optional[str] = None,
    extra_headers: Optional[Dict[str, str]] = None,
    cc: Optional[List[str]] = None,
    staff_copy: bool = True,
    queue_if_unsent: bool = True,
    reference: str = "",
):
    """Send a templated email, and a copy to staff. Raises if it isn't sent.

    One that isn't is kept for staff to send again from the admin
    (scheduled_emails.queue_unsent_email), so ``context`` has to be JSON.
    Pass ``queue_if_unsent=False`` where something else sends it again, or
    where a late one is no use. ``reference`` says what the email is about,
    for finding it there. The queue has no place for ``from_name``,
    ``reply_to`` or ``extra_headers``, which nothing passes yet.
    """
    if is_blocked_email(to_email):
        logger.info(
            f"Skipping email to blocked address: {mask_email_for_logging(to_email)}"
        )
        return
    # Blocked addresses are filtered from CC too (same invariant as To:); log so
    # a misconfigured CC setting doesn't silently vanish.
    if cc:
        kept_cc = [a for a in cc if not is_blocked_email(a)]
        for dropped in set(cc) - set(kept_cc):
            logger.info(
                f"Dropping blocked CC address: {mask_email_for_logging(dropped)}"
            )
        cc = kept_cc
    try:
        msg = build_fallback_email(
            subject,
            template_name,
            context,
            to_email,
            from_name=from_name,
            reply_to=reply_to,
            extra_headers=extra_headers,
            cc=cc,
        )
        logger.debug(
            f"Sending email to {mask_email_for_logging(to_email)} with subject {subject}"
        )
        send_with_retries(msg, template_name)
    except Exception as e:
        if queue_if_unsent:
            # Imported here: scheduled_emails imports this module.
            from fighthealthinsurance.scheduled_emails import queue_unsent_email

            queue_unsent_email(
                to_email=to_email,
                subject=subject,
                template_name=template_name,
                context=context,
                error=e,
                cc=cc,
                reference=reference,
                staff_copy=staff_copy,
            )
        raise
    if not staff_copy:
        return
    try:
        # The same class, so the copy carries the inline logo the same way.
        second_msg = type(msg)(
            subject + " -- " + to_email,
            msg.body,
            msg.from_email,
            to=settings.BCC_EMAILS,
            reply_to=msg.reply_to,
            headers=msg.extra_headers,
        )
        for content, mimetype in msg.alternatives:
            second_msg.attach_alternative(content, mimetype)
        for attachment in msg.attachments:
            second_msg.attach(attachment)
        send_with_retries(second_msg, f"{template_name} (staff copy)")
    except Exception as e:
        logger.error(
            f"Error sending the staff copy of email '{template_name}': "
            f"{describe_error_for_logging(e, to_email)}"
        )


def notify_staff(
    subject: str,
    body: str,
    html_body: Optional[str] = None,
    headers: Optional[Dict[str, str]] = None,
) -> bool:
    """Send a best-effort email to the staff list. Recipients default to
    support42@fighthealthinsurance.com and professional@fighthealthinsurance.com
    and can be set with settings.PROFESSIONAL_SIGNUP_NOTIFICATION_EMAILS.
    ``html_body``, when given, is attached as an HTML alternative. A mail
    failure is logged and swallowed, never raised. True when it was sent.
    """
    recipients = list(
        getattr(
            settings,
            "PROFESSIONAL_SIGNUP_NOTIFICATION_EMAILS",
            [
                "support42@fighthealthinsurance.com",
                "professional@fighthealthinsurance.com",
            ],
        )
    )
    if not recipients:
        return False
    try:
        message = EmailMultiAlternatives(
            subject,
            body,
            settings.DEFAULT_FROM_EMAIL,
            recipients,
            headers=headers or None,
        )
        if html_body:
            message.attach_alternative(html_body, "text/html")
        message.send()
        return True
    except Exception as e:
        # Don't interpolate `subject`/`body`: for REST signups the subject
        # embeds the professional's email and the body is full of PII. The
        # recipients are configured internal inboxes, so they're safe to log,
        # and logger.opt(exception=True) attaches the SMTP traceback.
        logger.opt(exception=True).error(
            f"Error sending staff notification email to {recipients}: "
            f"{describe_error_for_logging(e)}"
        )
        return False


def notify_professional_signup(
    subject: str,
    body: str,
    html_body: Optional[str] = None,
    headers: Optional[Dict[str, str]] = None,
) -> None:
    """Send a best-effort team notification about a new professional signup.

    Shared by the web /pro_version interest form and the Fight Paperwork REST
    professional sign-up endpoint, and by the staff-action replies to it (see
    pro_signup_actions.py). Sent to the staff list (notify_staff).
    ``html_body``, when given, is attached as an HTML alternative (used for the
    one-press staff-action buttons). ``headers`` carries the threading headers
    (Message-ID on the first notification, In-Reply-To/References on replies).
    A mail failure is logged and swallowed so it never breaks the signup it is
    reporting on.
    """
    notify_staff(subject, body, html_body=html_body, headers=headers)


RETURNING_LEAD_NOTIFY_COOLDOWN_SECONDS = 15 * 60


def should_notify_returning_lead(email: str) -> bool:
    """Cross-pod cooldown gate for returning-lead team notifications.

    A returning lead (an email that already has an InterestedProfessional row)
    re-notifies the team on resubmission, which without a bound is an
    inbox-amplification vector: anyone re-POSTing the same address would mail
    the signup inboxes on every request. This grants at most one returning
    notification per address per RETURNING_LEAD_NOTIFY_COOLDOWN_SECONDS across
    all pods (via ModelHealthAlertState.try_claim). The key is a hash of the
    lowercased address so it fits the 64-char key column and keeps the address
    itself out of the throttle table. New-lead notifications never pass
    through here — a brand-new email always notifies. Fails open: if the claim
    check errors, the notification is sent, since a repeat notification beats
    silently dropping real signal.
    """
    from fighthealthinsurance.models import ModelHealthAlertState

    key = f"prl:{hashlib.sha256(email.strip().lower().encode()).hexdigest()[:48]}"
    try:
        return ModelHealthAlertState.try_claim(
            key, RETURNING_LEAD_NOTIFY_COOLDOWN_SECONDS
        )
    except Exception:
        logger.opt(exception=True).warning(
            "Returning-lead notify cooldown check failed; sending anyway"
        )
        return True


def signup_thread_message_id(interested_pro: "InterestedProfessional") -> str:
    """The Message-ID of a lead's first team notification.

    Derived from the lead (id and signup date, so a reset database's reused
    ids don't land in an old thread) rather than stored, so a staff action
    taken later can reply into the same thread with In-Reply-To/References.
    """
    signup_date = interested_pro.signup_date
    stamp = f".{signup_date:%Y%m%d}" if signup_date else ""
    # A Message-ID's domain part can't carry a port (dev's "localhost:8000").
    domain = settings.FIGHT_HEALTH_INSURANCE_DOMAIN.split(":")[0]
    return f"<pro-signup-{interested_pro.id}{stamp}@{domain}>"


def _absolute_url(path: str) -> str:
    return f"https://{settings.FIGHT_HEALTH_INSURANCE_DOMAIN}{path}"


# (label, background colour) per staff-action button, in display order.
_NOTIFICATION_BUTTON_STYLE = {
    "thankyou": ("Send thank-you email", "#0056b3"),
    "intro": ("Send the Cofactor AI introduction", "#1e7e34"),
    "block": ("Block address", "#b02a37"),
}


_NOTHING_SENT_YET = "Nothing has been sent to them yet. "


def _interested_professional_notification_html(
    *,
    source: str,
    rows: Sequence[Tuple[str, str]],
    action_urls: Sequence[Tuple[str, str]],
    admin_url: str,
    nothing_sent_yet: bool = True,
) -> str:
    """HTML alternative for the professional-interest team notification.

    Same information as the plain-text body plus one-press buttons for the
    staff actions on this signup: send the thank-you email, send the Cofactor
    AI introduction, or block the address. Each opens a staff page (behind the
    staff login) where the action only happens on a POST, so a mail scanner
    prefetching the links can never trigger one. Every row value comes from
    the public, unauthenticated signup form, so everything is interpolated via
    format_html and escaped.
    """
    rows_html = format_html_join(
        "",
        '<tr><th align="left" style="padding: 4px 12px 4px 0; color: #555555; '
        'vertical-align: top; white-space: nowrap;">{}</th>'
        '<td style="padding: 4px 0;">{}</td></tr>',
        rows,
    )
    buttons_html = format_html_join(
        " ",
        '<a href="{}" style="background-color: {}; color: #ffffff; '
        "padding: 10px 18px; border-radius: 4px; text-decoration: none; "
        'font-weight: bold; display: inline-block; margin: 0 8px 8px 0;">{}</a>',
        (
            (
                url,
                _NOTIFICATION_BUTTON_STYLE[key][1],
                _NOTIFICATION_BUTTON_STYLE[key][0],
            )
            for key, url in action_urls
        ),
    )
    return format_html(
        '<div style="font-family: Arial, sans-serif; font-size: 14px; color: #222222;">'
        "<p>A new professional signed up via {source}.</p>"
        '<table style="border-collapse: collapse;">{rows}</table>'
        '<p style="margin: 18px 0;">{buttons}</p>'
        '<p style="color: #555555; font-size: 12px;">'
        "{nothing_sent}Each button opens a staff page "
        "(staff login required); the action only happens after you confirm "
        "there, and a note is replied to this thread so the rest of the team "
        "knows it was handled.</p>"
        '<p><a href="{admin_url}">Open in Django admin</a></p>'
        "</div>",
        source=source,
        nothing_sent=_NOTHING_SENT_YET if nothing_sent_yet else "",
        rows=rows_html,
        buttons=buttons_html,
        admin_url=admin_url,
    )


def notify_interested_professional(
    interested_pro: "InterestedProfessional",
    *,
    source: str,
    subject: str,
    starts_thread: bool = False,
) -> None:
    """Send the standard professional-interest team notification.

    Shared by the web /pro_version interest form and the Fight Paperwork REST
    interested-professional endpoint so both produce an identical inbox format
    (the same field layout, admin deep-link, and one-press staff-action
    buttons — see ProSignupActionView and ProConnectorQuickIntroView). `source`
    names where the lead came from (e.g. "/pro_version"); `subject` is the
    email subject. `starts_thread` gives the email the lead's stable
    Message-ID (a new lead's notification only), which the staff-action
    replies thread under. Best-effort: failures building (e.g. a missing admin
    URL) or sending the notification are logged, not raised, so they never
    fail the already-persisted lead.
    """
    try:
        admin_url = _absolute_url(
            reverse(
                "admin:fighthealthinsurance_interestedprofessional_change",
                args=[interested_pro.id],
            )
        )
        thankyou_url = _absolute_url(
            reverse("pro_signup_action", args=[interested_pro.id, "thankyou"])
        )
        intro_url = _absolute_url(
            reverse("proconnector_quick_intro", args=[interested_pro.id])
        )
        block_url = _absolute_url(
            reverse("pro_signup_action", args=[interested_pro.id, "block"])
        )
        rows = [
            ("Name", interested_pro.name or "N/A"),
            ("Email", interested_pro.email),
            (
                "Job title / provider type",
                interested_pro.job_title_or_provider_type or "N/A",
            ),
            ("Business", interested_pro.business_name or "N/A"),
            ("Phone", interested_pro.phone_number or "N/A"),
            ("Address", interested_pro.address or "N/A"),
            ("Most common denial", interested_pro.most_common_denial or "N/A"),
            ("Comments", interested_pro.comments or "N/A"),
        ]
        body = (
            f"A new professional signed up via {source}.\n\n"
            + "".join(f"{label}: {value}\n" for label, value in rows)
            + f"Admin: {admin_url}\n\n"
            # Only true of a new lead: a returning one may already have had
            # the thank-you or the introduction.
            + (_NOTHING_SENT_YET if starts_thread else "")
            + "Staff actions (staff login; "
            + "each replies to this thread when done):\n"
            + f"Send the thank-you email: {thankyou_url}\n"
            + f"Send the Cofactor AI introduction: {intro_url}\n"
            + f"Block this address: {block_url}\n"
        )
        html_body = _interested_professional_notification_html(
            source=source,
            rows=rows,
            action_urls=(
                ("thankyou", thankyou_url),
                ("intro", intro_url),
                ("block", block_url),
            ),
            admin_url=admin_url,
            nothing_sent_yet=starts_thread,
        )
        headers = (
            {"Message-ID": signup_thread_message_id(interested_pro)}
            if starts_thread
            else None
        )
    except Exception:
        logger.opt(exception=True).error(
            "Error building professional-interest notification "
            f"(interested_pro_id={interested_pro.id})"
        )
        return
    notify_professional_signup(subject, body, html_body=html_body, headers=headers)


def get_unsubscribe_url(email: str) -> Optional[str]:
    """
    Get the unsubscribe URL for a mailing list subscriber.

    Args:
        email: The email address of the subscriber

    Returns:
        The unsubscribe URL if the subscriber exists, None otherwise
    """
    # Import here to avoid circular imports
    from fighthealthinsurance.models import MailingListSubscriber

    try:
        subscriber = MailingListSubscriber.objects.get(email=email)
        return subscriber.get_unsubscribe_url()
    except MailingListSubscriber.DoesNotExist:
        return None


async def aget_related(instance: Model, field_name: str) -> Optional[Any]:
    """Fetch a forward FK/OneToOne related object without leaving async code.

    Django (as of 5.2) has no native async accessor for forward relations:
    ``instance.some_fk`` raises ``SynchronousOnlyOperation`` from async code
    on a cache miss, which is why call sites used to bridge a lambda through
    ``database_sync_to_async``. Prefer ``select_related`` when you control
    the queryset; reach for this when you're handed a bare instance.

    Serves from the relation cache when warm (e.g. after ``select_related``),
    otherwise runs a native ``aget`` — no thread bridge — and warms the cache
    so later synchronous attribute access is safe. Returns ``None`` for null
    FKs.
    """
    field = instance._meta.get_field(field_name)
    if not isinstance(field, ForeignKey):
        # (OneToOneField subclasses ForeignKey.) Reverse FK and many-to-many
        # relations have native async methods on their managers instead;
        # reverse OneToOne has neither and isn't supported here.
        raise TypeError(
            f"{field_name!r} on {type(instance).__name__} is not a forward "
            "relation (ForeignKey/OneToOneField)"
        )
    if field.is_cached(instance):
        return getattr(instance, field_name)
    if field.attname in instance.get_deferred_fields():
        # A deferred FK column would lazy-load synchronously on attribute
        # access (raising SynchronousOnlyOperation here); refresh natively.
        await instance.arefresh_from_db(fields=[field.name])
    target_value = getattr(instance, field.attname)
    if target_value is None:
        if field.null:
            return None
        # Match the descriptor's behavior for non-null FKs on unsaved
        # instances instead of silently returning None.
        raise getattr(type(instance), field_name).RelatedObjectDoesNotExist(
            f"{type(instance).__name__} has no {field.name}."
        )
    related_model = cast("type[Model]", field.related_model)
    # Mirror Django's descriptor: _base_manager (not objects) is how lazy
    # relation loading resolves objects, and db_manager(hints=...) lets DB
    # routers (and the instance's own alias) pick the right database.
    rel_obj = await related_model._base_manager.db_manager(
        hints={"instance": instance}
    ).aget(**{field.target_field.attname: target_value})
    field.set_cached_value(instance, rel_obj)
    if not field.remote_field.multiple:
        # OneToOne: warm the reverse cache too, like the descriptor does.
        field.remote_field.set_cached_value(rel_obj, instance)
    return rel_obj


async def cancel_tasks(tasks: List[asyncio.Task]) -> None:
    """
    Cancel a list of asyncio tasks.
    """
    logger.debug(f"Cancelling {len(tasks)} tasks")
    for task in tasks:
        if not task.done():
            task.get_loop().call_soon_threadsafe(task.cancel)


async def check_call(cmd, max_retries=0, **kwargs):
    logger.debug(f"check_call: {cmd}")
    process = await asyncio.create_subprocess_exec(
        *cmd, **kwargs, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    return_code = await process.wait()
    if return_code != 0:
        if max_retries < 1:
            raise CalledProcessError(return_code, cmd)
        else:
            logger.debug(f"check_call retrying: {cmd}")
            return await check_call(cmd, max_retries=max_retries - 1, **kwargs)


# Local replacement for markdown_strings.esc_format: the package was deleted
# from both PyPI and GitHub, breaking installs. Escaped ASCII punctuation is
# consumed by markdown renderers, so escaping this superset renders the same
# while keeping emphasis/code/heading/link syntax from forming in raw text.
_MARKDOWN_ESCAPE_TABLE = str.maketrans({c: f"\\{c}" for c in "\\`*_#[]"})


def markdown_escape(string: Optional[str]) -> str:
    if string is None:
        return ""
    return string.translate(_MARKDOWN_ESCAPE_TABLE)


def sekret_gen():
    return str(UUID(bytes=os.urandom(16), version=4)) + str(
        UUID(bytes=os.urandom(16), version=4)
    )


def as_available(futures: List[Future[U]]) -> Iterator[U]:
    def complete(f: Future[U]) -> U:
        r = f.result()
        return r

    return map(complete, concurrent.futures.as_completed(futures))


class SyncIteratorToAsync(AsyncIterator[T]):
    """Convert a blocking synchronous iterator to a non-blocking async iterator.

    Runs each next() call in the dedicated bridge executor (not the event
    loop's small default executor, which is shared with everything else the
    loop offloads) so that blocking operations (e.g.
    concurrent.futures.as_completed) neither stall the event loop nor starve
    other offloaded work.

    Implemented as a class (not an async generator) to support overlapping
    __anext__() calls from asyncio.shield() in interleave_iterator_for_keep_alive.

    Tracks a pending executor future internally so that concurrent/retried
    __anext__() calls reuse the same in-flight next() rather than racing.
    """

    _sentinel = object()

    def __init__(self, sync_iter: Iterator[T]):
        self._sync_iter = sync_iter
        # The CONCURRENT future for the in-flight next(), not the asyncio
        # wrapper: cancelling an awaiting task marks the asyncio wrapper
        # CANCELLED even though the executor thread keeps running, so a kept
        # wrapper could never deliver the item -- every retried __anext__
        # would just re-raise CancelledError forever. The concurrent future
        # survives the cancellation and still resolves with the item, so a
        # retry re-wraps it and picks up exactly where the stream left off.
        self._pending: Optional[Future[object]] = None
        self._exhausted = False

    def __aiter__(self) -> "SyncIteratorToAsync[T]":
        return self

    def _next_with_default(self) -> object:
        return next(self._sync_iter, self._sentinel)

    async def __anext__(self) -> T:
        if self._exhausted:
            raise StopAsyncIteration
        if self._pending is not None and self._pending.cancelled():
            # A previous await was cancelled BEFORE the executor started
            # next() (so nothing ran and nothing was lost): submit fresh.
            self._pending = None
        if self._pending is None:
            from fighthealthinsurance.exec import bridge_executor

            self._pending = bridge_executor.submit(self._next_with_default)
        try:
            # Fresh wrapper per await: a wrapper cancelled by an earlier
            # attempt stays cancelled, but the underlying concurrent future
            # is still good.
            item = await asyncio.wrap_future(self._pending)
        except asyncio.CancelledError:
            # Keep _pending: if the executor thread is inside next(), the
            # concurrent future will still resolve with its item and a
            # retried __anext__ reuses it (see __init__). Clearing it here
            # would drop that item AND let a retry start a SECOND concurrent
            # next() on the same non-reentrant iterator chain -- exactly what
            # the class docstring promises can't happen. (The cancelled()
            # guard above handles the never-started case.)
            raise
        except BaseException:
            # The sync iterator itself raised; that future is spent.
            self._pending = None
            raise
        self._pending = None
        if item is self._sentinel:
            self._exhausted = True
            raise StopAsyncIteration
        return cast(T, item)


def sync_iterator_to_async(sync_iter: Iterator[T]) -> AsyncIterator[T]:
    """Convert a blocking synchronous iterator to a non-blocking async iterator."""
    return SyncIteratorToAsync(sync_iter)


def all_subclasses(cls: type[U]) -> set[type[U]]:
    return set(cls.__subclasses__()).union(
        [s for c in cls.__subclasses__() for s in all_subclasses(c)]
    )


def all_concrete_subclasses(cls: type[U]):
    return [c for c in all_subclasses(cls) if not isabstract(c)]


# I'm lazy and we only work with strings right now.


def interleave_iterator_for_keep_alive(
    iterator: AsyncIterator[str], timeout: int = 45
) -> AsyncIterator[str]:
    return asyncstdlib.iter(
        _interleave_iterator_for_keep_alive(iterator, timeout=timeout)
    )


def _discard_task_outcome(task: "asyncio.Future") -> Optional[BaseException]:
    """Mark a finished task's result/exception as retrieved, and return the
    exception (None for a result or a cancellation).

    asyncio's Task destructor logs "Task exception was never retrieved" for a
    task that finished with an exception nobody ever read. ``task.exception()``
    is what marks it read; it raises for a cancelled task, hence the guard.
    """
    if task.cancelled():
        return None
    try:
        return task.exception()
    except Exception:  # pragma: no cover - defensive; see docstring
        return None


def _report_abandoned_outcome(task: "asyncio.Future") -> None:
    """Read an abandoned task's outcome, and report it if it is a failure.

    For the close path only, where nobody else ever sees the outcome.
    ``StopAsyncIteration`` is the source simply ending -- the noise this
    exists to silence. Anything else is a real failure that happened after
    the consumer left (a draft's database write, say), and asyncio's "never
    retrieved" report used to be its only trace: reading it silently would
    lose it along with the noise (review). So it is logged at ERROR, as
    asyncio would have, but with its own traceback and a name for where it
    came from.
    """
    exc = _discard_task_outcome(task)
    if exc is None or isinstance(exc, StopAsyncIteration):
        return
    logger.opt(exception=exc).error(
        f"Stream source failed after its consumer closed the stream: {exc!r}"
    )


def _retire_anext_task(task: "Optional[asyncio.Future]", *, cancel: bool) -> None:
    """Make an abandoned ``__anext__()`` task harmless.

    ``_interleave_iterator_for_keep_alive`` drives its source with an explicit
    Task so a keep-alive timeout doesn't lose the in-flight item. Any exit
    that is not "the loop ran to completion" can leave that Task pending with
    nobody left to await it: above all ``aclose()``, which throws
    ``GeneratorExit`` -- a BaseException, so no ``except Exception`` sees it --
    at the suspension point. The websocket consumers close the appeal stream
    exactly that way when a client hangs up mid-generation.

    The orphan then finishes on its own, usually with ``StopAsyncIteration``,
    and asyncio reports the unread exception at GC. That is issue
    PYTHON-DJANGO-00-4Z: a stack-less ``StopAsyncIteration`` from ``asyncio``
    arriving a minute or two after a mid-stream disconnect, which is exactly
    how long the abandoned model call took to finish.

    ``cancel`` says whether the task is also stopped. The interleaver's
    cancellation and error paths always cancelled it, and still do. Its
    close path (``aclose``) never did, and must not start: that task is the
    head of the ``save_appeal`` chain, so cancelling it drops the draft the
    model thread is still finishing instead of letting ``save_appeal`` run
    and the lease decide whether it persists -- the behaviour the appeal
    consumer has always had (review). All the noise ever needed was for the
    outcome to be READ, which the done-callback does either way -- and on
    the close path, a real failure among those outcomes is still reported
    (see ``_report_abandoned_outcome``).

    Never awaits: this runs from teardown paths, GC finalisation included,
    where awaiting is unavailable or unbounded. Nor does it raise: both
    ``cancel()`` and ``add_done_callback()`` on an already-finished task
    schedule through ``loop.call_soon``, which raises ``RuntimeError`` once
    the loop is closed (interpreter shutdown with a stream still suspended),
    and a raise out of a generator's ``finally`` would turn its clean close
    into "an error occurred during closing of asynchronous generator".
    """
    if task is None:
        return
    # A cancelled or failed stream's own handler has already dealt with its
    # outcome (the error path logs it as "Error in generator"), so reading it
    # is all that is left. Only on close has nobody seen it.
    outcome = _discard_task_outcome if cancel else _report_abandoned_outcome
    try:
        if task.done():
            outcome(task)
            return
        if cancel:
            task.cancel()
        task.add_done_callback(outcome)
    except RuntimeError:  # pragma: no cover - loop closed; see docstring
        pass


async def _interleave_iterator_for_keep_alive(
    iterator: AsyncIterator[str], timeout: int = 20
) -> AsyncIterator[str]:
    """
    Yields strings from an async iterator, interleaving newlines as keep-alive signals.

    This generator yields a newline string before and after each item from the input iterator,
    and also yields a newline every ``timeout`` seconds if no new item is available.
    Handles timeouts, cancellations, and exceptions by yielding newlines to maintain
    connection liveness.

    Uses an explicit Task + fresh shield per wait so that:
    - The underlying __anext__() is only called once per item (no reentrancy
      issues with async generators from asyncstdlib.map).
    - On timeout the Task stays alive; a fresh shield is created for the retry.
    - No items are lost to cancelled shield futures.
    """
    yield "\n"
    await asyncio.sleep(0)
    task: Optional[asyncio.Task[str]] = None
    try:
        while True:
            try:
                if task is None:
                    task = asyncio.ensure_future(iterator.__anext__())
                await asyncio.sleep(0)
                yield "\n"
                # Create a fresh shield each time so a previous cancellation
                # doesn't poison subsequent waits on the same task.
                record = await asyncio.wait_for(asyncio.shield(task), timeout)
                task = None
                yield record
                await asyncio.sleep(0)
                yield "\n"
            except asyncio.TimeoutError:
                if (
                    task is not None
                    and task.done()
                    and not task.cancelled()
                    and isinstance(task.exception(), asyncio.TimeoutError)
                ):
                    # The source itself raised TimeoutError (a model call's
                    # own deadline, say). wait_for raises the same builtin
                    # for the keep-alive timer, but this task is finished:
                    # looping back to wait on it again would re-raise at once,
                    # forever, streaming keep-alive newlines and never ending
                    # (review). It is a source failure like any other.
                    logger.opt(exception=task.exception()).error(
                        "Error in generator: TimeoutError from the source"
                    )
                    _retire_anext_task(task, cancel=True)
                    task = None
                    yield "\n"
                    continue
                # Shield was cancelled but the task is still running.
                # Loop back and create a fresh shield for the same task.
                yield "\n"
                continue
            except StopAsyncIteration:
                break
            except asyncio.CancelledError:
                logger.debug("Cancellation of task in interleaved generator")
                _retire_anext_task(task, cancel=True)
                task = None
                raise
            except Exception as e:
                logger.opt(exception=True).error(f"Error in generator: {e}")
                # Retired BEFORE the yield: a consumer that closes the stream
                # at that yield would otherwise leave the failed task for the
                # finally below to report a second time (review).
                _retire_anext_task(task, cancel=True)
                task = None
                yield "\n"
    finally:
        # Every exit, including the one no except clause can see: aclose()
        # throws GeneratorExit here, and without this the in-flight
        # __anext__() task outlives the generator and reports its unread
        # StopAsyncIteration at GC. Left running, as it always was -- see
        # _retire_anext_task for why cancelling here would lose a draft.
        _retire_anext_task(task, cancel=False)


# A heartbeat that lands more than this far past its scheduled interval was
# not late because the work took longer -- `asyncio.wait_for` fires on a timer,
# so overshoot is time the event loop could not run the callback. On a
# single-worker ASGI pod that means every in-flight stream in the process went
# silent at once, which is indistinguishable from "the user's network died"
# from the browser's side. Logging it is the only way to tell those apart
# after the fact.
KEEPALIVE_LOOP_LAG_WARN_SECONDS = 5.0

# Time between emitting a heartbeat and the consumer coming back for the next
# one. That window is the caller's per-beat work plus the actual socket write,
# so a large value means the frame is stuck downstream (backpressure, a slow
# per-beat DB query) rather than never being produced.
KEEPALIVE_DOWNSTREAM_WARN_SECONDS = 5.0


async def keepalive_frames(
    task: "asyncio.Future[Any]",
    *,
    interval: float = 15.0,
    overall_timeout: Optional[float] = None,
    make_heartbeat: Callable[[float], str] = lambda elapsed: "\n",
    label: str = "keepalive",
) -> AsyncIterator[str]:
    """Yield a heartbeat string every ``interval`` seconds while ``task`` is
    still pending, so a long blocking ``await`` leaves no silent gap on the
    wire.

    This generalizes the synthesis keep-alive loop in
    ``common_view_logic.generate_appeals``: a fresh ``asyncio.shield(task)``
    per wait means an interval timeout cancels only that iteration's shield,
    never the underlying ``task``. The generator returns when ``task``
    completes (successfully or with an exception) or when ``overall_timeout``
    seconds have elapsed while it was pending.

    IMPORTANT: this NEVER cancels ``task``. Appeal generation runs in a
    ``database_sync_to_async`` threadpool call that keeps running even after
    the awaiting future is abandoned, so cancelling here would leak the
    thread without stopping the work. The caller owns ``task``'s lifecycle:
    read the result via ``await task`` (instant once done), and detect the
    ``overall_timeout`` case by checking ``task.done()`` after this
    generator returns.

    ``make_heartbeat`` receives the elapsed pending-seconds and returns the
    string to emit (default: a bare ``"\\n"`` keep-alive). A callback that
    returns a full status-frame JSON line lets callers both keep the socket
    alive and advance a client-side progress UI.

    ``label`` names this heartbeat loop in the stall warnings below, so a log
    line says which phase went quiet.
    """
    elapsed = 0.0
    while not task.done():
        remaining = None if overall_timeout is None else overall_timeout - elapsed
        if remaining is not None and remaining <= 0:
            # Budget exhausted while the task is still pending; hand back to
            # the caller, which decides what to do with the abandoned task.
            return
        wait_for = interval if remaining is None else min(interval, remaining)
        started = time.monotonic()
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=wait_for)
        except asyncio.TimeoutError:
            # Only this iteration's shield was cancelled; ``task`` runs on.
            waited = time.monotonic() - started
            elapsed += waited
            # The timer was set for `wait_for`; anything beyond it is event-loop
            # lag, i.e. the process could not get around to writing a keepalive.
            # This is the server-side proof for a client that reports a silent
            # stream: the client only ever sees "the connection died", never
            # whether we stopped feeding it.
            lag = waited - wait_for
            if lag > KEEPALIVE_LOOP_LAG_WARN_SECONDS:
                logger.warning(
                    f"APPEAL_GEN_DIAG event loop lag: {label} heartbeat "
                    f"scheduled for {wait_for:.1f}s took {waited:.1f}s "
                    f"(lag={lag:.1f}s) -- every stream in this process was "
                    f"silent for that window"
                )
            yielded_at = time.monotonic()
            yield make_heartbeat(elapsed)
            downstream = time.monotonic() - yielded_at
            if downstream > KEEPALIVE_DOWNSTREAM_WARN_SECONDS:
                logger.warning(
                    f"APPEAL_GEN_DIAG slow heartbeat drain: {label} beat took "
                    f"{downstream:.1f}s to be consumed (socket write / "
                    f"per-beat work), so the frame reached the client that "
                    f"much later than it was produced"
                )
            continue
        except Exception:
            # ``task`` finished by raising. Stop emitting keep-alives; the
            # caller observes the exception when it does ``await task``.
            # (CancelledError is a BaseException and intentionally propagates
            # out so client-disconnect teardown is not swallowed.)
            return
        # ``task`` completed successfully within the interval.
        return


# In-flight fire-and-forget background threads. Tracked so tests can wait for
# outstanding background DB work to drain between tests: a leaked thread doing
# sqlite writes can hold a table lock that breaks the next test's fixture load
# (a flaky "database table is locked" under the parallel integration suite). See
# join_fire_and_forget_threads and the autouse drain fixture in tests/conftest.py.
_fire_and_forget_threads: "set[threading.Thread]" = set()
_fire_and_forget_threads_lock = threading.Lock()


def _context_for_background_thread() -> contextvars.Context:
    """A copy of the caller's context (the ML purpose, the spend channel, log
    tags) without asgiref's record of the thread the caller's sync code runs on.

    With that record, the background thread's ORM calls run on the caller's
    thread and leave it pointing at the background event loop. The caller's
    next ``async_to_sync`` is then handed to that loop, and waits forever if
    the background work ends first. Once the caller has returned, the same ORM
    calls raise "CurrentThreadExecutor already quit or is broken" instead.
    """
    callers_alone = (SyncToAsync.thread_sensitive_context, SyncToAsync.deadlock_context)
    context = contextvars.Context()
    for var, value in contextvars.copy_context().items():
        if var not in callers_alone:
            context.run(var.set, value)
    # An asgiref Local, not a ContextVar, so it is cleared inside the copy.
    context.run(setattr, AsyncToSync.executors, "current", None)
    return context


async def fire_and_forget_in_new_threadpool(task: Coroutine) -> None:
    """
    Runs an asynchronous coroutine in a separate thread with its own event loop.

    The coroutine is executed in a fire-and-forget manner; any exceptions are logged,
    and the function does not wait for completion or return a result.

    The spawned thread is registered in a module-level set so callers and tests
    can wait for outstanding background work via ``join_fire_and_forget_threads``.
    """

    # The coroutine's name, not its repr: "<coroutine object _generate_under
    # at 0x77c6...>" says less than "_generate_under".
    label = getattr(task, "__qualname__", None) or repr(task)

    def run_async_task() -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(task)
        except Exception as e:
            logger.opt(exception=True).warning(
                f"Exception in fire_and_forget task {label}: {e}"
            )
        finally:
            # Return this thread's DB checkouts before it dies (mirrors
            # run_in_registered_daemon_thread): a task that touched the ORM
            # here never went through a request cycle, so nothing else ever
            # closes these connections -- the pooled-connection starvation
            # failure mode.
            try:
                from django.db import close_old_connections

                close_old_connections()
            except Exception:
                logger.opt(exception=True).warning(
                    "Failed to close DB connections in fire_and_forget thread"
                )
            loop.close()
            with _fire_and_forget_threads_lock:
                _fire_and_forget_threads.discard(threading.current_thread())
            logger.debug(f"fire_and_forget task {label} finished")

    # Create and start a thread that will run the task in its own loop
    # The new thread keeps the caller's context: the ML purpose and the
    # spend channel.
    thread = threading.Thread(
        target=_context_for_background_thread().run, args=(run_async_task,)
    )
    thread.daemon = True  # Thread will exit when main thread exits
    with _fire_and_forget_threads_lock:
        _fire_and_forget_threads.add(thread)
    thread.start()
    logger.debug(f"fire_and_forget task {label} started")
    return


def run_in_registered_daemon_thread(
    fn: Callable[..., Any], *args: Any, **kwargs: Any
) -> None:
    """Run a SYNCHRONOUS ``fn(*args, **kwargs)`` in a fire-and-forget daemon
    thread, registered so tests can drain it via join_fire_and_forget_threads.

    Sync sibling of ``fire_and_forget_in_new_threadpool``: use it when the work
    is a blocking sync callable (e.g. a heavy generation) launched from a sync
    request path that must not block on it. Exceptions are logged, not raised.

    Closes this thread's DB connections on the way out. A thread that touches
    the ORM outside the request cycle never returns its checkout otherwise --
    the connection-starvation failure mode Prod's DATABASES comment describes,
    and the reason site_banner_refresh does the same in a finally. The Ray actor
    path gets this for free from channels' database_sync_to_async; this is the
    equivalent for the in-process fallback.
    """

    def run() -> None:
        from django.db import close_old_connections

        try:
            fn(*args, **kwargs)
        except Exception as e:
            logger.opt(exception=True).warning(
                f"Exception in registered daemon thread {fn}: {e}"
            )
        finally:
            try:
                close_old_connections()
            except Exception:
                logger.opt(exception=True).warning(
                    "Failed to close DB connections in registered daemon thread"
                )
            with _fire_and_forget_threads_lock:
                _fire_and_forget_threads.discard(threading.current_thread())

    thread = threading.Thread(target=run)
    thread.daemon = True
    with _fire_and_forget_threads_lock:
        _fire_and_forget_threads.add(thread)
    thread.start()


def join_fire_and_forget_threads(timeout: Optional[float] = None) -> None:
    """Wait for outstanding fire-and-forget background threads to finish.

    Intended mainly for tests: background DB work spawned by one test must not
    leak into the next, where it can hold a sqlite table lock during fixture
    loading. ``timeout`` is applied per thread (None waits indefinitely).
    """
    with _fire_and_forget_threads_lock:
        threads = list(_fire_and_forget_threads)
    for thread in threads:
        thread.join(timeout)


def _log_fanout_task_error(e: Exception, where: str) -> None:
    """Log one failed task from a model fan-out.

    The tasks these fan-outs run are ML backend calls, whose expected failure
    modes (backend down, unreachable, timed out, HTTP error) deserve a single
    classified line -- a stack trace of aiohttp/asyncio plumbing buries the
    cause. ProviderUnavailable is one of those modes already classified, and
    its cause was logged where it began (a WARNING per failed attempt, one
    line when a refusal, park or cooldown started, debug for a skip); the
    live chat race raises it for every outage and skip, so it is logged here
    at debug, or it would repeat on every call for the whole outage.
    Unexpected exceptions keep the full traceback.
    """
    # Imported here to avoid a utils <-> ml.ml_models import cycle
    # (ml_models imports from utils at module load).
    from fighthealthinsurance.ml.ml_models import (
        MODEL_TRANSPORT_ERRORS,
        ProviderUnavailable,
        describe_model_error,
    )

    if isinstance(e, ProviderUnavailable):
        logger.debug(f"Task failed in {where} -- {describe_model_error(e)}")
    elif isinstance(e, MODEL_TRANSPORT_ERRORS):
        logger.warning(f"Task failed in {where} -- {describe_model_error(e)}")
    else:
        logger.opt(exception=True).warning(f"Task error in {where}: {e}")


def _extended_wait_cap() -> float:
    """Upper bound (seconds) on the overtime window of best_within_timelimit."""
    try:
        return float(os.environ.get("FHI_ML_EXTENDED_WAIT", "300"))
    except ValueError:
        return 300.0


def default_extended_timeout(timeout: float) -> float:
    """The overtime window best_within_timelimit uses when none is passed.

    Public so a caller setting its own deadline above the window it is
    buying can read this number rather than retype the expression.
    """
    return min(max(timeout * 2, 60.0), _extended_wait_cap())


# Strong references to fire-and-forget cancellation tasks: a bare
# asyncio.create_task result can be garbage-collected before it runs (RUF006),
# which would let the stragglers it exists to cancel survive.
_cleanup_tasks: set = set()


def _spawn_cancellation(tasks_to_cancel: List) -> None:
    """Fire-and-forget cancel_tasks() with a strong reference until done."""
    if not tasks_to_cancel:
        return
    task = asyncio.create_task(cancel_tasks(tasks_to_cancel))
    _cleanup_tasks.add(task)
    task.add_done_callback(_cleanup_tasks.discard)


async def best_within_timelimit(
    tasks: Sequence[Awaitable[T]],
    score_fn: Callable[[T, Awaitable[T]], float],
    timeout: float,
    extended_timeout: Optional[float] = None,
) -> Optional[T]:
    """
    Runs a list of async tasks concurrently.
    Returns the best result (per score_fn) that completes before timeout.
    If nothing usable completed in time, keeps waiting up to
    ``extended_timeout`` extra seconds and takes the first usable result to
    arrive. Ignores late results; every still-pending task is cancelled on
    every exit path.

    Results scored ``-inf`` are treated as INVALID (like falsy results): they
    are never returned, even if they are the only thing that completed.
    Scorers rely on this to hard-reject candidates (e.g. a chat reply that
    just repeats the previous reply) so a bad-but-fast result can't win by
    default.

    Args:
        tasks: List of awaitable tasks that return results of type T
        score_fn: Function to score each result (higher is better), takes both the result and its awaitable
        timeout: Maximum time to wait (seconds)
        extended_timeout: Overtime window after ``timeout`` for slow stragglers.
            Defaults to min(max(2*timeout, 60), $FHI_ML_EXTENDED_WAIT [300]).
            Pass 0 for a strict single-window wait.

    Returns:
        The best result according to score_fn, or None if nothing usable
        completes within timeout + extended_timeout.
    """
    best_and_second = await best_two_within_timelimit(
        tasks, score_fn, timeout, extended_timeout
    )
    return best_and_second.best


class BestTwo(NamedTuple, Generic[T]):
    """Result of :func:`best_two_within_timelimit`.

    Field order keeps ``result[0]`` == the best result (the shape callers
    indexed before scores were added). Scores are the ``score_fn`` values
    the selection used; tasks are the ORIGINAL awaitables from ``tasks``
    (not the internal wrappers), so callers can map a winner back to
    whatever they keyed their calls by (the chat layer maps them to model
    labels for debugging and close-tie detection). Score/task fields are
    ``-inf``/None when the corresponding result slot is None.
    """

    best: Optional[T]
    runner_up: Optional[T]
    best_score: float
    runner_up_score: float
    best_task: Optional[Awaitable[T]]
    runner_up_task: Optional[Awaitable[T]]


# How a staged race (best_two_within_timelimit with held-back tasks) started
# them. immediate: with the others, as an unstaged race does. after_delay:
# when the delay passed with no usable result (or with the check on one still
# running). early: before the delay, because every other task had finished
# with none. after_check: before the delay, because the race's check did not
# pass the first usable result. skipped: never, because a usable result came
# first (and passed the check, when there is one). With reserved tasks, a
# check's verdict can also start some of the held-back tasks and not others:
# after_check then means it started at least one, skipped that it started
# none.
STAGE_IMMEDIATE = "immediate"
STAGE_AFTER_DELAY = "after_delay"
STAGE_EARLY = "early"
STAGE_AFTER_CHECK = "after_check"
STAGE_SKIPPED = "skipped"
STAGE_OUTCOMES = (
    STAGE_IMMEDIATE,
    STAGE_AFTER_DELAY,
    STAGE_EARLY,
    STAGE_AFTER_CHECK,
    STAGE_SKIPPED,
)


@dataclass
class StagedStart:
    """What a staged best_two_within_timelimit race did with its held-back
    tasks, filled in by the race.

    ``outcome`` is one of STAGE_OUTCOMES. ``started_after`` is how many
    seconds into the race the held-back tasks started (None when they never
    did). ``skipped`` lists the held-back awaitables that never started;
    their coroutines have been closed without being awaited.
    ``check_passed`` is what the race's check said about the first usable
    result: True or False, or None when no check finished in the stage
    window (none was given, nothing usable arrived, or the delay ran out
    first). ``checked`` is the awaitable whose result was checked (None when
    no check started). ``demoted`` says a check that did not pass demoted
    that result (see best_two_within_timelimit's ``demote_failed``), and
    ``best_demoted`` that the race still returned it, or a result equal to
    it, as the best.
    """

    outcome: str = ""
    started_after: Optional[float] = None
    skipped: List[Awaitable[Any]] = field(default_factory=list)
    check_passed: Optional[bool] = None
    checked: Optional[Awaitable[Any]] = None
    demoted: bool = False
    best_demoted: bool = False


@dataclass(frozen=True)
class CheckVerdict:
    """What a staged race's check says about the first usable result.

    ``passed`` is whether the result is good as it is: it decides the
    demotion (see best_two_within_timelimit's ``demote_failed``). ``start``
    names the held-back tasks to start now; the others never start. None
    means the default: none when it passed, every held-back task but the
    reserved ones when it did not. A check that returns a plain bool gets
    that default.
    """

    passed: bool
    start: Optional[Collection[Awaitable[Any]]] = None


# How far below the best held-back result (or the held-back base score) a
# demoted result ranks: one point, on scores in the thousands.
DEMOTION_MARGIN = 1.0


def _close_unstarted(awaitables: Sequence[Awaitable[Any]]) -> None:
    """Close coroutines that will never be awaited, so they are released
    quietly instead of warning "never awaited" when collected."""
    for awaitable in awaitables:
        close = getattr(awaitable, "close", None)
        if callable(close):
            try:
                close()
            except Exception as e:
                logger.debug(f"Could not close a held-back task: {type(e).__name__}")


def _as_verdict(value: Any) -> CheckVerdict:
    """A check's answer as a CheckVerdict: a verdict as it is, anything
    else passed only when it is True."""
    if isinstance(value, CheckVerdict):
        return value
    return CheckVerdict(passed=value is True)


def _start_check(
    check: Callable[[T, Awaitable[T]], Awaitable[Any]],
    result: T,
    original: Awaitable[T],
) -> "asyncio.Task[CheckVerdict]":
    """Run a staged race's check on one result as its own task."""

    async def run() -> CheckVerdict:
        return _as_verdict(await check(result, original))

    return asyncio.create_task(run())


def _wants_demotion(demote_failed: Callable[[], bool]) -> bool:
    """Whether the caller wants a result whose check did not pass demoted.
    A callable that raises is a no."""
    try:
        return demote_failed() is True
    except Exception as e:
        logger.warning(f"A staged race's demotion rule failed: {type(e).__name__}")
        return False


def _same_result(key: Optional[Callable[[Any], Any]], a: Any, b: Any) -> bool:
    """Whether two results count as the same for demotion: the same
    ``key``, or equal without one or when the key raises."""
    if key is not None:
        try:
            return bool(key(a) == key(b))
        except Exception as e:
            logger.warning(f"A staged race's demotion key failed: {type(e).__name__}")
    return bool(a == b)


def _replaces(replaces_demoted: Optional[Callable[[Any], bool]], result: Any) -> bool:
    """Whether a held-back result can take a demoted result's place. A
    rule that raises is a no, so the demoted result keeps its score."""
    if replaces_demoted is None:
        return True
    try:
        return replaces_demoted(result) is True
    except Exception as e:
        logger.warning(f"A staged race's replacement rule failed: {type(e).__name__}")
        return False


def _check_verdict(check_task: "asyncio.Task[CheckVerdict]") -> CheckVerdict:
    """A finished check's verdict. A check that raised or was cancelled did
    not pass, and starts the default set."""
    if check_task.cancelled():
        return CheckVerdict(passed=False)
    error = check_task.exception()
    if error is not None:
        logger.warning(f"A staged race's check failed: {type(error).__name__}")
        return CheckVerdict(passed=False)
    return check_task.result()


async def best_two_within_timelimit(
    tasks: Sequence[Awaitable[T]],
    score_fn: Callable[[T, Awaitable[T]], float],
    timeout: float,
    extended_timeout: Optional[float] = None,
    *,
    deferred: Optional[Collection[Awaitable[T]]] = None,
    defer_seconds: float = 0.0,
    stage: Optional[StagedStart] = None,
    check: Optional[Callable[[T, Awaitable[T]], Awaitable[Any]]] = None,
    demote_failed: Optional[Callable[[], bool]] = None,
    held_base: Optional[float] = None,
    demote_key: Optional[Callable[[T], Any]] = None,
    replaces_demoted: Optional[Callable[[T], bool]] = None,
    reserved: Optional[Collection[Awaitable[T]]] = None,
) -> "BestTwo[T]":
    """
    Like :func:`best_within_timelimit`, but also returns the runner-up,
    both results' scores, and the originating tasks (see :class:`BestTwo`).

    ``runner_up`` is the highest-scored usable result that DIFFERS (by
    ``!=``) from the best (None when no such result completed). Equal-valued
    results are skipped for the runner-up slot: several backends often serve
    the same model and return identical answers, and an identical
    "runner-up" is useless to every conceivable caller. The chat interface
    uses the runner-up (with the scores, to judge how closely tied the two
    answers are) to offer an occasional side-by-side alternate answer; every
    other caller goes through ``best_within_timelimit`` and ignores it.

    Semantics shared with best_within_timelimit: falsy results and results
    scored ``-inf`` are invalid and never returned; the overtime window
    stops at the first usable result; pending tasks are cancelled on every
    exit path, including caller cancellation.

    Staged start: the tasks listed in ``deferred`` (a subset of ``tasks``)
    are held back for up to ``defer_seconds`` while the others run, and each
    result is scored as it arrives. The held-back tasks start as soon as the
    delay passes with nothing usable, or at once when every other task has
    finished with nothing usable. When a usable result arrives first they
    never start, and their coroutines are closed unawaited. Both windows are
    still measured from the start of the race (the delay is capped at
    ``timeout``), so a staged race never runs longer than an unstaged one.
    ``stage``, when given, is filled in with what happened. With no
    ``deferred`` tasks, a delay of 0, or nothing else to start first, every
    task starts at once, exactly as an unstaged race.

    Checked staged start: with ``check`` (an async callable given a result
    and its task), the first usable result of the stage window is checked
    before the held-back tasks are skipped. They are skipped only when the
    check returns True. When it returns anything else or raises, they start
    at once. The check runs inside the stage window: when the delay passes
    first, it is cancelled and the held-back tasks start. Only one result is
    checked per race. Without held-back tasks the check is never called.
    The check may instead return a CheckVerdict, which says whether the
    result passed and may name the held-back tasks to start.

    Reserved tasks (``reserved``, held back like ``deferred`` ones) start
    only when a check's verdict names them: never when the delay passes,
    never when every other task finished with nothing usable, and never in
    a race with no stage window. Those that never start are closed and
    listed in ``stage.skipped``.

    Demotion after a failed check: when the check finishes without passing
    and ``demote_failed()`` (asked once, then) returns True, the checked
    result is demoted, so the held-back tasks it started can win. From then
    on, whenever the best two are chosen, the checked result and any result
    equal to it rank DEMOTION_MARGIN below the best usable held-back result,
    or below ``held_base`` while none has arrived (with no ``held_base``,
    their own score stands until one arrives), when that is lower than their
    own score. A demoted result is never the runner-up. Every other result
    keeps its score, and a demoted result stays usable, so it is still
    returned when nothing else is. ``stage`` records the demotion.

    ``demote_key`` says which results count as equal to the checked one
    (the same ``demote_key(result)``; without it, ``==``), so a result that
    differs only in what the caller does not show is demoted with it.
    ``replaces_demoted`` says which held-back results can take a demoted
    result's place: only those set the score it ranks below (without it,
    every usable one does), and the others rank below the demoted result.
    A held-back result the caller could not deliver then cannot push a
    demoted result, the only deliverable one, below it, nor beat it.
    """
    # Should not happen :)
    if not tasks:
        return BestTwo(None, None, float("-inf"), float("-inf"), None, None)

    if extended_timeout is None:
        extended_timeout = default_extended_timeout(timeout)

    wait_started = time.monotonic()
    loop = asyncio.get_running_loop()
    race_started = loop.time()

    reserved_ids = {id(task) for task in reserved} if reserved else set()
    deferred_ids = {id(task) for task in deferred} if deferred else set()
    deferred_ids |= reserved_ids
    held: List[Awaitable[T]] = []
    if defer_seconds > 0 and deferred_ids:
        held = [task for task in tasks if id(task) in deferred_ids]
        if len(held) == len(tasks):
            # Nothing else to start first: hold nothing back.
            held = []
    held_ids = {id(task) for task in held}
    # Reserved tasks with no stage window to be named in: never started.
    never = [
        task for task in tasks if id(task) in reserved_ids and id(task) not in held_ids
    ]
    if never:
        _close_unstarted(never)
    if stage is not None:
        stage.outcome = STAGE_IMMEDIATE
        stage.skipped = list(never)
    # The check on the stage window's first usable result, when one runs,
    # and that result.
    check_task: Optional["asyncio.Task[CheckVerdict]"] = None
    checked_result: Optional[T] = None
    # Set once a check that did not pass demoted its result.
    demoted_result: Optional[T] = None

    # Create task objects with Future results and wrap them
    original_to_task: Dict[asyncio.Task[T], Awaitable[T]] = {}
    wrapped_tasks: List[asyncio.Task[T]] = []
    # Fan-out position of each original task. asyncio.wait hands back an
    # UNORDERED set, so without this an exact score tie was resolved by set
    # iteration order -- and exact ties are the normal case (the router lists
    # the primary backend twice with identical base scores). Which answer got
    # delivered vs. shown as a throwaway alternate then flipped between runs
    # of the same conversation, making the preference metric and the
    # picked-model debug output irreproducible.
    task_order: Dict[int, int] = {}

    def _start(task: Awaitable[T]) -> asyncio.Task[T]:
        # Cast the awaitable to a coroutine to satisfy mypy
        coroutine: Coroutine[Any, Any, T] = cast(Coroutine[Any, Any, T], task)
        wrapped: asyncio.Task[T] = asyncio.create_task(coroutine)
        wrapped_tasks.append(wrapped)
        original_to_task[wrapped] = task
        return wrapped

    for position, task in enumerate(tasks):
        task_order[id(task)] = position
        if id(task) not in held_ids and id(task) not in reserved_ids:
            _start(task)

    best_result_option: Optional[T] = None
    best_score = float("-inf")  # Start with negative infinity for comparison
    best_original: Optional[Awaitable[T]] = None
    second_result_option: Optional[T] = None
    second_score = float("-inf")
    second_original: Optional[Awaitable[T]] = None
    # Every usable result so far as (fan-out position, result, score,
    # original task). Each task is scored exactly once, when it finishes;
    # the best two are then chosen over all of these in fan-out order, so
    # exact ties go to the earlier-listed task however the results arrived.
    usable: List[Tuple[int, T, float, Awaitable[T]]] = []

    def _is_demoted(result: T, original_task: Awaitable[T]) -> bool:
        return (
            demoted_result is not None
            and id(original_task) not in held_ids
            and _same_result(demote_key, result, demoted_result)
        )

    def _demotion_ceiling() -> Optional[float]:
        # The score a demoted result must rank below: the best held-back
        # result's that can replace it, or the held-back base while none
        # has arrived.
        held_scores = [
            score
            for _p, result, score, original in usable
            if id(original) in held_ids and _replaces(replaces_demoted, result)
        ]
        return max(held_scores) if held_scores else held_base

    def _select() -> None:
        nonlocal best_result_option, best_score, best_original
        nonlocal second_result_option, second_score, second_original
        best_result_option, best_score, best_original = None, float("-inf"), None
        second_result_option, second_score, second_original = (
            None,
            float("-inf"),
            None,
        )
        best_is_demoted = False
        ceiling = _demotion_ceiling() if demoted_result is not None else None
        # While a result is demoted, a held-back result that cannot take its
        # place ranks below it too: otherwise one the caller could not
        # deliver would win on its own score over the one it could.
        floor: Optional[float] = None
        if demoted_result is not None and replaces_demoted is not None:
            demoted_scores = [
                min(score, ceiling - DEMOTION_MARGIN) if ceiling is not None else score
                for _p, result, score, original in usable
                if _is_demoted(result, original)
            ]
            if demoted_scores:
                floor = max(demoted_scores)
        for _position, result, score, original_task in sorted(
            usable, key=lambda u: u[0]
        ):
            demoted = _is_demoted(result, original_task)
            if demoted and ceiling is not None:
                score = min(score, ceiling - DEMOTION_MARGIN)
            elif (
                floor is not None
                and id(original_task) in held_ids
                and not _replaces(replaces_demoted, result)
            ):
                score = min(score, floor - DEMOTION_MARGIN)
            if score > best_score or not best_result_option:
                # Demote the old best into the runner-up slot -- unless
                # the new best is equal-valued, in which case keeping the
                # old second avoids a runner-up identical to the best, or
                # the old best was demoted after a failed check.
                if (
                    best_result_option is not None
                    and best_result_option != result
                    and not best_is_demoted
                ):
                    second_score = best_score
                    second_result_option = best_result_option
                    second_original = best_original
                best_score = score
                best_result_option = result
                best_original = original_task
                best_is_demoted = demoted
            elif (
                result != best_result_option
                and not demoted
                and (score > second_score or not second_result_option)
            ):
                second_score = score
                second_result_option = result
                second_original = original_task
        if stage is not None:
            stage.best_demoted = best_is_demoted

    def _score_done(done_tasks: Set[asyncio.Task[T]]) -> None:
        # Deterministic order: earlier-listed tasks win exact score ties.
        for task in sorted(
            done_tasks,
            key=lambda t: task_order.get(id(original_to_task[t]), 0),
        ):
            try:
                result = task.result()
                original_task = original_to_task[task]
                score = score_fn(result, original_task)
                # A falsy result is never returned to callers (the truthiness
                # gates below treat it as a failure), so it must not occupy
                # the best slot and block a later truthy result.
                if not result:
                    continue
                # -inf means the scorer hard-rejected the result (invalid /
                # must never be delivered). Before this check a truthy
                # -inf-scored result could still win via the "nothing better
                # yet" fallback below -- which let a repeated chat reply
                # through no matter how it was scored.
                if score == float("-inf"):
                    continue
                usable.append(
                    (task_order.get(id(original_task), 0), result, score, original_task)
                )
            except Exception as e:
                _log_fanout_task_error(e, "best_two_within_timelimit")
        _select()

    try:
        if held:
            # Stage window: only the tasks started above run. Score each as
            # it finishes, and decide when (or whether) the held-back ones
            # start.
            pending: Set[asyncio.Task[T]] = set(wrapped_tasks)
            defer_deadline = race_started + min(defer_seconds, timeout)
            outcome = ""
            verdict: Optional[CheckVerdict] = None
            while not outcome:
                # A verdict counts only inside the stage window: one that
                # finished after the delay ran out (the loop resumed late)
                # is ignored, and the held-back tasks start as after a delay.
                if (
                    check_task is not None
                    and check_task.done()
                    and loop.time() <= defer_deadline
                ):
                    verdict = _check_verdict(check_task)
                    passed = verdict.passed
                    if stage is not None:
                        stage.check_passed = passed
                    if (
                        not passed
                        and demote_failed is not None
                        and _wants_demotion(demote_failed)
                    ):
                        demoted_result = checked_result
                        if stage is not None:
                            stage.demoted = True
                        _select()
                    outcome = STAGE_SKIPPED if passed else STAGE_AFTER_CHECK
                elif best_result_option and check is None:
                    outcome = STAGE_SKIPPED
                elif best_result_option and check is not None and check_task is None:
                    # best_original is set together with best_result_option.
                    checked_result = best_result_option
                    if stage is not None:
                        stage.checked = best_original
                    check_task = _start_check(
                        check,
                        best_result_option,
                        cast(Awaitable[T], best_original),
                    )
                elif not best_result_option and not pending:
                    outcome = STAGE_EARLY
                else:
                    remaining = defer_deadline - loop.time()
                    if remaining <= 0:
                        outcome = STAGE_AFTER_DELAY
                    else:
                        waiting: Set[Any] = set(pending)
                        if check_task is not None:
                            waiting.add(check_task)
                        done_any, _ = await asyncio.wait(
                            waiting,
                            timeout=remaining,
                            return_when=asyncio.FIRST_COMPLETED,
                        )
                        finished = {
                            cast(asyncio.Task[T], t)
                            for t in done_any
                            if t is not check_task
                        }
                        pending -= finished
                        _score_done(finished)
            if check_task is not None and not check_task.done():
                # The delay ran out while the check was still running: its
                # answer can no longer change anything.
                check_task.cancel()
            to_start, held = held, []
            if verdict is not None and verdict.start is not None:
                named = {id(task) for task in verdict.start}
                starting = [task for task in to_start if id(task) in named]
            elif outcome == STAGE_SKIPPED:
                starting = []
            else:
                starting = [task for task in to_start if id(task) not in reserved_ids]
            if verdict is not None:
                # A pass that starts only reserved tasks (the crucial
                # side-by-side) still skipped every held-back one.
                ordinary = [t for t in starting if id(t) not in reserved_ids]
                if verdict.passed and not ordinary:
                    outcome = STAGE_SKIPPED
                else:
                    outcome = STAGE_AFTER_CHECK if starting else STAGE_SKIPPED
            starting_ids = {id(task) for task in starting}
            not_started = [task for task in to_start if id(task) not in starting_ids]
            _close_unstarted(not_started)
            for task in starting:
                pending.add(_start(task))
            if stage is not None:
                stage.outcome = outcome
                stage.skipped = list(never) + not_started
                if starting:
                    stage.started_after = loop.time() - race_started
            # Main window, measured from the start of the race: wait for
            # everything still running (or the timeout), take the best.
            if pending:
                done, pending = await asyncio.wait(
                    pending,
                    timeout=max(0.0, race_started + timeout - loop.time()),
                    return_when=asyncio.ALL_COMPLETED,
                )
                _score_done(done)
        else:
            # Main window: wait for everything (or the timeout), take the best.
            done, pending = await asyncio.wait(
                wrapped_tasks, timeout=timeout, return_when=asyncio.ALL_COMPLETED
            )
            _score_done(done)
        if best_result_option:
            _spawn_cancellation(list(pending))
            return BestTwo(
                best_result_option,
                second_result_option,
                best_score,
                second_score,
                best_original,
                second_original,
            )

        # Overtime window: bounded, first usable result wins. This keeps
        # slow-but-eventually-successful backends useful without the old
        # unbounded ((timeout + 1) * 20) tail, and a falsy first completion no
        # longer aborts the wait while other tasks are still running.
        deadline = loop.time() + extended_timeout
        while pending:
            remaining = deadline - loop.time()
            if remaining <= 0:
                break
            done, pending = await asyncio.wait(
                pending, timeout=remaining, return_when=asyncio.FIRST_COMPLETED
            )
            _score_done(done)
            if best_result_option:
                break
    except asyncio.CancelledError:
        # The CALLER was cancelled (e.g. the chat turn budget expired).
        # asyncio.wait never cancels its children, so without this the
        # fan-out tasks would survive the cancellation and keep burning
        # backend capacity until their own per-call timeouts.
        _spawn_cancellation([t for t in wrapped_tasks if not t.done()])
        raise
    finally:
        if check_task is not None and not check_task.done():
            check_task.cancel()
        if held:
            # Left during the stage window (the caller was cancelled, say):
            # the held-back tasks never started and now never will.
            _close_unstarted(held)
            if stage is not None:
                stage.outcome = STAGE_SKIPPED
                stage.skipped = list(never) + list(held)

    if pending:
        _spawn_cancellation(list(pending))
    if best_result_option:
        return BestTwo(
            best_result_option,
            second_result_option,
            best_score,
            second_score,
            best_original,
            second_original,
        )
    # Report the ACTUAL elapsed wait, not just the configured window: every
    # task failing instantly (no backends configured, connection refused)
    # exits this function in milliseconds, and a message claiming we waited
    # "30s + 60s overtime" sends triage hunting for a timeout that never
    # happened instead of for the immediate failure.
    logger.warning(
        f"best_two_within_timelimit: no usable result from {len(tasks)} tasks "
        f"after {time.monotonic() - wait_started:.1f}s "
        f"(budget {timeout}s + {extended_timeout}s overtime)"
    )
    return BestTwo(None, None, float("-inf"), float("-inf"), None, None)


# Possible future TODO: Add a grace period after required to finish some optional tasks
async def execute_critical_optional_fireandforget(
    required: Sequence[Coroutine[Any, Any, T]],
    optional: Sequence[Coroutine[Any, Any, T]],
    fire_and_forget: Optional[Sequence[Coroutine]] = None,
    done_record: Optional[T] = None,
    timeout: Optional[int] = None,
    max_extra_time_for_optional: int = 2,
) -> AsyncIterator[T]:
    """
    Runs required, optional, and fire-and-forget coroutines concurrently, yielding results as they complete.

    Starts all tasks at once: required tasks are awaited and must complete, optional tasks run concurrently and are canceled after required tasks finish or timeout, and fire-and-forget tasks are dispatched in background threads. Yields results from required and optional tasks as they finish. Optionally yields a final record when done.

    Args:
        required: Coroutines that must complete before optional tasks are canceled.
        optional: Coroutines that may be canceled if not finished after required tasks complete.
        fire_and_forget: Coroutines to run in background threads without blocking.
        done_record: Optional value to yield after all processing is complete.
        timeout: Maximum time in seconds to wait for required tasks before canceling optional tasks.
        max_extra_time_for_optional: Maximum additional seconds to wait for optional tasks after required tasks finish.

    Yields:
        Results from required and optional tasks as they complete, and optionally the done_record.
    """
    fire_and_forget = fire_and_forget or []

    # Start fire and forget tasks
    for fftask in fire_and_forget:
        await fire_and_forget_in_new_threadpool(fftask)
    if fire_and_forget:
        logger.debug(f"Launched {len(fire_and_forget)} fire-and-forget tasks")

    # We create both sets of tasks at the same time since they're mostly independent and having
    # the optional ones running at the same time gives us a chance to get more done.

    required_tasks: List[asyncio.Task[T]] = [asyncio.create_task(t) for t in required]
    optional_tasks: List[asyncio.Task[T]] = [asyncio.create_task(t) for t in optional]

    async def _mark_task(task: asyncio.Task[T], is_required: bool) -> tuple[bool, T]:
        return (is_required, await task)

    all_tasks: List[asyncio.Task[tuple[bool, T]]] = [
        asyncio.create_task(_mark_task(t, True)) for t in required_tasks
    ] + [asyncio.create_task(_mark_task(t, False)) for t in optional_tasks]

    required_tasks_finished = 0
    time_started = time.time()
    # First, execute required tasks (or until timeout)
    try:
        for marked_task in asyncio.as_completed(all_tasks, timeout=timeout):
            is_required, result = await marked_task
            if is_required:
                required_tasks_finished += 1
            # Yield each result immediately for streaming
            yield result
            if required_tasks_finished >= len(required):
                logger.debug("All done with required tasks")
                break
    except asyncio.TimeoutError as e:
        logger.opt(exception=True).error(f"Timed out waiting for required tasks?")
    except Exception as e:
        logger.opt(exception=True).error(f"Error executing required tasks {e}")
    except BaseException:
        # The consumer stopped (cancelled or closed): stop what we started.
        for owned in (*all_tasks, *required_tasks, *optional_tasks):
            owned.cancel()
        raise

    if timeout is None:
        logger.debug("No timeout set, so all tasks should be done")
        if done_record:
            yield done_record
        return
    try:
        time_core_finished = time.time()
        time_remaining_before_timeout: int = int(
            timeout - (time_core_finished - time_started) - 1
        )
        remaining_seconds: int = max(
            0,
            min(
                max_extra_time_for_optional,
                time_remaining_before_timeout,
            ),
        )
        logger.debug(
            f"Waiting for optional tasks to finish for {remaining_seconds} seconds"
        )
        # Wait for optional tasks to finish with a timeout
        for task in asyncio.as_completed(optional_tasks, timeout=remaining_seconds):
            optional_result: T = await task
            # Yield each result immediately for streaming
            yield optional_result
    except asyncio.TimeoutError as e:
        logger.debug("Timed out waiting for optional tasks")
    except asyncio.exceptions.CancelledError:
        logger.debug("Cancelled waiting for optional tasks")
    finally:
        asyncio.create_task(cancel_tasks(optional_tasks))

    if done_record:
        yield done_record


def generate_random_filename_with_extension(original_filename: str) -> str:
    """Generate a random short filename with the same extension as the original."""
    _, ext = os.path.splitext(original_filename)
    rand_str = "".join(random.choices(string.ascii_lowercase + string.digits, k=8))
    return rand_str + ext


def generate_random_unsupported_filename() -> str:
    """Generate a random short filename with .unsupported extension."""
    rand_str = "".join(random.choices(string.ascii_lowercase + string.digits, k=8))
    return rand_str + ".unsupported"


# pandoc reads a .txt or .md file with its markdown reader. Several of that
# reader's default extensions carry markup straight into the LaTeX/PDF writer
# as code instead of rendering it as characters: raw_tex (backslash commands
# such as \input), raw_attribute (```{=latex} blocks), the three tex_math_*
# extensions ($...$, \(...\), \[...\], whose contents pandoc hands to the engine
# verbatim), latex_macros (\newcommand), raw_html (HTML tags, including ones
# that point an HTML engine at a local file), and yaml_metadata_block (a YAML
# header whose header-includes land in the LaTeX preamble). smart stays on: it
# only turns straight quotes, dashes and ellipses into typographic characters.
# Naming the reader with those extensions subtracted is the first half of the
# guarantee that the characters a letter author typed reach the PDF as those
# characters; the Lua filter below is the second half. Every name here exists
# in the pandoc each image installs: 2.17 in the web and Temporal images (Debian
# bookworm) and 2.9 in the Ray image (Ubuntu 22.04).
_PANDOC_TEXT_READER = (
    "markdown"
    "-raw_tex"
    "-raw_attribute"
    "-tex_math_dollars"
    "-tex_math_single_backslash"
    "-tex_math_double_backslash"
    "-latex_macros"
    "-raw_html"
    "-yaml_metadata_block"
)


# Lua filter that runs after the reader and keeps only an allowlist of plain
# document structure, turning every other element into the characters it holds;
# see the file for details.
_PANDOC_PLAIN_TEXT_FILTER = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "pandoc_plain_text.lua"
)


def pandoc_reader_for(input_path: str) -> str:
    """Name the pandoc input format for a file so that user text renders as
    plain text. HTML files (the cover page) use pandoc's html reader with
    raw_html turned on: tags it does not convert, an <iframe> among them, are
    then kept as raw HTML, which the plain-text filter drops, rather than
    having their src fetched while the cover is read. Everything else uses the
    markdown reader with the raw-TeX, math, HTML and metadata extensions turned
    off. Callers pass .txt, .md or .html files, so any other extension is read
    as markdown text too."""
    lower = input_path.lower()
    if lower.endswith(".html") or lower.endswith(".htm"):
        return "html+raw_html"
    return _PANDOC_TEXT_READER


def pandoc_convert_command(input_path: str) -> list[str]:
    """Build the pandoc command that renders one input file to
    ``<input_path>.pdf``. The input format is named explicitly (see
    pandoc_reader_for), and the plain-text Lua filter keeps only an allowlist
    of plain document structure and turns everything else into the characters
    it holds, whatever reader built the document. Every option here is one the
    Ray image's pandoc 2.9 accepts."""
    return [
        "pandoc",
        f"--from={pandoc_reader_for(input_path)}",
        f"--lua-filter={_PANDOC_PLAIN_TEXT_FILTER}",
        "--wrap=auto",
        input_path,
        f"-o{input_path}.pdf",
    ]


# The PDF engines _try_pandoc_engines tries, in order. None is pandoc's own
# default (pdflatex). tests/conftest.py probes the same list to decide whether
# the tests that render real PDFs can run on this machine.
PANDOC_PDF_ENGINES: list[str | None] = [
    None,
    "xelatex",
    "lualatex",
    "wkhtmltopdf",
    "weasyprint",
    "pdflatex",
]

# pandoc's default font has no "≥", "≤", "μ" or "☐". pdflatex stops at one, but
# xelatex and lualatex leave it out and exit 0, so "BMI ≥ 35" printed as "BMI
# 35". This font has them, and Greek, Cyrillic and most other alphabets. Both
# images install it (fonts-freefont-otf); without it those two engines fail.
PANDOC_SYMBOL_FONT = "FreeSerif"


def pandoc_engine_args(engine: str | None) -> list[str]:
    """The options that make pandoc use one of PANDOC_PDF_ENGINES."""
    if engine is None:
        return []
    args = [f"--pdf-engine={engine}"]
    if engine in ("xelatex", "lualatex"):
        args += ["-V", f"mainfont={PANDOC_SYMBOL_FONT}"]
    return args


async def _try_pandoc_engines(command: list[str]):
    engines = PANDOC_PDF_ENGINES
    for engine in engines:
        try:
            await check_call(command + pandoc_engine_args(engine))
            return
        except CalledProcessError as e:
            logger.debug(f"Error with engine {engine}: {e}")
    raise Exception(f"Failed {command} with all engines {engines}")


def ai_assistants_page_enabled() -> bool:
    """The Claude/ChatGPT setup page serves only while the MCP server it describes is on."""
    return bool(getattr(settings, "MCP_SERVER_ENABLED", False))


def medicaid_eligibility_page_enabled() -> bool:
    """Whether the experimental Medicaid eligibility landing page is staged on.

    Single source of truth for the flag: the view uses it to 404 the route
    and the sitemap uses it to decide whether to advertise the URL. Two
    hand-copied ``getattr(settings, ...)`` checks could drift, which would
    either hide a live page from crawlers or advertise a 404 to them.
    """
    return bool(getattr(settings, "MEDICAID_ELIGIBILITY_PAGE_ENABLED", False))


def avoiding_the_bills_page_enabled() -> bool:
    """Whether the Avoiding the Bills insurance navigation page is live.

    The view and the chat's prompt block both ask here, so the chat never
    sends someone to a page that serves 404.
    """
    return bool(getattr(settings, "AVOIDING_THE_BILLS_PAGE_ENABLED", False))


def arena_rankings_page_enabled() -> bool:
    """Whether the public Appeal Arena rankings page is live.

    The view, the sitemap, the menu and every page that links it ask here,
    for the same reason as denial_watch_page_enabled: one flag, read in one
    place. The Arena itself (/chooser/) is not behind it.
    """
    return bool(getattr(settings, "ARENA_RANKINGS_PAGE_ENABLED", False))


def denial_watch_page_enabled() -> bool:
    """Whether the Denial Watch public-data page is live.

    The view and the sitemap both ask here, for the same reason as
    medicaid_eligibility_page_enabled: one flag, read in one place.
    """
    return bool(getattr(settings, "DENIAL_WATCH_PAGE_ENABLED", False))


def strip_internal_keys(parameters: dict) -> dict:
    """Return a copy of ``parameters`` without underscore-prefixed keys.

    Underscore-prefixed keys (``_internal_hashed_email``, and any added
    later) are the private channel for internal callers that already hold
    an authorized object and build the parameter dict themselves. Public
    entry points must pass decoded request payloads through this before
    handing them to ``AppealsBackendHelper.generate_appeals``, so a request
    body can never smuggle internal flags into the generator.
    """
    return {k: v for k, v in parameters.items() if not k.startswith("_")}


# Invisible characters that can hide or reorder text: bidirectional controls,
# zero-width spaces and joiners-of-nothing, the Mongolian vowel separator,
# interlinear annotation marks, Unicode tag characters and the supplementary
# variation selectors (which can carry hidden bytes after a visible
# character). The joiners Persian and Indic scripts need (U+200C, U+200D)
# and the emoji variation selectors (U+FE00 to U+FE0F) stay.
INVISIBLE_CONTROLS = re.compile(
    "[؜᠎​‎‏‪-‮⁠-⁤⁦-⁩" "﻿￹-￻\U000e0000-\U000e007f\U000e0100-\U000e01ef]"
)


def strip_invisible_controls(text: str) -> str:
    """``text`` without INVISIBLE_CONTROLS."""
    return INVISIBLE_CONTROLS.sub("", text)
