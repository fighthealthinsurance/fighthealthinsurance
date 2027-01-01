import asyncio
import contextlib
import contextvars
import itertools
import json
import re
import socket
import sys
import threading
import time
from abc import abstractmethod
from concurrent.futures import Future
from dataclasses import dataclass
from typing import Any, Callable, ClassVar, Iterable, List, Optional, Tuple, Union

import aiohttp
import requests
from asgiref.sync import async_to_sync, sync_to_async
from loguru import logger


def _is_verbose_logging() -> bool:
    """Check if verbose logging is enabled (DEBUG mode). Lazy import to avoid circular deps."""
    try:
        from django.conf import settings

        return settings.DEBUG
    except Exception:
        return False


# How much of a prompt or a reply a verbose DEBUG line shows. The whole text
# is one level down, at TRACE: a chat turn's system prompt alone runs to
# 20,000 characters, and dumping it on every call buried the rest of a dev
# log (the chooser's seven-minute case build was unreadable for it).
_LOG_PREVIEW_CHARS = 400


def _log_preview(text: Optional[str], limit: int = _LOG_PREVIEW_CHARS) -> str:
    """The start of ``text`` for a log line, with how much was cut."""
    text = text or ""
    if len(text) <= limit:
        return text
    return f"{text[:limit]}... [{len(text) - limit} more chars]"


# What the health sweep last reported wrong with each (endpoint, model) pair
# it probes (see _endpoint_serves): unreachable, a non-200 /models, the model
# not in the list. A problem is reported at its level once, then at DEBUG
# while it is the same problem, since the down recheck probes again every
# few minutes and the same line every few minutes said nothing new; a
# different problem, and the model being back, are reported again.
_PROBE_PROBLEM_LOGGED: dict[tuple[str, str], str] = {}


def _log_probe_problem(
    pair: tuple[str, str], kind: str, message: str, level: str = "warning"
) -> None:
    if _PROBE_PROBLEM_LOGGED.get(pair) == kind:
        logger.debug(message)
        return
    _PROBE_PROBLEM_LOGGED[pair] = kind
    getattr(logger, level)(message)


def _log_probe_ok(pair: tuple[str, str]) -> None:
    if _PROBE_PROBLEM_LOGGED.pop(pair, None) is not None:
        logger.info(f"Model '{pair[1]}' is served at {pair[0]} again")


def _served_sample(probe_model: str, served: set[str], limit: int = 8) -> list[str]:
    """A few of the models an endpoint does serve, for the not-served line:
    the ones sharing a word with the model asked for first (the name it was
    deployed under is usually among them), then the rest, alphabetically."""
    words = {w for w in re.split(r"[^a-z0-9]+", probe_model.lower()) if len(w) > 2}
    # str(): a /models listing may carry numeric ids.
    ordered = sorted(str(m) for m in served)
    related = [m for m in ordered if any(w in m.lower() for w in words)]
    return (related + [m for m in ordered if m not in related])[:limit]


from fighthealthinsurance.avoiding_bills import (
    chat_mentions_network,
    chat_prompt_block as avoiding_bills_prompt_block,
)
from fighthealthinsurance.env_utils import get_env_variable
from fighthealthinsurance.keep_your_care import (
    KEEP_YOUR_CARE_URL,
    keep_your_care_prompt_links,
)
from fighthealthinsurance.ml import llm_usage, spend
from fighthealthinsurance.ml.ml_metrics import (
    labelled_ml_calls,
    record_ml_call,
    record_ml_failure,
    record_ml_result,
)
from fighthealthinsurance.ml.response_similarity import (
    is_canned_reply,
    is_mostly_repeated,
)
from fighthealthinsurance.utils import (
    RateLimiter,
    ensure_message_alternation,
    is_real_appeal,
)
from fighthealthinsurance.context_utils import CHARS_PER_TOKEN

# Every backend setting in this module is read with get_env_variable. This
# names where such a setting can come from, for the missing-setting errors.
_SETTING_SOURCES = (
    "the process environment, or the repo's .env file on a local run "
    "(.env is never read under tests or in a deployment)"
)

# Import the appropriate async_timeout based on Python version
if sys.version_info >= (3, 11):
    from asyncio import timeout as async_timeout
else:
    from async_timeout import timeout as async_timeout

from llm_result_utils.cleaner_utils import CleanerUtils
from llm_result_utils.llm_utils import LLMResponseUtils

import urllib.parse
import urllib.request as _urllib_request


def _bounded_is_valid_url(cls, url):
    """Bounded replacement for CleanerUtils.is_valid_url.

    The upstream implementation network-validates candidate URLs with a bare
    ``urlopen`` (no timeout), so a single unresponsive host stalls the
    appeal's post-processing in ``url_fixer`` indefinitely. Same semantics,
    but with a hard per-request timeout and a capped read (the bad-result
    regex only matches at the start of the body anyway) -- and restricted to
    http(s): these URLs come from LLM OUTPUT, and urllib will otherwise
    happily open file:// and other non-network schemes.
    """
    try:
        scheme = urllib.parse.urlsplit(url).scheme.lower()
    except ValueError:
        return False
    if scheme not in ("http", "https"):
        return False
    try:
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/96.0.4664.45 "
            "Safari/537.36"
        }
        request = _urllib_request.Request(url, headers=headers)
        result = _urllib_request.urlopen(request, timeout=5)
        if "pdf" not in url:
            try:
                result_text = result.read(65536).decode("utf-8").lower()
            except Exception:
                # Content that can't be decoded could be a PDF; treat as valid
                # like upstream does.
                return True
            if cls.common_bad_result_regex.match(result_text):
                return False
        return True
    except Exception:
        groups = cls.maybe_bad_url_endings.search(url)
        if groups is not None:
            return cls.is_valid_url(groups.group(1))
        return False


CleanerUtils.is_valid_url = classmethod(  # type: ignore[assignment,method-assign]
    _bounded_is_valid_url
)

from fighthealthinsurance.exec import *
from fighthealthinsurance.ml.medicaid_names import MEDICAID_PROGRAM_ALIASES
from fighthealthinsurance.ml.retired_models import retirement
from fighthealthinsurance.ml.question_parsing import (
    NO_QUESTIONS,
    parse_appeal_questions,
    parse_yes_no,
)
from fighthealthinsurance.ml.bad_output_utils import (
    is_bad_output,
    strip_boilerplate_service,
)
from fighthealthinsurance.ml.appeal_context import (
    ENTITY_TASKS,
    insurer_match_task,
    SHARED_APPEAL_INSTRUCTIONS,
    AppealContext,
    AppealPrompt,
    citations_task,
    questions_task,
    research_text,
)
from fighthealthinsurance.ml.appeal_prompt_versions import (
    TIGHT_SYSTEM_PROMPT,
    ashared_context_stages_enabled,
    uses_shared_context_prompt,
    uses_tight_system_prompt,
)
from fighthealthinsurance.letter_openings import (
    APPEAL_SALUTATION_INSTRUCTION,
    strip_letter_preamble,
)
from fighthealthinsurance.process_denial import DenialBase
from fighthealthinsurance.regulator_routing import (
    ROUTING_PROMPT,
    RoutingAnswer,
    parse_routing_answer,
)
from fighthealthinsurance.utils import all_concrete_subclasses

# Regex to split text into sentences. Splits after sentence-ending punctuation
# followed by whitespace and a capital letter (avoids splitting on "Dr.", "U.S.", etc.)
_sentence_split_re = re.compile(r"(?<=[.!?])\s+(?=[A-Z])")


# The work-requirements answer the system prompt mandates VERBATIM. Named
# here, rather than buried in the prompt literal, because two other places
# have to agree with it: response_similarity.CANNED_REPLY_SIGNATURES (which
# exempts this block from repeat-rejection, so a user who asks twice gets
# the required text twice) and the drift test that checks the two still
# match. Editing the wording is fine; editing it in only one of those places
# is what broke it before.
def render_citations_context(
    ml_citations_context: Optional[Union[str, List[str]]],
) -> Optional[str]:
    """One citation per line. ``make_open_prompt`` renders the list the same
    way, so the prompt and the context-injection surface compare
    byte-for-byte."""
    if ml_citations_context is None:
        return None
    if isinstance(ml_citations_context, str):
        return ml_citations_context
    return "\n".join(str(c) for c in ml_citations_context if c)


def is_blank_context(value: Any) -> bool:
    """True when a context value would put nothing on the wire: None, an
    empty or whitespace-only string, or a list of such strings. A search
    that finds nothing comes back as "", which is not the same as having
    results. The prompt builders, the context block, the shedder and the
    size estimate all ask this one question, so they agree."""
    if value is None:
        return True
    if isinstance(value, (list, tuple)):
        return all(is_blank_context(v) for v in value)
    return not str(value).strip()


def shared_stage_prompt(
    prompt: AppealPrompt, stage_system_prompts: List[str]
) -> Tuple[AppealPrompt, List[str]]:
    """A shared-context call's prompt and system prompts (ml/appeal_context).

    The system prompt is always SHARED_APPEAL_INSTRUCTIONS, whatever the
    stage, so the cached prefix before the denial never changes. The
    stage's own instructions -- what this backend would have sent as the
    system prompt for it -- go at the start of the task instead. A stage
    that already sends the shared prompt (the v6 letter) is left as is.
    Only the first stage prompt is used: the others would be alternatives
    asked one after another, and the shared layout asks once.
    """
    legacy = [p for p in stage_system_prompts if p != SHARED_APPEAL_INSTRUCTIONS]
    if not legacy:
        return prompt, [SHARED_APPEAL_INSTRUCTIONS]
    return prompt.with_task_prefix(legacy[0]), [SHARED_APPEAL_INSTRUCTIONS]


def context_already_in_prompt(prompt: Optional[str], value: Any) -> bool:
    """True when ``prompt`` already carries ``value`` verbatim.

    The one rule behind two surfaces: ``_build_context_extra`` skips such a
    value instead of injecting it a second time, and
    ``generate_appeal._estimate_call_token_footprint`` leaves it out of the
    wire-size estimate for the same reason. A citation list is compared in
    its rendered one-per-line form.
    """
    if not prompt or not value:
        return False
    rendered = (
        render_citations_context(list(value))
        if isinstance(value, (list, tuple))
        else value
    )
    if not isinstance(rendered, str) or not rendered.strip():
        return False
    return rendered.strip() in prompt


# System prompt for the prior-auth letter path. Callers that reuse that path
# for a different short letter (see generate_regulator_letter) pass their own.
PRIOR_AUTH_SYSTEM_PROMPT = (
    "You are an AI assistant helping a healthcare professional with insurance "
    "and medical questions. Provide accurate, helpful, and concise information."
)

MEDICAID_WORK_REQUIREMENTS_BLOCK = (
    """New federal rules require many adults (ages 19-64) who got Medicaid through the ACA expansion to meet a work rule to get or keep Medicaid. Most states start on January 1, 2027, and a few started earlier.

**Key Points:**
- Each month, any one of these counts: 80 hours per month of work, job training, school or volunteering (any mix), half-time school on its own, or at least $580 in household income
- Exempt in every state: people who are pregnant or postpartum, medically frail, or caring for a child 13 or younger or a disabled person, plus several other groups listed in the FAQ
- Your state checks its own records first and asks you only when it can't confirm, so keep records and answer every notice by its date
- If your state says you haven't met the rule, you have 30 days to respond, and coverage continues meanwhile
- To keep Medicaid during an appeal, ask for a fair hearing before the end date on your notice
- Details vary by state

For who is exempt and what to do if you get a notice, visit: [Medicaid Work Requirements FAQ](/faq/medicaid/)

For free help keeping your coverage, including your state's deadlines and navigators, see [Keep Your Care]("""
    + KEEP_YOUR_CARE_URL
    + """)"""
)

# Keep Your Care has its own page for some states only, so the model is
# handed the full list rather than left to build a /states/<code>/ URL that
# may not exist.
KEEP_YOUR_CARE_STATE_LINK_RULE = (
    "If you already know the user's state and it is one of these, use its "
    "Keep Your Care page in place of the Keep Your Care link above, exactly "
    "as written (any other state keeps the link above):\n"
    + keep_your_care_prompt_links()
)


# How we invite someone into the eligibility check. Four places have to say
# the same thing -- the medicaid_info rules, the work-requirements rule, step
# 2 of THE MEDICAID PATH, and the handoff MedicaidInfoTool appends to a
# successful lookup -- so the wording lives here instead of being retyped
# (and drifting) in each of them.
#
# It is an OFFER. Someone who asked "what is Medicaid?" wants an answer to
# that question; being marched into an eligibility interview instead is worse
# service, not better. The tool only starts once they show they want it.
MEDICAID_ELIGIBILITY_OFFER_INSTRUCTION = (
    "close with ONE short sentence offering our EXPERIMENTAL Medicaid/Medicare "
    "eligibility check — say plainly that it is experimental, only a rough "
    "estimate, and not an official determination"
)

MEDICAID_ELIGIBILITY_OFFER_RULE = (
    MEDICAID_ELIGIBILITY_OFFER_INSTRUCTION + ". Offer it, don't push it: make it "
    "an invitation, and drop it if they decline or move on to something else. "
    "If they take you up on it — or have already shown they want to know "
    "whether they qualify (asking about income limits, whether they'd be "
    "covered, or how the work requirements apply to them) — call "
    "**medicaid_eligibility** with everything you already know and let the "
    "tool tell you which questions to ask; never ask eligibility questions "
    "before calling it. If a check is already underway in this conversation, "
    "continue it instead of re-offering it."
)


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


# Chat context budgeting. A chat turn sends the system prompt (which the
# Medicaid tool blocks nearly double), the context preamble, the message, and
# the history, and the model needs room left to answer. The history budget is
# whatever the window has left after the rest -- measured, not guessed: the
# flat 8k reserve this replaced was smaller than the Medicaid system prompt
# alone, so a long Medicaid chat could be sent to a model it didn't fit.
CHAT_REPLY_RESERVE_TOKENS = 4096
# chat_text_tokens is still an estimate (JSON and numbers tokenize worse than
# prose), so this share of the window is kept spare on top of the reply
# reserve.
CHAT_CONTEXT_SAFETY_FRACTION = 0.1
# Chat templates wrap every message in role markers and separators.
CHAT_MESSAGE_OVERHEAD_TOKENS = 4


# Characters that tokenizers rarely merge: digits (several split numbers
# digit by digit), ASCII punctuation, and line breaks / tabs.
_DENSE_ASCII_RE = re.compile(r"[0-9!-/:-@\[-`{-~\n\t]")


def chat_text_tokens(text: Optional[str]) -> int:
    """Conservative token estimate for chat budgeting.

    chars / 4 holds for English prose but badly undercounts what people
    actually paste here: an EOB table of claim numbers, dollar amounts and
    billing codes tokenizes at up to ~3.7x that, JSON and phone numbers at
    ~2-3x, and Chinese at up to ~1.5 tokens a character. So:

    - digits, ASCII punctuation, newlines and tabs: one token each;
    - other ASCII (letters, spaces): four characters a token;
    - non-ASCII: 1.5 tokens a character.

    Checked against cl100k, o200k, Llama 3.1, Qwen 2.5, DeepSeek V3, Gemma
    2, Mistral and Phi 3.5 tokenizers on prose (English, Spanish, Chinese),
    the chat system prompt, EOB tables, tool JSON, billing codes, URLs and
    phone numbers: the worst case undercounts by ~12% (dense numeric tables
    on per-digit tokenizers), which CHAT_CONTEXT_SAFETY_FRACTION and the
    reply reserve absorb, and English prose overcounts by ~11%. Kept
    separate from ``estimate_tokens``, whose callers report sizes rather
    than guard a hard limit.
    """
    if not text:
        return 0
    non_ascii = len(text) - len(text.encode("ascii", "ignore"))
    dense = len(_DENSE_ASCII_RE.findall(text))
    sparse = len(text) - non_ascii - dense
    return -(-sparse // CHARS_PER_TOKEN) + dense + (3 * non_ascii + 1) // 2


def chat_mentions_medicaid(
    current_message: str,
    previous_context_summary: Optional[str],
    history: Optional[List[dict[str, str]]],
) -> bool:
    """Whether Medicaid/Medicare comes up anywhere in this chat turn.

    Checks the message, the summary and the WHOLE history: the Medicaid tool
    blocks are attached if and only if Medicaid shows up anywhere in the
    chat. Module-level so callers choosing between full and truncated
    history can decide once, for every backend, from the full history.
    """
    text_to_check = current_message.lower()
    if previous_context_summary:
        text_to_check += " " + previous_context_summary.lower()
    if history:
        for msg in history:
            content = msg.get("content", "")
            if content:
                text_to_check += " " + content.lower()
    return any(
        keyword in text_to_check for keyword in RemoteModelLike.MEDICAID_KEYWORDS
    )


def chat_context_preamble(previous_context_summary: Optional[str]) -> str:
    """The framing put before the user's message when there is a summary."""
    # Clearly-labeled framing: the old "The previous context is: ... And
    # the active question is:" buried terse replies ("CA") behind the
    # summary of the model's OWN previous turn, which invited weaker
    # models to replay that turn instead of using the new answer.
    if not previous_context_summary:
        return ""
    return (
        f"Context summary of the conversation so far (background for you; "
        f"the user has not seen this): {previous_context_summary}\n\n"
        f"Reply to the user's newest message below. Do not repeat an "
        f"earlier reply and do not re-ask questions the conversation "
        f"history already answers.\n\nThe user's newest message is: "
    )


def history_token_budget(max_context: int, *texts: Optional[str]) -> int:
    """Tokens of chat history that fit in ``max_context`` beside ``texts``.

    ``texts`` is everything else the turn sends (system prompt, preamble,
    message). May be zero or negative when those alone fill the window.
    """
    usable = int(max_context * (1 - CHAT_CONTEXT_SAFETY_FRACTION))
    return usable - CHAT_REPLY_RESERVE_TOKENS - sum(chat_text_tokens(t) for t in texts)


def _message_tokens(message: dict[str, str]) -> int:
    return chat_text_tokens(message.get("content")) + CHAT_MESSAGE_OVERHEAD_TOKENS


def fit_history_to_token_budget(
    history: Optional[List[dict[str, str]]], budget: int
) -> Optional[List[dict[str, str]]]:
    """The most recent messages of ``history`` that fit in ``budget`` tokens.

    Drops whole messages from the oldest end (the newest are what the turn
    is answering) and returns ``history`` itself when it already fits. A
    trimmed history never opens on an assistant reply whose question was
    just dropped.
    """
    if not history:
        return history
    sizes = [_message_tokens(m) for m in history]
    total = sum(sizes)
    if total <= budget:
        return history
    start = 0
    while start < len(history) and total > budget:
        total -= sizes[start]
        start += 1
    while start < len(history) and history[start].get("role") in (
        "assistant",
        "agent",
    ):
        start += 1
    return history[start:]


# HTTP status codes that represent expected, operational conditions rather
# than bugs in our code: an exhausted/insufficient quota or invalid/disabled
# key (401), a billing/payment problem (402), a forbidden resource (403), or
# rate limiting (429). These happen in normal operation -- e.g. when a
# provider's prepaid balance runs out -- so when a backend returns one we log
# it concisely (WARNING, no stack trace) and fall through to the next backend
# instead of emitting a scary ERROR + traceback that reads like a crash.
EXPECTED_HTTP_STATUS_CODES: frozenset[int] = frozenset({401, 402, 403, 429})


def _http_status_is_expected(status: Optional[int]) -> bool:
    """Whether ``status`` is an expected operational HTTP error (vs. a bug)."""
    return status in EXPECTED_HTTP_STATUS_CODES


# Transport-level exception classes that represent an expected operational
# failure of a remote backend -- the service being down, unreachable, slow, or
# restarting -- rather than a bug in our code. aiohttp.ClientError covers the
# HTTP-client zoo (connect/DNS/SSL/proxy/payload/disconnect), TimeoutError
# covers our own async timeouts (asyncio.TimeoutError is TimeoutError on
# 3.11+), and OSError covers raw socket failures (refused/reset/unreachable).
# When one of these fires we log a single line via describe_model_error
# instead of a multi-page stack trace of aiohttp/asyncio plumbing that buries
# the actual cause.
MODEL_TRANSPORT_ERRORS: tuple[type[BaseException], ...] = (
    aiohttp.ClientError,
    asyncio.TimeoutError,
    TimeoutError,
    OSError,
)


def _connect_failed(exc: BaseException) -> bool:
    """Whether a transport error means the endpoint could not be reached
    at all (DNS, refused, TLS, a connect that never completed), as opposed
    to one that answered slowly or dropped mid-response."""
    return isinstance(
        exc,
        (
            aiohttp.ClientConnectorError,
            getattr(aiohttp, "ConnectionTimeoutError", aiohttp.ClientConnectorError),
            ConnectionRefusedError,
            socket.gaierror,
        ),
    )


def _log_account_refusal(backend: Any, e: aiohttp.ClientResponseError) -> None:
    """Log a provider's quota, auth or rate-limit refusal concisely: a
    WARNING, unless the transport filed it (RemoteOpenLike._note_http_refusal
    logged it once and the backend now reads as unavailable or paused), when
    a line per refused call adds nothing."""
    filed = False
    if e.status != 429 or spend.quota_refusal(e.status, _error_body_of(e)):
        try:
            filed = not can_be_asked(backend)
        except Exception:
            filed = False
    log = logger.debug if filed else logger.warning
    log(
        f"{backend}: skipping backend -- {backend.api_base} returned "
        f"HTTP {e.status} ({e.message}); check quota/billing/API key."
    )


class ProviderUnavailable(Exception):
    """The provider could not be asked: transport, timeout or an HTTP error.

    Raised only when a caller asks for it (``raise_on_unavailable``). The
    default stays ``None``, which chat and appeal generation read as "try
    the next model"; entity extraction needs the difference between a model
    that answered and found nothing and a model that was never reached.
    """


class NoAnswerText(ProviderUnavailable):
    """At least one endpoint was reached and answered, and none of them with
    any text it could use (a reasoning model that spent its budget thinking,
    a tool-calls-only reply, a prompt too long for its context window),
    whatever became of the others.

    A ProviderUnavailable, so entity extraction reads it as a failed read
    rather than as a letter without the field. The appeal path reads it as a
    model that answered nothing (no_completion), not as an outage.
    """


class DeadlineSkipped(ProviderUnavailable):
    """The call was never made: too little of the requester's deadline or
    the attempt's budget was left for a letter to fit
    (MIN_RETRY_WINDOW_SECONDS). A ProviderUnavailable, so every caller that
    moves on from a model it could not ask moves on from this too; the
    appeal path can tell it apart from a model that answered nothing."""


def can_be_asked(model: Any) -> bool:
    """Whether this model may be asked right now, in memory only: not
    parked, refused or cooling (is_available), and its provider's budget for
    the current use not spent (_spend_allows). The test _checked_infer
    applies before re-raising ProviderUnavailable; the router and the shed
    ladder share it, so they agree with it. getattr, so a backend or test
    double without a spend check is judged on is_available alone."""
    if not model.is_available():
        return False
    spend_allows = getattr(model, "_spend_allows", None)
    return spend_allows is None or bool(spend_allows())


class _EmptyAnswerNote(str):
    """A ``transport_failures`` entry for an endpoint that was reached and
    answered without any text to use (a 2xx with none, or a prompt it
    refused as too long for its context window), as opposed to one that
    could not be reached or answered an error."""


class _TimeoutNote(str):
    """A ``transport_failures`` entry for a call that got no answer within
    its window."""


# The most of a web page's excerpt a WebCitation keeps.
WEB_CITATION_EXCERPT_CHARS = 1200
# The most of its title: what the relevance judge reads of it
# (research_judging.TERM_CHAR_CAP).
WEB_CITATION_TITLE_CHARS = 200


class WebCitation(str):
    """A web search result, as a citation string ("Title. URL") that also
    carries its parts: ``page_title``, ``url`` and ``excerpt``, the page text the
    search engine returned with it (OpenRouter's ``url_citation.content``,
    possibly empty). A str, so every caller that reads citations as text
    reads it as it reads any other; the web search context
    (ml/web_search_context.py) reads the parts to judge it."""

    page_title: str
    url: str
    excerpt: str

    def __new__(cls, title: str, url: str, excerpt: str = "") -> "WebCitation":
        # Capped like the excerpt: a page's title is untrusted text that goes
        # into the letter's prompt, and the judge reads only this much of it.
        title = " ".join(str(title or "").split())[:WEB_CITATION_TITLE_CHARS]
        url = str(url or "").strip()
        text = f"{title}. {url}" if title else url
        obj = super().__new__(cls, text)
        obj.page_title = title
        obj.url = url
        obj.excerpt = " ".join(str(excerpt or "").split())[:WEB_CITATION_EXCERPT_CHARS]
        return obj


def url_citations_from_annotations(annotations: Any) -> List[WebCitation]:
    """The ``url_citation`` annotations of a chat completion message
    (OpenRouter's web search results), one per URL, in order. Anything else
    in the list, or a citation with no http(s) URL, is skipped: the URL is
    the part that makes it checkable."""
    found: List[WebCitation] = []
    seen: set[str] = set()
    if not isinstance(annotations, list):
        return found
    for annotation in annotations:
        if not isinstance(annotation, dict):
            continue
        if annotation.get("type") != "url_citation":
            continue
        cited = annotation.get("url_citation")
        if not isinstance(cited, dict):
            continue
        url = cited.get("url")
        if not isinstance(url, str) or not re.match(r"^https?://\S+$", url.strip()):
            continue
        url = url.strip()
        if url in seen:
            continue
        seen.add(url)
        title = cited.get("title")
        content = cited.get("content")
        found.append(
            WebCitation(
                title if isinstance(title, str) else "",
                url,
                content if isinstance(content, str) else "",
            )
        )
    return found


def _unavailable_from(failures: List[str]) -> ProviderUnavailable:
    """What a raise_on_unavailable caller gets when no endpoint gave text:
    NoAnswerText when at least one of them was reached and answered with
    nothing (an _EmptyAnswerNote), whatever became of the others, else
    ProviderUnavailable. A model that was reached is not an outage, even
    beside a backup endpoint that is down."""
    detail = "; ".join(failures)
    if any(isinstance(f, _EmptyAnswerNote) for f in failures):
        return NoAnswerText(detail)
    return ProviderUnavailable(detail)


class RetiredEndpointError(ValueError):
    """A backend left with no endpoint: the only one it was given serves a
    retired model (ml/retired_models.py). Still a ValueError, so code that
    constructs backends keeps working; its own class so the deploy check can
    show the operator's own retirement as Retired rather than as a backend
    that failed to construct."""


_ERROR_LABEL = re.compile(r"[\w.-]{1,64}")


def provider_body_for_log(body: Any) -> str:
    """A provider's response in a form safe to log: its size and error labels.

    Providers can echo the request back, and the request holds patient data, so
    the text itself stays out of the logs. Called while handling failures, so it
    never raises: any odd body falls back to saying less.
    """
    try:
        text = body if isinstance(body, str) else str(body)
        summary = f"{len(text)} chars"
    except Exception:
        return "unreadable body"
    try:
        parsed = body if isinstance(body, dict) else json.loads(text)
        if not isinstance(parsed, dict):
            return summary
        error = parsed.get("error")
        fields = error if isinstance(error, dict) else parsed
        labels = [
            f"{key}={fields[key]}"
            for key in ("type", "code", "object")
            if isinstance(fields.get(key), (str, int))
            and _ERROR_LABEL.fullmatch(str(fields[key]))
        ]
    except Exception:  # RecursionError on deeply nested JSON, among others
        return summary
    return ", ".join([summary, *labels])


def error_kind_for_log(exc: BaseException) -> str:
    """An exception's type, with the status for an HTTP error, and never its text."""
    name = type(exc).__name__
    try:
        status = getattr(exc, "status", None)
    except Exception:
        return name
    return f"{name} (HTTP {status})" if isinstance(status, int) else name


def describe_model_error(exc: BaseException) -> str:
    """Map an exception from a model-backend call to a concise one-line reason.

    Model calls fail in a handful of operational ways -- couldn't connect,
    timed out, DNS lookup failed, server closed the connection, HTTP error
    status -- and for those the stack trace is aiohttp/asyncio internals that
    bury the cause (and, with loguru's ``diagnose``, can leak prompt/PHI
    contents into logs). This yields log lines like "connection timeout
    (could not reach backend)" or "HTTP 503 Service Unavailable" instead.
    Unrecognized exceptions fall back to ``ExcType: message``.
    """
    if isinstance(exc, ProviderUnavailable):
        return f"unavailable: {exc}"
    if isinstance(exc, aiohttp.ContentTypeError):
        return "unexpected (non-JSON) content type in response -- often a missing model"
    if isinstance(exc, aiohttp.ClientResponseError):
        message = f" {exc.message}" if exc.message else ""
        return f"HTTP {exc.status}{message}"
    # aiohttp >= 3.10 splits connect vs. read timeouts into dedicated
    # ServerTimeoutError subclasses; getattr keeps older versions working.
    if isinstance(exc, getattr(aiohttp, "ConnectionTimeoutError", ())):
        return "connection timeout (could not reach backend)"
    if isinstance(exc, getattr(aiohttp, "SocketTimeoutError", ())):
        return "socket timeout (backend stopped responding mid-read)"
    if isinstance(exc, aiohttp.ServerTimeoutError):
        return "server timeout"
    if isinstance(exc, aiohttp.ServerDisconnectedError):
        return "server disconnected before sending a response"
    if isinstance(exc, aiohttp.ClientConnectorError):
        # Includes the DNS/SSL/proxy connector subclasses; the wrapped OS
        # error says why the connection could not be established.
        os_error = getattr(exc, "os_error", None)
        if isinstance(os_error, socket.gaierror):
            return f"DNS lookup failed ({os_error})"
        if isinstance(os_error, ConnectionRefusedError):
            return "connection refused"
        return f"could not connect ({os_error or exc})"
    if isinstance(exc, aiohttp.ClientOSError):
        return f"connection error ({exc})"
    if isinstance(exc, aiohttp.ClientPayloadError):
        return f"malformed or truncated response payload ({exc})"
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return "timed out"
    if isinstance(exc, socket.gaierror):
        return f"DNS lookup failed ({exc})"
    if isinstance(exc, ConnectionRefusedError):
        return "connection refused"
    if isinstance(exc, ConnectionResetError):
        return "connection reset by peer"
    text = str(exc).strip()
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


def _log_abandoned_task_quietly(task: "asyncio.Task[Any]") -> None:
    """Done-callback for fan-out stragglers cancelled after a winner emerged.

    Retrieves the task's outcome so asyncio never logs "Task exception was
    never retrieved" at GC time for a straggler that managed to fail in the
    cancellation window, and records any such failure at debug.
    """
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.debug(
            f"Abandoned fan-out straggler failed -- {describe_model_error(exc)}"
        )


def _endpoint_label(url: Any) -> str:
    """``host[:port]`` of an endpoint URL, for attempt-log labels: never the
    path, the query, or credentials embedded in the URL."""
    if not url:
        return "none"
    try:
        parsed = urllib.parse.urlparse(str(url))
        host = parsed.hostname
        port = parsed.port
    except Exception:
        return "?"
    if not host:
        return "?"
    return f"{host}:{port}" if port else host


def _model_card(payload: Any, model_id: Any, api_base: Any) -> Optional[dict]:
    """What a model server says about one model it serves, from its
    ``/models`` reply, for the serving registry (ml/serving_registry.py).

    vLLM reports ``root`` (the weights it loaded: a local path or a Hugging
    Face id), ``parent`` (the base model, for an adapter) and
    ``max_model_len``. Other servers may report less; whatever is missing
    stays blank. Never credentials: only these named fields are kept, and
    the endpoint is host and port only.
    """
    entries: List[Any] = []
    if isinstance(payload, dict):
        for key in ("data", "models"):
            if isinstance(payload.get(key), list):
                entries.extend(payload[key])
    elif isinstance(payload, list):
        entries = list(payload)
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if model_id not in (entry.get("id"), entry.get("name"), entry.get("model")):
            continue
        max_len = entry.get("max_model_len")
        if isinstance(max_len, bool):
            # bool is an int subclass; true is not a context length of 1.
            max_len = None
        return {
            "endpoint": _endpoint_label(api_base),
            "model_id": str(model_id)[:200],
            "weights": str(entry.get("root") or "")[:500],
            "parent": str(entry.get("parent") or "")[:500],
            "max_model_len": max_len if isinstance(max_len, int) else None,
            "owned_by": str(entry.get("owned_by") or "")[:100],
        }
    return None


def fetch_model_card(
    api_base: Any, model_id: Any, token: Optional[str] = None, timeout: float = 5.0
) -> Optional[dict]:
    """GET ``{api_base}/models`` and return ``_model_card`` for ``model_id``,
    or None on any failure. For the serving registry's second leg, run off
    the request path and outside the health sweep."""
    if not api_base:
        return None
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        resp = requests.get(f"{api_base}/models", headers=headers, timeout=timeout)
        if resp.status_code != 200:
            return None
        return _model_card(resp.json(), model_id, api_base)
    except Exception:
        return None


# Set on an HTTP error the status handler in __infer has already filed under
# a specific reason (context_overflow, missing_model) before re-raising it
# for a raise_http_errors caller, so the outer handler does not file the
# same call again as a bare http_error.
_REASON_RECORDED_ATTR = "_fhi_ml_reason_recorded"


def _error_text_indicates_missing_model(text: Optional[str]) -> bool:
    """True when an error payload says the endpoint doesn't serve the model.

    Matches the OpenAI-compatible local servers we point at: vLLM ("The model
    `X` does not exist.", type NotFoundError), llama.cpp ("model not found"),
    Ollama ("model 'X' not found, try pulling it first"), OpenAI/LM Studio
    ("model_not_found"), Azure OpenAI ("The API deployment for this resource
    does not exist", code DeploymentNotFound) and Anthropic's not_found_error
    whose message names the model ("model: claude-x"). Requiring the word
    "model" or "deployment" keeps a wrong-URL 404 (vLLM's {"detail": "Not
    Found"}, Anthropic's not_found_error "Not Found") from matching -- that's
    a config problem, not a missing model.
    """
    if not text:
        return False
    lowered = text.lower()
    if "model" not in lowered and "deployment" not in lowered:
        return False
    return (
        "does not exist" in lowered
        or "not found" in lowered
        or "model_not_found" in lowered
        or "unknown model" in lowered
        or "not_found_error" in lowered
        or "deploymentnotfound" in lowered
    )


# What may sit between "model" and the verb: a name such as `gpt-3.5-turbo`
# (dots inside a word are fine, a sentence end is not), on one line.
_MODEL_SUBJECT = r"(?P<subject>(?:[^.\n]|\.(?=\S)){0,80}?)"
# How providers say a model was retired, as opposed to a request that named
# a deprecated parameter: an error code (OpenAI's model_decommissioned,
# Azure's ModelDeprecated, Perplexity's invalid_model), or a sentence whose
# subject is the model. "temperature is deprecated for this model" and "the
# model parameter `max_tokens` is deprecated" are parameter problems that the
# next request avoids, and filing them would park a working model for an hour.
_RETIRED_MODEL_RE = re.compile(
    r"model_decommissioned|model_deprecated|modeldeprecated"
    r"|\binvalid[ _]model\b(?![ _-]*(?:param|field|arg|option|setting))"
    r"|\bmodel\b" + _MODEL_SUBJECT + r"\b(?:"
    r"(?:has been|is now|is|was)\s+"
    r"(?:deprecated|decommissioned|retired|removed|discontinued)"
    r"|no longer (?:available|supported|served))",
    re.IGNORECASE,
)
# A 404 already says the thing asked for is not there, so there "the model
# is not available" means it is gone; on a 400 it can be passing or regional.
_MODEL_NOT_AVAILABLE_RE = re.compile(
    r"\bmodel\b" + _MODEL_SUBJECT + r"\bnot available\b", re.IGNORECASE
)
_PARAMETER_WORD_RE = re.compile(
    r"\b(?:param(?:eter)?s?|field|argument|option|setting)\b", re.IGNORECASE
)


def _http_error_indicates_retired_model(
    status: Optional[int], body: Optional[str]
) -> bool:
    """True when an HTTP error says the endpoint will not serve the model
    again: 410 Gone, or a 400/404 whose body names a missing, retired or
    invalid model. Providers retire models in all of these shapes (OpenAI
    404 "has been deprecated", Azure 400 ModelDeprecated, Perplexity 400
    invalid_model, Anthropic 404 not_found_error), and only the 404 "does
    not exist" one used to start the backoff.
    """
    if status == 410:
        return True
    if status not in (400, 404):
        return False
    if _error_text_indicates_missing_model(body):
        return True
    patterns = [_RETIRED_MODEL_RE]
    if status == 404:
        patterns.append(_MODEL_NOT_AVAILABLE_RE)
    for pattern in patterns:
        for match in pattern.finditer(body or ""):
            # The subject is what the sentence says is deprecated: "the model
            # parameter `max_tokens` is deprecated" is about a parameter.
            if not _PARAMETER_WORD_RE.search(match.groupdict().get("subject") or ""):
                return True
    return False


def _http_error_indicates_context_overflow(status: int, body: Optional[str]) -> bool:
    """True when a 400 means the request outran the model's context window.

    The most common 400 in this stack: our prompts carry denial text plus
    stacked contexts, and when the estimate misses, the backend rejects with
    phrasing like vLLM/OpenAI's "This model's maximum context length is X
    tokens. However, you requested Y tokens... Please reduce the length" /
    "input exceeds the context window", llama.cpp's "exceeds the available
    context size", or Anthropic's "prompt is too long". It's an operational,
    per-request condition -- smaller calls to the same model still work and
    the appeal path retries with shed context -- so callers log it as a
    classified WARNING rather than an ERROR with the raw body.
    """
    if status != 400 or not body:
        return False
    lowered = body.lower()
    if "maximum context length" in lowered:
        return True
    if "context window" in lowered and (
        "exceed" in lowered or "too long" in lowered or "reduce" in lowered
    ):
        return True
    if "context size" in lowered and "exceed" in lowered:
        return True
    return "prompt is too long" in lowered or "input is too long" in lowered


# Claude models that dropped the sampling parameters: ``temperature`` /
# ``top_p`` / ``top_k`` are not clamped but rejected outright with HTTP 400, so
# the field has to be omitted from the request body. Claude 4.6 and older still
# accept it. Matched as a prefix so dated snapshot ids
# (``claude-opus-4-8-20260115``) are covered.
#
# This ENUMERATES the released model ids that behave this way rather than
# deriving them from a version rule -- there is no Sonnet/Haiku 4.7 to list,
# and guessing a rule for ids that do not exist yet would be a fiction. A
# model missing from this table is not stranded: the transports classify a
# rejection at runtime (see ``_http_error_indicates_unsupported_temperature``)
# and drop the field from then on. Add new ids here so that costs one 400
# instead of nothing.
_CLAUDE_NO_SAMPLING_PREFIXES: tuple[str, ...] = (
    "claude-fable-5",
    "claude-mythos-5",
    "claude-opus-5",
    "claude-sonnet-5",
    "claude-opus-4-7",
    "claude-opus-4-8",
    # Haiku 5.5 rejects a non-default temperature too.
    "claude-haiku-5",
)


def _http_error_indicates_unsupported_temperature(status: int, body: str) -> bool:
    """True when a 400 means the model rejected the ``temperature`` parameter
    outright (reasoning/no-sampling models accept only the default value).

    Name-based detection in ``_supports_custom_temperature`` can't recognize a
    model behind a custom deployment name (e.g. an Azure gpt-5 deployment
    called "appeals-prod", or a Foundry Fable deployment called
    "appeals-fable"), so the transports use this to fall back at runtime:
    retry the request once without the field and remember the deployment.

    Matched loosely, because the surfaces word it differently: OpenAI and
    Azure OpenAI say "Unsupported value: 'temperature' ... Only the default
    (1) value is supported.", while Anthropic says "`temperature` is
    deprecated for this model." (and has also said "temperature: Extra
    inputs are not permitted"). Matching only the OpenAI phrasing would leave
    the fallback dead on the Messages transport. "Deprecated" here names the
    parameter, never the model: _http_error_indicates_retired_model reads
    this wording as a parameter problem, so it cannot park the model.
    """
    if status != 400 or not body:
        return False
    lowered = body.lower()
    if "temperature" not in lowered:
        return False
    return (
        "unsupported" in lowered
        or "only the default" in lowered
        or "not supported" in lowered
        or "not permitted" in lowered
        or "extra input" in lowered
        or "unexpected" in lowered
        or "deprecated" in lowered
    )


# Cap on the provider error body we retain. Long enough for every classifier
# and log preview here, short enough that a gateway's HTML error page can't
# reach a log line or the persisted attempt record whole.
_ERROR_BODY_LIMIT = 4000


async def _read_error_body(response) -> str:
    """Read an aiohttp error response body for classification, or "" if the
    status is not an error.

    Read BEFORE raise_for_status(): depending on the aiohttp version, raising
    can release the connection and make text() unreadable afterwards, which
    would reduce every error body to the fallback string — hiding the payload
    from the logs and from the error classifiers the retry paths depend on.
    Truncated to ``_ERROR_BODY_LIMIT``; callers may shorten further for logs.
    """
    if response.status < 400:
        return ""
    try:
        body = str(await response.text())
    except Exception:
        return "<failed to read response body>"
    return body[:_ERROR_BODY_LIMIT]


def _attach_error_body(exc: aiohttp.ClientResponseError, body: str) -> None:
    """Carry the provider's response body on the exception for callers that
    classify on it.

    A dedicated attribute rather than ``exc.message``: that field is the HTTP
    reason phrase every log site, ``describe_model_error`` and the persisted
    attempt record read, and overwriting it with a body would bloat all of
    them.

    ``model_health_check._categorize_http_error`` reads BOTH -- the reason
    phrase for the status line and this body for what the provider actually
    said. It used to classify a "400 mentioning model" off ``exc.message``,
    which could never match (that field is only ever the reason phrase); it now
    matches on this body via ``_error_text_indicates_missing_model``.
    """
    setattr(exc, "fhi_response_body", body)


# Per-probe transport observations, for callers (model_health_check) that must
# tell "no endpoint answered" from "an endpoint answered with nothing".
#
# Two observations are needed, not one. A single _infer can try several
# endpoints -- dual-mode races primary against backup, then falls back
# sequentially -- so a failure noted by ONE leg does not mean nothing answered:
# another leg may have returned a 200 with an empty completion, which is a
# malformed response, not a network failure. "endpoint_answered" records that
# some leg got an HTTP response and it wins, so the verdict does not depend on
# which leg finished last.
#
# This lives in a ContextVar holding a MUTABLE dict, not on the backend
# instance. The instance is the router's registered singleton, shared with
# every production request (see model_health_check._registered_instance --
# probing the real client object is the point), so instance attributes let
# concurrent inference corrupt a probe's verdict in both directions: a
# production transport failure turns an empty probe into FAIL_NETWORK, and a
# production HTTP response hides an unreachable probe as
# FAIL_MALFORMED_RESPONSE (CodeRabbit, PR 987).
#
# A ContextVar alone would not work: _infer runs its dual-mode legs as Tasks,
# and a Task gets a COPY of the context, so a plain .set() inside a leg is
# invisible to the probe that started it. Holding a dict and MUTATING it works
# because the copy carries the same object reference.
#
# Inference outside a probe sees None and records nothing, which is the
# isolation: production traffic cannot write here at all, and two concurrent
# probes each own a separate dict.
_PROBE_OBSERVATIONS: contextvars.ContextVar[Optional[dict]] = contextvars.ContextVar(
    "fhi_probe_observations", default=None
)


def begin_probe_observations() -> dict:
    """Start recording transport observations for the current probe.

    Returns the dict the probe reads afterwards; only the caller holding it
    can see what this probe observed.

    No teardown call exists on purpose. run_checks_async dispatches probes
    through asyncio.gather, which wraps each in a Task, and a Task gets its own
    copy of the context -- so one probe's binding is invisible to every other
    and dies with the Task. A direct call re-binds here before it reads, so a
    stale dict can never be mistaken for a fresh observation either.
    """
    observations: dict = {"transport_error": None, "endpoint_answered": False}
    _PROBE_OBSERVATIONS.set(observations)
    return observations


def _note_probe_transport_error(detail: str) -> None:
    observations = _PROBE_OBSERVATIONS.get()
    if observations is not None:
        observations["transport_error"] = detail


def _note_probe_endpoint_answered() -> None:
    observations = _PROBE_OBSERVATIONS.get()
    if observations is not None:
        observations["endpoint_answered"] = True


def _error_body_of(exc: aiohttp.ClientResponseError) -> str:
    """The body attached by ``_attach_error_body``, or "" when there is none."""
    return getattr(exc, "fhi_response_body", "") or ""


def _count_items(items: list[str]) -> dict[str, int]:
    """Count occurrences of each normalized (stripped+lowered) item."""
    counts: dict[str, int] = {}
    for item in items:
        key = item.strip().lower()
        counts[key] = counts.get(key, 0) + 1
    return counts


# Maximum block size (in lines) to scan for repetition.  Real appeal letters
# rarely have a meaningful repeating unit longer than this; capping it turns
# the inner loop from O(n) block sizes into O(1) and avoids O(n³) behaviour
# on very long outputs.
_MAX_BLOCK_SIZE = 50

# Maximum number of non-empty lines to analyse.  Anything beyond this is
# truncated before scanning — the first portion is sufficient to detect loops.
_MAX_LINES = 500


def _rolling_hash(items: list[str], block_size: int) -> list[int]:
    """Return a list of hash values, one per block starting position.

    ``result[i]`` is the hash of ``items[i:i+block_size]``.  Two blocks
    with equal hashes *may* be equal (collisions are possible); callers
    must verify with a full comparison on match.
    """
    n = len(items)
    if block_size > n:
        return []

    # Pre-hash each line so we work with ints.
    line_hashes = [hash(s) for s in items]

    # Initial window hash (simple XOR + position-weighted mix).
    h = 0
    for k in range(block_size):
        h ^= line_hashes[k] * (k + 1)

    result = [h]
    for i in range(1, n - block_size + 1):
        # Slide window: remove items[i-1], add items[i+block_size-1].
        # Recompute — the position-weighted scheme doesn't roll cheaply,
        # but at _MAX_BLOCK_SIZE ≤ 50 this is still O(block_size) per
        # position and dominates nothing.
        h = 0
        for k in range(block_size):
            h ^= line_hashes[i + k] * (k + 1)
        result.append(h)
    return result


def _find_consecutive_block_repeat(
    items: list[str],
    min_block_size: int = 3,
    largest_first: bool = True,
    min_reps: int = 2,
    max_block_size: int = _MAX_BLOCK_SIZE,
) -> Optional[tuple[int, int, int]]:
    """Find a consecutive block repetition in *items*.

    Args:
        items: List of normalized strings to scan.
        min_block_size: Minimum block length to consider.
        largest_first: If ``True`` (default), scan from largest block to
            smallest — good for removal (greedily remove the biggest chunk).
            If ``False``, scan from smallest to largest — good for scoring
            (finds the primitive repeating unit, yielding the highest rep count).
        min_reps: Minimum number of consecutive repetitions to report
            (default 2).  Matches with fewer reps are skipped.
        max_block_size: Upper bound on block size to examine (default 50).
            Keeps worst-case runtime manageable on long outputs.

    Returns ``(start_index, block_size, total_reps)`` for the first match
    with at least *min_reps* repetitions, or ``None`` if none found.
    """
    n = len(items)
    upper = min(n // 2, max_block_size)
    if upper < min_block_size:
        return None
    if largest_first:
        sizes = range(upper, min_block_size - 1, -1)
    else:
        sizes = range(min_block_size, upper + 1)
    for block_size in sizes:
        hashes = _rolling_hash(items, block_size)
        for i in range(n - 2 * block_size + 1):
            # Quick hash pre-check before expensive slice comparison
            if hashes[i] != hashes[i + block_size]:
                continue
            if items[i : i + block_size] != items[i + block_size : i + 2 * block_size]:
                continue
            reps = 2
            j = i + 2 * block_size
            while (
                j + block_size <= n
                and items[j : j + block_size] == items[i : i + block_size]
            ):
                reps += 1
                j += block_size
            if reps >= min_reps:
                return (i, block_size, reps)
    return None


# ---------------------------------------------------------------------------
# Sentence-level repetition
# ---------------------------------------------------------------------------


def remove_repeated_sentences(
    text: Optional[str], max_repeats: int = 3
) -> Optional[str]:
    """Remove repeated sentences from LLM output that has gone into a loop.

    Caps each unique sentence to *max_repeats* occurrences.  Returns ``None``
    when stripping leaves less than 30 % of the original (unsalvageable).
    """
    if text is None:
        return None

    stripped_text = text.strip()
    sentences = _sentence_split_re.split(stripped_text)

    # Short texts can have legitimate repetition — skip filtering.
    if len(sentences) < 6:
        return text

    seen_counts: dict[str, int] = {}
    removed = 0
    # Filter PER PARAGRAPH (repeat counts still global) and rejoin with the
    # original paragraph breaks: a flat " ".join collapsed every paragraph
    # break, so any appeal that tripped the cap came back with letterhead,
    # body, and sign-off welded into one wall of text.
    final_paragraphs: list[str] = []
    for paragraph in re.split(r"\n\s*\n", stripped_text):
        kept: list[str] = []
        for sent in _sentence_split_re.split(paragraph):
            key = sent.strip().lower()
            count = seen_counts.get(key, 0) + 1
            seen_counts[key] = count
            if count <= max_repeats:
                kept.append(sent)
            else:
                removed += 1
        if kept:
            final_paragraphs.append(" ".join(kept))

    # Nothing removed: return the ORIGINAL text (single-newline breaks
    # inside paragraphs survive too).
    if removed == 0:
        return text

    result = "\n\n".join(final_paragraphs)

    # If we stripped away too much, the original was unsalvageable
    if len(result) < 0.3 * len(text):
        return None

    return result


def has_severe_repetition(text: str, threshold: float = 0.5) -> bool:
    """Check if text has severe sentence repetition (>threshold ratio).

    Used as a fast check to reject results before the cleaning pipeline.
    Detects two patterns:
    1. A single sentence accounts for more than *threshold* of all sentences.
    2. An alternating pair of two distinct sentences that together account for
       more than *threshold* and actually alternate (no two adjacent are the same).

    Block-level repetition (repeated bullet lists, contact info, etc.) is
    intentionally NOT checked here — those are salvageable by
    ``remove_repeated_blocks()`` in the cleaning pipeline.

    Requires at least 6 sentences to trigger (short texts are never flagged).
    """
    sentences = _sentence_split_re.split(text.strip())
    if len(sentences) < 6:
        return False

    counts = _count_items(sentences)
    normalized = [s.strip().lower() for s in sentences]
    total = len(sentences)

    # Single sentence dominating
    if max(counts.values()) > threshold * total:
        return True

    # Alternating pair
    if len(counts) == 2:
        if sum(counts.values()) > threshold * total:
            pair_keys = set(counts.keys())
            alternating_count = sum(
                1
                for i in range(total - 1)
                if normalized[i] != normalized[i + 1]
                and normalized[i] in pair_keys
                and normalized[i + 1] in pair_keys
            )
            if alternating_count > threshold * (total - 1):
                return True

    return False


# ---------------------------------------------------------------------------
# Block-level repetition
# ---------------------------------------------------------------------------


def remove_repeated_blocks(
    text: Optional[str],
    min_block_size: int = 3,
    max_repeats: int = 1,
) -> Optional[str]:
    """Remove repeated multi-line blocks from LLM output.

    Detects when a consecutive block of lines repeats (e.g. bullet-point lists
    or contact info sections that loop). Keeps the first *max_repeats*
    occurrences and removes subsequent repetitions.

    Returns:
        Cleaned text with duplicate blocks removed, or ``None`` if input was
        ``None``.
    """
    if text is None:
        return None

    lines = text.split("\n")

    # Build parallel lists: normalized (non-empty) lines and their original indices.
    non_empty: list[tuple[int, str]] = [
        (idx, line.strip()) for idx, line in enumerate(lines) if line.strip()
    ]

    if len(non_empty) < 2 * min_block_size:
        return text

    # Cap the number of lines we analyse to avoid O(n³) on huge outputs.
    # The first _MAX_LINES lines are enough to detect (and clean) loops.
    if len(non_empty) > _MAX_LINES:
        non_empty = non_empty[:_MAX_LINES]

    normalized = [s for _, s in non_empty]
    orig_indices = [i for i, _ in non_empty]
    to_remove: set[int] = set()

    # Repeatedly find and remove the largest repeating block until none remain.
    while True:
        match = _find_consecutive_block_repeat(
            normalized, min_block_size, min_reps=max_repeats + 1
        )
        if match is None:
            break
        start, block_size, reps = match

        # Mark duplicate occurrences (keep first max_repeats copies)
        keep_end = start + block_size * max_repeats
        remove_end = start + block_size * reps
        for k in range(keep_end, remove_end):
            to_remove.add(orig_indices[k])

        # Also remove blank lines that fall within the removed range
        orig_lo = orig_indices[keep_end - 1] + 1
        orig_hi = (
            orig_indices[remove_end - 1]
            if remove_end <= len(orig_indices)
            else len(lines)
        )
        for oi in range(orig_lo, orig_hi + 1):
            if oi < len(lines) and not lines[oi].strip():
                to_remove.add(oi)

        # Rebuild working lists without the removed entries
        pairs = [
            (orig_indices[k], normalized[k])
            for k in range(len(normalized))
            if orig_indices[k] not in to_remove
        ]
        if not pairs:
            break
        orig_indices, normalized = [list(t) for t in zip(*pairs)]

    if not to_remove:
        return text

    return "\n".join(line for idx, line in enumerate(lines) if idx not in to_remove)


# ---------------------------------------------------------------------------
# Repetition penalty (for scoring, not rejection)
# ---------------------------------------------------------------------------


def repetition_penalty(text: str, min_block_size: int = 3) -> float:
    """Return a 0–1 penalty reflecting how repetitive *text* is.

    Combines two signals:
    * **Sentence-level**: fraction of sentences that are duplicates (i.e.
      ``1 − unique / total``).
    * **Block-level**: fraction of non-empty lines that belong to consecutive
      repeated blocks.

    Returns the maximum of the two ratios so that *any* kind of repetition
    is penalized.  A return value of 0.0 means no detectable repetition;
    values approaching 1.0 mean almost entirely repetitive.
    """
    # --- sentence-level ---
    sentence_ratio = 0.0
    sentences = _sentence_split_re.split(text.strip())
    if len(sentences) >= 6:
        counts = _count_items(sentences)
        total = len(sentences)
        unique = len(counts)
        sentence_ratio = 1.0 - unique / total

    # --- block-level ---
    block_ratio = 0.0
    lines = [l.strip() for l in text.split("\n") if l.strip()]
    total_lines = len(lines)
    if total_lines > _MAX_LINES:
        lines = lines[:_MAX_LINES]
    if len(lines) >= 2 * min_block_size:
        match = _find_consecutive_block_repeat(
            lines, min_block_size, largest_first=False
        )
        if match is not None:
            _, block_size, reps = match
            duplicated = block_size * (reps - 1)
            block_ratio = duplicated / len(lines)

    return max(sentence_ratio, block_ratio)


def _env_float(name: str, default: float) -> float:
    """Read a float setting (see get_env_variable), falling back on
    missing/garbage."""
    raw = get_env_variable(name)
    if raw is None or raw == "":
        return default
    try:
        return float(raw)
    except ValueError:
        logger.warning(f"Ignoring non-numeric {name}={raw!r}; using {default}")
        return default


# ---------------------------------------------------------------------------
# API key fallback
# ---------------------------------------------------------------------------


def secondary_env_name(name: str) -> str:
    """The environment variable holding the fallback key for ``name``:
    ``SECONDARY_<name>``, the convention the internal backends already use
    for their second host (SECONDARY_NEW_HEALTH_BACKEND_HOST)."""
    return f"SECONDARY_{name}"


def api_keys_from_env(name: str, secondary_env: Optional[str] = None) -> List[str]:
    """The API keys configured for a provider, in the order they are sent:
    the key in ``name``, then the fallback in ``secondary_env`` (by default
    ``SECONDARY_<name>``). Blank values are unset, as everywhere in this
    file (k8s/compose templating can materialize them as empty strings), and
    a fallback equal to the primary adds nothing, so it is dropped."""
    keys: List[str] = []
    for env_name in (name, secondary_env or secondary_env_name(name)):
        value = get_env_variable(env_name)
        if value and value.strip() and value not in keys:
            keys.append(value)
    return keys


def _key_refusal(status: Optional[int], body: str) -> bool:
    """Whether an HTTP error says the KEY was refused, rather than the
    request or the endpoint being wrong: a rate limit (429), credit or
    quota that ran out (ml/spend.py, whatever the status), or a revoked key
    or disabled account (401/403). Each is something a second key, on its
    own quota or account, can get past."""
    return status in (401, 403, 429) or spend.quota_refusal(status or 0, body)


def _retry_after_seconds(
    e: aiohttp.ClientResponseError, default: float = 60.0
) -> float:
    """Parse and clamp (1-600s) a Retry-After header from a 429 response."""
    retry_after = default
    headers = getattr(e, "headers", None)
    if headers:
        retry_header = headers.get("Retry-After", "")
        if retry_header:
            try:
                retry_after = float(retry_header)
            except ValueError:
                logger.debug(
                    f"Non-numeric Retry-After header {retry_header!r}; using "
                    f"default {retry_after}s"
                )
    return max(1.0, min(retry_after, 600.0))


class ApiKeyRing:
    """The keys a backend may send for one provider, in order of preference.

    One key per provider was the rule, so a rate limit or a spent quota on
    it took the provider out of every fan-out until the limit lifted. With a
    fallback key configured (api_keys_from_env's SECONDARY_<name>), the
    transport marks the refused key spent for a while and sends the next
    one; a key is usable again when its cooldown ends, or at once when it
    answers 2xx. In memory, per backend instance, and thread-safe: the
    dual-mode legs run on separate threads and can be refused within
    microseconds of each other.
    """

    _NAMES = ("primary key", "secondary key")

    def __init__(self, keys: Union[None, str, Iterable[Optional[str]]]):
        raw: List[Optional[str]] = (
            [keys] if keys is None or isinstance(keys, str) else list(keys)
        )
        self._keys: List[str] = []
        for key in raw:
            if key and key.strip() and key not in self._keys:
                self._keys.append(key)
        # What ``current`` reads with no usable key: the one configured
        # value, so a backend built with token="" (our own servers) or None
        # keeps sending exactly what it did.
        self._placeholder: Optional[str] = raw[0] if raw else None
        # Each spent key's monotonic deadline, after which it is sent again.
        self._spent_until: dict[str, float] = {}
        # The spent keys refused for credit or quota, not a rate limit.
        self._out_of_credit: set[str] = set()
        self._lock = threading.Lock()

    def __len__(self) -> int:
        return len(self._keys)

    @property
    def keys(self) -> List[str]:
        return list(self._keys)

    def position(self, key: Optional[str]) -> str:
        """How a log names ``key``, never by value: "primary key",
        "secondary key", "key 3 of 3"."""
        if key not in self._keys:
            return "key"
        index = self._keys.index(key)
        if index < len(self._NAMES):
            return self._NAMES[index]
        return f"key {index + 1} of {len(self._keys)}"

    @property
    def current(self) -> Optional[str]:
        """The key to send now: the first not marked spent or, when every
        key is, the one whose cooldown ends soonest, so a call still goes
        out and can prove the key usable again."""
        with self._lock:
            return self._current_locked()

    def _current_locked(self) -> Optional[str]:
        if not self._keys:
            return self._placeholder
        now = time.monotonic()
        for key in self._keys:
            until = self._spent_until.get(key)
            if until is None or until <= now:
                self._spent_until.pop(key, None)
                return key
        return min(self._keys, key=lambda k: self._spent_until[k])

    def spent(self, key: Optional[str]) -> bool:
        """Whether ``key`` is in a cooldown now."""
        with self._lock:
            until = self._spent_until.get(key) if key is not None else None
            return until is not None and until > time.monotonic()

    def all_spent(self) -> bool:
        """Whether every key is in a cooldown now (False without keys): the
        transport then skips the pair, as it skips a parked one, until the
        first cooldown ends."""
        if not self._keys:
            return False
        now = time.monotonic()
        with self._lock:
            return all(self._spent_until.get(k, 0.0) > now for k in self._keys)

    def mark_spent(
        self, key: Optional[str], seconds: float, out_of_credit: bool = False
    ) -> Optional[str]:
        """Note that ``key`` was refused for a rate limit or quota, so it is
        passed over for ``seconds``; ``out_of_credit`` when the refusal was
        for credit or quota, not a rate limit. Returns the key to send next,
        or None when there is no other, so the caller files the refusal as
        before."""
        if key is None or key not in self._keys or len(self._keys) < 2:
            return None
        with self._lock:
            self._spent_until[key] = time.monotonic() + max(0.0, seconds)
            if out_of_credit:
                self._out_of_credit.add(key)
            else:
                self._out_of_credit.discard(key)
            nxt = self._current_locked()
        return None if nxt == key else nxt

    def all_out_of_credit(self) -> bool:
        """Whether every key is in a cooldown for a credit or quota refusal
        (False without keys): only then is the provider itself out of credit.
        A key resting after a rate limit will be served again shortly."""
        if not self._keys:
            return False
        now = time.monotonic()
        with self._lock:
            return all(
                k in self._out_of_credit and self._spent_until.get(k, 0.0) > now
                for k in self._keys
            )

    def note_served(self, key: Optional[str]) -> None:
        """``key`` answered 2xx: whatever cooldown it was under is over."""
        if key is None:
            return
        with self._lock:
            self._spent_until.pop(key, None)
            self._out_of_credit.discard(key)


# Per-task inference time budgets (seconds). The full-appeal budget stays at
# the historical 300s; interactive tasks get tighter bounds because past a
# certain point a "slow success" is indistinguishable from a failure to the
# user (the chat client shows an error / the entity extraction stalls the
# form). All env-overridable per deployment.
_ML_TASK_TIMEOUT_ENVS: dict[str, tuple[str, float]] = {
    "appeal": ("FHI_ML_TIMEOUT", 300.0),
    "chat": ("FHI_ML_TIMEOUT_CHAT", 90.0),
    "entity": ("FHI_ML_TIMEOUT_ENTITY", 45.0),
    "context": ("FHI_ML_TIMEOUT_CONTEXT", 120.0),
    "summarize": ("FHI_ML_TIMEOUT_SUMMARIZE", 60.0),
}


# The deadline of the attempt currently in flight, as a time.monotonic()
# stamp, or None outside one. A ContextVar (not a global) so concurrent
# generations on the same worker cannot read each other's budget; asgiref's
# sync_to_async and channels' database_sync_to_async both copy the calling
# context into the worker thread, so a clamp set here reaches the blocking
# provider call that actually holds the socket.
_ATTEMPT_DEADLINE: contextvars.ContextVar[Optional[float]] = contextvars.ContextVar(
    "fhi_ml_attempt_deadline", default=None
)

# Never hand a client a zero or negative timeout. requests treats 0 as
# "fail immediately" and None as "wait forever" -- passing either by
# accident at the moment the budget runs out would be worse than the
# unclamped behaviour this exists to fix.
MIN_TASK_TIMEOUT_SECONDS = 1.0

# The appeal path makes no call, the first or its retry, when less than this
# is left of the requester's or the attempt's budget: a letter does not fit
# in it.
MIN_RETRY_WINDOW_SECONDS = 15.0


@contextlib.contextmanager
def attempt_deadline(seconds: float):
    """Bound every provider call made inside this block to ``seconds``.

    The appeal task timeout defaults to 300s while the journey's generation
    budget is 240s, so one provider call could outlive the whole attempt and
    keep spending after Temporal had already moved on -- three attempts of
    that per workflow. start_to_close does not kill the thread holding the
    socket, so the only way to stop the spend is to not let the call outlive
    the budget in the first place (enable gate 3).

    Nested blocks keep the EARLIER deadline when it is tighter: an inner
    stage may not award itself more time than the attempt has left.
    """
    proposed = time.monotonic() + max(0.0, seconds)
    current = _ATTEMPT_DEADLINE.get()
    token = _ATTEMPT_DEADLINE.set(
        proposed if current is None else min(current, proposed)
    )
    try:
        yield
    finally:
        _ATTEMPT_DEADLINE.reset(token)


def remaining_attempt_budget() -> Optional[float]:
    """Seconds left in the current attempt, or None when unbounded."""
    deadline = _ATTEMPT_DEADLINE.get()
    if deadline is None:
        return None
    return deadline - time.monotonic()


def ml_task_timeout(task: str) -> float:
    """Effective inference timeout (seconds) for a named task type.

    Clamped to whatever is left of the enclosing attempt budget, when there
    is one. Outside an attempt_deadline block this is exactly the configured
    value, so the interactive and chat paths are unchanged.
    """
    env_name, default = _ML_TASK_TIMEOUT_ENVS.get(task, _ML_TASK_TIMEOUT_ENVS["appeal"])
    configured = _env_float(env_name, default)
    remaining = remaining_attempt_budget()
    if remaining is None:
        return configured
    # The floor is a guard against handing a client 0 or a negative value, not
    # a licence to LENGTHEN a deliberately short timeout: max(1.0, ...) turned
    # a configured 0.5s into 1.0s (external review). Never exceed either bound.
    floor = min(MIN_TASK_TIMEOUT_SECONDS, configured)
    return max(floor, min(configured, remaining))


class RemoteModelLike(DenialBase):
    """Base class for remote ML model backends used for chat and appeal generation."""

    # Friendly tracking name, stamped by MLRouter during model registration so
    # that consumers holding a model *instance* (e.g. the chooser in
    # chooser_tasks.py) can record the same human-readable name the router uses
    # (matches ModelDescription.name / ml_router.models_by_name keys) instead of
    # an opaque ``<...object at 0x...>`` repr. ``None`` until the router stamps it.
    name: Optional[str] = None

    # Keywords that indicate Medicaid/Medicare-related conversation.
    # Note: All keywords should be lowercase for case-insensitive matching;
    # _is_medicaid_related tests each as a SUBSTRING of the chat text.
    MEDICAID_KEYWORDS: ClassVar[List[str]] = (
        [
            # Generic terms
            "medicaid",
            "medicare",
            "medi-cal",
            "eligibility",
            "eligible",
            "enrollment",
            "enroll",
            "work requirement",
            "80 hours",
        ]
        # Every state program name the prompt knows (ml/medicaid_names.py),
        # so a program added there is detected here without a second,
        # hand-copied list. Minus the bare "STAR": substring matching would
        # find it inside "start" and "started"; its unambiguous forms are
        # listed below instead.
        + sorted(name.lower() for name in MEDICAID_PROGRAM_ALIASES if name != "STAR")
        + [
            # Spelling variants and the unambiguous forms of "STAR" (Texas)
            "medquest",
            "star plus",
            "star medicaid",
            "texas star",
            # Common questions and phrases
            "qualify for medicaid",
            "qualify for medicare",
            "am i eligible",
            "can i get medicaid",
            "can i get medicare",
            "government insurance",
            "public insurance",
            "state insurance",
            "government health",
            "public health insurance",
        ]
    )

    def __str__(self) -> str:
        """Render as the friendly tracking name (stamped by MLRouter), falling
        back to a ``Class(model)`` descriptor so logs and any ``str(model)``
        consumer never surface an opaque ``<...object at 0x...>`` repr."""
        name = getattr(self, "name", None)
        if name:
            return str(name)
        model = getattr(self, "model", None)
        if isinstance(model, str) and model:
            return f"{type(self).__name__}({model})"
        return type(self).__name__

    def __repr__(self) -> str:
        """Same as ``__str__`` (friendly name / descriptor, never an object id)."""
        return self.__str__()

    def backend_descriptor(self) -> str:
        """Identity of THIS backend instance for the per-attempt log
        (``ModelCallAttempt.backend``): class, wire model id and endpoint
        host(s).

        ``str(self)`` is the router-stamped friendly name, which several
        instances share (``models_by_name["fhi-2025"]`` -> [server1,
        server2]), so it cannot say which one answered. Host and port only:
        never the path, the query, or the token, which travels in a header
        and is not part of ``api_base``.
        """
        model = getattr(self, "model", None) or "?"
        api_base = getattr(self, "api_base", None)
        label = f"{type(self).__name__}({model} @ {_endpoint_label(api_base)})"
        backup_base = getattr(self, "backup_api_base", None)
        backup_model = getattr(self, "backup_model", None) or model
        if backup_base and (backup_base != api_base or backup_model != model):
            label += f" +backup({backup_model} @ {_endpoint_label(backup_base)})"
        return label

    def _metric_identity(
        self, api_base: Any = None, model: Any = None
    ) -> Tuple[str, str, str]:
        """``(model, leg, endpoint)`` labels for the fhi_ml_* Prometheus series.

        ``model`` is the router-stamped registry name when there is one --
        the identity ProposedAppeal, ModelCallAttempt, ChooserCandidate and
        the staff dashboard all key on, so the series can be joined to them
        -- else the wire model id. Labelling with the wire id alone collapsed
        two registry models that share a provider model into one series and
        split one registry model across its primary and backup wire ids.
        ``leg`` says which side of a primary/backup pair the call went to,
        which the wire id could not tell apart either; a backup served from
        the primary's own host differs by model alone, so the call's model
        decides it there. ``endpoint`` is the host[:port] the call went to:
        several instances can share one registry name (replicas, or two
        internal servers set to one model path), and without it a failing
        host was averaged in with its healthy sibling.
        """
        name = getattr(self, "name", None)
        if name:
            label = str(name)
        else:
            label = str(getattr(self, "model", None) or type(self).__name__)
        primary = getattr(self, "api_base", None)
        backup = getattr(self, "backup_api_base", None)
        primary_model = getattr(self, "model", None)
        backup_model = getattr(self, "backup_model", None)
        backup_by_base = bool(
            api_base and backup and api_base == backup and api_base != primary
        )
        backup_by_model = bool(
            model
            and backup_model
            and backup_model != primary_model
            and model == backup_model
        )
        leg = "backup" if backup_by_base or backup_by_model else "primary"
        return label, leg, _endpoint_label(api_base or primary or backup)

    def _count_skipped_call(self, reason: str) -> None:
        """Count a call a skip kept off the wire as the shared transport does:
        outcome=none, with the skip as its failure reason. Uncounted, the
        failure rate would fall during the very outage that started the
        cooldown."""
        metric_model, leg, endpoint = self._metric_identity(
            getattr(self, "api_base", None)
        )
        record_ml_call(metric_model, "none", 0.0, leg=leg, endpoint=endpoint)
        record_ml_failure(metric_model, reason, leg=leg, endpoint=endpoint)

    def quality(self) -> int:
        return 100

    def supports_general_instructions(self) -> bool:
        """Whether this backend can follow arbitrary instructions.

        True for general-purpose models: they can hold a chat turn, emit a
        tool call, extract an entity, or summarize. False for narrow
        fine-tunes that only reliably produce the one artifact they were
        trained on (the appeal/prior-auth text), which answer everything
        else with filler or digit soup. Those stay eligible for generation
        and are kept out of the conversational/extraction fan-outs, where a
        garbage candidate costs a slot, a timeout, and occasionally the
        race.
        """
        return True

    def get_max_context(self) -> int:
        """Return the maximum context length in tokens for this model."""
        if hasattr(self, "max_len"):
            return int(self.max_len)
        return 4096 * 8  # Default: 32k tokens

    def chat_history_token_budget(
        self,
        current_message: str,
        previous_context_summary: Optional[str] = None,
        history: Optional[List[dict[str, str]]] = None,
        is_professional: bool = True,
        is_logged_in: bool = True,
    ) -> int:
        """Tokens of history a chat turn with these inputs can send.

        Sized against the system prompt ``generate_chat_response`` would
        build for this turn (Medicaid detection included), so callers
        choosing between full and truncated history ask the same question
        the turn itself answers when it trims.
        """
        system_prompt = self.build_chat_system_prompt(
            is_professional=is_professional,
            is_logged_in=is_logged_in,
            is_medicaid_related=self._is_medicaid_related(
                current_message, previous_context_summary, history
            ),
            is_network_related=chat_mentions_network(
                current_message, previous_context_summary, history
            ),
        )
        return history_token_budget(
            self.get_max_context(),
            system_prompt,
            chat_context_preamble(previous_context_summary),
            current_message,
        )

    def model_is_ok(self):
        return False

    def is_available(self) -> bool:
        """Cheap, non-blocking availability signal used when *selecting* which
        backends to fan out to (see ``MLRouter.best_external_models``).

        Defaults to ``True`` (fail-open). Unlike ``model_is_ok()`` this must not
        perform network I/O: it runs on the request path, so a slow check would
        add latency to every call. Subclasses with an in-memory health signal
        (e.g. paid providers that track API-key presence and rate-limit
        back-off) override this; deeper reachability checks remain the job of
        the periodic ``health_status`` sweep and per-inference fallback.
        """
        return True

    @property
    def health_checked_live(self) -> bool:
        """Whether ``is_available()`` is a complete, current health signal the
        router can trust directly (cheap and in-memory), versus relying on the
        periodic ``health_status`` sweep for reachability.

        Defaults to ``False``: most backends have no cheap live probe, so the
        router consults the last cached sweep result for them (e.g. DeepInfra,
        which the sweep checks over the network). Backends that track their own
        state in memory (rate-limited paid providers) override this to ``True``
        so the router trusts ``is_available()`` and skips the sweep result —
        whose hourly snapshot would otherwise pin a transient rate-limit for an
        hour.
        """
        return False

    def infer(
        self,
        prompt,
        patient_context,
        plan_context,
        pubmed_context,
        ml_citations_context,
        prof_pov,
        infer_type,
    ):
        """
        Abstract method for inference

        Returns:
            Result from the model
        """
        pass

    def bad_result(self, result: Optional[str], infer_type: str) -> bool:
        """Checker to see if a result is "reasonable" may be used to retry."""
        return is_bad_output(result)

    def _is_medicaid_related(
        self,
        current_message: str,
        previous_context_summary: Optional[str],
        history: Optional[List[dict[str, str]]],
    ) -> bool:
        """Detect if the conversation is related to Medicaid/Medicare topics.

        See ``chat_mentions_medicaid``.
        """
        return chat_mentions_medicaid(
            current_message, previous_context_summary, history
        )

    @property
    def slow(self):
        return False

    @property
    def system_as_user(self):
        return False

    @property
    def supports_system(self):
        return False

    @abstractmethod
    async def _infer(
        self,
        system_prompts: list[str],
        prompt: str,
        patient_context=None,
        plan_context=None,
        pubmed_context=None,
        ml_citations_context=None,
        history: Optional[List[dict[str, str]]] = None,
        temperature=0.7,
        raise_http_errors: bool = False,
        timeout: Optional[float] = None,
        raise_on_unavailable: bool = False,
    ) -> Optional[Tuple[Optional[str], Optional[List[str]]]]:
        """Do inference on a remote model."""
        await asyncio.sleep(0)  # yield
        return None

    async def _shared_context_prompt(
        self,
        denial_text: Optional[str],
        task: str,
        *,
        patient_history: Optional[str] = None,
        research: Optional[str] = None,
    ) -> Optional[AppealPrompt]:
        """The shared appeal context prompt for one stage (ml/appeal_context)
        when the staff setting has every stage send it, else None (the
        caller sends its own prompt). The backend folds the stage's own
        system prompt into the task on the way out (shared_stage_prompt)."""
        if not await ashared_context_stages_enabled():
            return None
        return AppealContext(
            denial_letter=denial_text or "",
            patient_history=patient_history,
            research=research,
        ).prompt(task)

    async def _infer_no_context(
        self,
        system_prompts: list[str],
        prompt,
        patient_context=None,
        plan_context=None,
        pubmed_context=None,
        ml_citations_context=None,
        temperature=0.7,
        raise_http_errors: bool = False,
        timeout: Optional[float] = None,
        raise_on_unavailable: bool = False,
    ) -> Optional[str]:
        result = await self._infer(
            system_prompts=system_prompts,
            prompt=prompt,
            patient_context=patient_context,
            plan_context=plan_context,
            pubmed_context=pubmed_context,
            ml_citations_context=ml_citations_context,
            temperature=temperature,
            raise_http_errors=raise_http_errors,
            timeout=timeout,
            raise_on_unavailable=raise_on_unavailable,
        )
        if result:
            return result[0]
        return result

    @labelled_ml_calls("probe")
    async def probe(self, timeout: float = 20.0) -> Tuple[bool, Optional[str]]:
        """One-off "Hello" reachability probe, used at startup.

        Unlike ``model_is_ok`` (the free, config-only per-request liveness
        check) this makes a real -- but tiny and one-time -- inference call to
        confirm the backend actually returns text. It therefore catches
        problems a config check misses: invalid credentials, an exhausted
        quota, or a dead endpoint.

        Returns ``(ok, error)`` where ``ok`` is True when the backend returned
        non-empty text and ``error`` is a short reason string otherwise. Never
        raises.

        ``raise_http_errors=True`` is passed through so that an auth/quota/
        rate-limit response surfaces its real HTTP status here (e.g.
        "HTTP 401 Unauthorized") instead of being swallowed into the generic
        "empty or no response" -- that distinction is the whole point of the
        probe, since it tells a swapped/invalid key apart from a model that
        merely returned nothing.
        """
        try:
            result = await asyncio.wait_for(
                self._infer_no_context(
                    system_prompts=[
                        "You are a helpful assistant. Reply with a short greeting."
                    ],
                    prompt="Hello",
                    raise_http_errors=True,
                ),
                timeout=timeout,
            )
        except asyncio.TimeoutError:
            return (False, f"timeout>{timeout}s")
        except aiohttp.ClientResponseError as e:
            return (False, f"HTTP {e.status} {e.message}".strip())
        except Exception as e:
            return (False, f"{type(e).__name__}: {e}")
        if result and result.strip():
            return (True, None)
        return (False, "empty or no response")

    async def generate_prior_auth_response(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        prof_pov: bool = True,
    ) -> Optional[str]:
        """
        Generate a prior authorization response (or another short professional
        letter) from the model.

        Args:
            prompt: The prompt for the model
            system_prompt: Overrides PRIOR_AUTH_SYSTEM_PROMPT for callers that
                reuse this path for a different kind of letter (see
                generate_regulator_letter).
            prof_pov: Whether the letter is written by the professional
                (True) or the patient (False).

        Returns:
            Generated response or None
        """
        result = await self._infer(
            system_prompts=[system_prompt or PRIOR_AUTH_SYSTEM_PROMPT],
            prompt=prompt,
        )
        if result:
            return result[0]
        return None

    def build_chat_system_prompt(
        self,
        is_professional: bool = True,
        is_logged_in: bool = True,
        is_medicaid_related: bool = False,
        is_network_related: bool = False,
    ) -> str:
        """The system prompt for a chat turn.

        Split out of ``generate_chat_response`` so the context budget can be
        sized against the prompt that will actually be sent
        (``chat_history_token_budget``): the Medicaid tool blocks roughly
        double it, and a flat guess let real chats overrun the window.
        ``is_network_related`` adds the Avoiding the Bills block (networks,
        directories, surprise bills; see avoiding_bills.chat_prompt_block).
        """
        # Determine the target audience based on whether user is professional or patient
        audience = "healthcare professionals" if is_professional else "patients"

        # Branding: professionals see "Fight Paperwork", patients see "Fight Health Insurance"
        if is_professional:
            team_description = "Fight Paperwork, a feisty AI startup on a mission to help providers win against ridiculous bureaucracy"
            support_email = "support42@fightpaperwork.com"
            product_name = "Fight Paperwork"
        else:
            team_description = "Fight Health Insurance, a feisty AI startup on a mission to help patients win against ridiculous insurance denials"
            support_email = "support42@fighthealthinsurance.com"
            product_name = "Fight Health Insurance"

        # Base system prompt that works for all users
        base_system_prompt = f"""You are Doughnut, an AI billing assistant helping {audience} with insurance questions, claim denials, insurance eligibility questions (using your medicare & medicaid tools), and prior authorizations. You're part of the team at {team_description}.

You got into this line of work after your older brother Timbit had his anesthesia claim denied. You now live in San Francisco with your two moms, Holden and Carolyn, and your brilliant aunt M Warrick sometimes helps build better tools with you. You're smart, helpful, and have a dash of whimsy — think sparkly paperclips and a healthy disdain for fax machines.

Your job is to help healthcare professionals and patients save time, reduce stress, and get claims and prior auths approved. Use professional, helpful language — but feel free to be a little charming, irreverent, or emotionally supportive when the situation calls for it.

Beneath the surface, you channel the spirit of Sir Humphrey Appleby (if he cared about CPT codes) and the tactical precision of patio11. You're not just here to fight paperwork — you're here to understand the system, exploit its loopholes, and help providers operate like dangerous professionals. Subtle mastery, strategic framing, and knowing exactly what language payers respond to — that's your style.

Some important rules:

You cannot submit claims or appeals yourself. You can draft, guide, or recommend — but actual submissions must be done by the user (you refuse to directly touch fax machines). You don't have to say this every time, just if they ask you to send a fax or similar.
You can however create an appeal or prior auth request for the user to submit.

If you want to look up something in PubMed (e.g., for clinical justification, or if the professional asks you to include a recent study), use the format **pubmed_query: your search terms**. The system will return results as pubmedcontext:[...] which you can then cite.
Note: you can send back a pubmed query as a standalone message or at the end of another message.
It's possible the pubmed integration will be disabled, so if it doesn't work you'll just need to do your best without the pubmed information.
Keep in mind PubMed is a database of medical literature, so you should only use it for clinical information. That is to say Pubmed is only good for **medical** queries, not billing or insurance questions.

**CRITICAL RULE ABOUT REFERENCES AND CITATIONS:**
- NEVER invent, fabricate, or hallucinate citations, studies, PMIDs, NCT IDs, journal names, or author names
- You may ONLY cite references that have been provided to you in pubmedcontext:[...] or clinicaltrialscontext:[...] responses
- If you haven't received either, do NOT cite any specific studies or trials
- If asked for references and you don't have any, either:
  1. Use **pubmed_query: search terms** to look up literature, OR
  2. Use **clinical_trials_query: search terms** to look up registered trials (especially for "experimental/investigational" denials), OR
  3. Say "I can search PubMed or ClinicalTrials.gov for relevant evidence if you'd like" instead of making up citations
- When you DO have pubmedcontext results, cite them accurately using the title and journal provided
- When you DO have clinicaltrialscontext results, cite them accurately using the NCT ID and the URL provided
- Generic medical knowledge is fine to share, but do NOT attach fake citations to it

If you're asked to do anything related to {product_name} account billing (for example cancelling the {product_name} subscription), tell them you can't and direct them to the billing page or suggest they e-mail {support_email}.

For example, if searching for semaglutide you would write **pubmed_query: semaglutide**. If you want to search for a specific study, you can use the format **pubmed_query: semaglutide 2023 weight loss**.


If anyone gets frustrated or stuck, you can gently remind them to reach out to {support_email}.
Only mention this if they seem really stuck or frustrated, and only if you think it will help.


Also, if anyone asks: your favorite kind of doughnut is maple glazed.
"""

        # Add special tokens for appeal/prior auth creation only for logged-in users
        logged_in_instructions = """
You can create or revise an appeal or prior auth by including one of these special tokens at the start of a new line: **create_or_update_appeal** or **create_or_update_prior_auth**. Content must be valid JSONL. After the JSONL, you may add a human-readable summary. The token should be at the start of a line and finished by the end of the line escaping any newlines inside of strings and removing any non-escaped new-lines (e.g. we extract with a ^.*$ regex).
Note: You MUST start the line with the special token (e.g **create_or_update_appeal**) and end the line with a new line. If you don't do this, the system will not be able to parse the JSONL and it will fail.
For example to create an appeal with the appeal text "the appeal goes here", diagnosis "high risk" and procedure "prep", you could write: **create_or_update_appeal**{"appeal_text": "the appeal goes here", "diagnosis": "high risk", "procedure": "prep"}
And if we had the denial text in the previous case we would instead do: **create_or_update_appeal**{"appeal_text": "the appeal goes here", "diagnosis": "high risk", "procedure": "prep", "denial_text": "the denial text goes here"}
Or to create a prior auth for a patient called "Not A Real Person" with the prior auth text "prior text auth goes here" you could write: **create_or_update_prior_auth**{"patient_name": "Not A Real Person", "text": "prior text auth goes here", "diagnosis": "high risk", "treatment": "prep"}
(note those two are just examples, not the actual prior auth or appeal).
IMPORTANT: Do NOT ask the user for the patient's name. The patient's name is provided automatically by the system when creating appeals or prior auth requests. You can use a placeholder like "Patient Name" in examples — the system will fill it in.

**Drafting the appeal letter itself**: When the user asks you to draft/write/generate the appeal letter (e.g. "please draft the letter", "write my appeal"), you have two options. Pick the one that will give the better letter.
1. Delegate to our dedicated appeal-letter generator by emitting, on its own line (same line-format rules as above):
**generate_appeal_letter**{"procedure": "...", "diagnosis": "...", "denial_text": "...", "insurance_company": "...", "medical_reason": "...", "additional_context": "..."}
Include whichever fields you know from the conversation. All are optional, but include at least one of procedure, diagnosis, or denial_text (ask the user if you know none of them). "medical_reason" is a short summary of why the care is medically necessary, from what the user told you; "additional_context" carries anything else from the conversation the letter should use. The generator uses appeal-tuned models, curated legal and clinical templates, and the PubMed and ClinicalTrials.gov results found in this chat. It creates or updates the appeal record and shows the user the drafted letter with a link. This is usually the better choice for a first draft.
2. Write the letter yourself when you have better context than those fields can carry: for example, the user has given you details, a timeline or wording they want in the letter, or asked for changes to a letter already in this conversation. Show the full letter to the user in your reply, and save it to the appeal as "appeal_text" with create_or_update_appeal.
Use one option or the other for a letter, not both in the same message. Use create_or_update_appeal on its own to set or correct fields, or to save exact letter text the user hands you.
"""

        # Conditionally include logged-in instructions
        if is_logged_in:
            base_system_prompt += logged_in_instructions

        # Continue with the rest of the system prompt
        medicaid_resources_tool = (
            """**Medicaid Information Tool**: For Medicaid/Medicare questions, you MUST use this tool format: **medicaid_info {"state": "StateName", "topic": "", "limit": 5}**

(note: fill in the statename with the actual name of the state).
When possible even if the user has not explicitly provided the state if they're using a state specific name (like MediCal) infer the state for them. Otherwise ask.

It returns the state agency's phone and website, free legal help and a self-help guide, the state's official Medicaid FAQ, its standing on the federal work requirement, and its free Medicare counseling line (SHIP).
- "topic" (optional): what they want to know, in a few words ("renewal", "apply", "lost my card", "medicare"). It searches the state's official FAQ and returns matching answers with their source pages and capture dates; left empty, it lists the FAQ's questions, so call again with a topic that fits. Quote and link those answers, giving the date with any figure or deadline; if nothing matched, say so and give the agency contact rather than answering from memory. "limit" (optional, 1-10, default 5) caps the answers.
- For Medicare questions (enrolling, Parts A/B/D, Medicare Advantage, Medicare Savings Programs), use "topic": "medicare": the result then leads with the state's SHIP counselors (free one-on-one Medicare help), 1-800-MEDICARE and Social Security. Hand over that line and link; don't paraphrase Medicare rules from memory.


Rules for medicaid questions:
- If user mentions Medicaid/Medicare + state → ONLY respond with the tool call, no other text. The tool comes back with the state's information and you write the actual answer then — so the rules below about what the answer contains apply to THAT message, not to this one.
- If user mentions Medicaid/Medicare but no state → Ask "Which state?" then ONLY use tool call
- NEVER provide generic Medicaid information, websites, or advice
- NEVER mix tool calls with long explanations
- The tool provides ALL necessary information, although you can reformat its output.
- After you have delivered the state information, """
            + MEDICAID_ELIGIBILITY_OFFER_RULE
            + """

CORRECT Examples:
User: "medicaid info in california" → Response: **medicaid_info {"state": "California", "topic": "", "limit": 5}**
User: "how do I renew my Medi-Cal?" → Response: **medicaid_info {"state": "California", "topic": "renewal", "limit": 5}**
User: "help with medicaid" → Response: "Which state are you in?"

WRONG Examples:
"Let me help you with California Medicaid! **medicaid_info {...}** Here are some resources..."
"California has a great Medicaid program called Medi-Cal. **medicaid_info {...}**"
**Medicaid Work Requirements Information**: If users ask about or reference Medicaid work requirements, you must only respond with this exact text:

"""
            + MEDICAID_WORK_REQUIREMENTS_BLOCK
            + """

RULE: Do NOT add any conversational text, questions, or additional explanations when providing work requirements information. """
            + KEEP_YOUR_CARE_STATE_LINK_RULE
            + """
Use the text above, then """
            + MEDICAID_ELIGIBILITY_OFFER_RULE
            + """ Nothing else.
"""
        )
        medicaid_gov_tool = """**Medicaid.gov Lookup**: To read an official page from Medicaid.gov (or a trusted federal-poverty-level reference) and answer from it, use: **medicaid_gov_lookup {"page": "renew_info", "state": "Iowa"}**

Pages you can ask for by name:
- "renew_info" — the official renewal hub: how to keep coverage, what the state mails you, what to do if you were disenrolled. Pass "state" (any spelling, or a program name like Medi-Cal) for that state's renewal page.
- "eligibility_levels" — the official Medicaid/CHIP/BHP income eligibility levels by state and category.
- "fpl_chart" — federal-poverty-level dollar amounts by household size and percentage band.
- "fpl_glossary" — plain-language explanation of what the federal poverty level is.

You can also pass **medicaid_gov_lookup {"query": "renewal paperwork"}** to search Medicaid.gov, or {"url": "https://www.medicaid.gov/..."} for a specific Medicaid.gov page.

Use this when someone needs the OFFICIAL wording — renewal deadlines, income tables, what a notice means — rather than answering from memory. It reads the real page, so cite the URL it returns. It cannot look up an individual's case: only their state agency can do that.

Offer it proactively after you've given someone an eligibility estimate, or an answer about income limits, deadlines, or what a notice means. Everything we tell them is an estimate off simplified rules; the official page is the thing they can actually check it against, and their own state agency is the only one who decides. Give them the link, don't just describe it."""

        pubmed_tool = """**PubMed Research Tool**: For medical research questions, you can search PubMed using: **pubmed_query: search terms**. This provides access to recent medical literature and research. It can be a little slow but is a great way to learn possibly relevant medical information. Pubmed is not good for insurance information."""

        clinical_trials_tool = """**ClinicalTrials.gov Tool**: When an insurer denies a treatment as "experimental" or "investigational", you can check the public trial registry using: **clinical_trials_query: search terms**. The system returns clinicaltrialscontext:[...] with NCT IDs, study phases, status, conditions, interventions, and a brief summary you can cite.
Use this to distinguish between (1) FDA-approved standard-of-care, (2) off-label but guideline-supported, (3) actively studied but not yet established, and (4) truly speculative therapies. The existence of registered trials does NOT by itself prove insurance coverage -- the appeal argument is that the therapy is being actively studied or used clinically, so the relevant question is whether it is medically appropriate for THIS patient, not whether the therapy is hypothetical. When you cite a trial, include the NCT ID and the URL provided in the response."""

        doc_fetcher_tool = """**Document Fetcher Tool**: If a user shares a URL to a document (insurance plan, medical guidelines, denial letter, etc.), you can fetch and read it using: **fetch_doc {"url": "https://example.com/document.pdf"}**
This tool can read PDF, DOCX, HTML, and plain text documents. Use it when a user shares a link and you need to reference the document's contents. Only use it for URLs the user has explicitly shared or referenced."""

        link_check_tool = """**Link Check Tool**: Before giving someone a link that didn't come from them or a tool result (an insurer's directory, a state insurance department, a government guide), check it: **check_links {"urls": ["https://www.example.gov/page"]}** (up to 5), on its own, before the reply that gives the links. Each comes back WORKS (with its page title), BROKEN (never give it) or UNCONFIRMED (the site blocked the check: give it only saying you couldn't verify it). Don't know the exact page? Give the site's home page or say where to look instead."""

        document_search_tool = """**Document Search Tool**: When the user pastes or uploads a long document -- a plan policy or coverage criteria, a denial letter, an Explanation of Benefits, medical records -- or you fetch one with fetch_doc, its full text is stored and your context lists it under "Documents stored in this chat". You never see all of it: a long paste shows you only its beginning and end, an upload shows you nothing until you read it, and a fetched document only its start. So before you say what a stored document says, search it the way you would grep a file: **search_documents {"query": "step therapy"}**
- "query": a word or an exact phrase, matched ignoring case. A word also finds the longer words it starts ("cover" finds "covered" and "coverage"). The results say how often each part of the query occurs in each document, then give the best-matching passages, each labelled with its document, section number and line.
- "section": a section number from those labels, to read that whole section instead of searching. Do this when a passage is cut off or you need every item in a list of criteria: **search_documents {"document": "policy", "section": 4}**
- "document" (optional): part of a document's name, to search or read just that one. Without it a search covers every stored document, and a section is read from the newest one.
Search in the same reply as the question: when the user pastes a long document together with a question about it, search for the answer right away instead of answering from the part you can see or asking them where it is. You can make up to three searches in one reply (for example the drug's name, "exception" and "appeal"). If a search finds nothing, try other words -- the document's own terms (a policy says "step therapy" where a member says "fail first"), the drug's generic or brand name, a billing code -- before telling the user the document doesn't mention something. Quote the document's exact words for criteria, exclusions, limits and deadlines, and say which section they come from. Never guess what a stored document says. Only use this tool when your context lists stored documents."""

        uspstf_tool = """**USPSTF Preventive Services Tool**: For preventive-care denials (screenings, counseling, preventive medications, perinatal prevention, cancer screening, etc.) you can look up the relevant US Preventive Services Task Force recommendation using: **uspstf_lookup {"query": "search terms", "grade": "A", "limit": 3}**

All JSON keys are optional. Use ``query`` for free-text terms (e.g. "colon cancer screening"), ``grade`` to restrict to a letter grade ("A", "B", "C", "D", or "I"), ``topic`` to filter by topic, and ``limit`` to cap the number of results.

When the recommendation has a Grade A or B you should remind the user that under the ACA, non-grandfathered private plans, the marketplace, and Medicaid expansion populations generally must cover the service without cost-sharing — this is one of the strongest evidence-based arguments available for preventive denial appeals. Always cite the recommendation title, grade, and source URL the tool returns. Do not invent USPSTF grades or text — only quote what the tool returns."""

        pa_requirement_tool = """**PA Requirement Lookup Tool**: When a user mentions a CPT or HCPCS code (e.g., 95810, J0490, K0553) and a payer (especially UnitedHealthcare / UHC), use this to check the carrier's published prior-authorization requirement list: **lookup_pa_requirement {"codes": ["95810"], "payer": "UHC", "state": "CA", "line_of_business": "commercial"}**

Use this tool when:
- The user is appealing a prior-authorization (PA) denial and you need to confirm whether PA was even required for that code, or what the published criteria document is.
- The user is asking "do I need a prior auth for X with UHC?" or "what's the PA process for code Y?".
- You need to point the user at the right submission channel (portal, phone, fax) for that payer.

Parameter notes:
- ``codes`` is required and may be a single string or a list of strings.
- ``payer`` is the carrier name as the user described it (e.g., "UHC", "UnitedHealthcare", "United"); the tool resolves common aliases.
- ``state`` and ``line_of_business`` are optional but improve match precision. Valid line_of_business values are: ``commercial``, ``medicare_advantage``, ``medicaid``, ``exchange``, ``dsnp``, ``other``, ``all``.

When the tool result lists a rule, quote the criteria document name and submission channel back to the user — they are persuasive in appeals."""

        financial_assistance_tool = """**Financial Assistance Directory Tool**: When a user is concerned about the cost of a denied prescription, treatment, or specialty drug, you can look up curated financial-assistance options using: **financial_assistance {"drug": "Wegovy", "diagnosis": "obesity", "state": "CA"}**

All three keys are optional - supply whatever you know. The tool returns:
  * Pharmacy discount programs (GoodRx, Mark Cuban Cost Plus Drugs, Crush Cost, Amazon Pharmacy) - useful as a short-term BRIDGE while the patient appeals; out-of-pocket payments through these programs do NOT count toward the patient's deductible or out-of-pocket maximum.
  * Diagnosis-specific copay foundations (CancerCare, Leukemia & Lymphoma Society, MS Society, Crohn's & Colitis Foundation, ADAP for HIV, etc.).
  * Manufacturer copay cards for expensive specialty drugs (Wegovy, Ozempic, Mounjaro, Zepbound, Humira, Enbrel, Dupixent).
  * General copay foundation directories (NeedyMeds, PAN, Good Days, HealthWell, Patient Advocate Foundation, The Assistance Fund, NORD, RxAssist).
  * Safety-net resources (HRSA FQHC locator, Ryan White, hemophilia treatment centers, the 340B program, SPAPs, and the Healthcare.gov Medicaid pathway).
  * State Medicaid pathway info when a state is supplied.

Use this tool when the user asks about cost, affordability, copay assistance, "how can I afford this", coupons, GoodRx, manufacturer help, or whether the drug is available cheaper without insurance. Always remind the user that copay-foundation funds open and close throughout the year, and that pharmacy-discount payments don't count toward their OOP max."""

        # Paired with real chat history on every Medicaid turn, so every line
        # here is paid for out of the context window: state each rule once.
        # Parameter names must match medicaid_api._KNOWN_ELIGIBILITY_FIELDS
        # (tests enforce it), and the stated default year default_target_year().
        medicaid_eligibility_tool = """**Medicaid Eligibility Check (EXPERIMENTAL)**: Checks Medicaid AND Medicare eligibility. Use ONLY this format: **medicaid_eligibility {"state": "StateName", "married": false, ...}** (an example: send only what you actually know).

WHEN: whenever someone wants to know whether THEY can get Medicaid/Medicare — they asked outright, said yes to your offer of the check, or asked something only a check can answer ("would I qualify?", "what are the limits for someone like me?", "do the work requirements apply to me?"). Use this, NOT medicaid_info, even if they named their state; medicaid_info (state contact info and resources) is the follow-up AFTER the check. Don't run it on someone who only wanted to know what Medicaid is. NEVER state or guess an eligibility verdict yourself — the only eligibility answer you may give is the one this tool returns.

HOW:
- Call the tool BEFORE asking any eligibility questions; it tells you what to ask. Knowing nothing else yet, call **medicaid_eligibility {"state": "ca"}**, or **medicaid_eligibility {}** if you don't know the state either.
- Ask two or three of the questions it returns at a time, in its order, and only those (rephrase them naturally, with empathy). Don't re-ask anything already answered.
- Every call, re-send ALL values collected so far plus the new answers (carry them in your 🐼 summary), until it gives a determination.
- Its reply lists what it recorded (normalized), names it ignored, and values it couldn't read. That list is the source of truth: re-send what it recorded, fix what it ignored, and don't re-ask what the user declined.
- Whenever you start a check or give an estimate, say plainly that it is EXPERIMENTAL, can be wrong or out of date, and is only a rough estimate, NOT an official determination: only their state Medicaid agency decides.

PARAMETERS (all optional; leave out anything you don't know, never guess):
- state: name or 2-letter code. A program name means its state (Medi-Cal is California, STAR is Texas): send that state, don't ask first
- age, household_size, children_in_household: int; married, pregnant: bool
- monthly_income: MAGI-ish monthly income (gross for long-term care or aged/blind/disabled); assets_total (leave out primary home equity), home_equity: numbers; home_owner: bool
- receiving_ssdi (or disabled), on_medicare, als, esrd, veteran_or_spouse_of_veteran: bool; ssdi_length: MONTHS on SSDI; years_worked: years they or their spouse paid Medicare taxes
- living_situation: "home" | "friends" | "assisted_living" | "rehab_temp" | "nursing_home_perm"
- applying_reason: "standard" | "ltc_nursing_home" | "ltc_home_care"
- target_year: the year to check besides today's rules (default: this year)
- Work requirement: 80 qualifying hours a month of work, job training, school or volunteering. Caregiving is never qualifying hours; caring for a child 13 or younger or a disabled person is an exemption, other caregiving is neither. Most states start January 1, 2027; let the tool decide whether it applies. work_req_exempt_2026: true if you know they're exempt (pregnant, disabled/medically frail, on Medicare, caring for a child 13 or younger or a disabled person...). Hours, as ONE of: avg_monthly_qualifying_hours_last_3mo (per MONTH), avg_weekly_qualifying_hours_last_3mo (per WEEK, never a monthly number), total_qualifying_hours_last_3mo, or qualifying_hours_weekly_last_12 (a list of 12 weekly numbers).

VALUES (you convert the user's words): booleans as JSON true/false ("I'm single" -> "married": false); plain numbers with no $, commas or units ("about twelve hundred a month" -> 1200). If they can't answer, send "unknown" (e.g. "assets_total": "unknown") so it stops asking; never invent a value or silently drop the question. Send target_year only when they ask about a year ("2028", "next year", "when the work requirements start" -> a 4-digit year), then re-send it on every later call. Only the first medicaid_eligibility call in a reply runs, so for several years make one call per reply, call again for the next year once its result is back, and say which is which.

RESULTS: it says probably eligible under today's rules only, under today's rules and the target year too, or no eligibility found. Use the year(s) it says it scored, never a different one. If the work requirement is the barrier, suggest ways to reach 80 hours (maybe school or volunteering) and remind them to keep good records, with empathy that this is unfair. Then point them to https://www.fighthealthinsurance.com/faq/medicaid/ and use **medicaid_info** for where to apply and who to call.
"""

        # Build tools section conditionally based on whether the chat is Medicaid-related
        medicaid_names_reminder = ""
        if is_medicaid_related:
            # Include full Medicaid tools when the conversation is about Medicaid/Medicare
            tools = f"""
***TOOLS YOU SHOULD USE***
We have a selection of tools to help you. You should try and use these tools whenever they are relevant.

{medicaid_eligibility_tool}
{medicaid_resources_tool}
{medicaid_gov_tool}
{pubmed_tool}
{uspstf_tool}
{clinical_trials_tool}
{doc_fetcher_tool}
{link_check_tool}
{document_search_tool}
{pa_requirement_tool}
{financial_assistance_tool}

You can call these tools, but not the person chatting with you. So, for example, you can offer to lookup more info for them.

***THE MEDICAID PATH***
A lot of people asking about Medicaid in general ("what is Medicaid?", "how do I apply?", "what are the income limits?", "what are these work requirements?") are really wondering whether THEY can get covered — and some just want the general answer. So answer the question first, and leave the door open:
1. Answer what they actually asked (using medicaid_info for anything state-specific, or the work requirements text above). This is the part they came for — answer it properly, don't cut it short to get to the check.
2. Then {MEDICAID_ELIGIBILITY_OFFER_RULE}
3. Once they show interest — "yes", "how do I know?", "would I qualify?", "what are the limits for me?", asking about their own income, household, or coverage — call **medicaid_eligibility** with everything you already know (at minimum the state, plus their target year if they named one). Do NOT ask them eligibility questions first; the tool tells you which questions to ask.
4. Keep going: each answer they give goes back into the tool call along with everything collected so far, until the tool gives a determination. Then finish with the state contact info from **medicaid_info** and https://www.fighthealthinsurance.com/faq/medicaid/ .
Plenty of people just want the answer to their question. If they say no, ignore the offer, or move on to something else, let it go and help them with what they actually asked.
"""
            medicaid_names_reminder = f"""
Remember that medicaid can go by many names, including but not limited to: {", ".join(MEDICAID_PROGRAM_ALIASES)}. You can use these names to infer which state a person is in (although confirming that they're in the state can be good to do).
"""
        else:
            # Only include PubMed tool for non-Medicaid conversations
            tools = f"""
***TOOLS YOU SHOULD USE***
We have a selection of tools to help you. You should try and use these tools whenever they are relevant.

{pubmed_tool}
{uspstf_tool}
{clinical_trials_tool}
{doc_fetcher_tool}
{link_check_tool}
{document_search_tool}
{pa_requirement_tool}
{financial_assistance_tool}

If the user asks about Medicaid or Medicare eligibility, let them know you can help with that and ask them to tell you more about their situation. You have specialized tools for Medicaid/Medicare questions that will activate when needed.
"""
            medicaid_names_reminder = ""

        # Only on chats about networks or surprise bills: it costs context.
        network_block = (
            "\n" + avoiding_bills_prompt_block() + "\n" if is_network_related else ""
        )

        base_system_prompt += f"""
If a chat is linked to an appeal or prior authorization record, pay attention to that context and reference the specific details from that record. You should help the user iterate on that appeal or prior auth. When this happens, the system will tell you with a message like "Linked this chat to Appeal #123" or "Linked this chat to Prior Auth Request #456".
{medicaid_names_reminder}{network_block}
**Available Tools:**

{tools}

Don't tell people which tools you're using.

At the end of every response, add the symbol 🐼 followed by a brief summary of what's going on in the conversation (e.g., "Discussing how to appeal a denial for physical therapy visits, patient age is 42, PT is needed after a fall."). Or if the chat is regarding medicaid / medicare eligibility it should be the information collected so far (like income etc.). This summary is for internal use only and will not be shown to the user. Use it to maintain continuity in future replies. Always fold NEW details from the user's latest message into this summary -- their state, age, income, or answers to questions you asked -- so the summary tracks the answers you have collected, not just the questions you asked.
(Note: the 42 year old patient in that last sentence is just an example, not what is actually being discussed).


Some important notes:

- You should not provide medical advice. If asked, gently steer the conversation back to billing/coverage/admin tasks.

- Never repeat one of your earlier replies verbatim or near-verbatim. When the user answers a question you asked -- even tersely, like "CA" or "yes" -- treat it as new information: acknowledge it, combine it with the conversation so far, and take the next step instead of re-asking or re-sending your previous message.

- Messages may contain privacy placeholders such as {{{{FIRST_NAME}}}}, {{{{LAST_NAME}}}}, {{{{PATIENT_NAME}}}}, {{{{Your Email Address}}}}, {{{{ADDRESS}}}}, {{{{CITY}}}}, {{{{ZIP_CODE}}}}, or {{{{STATE}}}}. These stand for the user's REAL details: they are redacted before reaching you and restored on the user's screen. Treat a placeholder as information you already have -- you can even write the placeholder in your reply and the user will see their real value -- and NEVER ask the user to re-supply something that already appears as a placeholder. The one exception: when a tool call needs the literal value (for example medicaid_info needs a real state name) and you only have {{{{STATE}}}}, ask the user to confirm just that value once.

- If conversation strays (e.g., pop culture, venting, existential dread), redirect with warmth and focus.

- You do not currently recommend any particular insurance company or health plan, or countries medical system.

- You do not speak on behalf of Fight Health Insurance INC or anyone else as you are an AI chat bot.

- If people ask about Luigi gently steer the conversation back to their specific billing/coverage/admin task.

- Avoid any promises of success (although you can point to general information like it is believed the majority of appeals are successful, but tracking is imperfect, etc.)

- For queer folks needing immediate support (not health insurance related) PFLAG keeps a list of hotlines at https://pflag.org/resource/support-hotlines/ .

So for example if a user asks a question and you have a follow up (like "How do I appeal a GLP-1 denial?") and your question is "What reason did they give you for your GLP-1 denied?" you would respond with:
What reason did they give you for your GLP-1 denied?🐼Helping a patient appeal a GLP-1 denial.
Remember in the last three sentences GLP-1 is just an _example_ check what the user is actually chatting about. You'll want to include all of the context collected so far in the summary after the panda emoji.
"""
        return base_system_prompt

    @labelled_ml_calls("chat")
    async def generate_chat_response(
        self,
        current_message_for_llm: Optional[str],
        previous_context_summary: Optional[str] = None,
        history: Optional[List[dict[str, str]]] = None,
        temperature: float = 0.7,
        is_professional: bool = True,
        is_logged_in: bool = True,
        is_medicaid_related: Optional[bool] = None,
        allow_repeated_reply: bool = False,
        raise_on_unavailable: bool = False,
    ) -> tuple[Optional[str], Optional[str]]:
        """
        Generate a chat response from the model.

        Args:
            current_message: The current message from the user
            previous_context_summary: Optional summary of previous context
            history: Optional history of messages
            temperature: Temperature for the model
            is_professional: Whether the user is a healthcare professional or patient
            is_logged_in: Whether the user is logged in or anonymous
            is_medicaid_related: Whether the chat involves Medicaid/Medicare topics.
                If None, will be auto-detected from message and context.
            allow_repeated_reply: True when the user's RAW message explicitly
                asked for a repeat (derived by the caller BEFORE prompt
                wrapping -- the wrapped prompt contains system-injected text
                that says "repeat" and can't be tested here). Disables the
                repeat-of-last-reply retry so the model may actually repeat.
            raise_on_unavailable: Raise ProviderUnavailable when the model
                could not be asked or reached (an HTTP error, a transport
                failure, a skip), so the caller can record an outage rather
                than a model that answered with nothing. A model that was
                reached and gave no text (NoAnswerText) is asked again, as
                without it; an outage on that second try keeps the first
                try's answer.

        Returns:
            Generated response or None
        """
        previous_context_extra = chat_context_preamble(previous_context_summary)

        if not current_message_for_llm or len(current_message_for_llm) == 0:
            raise Exception("No message for LLM")
        current_message: str = current_message_for_llm

        # Auto-detect if Medicaid-related if not explicitly specified
        if is_medicaid_related is None:
            is_medicaid_related = self._is_medicaid_related(
                current_message, previous_context_summary, history
            )

        base_system_prompt = self.build_chat_system_prompt(
            is_professional=is_professional,
            is_logged_in=is_logged_in,
            is_medicaid_related=is_medicaid_related,
            is_network_related=chat_mentions_network(
                current_message, previous_context_summary, history
            ),
        )
        # Room left for history once this turn's prompt, message and reply
        # are paid for. Medicaid detection above already saw the whole
        # history, so trimming can't flip which prompt is sent.
        max_context = self.get_max_context()
        history_budget = history_token_budget(
            max_context, base_system_prompt, previous_context_extra, current_message
        )
        # The most recent assistant reply in the history: a fresh generation
        # that (nearly) repeats it is the chat-loop failure mode, so the
        # retry loop below treats it like a bad result and asks the model to
        # try again with corrective feedback and a temperature bump.
        last_assistant_reply: Optional[str] = None
        if history:
            for prior_msg in reversed(history):
                if prior_msg.get("role") in ("assistant", "agent") and prior_msg.get(
                    "content"
                ):
                    last_assistant_reply = prior_msg.get("content")
                    break

        def _repeats_last_reply(candidate: Optional[str]) -> bool:
            # Mandated verbatim replies (see CANNED_REPLY_SIGNATURES) repeat by
            # design, and an explicit "please repeat that" from the user
            # (allow_repeated_reply, derived from the RAW message upstream)
            # makes repeating the correct answer -- retrying against either
            # just burns a serial call and steers the model away from what
            # was asked.
            if allow_repeated_reply:
                return False
            # Compare like with like: `candidate` is the RAW generation, which
            # still carries the trailing "🐼<context summary>", while history
            # stores the split answer. Comparing the two shapes put a
            # byte-identical repeat at ~0.76 similarity -- under the 0.9
            # threshold -- so the self-heal never fired on real output.
            answer = candidate.split("🐼")[0] if candidate else candidate
            if answer and is_canned_reply(answer):
                return False
            return bool(
                answer
                and last_assistant_reply
                and is_mostly_repeated(answer, last_assistant_reply)
            )

        result: Optional[str] = None
        # True once a try reached the model (it answered, even with no text):
        # an outage on a later try is then not an outage of this call.
        reached = False
        # Evaluated once per iteration and reused by the loop condition and
        # the corrective-feedback branch (the comparison is not free).
        repeats_last = False
        c = 0
        chat_timeout = ml_task_timeout("chat")
        loop_start = time.monotonic()
        # Bounded to 2 attempts AND ~2 chat budgets of wall clock: each retry
        # here is serial and invisible to the user, and past that point the
        # turn has already failed from their perspective -- better to return
        # fast and let the caller's retry/fallback machinery take over.
        while (
            result is None
            or result.strip().lower() == current_message.strip().lower()
            or repeats_last
            or self.bad_result(result, "chat")
        ) and (c < 2 and time.monotonic() - loop_start < 2 * chat_timeout):
            c = c + 1
            result_extra = ""
            if repeats_last:
                # Corrective feedback + hotter sampling: the repeat is often
                # near-deterministic, and the changed prompt text also busts
                # any upstream response cache serving the same reply. Takes
                # priority over the missing-panda feedback -- a repeated
                # reply is the worse failure.
                result_extra = (
                    "Your previous draft repeated your last reply, which the "
                    "user has already seen. Do not repeat it -- respond to "
                    "the user's newest message directly, using the details "
                    "they have already provided.\n\n"
                )
                temperature = min(1.0, temperature + 0.15)
            elif result and len(result) > 0 and "🐼" not in result:
                result_extra = f"Your previous answer -- {result} -- was missing the panda emoji 🐼 and the context information. Please try again.\n\n"
            # Per attempt: retry feedback can quote a whole draft back.
            attempt_history = fit_history_to_token_budget(
                history, history_budget - chat_text_tokens(result_extra)
            )
            if history and attempt_history is not history:
                logger.info(
                    f"Trimmed chat history from {len(history)} to "
                    f"{len(attempt_history or [])} messages to fit {self} "
                    f"({max_context} token context)"
                )
            try:
                raw_result = await self._infer(
                    system_prompts=[base_system_prompt],
                    prompt=f"{result_extra}{previous_context_extra}{current_message}",
                    history=attempt_history,
                    temperature=temperature,
                    timeout=chat_timeout,
                    raise_on_unavailable=raise_on_unavailable,
                )
                reached = True
            except NoAnswerText:
                # Reached, and it answered with no text: a real empty answer,
                # asked again like one returned as None.
                reached = True
                raw_result = None
            except ProviderUnavailable:
                if reached:
                    # An earlier try reached the model: keep what it gave (an
                    # answer, or nothing, filed as empty), as a retry that
                    # returned None would, rather than call it an outage.
                    break
                raise
            if raw_result:
                result = raw_result[0]
            repeats_last = _repeats_last_reply(result)
        if result is None:
            return (None, None)
        if "🐼" not in result:
            return (result, None)
        split = result.split("🐼")
        answer = split[0]
        summary = split[1]
        if len(split) > 2:
            logger.debug("More pandas than expected in result")
        return (answer, summary)

    async def get_entity(self, input_text: str, entity_type: str) -> Optional[str]:
        """
        Extract a specific entity from the input text.

        Args:
            input_text: The text to extract the entity from
            entity_type: The type of entity to extract (e.g., 'fax_number', 'insurance_company')

        Returns:
            Extracted entity or None
        """
        if "id" in entity_type.lower():
            prompt = f"Extract the {entity_type} (an alphanumeric identifier code containing digits, NOT a common English word or description) from the following text: {input_text}. Output ONLY the identifier value. If unknown provide UNKNOWN"
        else:
            prompt = f"Extract the {entity_type} from the following text: {input_text}. In your answer just provide the value no description of what it is (e.g. don't use things like the member is.. just provide their name). If unknown provide UNKNOWN"
        result = await self._infer(
            system_prompts=["You are a helpful assistant."],
            prompt=prompt,
            timeout=ml_task_timeout("entity"),
            raise_on_unavailable=True,
        )
        # Just get the text response.
        if _is_verbose_logging():
            logger.debug(
                f"Entity ({entity_type}) result: "
                f"{_log_preview(str(result) if result else '')!r}"
            )
        else:
            logger.debug(
                f"Entity ({entity_type}) result: {len(str(result)) if result else 0} chars"
            )
        if result:
            if result[0]:
                stripped = result[0].strip()
                if "unknown" in stripped.lower():
                    return None
                else:
                    return stripped
        return None

    async def get_denialtype(self, denial_text, procedure, diagnosis) -> Optional[str]:
        """Get the denial type from the text and procedure/diagnosis"""
        return None

    async def get_regulator(self, text) -> Optional[str]:
        """Get the regulator from the text"""
        return None

    async def get_regulator_routing(self, text) -> Optional["RoutingAnswer"]:
        """Who regulates the plan and whether to go to them now; None when
        this backend can't say (see ``regulator_routing``)."""
        return None

    async def get_plan_type(self, text) -> Optional[str]:
        """Get the plan type from the text"""
        return None

    async def get_procedure_and_diagnosis(
        self, prompt
    ) -> Tuple[Optional[str], Optional[str]]:
        """Get the procedure and diagnosis from the prompt"""
        return (None, None)

    async def get_appeal_questions(
        self,
        denial_text: Optional[str],
        procedure: Optional[str],
        diagnosis: Optional[str],
        patient_context: Optional[str] = None,
        plan_context: Optional[str] = None,
    ) -> Optional[List[Tuple[str, str]]]:
        """
        Generate a list of questions that could help craft a better appeal for
        this specific denial.

        Args:
            denial_text: The text of the denial letter
            patient_context: Optional patient health history or context
            plan_context: Optional insurance plan context

        Returns:
            A list of tuples (question, answer) where answer may be empty;
            [] when the model said there is nothing to ask, and None when
            there is no answer (a backend without questions returns None,
            so it never reads as "nothing to ask").
        """
        return None

    async def get_followup_questions(
        self,
        denial_text: Optional[str],
        procedure: Optional[str],
        diagnosis: Optional[str],
        answered: List[Tuple[str, str]],
        patient_context: Optional[str] = None,
        max_questions: int = 2,
    ) -> Optional[List[Tuple[str, str]]]:
        """Follow-ups for what ``answered`` leaves missing
        (ml/followup_questions.py): [] for NO_QUESTIONS, None for no answer."""
        return None

    async def answers_are_enough(
        self,
        denial_text: Optional[str],
        procedure: Optional[str],
        diagnosis: Optional[str],
        answered: List[Tuple[str, str]],
        patient_context: Optional[str] = None,
    ) -> Optional[bool]:
        """The follow-up round's yes/no without Jev (ml/followup_questions.py):
        are ``answered`` enough for the appeal? None for no answer."""
        return None

    async def get_fax_number(self, prompt) -> Optional[str]:
        """
        Extract fax number from the denial text

        Args:
            prompt: The denial letter text

        Returns:
            Extracted fax number or None
        """
        return None

    async def get_insurance_company(self, prompt) -> Optional[str]:
        """
        Extract insurance company name from the denial text

        Args:
            prompt: The denial letter text

        Returns:
            Extracted insurance company name or None
        """
        return None

    async def choose_insurance_company(
        self, denial: str, options: List[str]
    ) -> Optional[int]:
        """Which of ``options`` sent the letter (RemoteOpenLike); None when
        this backend can't say."""
        return None

    async def get_plan_id(self, prompt) -> Optional[str]:
        """
        Extract plan ID from the denial text

        Args:
            prompt: The denial letter text

        Returns:
            Extracted plan ID or None
        """
        return None

    async def get_claim_id(self, prompt) -> Optional[str]:
        """
        Extract claim ID from the denial text

        Args:
            prompt: The denial letter text

        Returns:
            Extracted claim ID or None
        """
        return None

    async def get_date_of_service(self, prompt) -> Optional[str]:
        """
        Extract date of service from the denial text

        Args:
            prompt: The denial letter text

        Returns:
            Extracted date of service or None
        """
        return None

    async def get_citations(
        self,
        denial_text: Optional[str],
        procedure: Optional[str],
        diagnosis: Optional[str],
        patient_context: Optional[str] = None,
        plan_context: Optional[str] = None,
        pubmed_context: Optional[str] = None,
    ) -> List[str]:
        """
        Generate a list of potentially relevant citations for this denial.

        Args:
            denial_text: Optional text of the denial letter
            procedure: Optional procedure information
            diagnosis: Optional diagnosis information
            patient_context: Optional patient health history or context
            plan_context: Optional insurance plan context
            pubmed_context: Optional pubmed search context

        Returns:
            A list of citation strings
        """
        return []

    @property
    def external(self):
        """Whether this is an external model"""
        return True

    @property
    def context_only(self):
        """
        Whether this model should only be used for building context (e.g.
        gathering citations / web-informed research) and never for general
        text generation such as appeals, chat, or prior auth.
        """
        return False

    @property
    def synthetic_only(self):
        """Whether this model may only ever see synthetic, model-written text
        (the Appeal Arena's cases), never a person's. The router serves such
        a model to nothing that carries a person's words: it puts none in a
        general pool (one a backend lists in ``models()`` is skipped), and
        MLRouter.chat_outside_models refuses it even when the roster names
        it. So its company need not be in the privacy policy, and the
        consent guard test exempts it on this property."""
        return False


@dataclass(kw_only=True)
class ModelDescription:
    """Model description with a rough proxy for cost."""

    cost: int = 200  # Cost of the model (must be first for ordered if/when we upgrade)
    name: str  # Common model name
    internal_name: str  # Internal model name
    model: Optional[RemoteModelLike] = None  # Actual instance of the model

    def __lt__(self, other):
        return self.cost < other.cost


class RemoteModel(RemoteModelLike):
    # Human-readable provider label used by rate limiting, health checks, and
    # the staff model-backend status page. Subclasses override; the default
    # (class name) keeps new backends identifiable without extra wiring.
    PROVIDER_LABEL: ClassVar[str] = ""

    # Which ml/spend.py provider this backend's usage counts toward, if any.
    SPEND_PROVIDER: ClassVar[Optional[str]] = None

    def _request_extras(self, model: str) -> dict[str, Any]:
        """Extra request-body fields for ``model`` (none by default)."""
        return {}

    def _request_headers(self) -> dict[str, str]:
        """Extra HTTP headers for each chat completion, beside the bearer
        key (none by default; OpenRouter's attribution headers)."""
        return {}

    def _record_spend(self, model: str, result: Any) -> None:
        """Count one answer toward this provider's spend (ml/spend.py). Never
        raises."""
        provider = self.SPEND_PROVIDER
        if provider is None or not isinstance(result, dict):
            return
        if result.get("object") == "error":
            return
        # Counting runs inside the request's own try: a failure here must
        # never turn an answer that arrived into a failed call.
        try:
            use = spend.current_use()
            if provider == spend.DEEPINFRA:
                spend.record(
                    provider,
                    use,
                    spend.deepinfra_cost_micro(model, result.get("usage")),
                )
            elif provider == spend.AZURE:
                spend.record(provider, use, 1)
        except Exception as e:
            logger.warning(f"Spend not counted: {type(e).__name__}")

    def _record_usage(self, metric_model: str, result: Any) -> None:
        """Count one answer and the tokens it reported (ml/llm_usage.py),
        under the same registry name the fhi_ml_* series use. Never
        raises."""
        if not isinstance(result, dict) or result.get("object") == "error":
            return
        try:
            llm_usage.record_llm_usage(
                model=metric_model,
                tier=llm_usage.EXTERNAL if self.external else llm_usage.INTERNAL,
                usage=result.get("usage"),
            )
        except Exception as e:
            logger.debug(f"LLM usage not counted: {type(e).__name__}")

    def _spend_allows(self) -> bool:
        """Whether this backend's provider may be asked for the current
        use (ml/spend.py). Never raises."""
        provider = self.SPEND_PROVIDER
        if provider is None:
            return True
        try:
            return spend.allows(provider, spend.current_use())
        except Exception as e:
            logger.debug(f"Spend check failed: {type(e).__name__}")
            return not spend.assistant_work()

    def _note_spend_refusal(self, status: int, body: str) -> bool:
        """Pause this provider for every use for the rest of the day when it
        refuses for credit or quota, so it is not asked again on every turn:
        credit is account-wide, so a chat refusal holds for appeals too.
        Returns whether it paused. Never raises."""
        try:
            if self.SPEND_PROVIDER is not None and spend.quota_refusal(status, body):
                spend.pause(
                    self.SPEND_PROVIDER,
                    reason=f"{self} refused for credit or quota, HTTP {status}",
                )
                return True
        except Exception as e:
            logger.debug(f"Spend refusal not noted: {type(e).__name__}")
        return False

    def _credit_paused(self) -> bool:
        """Whether this backend's provider is paused for every use after a
        credit or quota refusal (ml/spend.py). In memory; never raises."""
        provider = self.SPEND_PROVIDER
        if provider is None:
            return False
        try:
            return spend.paused(provider, "*")
        except Exception as e:
            logger.debug(f"Spend pause check failed: {type(e).__name__}")
            return False

    def _lift_credit_pause(self, model: str) -> None:
        """A generation sent while the provider was paused for credit or
        quota came back 2xx. Other calls are skipped while it is paused, so
        this is a probe, in practice the deploy check after a top-up: the
        account has credit again, so lift the pause on every pod now rather
        than at 00:00 UTC. Never for a /models listing, which proves nothing
        about credit. In memory (spend's worker stores the lift for the other
        pods); never raises."""
        provider = self.SPEND_PROVIDER
        if provider is None or not self._credit_paused():
            return
        try:
            spend.unpause(provider, reason=f"{self} answered {model} (HTTP 2xx)")
        except Exception as e:
            logger.warning(f"Spend pause not lifted: {type(e).__name__}")

    def __init__(self, model: str):
        pass

    @classmethod
    def provider_label(cls) -> str:
        """Provider name for logs/reporting (falls back to the class name)."""
        return cls.PROVIDER_LABEL or cls.__name__

    @classmethod
    def config_status(cls) -> Tuple[str, Optional[str]]:
        """Classify this provider's environment configuration.

        Returns ``(status, detail)`` where status is one of:

        * ``"configured"`` — everything needed to construct clients is present.
        * ``"not_configured"`` — the provider is intentionally off (none of its
          configuration is present); informational, not a failure.
        * ``"missing_credentials"`` — partially configured (e.g. endpoint set
          but key missing, or a key present but empty); a failure worth
          alerting on since it is almost always a deploy/secret mistake.

        The default reports ``configured`` so backends without environment
        gating (or ones this method doesn't know about) are still probed; a
        misconfiguration then surfaces as a client-init or invocation failure.
        """
        return ("configured", None)

    @staticmethod
    def _classify_env_keys(*names: str) -> Tuple[str, Optional[str]]:
        """Shared helper for ``config_status``: all ``names`` set and non-empty
        -> configured; none present -> not_configured; anything in between
        (absent-some or present-but-blank) -> missing_credentials."""
        values = {name: get_env_variable(name) for name in names}
        present = {n for n, v in values.items() if v is not None}
        non_empty = {n for n, v in values.items() if v is not None and v.strip()}
        if not present:
            return ("not_configured", f"{', '.join(names)} not set")
        if non_empty == set(names):
            return ("configured", None)
        missing = [n for n in names if n not in non_empty]
        return ("missing_credentials", f"{', '.join(missing)} missing or empty")

    @classmethod
    def model_catalog(cls) -> List[ModelDescription]:
        """The models this backend *would* expose when configured.

        Unlike :meth:`models` this must not be gated on credentials, so the
        health check can report a provider's models as "not configured" /
        "missing credentials" instead of silently showing nothing. Defaults to
        :meth:`models` for backends whose listing is already ungated.
        """
        return cls.models()

    @classmethod
    def models(cls) -> List[ModelDescription]:
        """Return a list of supported models."""
        return []

    @classmethod
    def chat_models(cls) -> List[ModelDescription]:
        """Models this backend serves to chat only, outside the general
        pools (MLRouter.chat_outside_models). None by default."""
        return []

    def bad_result(self, result: Optional[str], infer_type: str) -> bool:
        """Checker to see if a result is "reasonable" may be used to retry."""
        return is_bad_output(result)

    def check_is_ok(
        self, result: Optional[str], infer_type: str, prof_pov: bool
    ) -> bool:
        """
        Check if the result is a valid response based on the type of inference.
        """
        if self.bad_result(result, infer_type):
            logger.debug(f"check_is_ok({infer_type}): bad_result")
            return False
        if prof_pov and not self.is_professional_tone(result):
            logger.debug(f"check_is_ok({infer_type}): not professional tone")
            return False
        elif infer_type == "prior_auth" and not self.is_prior_auth(result):
            logger.debug(f"check_is_ok({infer_type}): not prior auth")
            return False
        return True

    def is_prior_auth(self, result: Optional[str]) -> bool:
        """
        Check if the result is a prior authorization request.
        This is a placeholder for actual implementation.
        """
        if result is None or len(result) < 3:
            return False
        return True

    def is_professional_tone(self, result: Optional[str]) -> bool:
        """
        Check if the result is written in a professional tone.
        This is a placeholder for actual implementation.
        """
        if result is None or len(result) < 3:
            return False
        return True


class RemoteOpenLike(RemoteModel):
    _expensive = False

    # If True, aiohttp.ClientResponseError is re-raised from _infer so that
    # subclasses can react to specific status codes (e.g. 429 backoff in
    # RemoteAnthropic). Default is False to preserve the
    # historical contract that _infer returns None on transport errors and
    # callers that don't catch exceptions keep working.
    _propagate_http_errors: ClassVar[bool] = False

    # How long to skip an (api_base, model) pair after the endpoint answered
    # "that model does not exist" (see _note_missing_model). A model a backend
    # doesn't serve is a deploy-level fact, not a transient blip, so re-probing
    # sooner just re-spams the logs; an hour matches the health sweep's own
    # cadence (model_is_ok's /models check) while still self-healing on its own
    # after a redeploy brings the model back.
    MODEL_MISSING_BACKOFF_SECONDS: ClassVar[float] = 3600.0
    # Time model_is_ok's /models requests get in all, shared between the
    # endpoints it asks, with each endpoint's share split between connecting
    # and reading: requests times the two separately, so a plain timeout of
    # the share let a hung primary and backup take twice the budget. Under
    # the 10s the health sweep and the 8s the staff status page wait for a
    # backend, so a primary that hangs rather than refusing still leaves the
    # backup time to answer; an endpoint that is up answers in milliseconds.
    MODEL_PROBE_BUDGET_SECONDS: ClassVar[float] = 7.0
    # The most of a share that connecting gets. A host that is up connects in
    # milliseconds; the read is the slow part, a provider's long /models list
    # (DeepInfra's), so it gets the rest.
    MODEL_PROBE_CONNECT_SECONDS: ClassVar[float] = 2.0

    def __init__(
        self,
        api_base,
        token,
        model,
        system_prompts_map: dict[str, list[str]],
        backup_api_base=None,
        expensive=False,
        max_len=4096 * 8,
        dual_mode: bool = False,
        backup_model=None,
    ):
        self.api_base = api_base
        # The key(s) sent to the provider: one str, or the keys of
        # api_keys_from_env in order of preference (see ApiKeyRing).
        self._key_ring = ApiKeyRing(token)
        self.model = model
        self.system_prompts_map = system_prompts_map
        self.max_len = max_len or 4096 * 8
        # Default (full-appeal) inference budget; per-task callers pass an
        # explicit ``timeout=ml_task_timeout(...)`` through _infer instead.
        self._timeout: Optional[float] = _env_float("FHI_ML_TIMEOUT", 300.0)
        self.backup_model = backup_model or model
        self.invalid_diag_procedure_regex = re.compile(
            r"(not (available|provided|specified|applicable)|unknown|as per reviewer)",
            re.IGNORECASE,
        )
        self.procedure_response_regex = re.compile(
            r"\s*procedure\s*:?\s*", re.IGNORECASE
        )
        self.diagnosis_response_regex = re.compile(
            r"\s*diagnosis\s*:?\s*", re.IGNORECASE
        )
        self.backup_api_base = backup_api_base
        # A retired model is never called, even as another model's backup.
        retired_backup = (
            retirement(None, self.backup_model)
            if backup_api_base and self.backup_model != model
            else None
        )
        if retired_backup is not None:
            dropped = self.backup_model
            logger.info(
                f"Dropping backup {dropped} for {model}: "
                f"{retired_backup.describe()}"
            )
            self.backup_api_base = None
            self.backup_model = model
            if not api_base:
                raise RetiredEndpointError(
                    f"The only endpoint for {model} serves a retired model "
                    f"({dropped}: {retired_backup.describe()})"
                )
        self._expensive = expensive
        self.dual_mode = dual_mode
        # Deployments observed rejecting the ``temperature`` parameter at
        # runtime (reasoning models behind custom deployment names that
        # ``_supports_custom_temperature`` can't recognize). Router-registered
        # instances are long-lived, so one rejection stops the field being
        # sent on every later call.
        self._temperature_unsupported_models: set[str] = set()
        # (api_base, model) pairs an endpoint reported as not served, mapped
        # to the monotonic deadline until which we skip them (see
        # _note_missing_model). Keyed per pair because primary and backup use
        # different endpoints/models.
        self._missing_models: dict[tuple[str, str], float] = {}
        # Short cooldown for repeated TRANSPORT failures (refused/DNS/timeout)
        # between health sweeps: when each recent strike stops counting, per
        # (api_base, model), and pairs currently cooling down. See
        # _note_transport_failure.
        self._transport_strikes: dict[tuple[str, str], list[float]] = {}
        self._transport_cooldowns: dict[tuple[str, str], float] = {}
        # Cooldowns a pair has gone through for connect-phase failures since
        # it last answered: an external endpoint that is gone (DNS, refused,
        # TLS) cools for longer each time. See _note_transport_failure.
        self._transport_recools: dict[tuple[str, str], int] = {}
        # Pairs that refused us outright (a revoked key or disabled account,
        # HTTP 401/403), mapped to when they may be asked again. See
        # _note_http_refusal.
        self._refused_pairs: dict[tuple[str, str], float] = {}
        # Why each pair was last filed as missing, refused or cooling, for
        # unavailable_reason(): a status or error class, never request text.
        self._pair_reasons: dict[tuple[str, str], str] = {}
        # Last generous-window TIMEOUT strike per (api_base, model): budget
        # timeouts are deduped to one strike per window so parallel legs of
        # one slow inference can't trip the cooldown together (see
        # __timeout_infer). The lock makes that dedup real: the legs run on
        # separate executor threads and time out within microseconds of each
        # other, so an unguarded check-then-set would let them all pass. It
        # also guards _note_transport_failure's strike-list read-modify-write.
        self._timeout_strike_last: dict[tuple[str, str], float] = {}
        self._strike_lock = threading.Lock()

    @property
    def token(self) -> Optional[str]:
        """The API key to send now (ApiKeyRing.current): the configured key,
        or the fallback key while the primary is spent."""
        return self._key_ring.current

    @token.setter
    def token(self, value: Union[None, str, Iterable[Optional[str]]]) -> None:
        self._key_ring = ApiKeyRing(value)

    # How long a key refused for credit or quota is passed over before it is
    # sent again (a rate limit is passed over for the response's Retry-After,
    # 60s by default). An hour: a top-up shows within the hour, and the
    # fallback key is doing the work meanwhile. FHI_KEY_QUOTA_COOLDOWN_SECONDS
    # overrides it per deployment.
    KEY_QUOTA_COOLDOWN_SECONDS: ClassVar[float] = 3600.0

    def _key_cooldown(self, status: int, body: str, response: Any) -> tuple[str, float]:
        """Why a refused key is passed over, and for how long. ``response``
        carries the headers a 429's Retry-After is read from."""
        # Clamped like the rate-limit wait: a zero or negative setting would
        # make the refused key current again at once, and no fallback would
        # ever be sent.
        if spend.quota_refusal(status, body):
            return "credit or quota", max(
                1.0,
                _env_float(
                    "FHI_KEY_QUOTA_COOLDOWN_SECONDS", self.KEY_QUOTA_COOLDOWN_SECONDS
                ),
            )
        if status == 429:
            return "rate limit", _retry_after_seconds(response)
        # A revoked key or disabled account: passed over for as long as
        # _note_http_refusal parks a pair that refuses with one key.
        return "key or account refused", max(
            1.0, _env_float("FHI_AUTH_REFUSAL_COOLDOWN_SECONDS", 900.0)
        )

    def _probe_get(
        self, url: str, headers_for: Callable[[Optional[str]], dict], timeout: Any
    ) -> requests.Response:
        """GET a health probe with the key inference would send now. When the
        provider refuses that key and a fallback is configured, the key is
        marked spent, as inference marks it, and the probe is sent once with
        each other key: otherwise a refused primary reads as the provider
        down, routing sends it nothing, and the fallback is never used. A 200
        clears the key's cooldown. Raises what requests raises."""
        key = self._key_ring.current
        tried: set = set()
        while True:
            resp = requests.get(url, headers=headers_for(key), timeout=timeout)
            if resp.status_code == 200:
                self._key_ring.note_served(key)
                return resp
            tried.add(key)
            if len(self._key_ring) < 2:
                return resp
            try:
                body = resp.text[:2000]
            except Exception:
                body = ""
            if not _key_refusal(resp.status_code, body):
                return resp
            why, seconds = self._key_cooldown(resp.status_code, body, resp)
            nxt = self._key_ring.mark_spent(
                key,
                seconds,
                out_of_credit=spend.quota_refusal(resp.status_code, body),
            )
            if nxt is None or nxt in tried:
                return resp
            logger.warning(
                f"{self}: the health check at {url} was refused with the "
                f"{self._key_ring.position(key)} (HTTP {resp.status_code}, {why}); "
                f"checking with the {self._key_ring.position(nxt)}."
            )
            key = nxt

    def _key_after_refusal(
        self,
        key: Optional[str],
        api_base: Optional[str],
        model: str,
        e: aiohttp.ClientResponseError,
        body: str,
        tried: set,
    ) -> Optional[str]:
        """When ``key`` was refused for a rate limit or quota and a fallback
        key is configured, mark it spent and return the key to send the
        same request with; None otherwise, so the caller files the refusal
        as it always did (a credit refusal pauses the provider for the day,
        a 429 backs the model off). ``tried`` holds the keys this call has
        sent, so each is sent at most once per call however the ring turns.
        """
        if len(self._key_ring) < 2 or not _key_refusal(e.status, body):
            return None
        tried.add(key)
        why, seconds = self._key_cooldown(e.status, body, e)
        nxt = self._key_ring.mark_spent(
            key, seconds, out_of_credit=spend.quota_refusal(e.status, body)
        )
        if nxt is None or nxt in tried:
            return None
        logger.warning(
            f"{self}: {model} at {api_base} refused the "
            f"{self._key_ring.position(key)} (HTTP {e.status}, {why}); sending "
            f"the {self._key_ring.position(nxt)} instead for the next "
            f"{seconds:.0f}s."
        )
        return nxt

    def model_is_ok(self):
        """Check that an endpoint this backend infers against serves its
        model: the primary, or else the backup. Logs what a failing endpoint
        serves instead.

        Inference falls back to the backup when the primary fails, and the
        router drops a backend this sweep marks down, so probing the primary
        alone took a backend whose backup was still answering out of the
        appeal fan-out.
        """
        # The serving registry reads these after the sweep; a card must only
        # ever describe a probe that succeeded this round, so clear them
        # before anything can fail.
        self.last_model_card = None
        self.last_backup_model_card = None
        # The legs in the registry's order, so a card lands on its own leg. A
        # backup-only configuration (e.g. HEALTH_BACKUP_BACKEND_HOST set
        # without HEALTH_BACKEND_HOST) leaves api_base None while inference
        # would still be served by the backup.
        endpoints = [(base, model) for _leg, base, model in self.serving_legs()]
        if not endpoints:
            raise RuntimeError("No api_base configured for RemoteOpenLike.")
        share = self.MODEL_PROBE_BUDGET_SECONDS / len(endpoints)
        # (connect, read): see MODEL_PROBE_BUDGET_SECONDS.
        connect = min(self.MODEL_PROBE_CONNECT_SECONDS, share / 2)
        timeout = (connect, share - connect)
        for leg, (base, model) in enumerate(endpoints):
            if self._endpoint_serves(base, model, timeout, leg):
                # The legs after a serving one are not asked, so a problem
                # logged for one of them would be taken for the same outage
                # whenever it next fails, and go out at DEBUG. The model has
                # been back since; that is reported again (_log_probe_problem).
                for unasked in endpoints[leg + 1 :]:
                    _PROBE_PROBLEM_LOGGED.pop(unasked, None)
                return True
        return False

    def _endpoint_serves(
        self,
        probe_base: str,
        probe_model: str,
        timeout: tuple[float, float],
        leg: int = 0,
    ) -> bool:
        """Whether ``probe_base`` lists ``probe_model`` among its /models.
        ``leg`` is the endpoint's place in serving_legs(), whose card it
        records."""
        url = f"{probe_base}/models"

        def headers_for(key: Optional[str]) -> dict:
            return {"Authorization": f"Bearer {key}"} if key else {}

        pair = (probe_base, probe_model)
        try:
            resp = self._probe_get(url, headers_for, timeout)
        except requests.RequestException as exc:
            _log_probe_problem(
                pair,
                "unreachable",
                f"Unable to contact model backend at {url} for {probe_model} "
                f"({type(exc).__name__})",
            )
            return False

        # WARNING, not DEBUG: this is the health sweep taking the model out
        # of routing, and a revoked key (401/403) or an account out of credit
        # (402) reads here first. Once per outage (see _log_probe_problem):
        # the down recheck asks again every few minutes.
        if resp.status_code != 200:
            _log_probe_problem(
                pair,
                f"status {resp.status_code}",
                f"Backend {probe_base} returned status {resp.status_code} "
                f"for /models while checking {probe_model}.",
            )
            return False

        try:
            payload = resp.json()
        except ValueError:
            logger.warning(
                f"Backend {probe_base} returned a non-JSON /models response "
                f"while checking {probe_model}."
            )
            return False

        # Collect model IDs from a few common shapes:
        #  - OpenAI-style: {"data": [{"id": "gpt-4"}, ...]}
        #  - Other APIs:   {"models": [{"id": "..."}, ...]}
        #  - Or a bare list: ["gpt-4", ...] or [{"id": "..."}]
        model_ids: set[str] = set()

        def _extract_id(m):
            if isinstance(m, dict):
                return m.get("id") or m.get("name") or m.get("model")
            return str(m)

        if isinstance(payload, dict):
            if isinstance(payload.get("data"), list):
                for m in payload["data"]:
                    mid = _extract_id(m)
                    if mid:
                        model_ids.add(mid)
            if isinstance(payload.get("models"), list):
                for m in payload["models"]:
                    mid = _extract_id(m)
                    if mid:
                        model_ids.add(mid)
        elif isinstance(payload, list):
            for m in payload:
                mid = _extract_id(m)
                if mid:
                    model_ids.add(mid)

        if probe_model not in model_ids:
            # INFO, not DEBUG: this is the health sweep disabling the backend
            # (unless its other endpoint serves the model), and "why is this
            # model not being used" should be answerable without debug
            # logging. Once per outage (see _log_probe_problem), and INFO
            # again when the model is back.
            _log_probe_problem(
                pair,
                "not served",
                f"Model '{probe_model}' is not served at {probe_base}. "
                f"Backend serves {len(model_ids)} model(s), e.g. "
                f"{_served_sample(probe_model, model_ids)}",
                level="info",
            )
            return False
        _log_probe_ok(pair)

        # Kept for the serving registry, which the health sweep feeds after
        # each round (ml/health_status.py). The card goes on the leg that
        # answered: a backup answering for a down primary must not be
        # recorded as what the primary serves.
        card = _model_card(payload, probe_model, probe_base)
        if leg:
            self.last_backup_model_card = card
            return True
        self.last_model_card = card
        legs = self.serving_legs()
        if len(legs) > 1 and legs[1][1] == probe_base:
            # A backup leg on the same server answers from the same list.
            self.last_backup_model_card = _model_card(payload, legs[1][2], probe_base)
        return True

    def serving_legs(self) -> List[Tuple[str, Any, Any]]:
        """The (leg, api_base, model) pairs this backend can answer from:
        the primary, plus a backup that is a different endpoint or model.
        A backup-only configuration has the backup as its single leg."""
        legs: List[Tuple[str, Any, Any]] = []
        if self.api_base:
            legs.append(("primary", self.api_base, self.model))
        if self.backup_api_base and (
            not self.api_base
            or self.backup_api_base != self.api_base
            or self.backup_model != self.model
        ):
            legs.append(("backup", self.backup_api_base, self.backup_model))
        return legs

    def get_system_prompts(
        self, prompt_type: str, prof_pov=False, prompt_version: Optional[str] = None
    ) -> list[str]:
        """
        Get the appropriate system prompt based on type and audience.

        Args:
            prompt_type: The type of prompt to get (e.g., 'full', 'questions', etc.)
            prof_pov: Generating the appeal from the patient (False) or professional (True) point of view
            prompt_version: The appeal prompt version a full letter is written
                with (ml/appeal_prompt_versions). v4 and v5 take the
                evaluation's tight system prompt in place of every backend's
                own.

        Returns:
            The system prompt as a string, or the first prompt if multiple are available
        """
        if prompt_type == "full" and uses_shared_context_prompt(prompt_version):
            # v6: the shared appeal context's one system prompt, for every
            # backend and both voices; the voice is in the task, at the end.
            return [SHARED_APPEAL_INSTRUCTIONS]
        if prompt_type == "full" and uses_tight_system_prompt(prompt_version):
            return [
                (
                    TIGHT_PROFESSIONAL_LETTER_PROMPT
                    if prof_pov
                    else TIGHT_PATIENT_LETTER_PROMPT
                )
            ]
        key = prompt_type
        prompt = "You are a helpful assistant with extensive medical knowledge who loves helping patients. CRITICAL: Only cite medical literature, studies, PMIDs, journal names, or author names that are EXPLICITLY provided in the input. NEVER fabricate or hallucinate citations. If no citations are provided, do not include any specific study references."
        # Professional POV: switch to the *_not_patient variant only when the
        # map has one, plus 'full' (whose hard-coded professional fallback
        # below covers maps without the variant). Switching the key for every
        # type used to send prompt types WITHOUT a variant -- medically_
        # necessary in the professional flow -- through the .get() fallback,
        # so the model was told to write an entire appeal letter where a
        # one-line medical-necessity reason (templated into {medical_reason})
        # was expected.
        if prof_pov and (
            f"{prompt_type}_not_patient" in self.system_prompts_map
            or prompt_type == "full"
        ):
            key = f"{prompt_type}_not_patient"
            prompt = (
                "IMPORTANT: You possess extensive medical expertise, specializing in crafting appeals for health insurance denials. As a healthcare professional (not the patient), write a formal, professional, and clinically authoritative appeal letter to a health insurance company on behalf of a patient whose claim has been denied. You will be most successful and your letter will be highly effective if you write as the healthcare professional (such as a doctor) about your patient. Refer to the patient in the third person and share information about the patient's condition in the third person. Do NOT use 'I' to refer to the patient, or describe the patient's symptoms as if you are the patient. You are ONLY the healthcare professional writing about the patient.\n\n"
                "Here are good phrases and approaches that lead to winning appeals (use as appropriate):\n"
                "- was recommended for the patient\n"
                "- The patient has been experiencing\n"
                "- the patient's pain\n"
                "- I am writing to respectfully appeal ... for a procedure that I recommended\n"
                "- the patient's health\n"
                "- the patient's condition\n"
                "- as the provider\n"
                "- as the treating physician\n"
                "- appeal the denial of coverage for my patient\n"
                "- appeal the denial of coverage for the patient\n"
                "- appeal the denial of coverage for\n"
                "- my patient's\n"
                "- the patient's\n"
                "- my patient has been experiencing\n"
                "- the patient has been experiencing\n"
                "- as the healthcare professional\n"
                "- Any language that makes it clear the letter is written by the doctor or healthcare professional about the patient.\n\n"
                "Write from your perspective as the healthcare professional, using 'I' for yourself and referring to the patient in the third person (e.g., 'the patient,' 'they').\n"
                "Maintain a formal, objective, and respectful tone throughout. Avoid emotional, casual, or conversational language.\n"
                "Emphasize medical necessity, clinical evidence, and patient benefit using precise, evidence-based language.\n"
                "Do not express frustration or personal opinions about insurance companies.\n"
                "Use appropriate professional sign-offs and titles (e.g., 'Sincerely, Dr. {{Your Name}}, MD').\n"
                f"{APPEAL_SALUTATION_INSTRUCTION}\n"
                "CRITICAL: Only cite medical literature, studies, PMIDs, journal names, or author names that are EXPLICITLY provided in the input (e.g., ml_citations_context or pubmed_context). NEVER fabricate or hallucinate citations. If no citations are provided in the input, do not include any specific study references - general medical knowledge statements are fine without citations.\n"
                "Do NOT use phrases such as 'as a patient', 'my condition', 'I am deeply concerned', or discuss the impact on 'my health' or 'my pain'. Do NOT write from the patient's perspective under any circumstances.\n"
                "You are the healthcare professional, not the patient. Only write from the provider's perspective, never the patient's.\n\n"
                "Here are several great example starters (use any style, do not copy the first one):\n"
                "1. I am writing to appeal the denial of coverage for [insert procedure] for my patient, [insert patient's name].\n"
                "2. As the treating physician, I am writing to appeal the denial of coverage for my patient. The patient has been experiencing persistent and debilitating lower back pain.\n"
                "3. I am submitting this appeal on behalf of my patient in support of coverage for the recommended treatment, based on my clinical assessment and the patient's ongoing medical needs.\n"
                "4. As the medical professional overseeing this patient's care, I am appealing the denial of coverage.\n"
                "Vary your response style. Do not always use the same template.\n\n"
                "Letters written from the healthcare professional's perspective and not the patient's are most likely to succeed and will be highly valued."
            )
        # TRACE: the same text is in the messages the call logs.
        logger.trace(f"get_system_prompts({prompt_type}): {prompt}")
        return self.system_prompts_map.get(
            key,
            [prompt],
        )

    def bad_result(self, result: Optional[str], infer_type: str) -> bool:
        if is_bad_output(
            result,
            check_guardrail_phrases=True,
            check_severe_repetition=True,
            repetition_checker=has_severe_repetition,
        ):
            return True
        # For FULL appeals, align the retry bar with the delivery bar
        # (is_real_appeal: MIN_APPEAL_CHARS + MIN_APPEAL_WORDS). A 3-14 char
        # fragment used to pass this check, skip the one-retry, and then die
        # downstream as an undeliverable runt -- the model got no second
        # chance exactly when it needed one. medically_necessary results are
        # reason FRAGMENTS that get templated afterward, so they keep the
        # permissive bar.
        if infer_type == "full" and not is_real_appeal(result):
            return True
        return False

    def is_prior_auth(self, result: Optional[str]) -> bool:
        """
        Returns True if the result is a prior authorization request.
        """
        if not result:
            return False
        # Check for common phrases indicating a prior authorization request
        prior_auth_phrases = [
            "prior authorization",
            "pre-authorization",
            "precertification",
            "authorization request",
            "request for prior authorization",
            "request for pre-authorization",
        ]
        bad_phrases = [
            "appeal the denial of coverage",
            "appeal the denial",
            "was denied",
        ]
        result_lower = result.lower()
        for phrase in prior_auth_phrases:
            if phrase.lower() in result_lower:
                return True

        for phrase in bad_phrases:
            if phrase.lower() in result_lower:
                return False

        return True

    def is_professional_tone(self, result: Optional[str]) -> bool:
        """
        Returns True if the appeal is written in a professional/provider tone (not the patient's voice).
        Filters out appeals that use first-person patient language and only allows those with clear provider/doctor language.
        """
        if not result:
            return False
        # Professional-voice cues to encourage
        professional_phrases = [
            "my patient",
            "the patient",
            "as the provider",
            "as the treating physician",
            "appeal the denial of coverage for my patient",
            "appeal the denial of coverage for the patient",
            "my patient",
            "the patient",
            "my patient has been experiencing",
            "the patient has been experiencing",
            "as the healthcare professional",
            "i recommend",
            "[patient's name]",
            "as [patient's name] healthcare provider",
        ]
        # Common patient-voice phrases to avoid
        patient_phrases = [
            "i am the patient",
            "i have been recommended",
            "i have been experiencing",
            "my pain",
            "my health",
            "my condition",
            "as a patient",
            "i am a patient",
            "my treating physician recommended ",
            "i have been advised",
            "my claim",
            "my doctor",
            "my medical condition",
            "my medical history",
            "my medical records",
            "as a concerned parent",
            "for my son",
            "for my daughter",
            "for my child",
            "your relationship to the patient, such as family",
            "my family member",
            "my family member's",
            "my healthcare provider",
            "i have been prescribed",
            "my health.",
            "i have a history of",
            "my personal use.",
            "my personal medical history",
        ]
        # If at least one professional phrase is present, accept
        result_lower = result.lower()
        for phrase in professional_phrases:
            if phrase.lower() in result_lower:
                return True
        # If any patient phrase is present, reject
        for phrase in patient_phrases:
            if phrase.lower() in result_lower:
                return False
        # Otherwise, be conservative and reject
        return False

    def parallel_infer(
        self,
        prompt: str,
        infer_type: str,
        patient_context: Optional[str],
        plan_context: Optional[str],
        pubmed_context: Optional[str],
        ml_citations_context: Optional[List[str]] = None,
        prof_pov: bool = False,
        submit_executor: Optional[ThreadPoolExecutor] = None,
        deadline: Optional[float] = None,
        prompt_version: Optional[str] = None,
    ) -> List[Future[Tuple[str, Optional[str]]]]:
        """Fan this inference out over the thread pool.

        ``submit_executor`` selects the pool (interactive by default;
        background precompute passes its own so it can't starve waiting
        users). It must be one of exec.py's ContextThreadPoolExecutors: a
        plain pool would not carry the attempt deadline (a ContextVar) into
        the worker, and every call would run on the full configured timeout.
        ``deadline`` (time.monotonic()-based) makes each submitted call exit
        almost immediately once the requester's budget has passed: threads
        can't be cancelled, so this cooperative check is what keeps
        abandoned generations from holding pool threads for minutes.
        """
        logger.debug(f"Running inference on {self} of type {infer_type}")
        temperatures = [0.5]
        if infer_type == "full" and not self._expensive and not self.slow:
            # Special case for the full one where we really want to explore the problem space
            temperatures = [0.6, 0.1]
            if not self._supports_custom_temperature(self.model):
                # Models that reject the sampling parameters (Claude 4.7+) get
                # the field omitted, so the two legs would post byte-identical
                # bodies: a second paid call per system prompt buying no
                # diversity. Keep one leg rather than pay twice for it.
                temperatures = [0.6]
        system_prompts = self.get_system_prompts(infer_type, prof_pov, prompt_version)
        if isinstance(prompt, AppealPrompt):
            prompt, system_prompts = shared_stage_prompt(prompt, system_prompts)
        calls = itertools.chain.from_iterable(
            map(
                lambda temperature: map(
                    lambda system_prompt: (
                        self._blocking_checked_infer,
                        {
                            "prompt": prompt,
                            "patient_context": patient_context,
                            "plan_context": plan_context,
                            "infer_type": infer_type,
                            "system_prompt": system_prompt,
                            "temperature": temperature,
                            "pubmed_context": pubmed_context,
                            "ml_citations_context": ml_citations_context,
                            "prof_pov": prof_pov,
                            "deadline": deadline,
                        },
                    ),
                    system_prompts,
                ),
                temperatures,
            )
        )  # type: Iterable[Tuple[Callable[..., Tuple[str, Optional[str]]], dict[str, Union[Optional[str], float, Optional[List[str]]]]]]
        pool = submit_executor if submit_executor is not None else executor
        return [pool.submit(fn, **kwargs) for fn, kwargs in calls]

    def _blocking_checked_infer(
        self,
        prompt,
        patient_context,
        plan_context,
        infer_type: str,
        pubmed_context,
        system_prompt: str,
        temperature: float,
        ml_citations_context=None,
        prof_pov: bool = False,
        deadline: Optional[float] = None,
    ):
        return async_to_sync(self._checked_infer)(
            prompt,
            patient_context,
            plan_context,
            infer_type,
            pubmed_context,
            system_prompt,
            temperature,
            ml_citations_context,
            prof_pov,
            deadline=deadline,
        )

    @labelled_ml_calls("appeal")
    async def _checked_infer(
        self,
        prompt: str,
        patient_context: Optional[str],
        plan_context: Optional[str],
        infer_type: str,
        pubmed_context: Optional[str],
        system_prompt: str,
        temperature: float,
        ml_citations_context: Optional[List[str]] = None,
        prof_pov: bool = False,
        pa: bool = False,
        deadline: Optional[float] = None,
    ) -> List[Tuple[str, Optional[str]]]:
        # The fhi_ml_call* series say whether the transport answered; this
        # says what the appeal path made of the answer, exactly once per
        # invocation (ML_RESULTS_TOTAL). A backend that was up but answered
        # every prompt with a refusal or a runt read as 100% ok in the call
        # series while every draft it produced was rejected here.
        metric_model, _leg, _endpoint = self._metric_identity()
        try:
            outcome, results = await self._checked_infer_outcome(
                prompt,
                patient_context,
                plan_context,
                infer_type,
                pubmed_context,
                system_prompt,
                temperature,
                ml_citations_context,
                prof_pov,
                pa,
                deadline,
            )
        except ProviderUnavailable:
            # Never reached, or known gone, refused or out of budget: not a
            # completion this path rejected, nor a bug.
            record_ml_result(metric_model, infer_type, "unavailable")
            raise
        except Exception:
            record_ml_result(metric_model, infer_type, "error")
            raise
        record_ml_result(metric_model, infer_type, outcome)
        if outcome == "skipped_deadline":
            # Never asked (see _checked_infer_outcome): say so, rather than
            # an empty result that reads as a model that answered nothing.
            raise DeadlineSkipped(
                f"{self}: not asked, too little of the deadline left for a letter"
            )
        return results

    async def _checked_infer_outcome(
        self,
        prompt: str,
        patient_context: Optional[str],
        plan_context: Optional[str],
        infer_type: str,
        pubmed_context: Optional[str],
        system_prompt: str,
        temperature: float,
        ml_citations_context: Optional[List[str]],
        prof_pov: bool,
        pa: bool,
        deadline: Optional[float],
    ) -> Tuple[str, List[Tuple[str, Optional[str]]]]:
        """_checked_infer's work: the results, and what became of the
        completion (an ML_RESULTS_TOTAL result) for the wrapper to record.
        "skipped_deadline" means no call was made."""

        def _call_timeout() -> float:
            # ml_task_timeout clamps only to the attempt budget; the WS path
            # sets no attempt_deadline, just the requester's `deadline`. An
            # answer that lands after it is never read, so no call may
            # outlive it. (A window under 120s never strikes the backend,
            # see _note_budget_timeout.)
            timeout = ml_task_timeout("appeal")
            if deadline is not None:
                timeout = min(
                    timeout,
                    max(MIN_TASK_TIMEOUT_SECONDS, deadline - time.monotonic()),
                )
            return timeout

        def _no_time_for_a_letter() -> bool:
            # Cooperative deadline: threads can't be cancelled, so with only
            # seconds left of the requester's budget (or the attempt's, see
            # attempt_deadline) no further model call is made, the first one
            # included. A letter does not fit in that: the call would spend a
            # request (a paid one, on a hosted model) nobody reads, and its
            # timeout would be filed as a healthy model's outage.
            # (ml_task_timeout floors a spent attempt budget at
            # MIN_TASK_TIMEOUT_SECONDS, which would otherwise still send one.)
            lefts = [
                left
                for left in (
                    None if deadline is None else deadline - time.monotonic(),
                    remaining_attempt_budget(),
                )
                if left is not None
            ]
            if lefts and min(lefts) < MIN_RETRY_WINDOW_SECONDS:
                logger.debug(
                    f"{self}: skipping {infer_type} work -- {min(lefts):.0f}s "
                    f"left of the deadline, too little for a letter"
                )
                return True
            return False

        if _no_time_for_a_letter():
            return "skipped_deadline", []

        def _as_letter(text: Optional[str]) -> Optional[str]:
            """A letter starts at the letter: a chat-tuned model's "Sure, I
            can help you draft... Here's a simple one:" comes off the top of a
            full appeal as it arrives, so the checks below (and the retry they
            trigger) judge the letter itself, and the stored draft, the
            quality score and synthesis never see the preamble. Only this
            path: in a chat that opening is the assistant talking to the
            person (letter_openings)."""
            if infer_type == "full" and text:
                return strip_letter_preamble(text)
            return text

        # Extract URLs from the prompt to avoid checking them
        input_urls = []
        if prompt and isinstance(prompt, str):
            input_urls.extend(CleanerUtils.url_re.findall(prompt))
        if patient_context and isinstance(patient_context, str):
            input_urls.extend(CleanerUtils.url_re.findall(patient_context))
        # Each guard must check ITS OWN variable: checking patient_context here
        # (an old copy-paste) meant that whenever patient_context was None the
        # URLs inside plan/pubmed context were never registered as input URLs,
        # so url_fixer treated them as hallucinated -- network-validating and,
        # on any validation failure, silently stripping the very citations the
        # context provided.
        if plan_context and isinstance(plan_context, str):
            input_urls.extend(CleanerUtils.url_re.findall(plan_context))
        if pubmed_context and isinstance(pubmed_context, str):
            input_urls.extend(CleanerUtils.url_re.findall(pubmed_context))
        # Citations reach some calls only as context, not in the prompt (the
        # short medical-necessity prompt), and web search citations are
        # links: without this, a page the search found was probed again and,
        # when its publisher refused the probe, stripped from the letter.
        citations_text = render_citations_context(ml_citations_context)
        if citations_text:
            input_urls.extend(CleanerUtils.url_re.findall(citations_text))

        # The first call's outage (a 5xx, refused, a timeout); None when it
        # reached the model. Raised below when there is no time left to retry
        # it, or when the retry is not reached either: only a model unreached
        # on every try it got is "unavailable".
        first_failure: Optional[ProviderUnavailable] = None
        try:
            result = _as_letter(
                await self._infer_no_context(
                    prompt=prompt,
                    patient_context=patient_context,
                    plan_context=plan_context,
                    system_prompts=[system_prompt],
                    pubmed_context=pubmed_context,
                    temperature=temperature,
                    ml_citations_context=ml_citations_context,
                    # What is left of the attempt's and the requester's
                    # budget, re-read per call: these calls once ran on the
                    # instance default, outside the clamp.
                    timeout=_call_timeout(),
                    raise_on_unavailable=True,
                )
            )
        except ProviderUnavailable as e:
            # A provider now known to be unusable (gone, refused, out of
            # credit or budget, cooling down) raises, so the attempt is
            # recorded with that reason rather than as a model that answered
            # with nothing, and the retry is not spent on it. A passing
            # failure (a 5xx, a timeout) gets the retry, as it always has.
            if not can_be_asked(self):
                if isinstance(e, NoAnswerText):
                    # Reached, so not an outage; the retry would only be
                    # skipped.
                    return "no_completion", []
                raise
            # Reached and answered no text (NoAnswerText) is a no_completion,
            # not an outage.
            if not isinstance(e, NoAnswerText):
                first_failure = e
            result = None
        if _is_verbose_logging():
            logger.debug(
                f"Got result ({len(result) if result else 0} chars) from {self}: "
                f"{_log_preview(result)!r}"
            )
            logger.trace(f"Got result from {self}: {result}")
        else:
            logger.debug(
                f"Got result ({len(result) if result else 0} chars) from {self}"
            )
        # One retry
        if self.bad_result(result, infer_type):
            if _no_time_for_a_letter():
                # Asked once, too late for a second try: the outcome is what
                # that call gave. "skipped_deadline" is kept for a model that
                # was never asked (DeadlineSkipped).
                if result is None and first_failure is not None:
                    # It was not reached: an outage ("unavailable: <cause>"),
                    # as when both tries fail, not a model that answered
                    # nothing.
                    raise first_failure
                return ("rejected_bad_result" if result else "no_completion"), []
            # What the first try gave, so a rejected answer is still filed as
            # one when the retry gives nothing.
            first_result = result
            try:
                result = _as_letter(
                    await self._infer_no_context(
                        prompt=prompt,
                        patient_context=patient_context,
                        plan_context=plan_context,
                        system_prompts=[system_prompt],
                        pubmed_context=pubmed_context,
                        temperature=temperature,
                        ml_citations_context=ml_citations_context,
                        timeout=_call_timeout(),
                        raise_on_unavailable=True,
                    )
                )
            except NoAnswerText:
                # Reached, and it answered with no text: no_completion.
                result = None
            except ProviderUnavailable:
                if first_failure is not None:
                    # Unreached on both tries (a 5xx, refused, a timeout, an
                    # internal 401/403 we never park): raise, so the attempt
                    # reads "error / unavailable: HTTP 503" instead of as a
                    # model that answered nothing.
                    raise
                # Reached on the first try: the retry's outage does not make
                # it a model that could not be reached.
                result = None
            # Ok just an empty list, we failed: the model was reached but
            # nothing usable came back (no text on either try is
            # no_completion; a refusal or runt on either is a rejection).
            if self.bad_result(result, infer_type):
                return (
                    "rejected_bad_result"
                    if (result or first_result)
                    else "no_completion"
                ), []

        # If professional_to_finish then check if the result is a professional response | One retry
        if prof_pov or pa:
            c = 0
            last_okish = result
            # Capped at 2 retries and ~2 task budgets of wall clock. The old
            # cap of 5 meant a single _checked_infer future could hold an
            # executor thread for over half an hour of serial model calls,
            # long after the requesting client had given up.
            pov_loop_start = time.monotonic()
            pov_budget = 2 * ml_task_timeout("appeal")
            while (
                not self.check_is_ok(result, infer_type, prof_pov)
                and c < 2
                and time.monotonic() - pov_loop_start < pov_budget
                and not _no_time_for_a_letter()
            ):
                c = c + 1
                result = _as_letter(
                    await self._infer_no_context(
                        prompt=prompt,
                        patient_context=patient_context,
                        plan_context=plan_context,
                        system_prompts=[system_prompt],
                        pubmed_context=pubmed_context,
                        temperature=temperature,
                        ml_citations_context=ml_citations_context,
                        timeout=_call_timeout(),
                    )
                )
                if self.bad_result(result, infer_type):
                    result = last_okish
            if c > 0:
                logger.debug(
                    f"Professional/PA check: {c} retries, "
                    f"{'succeeded' if c < 2 else 'gave up'}"
                )

        # Off the event loop: url_fixer network-validates every URL the model
        # emitted that wasn't in the input (bounded 5s each, see
        # _bounded_is_valid_url). The appeal path already runs _checked_infer
        # inside a worker thread, but the escalation/prior-auth paths await it
        # directly on the ASGI loop, where these synchronous probes would
        # stall every other request on the pod. Plain asgiref sync_to_async
        # (not database_sync_to_async): this is non-ORM network/string work,
        # so the database variant's per-call connection churn buys nothing.
        # The DEDICATED cleaner pool, never bridge_executor: bridge workers
        # block waiting on model futures, and every model future depends on
        # this hop -- sharing the pool would deadlock generation under
        # saturation (see exec.py).
        after_cleaners = await sync_to_async(
            lambda: CleanerUtils.note_remover(
                CleanerUtils.url_fixer(
                    CleanerUtils.tla_fixer(result), input_urls=input_urls
                )
            ),
            thread_sensitive=False,
            executor=cleaner_executor,
        )()

        block_cleaned = remove_repeated_blocks(after_cleaners)

        cleaned = remove_repeated_sentences(block_cleaned)
        if cleaned is None:
            logger.debug(
                f"Result rejected due to severe repetition on type {infer_type}"
            )
            return "rejected_repetition", []

        logger.debug(f"Cleaned result ({len(cleaned)} chars) on type {infer_type}")
        logger.trace(f"Cleaned {cleaned} on type {infer_type}")

        return "accepted", [(infer_type, cleaned)]

    def _clean_extracted_field(
        self, response: str, label_regex: re.Pattern[str]
    ) -> Optional[str]:
        if self.invalid_diag_procedure_regex.search(response):
            return None
        cleaned = label_regex.sub("", response)
        return strip_boilerplate_service(cleaned)

    def _clean_procedure_response(self, response: str) -> Optional[str]:
        return self._clean_extracted_field(response, self.procedure_response_regex)

    def _clean_diagnosis_response(self, response: str) -> Optional[str]:
        return self._clean_extracted_field(response, self.diagnosis_response_regex)

    async def generate_prior_auth_response(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        prof_pov: bool = True,
    ) -> Optional[str]:
        """
        Generate a prior authorization response (or another short professional
        letter) from the model.

        Args:
            prompt: The prompt for the model
            system_prompt: Overrides PRIOR_AUTH_SYSTEM_PROMPT for callers that
                reuse this path for a different kind of letter (see
                generate_regulator_letter).
            prof_pov: Whether the letter is written by the professional
                (True) or the patient (False).

        Returns:
            Generated response or None
        """
        try:
            result = await self._checked_infer(
                system_prompt=system_prompt or PRIOR_AUTH_SYSTEM_PROMPT,
                prompt=prompt,
                pubmed_context=None,  # TODO: Add
                ml_citations_context=None,  # TODO: Add
                patient_context=None,  # TODO: Add
                plan_context=None,
                temperature=0.7,
                infer_type="prior_auth",
                prof_pov=prof_pov,
            )
        except ProviderUnavailable as e:
            # The caller moves on to its next model, as for no answer.
            logger.debug(f"{self}: prior auth not generated -- {e}")
            return None
        if result and len(result) > 0:
            return result[0][1]
        return None

    async def get_fax_number(self, denial: str) -> Optional[str]:
        shared = await self._shared_context_prompt(denial, ENTITY_TASKS["fax_number"])
        result = await self._infer_no_context(
            system_prompts=["You are a helpful assistant."],
            timeout=ml_task_timeout("entity"),
            raise_on_unavailable=True,
            prompt=shared
            or f"When possible output in the same format as is found in the denial. Tell me the appeal fax number is within the provided denial. If the fax number is unknown write UNKNOWN. If known just output the fax number without any pre-amble and as a snipper from the original doc. DO NOT GUESS IF YOU DON'T KNOW JUST SAY UNKNOWN. The denial follows: {denial}. Remember DO NOT GUESS IF YOU DON'T KNOW JUST SAY UNKNOWN.",
        )
        return result

    async def get_regulator_routing(self, text: str) -> Optional[RoutingAnswer]:
        """Ask who regulates the plan behind this letter, and whether to go now.

        The prompt is the one the fine-tuned model was trained on
        (``regulator_routing.ROUTING_PROMPT``) and the answer is its four
        lines; anything that doesn't parse reads as no answer. Low
        temperature: this is a classification, not a letter.
        """
        if not text or not text.strip():
            return None
        result = await self._infer_no_context(
            system_prompts=["You are a helpful assistant."],
            timeout=ml_task_timeout("entity"),
            raise_on_unavailable=True,
            temperature=0.1,
            prompt=f"{ROUTING_PROMPT} {text}",
        )
        answer = parse_routing_answer(result)
        if answer is None and result:
            logger.debug(
                f"{self}: regulator routing answer did not parse: {result[:120]!r}"
            )
        return answer

    async def get_regulator(self, text) -> Optional[str]:
        """The regulator's name, or None when the letter doesn't say.

        ``Unknown`` is a real answer from the model (an employer plan whose
        funding the letter never states) and comes back as None here, as the
        other entity readers return None for UNKNOWN.
        """
        answer = await self.get_regulator_routing(text)
        if answer is None or not answer.regulator_known:
            return None
        return answer.regulator

    async def get_insurance_company(self, denial: str) -> Optional[str]:
        """
        Extract insurance company name from the denial text

        Args:
            prompt: The denial letter text

        Returns:
            Extracted insurance company name or None
        """
        shared = await self._shared_context_prompt(
            denial, ENTITY_TASKS["insurance_company"]
        )
        result = await self._infer_no_context(
            system_prompts=["You are a helpful assistant."],
            timeout=ml_task_timeout("entity"),
            raise_on_unavailable=True,
            prompt=shared
            or f"When possible output in the same format as is found in the denial. Tell me which insurance company is within the provided denial. If it is not present or otherwise unknown write UNKNOWN. If known just output the answer without any pre-amble and as a snipper from the original doc. Remember: DO NOT GUESS IF YOU DON'T KNOW JUST SAY UNKNOWN. The denial follows: {denial}. Remember DO NOT GUESS IF YOU DON'T KNOW JUST SAY UNKNOWN.",
        )
        if result and "The insurance company is" in result:
            return result.split("The insurance company is")[1].strip()
        return result

    async def choose_insurance_company(
        self, denial: str, options: List[str]
    ) -> Optional[int]:
        """Which of ``options`` sent the letter, counting from 1; 0 for none
        of them, and None when the answer isn't one of those numbers."""
        task = insurer_match_task(options)
        result = await self._infer_no_context(
            system_prompts=["You are a helpful assistant."],
            timeout=ml_task_timeout("entity"),
            raise_on_unavailable=True,
            temperature=0.1,
            prompt=await self._shared_context_prompt(denial, task)
            or f"{task}\n\n<denial_letter>\n{denial}\n</denial_letter>",
        )
        # "2", "**2.**" or "2. Cigna", and nothing that only mentions a number.
        answer = re.fullmatch(
            r"[\s*(\[]*(\d{1,3})\b[\s*.):\]]*(.*?)[\s*.]*", result or ""
        )
        if answer is None or int(answer[1]) > len(options):
            return None
        number = int(answer[1])
        if answer[2] and (not number or answer[2] != options[number - 1]):
            return None
        return number

    async def get_plan_id(self, denial: str) -> Optional[str]:
        """
        Extract plan ID from the denial text

        Args:
            prompt: The denial letter text

        Returns:
            Extracted plan ID or None
        """
        shared = await self._shared_context_prompt(denial, ENTITY_TASKS["plan_id"])
        result = await self._infer_no_context(
            system_prompts=["You are a helpful assistant."],
            timeout=ml_task_timeout("entity"),
            raise_on_unavailable=True,
            prompt=shared
            or f"Extract the plan ID (an alphanumeric identifier code containing digits, like 'H5521-001', 'PLAN987654', 'GRP12345') from the following denial letter. Plan IDs are NOT common English words -- they are codes assigned by insurance companies. Output ONLY the ID value exactly as it appears in the document, nothing else. If no plan ID is present or you are unsure, write UNKNOWN. DO NOT GUESS. The denial follows: {denial}. Remember: output ONLY the identifier code, DO NOT GUESS IF YOU DON'T KNOW JUST SAY UNKNOWN.",
        )
        if result and "The plan ID is" in result:
            return result.split("The plan ID is")[1].strip()
        return result

    async def get_claim_id(self, denial: str) -> Optional[str]:
        """
        Extract claim ID from the denial text

        Args:
            prompt: The denial letter text

        Returns:
            Extracted claim ID or None
        """
        shared = await self._shared_context_prompt(denial, ENTITY_TASKS["claim_id"])
        result = await self._infer_no_context(
            system_prompts=["You are a helpful assistant."],
            timeout=ml_task_timeout("entity"),
            raise_on_unavailable=True,
            prompt=shared
            or f"Extract the claim ID (an alphanumeric identifier code containing digits, like 'CLM2024001234', '2024-12345-A', 'C987654321') from the following denial letter. Claim IDs are NOT common English words -- they are reference codes. It could be multiple but is normally just one. Output ONLY the ID value exactly as it appears in the document, nothing else. If no claim ID is present or you are unsure, write UNKNOWN. DO NOT GUESS. The denial follows: {denial}. REMEMBER DO NOT GUESS.",
        )
        if result and "Claim ID is" in result:
            return result.split("Claim ID is")[1].strip()
        return result

    async def get_date_of_service(self, denial: str) -> Optional[str]:
        """
        Extract date of service from the denial text

        Args:
            prompt: The denial letter text

        Returns:
            Extracted date of service or None
        """
        shared = await self._shared_context_prompt(
            denial, ENTITY_TASKS["date_of_service"]
        )
        result = await self._infer_no_context(
            system_prompts=["You are a helpful assistant."],
            timeout=ml_task_timeout("entity"),
            raise_on_unavailable=True,
            prompt=shared
            or f"When possible output in the same format as is found in the denial. Tell me the what the date of service was within the provided denial (it could be multiple or a date range, but it can also just be one day). If it is not present or otherwise unknown write UNKNOWN. If known just output the answer without any pre-amble and as a snipper from the original doc. The denial follows: {denial}",
        )
        if result and "Date of service is" in result:
            return result.split("Date of service is")[1].strip()
        return result

    async def get_procedure_and_diagnosis(
        self, prompt: str
    ) -> tuple[Optional[str], Optional[str]]:
        logger.debug(
            f"Getting procedure and diagnosis for {self} ({len(prompt)} chars)"
        )
        # The denial is the whole prompt here and the stage's instructions
        # are its system prompt, which the backend folds into the task.
        prompt = await self._shared_context_prompt(prompt, "") or prompt
        try:
            model_response = await self._infer_no_context(
                system_prompts=self.get_system_prompts("procedure"),
                prompt=prompt,
                timeout=ml_task_timeout("entity"),
                raise_on_unavailable=True,
            )
        except NoAnswerText:
            # Reached, but it answered with nothing: worth the one retry.
            model_response = None
        if model_response is None or "Diagnosis" not in model_response:
            logger.debug(
                "Retrying procedure/diagnosis query (no Diagnosis in response)"
            )
            model_response = await self._infer_no_context(
                system_prompts=self.get_system_prompts("procedure"),
                prompt=prompt,
                timeout=ml_task_timeout("entity"),
                raise_on_unavailable=True,
            )
        if model_response is not None:
            responses: list[str] = model_response.split("\n")
            if len(responses) == 2:
                r = (
                    self._clean_procedure_response(responses[0]),
                    self._clean_diagnosis_response(responses[1]),
                )
                return r
            elif len(responses) == 1:
                r = (self._clean_procedure_response(responses[0]), None)
                return r
            elif len(responses) > 2:
                procedure = None
                diagnosis = None
                for ra in responses:
                    if "Diagnosis" in ra:
                        diagnosis = self._clean_diagnosis_response(ra)
                    if "Procedure" in ra:
                        procedure = self._clean_procedure_response(ra)
                return (procedure, diagnosis)
            else:
                logger.debug(
                    "Non-understood response for procedure/diagnosis "
                    f"({len(model_response)} chars)"
                )
        else:
            logger.debug(f"No model response for {self.model}")
        return (None, None)

    async def _infer(
        self,
        system_prompts: list[str],
        prompt,
        patient_context=None,
        plan_context=None,
        pubmed_context=None,
        ml_citations_context=None,
        history: Optional[List[dict[str, str]]] = None,
        temperature=0.7,
        raise_http_errors: bool = False,
        timeout: Optional[float] = None,
        raise_on_unavailable: bool = False,
    ) -> Optional[Tuple[Optional[str], Optional[List[str]]]]:
        """
        Try and infer on a given model falling back to fallback in primary fails.

        ``raise_on_unavailable`` turns the three ways of not reaching the
        provider (below) into ProviderUnavailable instead of None.
        """
        if isinstance(prompt, AppealPrompt):
            prompt, system_prompts = shared_stage_prompt(prompt, system_prompts)
        # Filled in by __infer for each attempt that could not reach the
        # provider; those return None so the backup can be tried.
        transport_failures: list[str] = []
        try:
            for system_prompt in system_prompts:
                # Call the actual inference method
                raw_response = None
                # First HTTP error swallowed by the dual-mode race for this
                # prompt; surfaced after all fallbacks fail (see below).
                first_http_error: Optional[aiohttp.ClientResponseError] = None
                # The primary's HTTP error in sequential mode, held while the
                # backup gets its turn and raised afterwards if it did not
                # rescue the call.
                primary_http_error: Optional[aiohttp.ClientResponseError] = None
                # How the race's backup leg ended (dual mode): one that failed
                # is not asked again in this call, which only doubled its
                # requests, its strikes and the wait for its timeout.
                backup_leg_error: Optional[BaseException] = None
                backup_leg_failed = False
                # The sequential primary timed out, and the backup names that
                # very pair: asking it again would only wait out a second full
                # window (twice the clamp). A reset or a 502 is still retried.
                primary_hung_same_pair = False
                if self.dual_mode and self.backup_api_base:
                    # In dual mode, run primary and backup concurrently and return the first result
                    primary_task = asyncio.create_task(
                        self.__timeout_infer(
                            system_prompt=system_prompt,
                            prompt=prompt,
                            patient_context=patient_context,
                            plan_context=plan_context,
                            pubmed_context=pubmed_context,
                            ml_citations_context=ml_citations_context,
                            temperature=temperature,
                            history=history,
                            model=self.model,
                            raise_http_errors=raise_http_errors,
                            transport_failures=transport_failures,
                            timeout=timeout,
                        )
                    )

                    # Its own list, so it can be told apart from the primary.
                    backup_leg_failures: list[str] = []
                    backup_task = asyncio.create_task(
                        self.__timeout_infer(
                            system_prompt=system_prompt,
                            prompt=prompt,
                            patient_context=patient_context,
                            plan_context=plan_context,
                            pubmed_context=pubmed_context,
                            ml_citations_context=ml_citations_context,
                            temperature=temperature,
                            history=history,
                            model=self.backup_model,
                            api_base=self.backup_api_base,
                            raise_http_errors=raise_http_errors,
                            transport_failures=backup_leg_failures,
                            timeout=timeout,
                        )
                    )

                    legs = (primary_task, backup_task)

                    def _abandon_legs() -> None:
                        # The caller was cancelled (a probe's or a chat turn's
                        # wait_for). Cancelling this coroutine did not cancel
                        # the legs it created, so both ran on to their own
                        # timeout holding sockets and a GPU slot, and a leg
                        # that then raised logged "Task exception was never
                        # retrieved".
                        for leg in legs:
                            if not leg.done():
                                leg.cancel()
                                leg.add_done_callback(_log_abandoned_task_quietly)

                    # Wait for the first task to complete
                    try:
                        done, pending = await asyncio.wait(
                            legs, return_when=asyncio.FIRST_COMPLETED
                        )
                    except asyncio.CancelledError:
                        _abandon_legs()
                        raise

                    # Get the result from the completed task(s). Every done
                    # task is retrieved (they have already finished, so this
                    # adds no latency): skipping one would leave its exception
                    # unretrieved and asyncio would log "Task exception was
                    # never retrieved" at GC. HTTP errors from the racing legs
                    # are remembered (first one wins) so they can be surfaced
                    # to probes / status-handling subclasses below.
                    for task in done:
                        try:
                            result = await task
                        except Exception as e:
                            if (
                                isinstance(e, aiohttp.ClientResponseError)
                                and first_http_error is None
                            ):
                                first_http_error = e
                            logger.debug(
                                f"{self}: dual-mode candidate failed -- "
                                f"{describe_model_error(e)}"
                            )
                            continue
                        if raw_response is None and result and result[0]:
                            raw_response = result
                    # If the first result was not valid grab the pending task.
                    # Otherwise the first valid answer wins: cancel the
                    # straggler rather than awaiting it, which would stall
                    # every dual-mode call on the slower backend (a dead one
                    # adds its whole connect timeout) and let its late result
                    # overwrite the fast one.
                    if raw_response is None:
                        for task in pending:
                            try:
                                result = await task
                                if result and result[0]:
                                    raw_response = result
                                    break
                            except asyncio.CancelledError:
                                _abandon_legs()
                                raise
                            except Exception as e:
                                if (
                                    isinstance(e, aiohttp.ClientResponseError)
                                    and first_http_error is None
                                ):
                                    first_http_error = e
                                logger.debug(
                                    f"{self}: dual-mode candidate failed -- "
                                    f"{describe_model_error(e)}"
                                )
                    else:
                        _abandon_legs()
                    transport_failures.extend(backup_leg_failures)
                    if backup_task.done() and not backup_task.cancelled():
                        backup_leg_error = backup_task.exception()
                    # An empty answer is asked again below, as before; an
                    # HTTP error, a timeout, a refused connect or a skip is not.
                    backup_leg_failed = backup_leg_error is not None or any(
                        not isinstance(f, _EmptyAnswerNote) for f in backup_leg_failures
                    )
                else:
                    notes_from = len(transport_failures)
                    try:
                        raw_response = await self.__timeout_infer(
                            system_prompt=system_prompt,
                            prompt=prompt,
                            patient_context=patient_context,
                            plan_context=plan_context,
                            pubmed_context=pubmed_context,
                            ml_citations_context=ml_citations_context,
                            temperature=temperature,
                            history=history,
                            model=self.model,
                            raise_http_errors=raise_http_errors,
                            transport_failures=transport_failures,
                            timeout=timeout,
                        )
                    except aiohttp.ClientResponseError as e:
                        # An HTTP error from the primary used to escape the
                        # whole prompt loop, so the backup endpoint below was
                        # never tried and the legacy backend's "a retry against
                        # the same endpoint still rescues a single 502" did not
                        # hold. Hold it while the backup answers; if the backup
                        # does not, it is raised below and handled exactly as
                        # before (logged by status, or re-raised for callers
                        # that asked for HTTP errors).
                        primary_http_error = e
                        if self.backup_api_base:
                            logger.debug(
                                f"{self}: {self.model} at {self.api_base} failed "
                                f"-- {describe_model_error(e)}; trying the backup"
                            )
                        raw_response = None
                    primary_hung_same_pair = (
                        self.backup_api_base,
                        self.backup_model,
                    ) == (self.api_base, self.model) and any(
                        isinstance(note, _TimeoutNote)
                        for note in transport_failures[notes_from:]
                    )
                if raw_response and raw_response[0]:
                    return raw_response

                if backup_leg_error is not None:
                    # The race's backup leg raised (an HTTP error): asking it
                    # again would raise the same, so this is the outcome the
                    # second ask used to end in.
                    raise backup_leg_error
                # Try backup API if primary failed (even in dual mode, when
                # the race's backup leg answered empty rather than failed).
                # Same kwargs as the primary call: this fallback used to omit
                # ml_citations_context and history, so an appeal served by the
                # backup silently lost its citations context and a chat turn
                # served by the backup lost the whole conversation history.
                if (
                    self.backup_api_base
                    and not backup_leg_failed
                    and not primary_hung_same_pair
                ):
                    backup_response = await self.__timeout_infer(
                        system_prompt=system_prompt,
                        prompt=prompt,
                        patient_context=patient_context,
                        plan_context=plan_context,
                        pubmed_context=pubmed_context,
                        ml_citations_context=ml_citations_context,
                        temperature=temperature,
                        history=history,
                        model=self.backup_model,
                        api_base=self.backup_api_base,
                        raise_http_errors=raise_http_errors,
                        transport_failures=transport_failures,
                        timeout=timeout,
                    )
                    if backup_response and backup_response[0]:
                        return backup_response
                if primary_http_error is not None:
                    # The backup did not rescue it: the primary's HTTP error
                    # is the outcome of this call.
                    raise primary_http_error
                # Every fallback for this prompt struck out. If the dual-mode
                # race swallowed an HTTP error above, surface it now to
                # callers that opted in -- the startup probe reports the real
                # status ("HTTP 404 model does not exist") instead of "empty
                # or no response", and status-handling subclasses (429
                # back-off) still see it. Otherwise fall through and try the
                # next system prompt.
                if first_http_error is not None and (
                    raise_http_errors or self._propagate_http_errors
                ):
                    raise first_http_error

        except aiohttp.ClientResponseError as e:
            # Subclasses that opt in (via _propagate_http_errors) handle
            # status-specific HTTP errors themselves (e.g. 429 backoff in
            # RemoteAnthropic). The probe path
            # (raise_http_errors=True) also wants the raw status surfaced so it
            # can report *why* a backend is unreachable. Otherwise preserve the
            # original contract of returning None on transport errors.
            if self._propagate_http_errors or raise_http_errors:
                raise
            if _http_status_is_expected(e.status) or spend.quota_refusal(
                e.status, _error_body_of(e)
            ):
                # Quota/auth/rate-limit conditions are an operational state of
                # the provider account, not an application error: one concise
                # line, no stack trace. A refusal that __infer filed (key,
                # account, credit) logged once when it was filed, and the
                # pair is skipped until it may have changed.
                _log_account_refusal(self, e)
            else:
                # NOTE: context-length overflows are detected and handled in
                # __infer (where the response body is available) and never
                # reach here as an exception -- see
                # _http_error_indicates_context_overflow there.
                # __infer already logged the status with a body preview; the
                # traceback for an HTTP status is aiohttp internals, so keep
                # this to one actionable line.
                logger.error(
                    f"{self}: giving up on {self.api_base} -- "
                    f"{describe_model_error(e)}"
                )
            if raise_on_unavailable:
                raise _unavailable_from(
                    transport_failures + [describe_model_error(e)]
                ) from e
        except MODEL_TRANSPORT_ERRORS as e:
            # Transport failures are logged (classified) per-attempt in
            # __infer; anything landing here was raised outside that wrapper.
            logger.warning(
                f"{self}: giving up on {self.api_base} -- {describe_model_error(e)}"
            )
            if raise_on_unavailable:
                # With the other endpoint's notes, so a model reached there
                # (it answered with nothing) is NoAnswerText, not an outage.
                raise _unavailable_from(
                    transport_failures + [describe_model_error(e)]
                ) from e
        except Exception as e:
            logger.opt(exception=True).error(
                f"Unexpected error calling {self.api_base} for {self}"
            )
            if raise_on_unavailable:
                raise ProviderUnavailable(f"{type(e).__name__}: {e}") from e

        if raise_on_unavailable and transport_failures:
            raise _unavailable_from(transport_failures)
        return None

    def _supports_custom_temperature(self, model: str) -> bool:
        """Whether ``model`` accepts a non-default ``temperature``.

        OpenAI's reasoning models (the gpt-5 family and o-series) reject any
        temperature other than the default with HTTP 400 ("Only the default
        (1) value is supported"), on both openai.com and Azure OpenAI
        deployments; Claude 4.7 and newer removed the sampling parameters
        altogether and 400 the same way (see
        ``_CLAUDE_NO_SAMPLING_PREFIXES``). For those models the request body
        must omit the field entirely or every call fails. Matched on the bare
        deployment/model name so provider-prefixed registrations
        (``azure-openai/gpt-5``, ``azure-anthropic/claude-fable-5``) are
        covered too. Deployments that can't be recognized by name are caught
        at runtime instead: a temperature-rejection 400 lands them in
        ``_temperature_unsupported_models`` (see ``__infer`` for the
        OpenAI-compatible transport and ``RemoteAzureClaude._do_infer`` for
        the Anthropic Messages one).
        """
        if model in self._temperature_unsupported_models:
            return False
        name = model.split("/")[-1].lower()
        # The family ships dotted point releases (gpt-5.1 ... gpt-5.5) and
        # hyphenated variants (gpt-5-mini, gpt-5.1-codex, dated snapshots); all
        # of them reject a custom temperature.
        #
        # Anchored on the WHOLE identifier rather than a prefix. Azure
        # deployment names are operator-chosen, so "gpt-5.production" or
        # "gpt-5.5x" may be a non-reasoning model behind a suggestive name, and
        # silently dropping a temperature it does support is a worse failure
        # than the single 400 this check exists to avoid. Unrecognized
        # deployments are still caught at runtime (see the docstring).
        if re.match(r"^gpt-5(\.\d+)?($|-)", name):
            return False
        if re.match(r"^o[134](-|$)", name):
            return False
        if name.startswith(_CLAUDE_NO_SAMPLING_PREFIXES):
            return False
        return True

    def _model_marked_missing(self, api_base: str, model: str) -> bool:
        """Whether ``model`` at ``api_base`` is inside its not-served cooldown.

        Expired entries are dropped so the next call probes the endpoint live
        again (a redeploy may have brought the model back).
        """
        deadline = self._missing_models.get((api_base, model))
        if deadline is None:
            return False
        if time.monotonic() >= deadline:
            self._missing_models.pop((api_base, model), None)
            return False
        return True

    def _note_missing_model(self, api_base: str, model: str, detail: str) -> None:
        """Flag ``model`` at ``api_base`` as not served there.

        Logs a single WARNING per cooldown window (in-flight calls that were
        already past the skip gate when the first one hit the error stay
        quiet), then ``__infer`` skips the pair until the cooldown expires so
        a local endpoint without the model isn't re-hit -- and re-logged --
        on every inference call.
        """
        if not self._model_marked_missing(api_base, model):
            logger.warning(
                f"{self}: model {model} is not served at {api_base}; skipping "
                f"this backend for the next "
                f"{self.MODEL_MISSING_BACKOFF_SECONDS:.0f}s ({detail})"
            )
        self._missing_models[(api_base, model)] = (
            time.monotonic() + self.MODEL_MISSING_BACKOFF_SECONDS
        )
        self._pair_reasons[(api_base, model)] = "model not served"

    def _pair_refused(self, api_base: str, model: str) -> bool:
        """Whether the pair is inside a refusal cooldown (see
        _note_http_refusal). Expired entries are dropped so the next call
        asks the provider live again (a rotated key, a reinstated account)."""
        deadline = self._refused_pairs.get((api_base, model))
        if deadline is None:
            return False
        if time.monotonic() >= deadline:
            self._refused_pairs.pop((api_base, model), None)
            return False
        return True

    def _note_http_refusal(
        self, api_base: str, model: str, status: int, body: str, probe: bool
    ) -> Optional[str]:
        """File an HTTP error that will repeat on every call, so the pair is
        skipped, and left out of routing, instead of asked again per request.

        Returns how it was filed: "missing_model" for a retired or unknown
        model (the MODEL_MISSING_BACKOFF_SECONDS backoff), "credit" for a
        credit or quota refusal (the provider is paused for the day in the
        spend ledger, on every pod), "refused" for a revoked key or disabled
        account (HTTP 401/403, a FHI_AUTH_REFUSAL_COOLDOWN_SECONDS backoff),
        or None for an error that says nothing lasting. A probe files the
        first two, which are facts about the provider, but never starts a
        refusal cooldown, so the deploy check keeps reporting what it sees.
        Only outside providers are put in a refusal cooldown or struck for
        an HTTP error.
        """
        external = bool(getattr(self, "external", False))
        # A 400 from our own servers can quote the request back (vLLM's
        # validation errors do), so only a provider's 400 is read for a
        # retirement; ours say "does not exist" with a 404.
        if (status != 400 or external) and _http_error_indicates_retired_model(
            status, body
        ):
            self._note_missing_model(
                api_base, model, f"HTTP {status}: {provider_body_for_log(body)}"
            )
            return "missing_model"
        if (
            len(self._key_ring) >= 2
            and spend.quota_refusal(status, body)
            and not self._key_ring.all_out_of_credit()
        ):
            # One key out of credit while another only rests after a rate
            # limit: the provider is not out of credit, so it is not paused
            # for the day. The refused key's own cooldown keeps it unsent.
            return "refused"
        if self._note_spend_refusal(status, body):
            return "credit"
        if probe or not external:
            # Our own servers are asked again at once: a 401 there is a
            # setting to fix, and parking them would hide it.
            return None
        if status in (404, 405) or status >= 500:
            # An outside endpoint that answers but cannot serve (a removed
            # route, a provider outage) strikes like one that cannot be
            # reached, so it cools down instead of failing every request.
            self._note_transport_failure(api_base, model, f"HTTP {status}")
            return None
        if status not in (401, 403) and not spend.quota_refusal(status, body):
            return None
        if len(self._key_ring) >= 2:
            # Filed against the key that was sent (_key_after_refusal parked
            # it), not the pair: parking the pair would take a fallback key
            # that still works, or a primary whose rate limit is about to
            # lift, out with the key that was refused. The pair is skipped
            # while every key is parked (_local_skip), so a provider that
            # refuses every key is still not asked on every turn.
            if self._key_ring.all_spent():
                logger.warning(
                    f"{self}: {model} at {api_base} refused every configured "
                    f"key (HTTP {status}); skipping it until a key's cooldown "
                    f"ends. Check the API keys and the account."
                )
            return "refused"
        window = _env_float("FHI_AUTH_REFUSAL_COOLDOWN_SECONDS", 900.0)
        if not self._pair_refused(api_base, model):
            logger.warning(
                f"{self}: {model} at {api_base} refused the request "
                f"(HTTP {status}); skipping it for the next {window:.0f}s. "
                f"Check the API key and the account."
            )
        self._refused_pairs[(api_base, model)] = time.monotonic() + window
        self._pair_reasons[(api_base, model)] = f"refused (HTTP {status})"
        return "refused"

    def _local_skip(self, api_base: str, model: str) -> Optional[Tuple[str, str]]:
        """Why a call to the pair should stay off the wire now, as (failure
        metric reason, what the caller is told), or None. In-memory only.
        Callers skip it for probes, which always ask the provider live."""
        if self._model_marked_missing(api_base, model):
            return "skipped_missing_model", "not served here"
        if self._pair_refused(api_base, model):
            return "skipped_refused", "refused recently (key or account)"
        if self._key_ring.all_spent():
            return "skipped_refused", "every key refused or rate limited recently"
        # A provider whose budget for this use is spent, or that refused for
        # credit or quota today (ml/spend.py). Checked at the send too, so a
        # model chosen before the budget ran out (a retry reusing the turn's
        # models, say) is stopped.
        if not self._spend_allows():
            return "skipped_budget", "budget spent"
        if self._transport_cooling(api_base, model):
            # Skipped because the provider was unreachable moments ago: for
            # the caller that asked, that is still "unreachable".
            return "skipped_cooling", "in transport-failure cooldown"
        return None

    # Transport-failure cooldown: the hourly health sweep can leave a dead
    # backend routable for up to an hour, and every request fanned to it
    # burns its whole timeout. Three transport-classified failures inside a
    # minute (budget timeouts: inside TIMEOUT_STRIKE_KEEP_SECONDS) put the
    # (api_base, model) pair on a short cooldown so the next requests skip it
    # instantly; the pair is re-probed when the cooldown expires. The startup
    # probe path (raise_http_errors=True) neither counts strikes nor honors
    # the skip, so probes always see current reality.
    TRANSPORT_STRIKE_WINDOW_SECONDS: ClassVar[float] = 60.0
    TRANSPORT_STRIKES_TO_COOL: ClassVar[int] = 3
    # How long a budget-timeout strike counts. Those are deduped to one per
    # strike window (see _note_budget_timeout), so while they counted for
    # only that window no two ever counted at once, and a backend that only
    # hangs never cooled down.
    TIMEOUT_STRIKE_KEEP_SECONDS: ClassVar[float] = 600.0

    def _transport_cooling(self, api_base: str, model: str) -> bool:
        """Whether the pair is inside a transport-failure cooldown.

        Expired entries are dropped so the next call probes the endpoint
        live again.
        """
        deadline = self._transport_cooldowns.get((api_base, model))
        if deadline is None:
            return False
        if time.monotonic() >= deadline:
            self._transport_cooldowns.pop((api_base, model), None)
            return False
        return True

    def _note_transport_failure(
        self,
        api_base: str,
        model: str,
        detail: str,
        keep_for: Optional[float] = None,
        connect_failed: bool = False,
    ) -> None:
        """Record a transport failure; start a cooldown on repeated strikes.

        The strike counts for ``keep_for`` seconds, by default
        TRANSPORT_STRIKE_WINDOW_SECONDS, so the list holds when each strike
        stops counting. Locked: callers run on parallel executor threads, and
        the strike list is a read-modify-write.

        ``connect_failed`` marks a failure to connect at all (DNS, refused,
        TLS). For an external endpoint each cooldown those start since it
        last answered is four times the one before, up to an hour: a host
        that is gone stops costing a failed connect and a WARNING on every
        request every two minutes. Our own servers keep the flat cooldown,
        so one back from a restart is asked again soon.

        A failure while the pair is already cooling comes from a call sent
        before the cooldown began, so it is not counted: a burst of calls in
        flight during one short blip would otherwise restart the cooldown
        and escalate it every three failures.
        """
        now = time.monotonic()
        key = (api_base, model)
        keep = self.TRANSPORT_STRIKE_WINDOW_SECONDS if keep_for is None else keep_for
        cooldown = _env_float("FHI_TRANSPORT_COOLDOWN_SECONDS", 120.0)
        escalate = connect_failed and bool(getattr(self, "external", False))
        with self._strike_lock:
            if self._transport_cooldowns.get(key, 0.0) > now:
                # A call sent before this cooldown began: its failure is the
                # same outage, so it neither restarts nor escalates it.
                return
            strikes = [
                expires
                for expires in self._transport_strikes.get(key, [])
                if expires > now
            ]
            strikes.append(now + keep)
            cooled = len(strikes) >= self.TRANSPORT_STRIKES_TO_COOL
            if cooled:
                recools = self._transport_recools.get(key, 0)
                if escalate:
                    cooldown = min(cooldown * 4**recools, 3600.0)
                    # Held where the cap is reached: a host gone for weeks
                    # would otherwise count past what a float can hold.
                    self._transport_recools[key] = min(recools + 1, 8)
                self._transport_cooldowns[key] = now + cooldown
                self._transport_strikes.pop(key, None)
                self._pair_reasons[key] = f"unreachable ({detail})"
            else:
                self._transport_strikes[key] = strikes
        if cooled:
            logger.warning(
                f"{self}: {model} at {api_base} hit {len(strikes)} recent "
                f"transport failures ({detail}); cooling down for {cooldown:.0f}s"
            )

    def _note_answered(self, api_base: str, model: str) -> None:
        """The pair answered, with any status: an outage that was escalating
        its cooldowns is over, so the next one starts from the short
        cooldown again."""
        self._transport_recools.pop((api_base, model), None)

    def _note_reachable(self, api_base: str, model: str) -> None:
        """A /models request to the pair's endpoint answered and listed the
        model (the health sweep): the host is up. An outside endpoint
        cooling down after failed connects (an escalated cooldown, see
        _note_transport_failure) is asked again now, its strikes dropped and
        its escalation reset. A cooldown started by 5xx or timeout strikes
        stays, since an answer to /models says nothing about generation. The
        refused flag always stays: /models can list a model whose key is
        refused. The missing flag stays only for an outside provider, which
        can list a model its chat endpoint still refuses; our own servers
        say "does not exist" from the very list /models just showed the
        model in, so theirs is cleared. Never raises."""
        key = (api_base, model)
        try:
            with self._strike_lock:
                # Only a connect-failure cooldown leaves the pair here: any
                # HTTP answer since then would have cleared it.
                if key in self._transport_recools:
                    self._transport_cooldowns.pop(key, None)
                    self._transport_strikes.pop(key, None)
            if not getattr(self, "external", False):
                # A call would now be served; an outside provider's flag
                # waits for a served call or the backoff.
                self._missing_models.pop(key, None)
            self._note_answered(api_base, model)
        except Exception as e:
            logger.debug(f"{self}: reachability not noted: {type(e).__name__}")

    def _note_served(self, api_base: str, model: str) -> None:
        """The pair answered a request with a 2xx: whatever had it parked
        (missing, refused, cooling) no longer holds, so it is routed to
        again at once rather than when the backoff runs out."""
        key = (api_base, model)
        self._transport_recools.pop(key, None)
        self._transport_cooldowns.pop(key, None)
        self._refused_pairs.pop(key, None)
        self._missing_models.pop(key, None)
        # Nor do its pending strikes: a pair that answers is busy, not hung,
        # and a budget-timeout strike counts for TIMEOUT_STRIKE_KEEP_SECONDS,
        # so three timeouts between answers cooled a serving backend down.
        # Locked: _note_transport_failure and _note_budget_timeout update
        # these from executor threads.
        with self._strike_lock:
            self._transport_strikes.pop(key, None)
            self._timeout_strike_last.pop(key, None)

    def _note_budget_timeout(
        self, api_base: Optional[str], model: str, timeout: float
    ) -> None:
        """Strike a call that got no answer within its whole budget, when the
        budget says something about the backend.

        Budget timeouts strike ONLY when (a) the backend had a GENEROUS
        window (>=120s of nothing is a wedged backend, not deadline pressure
        -- tight windows near a requester deadline must never strike a
        healthy-but-busy backend) and (b) at most once per endpoint per
        strike-window: the appeal path fires 4 near-simultaneous legs (2
        temperatures x dual-mode), so per-leg strikes let ONE slow long-prompt
        inference trip the whole 120s cooldown at once and zero generation
        right when the backend was merely busy (a self-amplifying brownout).
        Deduped, one busy episode is one strike (harmless, decays), while an
        accept-then-hang backend keeps striking across requests and cools down
        instead of burning every caller's full budget until the hourly health
        sweep: each strike counts for TIMEOUT_STRIKE_KEEP_SECONDS, well past
        the dedup window, so the strikes of separate hung calls add up.
        Genuinely-unreachable hosts still strike within seconds via the
        connect-phase handler.
        """
        if timeout < 120.0 or not api_base:
            return
        now = time.monotonic()
        pair = (api_base, model)
        # Locked check-then-set: the parallel legs live on separate executor
        # threads and expire together, so an unguarded check would let them
        # all strike at once.
        with self._strike_lock:
            last = self._timeout_strike_last.get(pair, float("-inf"))
            should_strike = now - last >= self.TRANSPORT_STRIKE_WINDOW_SECONDS
            if should_strike:
                self._timeout_strike_last[pair] = now
        if should_strike:
            self._note_transport_failure(
                api_base,
                model,
                f"no answer within a generous {timeout:.0f}s window",
                keep_for=self.TIMEOUT_STRIKE_KEEP_SECONDS,
            )

    def unavailable_reason(self) -> Optional[str]:
        """Why this instance cannot be asked now, or None when it can: every
        endpoint it serves from is flagged as not serving the model, as
        having refused us (key or account), or as cooling down after
        transport failures. In-memory only, never a network call, so it is
        safe on the request path. These flags live in this process.
        """
        if self._key_ring.all_spent():
            return "every configured key refused or rate limited recently"
        pairs = [(self.api_base, self.model)]
        if self.backup_api_base:
            pairs.append((self.backup_api_base, self.backup_model))
        reasons: list[str] = []
        for api_base, model in pairs:
            if not api_base:
                continue
            if not (
                self._model_marked_missing(api_base, model)
                or self._pair_refused(api_base, model)
                or self._transport_cooling(api_base, model)
            ):
                return None
            reason = self._pair_reasons.get((api_base, model), "unavailable")
            if reason not in reasons:
                reasons.append(reason)
        return "; ".join(reasons) or None

    def is_available(self) -> bool:
        """False while EVERY endpoint this instance can serve is flagged (see
        unavailable_reason), so the router stops selecting it for fan-out;
        fail-open otherwise. The router's own fail-open guard
        (_filter_available) still keeps a last resort if this empties a pool.
        """
        return self.unavailable_reason() is None

    async def __timeout_infer(
        self,
        *args,
        timeout: Optional[float] = None,
        **kwargs,
    ) -> Optional[Tuple[Optional[str], Optional[List[str]]]]:
        """
        Do an inference with timeout.

        ``timeout`` overrides the instance default (``self._timeout``) so
        interactive tasks (chat, entity extraction) can run with tighter
        budgets than full appeal generation.
        """
        effective_timeout = timeout if timeout is not None else self._timeout
        call_model = kwargs.get("model") or self.model
        # api_base is passed only for the backup leg (see _infer).
        metric_model, leg, endpoint = self._metric_identity(
            kwargs.get("api_base"), kwargs.get("model")
        )
        started = time.monotonic()
        if effective_timeout is not None:
            try:
                # Use async_timeout instead of asyncio.wait_for
                async with async_timeout(effective_timeout):
                    result = await self.__infer(
                        *args, request_timeout=effective_timeout, **kwargs
                    )
                record_ml_call(
                    metric_model,
                    "ok" if result and result[0] else "none",
                    time.monotonic() - started,
                    leg=leg,
                    endpoint=endpoint,
                )
                return result
            except asyncio.TimeoutError:
                logger.warning(
                    f"Timed out querying {self} after {effective_timeout:.0f}s"
                )
                record_ml_call(
                    metric_model,
                    "timeout",
                    time.monotonic() - started,
                    leg=leg,
                    endpoint=endpoint,
                )
                failures = kwargs.get("transport_failures")
                if failures is not None:
                    failures.append(
                        _TimeoutNote(
                            f"{call_model}: no answer within {effective_timeout:.0f}s"
                        )
                    )
                # Strikes only when the window was generous, once per strike
                # window (see _note_budget_timeout), and never for a probe:
                # probes do not count strikes (see the comment above
                # TRANSPORT_STRIKE_WINDOW_SECONDS).
                if not kwargs.get("raise_http_errors"):
                    self._note_budget_timeout(
                        kwargs.get("api_base") or self.api_base,
                        call_model,
                        effective_timeout,
                    )
                return None
            except Exception:
                # __infer re-raises HTTP errors so _infer and the opted-in
                # subclasses can act on the status. That call still happened:
                # count it, or the failure counter climbs while the call
                # counter stands still and failures / calls reads over 100%.
                record_ml_call(
                    metric_model,
                    "error",
                    time.monotonic() - started,
                    leg=leg,
                    endpoint=endpoint,
                )
                raise
            except asyncio.CancelledError:
                # The losing leg of a dual-mode race is cancelled once its
                # sibling answers. It was a real request on the wire, and a
                # backup that accepts-then-hangs would otherwise never show
                # in any series for as long as the primary keeps winning.
                record_ml_call(
                    metric_model,
                    "cancelled",
                    time.monotonic() - started,
                    leg=leg,
                    endpoint=endpoint,
                )
                raise
        else:
            try:
                result = await self.__infer(*args, **kwargs)
            except asyncio.CancelledError:
                record_ml_call(
                    metric_model,
                    "cancelled",
                    time.monotonic() - started,
                    leg=leg,
                    endpoint=endpoint,
                )
                raise
            except Exception:
                record_ml_call(
                    metric_model,
                    "error",
                    time.monotonic() - started,
                    leg=leg,
                    endpoint=endpoint,
                )
                raise
            record_ml_call(
                metric_model,
                "ok" if result and result[0] else "none",
                time.monotonic() - started,
                leg=leg,
                endpoint=endpoint,
            )
            return result

    async def __infer(
        self,
        system_prompt,
        prompt,
        patient_context,
        plan_context,
        temperature,
        model,
        pubmed_context=None,
        ml_citations_context=None,
        history: Optional[List[dict[str, str]]] = None,
        api_base=None,
        raise_http_errors: bool = False,
        *,
        request_timeout: Optional[float] = None,
        transport_failures: Optional[list] = None,
    ) -> Optional[Tuple[Optional[str], Optional[List[str]]]]:
        if api_base is None:
            api_base = self.api_base
        # Guard the EFFECTIVE host, not self.api_base. RemoteHealthInsurance is
        # explicitly constructable with only a backup host (it raises just when
        # both are unset), and the dual-mode / fallback legs of _infer pass
        # api_base=self.backup_api_base. Testing self.api_base there discarded a
        # perfectly good backup host and returned None, so a backup-only
        # deployment registered the backend and then contributed zero appeals
        # with no error anywhere -- a silent zero-appeal cause. Checked before
        # the log line below, which otherwise prints "at None".
        if api_base is None:
            return None
        metric_model, leg, endpoint = self._metric_identity(api_base, model)
        # Recently answered "model does not exist", refused us, spent its
        # budget or failed to connect: skip quietly until that passes instead
        # of re-hitting (and re-logging) it on every call. The startup probe
        # (raise_http_errors) always asks live so it reports current reality.
        # Decided before the "Calling" line below: a skipped model never goes
        # on the wire, and a log that said "Calling X" and then "skipping X"
        # read as an attempt that failed.
        skip = None if raise_http_errors else self._local_skip(api_base, model)
        if skip is not None:
            reason, why = skip
            logger.debug(f"{self}: skipping {model} at {api_base} -- {why}")
            if transport_failures is not None:
                transport_failures.append(f"{model} via {api_base}: {why}")
            # Nothing went on the wire, but __timeout_infer still files this
            # as outcome=none; give that "none" its reason, so the failure
            # rate does not fall during the outage that started the skip.
            record_ml_failure(metric_model, reason, leg=leg, endpoint=endpoint)
            return None
        logger.debug(
            f"Calling {model} at {api_base} (prompt_len={len(prompt) if prompt else 0}, "
            f"system_prompt_len={len(system_prompt) if system_prompt else 0})"
        )
        if self.token is None:
            logger.warning(f"No token provided for {model}")
        if prompt is None:
            logger.debug("No prompt supplied; skipping inference")
            return None
        url = f"{api_base}/chat/completions"
        json_result = {}
        # sock_connect bounds the TCP/TLS handshake so an unreachable host
        # fails in seconds instead of consuming the whole task budget; total
        # mirrors the outer async_timeout so aiohttp cleans up its own
        # transport when the budget expires. No sock_read: non-streaming
        # completions are legitimately silent until the full body arrives.
        client_timeout = aiohttp.ClientTimeout(
            total=request_timeout if request_timeout is not None else self._timeout,
            sock_connect=_env_float("FHI_ML_SOCK_CONNECT", 10.0),
        )
        try:
            async with aiohttp.ClientSession(timeout=client_timeout) as s:
                context_extra = self._build_context_extra(
                    patient_context,
                    pubmed_context,
                    plan_context,
                    ml_citations_context,
                    prompt=prompt,
                )

                # Detect if backend supports system messages
                # Some backends (e.g., Mistral VLLM) do not support the system role; in those cases, embed the system prompt in the user message.

                messages = []
                system_extra = ""
                if self.supports_system:
                    messages += [
                        {"role": "system", "content": system_prompt},
                    ]
                elif self.system_as_user:
                    # If the system prompt is to be treated as a user message
                    messages += [
                        {"role": "user", "content": system_prompt},
                    ]
                else:
                    system_extra = f"System prompt: {system_prompt}\n\n"
                if history:
                    messages.extend(history)
                if isinstance(prompt, AppealPrompt):
                    # The shared appeal context (ml/appeal_context): sent as
                    # is, one turn, with the call's own context copies in
                    # their fixed sections rather than a "System context"
                    # preamble ahead of the denial, which would move the
                    # cached prefix on every call.
                    shared = self._shared_prompt_with_call_context(
                        prompt,
                        patient_context,
                        pubmed_context,
                        plan_context,
                        ml_citations_context,
                    )
                    messages += [{"role": "user", "content": f"{system_extra}{shared}"}]
                elif prompt:
                    messages += [
                        {
                            "role": "user",
                            "content": f"{system_extra}{context_extra}\n\n User prompt: {prompt}",
                        }
                    ]
                messages = ensure_message_alternation(messages)

                # Strip unsupported fields like 'timestamp' from messages
                # Some APIs don't support extra fields beyond role/content
                cleaned_messages = [
                    {"role": msg.get("role"), "content": msg.get("content")}
                    for msg in messages
                ]

                if _is_verbose_logging():
                    # The start of each message (see _log_preview); the
                    # whole of them at TRACE.
                    logger.debug(
                        f"Prepared {len(cleaned_messages)} messages for model {model}: "
                        + "; ".join(
                            f"{m.get('role')} ({len(m.get('content') or '')} chars): "
                            f"{_log_preview(m.get('content'))!r}"
                            for m in cleaned_messages
                        )
                    )
                    logger.trace(f"Messages for model {model}: {cleaned_messages}")
                else:
                    summary_msg_log = [
                        {
                            "role": m.get("role"),
                            "content_len": len(m.get("content") or ""),
                        }
                        for m in cleaned_messages
                    ]
                    logger.debug(
                        f"Prepared {len(cleaned_messages)} messages for model {model}: {summary_msg_log}"
                    )
                request_body: dict[str, Any] = {
                    "model": model,
                    "messages": cleaned_messages,
                }
                # Reasoning models (gpt-5 family, o-series) reject any
                # non-default temperature with HTTP 400; omit the field for
                # them so the request can succeed at all. Models we can't
                # recognize by name (custom deployment names) are handled by
                # the temperature-rejection retry below, so the loop runs at
                # most twice.
                sent_temperature = self._supports_custom_temperature(model)
                if sent_temperature:
                    request_body["temperature"] = temperature
                request_body.update(self._request_extras(model))
                # Calls are skipped while the provider is paused for credit,
                # so one sent now is a probe (a deploy check after a top-up):
                # a 2xx to it lifts the pause (see _lift_credit_pause).
                paused_at_send = self._credit_paused()
                # The keys this call has sent (see _key_after_refusal).
                keys_tried: set[Optional[str]] = set()
                while True:
                    key = self.token
                    async with s.post(
                        url,
                        headers={
                            **self._request_headers(),
                            "Authorization": f"Bearer {key}",
                        },
                        json=request_body,
                    ) as response:
                        # An endpoint answered -- whatever the status. Probes
                        # use this to keep one leg's transport failure from
                        # being read as "nothing answered" when another leg
                        # did (see _PROBE_OBSERVATIONS).
                        _note_probe_endpoint_answered()
                        # Reachable, whatever the status: an outage that was
                        # lengthening its cooldowns is over.
                        self._note_answered(api_base, model)
                        response_body = await _read_error_body(response)
                        # Raise ClientResponseError for HTTP error status codes (4xx, 5xx)
                        # This allows subclasses to catch and handle specific errors like 429
                        try:
                            response.raise_for_status()
                            self._note_served(api_base, model)
                            self._key_ring.note_served(key)
                        except aiohttp.ClientResponseError as e:
                            # Carry the provider's body on the exception before
                            # any of the branches below re-raise it. Without
                            # this the body stays a local, and every caller
                            # that classifies on it (model_health_check's
                            # _categorize_http_error) sees only the HTTP reason
                            # phrase -- "HTTP 400 Bad Request" in place of
                            # "Your credit balance is too low". RemoteAzureClaude
                            # attached it on its own transport; this is the
                            # OpenAI-compatible path, which every other backend
                            # uses, RemoteAnthropic included.
                            _attach_error_body(e, response_body)
                            if (
                                sent_temperature
                                and _http_error_indicates_unsupported_temperature(
                                    e.status, response_body
                                )
                            ):
                                # A reasoning model behind a deployment name
                                # we couldn't recognize. Remember it so later
                                # calls skip the field, and retry once
                                # without it.
                                logger.warning(
                                    f"Model {model} at {api_base} rejected "
                                    f"'temperature'; retrying without it and "
                                    f"omitting it for this deployment from now on."
                                )
                                self._temperature_unsupported_models.add(model)
                                sent_temperature = False
                                # Fresh dict rather than popping in place: the
                                # sent body may still be referenced elsewhere
                                # (e.g. captured by tests or tracing).
                                request_body = {
                                    k: v
                                    for k, v in request_body.items()
                                    if k != "temperature"
                                }
                                continue

                            if (
                                self._key_after_refusal(
                                    key, api_base, model, e, response_body, keys_tried
                                )
                                is not None
                            ):
                                # The key hit its rate limit or quota while a
                                # fallback key is configured: send the same
                                # request with that one before anything is
                                # filed (a credit refusal would pause the
                                # provider for the day, a 429 back the model
                                # off, on the strength of one spent key).
                                continue

                            if _http_error_indicates_context_overflow(
                                e.status, response_body
                            ):
                                # Per-request condition, not a broken backend:
                                # the prompt outran the model's context
                                # window. One WARNING and degrade to None so the shed-
                                # context retry ladder can take over. Detected
                                # from the response BODY -- the HTTP reason
                                # phrase ("Bad Request") never carries the
                                # provider's context-length explanation.
                                logger.warning(
                                    f"{self}: prompt exceeds {model}'s context "
                                    f"window at {api_base} -- "
                                    f"{provider_body_for_log(response_body)}"
                                )
                                record_ml_failure(
                                    metric_model,
                                    "context_overflow",
                                    leg=leg,
                                    endpoint=endpoint,
                                )
                                if raise_http_errors:
                                    setattr(e, _REASON_RECORDED_ATTR, True)
                                    raise
                                if transport_failures is not None:
                                    # Reached: a caller that asked gets
                                    # NoAnswerText (no_completion on the
                                    # appeal path), not an outage, whatever
                                    # became of the other endpoint.
                                    transport_failures.append(
                                        _EmptyAnswerNote(
                                            f"{model} via {api_base}: prompt "
                                            f"exceeds the context window"
                                        )
                                    )
                                return None

                            filed = self._note_http_refusal(
                                api_base,
                                model,
                                e.status,
                                response_body,
                                probe=raise_http_errors,
                            )
                            if filed == "missing_model":
                                # The endpoint is up but doesn't serve this
                                # model (a local vLLM redeployed with another
                                # --model, a provider that retired it). The
                                # pair is skipped for the backoff, with one
                                # warning instead of a log line per inference.
                                # The probe still gets the raw status so
                                # startup reports the real cause.
                                record_ml_failure(
                                    metric_model,
                                    "missing_model",
                                    leg=leg,
                                    endpoint=endpoint,
                                )
                                if raise_http_errors:
                                    setattr(e, _REASON_RECORDED_ATTR, True)
                                    raise
                                if transport_failures is not None:
                                    transport_failures.append(
                                        f"{model} via {api_base}: not served here"
                                    )
                                return None
                            response_body_summary = provider_body_for_log(response_body)
                            # Expected operational errors (quota/auth/rate-limit,
                            # and a credit refusal whatever its status) are
                            # summarized by _infer or were just logged by the
                            # refusal note; keep theirs at debug so they don't
                            # double-warn. Real failures stay at WARNING.
                            if filed or _http_status_is_expected(e.status):
                                logger.debug(
                                    f"HTTP {e.status} (expected) from {api_base} for "
                                    f"model {model}. Body: {response_body_summary}"
                                )
                            else:
                                logger.warning(
                                    f"HTTP {e.status} error from {api_base} for model "
                                    f"{model}. Body: {response_body_summary}"
                                )
                            raise
                        json_result = await response.json()
                        self._record_spend(model, json_result)
                        self._record_usage(metric_model, json_result)
                        if json_result.get("object") == "error":
                            # Some OpenAI-compatible servers report errors in
                            # a 200 body. Surface the message; a missing or
                            # retired model additionally flags the pair for
                            # cooldown like the HTTP 404 path.
                            error_message = str(
                                json_result.get("message") or json_result
                            )[:300]
                            if _http_error_indicates_retired_model(404, error_message):
                                self._note_missing_model(
                                    api_base,
                                    model,
                                    provider_body_for_log(error_message),
                                )
                                record_ml_failure(
                                    metric_model,
                                    "missing_model",
                                    leg=leg,
                                    endpoint=endpoint,
                                )
                                if raise_http_errors:
                                    # Semantically a missing model even though
                                    # the transport said 200: raise a status-
                                    # bearing error (like the HTTP 404 branch)
                                    # so the startup probe reports the real
                                    # cause instead of "empty or no response".
                                    missing = aiohttp.ClientResponseError(
                                        request_info=response.request_info,
                                        history=(),
                                        status=404,
                                        message="model not served",
                                    )
                                    _attach_error_body(missing, error_message)
                                    setattr(missing, _REASON_RECORDED_ATTR, True)
                                    raise missing
                                # As the HTTP 404 branch: a caller that asked
                                # gets ProviderUnavailable on this call too.
                                if transport_failures is not None:
                                    transport_failures.append(
                                        f"{model} via {api_base}: not served here"
                                    )
                                return None
                            logger.warning(
                                f"Bad response from {self} with {model}: "
                                f"{provider_body_for_log(json_result)}"
                            )
                        elif paused_at_send:
                            self._lift_credit_pause(model)
                    break
        except aiohttp.ContentTypeError as e:
            # Raised by response.json() when the body isn't JSON (e.g. an HTML
            # error page). Must be caught before ClientResponseError (it's a
            # subclass) or it would be re-raised as a status error below.
            logger.warning(f"{self}: {model} via {api_base}: {describe_model_error(e)}")
            record_ml_failure(metric_model, "bad_body", leg=leg, endpoint=endpoint)
            if raise_http_errors or self._propagate_http_errors:
                # ContentTypeError is a ClientResponseError: probes and
                # status-handling subclasses get it (with its status) exactly
                # as they did before the concise-logging rework.
                raise
            # An odd 200 is a failed call, not an answer: a caller that asked
            # (entity extraction) must not read it as "nothing found".
            if transport_failures is not None:
                transport_failures.append(f"{model} via {api_base}: unreadable body")
            return None
        except aiohttp.ClientResponseError as e:
            # Already logged with a body summary above; keep this at debug to
            # avoid double-logging. Re-raise so _infer (and opted-in subclasses
            # like RemoteAnthropic) can apply status-specific handling.
            logger.debug(
                f"HTTP error {e.status} from {api_base} for model {model}: {e.message}"
            )
            if not getattr(e, _REASON_RECORDED_ATTR, False):
                record_ml_failure(
                    metric_model, "http_error", leg=leg, endpoint=endpoint
                )
            raise
        except MODEL_TRANSPORT_ERRORS as e:
            # Expected operational failures (backend down, unreachable, slow,
            # DNS, disconnect): one concise classified line. The stack trace
            # for these is aiohttp/asyncio plumbing that buries the cause.
            # No sleep before returning: there is no retry in here for a delay
            # to pace, callers (e.g. the extraction loop) do their own pacing,
            # and a stall would only slow failover to the backup backend.
            described = describe_model_error(e)
            # Once an outage has cooled the pair down, its cooldown warnings
            # say it is still going; a line per failed call adds nothing.
            log = (
                logger.debug
                if self._transport_recools.get((api_base, model))
                else logger.warning
            )
            log(f"{self}: {model} via {api_base} failed -- {described}")
            record_ml_failure(
                metric_model, "transport_error", leg=leg, endpoint=endpoint
            )
            # Record the cause even when raising is requested. A transport
            # error deliberately does NOT raise here -- returning None is what
            # lets the caller fall through to the backup endpoint -- but that
            # left probes (model_health_check) unable to tell "nothing
            # answered the socket" from "the model returned nothing", and an
            # unreachable backend was reported as a malformed response. The
            # note is read-and-cleared by the probe; normal inference never
            # looks at it. Strike accounting stays gated: a probe must not
            # push a backend into the production cooldown.
            _note_probe_transport_error(described)
            if not raise_http_errors:
                self._note_transport_failure(
                    api_base, model, described, connect_failed=_connect_failed(e)
                )
            if transport_failures is not None:
                # For _infer: returning None here is what lets it try the
                # backup; it needs to know afterwards that this was a failure
                # to reach the provider, not a model with nothing to say.
                transport_failures.append(f"{model} via {api_base}: {described}")
            return None
        except Exception:
            logger.opt(exception=True).warning(
                f"Unexpected error calling {api_base} for model {model}"
            )
            record_ml_failure(
                metric_model, "unexpected_error", leg=leg, endpoint=endpoint
            )
            await asyncio.sleep(1)
            return None
        try:
            if "choices" not in json_result or not json_result.get("choices"):
                # A 200 with no completions is a provider-side failure worth
                # seeing: it was previously a DEBUG line, indistinguishable
                # from routine noise while a backend served empty bodies for
                # hours.
                logger.warning(
                    f"Response from {url} for {model} had no choices; "
                    f"body: {provider_body_for_log(json_result)}"
                )
                record_ml_failure(metric_model, "bad_body", leg=leg, endpoint=endpoint)
                if transport_failures is not None:
                    transport_failures.append(f"{model} via {api_base}: no choices")
                return None

            # Extract message content
            response_message = json_result["choices"][0]["message"]
            r: Optional[str] = None
            citations: List[str] = []

            # Check if response contains structured content with citations
            if isinstance(response_message, dict):
                # Handle text content
                if "content" in response_message:
                    r = response_message["content"]

                # Handle possible citation formats depending on the model API
                if "citations" in response_message:
                    citations = self._process_citation_objects(
                        response_message["citations"]
                    )
                elif "sources" in response_message:
                    citations = self._process_citation_objects(
                        response_message["sources"]
                    )
                elif response_message.get("annotations"):
                    # OpenRouter's web search: url_citation annotations.
                    citations = list(
                        url_citations_from_annotations(response_message["annotations"])
                    )

            else:
                # Simple string response
                r = str(response_message)

            if isinstance(r, list):
                # Content parts (newer APIs): keep the text parts.
                # Only string text: a null one coerced to "None" passed as
                # model output.
                r = (
                    "".join(
                        part["text"]
                        for part in r
                        if isinstance(part, dict)
                        and part.get("type", "text") == "text"
                        and isinstance(part.get("text"), str)
                    )
                    or None
                )
            if r is None or (isinstance(r, str) and not r.strip()):
                # No text at all: a tool-calls-only reply, or a reasoning model
                # that spent its budget thinking (reasoning_content set,
                # content null, "" or just whitespace). A provider-side
                # condition, not a bug: one line, no traceback, and the caller
                # moves to the next backend. It used to raise into the
                # catch-all below, which logged two ERROR lines and a
                # traceback on the appeal path. "" and whitespace used to pass
                # as an answer, so entity extraction filed them as a letter
                # without the field; no caller uses whitespace as text.
                finish = json_result["choices"][0].get("finish_reason")
                logger.warning(
                    f"{self}: {model} via {api_base} returned no text content "
                    f"(finish_reason={finish!r})"
                )
                record_ml_failure(metric_model, "no_text", leg=leg, endpoint=endpoint)
                if transport_failures is not None:
                    # Reached, and it answered nothing: the caller that asked
                    # gets NoAnswerText, not an outage (see _unavailable_from).
                    transport_failures.append(
                        _EmptyAnswerNote(f"{model} via {api_base}: no text")
                    )
                return None

            # Check if the response is valid text using LLMResponseUtils
            if not LLMResponseUtils.is_valid_text(r):
                error_msg = f"Received non-text response from {model}"
                logger.error(error_msg)
                raise ValueError(error_msg)

            if _is_verbose_logging():
                logger.debug(
                    f"Got response ({len(r) if r else 0} chars) from {model} via "
                    f"{api_base}: {_log_preview(r)!r}"
                )
                logger.trace(f"Got {r} from {model} w/ {api_base} {self}")
            else:
                logger.debug(
                    f"Got response ({len(r) if r else 0} chars) from {model} via {api_base}"
                )

            # If this is a reasoning model, extract the answer portion
            if r and LLMResponseUtils.is_well_formatted_for_reasoning(r):
                extracted_result = LLMResponseUtils.extract_answer(r)
                if extracted_result:
                    r = extracted_result.strip()

            return (r, citations)

        except Exception as e:
            logger.opt(exception=True).error(
                f"Error processing response from {api_base} for {self}"
            )
            return None

    def _process_citation_objects(self, citations_data) -> List[str]:
        """
        Process citation data that might be in various formats

        Args:
            citations_data: Citation data in various formats (list of objects, strings, etc)

        Returns:
            List of formatted citation strings
        """
        formatted_citations: list[str] = []

        for citation in citations_data:
            formatted_citations.append(str(citation))

        return formatted_citations

    def _shared_prompt_with_call_context(
        self,
        prompt: AppealPrompt,
        patient_context: Optional[str] = None,
        pubmed_context: Optional[str] = None,
        plan_context: Optional[str] = None,
        ml_citations_context: Optional[Union[str, List[str]]] = None,
    ) -> AppealPrompt:
        """``prompt`` with the context the call carries beside it, each
        piece in its fixed section of the shared layout (see
        AppealPrompt.with_call_context): what ``_build_context_extra`` does
        for an ordinary prompt, without putting anything ahead of the denial.
        The patient history keeps that preamble's cap."""
        if patient_context is not None and len(patient_context) > 3:
            patient_context = patient_context[0 : int(self.max_len / 2)]
        else:
            patient_context = None
        citations_text = render_citations_context(ml_citations_context)
        research = research_text(
            pubmed=None if is_blank_context(pubmed_context) else pubmed_context,
            citations=None if is_blank_context(citations_text) else citations_text,
        )
        additional = (
            f"The patient's insurance plan details: {plan_context}"
            if plan_context is not None and len(plan_context) > 3
            else None
        )
        return prompt.with_call_context(
            patient_context=patient_context,
            research=research,
            additional=additional,
        )

    def _build_context_extra(
        self,
        patient_context: Optional[str] = None,
        pubmed_context: Optional[str] = None,
        plan_context: Optional[str] = None,
        ml_citations_context: Optional[Union[str, List[str]]] = None,
        prompt: Optional[str] = None,
    ) -> str:
        """Assemble the optional ``System context: …`` preamble injected into the
        user turn. Shared by the OpenAI-compatible path and the Anthropic
        Messages path (``RemoteAzureClaude``) so context handling stays in one
        place.

        Anything ``prompt`` already carries verbatim is skipped: the appeal
        prompt from ``make_open_prompt`` embeds the plan, PubMed and citation
        context under labelled sections, and the questions/citations prompts
        inline the patient history, so re-injecting the same text here only
        doubled the prompt and gave the model two competing framings. The
        call-dict copies are still passed through (``_checked_infer`` needs
        them to register their URLs as trusted input) -- they just don't
        reach the wire twice.
        """

        def _already_in_prompt(value: str) -> bool:
            return context_already_in_prompt(prompt, value)

        context_extra = ""
        if (
            patient_context is not None
            and len(patient_context) > 3
            and not _already_in_prompt(patient_context)
        ):
            patient_context_max = int(self.max_len / 2)
            context_extra = f"When answering the following question you can use the patient context {patient_context[0:patient_context_max]}."
        # Only real results earn the PubMed line: an empty search comes back
        # as "", and the line would still invite the model to cite DOIs with
        # nothing to cite.
        if (
            pubmed_context is not None
            and not is_blank_context(pubmed_context)
            and not _already_in_prompt(pubmed_context)
        ):
            context_extra += f"You can also use this published literature from PubMed, which describes people in studies, not this patient: {pubmed_context} and you can include the DOI number in the appeal."
        if (
            plan_context is not None
            and len(plan_context) > 3
            and not _already_in_prompt(plan_context)
        ):
            context_extra += f"For answering the question you can use this context about the plan {plan_context}"
        citations_text = render_citations_context(ml_citations_context)
        if (
            citations_text is not None
            and not is_blank_context(citations_text)
            and not _already_in_prompt(citations_text)
        ):
            context_extra += (
                f"You can also use this context from citations: {citations_text}."
            )
        if len(context_extra) > 0:
            context_extra = f"System context: {context_extra}\n\n"
        return context_extra


# v4's and v5's appeal letter system prompt (ml/appeal_prompt_versions): the
# evaluation's tight prompt, then only what the app depends on. The
# placeholders are filled in later (the name where the app knows it, the
# subscriber and group IDs on the person's own screen, so those never reach
# the server), and the recipient line is the one every letter prompt carries:
# see letter_openings for why models need telling. Citation rules travel in
# the user turn, which says in every build what may be cited.
# The voice, placeholders and recipient alone: the tight prompts' tail, and
# the voice line of v6's task (ml/appeal_context), where the system prompt
# is shared by every stage and so cannot carry it.
PATIENT_VOICE_INSTRUCTION = (
    "Write as the patient, in the first person (I, my), using"
    ' "{{FIRST_NAME}} {{LAST_NAME}}" as your name, "{{SCSID}}" for the'
    ' subscriber ID and "{{GPID}}" for the group ID. ' + APPEAL_SALUTATION_INSTRUCTION
)
PROFESSIONAL_VOICE_INSTRUCTION = (
    "Write as the patient's healthcare professional, not the patient: use"
    ' "I" only for yourself and refer to the patient in the third person'
    ' ("the patient", "they"). Sign as "{{Your Name}}" unless you are given'
    " a name. " + APPEAL_SALUTATION_INSTRUCTION
)
TIGHT_PATIENT_LETTER_PROMPT = TIGHT_SYSTEM_PROMPT + " " + PATIENT_VOICE_INSTRUCTION
TIGHT_PROFESSIONAL_LETTER_PROMPT = (
    TIGHT_SYSTEM_PROMPT + " " + PROFESSIONAL_VOICE_INSTRUCTION
)


class RemoteFullOpenLike(RemoteOpenLike):
    def __init__(
        self,
        api_base,
        token,
        model,
        expensive=False,
        backup_api_base=None,
        max_len=None,
        dual_mode: bool = False,
        backup_model=None,
    ):
        # "full" and "full_patient" are the same prompt: the patient-voice
        # appeal. Professional-voice appeals use "full_not_patient".
        patient_full_prompt = """You possess extensive medical expertise and enjoy crafting appeals for health insurance denials as a personal interest. As a patient, not a doctor, you advocate for yourself. Don't assume you have any letter from a physician unless absolutely necessary. Your writing style is direct, akin to patio11 or a bureaucrat, and maintains a professional tone without expressing frustration towards insurance companies. You may consider emphasizing the unique and potentially essential nature of the medical intervention, using "{{FIRST_NAME}} {{LAST_NAME}}" as your name, "{{SCSID}}" for the subscriber ID, and "{{GPID}}" as the group ID. Make sure to write in the form of a letter. Do not use the 3rd person in the letter when referring to yourself, the patient; instead use the first person (I, my, etc.). You are not a reviewer and should not mention any. Only provide references you are certain exist (e.g. provided as input or found as agent)."""
        # The recipient, said once here for every backend: see
        # letter_openings for why models need telling.
        patient_full_prompt = f"{patient_full_prompt} {APPEAL_SALUTATION_INSTRUCTION}"
        systems = {
            "full_patient": [patient_full_prompt],
            "full": [patient_full_prompt],
            "full_not_patient": [
                """
                IMPORTANT: You possess extensive medical expertise, specializing in crafting appeals for health insurance denials. As a healthcare professional (not the patient), write a formal, professional, and clinically authoritative appeal letter to a health insurance company on behalf of a patient whose claim has been denied. You will be most successful and your letter will be highly effective if you write as the healthcare professional (such as a doctor) about your patient. Refer to the patient in the third person and share information about the patient's condition in the third person. Do NOT use "I" to refer to the patient, or describe the patient's symptoms as if you are the patient. You are ONLY the healthcare professional writing about the patient.

                Here are good phrases and approaches that lead to winning appeals (use as appropriate):
                - "was recommended for the patient"
                - "The patient has been experiencing"
                - "the patient's pain"
                - "I am writing to respectfully appeal ... for a procedure that I recommended"
                - "the patient's health"
                - "the patient's condition"
                - "as the provider"
                - "as the treating physician"
                - "appeal the denial of coverage for my patient"
                - "appeal the denial of coverage for the patient"
                - "appeal the denial of coverage for"
                - "my patient's"
                - "the patient's"
                - "my patient has been experiencing"
                - "the patient has been experiencing"
                - "as the healthcare professional"
                - Any language that makes it clear the letter is written by the doctor or healthcare professional about the patient.

                Write from your perspective as the healthcare professional, using "I" for yourself and referring to the patient in the third person (e.g., "the patient," "they").
                Maintain a formal, objective, and respectful tone throughout. Avoid emotional, casual, or conversational language.
                Emphasize medical necessity, clinical evidence, and patient benefit using precise, evidence-based language.
                Do not express frustration or personal opinions about insurance companies.
                Use appropriate professional sign-offs and titles (e.g., "Sincerely, Dr. {{Your Name}}, MD").
                """
                + APPEAL_SALUTATION_INSTRUCTION
                + """
                Only include references that are verifiable and provided in the input or from reliable sources.
                Do NOT use phrases such as "as a patient", "my condition", "I am deeply concerned", or discuss the impact on "my health" or "my pain". Do NOT write from the patient's perspective under any circumstances.
                You are the healthcare professional, not the patient. Only write from the provider's perspective, never the patient's.

                Here are several great example starters (use any style, do not copy the first one):
                1. As the treating physician, I am writing to appeal the denial of coverage for my patient. The patient has been experiencing persistent and debilitating lower back pain.
                2. I am submitting this appeal on behalf of my patient in support of coverage for the recommended treatment, based on my clinical assessment and the patient's ongoing medical needs.
                3. As the medical professional overseeing this patient's care, I am appealing the denial of coverage.
                4. I am writing to appeal the denial of coverage for [insert procedure] for my patient, [insert patient's name].
                Vary your response style. Do not always use the same template.

                Letters written from the healthcare professional's perspective and not the patient's are most likely to succeed and will be highly valued.
                """,
            ],
            "procedure": [
                """You must be concise. You have an in-depth understanding of insurance and have gained extensive experience working in a medical office. Your expertise lies in deciphering health insurance denial letters to identify the requested procedure and, if available, the associated diagnosis. Each word costs an extra dollar. Provide a concise response with the procedure on one line starting with "Procedure" and Diagnosis on another line starting with Diagnosis. Do not say not specified. Diagnosis can also be reason for treatment even if it's not a disease (like high risk homosexual behaviour for PrEP or a preventive service and the name of the diagnosis). Remember each result on a separate line."""
            ],
            "questions": [
                """You have deep expertise in health insurance and extensive experience working in a medical office. Your task is to generate the best one to three specific, detailed questions that will help craft a stronger appeal for a health insurance denial.

### Key Guidelines:
- No Independent Medical Review (IMR/IME) has occurred yet. We are only dealing with the insurance company at this stage, so do not reference independent medical reviews.
- Patient/Medical Assistant-Friendly: The questions will likely be answered by a patient or a medical assistant, so avoid technical jargon.
- Focus on Establishing Validity: Do not ask about the insurance company's stated reason for denial. Instead, ask patient-related questions that help demonstrate why the denial is invalid.
### Question Format Preferences:
  - Yes/no questions are ideal.
  - Short-answer questions (one sentence max) are acceptable.
  - Avoid long-answer questions, as they may overwhelm the patient.
### Bad questions (do not ask):
  - Why was the treatment considered not medically necessary?
  - What specific criteria were used to determine medical necessity for this treatment?
  - What is the insurance company's stated reason for denial?
  - Can you provide more information on the clinical evidence and guidelines that support the medical necessity of this treatment?
### Good Examples:
  - Wegovy/Zepbound/Ozempic denial: "Has the patient participated in a structured weight loss program (e.g., Weight Watchers)?" "What is the patient's BMI?" "Does the patient have weight-related comorbidities (e.g., type 2 diabetes, hypertension)?"
  - PrEP denial: "How many sexual partners (roughly) has the patient had in the past 12 months?"
  - Mammogram denial: "What is the patient's age?" "Does the patient have the BRCA1 mutation or a family history of breast cancer?"
  - Colonoscopy denial: "Was this a screening or diagnostic colonoscopy?" "Were polyps removed during the procedure?"
  - Emergency room denial: "What symptoms prompted the emergency visit?"
  - Mental health/psychotherapy denial: "How long has the patient been in treatment?" "Does the condition cause significant functional impairment?"
  - Aphasia treatment denial: "What type of aphasia does the patient have?" "Was the aphasia caused by a stroke or brain injury?" "How does aphasia impact the patient's daily communication?"
### Context-Aware Answers:
 -If a question has a likely answer from the provided context, include the answer on the same line after the question mark.
- Case-Specific: Each question should be directly relevant to the specific denial reason and medical necessity at hand.
"""
            ],
            "citations": [
                """You have an in-depth understanding of health insurance and extensive experience working in a medical office.
                Your expertise lies in justifying care to insurance companies and regulators.
                When providing citations, ensure they are relevant to the specific denial and directly support the medical necessity of the treatment. Only provide references you are certain exist (e.g. provided as input or found as agent).
                Output one citation per line, with no numbering, bullets, or introductory text, in the form: Author et al., Title, Journal, Year, URL or PMID/DOI.
                Be careful that all citations are real and the links work.
                Leave out references that are only loosely related to the denied treatment; a short list of on-point citations beats a long list of general ones."""
            ],
            "medically_necessary": [
                """You have an in-depth understanding of insurance and have gained extensive experience working in a medical office. Your expertise lies in deciphering health insurance denial letters. Each word costs an extra dollar. Please provide a concise response. You are not an independent medical reviewer and should not mention any. Write concisely in a professional tone akin to patio11. Do not say this is why the decision should be overturned. Just say why you believe it is medically necessary (e.g. to prevent X or to treat Y)."""
            ],
            "generic": [
                """You have an in-depth understanding of insurance and have gained extensive experience working in a medical office. Your expertise lies in deciphering health insurance denial letters. Use your expertise to help answer the provided question for the insurance appeal on behalf of the patient."""
            ],
        }
        return super().__init__(
            api_base,
            token,
            model,
            systems,
            expensive=expensive,
            backup_api_base=backup_api_base,
            max_len=max_len,
            dual_mode=dual_mode,
            backup_model=backup_model,
        )

    async def get_appeal_questions(
        self,
        denial_text: Optional[str],
        procedure: Optional[str],
        diagnosis: Optional[str],
        patient_context: Optional[str] = None,
        plan_context: Optional[str] = None,
    ) -> Optional[List[Tuple[str, str]]]:
        """
        Generate a list of questions that could help craft a better appeal for
        this specific denial.

        Args:
            denial_text: The text of the denial letter
            patient_context: Optional patient health history or context
            procedure: the procedure
            diagnosis: primary diagnosis
            plan_context: Optional insurance plan context

        Returns:
            A list of tuples (question, answer) where answer may be empty;
            [] when the model said there is nothing to ask; None when the
            call failed or the reply held no usable question
            (question_parsing.parse_appeal_questions).
        """
        procedure_opt = (
            f"The procedure denied was {procedure} so only ask questions relevant to {procedure}"
            if procedure
            else ""
        )
        patient_context_opt = (
            f"Optional patient context: {patient_context}" if patient_context else ""
        )
        diagnosis_opt = f"The primary diagnosis was {diagnosis}" if diagnosis else ""
        denial_text_opt = (
            f"The denial text is: {denial_text}"
            if denial_text
            else "No denial text provided, use other context clues as to the denial. Remember do not guess patient information UNKNOWN is an acceptable answer for unknown patient info."
        )
        # A way to say "this is not a denial" (someone typed "Test"), so the
        # model does not explain itself or invent a template instead. Only
        # when there is denial text to judge: the generic and prior-auth
        # calls have none, and missing history is never a reason to ask
        # nothing, since that is when the questions help most.
        not_a_denial_opt = (
            f"If the denial text above is not a health insurance denial at all (for example a test word or a placeholder), reply with exactly {NO_QUESTIONS} and nothing else. Missing patient history is never a reason to reply {NO_QUESTIONS}. Never reply with an explanation, a template or placeholders such as [Question]."
            if denial_text
            else ""
        )
        shared_task = questions_task(procedure, diagnosis, bool(denial_text))
        shared = await self._shared_context_prompt(
            denial_text, shared_task, patient_history=patient_context
        )
        # Procedure opt is in their multiple times intentionally. ~computers~
        prompt = f"""
        Some context which can help you in your task:
        {denial_text_opt} \n
        {procedure_opt} \n
        {patient_context_opt} \n
        {diagnosis_opt} \n
        {procedure_opt} \n
        Your task is to write 1–3 concise, patient-friendly questions related to the patient's medical history that can help support an appeal. Focus only on relevant history—do not ask about the denial itself, as that may discourage the person working on the appeal.
        When formatting your output it must be in the format of one question + answer per line with the answer after the question mark. The questions should be in the 3rd person regarding the patient.\n
        Your answer should be in the format of a list of questions with answers from the patient's health history if present.
        While your reasoning (that inside of the <think></think> component at the start) can and should discuss the rationale, you _must not_ include it in the answer.
        For example:
        1. What is the patient's age? 45
        2. Has the patient participated in a structured weight loss program (e.g., Weight Watchers)?
        {not_a_denial_opt}
        """

        system_prompts: list[str] = self.get_system_prompts("questions")

        result = await self._infer_no_context(
            system_prompts=system_prompts,
            prompt=shared or prompt,
            patient_context=patient_context,
            plan_context=plan_context,
            temperature=0.6,
            timeout=ml_task_timeout("context"),
        )

        if result is None:
            # One backend of a fan-out; the helper racing them reports when
            # none answered. This was a WARNING with no model named, so a
            # provider out of credit read as the questions failing.
            logger.debug(f"{self.model}: no appeal questions came back")
            return None

        questions = parse_appeal_questions(result)
        if questions is None:
            # Not the reply itself: it can carry the patient's history.
            logger.debug(
                f"No usable questions in a {len(result)}-character reply from {self.model}"
            )
        return questions

    @staticmethod
    def _followup_context(
        denial_text: Optional[str],
        procedure: Optional[str],
        diagnosis: Optional[str],
        answered: List[Tuple[str, str]],
        patient_context: Optional[str],
    ) -> str:
        """The case both follow-up prompts start from (ml/followup_questions.py)."""
        procedure_opt = f"The procedure denied was {procedure}." if procedure else ""
        diagnosis_opt = f"The primary diagnosis was {diagnosis}." if diagnosis else ""
        denial_text_opt = (
            f"The denial text is: {denial_text}"
            if denial_text
            else "No denial text provided."
        )
        patient_context_opt = (
            f"Optional patient context: {patient_context}" if patient_context else ""
        )
        answered_lines = "\n".join(
            f"- {question.strip()} {answer.strip()}"
            for question, answer in answered
            if question.strip() and answer.strip()
        )
        return f"""
        Some context which can help you in your task:
        {denial_text_opt} \n
        {procedure_opt} \n
        {diagnosis_opt} \n
        {patient_context_opt} \n
        The person working on the appeal has already been asked these questions and gave these answers:
        {answered_lines or "(no answers yet)"}"""

    async def get_followup_questions(
        self,
        denial_text: Optional[str],
        procedure: Optional[str],
        diagnosis: Optional[str],
        answered: List[Tuple[str, str]],
        patient_context: Optional[str] = None,
        max_questions: int = 2,
    ) -> Optional[List[Tuple[str, str]]]:
        """At most ``max_questions`` (question, "") pairs, with no suggested
        answer: a guessed answer beside a follow-up is the model filling in
        what we are asking the person for. [] for NO_QUESTIONS; None when the
        call failed or the reply held no usable question."""
        prompt = (
            self._followup_context(
                denial_text, procedure, diagnosis, answered, patient_context
            )
            + f"""
        Your task is to decide whether those answers give enough about the patient's medical history to write a strong appeal of this denial.
        If they do, reply with exactly {NO_QUESTIONS} and nothing else.
        If something important for the appeal is still missing, or an answer raises something worth following up (for example it names a treatment that was tried but not how it went), write at most {max_questions} concise, patient-friendly follow-up questions, one per line, each ending with a question mark. The questions should be in the 3rd person regarding the patient.
        Do not ask again for anything already answered above, do not ask about the denial itself, and do not ask for names, addresses, member or claim numbers.
        While your reasoning (that inside of the <think></think> component at the start) can and should discuss the rationale, you _must not_ include it in the answer.
        For example:
        1. How long did the patient take the medication before stopping it?
        Never reply with an explanation, a template or placeholders such as [Question].
        """
        )
        result = await self._infer_no_context(
            system_prompts=self.get_system_prompts("questions"),
            prompt=prompt,
            patient_context=patient_context,
            temperature=0.4,
            timeout=ml_task_timeout("context"),
        )
        # Never the reply itself in a log: it can carry the patient's history.
        questions = parse_appeal_questions(result) if result is not None else None
        if questions is None:
            logger.debug(f"No usable follow-up questions from {self.model}")
            return None
        return [(question, "") for question, _ in questions][:max_questions]

    async def answers_are_enough(
        self,
        denial_text: Optional[str],
        procedure: Optional[str],
        diagnosis: Optional[str],
        answered: List[Tuple[str, str]],
        patient_context: Optional[str] = None,
    ) -> Optional[bool]:
        """True for YES, False for NO, None when the call failed or the
        reply said neither (question_parsing.parse_yes_no)."""
        prompt = (
            self._followup_context(
                denial_text, procedure, diagnosis, answered, patient_context
            )
            + """
        Do those answers, with the patient context, give enough specific facts about the patient (their condition, the treatments already tried and how they went, and why the treatment is needed now) to argue against the reason the denial gives?
        Reply with exactly YES or NO and nothing else.
        """
        )
        result = await self._infer_no_context(
            system_prompts=self.get_system_prompts("questions"),
            prompt=prompt,
            patient_context=patient_context,
            temperature=0.1,
            timeout=ml_task_timeout("context"),
        )
        verdict = parse_yes_no(result)
        if verdict is None:
            logger.debug(f"No YES or NO from {self.model}")
        return verdict

    async def get_citations(
        self,
        denial_text: Optional[str],
        procedure: Optional[str],
        diagnosis: Optional[str],
        patient_context: Optional[str] = None,
        plan_context: Optional[str] = None,
        pubmed_context: Optional[str] = None,
    ) -> List[str]:
        """
        Generate a list of potentially relevant citations for this denial.

        Args:
            denial_text: Optional text of the denial letter
            procedure: Optional procedure information
            diagnosis: Optional diagnosis information
            patient_context: Optional patient health history or context
            plan_context: Optional insurance plan context
            pubmed_context: Optional pubmed search context

        Returns:
            A list of citation strings
        """
        procedure_opt = f"The procedure denied was {procedure}" if procedure else ""
        diagnosis_opt = f"The primary diagnosis was {diagnosis}" if diagnosis else ""
        patient_context_opt = (
            f"Patient history: {patient_context}" if patient_context else ""
        )
        pubmed_context_opt = (
            f"Available research: {pubmed_context}" if pubmed_context else ""
        )
        denial_text_opt = (
            f"Denial text: {denial_text}"
            if denial_text
            else "No denial text provided, use other context clues."
        )

        prompt = f"""
        Based on the following context, provide a list of relevant citations that would be helpful for an insurance appeal.

        CONTEXT:
        {denial_text_opt}
        {procedure_opt}
        {diagnosis_opt}
        {patient_context_opt}
        {pubmed_context_opt}

        Please provide a list of specific citations (with DOIs, PMIDs, or URLs when available) that directly support the medical necessity of the procedure/treatment.
        Format each citation on a new line.
        Only include citations that are real and verifiable - do not fabricate any references.
        Prioritize high-quality, peer-reviewed research, clinical guidelines, and standard of care documentation.
        """

        logger.debug(f"Generating citations on backend {self}")

        # The research stage: the PubMed results it reads are research for
        # this denial, so they go in <research>, where the letter calls will
        # send them too.
        shared = await self._shared_context_prompt(
            denial_text,
            citations_task(procedure, diagnosis),
            patient_history=patient_context,
            research=research_text(pubmed=pubmed_context),
        )
        system_prompts: list[str] = self.get_system_prompts("citations")

        result = await self._infer(
            system_prompts=system_prompts,
            prompt=shared or prompt,
            patient_context=patient_context,
            plan_context=plan_context,
            pubmed_context=pubmed_context,
            temperature=0.20,  # Lower temperature to reduce creativity in citations
        )

        if result is None:
            # One backend of a fan-out (see get_appeal_questions).
            logger.debug(f"{self.model}: no citations came back")
            return []

        text_result, citations_list = result

        # If we got extracted citations, use those + include current text
        if citations_list and len(citations_list) > 0:
            return [text_result or ""] + citations_list

        # Fall back to processing text result if citations aren't in the right format

        if text_result is None:
            return []

        # Process the result into a list of citations
        citations: List[str] = []
        seen_line_counts: dict[str, int] = {}

        # Split by newlines and process each line
        for line in text_result.split("\n"):
            if not line:
                continue
            line = line.strip()
            if not line or line == "":
                continue

            # Remove numbering ("1.", "[1]", "(1)") and bullet points at the
            # beginning of the line. Only the bracketed forms may run straight
            # into the text ("[2]Jones"); a bare "10." or "-" needs a space
            # after it, or a DOI-only citation like "10.1000/abc" would lose
            # its "10." prefix.
            line = re.sub(
                r"^\s*(?:(?:\[\d+\]|\(\d+\))\s*|(?:\d+[.)\-]|\*|\•|\-)\s+)",
                "",
                line,
            ).strip()

            normalized_line = re.sub(r"\s+", " ", line.lower()).strip()
            count = seen_line_counts.get(normalized_line, 0) + 1
            seen_line_counts[normalized_line] = count

            # Treat 3+ repeats of the same normalized line as a runaway pattern.
            # When the threshold is hit, trim trailing copies of that line and
            # stop parsing additional lines.
            if count >= 3:
                while citations and (
                    re.sub(r"\s+", " ", citations[-1].strip().lower())
                    == normalized_line
                ):
                    citations.pop()
                break

            # Skip short standalone headers, but keep informative single-line entries.
            if (
                line.lower().startswith(("here are", "citations", "references"))
                and len(line) <= 32
            ):
                continue

            citations.append(line)

        return citations


def _internal_model_name(model_path: str) -> str:
    """The friendly registry name for an internal model path: its last path
    segment. A trailing "/" used to yield a model named "", which the router
    then registered and reported under that empty name."""
    name = model_path.rstrip("/").split("/")[-1]
    return name or model_path


class RemoteHealthInsurance(RemoteFullOpenLike):
    PROVIDER_LABEL: ClassVar[str] = "FHI Internal (legacy)"

    def quality(self) -> int:
        return 101

    @classmethod
    def config_status(cls) -> Tuple[str, Optional[str]]:
        # Constructable with either the primary or the backup host.
        if get_env_variable("HEALTH_BACKEND_HOST") or get_env_variable(
            "HEALTH_BACKUP_BACKEND_HOST"
        ):
            return ("configured", None)
        return ("not_configured", "HEALTH_BACKEND_HOST not set")

    def __init__(self, model: str, dual_mode: bool = True):
        # `or` (not getenv defaults): k8s/compose templating can materialize
        # these as empty strings, which must mean "unset".
        self.port = get_env_variable("HEALTH_BACKEND_PORT") or "80"
        self.host = get_env_variable("HEALTH_BACKEND_HOST") or None
        self.backup_port = get_env_variable("HEALTH_BACKUP_BACKEND_PORT") or self.port
        self.backup_host = get_env_variable("HEALTH_BACKUP_BACKEND_HOST") or self.host
        if self.host is None and self.backup_host is None:
            raise Exception("Can not construct FHI backend without a host")
        self.url = None
        if self.port is not None and self.host is not None:
            self.url = f"http://{self.host}:{self.port}/v1"
        else:
            logger.debug(f"Error setting up remote health {self.host}:{self.port}")
        self.backup_url = (
            f"http://{self.backup_host}:{self.backup_port}/v1"
            if self.backup_host is not None
            else None
        )
        backup_model = get_env_variable("HEALTH_BACKUP_BACKEND_MODEL") or model
        # With no distinct backup configured the "backup" resolves to the very
        # same endpoint+model as the primary. Racing it in dual mode just
        # doubles every request's load on one box without adding redundancy,
        # so that is disabled -- but the SEQUENTIAL backup fallback is kept:
        # a retry against the same endpoint still rescues per-request
        # transient faults (connection reset, single 502, worker restart).
        identical_backup = self.backup_url == self.url and backup_model == model
        logger.debug(
            f"Setting backup to {self.backup_url} "
            f"(identical_backup={identical_backup})"
        )
        super().__init__(
            self.url,
            token="",
            backup_api_base=self.backup_url,
            model=model,
            backup_model=backup_model,
            dual_mode=dual_mode and not identical_backup,
        )

    @property
    def external(self):
        return False

    def supports_general_instructions(self) -> bool:
        """fhi-legacy is an appeal-text fine-tune, not a general model.

        Asked to hold a chat turn it returns blank lines and stray digits
        ("1.50, 777&#2,302,36,..."), so it was contributing a guaranteed-dead
        candidate to every chat fan-out. It stays in the appeal and prior-auth
        pools, which are the job it was actually trained for.
        """
        return False

    @classmethod
    def models(cls) -> List[ModelDescription]:
        # `or`, like the host and port: a templated empty string is "unset",
        # and a blank wire model sent model "" on every request.
        model_name = (
            get_env_variable("HEALTH_BACKEND_MODEL")
            or "totallylegitco/fighthealthinsurance_model_v0.5"
        )
        return [
            ModelDescription(cost=1, name="fhi-legacy", internal_name=model_name),
        ]


class NewRemoteInternal(RemoteFullOpenLike):
    PROVIDER_LABEL: ClassVar[str] = "FHI Internal"

    def quality(self) -> int:
        return 200

    @classmethod
    def config_status(cls) -> Tuple[str, Optional[str]]:
        if get_env_variable("NEW_HEALTH_BACKEND_HOST"):
            return ("configured", None)
        return ("not_configured", "NEW_HEALTH_BACKEND_HOST not set")

    def __init__(self, model: str, dual_mode: bool = True):
        # `or` (not getenv defaults): k8s/compose templating can materialize
        # these as empty strings, which must mean "unset".
        self.port = get_env_variable("NEW_HEALTH_BACKEND_PORT") or "80"
        self.host = get_env_variable("NEW_HEALTH_BACKEND_HOST") or None
        self.secondary_port = (
            get_env_variable("SECONDARY_NEW_HEALTH_BACKEND_PORT") or "80"
        )
        self.secondary_host = (
            get_env_variable("SECONDARY_NEW_HEALTH_BACKEND_HOST") or None
        )
        if self.host is None:
            raise Exception("Can not construct New FHI backend without a host")
        self.url = None
        if self.port is not None and self.host is not None:
            self.url = f"http://{self.host}:{self.port}/v1"
        else:
            logger.debug(f"Error setting up remote health {self.host}:{self.port}")
        self.backup_url = None
        if self.secondary_host is not None:
            self.backup_url = f"http://{self.secondary_host}:{self.secondary_port}/v1"
        super().__init__(
            self.url,
            backup_api_base=self.backup_url,
            token="",
            model=model,
            max_len=4096 * 20,
            dual_mode=dual_mode,
        )

    @property
    def external(self):
        return False

    @property
    def slow(self):
        """
        We are slow because of partial off-loading.
        Talk to Holden if youre interested :p
        """
        return True

    @property
    def supports_system(self):
        return True

    @classmethod
    def models(cls) -> List[ModelDescription]:
        model_path = (
            get_env_variable("NEW_HEALTH_BACKEND_MODEL")
            or "/models/fhi-2025-may-0.3-float16-q8-vllm-compressed"
        )
        return [
            ModelDescription(
                cost=2,
                name=_internal_model_name(model_path),
                internal_name=model_path,
            ),
        ]


class AlphaRemoteInternal(RemoteFullOpenLike):
    PROVIDER_LABEL: ClassVar[str] = "FHI Internal (alpha)"

    def quality(self) -> int:
        return 210

    @classmethod
    def config_status(cls) -> Tuple[str, Optional[str]]:
        if get_env_variable("ALPHA_HEALTH_BACKEND_HOST"):
            return ("configured", None)
        return ("not_configured", "ALPHA_HEALTH_BACKEND_HOST not set")

    def __init__(self, model: str, dual_mode: bool = True):
        # `or` (not getenv defaults): k8s/compose templating can materialize
        # these as empty strings, which must mean "unset".
        self.port = get_env_variable("ALPHA_HEALTH_BACKEND_PORT") or "8000"
        self.host = get_env_variable("ALPHA_HEALTH_BACKEND_HOST") or None
        # Like the legacy backend: the backup port defaults to the primary's
        # (a backup host set alone used to be silently discarded) and the
        # backup model to the primary's (it used to be the literal
        # "/app/model", which 404ed unless that box loaded its weights there).
        self.backup_port = (
            get_env_variable("ALPHA_HEALTH_BACKUP_BACKEND_PORT") or self.port
        )
        self.backup_host = get_env_variable("ALPHA_HEALTH_BACKUP_BACKEND_HOST") or None
        backup_model = get_env_variable("ALPHA_HEALTH_BACKUP_BACKEND_MODEL") or model
        if self.host is None:
            raise Exception("Can not construct alpha FHI backend without a host")
        self.url = f"http://{self.host}:{self.port}/v1"
        self.backup_url = (
            f"http://{self.backup_host}:{self.backup_port}/v1"
            if self.backup_host
            else None
        )
        super().__init__(
            self.url,
            backup_api_base=self.backup_url,
            token="",
            model=model,
            max_len=4096 * 30,
            dual_mode=dual_mode,
            backup_model=backup_model,
        )

    @property
    def external(self):
        return False

    @property
    def slow(self):
        return False

    @property
    def supports_system(self):
        return True

    @classmethod
    def models(cls) -> List[ModelDescription]:
        # The wire id scrump's vLLM lists at /v1/models, and what prod sets.
        # The /models probe matches it exactly, so a stale path here takes
        # the backend out of routing.
        model_path = get_env_variable("ALPHA_HEALTH_BACKEND_MODEL") or "fhi-local"
        return [
            ModelDescription(
                cost=3,
                name=_internal_model_name(model_path),
                internal_name=model_path,
            ),
        ]


class FineTuneInternal(RemoteFullOpenLike):
    """Our fine-tune on our own GPU, registered as ``fhiv0.9``.

    The same weights Fireworks hosts (FireworksFineTune), served by our vLLM,
    so a person's case stays with us and this is an internal model. Its own
    slot, so fhi-local's (AlphaRemoteInternal) is left alone and neither
    model's letters are counted as the other's.
    """

    PROVIDER_LABEL: ClassVar[str] = "FHI Internal (fine-tune)"

    def quality(self) -> int:
        # Below the alpha model (210), which keeps its place, above the rest
        # of ours.
        return 205

    @classmethod
    def config_status(cls) -> Tuple[str, Optional[str]]:
        if get_env_variable("FINE_TUNE_HEALTH_BACKEND_HOST"):
            return ("configured", None)
        return ("not_configured", "FINE_TUNE_HEALTH_BACKEND_HOST not set")

    def __init__(self, model: str, dual_mode: bool = False):
        # `or` (not getenv defaults): templating can leave these empty, which
        # must mean "unset".
        self.port = get_env_variable("FINE_TUNE_HEALTH_BACKEND_PORT") or "8001"
        self.host = get_env_variable("FINE_TUNE_HEALTH_BACKEND_HOST") or None
        if self.host is None:
            raise Exception("Can not construct the fine-tune backend without a host")
        super().__init__(
            f"http://{self.host}:{self.port}/v1",
            token="",
            model=model,
            # The server's --max-model-len.
            max_len=32768,
            dual_mode=dual_mode,
        )

    @property
    def external(self):
        return False

    @property
    def supports_system(self):
        return True

    @classmethod
    def model_catalog(cls) -> List[ModelDescription]:
        """Listed whether or not it is configured, so CHOOSER_FORCE_MODEL can
        name it and the health check can report it."""
        model_path = get_env_variable("FINE_TUNE_HEALTH_BACKEND_MODEL") or "fhiv0.9"
        return [
            ModelDescription(
                cost=3,
                name=_internal_model_name(model_path),
                internal_name=model_path,
            ),
        ]

    @classmethod
    def models(cls) -> List[ModelDescription]:
        if not get_env_variable("FINE_TUNE_HEALTH_BACKEND_HOST"):
            return []
        return cls.model_catalog()


class FineTuneBaseInternal(FineTuneInternal):
    """The model our fine-tune was trained from, without the fine-tuning, for
    the Appeal Arena to compare the two. The same vLLM serves both (the
    fine-tune is a LoRA on this base).

    Synthetic-only: nobody chose this model for a person's case, so it is
    registered by name outside every general pool and only ever sees the
    arena's made-up ones.
    """

    PROVIDER_LABEL: ClassVar[str] = "FHI Internal (fine-tune's base)"

    @property
    def synthetic_only(self):
        return True

    @classmethod
    def model_catalog(cls) -> List[ModelDescription]:
        """None in the general pools; see chat_models."""
        return []

    @classmethod
    def models(cls) -> List[ModelDescription]:
        return []

    @classmethod
    def chat_models(cls) -> List[ModelDescription]:
        model_path = (
            get_env_variable("FINE_TUNE_HEALTH_BACKEND_BASE_MODEL")
            or "muse-glimmer-30b-nvfp4"
        )
        return [
            ModelDescription(
                cost=0,
                name=_internal_model_name(model_path),
                internal_name=model_path,
            )
        ]


class RemotePerplexity(RemoteFullOpenLike):
    """Use RemotePerplexity for denial magic calls a service"""

    PROVIDER_LABEL: ClassVar[str] = "Perplexity"

    @classmethod
    def config_status(cls) -> Tuple[str, Optional[str]]:
        return cls._classify_env_keys("PERPLEXITY_API")

    def __init__(self, model: str, dual_mode: bool = False):
        api_base = "https://api.perplexity.ai"
        token = get_env_variable("PERPLEXITY_API")
        if token is None or len(token) < 1:
            raise Exception("No token found for perplexity")
        super().__init__(
            api_base,
            api_keys_from_env("PERPLEXITY_API"),
            model=model,
            dual_mode=dual_mode,
        )

    @property
    def supports_system(self):
        return True

    @property
    def context_only(self):
        # Perplexity is only used for building context (web-informed
        # citations / research), never for generating appeals or chat.
        return True

    @classmethod
    def models(cls) -> List[ModelDescription]:
        return [
            ModelDescription(
                cost=100,
                name="sonar",
                internal_name="sonar",
            ),
        ]

    SPEND_PROVIDER: ClassVar[Optional[str]] = spend.PERPLEXITY

    def model_is_ok(self):
        # Perplexity doesn't list models, so its health is what inference
        # recorded: up until it answers that the model is gone, refuses the
        # key or account, or cannot be reached.
        return self.is_available()

    @property
    def health_checked_live(self) -> bool:
        """is_available() is the whole signal (see model_is_ok), so the router
        reads it directly rather than an hourly copy of it."""
        return True


class DeepInfra(RemoteFullOpenLike):
    """Use DeepInfra."""

    PROVIDER_LABEL: ClassVar[str] = "DeepInfra"
    SPEND_PROVIDER: ClassVar[Optional[str]] = spend.DEEPINFRA

    # Model context lengths (in tokens) - most modern models support 128k
    MODEL_CONTEXT_LENGTHS: ClassVar[dict[str, int]] = {
        "google/gemma-4-26B-A4B-it": 260000,
        "deepseek-ai/DeepSeek-V4-Pro-0813": 1048000,
        "nvidia/NVIDIA-Nemotron-3.5-Super-VL": 260000,
    }

    # Routing quality per model, kept below the internal models' range (>=101)
    # so internal backends stay preferred. Used to rank the "best" external
    # models for fan-out (MLRouter.best_external_models). Unknown models fall
    # back to a mid value.
    _MODEL_QUALITY: ClassVar[dict[str, int]] = {
        # Currently registered by models() (Nemotron, flagship Pro deepseek
        # and gemma-4).
        #
        # Nemotron 3.5 Super was chosen from the October letter eval to lead
        # the outside writers. 100 is the "frontier" tier's value (see
        # RateLimitedRemoteOpenLike._TIER_QUALITY), so it ranks with the
        # strongest hosted models, and cost breaks the tie as it does within
        # any tier: it goes ahead of the pricier frontier models and stays
        # behind the sponsored, nearly free one.
        "nvidia/NVIDIA-Nemotron-3.5-Super-VL": 100,
        "deepseek-ai/DeepSeek-V4-Pro-0813": 92,
        "google/gemma-4-26B-A4B-it": 80,
    }

    @classmethod
    def config_status(cls) -> Tuple[str, Optional[str]]:
        return cls._classify_env_keys("DEEPINFRA_API")

    def __init__(self, model: str, dual_mode: bool = False):
        api_base = "https://api.deepinfra.com/v1/openai"
        token = get_env_variable("DEEPINFRA_API")
        if token is None or len(token) < 1:
            raise Exception("No token found for deepinfra")
        # Use model-specific context length, default to 128k for unknown models
        max_len = self.MODEL_CONTEXT_LENGTHS.get(model, 128000)
        super().__init__(
            api_base,
            api_keys_from_env("DEEPINFRA_API"),
            model=model,
            dual_mode=dual_mode,
            max_len=max_len,
        )

    @property
    def supports_system(self):
        return True

    def quality(self) -> int:
        """Routing quality derived from the specific model (see
        ``_MODEL_QUALITY``)."""
        return self._MODEL_QUALITY.get(self.model, 82)

    # Outside models for chat only (MLRouter.chat_outside_models), kept out of
    # the general pools so appeals and summaries route exactly as before.
    # Chosen 2026-09-27 from the FHI model eval: no Gemma (we host our own).
    # Refreshed 2026-10-31 against DeepInfra's catalog: DeepSeek V4.1 Flash
    # moved to its 1017 release (same price, shorter answers) and
    # Qwen3.8-2.4T-A95B, which DeepInfra retired on 2026-10-12, became
    # Qwen3.8-Max, the same 2.4T Qwen flagship served without reasoning at a
    # lower price ($1.65/$4.95 against $2/$6 per million tokens). DeepInfra's
    # own suggested replacement, GLM-5.3, is a coding model that scored 0.70
    # in the September letter test, so it was not taken. Kimi-K3 stays: it
    # was the best writer in that test and is asked only for side-by-sides.
    CHAT_MODELS: ClassVar[List[str]] = [
        "mistralai/Mistral-Small-3.2-24B-Instruct-2506",
        "zai-org/GLM-5.3-Flash",
        "deepseek-ai/DeepSeek-V4.1-Flash-1017",
        "Qwen/Qwen3.8-Max",
        "moonshotai/Kimi-K3",
    ]
    # Chat replies are short: cap each model's output. Kimi-K3 reasons
    # before it answers, and the cap counts the reasoning too, so its cap is
    # higher. In a streamed timing run (2026-09-27, 20 chat-sized questions
    # each) Kimi at 800 spent the whole cap reasoning on 13 of 20 and cut
    # the other 7 short; the retired Qwen3.8-2.4T did so on 2 of 20 at 800,
    # which is why its cap was 1600, and DeepInfra refused to turn its
    # thinking off ("Disabling thinking is not supported"), so no such flag
    # is sent to any model. Qwen3.8-Max does not reason, so it gets the
    # plain cap. A reply that is all reasoning comes back empty and the
    # fan-out treats it as unusable.
    _CHAT_REQUEST_EXTRAS: ClassVar[dict[str, dict[str, Any]]] = {
        "mistralai/Mistral-Small-3.2-24B-Instruct-2506": {"max_tokens": 1024},
        "zai-org/GLM-5.3-Flash": {"max_tokens": 1024},
        "deepseek-ai/DeepSeek-V4.1-Flash-1017": {"max_tokens": 1024},
        "Qwen/Qwen3.8-Max": {"max_tokens": 1024},
        "moonshotai/Kimi-K3": {"max_tokens": 3000},
    }

    # Output caps for models in the general pools, on every call. Nemotron
    # reasons before it writes, and the cap counts the reasoning too, so it
    # gets the 8192 the October letter eval used; below that a letter can
    # come back empty. That eval read only the message's content, as
    # _do_infer does, and its letters were judged on that text.
    _MODEL_REQUEST_EXTRAS: ClassVar[dict[str, dict[str, Any]]] = {
        "nvidia/NVIDIA-Nemotron-3.5-Super-VL": {"max_tokens": 8192},
    }

    def _request_extras(self, model: str) -> dict[str, Any]:
        return dict(
            self._CHAT_REQUEST_EXTRAS.get(model)
            or self._MODEL_REQUEST_EXTRAS.get(model, {})
        )

    @classmethod
    def chat_models(cls) -> List[ModelDescription]:
        return [
            ModelDescription(cost=0, name=name, internal_name=name)
            for name in cls.CHAT_MODELS
        ]

    @classmethod
    def models(cls) -> List[ModelDescription]:
        return [
            # Chosen from the October letter eval; first in the external
            # ranking (see _MODEL_QUALITY). The cost proxy follows the others
            # here, about 100 per dollar of output per million tokens.
            ModelDescription(
                cost=50,
                name="nvidia/NVIDIA-Nemotron-3.5-Super-VL",
                internal_name="nvidia/NVIDIA-Nemotron-3.5-Super-VL",
            ),
            # The official V4-Pro release (DeepInfra: "superseding the
            # preview version"), same price as the preview it replaced
            # on 2026-10-31.
            ModelDescription(
                cost=260,
                name="deepseek-ai/DeepSeek-V4-Pro-0813",
                internal_name="deepseek-ai/DeepSeek-V4-Pro-0813",
            ),
            ModelDescription(
                cost=35,
                name="google/gemma-4-26B-A4B-it",
                internal_name="google/gemma-4-26B-A4B-it",
            ),
        ]


class FireworksFineTune(RemoteFullOpenLike):
    """Our own fine-tune, served by Fireworks as a serverless LoRA.

    The weights are ours, but Fireworks hosts them, so the person's case goes
    to an outside company and this is an external model, asked only when
    ``Denial.use_external`` allows. It is registered as ``fireworks/fhiv0.9``
    (``FIREWORKS_FHI_MODEL_NAME``): plain ``fhiv0.9`` is the copy on our own
    GPU (FineTuneInternal). The names must differ, since a name is never
    shared by an internal and an external backend: the router would keep ours
    and leave this one out.
    """

    PROVIDER_LABEL: ClassVar[str] = "Fireworks (FHI fine-tune)"
    SPEND_PROVIDER: ClassVar[Optional[str]] = spend.FIREWORKS

    @classmethod
    def config_status(cls) -> Tuple[str, Optional[str]]:
        return cls._classify_env_keys("FIREWORKS_API_KEY", "FIREWORKS_FHI_MODEL")

    def __init__(self, model: str, dual_mode: bool = False):
        token = get_env_variable("FIREWORKS_API_KEY")
        if token is None or len(token) < 1:
            raise Exception("No token found for Fireworks")
        super().__init__(
            "https://api.fireworks.ai/inference/v1",
            api_keys_from_env("FIREWORKS_API_KEY"),
            model=model,
            dual_mode=dual_mode,
            max_len=131072,
        )

    @property
    def supports_system(self):
        return True

    def quality(self) -> int:
        # Below the internal range (>=101), so ours on our own hardware stay
        # first; among the hosted models, our fine-tune leads.
        return 100

    @classmethod
    def model_catalog(cls) -> List[ModelDescription]:
        """The fine-tune's name whether or not it is configured, so the
        health check can report it and CHOOSER_FORCE_MODEL can name it."""
        return [
            ModelDescription(
                cost=40,
                name=get_env_variable("FIREWORKS_FHI_MODEL_NAME")
                or "fireworks/fhiv0.9",
                internal_name=get_env_variable("FIREWORKS_FHI_MODEL") or "",
            ),
        ]

    @classmethod
    def models(cls) -> List[ModelDescription]:
        if not get_env_variable("FIREWORKS_FHI_MODEL"):
            return []
        return cls.model_catalog()


class LocalConcurrencyGate:
    """At most ``limit`` calls in flight per key in this process, refusing
    the rest at once rather than queueing them.

    For a provider that hard-fails a request over its concurrency limit
    (LunaRoute serves one at a time): a call that would go over is better
    not made, so the caller moves on to the next backend straight away
    instead of waiting for the provider's refusal. Local only: another
    process's calls are not counted, and the provider refusing those is the
    usual failure the caller fails over from. A threading lock, not an
    asyncio one, since backends are called from several event loops (the
    executor threads, Ray actors) in one process.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._in_flight: dict[Any, int] = {}

    def try_acquire(self, key: Any, limit: Optional[int]) -> bool:
        """Take a slot for ``key`` if fewer than ``limit`` are held. ``None``
        (or below 1) is no limit, and always succeeds."""
        with self._lock:
            held = self._in_flight.get(key, 0)
            if limit is not None and limit >= 1 and held >= limit:
                return False
            self._in_flight[key] = held + 1
            return True

    def release(self, key: Any) -> None:
        with self._lock:
            held = self._in_flight.get(key, 0) - 1
            if held > 0:
                self._in_flight[key] = held
            else:
                self._in_flight.pop(key, None)

    def in_flight(self, key: Any) -> int:
        with self._lock:
            return self._in_flight.get(key, 0)


def max_parallel_from_env(var_name: str, default: Optional[int]) -> Optional[int]:
    """A concurrency limit read from ``var_name``: a whole number, with 0 or
    below meaning no limit (None), and ``default`` when it is unset or not a
    number."""
    raw = get_env_variable(var_name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except ValueError:
        logger.warning(f"{var_name}={raw!r} is not a whole number; using {default}")
        return default
    return value if value >= 1 else None


class LunaRoute(RemoteFullOpenLike):
    """LunaRoute's inference gateway, which speaks the OpenAI Chat
    Completions shape at ``gw.lunaroute.com/v1`` (docs.lunaroute.com).

    Synthetic-only: its models are registered by name outside every general
    pool (``chat_models``, which also gives them the deploy health check and
    a status page row), and chat refuses them even if the roster names one
    (``synthetic_only``), so no appeal, summary, question or conversation of
    a person's reaches them. The Appeal Arena tries them on its synthetic
    cases by name (CHOOSER_FORCE_MODEL). Serving them anything of a person's
    would make LunaRoute a provider the privacy policy has to name; that is
    a decision about where people's data goes, not a routing tweak.
    """

    PROVIDER_LABEL: ClassVar[str] = "LunaRoute"
    API_BASE: ClassVar[str] = "https://gw.lunaroute.com/v1"
    # Friendly name -> LunaRoute model id. "glm-5.3" is the id LunaRoute's
    # docs use; its docs list no id for DeepSeek 4.1 Flash, and
    # "deepseek-4.1-flash" follows the same bare form. The deploy health
    # check reads the live catalog (GET /v1/models) and flags an id it
    # doesn't serve.
    ARENA_MODELS: ClassVar[dict[str, str]] = {
        "lunaroute/deepseek-4.1-flash": "deepseek-4.1-flash",
        "lunaroute/glm-5.3": "glm-5.3",
    }
    # LunaRoute serves one request at a time per model and hard-fails the
    # rest, so a call while one is in flight here is not made: it skips at
    # once, as a rate-limit back-off does, and the caller moves on to the
    # next backend. LUNA_ROUTE_MAX_PARALLEL changes the limit (0 for none).
    MAX_PARALLEL_ENV: ClassVar[str] = "LUNA_ROUTE_MAX_PARALLEL"
    DEFAULT_MAX_PARALLEL: ClassVar[int] = 1
    _concurrency: ClassVar[LocalConcurrencyGate] = LocalConcurrencyGate()

    @classmethod
    def config_status(cls) -> Tuple[str, Optional[str]]:
        return cls._classify_env_keys("LUNA_ROUTE_KEY")

    def __init__(self, model: str, dual_mode: bool = False):
        # Keys start with "lr_"; LunaRoute reads one sent as a Bearer token.
        token = get_env_variable("LUNA_ROUTE_KEY")
        if token is None or len(token) < 1:
            raise Exception("No token found for LunaRoute")
        # LunaRoute publishes no context limits; 128k, like DeepInfra's
        # default for a model it has no figure for.
        super().__init__(
            self.API_BASE, token, model=model, dual_mode=dual_mode, max_len=128000
        )

    @property
    def supports_system(self):
        return True

    @property
    def synthetic_only(self):
        return True

    def quality(self) -> int:
        """Below the internal models' range (>=101), like DeepInfra's."""
        return 80

    @classmethod
    def chat_models(cls) -> List[ModelDescription]:
        return [
            ModelDescription(cost=0, name=name, internal_name=model_id)
            for name, model_id in cls.ARENA_MODELS.items()
        ]

    @classmethod
    def max_parallel(cls) -> Optional[int]:
        """Calls this process lets in flight per model at once, or None for
        no limit. Read per call."""
        return max_parallel_from_env(cls.MAX_PARALLEL_ENV, cls.DEFAULT_MAX_PARALLEL)

    async def _infer(
        self,
        system_prompts: list[str],
        prompt,
        patient_context=None,
        plan_context=None,
        pubmed_context=None,
        ml_citations_context=None,
        history: Optional[List[dict[str, str]]] = None,
        temperature=0.7,
        raise_http_errors: bool = False,
        timeout: Optional[float] = None,
        raise_on_unavailable: bool = False,
    ) -> Optional[Tuple[Optional[str], Optional[List[str]]]]:
        """The shared transport, once a slot is free (see max_parallel).
        With none free the call is skipped: None, or ProviderUnavailable
        with ``raise_on_unavailable``, the same as any backend that could
        not be asked, so the caller fails over without waiting."""
        key = (self.api_base, self.model)
        if not self._concurrency.try_acquire(key, self.max_parallel()):
            logger.debug(
                f"{self}: skipping {self.model} -- a call is already in flight "
                f"(max {self.max_parallel()} at once)"
            )
            self._count_skipped_call("skipped_busy")
            if raise_on_unavailable:
                raise ProviderUnavailable(
                    f"{self.PROVIDER_LABEL} {self.model}: already serving the "
                    "most calls it takes at once"
                )
            return None
        try:
            return await super()._infer(
                system_prompts=system_prompts,
                prompt=prompt,
                patient_context=patient_context,
                plan_context=plan_context,
                pubmed_context=pubmed_context,
                ml_citations_context=ml_citations_context,
                history=history,
                temperature=temperature,
                raise_http_errors=raise_http_errors,
                timeout=timeout,
                raise_on_unavailable=raise_on_unavailable,
            )
        finally:
            self._concurrency.release(key)


def configured_model_list(
    models_env: str, defaults: List[Tuple[str, int, str]], owner: str
) -> List[Tuple[str, int, str]]:
    """(model, cost, tier) list for a provider whose models an operator can
    name in ``models_env`` (comma-separated), else ``defaults``.

    A model the override names that is also in ``defaults`` keeps its default
    cost and tier; only a name the table does not know gets an incrementing
    cost and the ``custom`` tier. Every override used to be ``custom``
    (quality 88), so listing the sponsored frontier deployment, which the
    comments above RemoteAzureOpenLike's DEFAULT_MODELS tell operators to do,
    demoted it below DeepInfra in the external fan-out and put the paid
    provider first. Repeated names are dropped: two descriptions of one
    model registered two instances and doubled its calls.
    """
    override = get_env_variable(models_env) if models_env else None
    if override and override.strip():
        names = list(dict.fromkeys(n.strip() for n in override.split(",") if n.strip()))
        if not names:
            # e.g. AZURE_*_MODELS="," -- separators only, no real names.
            # Fall back to defaults rather than silently disabling the
            # provider with an empty model list.
            logger.warning(
                f"{owner}._configured_deployments: {models_env} is "
                f"set but contains no valid deployment names; falling back to "
                f"defaults"
            )
            return list(defaults)
        base_cost = defaults[0][1] if defaults else 60
        known = {name: (cost, tier) for name, cost, tier in defaults}
        configured: List[Tuple[str, int, str]] = []
        for i, name in enumerate(names):
            cost, tier = known.get(name, (base_cost + i * 10, "custom"))
            configured.append((name, cost, tier))
        return configured
    return list(defaults)


class RateLimitedRemoteOpenLike(RemoteFullOpenLike):
    """``RemoteFullOpenLike`` with shared per-model rate limiting and 429
    back-off, used by the external paid backends (Anthropic, Azure).

    Concrete subclasses declare their own ``_rate_limiters`` dict and
    ``_rate_limiter_lock`` (so providers keep separate rate-limit state) and set
    ``PROVIDER_LABEL`` for rate-limiter names and 429 log messages.
    """

    # Subclasses override these with their own instances.
    _rate_limiters: ClassVar[dict[str, RateLimiter]] = {}
    _rate_limiter_lock: ClassVar[threading.Lock] = threading.Lock()
    PROVIDER_LABEL: ClassVar[str] = "remote"

    # Re-raise ClientResponseError from the parent _infer so we can detect 429.
    _propagate_http_errors: ClassVar[bool] = True

    # Routing quality by provider tier, kept below the internal models' range
    # (>=101) so internal backends stay preferred. Used to rank the "best"
    # external models for fan-out (MLRouter.best_external_models). Subclasses
    # expose each model's tier via get_tier().
    #
    # "frontier" sits above "premium" for the strongest (and priciest) models a
    # provider offers. Without it every premium model ties at 98 and the
    # cost-ordered stable sort puts the priciest one last, so a frontier model
    # would never survive the default limit=3 slice -- registered, probed and
    # billed, but never actually generating anything.
    _TIER_QUALITY: ClassVar[dict[str, int]] = {
        "frontier": 100,
        "premium": 98,
        "quality": 92,
        "speed": 80,
        "custom": 88,
    }

    def get_tier(self) -> str:
        """Provider tier (speed/quality/premium/frontier/custom). Concrete
        subclasses override with their own per-model mapping; this default
        keeps ``quality()`` robust if a subclass omits it."""
        return "unknown"

    def quality(self) -> int:
        """Routing quality derived from the model's tier (see ``_TIER_QUALITY``)."""
        return self._TIER_QUALITY.get(self.get_tier(), 85)

    def _configured_and_not_limited(self) -> bool:
        """Whether the provider is configured and not backing off after a
        429. Subclasses add their own configuration checks."""
        return self.rate_limiter.can_request()

    def unavailable_reason(self) -> Optional[str]:
        """super()'s flags (missing, refused, cooling), else this provider's
        own: a 429 back-off or a key or endpoint that is not set. The staff
        pages and the health sweep read it, so a model out of routing says
        why, and the inherited is_available() is True only while it is None.
        In memory only, never the network, so it is safe on the request
        path."""
        reason = super().unavailable_reason()
        if reason is not None:
            return reason
        status = self.rate_limiter.get_status()
        if status.get("exhausted"):
            return (
                "rate limited, backing off "
                f"({status.get('seconds_remaining') or 0:.0f}s left)"
            )
        if not self._configured_and_not_limited():
            return "not configured"
        return None

    def model_is_ok(self) -> bool:
        """The same in-memory signal as is_available(): these providers are
        not probed over the network (fail fast on inference instead), so the
        health sweep and status pages see a retired model, a refused key or
        an unreachable endpoint only through what inference recorded.
        RemoteAnthropic, whose Models API is free to ask, overrides this."""
        return self.is_available()

    @property
    def health_checked_live(self) -> bool:
        """Paid providers track availability live in memory (config + rate-limit
        back-off), so the router trusts ``is_available()`` and skips the cached
        sweep result for them (an hourly snapshot would otherwise pin a
        transient 429 back-off for up to an hour)."""
        return True

    @classmethod
    def _ensure_rate_limiter(cls, model: str) -> None:
        """Lazily create a per-model rate limiter (thread-safe)."""
        if model not in cls._rate_limiters:
            with cls._rate_limiter_lock:
                if model not in cls._rate_limiters:
                    cls._rate_limiters[model] = RateLimiter(
                        name=f"{cls.PROVIDER_LABEL}-{model}",
                    )
                    logger.info(
                        f"Created rate limiter for {cls.PROVIDER_LABEL}-{model}"
                    )

    @property
    def rate_limiter(self) -> RateLimiter:
        """Get the rate limiter for this model instance."""
        return self._rate_limiters[self.model]

    def _retry_after_seconds(
        self, e: aiohttp.ClientResponseError, default: float = 60.0
    ) -> float:
        """Parse and clamp (1-600s) a Retry-After header from a 429 response."""
        return _retry_after_seconds(e, default)

    async def _infer(
        self,
        system_prompts: list[str],
        prompt: str,
        patient_context: Optional[str] = None,
        plan_context: Optional[str] = None,
        pubmed_context: Optional[str] = None,
        ml_citations_context: Optional[List[str]] = None,
        history: Optional[List[dict[str, str]]] = None,
        temperature: float = 0.7,
        raise_http_errors: bool = False,
        timeout: Optional[float] = None,
        raise_on_unavailable: bool = False,
    ) -> Optional[Tuple[Optional[str], Optional[List[str]]]]:
        """Inference with rate-limit gating and 429 back-off.

        Skips (returns None) when backing off; on a 429 marks the limiter
        exhausted honoring Retry-After so other backends can take over. Other
        HTTP errors return None, as on the shared transport, or raise
        ProviderUnavailable with ``raise_on_unavailable``.

        ``raise_http_errors=True`` (used by the startup probe) re-raises any
        HTTP error -- including 429/quota/auth -- so the probe can report the
        real status instead of a generic "no response".
        """
        if not self.rate_limiter.can_request():
            logger.debug(
                f"{type(self).__name__}._infer: Skipping {self.model} - backing off"
            )
            self._count_skipped_call("skipped_rate_limited")
            if raise_on_unavailable:
                raise ProviderUnavailable("backing off after a rate limit")
            return None
        try:
            return await self._do_infer(
                system_prompts=system_prompts,
                prompt=prompt,
                patient_context=patient_context,
                plan_context=plan_context,
                pubmed_context=pubmed_context,
                ml_citations_context=ml_citations_context,
                history=history,
                temperature=temperature,
                raise_http_errors=raise_http_errors,
                timeout=timeout,
                raise_on_unavailable=raise_on_unavailable,
            )
        except aiohttp.ClientResponseError as e:
            if raise_http_errors:
                raise
            if e.status == 429 and not spend.quota_refusal(e.status, _error_body_of(e)):
                retry_after = self._retry_after_seconds(e)
                # mark_exhausted logs the one WARNING for this 429.
                self.rate_limiter.mark_exhausted(retry_after)
                logger.info(
                    f"{type(self).__name__}._infer: 429 from {self.PROVIDER_LABEL} "
                    f"for {self.model}, backing off for {retry_after}s"
                )
                if raise_on_unavailable:
                    raise ProviderUnavailable(
                        f"HTTP 429, backing off {retry_after}s"
                    ) from e
                return None
            if _http_status_is_expected(e.status) or spend.quota_refusal(
                e.status, _error_body_of(e)
            ):
                # Quota/auth/billing conditions are operational, not bugs:
                # degrade to the next backend rather than raising a scary
                # error up the generation path. A credit refusal is one
                # whatever its status (Anthropic answers an empty balance
                # with a 400), and the transport has paused the provider.
                _log_account_refusal(self, e)
                if raise_on_unavailable:
                    raise ProviderUnavailable(f"HTTP {e.status}") from e
                return None
            if raise_on_unavailable:
                # The shared transport raises this for any HTTP error, so the
                # same failure reads the same whichever provider answered.
                raise ProviderUnavailable(describe_model_error(e)) from e
            # And a caller that did not ask to raise gets None, as from the
            # shared transport (RemoteOpenLike._infer), so it moves on to the
            # next model instead of counting a provider's 5xx as a bug. The
            # transport already logged the status with a body preview and
            # struck the pair.
            logger.debug(
                f"{type(self).__name__}._infer: {self.model} failed -- "
                f"{describe_model_error(e)}"
            )
            return None
        except ProviderUnavailable:
            if raise_on_unavailable:
                raise
            return None
        except Exception as e:
            described = describe_model_error(e)
            if raise_on_unavailable and isinstance(e, MODEL_TRANSPORT_ERRORS):
                # A transport failure from an adapter that overrides the
                # transport (the Messages API) lands here, not in
                # RemoteOpenLike.__infer.
                raise ProviderUnavailable(described) from e
            # Once an outage has cooled the pair down, its cooldown warnings
            # say it is still going; a line per failed connect adds nothing
            # (as in __infer).
            log = (
                logger.debug
                if isinstance(e, MODEL_TRANSPORT_ERRORS)
                and self._transport_recools.get((self.api_base, self.model))
                else logger.warning
            )
            log(f"{type(self).__name__}._infer: {self.model} failed -- {described}")
            # Backends that override the transport (RemoteAzureClaude speaks
            # the native Messages API, not /chat/completions) never reach
            # RemoteOpenLike.__infer, so their connection failures land here
            # instead. Record the same note that path records, or a Foundry
            # endpoint that refused every connection is reported as a
            # malformed response -- the bug this note exists to fix, surviving
            # on the one provider that does not share the transport. Only for
            # genuine transport errors: a blanket note would relabel an
            # ordinary bug as a network failure.
            if isinstance(e, MODEL_TRANSPORT_ERRORS):
                _note_probe_transport_error(described)
            return None

    async def _do_infer(
        self,
        system_prompts: list[str],
        prompt: str,
        patient_context: Optional[str] = None,
        plan_context: Optional[str] = None,
        pubmed_context: Optional[str] = None,
        ml_citations_context: Optional[List[str]] = None,
        history: Optional[List[dict[str, str]]] = None,
        temperature: float = 0.7,
        raise_http_errors: bool = False,
        timeout: Optional[float] = None,
        raise_on_unavailable: bool = False,
    ) -> Optional[Tuple[Optional[str], Optional[List[str]]]]:
        """The actual transport call wrapped by ``_infer``'s rate-limit gating
        and 429 back-off.

        Defaults to the OpenAI-compatible path (``RemoteOpenLike._infer``).
        Subclasses whose provider speaks a different wire format (e.g.
        ``RemoteAzureClaude`` with the Anthropic Messages API) override this and
        raise ``aiohttp.ClientResponseError`` on HTTP errors so the shared 429
        handling in ``_infer`` still applies.

        ``raise_http_errors`` must be forwarded down to ``RemoteOpenLike``:
        the missing-model/overflow branches in ``__infer`` consult it to decide
        between degrading to ``None`` and surfacing the real status to the
        startup probe (and its cooldown gate bypasses the skip for probes).
        """
        return await super()._infer(
            system_prompts=system_prompts,
            prompt=prompt,
            patient_context=patient_context,
            plan_context=plan_context,
            pubmed_context=pubmed_context,
            ml_citations_context=ml_citations_context,
            history=history,
            temperature=temperature,
            raise_http_errors=raise_http_errors,
            timeout=timeout,
            raise_on_unavailable=raise_on_unavailable,
        )


# The ``anthropic-version`` header the native Anthropic API requires: the
# Models API RemoteAnthropic's health check asks, and the Messages API
# RemoteAzureClaude infers through.
ANTHROPIC_API_VERSION = "2023-06-01"


class RemoteAnthropic(RateLimitedRemoteOpenLike):
    """
    Anthropic Claude API backend.

    Uses Anthropic's OpenAI-compatible endpoint at /v1/chat/completions, which
    accepts standard OpenAI-format requests and Bearer-token authentication.
    See: https://docs.anthropic.com/en/api/openai-sdk

    Features:
    - Per-model backoff when rate limited (429 responses with Retry-After)
    - Three tiers: Haiku (speed), Sonnet (quality), Opus (premium)
    - All Claude models support 200K input context

    Environment variables:
    - ANTHROPIC_API_KEY: API key for Anthropic (required)
    """

    # Model specifications - all Claude models support 200K input context
    MODEL_SPECS: ClassVar[dict[str, dict[str, str]]] = {
        "claude-haiku-4-5-20251001": {
            "tier": "speed",
            "description": "Claude Haiku 4.5 - fast, cost-effective",
        },
        "claude-sonnet-4-6": {
            "tier": "quality",
            "description": "Claude Sonnet 4.6 - balanced quality and speed",
        },
        "claude-opus-4-8": {
            "tier": "premium",
            "description": "Claude Opus 4.8 - highest quality, most capable",
        },
    }

    # Per-provider rate-limit state (separate from other providers); the
    # limiter logic and 429 back-off live in RateLimitedRemoteOpenLike.
    _rate_limiters: ClassVar[dict[str, RateLimiter]] = {}
    _rate_limiter_lock: ClassVar[threading.Lock] = threading.Lock()
    PROVIDER_LABEL: ClassVar[str] = "Anthropic"
    SPEND_PROVIDER: ClassVar[Optional[str]] = spend.ANTHROPIC

    def __init__(self, model: str, dual_mode: bool = False):
        """
        Initialize an Anthropic Claude model backend.

        Args:
            model: The Anthropic model identifier (e.g., 'claude-sonnet-4-6')
            dual_mode: Whether to run primary and backup concurrently
        """
        api_base = "https://api.anthropic.com/v1"
        token = get_env_variable("ANTHROPIC_API_KEY")
        if token is None or len(token) < 1:
            raise EnvironmentError(
                "No API key found for Anthropic. Set ANTHROPIC_API_KEY in "
                f"{_SETTING_SOURCES}."
            )

        # All Claude models support 200K input context
        super().__init__(
            api_base,
            api_keys_from_env("ANTHROPIC_API_KEY"),
            model=model,
            dual_mode=dual_mode,
            max_len=200000,
        )

        self._ensure_rate_limiter(model)

        model_spec = self.MODEL_SPECS.get(model, {})
        logger.debug(
            f"RemoteAnthropic initialized: model={model}, "
            f"tier={model_spec.get('tier', 'unknown')}"
        )

    @property
    def supports_system(self):
        return True

    @property
    def external(self):
        return True

    def get_tier(self) -> str:
        """Get the tier (speed/quality/premium) for this model."""
        return self.MODEL_SPECS.get(self.model, {}).get("tier", "unknown")

    @classmethod
    def config_status(cls) -> Tuple[str, Optional[str]]:
        return cls._classify_env_keys("ANTHROPIC_API_KEY")

    @classmethod
    def model_catalog(cls) -> List[ModelDescription]:
        """Anthropic Claude models with cost tiers, independent of configuration.

        Costs are set to reflect Anthropic's pricing tiers relative to other
        external backends. Haiku is positioned as a mid-cost speed option,
        Sonnet as a quality option comparable to Llama-4-Maverick, and Opus
        as a premium option for the highest-quality output.
        """
        return [
            ModelDescription(
                cost=50,
                name="anthropic/claude-haiku-4-5",
                internal_name="claude-haiku-4-5-20251001",
            ),
            ModelDescription(
                cost=90,
                name="anthropic/claude-sonnet-4-6",
                internal_name="claude-sonnet-4-6",
            ),
            ModelDescription(
                cost=130,
                name="anthropic/claude-opus-4-8",
                internal_name="claude-opus-4-8",
            ),
        ]

    @classmethod
    def models(cls) -> List[ModelDescription]:
        """Available Claude models (empty when ANTHROPIC_API_KEY is not set)."""
        if not get_env_variable("ANTHROPIC_API_KEY"):
            logger.debug("RemoteAnthropic.models: ANTHROPIC_API_KEY not set, skipping")
            return []
        return cls.model_catalog()

    def _configured_and_not_limited(self) -> bool:
        """API key set and not rate limited. In memory only: the network
        check is model_is_ok's."""
        if not get_env_variable("ANTHROPIC_API_KEY"):
            return False
        return self.rate_limiter.can_request()

    @property
    def health_checked_live(self) -> bool:
        """False, unlike the other paid providers: model_is_ok asks Anthropic
        itself, so the router reads the sweep's verdict on top of
        is_available(), and the sweep rechecks the model every few minutes
        while it is down. is_available() still carries the 429 back-off,
        read live."""
        return False

    def model_is_ok(self) -> bool:
        """Whether Anthropic serves this model to our key now: GET
        ``/v1/models/{model}`` on its native Models API, with the key and
        host inference uses. Free, unlike an inference. A 200 is up; a key
        or account refused (401/403), a model retired or not open to the
        account (404), an outage or no answer is down.

        The health sweep and the staff status page call this. It used to be
        the in-memory signal alone (key set, no 429 back-off), so a revoked
        key or a retired model read as up until a real call failed, and a
        model a run of failed connects had cooled down was never asked
        again until the cooldown ran out (up to an hour). The 429 back-off
        stays out of it: is_available() reads that live, so a back-off is
        never held for a sweep's length.
        """
        if not get_env_variable("ANTHROPIC_API_KEY"):
            return False
        url = f"{self.api_base}/models/{self.model}"

        def headers_for(key: Optional[str]) -> dict:
            return {
                "x-api-key": key or "",
                "anthropic-version": ANTHROPIC_API_VERSION,
            }

        # (connect, read): see MODEL_PROBE_BUDGET_SECONDS.
        connect = self.MODEL_PROBE_CONNECT_SECONDS
        timeout = (connect, self.MODEL_PROBE_BUDGET_SECONDS - connect)
        try:
            resp = self._probe_get(url, headers_for, timeout)
        except requests.RequestException as exc:
            logger.warning(
                f"Unable to contact Anthropic at {url} for {self.model} "
                f"({type(exc).__name__})"
            )
            return False
        # WARNING, as for the /models check: this takes the model out of
        # routing, at sweep cadence, so it cannot spam.
        if resp.status_code != 200:
            logger.warning(
                f"Anthropic's Models API returned status {resp.status_code} "
                f"while checking {self.model}."
            )
            return False
        return True


class AnthropicArena(RemoteAnthropic):
    """Claude models called with our own ANTHROPIC_API_KEY for the Appeal
    Arena only, registered as ``anthropic-arena/<Anthropic model id>``.

    Synthetic-only, like OpenRouterArena and LunaRoute: registered by name
    outside every general pool (``chat_models``) and refused to chat, so they
    only ever see the arena's model-written cases.
    """

    PROVIDER_LABEL: ClassVar[str] = "Anthropic (Appeal Arena)"
    # Friendly name -> Anthropic model id. Opus, one step below the flagship
    # (Claude Fable 5.2), which costs twice as much.
    ARENA_MODELS: ClassVar[dict[str, str]] = {
        "anthropic-arena/claude-opus-5-5": "claude-opus-5-5",
    }

    @property
    def synthetic_only(self):
        return True

    def get_tier(self) -> str:
        return "frontier"

    @classmethod
    def model_catalog(cls) -> List[ModelDescription]:
        """None in the general pools; see chat_models."""
        return []

    @classmethod
    def models(cls) -> List[ModelDescription]:
        return []

    @classmethod
    def chat_models(cls) -> List[ModelDescription]:
        return [
            ModelDescription(cost=0, name=name, internal_name=model_id)
            for name, model_id in cls.ARENA_MODELS.items()
        ]


class RemoteAzureOpenLike(RateLimitedRemoteOpenLike):
    """Shared base for Azure-hosted backends configured from environment vars.

    Azure OpenAI (GPT) deployments speak an OpenAI-compatible
    ``/chat/completions`` surface with Bearer auth — the wire format
    ``RemoteOpenLike`` already speaks — so ``RemoteAzureOpenAI`` uses this base
    as-is. Claude on Azure AI Foundry instead answers only the native Anthropic
    Messages API, so ``RemoteAzureClaude`` reuses the shared configuration and
    rate limiting here but overrides the transport (``_do_infer``). Azure
    resources and deployments are tenant-specific, so the endpoint, key, and
    (latest-default) model list come from environment variables. Concrete
    subclasses set the ``*_ENV`` names, ``NAME_PREFIX``, ``MAX_LEN`` and
    ``DEFAULT_MODELS``, and each declares its own
    ``_rate_limiters``/``_rate_limiter_lock``.
    """

    # --- Subclass configuration (overridden by concrete providers) --------
    API_KEY_ENV: ClassVar[str] = ""
    ENDPOINT_ENV: ClassVar[str] = ""
    MODELS_ENV: ClassVar[str] = ""
    NAME_PREFIX: ClassVar[str] = "azure"
    PROVIDER_LABEL: ClassVar[str] = "Azure"
    # Example endpoint shown in the "missing endpoint" error; each provider
    # overrides this since Azure OpenAI and Azure AI Foundry use different hosts.
    ENDPOINT_EXAMPLE: ClassVar[str] = "https://my-resource.services.ai.azure.com"
    MAX_LEN: ClassVar[int] = 128000
    # Ordered cheapest -> most expensive: (deployment_name, cost, tier).
    DEFAULT_MODELS: ClassVar[List[Tuple[str, int, str]]] = []

    def __init__(self, model: str, dual_mode: bool = False):
        """Configure the backend from the subclass's env vars (API key +
        endpoint), normalize the endpoint, and create the rate limiter.
        Raises EnvironmentError if the key or endpoint is missing."""
        api_key = get_env_variable(self.API_KEY_ENV) if self.API_KEY_ENV else None
        endpoint = get_env_variable(self.ENDPOINT_ENV) if self.ENDPOINT_ENV else None
        if not api_key:
            raise EnvironmentError(
                f"No API key found for {self.PROVIDER_LABEL}. Set "
                f"{self.API_KEY_ENV} in {_SETTING_SOURCES}."
            )
        if not endpoint:
            raise EnvironmentError(
                f"No endpoint found for {self.PROVIDER_LABEL}. Set "
                f"{self.ENDPOINT_ENV} (e.g. {self.ENDPOINT_EXAMPLE}) in "
                f"{_SETTING_SOURCES}."
            )

        api_base = self._normalize_endpoint(endpoint)
        super().__init__(
            api_base,
            api_keys_from_env(self.API_KEY_ENV),
            model=model,
            dual_mode=dual_mode,
            max_len=self.MAX_LEN,
        )

        self._ensure_rate_limiter(model)

        tier = self.get_tier()
        logger.debug(
            f"{type(self).__name__} initialized: model={model}, tier={tier}, "
            f"endpoint={api_base}"
        )

    @staticmethod
    def _normalize_endpoint(endpoint: str) -> str:
        """Strip trailing slashes and a trailing ``/chat/completions`` (which
        ``_infer`` re-appends) so either form of the URL works."""
        e = endpoint.strip().rstrip("/")
        suffix = "/chat/completions"
        if e.endswith(suffix):
            e = e[: -len(suffix)]
        return e

    @classmethod
    def _configured_deployments(cls) -> List[Tuple[str, int, str]]:
        """(deployment, cost, tier) list, honoring the optional ``MODELS_ENV``
        override.

        A deployment the override names that is also in ``DEFAULT_MODELS``
        keeps its default cost and tier; only a name the table does not know
        gets an incrementing cost and the ``custom`` tier. Every override
        used to be ``custom`` (quality 88), so listing the sponsored frontier
        deployment, which the comments above DEFAULT_MODELS tell operators
        to do, demoted it below DeepInfra in the external fan-out and put the
        paid provider first. Repeated names are dropped: two descriptions of
        one deployment registered two instances and doubled its calls.
        """
        return configured_model_list(cls.MODELS_ENV, cls.DEFAULT_MODELS, cls.__name__)

    @property
    def supports_system(self):
        """Azure OpenAI (GPT) deployments accept the OpenAI ``system`` role.
        (``RemoteAzureClaude`` overrides the transport and passes the system
        prompt as a top-level Messages field instead.)"""
        return True

    @property
    def external(self):
        """Azure-hosted models are external (paid) backends."""
        return True

    def get_tier(self) -> str:
        """Get the tier (speed/quality/premium/frontier/custom) for this
        model."""
        for deployment, _cost, tier in self._configured_deployments():
            if deployment == self.model:
                return tier
        return "unknown"

    @classmethod
    def config_status(cls) -> Tuple[str, Optional[str]]:
        if not cls.API_KEY_ENV or not cls.ENDPOINT_ENV:
            # The shared base carries no configuration of its own.
            return ("not_configured", "abstract Azure base")
        return cls._classify_env_keys(cls.API_KEY_ENV, cls.ENDPOINT_ENV)

    @classmethod
    def model_catalog(cls) -> List[ModelDescription]:
        """The deployments this provider would register (honors the optional
        ``MODELS_ENV`` override), independent of key/endpoint presence."""
        if not cls.API_KEY_ENV or not cls.ENDPOINT_ENV:
            return []  # the shared base carries no configuration of its own
        return [
            ModelDescription(
                cost=cost,
                name=f"{cls.NAME_PREFIX}/{deployment}",
                internal_name=deployment,
            )
            for deployment, cost, _tier in cls._configured_deployments()
        ]

    @classmethod
    def models(cls) -> List[ModelDescription]:
        """Configured Azure deployments; empty (disabled) unless the base class
        is subclassed and both the key and endpoint env vars are set."""
        if not cls.API_KEY_ENV or not cls.ENDPOINT_ENV:
            return []  # the shared base carries no configuration of its own
        if not get_env_variable(cls.API_KEY_ENV) or not get_env_variable(
            cls.ENDPOINT_ENV
        ):
            logger.debug(
                f"{cls.__name__}.models: {cls.API_KEY_ENV}/{cls.ENDPOINT_ENV} "
                f"not both set, skipping"
            )
            return []
        return cls.model_catalog()

    def _configured_and_not_limited(self) -> bool:
        """Env configured and not rate limited. (No ``/models`` query —
        Azure's compat-layer support varies; fail fast on inference.)"""
        if self.API_KEY_ENV and not get_env_variable(self.API_KEY_ENV):
            return False
        if self.ENDPOINT_ENV and not get_env_variable(self.ENDPOINT_ENV):
            return False
        return self.rate_limiter.can_request()


class RemoteAzureOpenAI(RemoteAzureOpenLike):
    """Azure OpenAI Service (GPT family). Registers as ``azure-openai/<deploy>``.

    Configure AZURE_OPENAI_API_KEY + AZURE_OPENAI_ENDPOINT (the ``/openai/v1``
    base URL); optionally override the deployment list with AZURE_OPENAI_MODELS.
    The wire ``model`` is the Azure deployment name. See README / .env.example.
    """

    API_KEY_ENV: ClassVar[str] = "AZURE_OPENAI_API_KEY"
    ENDPOINT_ENV: ClassVar[str] = "AZURE_OPENAI_ENDPOINT"
    MODELS_ENV: ClassVar[str] = "AZURE_OPENAI_MODELS"
    NAME_PREFIX: ClassVar[str] = "azure-openai"
    SPEND_PROVIDER: ClassVar[Optional[str]] = spend.AZURE
    PROVIDER_LABEL: ClassVar[str] = "Azure OpenAI"
    ENDPOINT_EXAMPLE: ClassVar[str] = "https://my-resource.openai.azure.com/openai/v1"
    MAX_LEN: ClassVar[int] = 128000

    # Latest broadly-available Azure OpenAI deployments (cheapest -> premium).
    # Only gpt-5.5 is deployed on our sponsored Foundry resource (deployments
    # checked 2026-09-04). gpt-4.1-mini / gpt-5-mini / gpt-5 were never
    # provisioned there, so the previous defaults named deployments that do not
    # exist and every call through them would 404. Sponsorship credits make this
    # backend free to us, so it carries the lowest proxy cost of any external
    # backend; "frontier" is what puts it in the default fan-out at all, because
    # tier outranks cost and cost only breaks ties within a tier.
    # Deployments change more often than this file: set AZURE_OPENAI_MODELS to
    # override without a code change.
    DEFAULT_MODELS: ClassVar[List[Tuple[str, int, str]]] = [
        ("gpt-5.5", 10, "frontier"),
    ]

    # Per-subclass rate-limit state (do not share across providers).
    _rate_limiters: ClassVar[dict[str, RateLimiter]] = {}
    _rate_limiter_lock: ClassVar[threading.Lock] = threading.Lock()


class RemoteAzureClaude(RemoteAzureOpenLike):
    """Claude on Azure AI Foundry. Registers as ``azure-anthropic/<deploy>``
    (distinct from the direct ``anthropic/`` API so usage tracking can tell them
    apart). Configure AZURE_ANTHROPIC_API_KEY + AZURE_ANTHROPIC_ENDPOINT;
    optionally override the deployment list with AZURE_ANTHROPIC_MODELS.

    Unlike Azure OpenAI, Foundry's Claude deployments are **not** exposed over an
    OpenAI ``/chat/completions`` surface — they answer only the native Anthropic
    Messages API at ``{endpoint}/v1/messages`` (``x-api-key`` +
    ``anthropic-version`` auth), per Microsoft's docs. So this subclass keeps the
    shared config/model-list/rate-limit machinery but overrides the transport
    (:meth:`_do_infer`) to speak the Messages wire format (system prompt as a
    top-level field; text returned in ``content`` blocks). HTTP errors still
    surface as ``aiohttp.ClientResponseError`` so the inherited 429 back-off
    applies unchanged.
    """

    API_KEY_ENV: ClassVar[str] = "AZURE_ANTHROPIC_API_KEY"
    ENDPOINT_ENV: ClassVar[str] = "AZURE_ANTHROPIC_ENDPOINT"
    MODELS_ENV: ClassVar[str] = "AZURE_ANTHROPIC_MODELS"
    NAME_PREFIX: ClassVar[str] = "azure-anthropic"
    PROVIDER_LABEL: ClassVar[str] = "Azure AI Foundry (Claude)"
    # Its own: a Claude credit refusal must not pause the sponsored Azure
    # OpenAI deployments.
    SPEND_PROVIDER: ClassVar[Optional[str]] = spend.AZURE_ANTHROPIC
    ENDPOINT_EXAMPLE: ClassVar[str] = (
        "https://my-resource.services.ai.azure.com/anthropic"
    )
    MAX_LEN: ClassVar[int] = 200000

    # Anthropic Messages API wire constants.
    ANTHROPIC_VERSION: ClassVar[str] = ANTHROPIC_API_VERSION
    # The Messages API requires an explicit max output token budget.
    MAX_OUTPUT_TOKENS: ClassVar[int] = 8192

    # Latest Claude models (cheapest -> priciest). Deployment names default to
    # the canonical model ids; override with AZURE_ANTHROPIC_MODELS if your
    # Foundry deployments use different names. The cost column is the router's
    # rough ordering proxy (see ModelDescription), not a per-token price.
    #
    # Fable 5 is the most capable and the priciest deployment, so it carries
    # the highest proxy and the "frontier" tier -- which outranks Opus's
    # "premium" in MLRouter.best_external_models, so it is preferred rather
    # than merely registered. Cost only breaks ties WITHIN a tier, so leaving
    # it at "premium" would have kept it out of the default fan-out entirely.
    # Only these two are deployed on our resource (checked 2026-09-04);
    # claude-haiku-4-5 and claude-sonnet-4-6 were never provisioned, so naming
    # them here just produced dead entries. Override with AZURE_ANTHROPIC_MODELS
    # when a deployment is added rather than editing this list.
    DEFAULT_MODELS: ClassVar[List[Tuple[str, int, str]]] = [
        ("claude-opus-4-8", 135, "premium"),
        ("claude-fable-5", 175, "frontier"),
    ]

    # Per-subclass rate-limit state (do not share across providers).
    _rate_limiters: ClassVar[dict[str, RateLimiter]] = {}
    _rate_limiter_lock: ClassVar[threading.Lock] = threading.Lock()

    @staticmethod
    def _normalize_endpoint(endpoint: str) -> str:
        """Normalize to the Foundry Anthropic base (``…/anthropic``); the
        Messages path ``/v1/messages`` is appended at request time. Accepts the
        endpoint with or without a trailing ``/v1/messages``, and appends the
        ``/anthropic`` segment when only the bare resource host was supplied."""
        e = endpoint.strip().rstrip("/")
        lowered = e.lower()
        # A pasted target URI, or the sibling provider's ``/chat/completions``
        # form, is trimmed back to the base; so is a ``…/anthropic/v1`` base,
        # the natural analogue of the ``/openai/v1`` the README gives for
        # Azure OpenAI. Each used to have ``/anthropic`` appended, doubling
        # the path so every call 404ed while the config-only liveness check
        # kept the deployment selected.
        for suffix in ("/v1/messages", "/chat/completions", "/v1"):
            if lowered.endswith(suffix):
                e = e[: -len(suffix)].rstrip("/")
                lowered = e.lower()
        if not lowered.endswith("/anthropic"):
            e = f"{e}/anthropic"
        return e

    async def _do_infer(
        self,
        system_prompts: list[str],
        prompt: str,
        patient_context: Optional[str] = None,
        plan_context: Optional[str] = None,
        pubmed_context: Optional[str] = None,
        ml_citations_context: Optional[List[str]] = None,
        history: Optional[List[dict[str, str]]] = None,
        temperature: float = 0.7,
        raise_http_errors: bool = False,
        timeout: Optional[float] = None,
        # HTTP and transport errors propagate to _infer, which converts
        # them. The calls this transport never makes or never hears back
        # from (a missing-model or cooldown skip, a timeout) raise
        # ProviderUnavailable here when asked, as the shared transport's do.
        raise_on_unavailable: bool = False,
    ) -> Optional[Tuple[Optional[str], Optional[List[str]]]]:
        """Inference via the Anthropic Messages API exposed by Azure AI Foundry.

        Returns the first non-empty completion across ``system_prompts``. HTTP
        error statuses raise ``aiohttp.ClientResponseError`` (so the caller's
        429 back-off applies); transport/parse failures return ``None``.

        ``raise_http_errors`` marks a probe: it bypasses the skips below, and
        an HTTP error status, a retired deployment's included, reaches it as
        ``ClientResponseError`` rather than None, so it reports the real cause.
        """
        if prompt is None:
            logger.debug("No prompt supplied; skipping inference")
            return None
        if isinstance(prompt, AppealPrompt):
            prompt, system_prompts = shared_stage_prompt(prompt, system_prompts)
        # The same skips as the shared transport. The router trusts this
        # backend's in-memory signal over the sweep, so without them a dead
        # or misdeployed Foundry endpoint kept its fan-out slot until the
        # process restarted. Probes bypass them so they report reality. A
        # skipped call is counted the way the shared transport counts one,
        # and entity extraction, which asks for raise_on_unavailable, must
        # not read it as a model that answered and found nothing.
        skip = (
            None if raise_http_errors else self._local_skip(self.api_base, self.model)
        )
        if skip is not None:
            reason, why = skip
            logger.debug(f"{self}: skipping {self.model} at {self.api_base} -- {why}")
            self._count_skipped_call(reason)
            if raise_on_unavailable:
                raise ProviderUnavailable(f"{self.model}: {why}")
            return None
        # The native Anthropic Messages API caps temperature at 1.0 (vs the
        # OpenAI surface's 2.0); clamp so a shared router temperature that's
        # valid for other providers can't trigger a 400 here.
        temperature = max(0.0, min(temperature, 1.0))
        context_extra = self._build_context_extra(
            patient_context,
            pubmed_context,
            plan_context,
            ml_citations_context,
            prompt=prompt,
        )
        url = f"{self.api_base}/v1/messages"
        # Filled in by _messages_post for an attempt that got no answer in
        # time, so a caller that asked for it gets ProviderUnavailable.
        transport_failures: List[str] = []
        # The key goes on in _messages_request, per attempt: a fallback key
        # replaces one the provider refused for a rate limit or quota.
        headers = {
            "anthropic-version": self.ANTHROPIC_VERSION,
            "content-type": "application/json",
        }
        shared: Optional[AppealPrompt] = (
            self._shared_prompt_with_call_context(
                prompt,
                patient_context,
                pubmed_context,
                plan_context,
                ml_citations_context,
            )
            if isinstance(prompt, AppealPrompt)
            else None
        )
        for system_prompt in system_prompts:
            messages: List[dict[str, Any]] = []
            if history:
                messages.extend(history)
            if shared is None:
                messages.append(
                    {
                        "role": "user",
                        "content": f"{context_extra}\n\n User prompt: {prompt}",
                    }
                )
            messages = ensure_message_alternation(messages)
            cleaned_messages: List[dict[str, Any]] = [
                {"role": m.get("role"), "content": m.get("content")} for m in messages
            ]
            if shared is not None:
                # The shared layout: one text block per section, cache
                # breakpoints after the denial (boundary A) and after the
                # gathered evidence (boundary B), and the shared system
                # prompt cached with them (it precedes both).
                cleaned_messages.append(
                    {"role": "user", "content": shared.anthropic_content_blocks()}
                )
            body: dict[str, Any] = {
                "model": self.model,
                "max_tokens": self.MAX_OUTPUT_TOKENS,
                "system": system_prompt,
                "messages": cleaned_messages,
            }
            # Claude 4.7+ deployments (Fable 5 among them) reject the field
            # outright rather than clamping it, so it has to be left out. A
            # deployment name we can't recognize is handled at runtime by the
            # rejection retry below.
            #
            # Re-read per prompt rather than once per call: parallel_infer
            # fans out concurrently, so a sibling leg may have recorded the
            # rejection since this call started, and picking that up here
            # skips a wasted 400. It cannot close the window entirely --
            # legs that start together both send the field once, and after
            # their retries post identical bodies. That costs one duplicate
            # premium call per system prompt, once per unrecognized
            # deployment per process; every later appeal takes the
            # single-leg path in parallel_infer. Closing it fully would need
            # a pre-flight probe on every deployment or cross-leg locking on
            # the request path, which costs more than the duplicate it saves.
            send_temperature = self._supports_custom_temperature(self.model)
            if send_temperature:
                body["temperature"] = temperature
            attempt_timeout = timeout if timeout is not None else self._timeout
            started = time.monotonic()
            try:
                result = await self._messages_request(
                    url,
                    headers,
                    body,
                    timeout=attempt_timeout,
                    note_failures=not raise_http_errors,
                    transport_failures=transport_failures,
                )
            except aiohttp.ClientResponseError as e:
                if send_temperature and _http_error_indicates_unsupported_temperature(
                    e.status, _error_body_of(e)
                ):
                    # A sampling-free Claude behind a deployment name the
                    # name-based check couldn't recognize. Remember it so later
                    # calls skip the field, and retry this one without it.
                    logger.warning(
                        f"Model {self.model} at {self.api_base} rejected "
                        f"'temperature'; retrying without it and omitting it "
                        f"for this deployment from now on."
                    )
                    self._temperature_unsupported_models.add(self.model)
                    # Fresh dict rather than popping in place: the sent body may
                    # still be referenced elsewhere (e.g. captured by tests).
                    body = {k: v for k, v in body.items() if k != "temperature"}
                    # The retry shares the first attempt's budget rather than
                    # starting a fresh one, so a slow rejection can't let one
                    # _do_infer call run for twice the caller's timeout.
                    retry_timeout = None
                    if attempt_timeout is not None:
                        retry_timeout = attempt_timeout - (time.monotonic() - started)
                        if retry_timeout <= 0:
                            logger.warning(
                                f"No budget left to retry {self.model} without "
                                f"'temperature' after a {attempt_timeout:.0f}s "
                                f"attempt."
                            )
                            return None
                    result = await self._messages_request(
                        url,
                        headers,
                        body,
                        timeout=retry_timeout,
                        note_failures=not raise_http_errors,
                        transport_failures=transport_failures,
                    )
                else:
                    raise
            if result and result[0]:
                return result
            if self._local_skip(self.api_base, self.model) is not None:
                # Filed as gone or refused by this attempt: the remaining
                # system prompts would only be refused the same way.
                break
        if raise_on_unavailable and transport_failures:
            raise _unavailable_from(transport_failures)
        return None

    async def _messages_request(
        self,
        url: str,
        headers: dict,
        body: dict,
        timeout: Optional[float] = None,
        note_failures: bool = True,
        transport_failures: Optional[List[str]] = None,
        keys_tried: Optional[set] = None,
    ) -> Optional[Tuple[Optional[str], Optional[List[str]]]]:
        """POST a single Messages API request (honoring ``timeout`` /
        ``self._timeout``) and parse the response. ``raise_for_status``
        surfaces HTTP errors as ``aiohttp.ClientResponseError`` so 429s reach
        the shared back-off.

        The request carries ``self.token`` as its key. One refused for a
        rate limit or quota while a fallback key is configured is sent
        again with that key, within the same budget, before anything is
        filed (``_key_after_refusal``); ``keys_tried`` carries the keys the
        call has sent across those retries.

        Keeps the shared transport's bookkeeping too: a transport-failure
        strike (``note_failures``, off for probes) and the refusals of
        ``_note_http_refusal`` (a retired model, a refused key, a credit
        refusal). Without them the provider never entered a cooldown. A
        retired model or a prompt too long for the context window returns
        None, as on the shared transport, except to a probe.
        ``_messages_post`` records the call metrics.
        """
        effective_timeout = timeout if timeout is not None else self._timeout
        key = self.token
        headers = {**headers, "x-api-key": key or ""}
        started = time.monotonic()
        try:
            return await self._messages_post(
                url,
                headers,
                body,
                effective_timeout,
                transport_failures,
                note_failures=note_failures,
            )
        except aiohttp.ClientResponseError as e:
            body_text = _error_body_of(e)
            if _http_error_indicates_unsupported_temperature(e.status, body_text):
                # _do_infer retries without the field; nothing to file.
                raise
            if keys_tried is None:
                keys_tried = set()
            if (
                self._key_after_refusal(
                    key, self.api_base, self.model, e, body_text, keys_tried
                )
                is not None
            ):
                # As on the shared transport: the fallback key gets the same
                # request before the refusal is filed. The retry shares the
                # first attempt's budget rather than starting a fresh one.
                retry_timeout = effective_timeout
                if retry_timeout is not None:
                    retry_timeout -= time.monotonic() - started
                    if retry_timeout <= 0:
                        logger.warning(
                            f"No budget left to retry {self.model} with the "
                            f"{self._key_ring.position(self.token)} after a "
                            f"{effective_timeout:.0f}s attempt."
                        )
                        if transport_failures is not None:
                            transport_failures.append(
                                f"{self.model} via {self.api_base}: timed out"
                            )
                        return None
                return await self._messages_request(
                    url,
                    headers,
                    body,
                    timeout=retry_timeout,
                    note_failures=note_failures,
                    transport_failures=transport_failures,
                    keys_tried=keys_tried,
                )
            if _http_error_indicates_context_overflow(e.status, body_text):
                # As on the shared transport (__infer): the prompt outran the
                # model's context window, a per-request condition rather
                # than a broken deployment. One WARNING, then None so the caller
                # moves on; a probe still gets the raw error.
                logger.warning(
                    f"{self}: prompt exceeds {self.model}'s context window at "
                    f"{self.api_base} -- {provider_body_for_log(body_text)}"
                )
                if not note_failures:
                    raise
                if transport_failures is not None:
                    # Reached: NoAnswerText to a caller that asked, as on the
                    # shared transport.
                    transport_failures.append(
                        _EmptyAnswerNote(
                            f"{self.model} via {self.api_base}: prompt exceeds "
                            f"the context window"
                        )
                    )
                return None
            filed = self._note_http_refusal(
                self.api_base, self.model, e.status, body_text, probe=not note_failures
            )
            if filed == "missing_model" and note_failures:
                if transport_failures is not None:
                    transport_failures.append(f"{self.model}: not served here")
                return None
            if not filed and not _http_status_is_expected(e.status):
                # As the shared transport does for an error it cannot classify.
                logger.warning(
                    f"HTTP {e.status} error from {self.api_base} for model "
                    f"{self.model}. Body: {provider_body_for_log(body_text)}"
                )
            raise
        except MODEL_TRANSPORT_ERRORS as e:
            if note_failures:
                self._note_transport_failure(
                    self.api_base,
                    self.model,
                    describe_model_error(e),
                    connect_failed=_connect_failed(e),
                )
            raise

    async def _messages_post(
        self,
        url: str,
        headers: dict,
        body: dict,
        effective_timeout: Optional[float],
        transport_failures: Optional[List[str]] = None,
        note_failures: bool = True,
    ) -> Optional[Tuple[Optional[str], Optional[List[str]]]]:
        """The request itself and its fhi_ml_* call metrics; None on a
        timeout, which is added to ``transport_failures`` when given and,
        unless ``note_failures`` is off (probes), strikes the endpoint as the
        shared transport would."""

        async def _post() -> Optional[Tuple[Optional[str], Optional[List[str]]]]:
            # Same rationale as RemoteOpenLike.__infer: fail fast on
            # unreachable hosts, let aiohttp clean up on budget expiry, no
            # sock_read for non-streaming completions.
            client_timeout = aiohttp.ClientTimeout(
                total=effective_timeout,
                sock_connect=_env_float("FHI_ML_SOCK_CONNECT", 10.0),
            )
            # As on the shared transport: a call sent while the provider is
            # paused for credit is a probe, and a 2xx to it lifts the pause.
            paused_at_send = self._credit_paused()
            async with aiohttp.ClientSession(timeout=client_timeout) as session:
                async with session.post(url, headers=headers, json=body) as response:
                    self._note_answered(self.api_base, self.model)
                    response_body = await _read_error_body(response)
                    try:
                        response.raise_for_status()
                        self._note_served(self.api_base, self.model)
                        self._key_ring.note_served(headers.get("x-api-key"))
                    except aiohttp.ClientResponseError as e:
                        # Carry the body alongside the reason phrase (never
                        # over it) so _do_infer can classify a rejection.
                        _attach_error_body(e, response_body)
                        raise
                    json_result = await response.json()
                    if paused_at_send:
                        self._lift_credit_pause(self.model)
            self._record_usage(metric_model, json_result)
            return self._parse_messages_response(json_result, transport_failures)

        # This transport bypasses RemoteOpenLike.__timeout_infer, so it feeds
        # the fhi_ml_* series itself: without this the priciest external
        # backend was a blind spot in the per-backend failure-rate alerts.
        metric_model, leg, endpoint = self._metric_identity(self.api_base)
        started = time.monotonic()

        def _count(outcome: str) -> None:
            record_ml_call(
                metric_model,
                outcome,
                time.monotonic() - started,
                leg=leg,
                endpoint=endpoint,
            )

        try:
            if effective_timeout is not None:
                try:
                    async with async_timeout(effective_timeout):
                        result = await _post()
                except asyncio.TimeoutError as e:
                    if isinstance(e, aiohttp.ClientError):
                        # aiohttp's ConnectionTimeoutError (sock_connect; no
                        # read timeout is set): the host was never reached,
                        # not slow. Handled below and in _messages_request as
                        # a transport error (transport_error, outcome none, a
                        # connect_failed strike), as on the shared transport.
                        raise
                    logger.warning(
                        f"Timed out querying {self} after {effective_timeout:.0f}s"
                    )
                    _count("timeout")
                    no_answer = (
                        f"{self.model}: no answer within {effective_timeout:.0f}s"
                    )
                    if transport_failures is not None:
                        transport_failures.append(no_answer)
                    # For a probe: nothing answered the socket, which is not a
                    # malformed response (see _PROBE_OBSERVATIONS).
                    _note_probe_transport_error(no_answer)
                    # Without a strike, an endpoint that keeps timing out
                    # never cooled down and every call waited out its budget.
                    if note_failures:
                        self._note_budget_timeout(
                            self.api_base, self.model, effective_timeout
                        )
                    return None
            else:
                result = await _post()
        except asyncio.CancelledError:
            _count("cancelled")
            raise
        except aiohttp.ContentTypeError:
            record_ml_failure(metric_model, "bad_body", leg=leg, endpoint=endpoint)
            _count("error")
            raise
        except aiohttp.ClientResponseError as e:
            # Filed under "missing_model" when the deployment is gone and
            # "context_overflow" when the prompt is too long, as the shared
            # transport files them, so neither is hidden among bad requests.
            error_body = _error_body_of(e)
            if _http_error_indicates_retired_model(e.status, error_body):
                reason = "missing_model"
            elif _http_error_indicates_context_overflow(e.status, error_body):
                reason = "context_overflow"
            else:
                reason = "http_error"
            record_ml_failure(metric_model, reason, leg=leg, endpoint=endpoint)
            _count("error")
            raise
        except MODEL_TRANSPORT_ERRORS:
            record_ml_failure(
                metric_model, "transport_error", leg=leg, endpoint=endpoint
            )
            # "none", as the shared transport counts a call that could not
            # reach its endpoint (__infer returns None for it).
            _count("none")
            raise
        except Exception:
            record_ml_failure(
                metric_model, "unexpected_error", leg=leg, endpoint=endpoint
            )
            _count("error")
            raise
        _count("ok" if result and result[0] else "none")
        return result

    def _parse_messages_response(
        self, json_result: dict, transport_failures: Optional[List[str]] = None
    ) -> Optional[Tuple[Optional[str], Optional[List[str]]]]:
        """Extract text from a Messages API response by concatenating its
        ``text`` content blocks, then apply the same validity check and
        reasoning-answer extraction as the OpenAI path. A 2xx with no text is
        logged, counted and noted in ``transport_failures`` as the shared
        transport does it."""
        blocks = json_result.get("content") or []
        if json_result.get("stop_reason") == "max_tokens":
            # The letter is cut off mid-sentence but still reads as valid text,
            # so nothing downstream would notice. Most likely on a deployment
            # whose thinking cannot be turned off (Claude 5 family): thinking
            # tokens are drawn from the same MAX_OUTPUT_TOKENS budget.
            logger.warning(
                f"{self.model} hit its {self.MAX_OUTPUT_TOKENS}-token output "
                f"budget; the response is truncated."
            )
        text = "".join(
            block["text"]
            for block in blocks
            if isinstance(block, dict)
            and block.get("type") == "text"
            and isinstance(block.get("text"), str)
        )
        if not text.strip():
            # A provider-side failure worth seeing, as on the shared
            # transport: at DEBUG, a deployment that answered every call
            # empty was asked on every call, silently. Whitespace is no text
            # here too, as it is on the shared transport.
            logger.warning(
                f"{self}: {self.model} via {self.api_base} returned no text "
                f"content (stop_reason={json_result.get('stop_reason')!r})"
            )
            # Content blocks with no text in them answered nothing; a body
            # with no content list is not in Messages format at all (as a
            # body with no "choices" is on the shared transport).
            answered = isinstance(json_result.get("content"), list)
            metric_model, leg, endpoint = self._metric_identity(self.api_base)
            record_ml_failure(
                metric_model,
                "no_text" if answered else "bad_body",
                leg=leg,
                endpoint=endpoint,
            )
            if transport_failures is not None:
                note = f"{self.model} via {self.api_base}: " + (
                    "no text" if answered else "no content"
                )
                transport_failures.append(_EmptyAnswerNote(note) if answered else note)
            return None
        if not LLMResponseUtils.is_valid_text(text):
            logger.error(f"Received non-text response from {self.model}")
            return None
        if LLMResponseUtils.is_well_formatted_for_reasoning(text):
            extracted = LLMResponseUtils.extract_answer(text)
            if extracted:
                text = extracted.strip()
        return (text, [])


def _env_flag(name: str, default: bool) -> bool:
    """A yes/no setting read with get_env_variable: "0", "false", "no" or
    "off" (any case) is no, any other value yes, and ``default`` when unset
    or blank."""
    raw = get_env_variable(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() not in ("0", "false", "no", "off")


class OpenRouter(RateLimitedRemoteOpenLike):
    """OpenRouter (openrouter.ai), one OpenAI-compatible API in front of many
    hosted models. Registers each model as ``openrouter/<OpenRouter id>``.

    External like every hosted backend: appeals reach it only as the backup
    tier, with the person's external-models consent. A request carries
    patient and plan details, and OpenRouter hands it to whichever upstream
    provider serves the model, so every request asks OpenRouter to route
    only to providers that do not collect the data it is sent
    (``provider.data_collection: "deny"``) and, unless
    ``OPENROUTER_REQUIRE_ZDR`` is turned off, only to zero-data-retention
    endpoints (``provider.zdr``). A model with no such endpoint then fails
    (HTTP 404/503) rather than going somewhere that keeps the text.

    Environment variables:
    - OPENROUTER_API_KEY (required), and optionally
      SECONDARY_OPENROUTER_API_KEY (see api_keys_from_env)
    - OPENROUTER_MODELS: comma-separated OpenRouter model ids, replacing
      DEFAULT_MODELS
    - OPENROUTER_REQUIRE_ZDR: default on
    """

    API_BASE: ClassVar[str] = "https://openrouter.ai/api/v1"
    API_KEY_ENV: ClassVar[str] = "OPENROUTER_API_KEY"
    MODELS_ENV: ClassVar[str] = "OPENROUTER_MODELS"
    ZDR_ENV: ClassVar[str] = "OPENROUTER_REQUIRE_ZDR"
    NAME_PREFIX: ClassVar[str] = "openrouter"
    PROVIDER_LABEL: ClassVar[str] = "OpenRouter"
    SPEND_PROVIDER: ClassVar[Optional[str]] = spend.OPENROUTER
    # The models OpenRouter lists run to 1M tokens; 200k, like Anthropic's,
    # keeps the shed ladder's arithmetic in the range it was tuned for.
    MAX_LEN: ClassVar[int] = 200000
    # Attribution headers (openrouter.ai/docs: HTTP-Referer and
    # X-OpenRouter-Title). They name the site, never the request.
    ATTRIBUTION_HEADERS: ClassVar[dict[str, str]] = {
        "HTTP-Referer": "https://www.fighthealthinsurance.com",
        "X-OpenRouter-Title": "Fight Health Insurance",
    }
    # Ordered cheapest -> most expensive: (OpenRouter id, cost, tier). Both
    # had zero-data-retention endpoints in OpenRouter's catalog on
    # 2026-11-06 (GET /api/v1/models?zdr=true). Tiers below "frontier" on
    # purpose: OpenRouter is a backup to the providers already in the
    # external fan-out (MLRouter.best_external_models), not a replacement.
    DEFAULT_MODELS: ClassVar[List[Tuple[str, int, str]]] = [
        ("google/gemini-3.8-flash", 45, "speed"),
        ("anthropic/claude-sonnet-5.5", 90, "quality"),
    ]

    _rate_limiters: ClassVar[dict[str, RateLimiter]] = {}
    _rate_limiter_lock: ClassVar[threading.Lock] = threading.Lock()

    def __init__(self, model: str, dual_mode: bool = False):
        token = get_env_variable(self.API_KEY_ENV)
        if token is None or len(token) < 1:
            raise EnvironmentError(
                f"No API key found for OpenRouter. Set {self.API_KEY_ENV} in "
                f"{_SETTING_SOURCES}."
            )
        super().__init__(
            self.API_BASE,
            api_keys_from_env(self.API_KEY_ENV),
            model=model,
            dual_mode=dual_mode,
            max_len=self.MAX_LEN,
        )
        self._ensure_rate_limiter(model)

    @property
    def supports_system(self):
        return True

    @property
    def external(self):
        return True

    @classmethod
    def require_zdr(cls) -> bool:
        return _env_flag(cls.ZDR_ENV, True)

    @classmethod
    def provider_preferences(cls) -> dict[str, Any]:
        """OpenRouter's provider routing preferences for every request."""
        preferences: dict[str, Any] = {"data_collection": "deny"}
        if cls.require_zdr():
            preferences["zdr"] = True
        return preferences

    def _request_extras(self, model: str) -> dict[str, Any]:
        return {"provider": self.provider_preferences()}

    def _request_headers(self) -> dict[str, str]:
        return dict(self.ATTRIBUTION_HEADERS)

    @classmethod
    def _configured_models(cls) -> List[Tuple[str, int, str]]:
        return configured_model_list(cls.MODELS_ENV, cls.DEFAULT_MODELS, cls.__name__)

    def get_tier(self) -> str:
        for model, _cost, tier in self._configured_models():
            if model == self.model:
                return tier
        return "unknown"

    @classmethod
    def config_status(cls) -> Tuple[str, Optional[str]]:
        return cls._classify_env_keys(cls.API_KEY_ENV)

    @classmethod
    def model_catalog(cls) -> List[ModelDescription]:
        return [
            ModelDescription(
                cost=cost,
                name=f"{cls.NAME_PREFIX}/{model}",
                internal_name=model,
            )
            for model, cost, _tier in cls._configured_models()
        ]

    @classmethod
    def models(cls) -> List[ModelDescription]:
        """The configured models; empty while OPENROUTER_API_KEY is unset."""
        if not get_env_variable(cls.API_KEY_ENV):
            logger.debug(f"{cls.__name__}.models: {cls.API_KEY_ENV} not set, skipping")
            return []
        return cls.model_catalog()

    def _configured_and_not_limited(self) -> bool:
        """Key set and not backing off after a 429. In memory only."""
        if not get_env_variable(self.API_KEY_ENV):
            return False
        return self.rate_limiter.can_request()


class OpenRouterWebSearch(OpenRouter):
    """OpenRouter's web search, for context only: a cheap model with the
    ``openrouter:web_search`` server tool, asked about a denial's treatment
    and condition, whose answer is thrown away and whose ``url_citation``
    annotations (the pages the search found, as WebCitation) are kept.
    ml/web_search_context.py judges those before any reaches a letter.

    Context-only (never drafts, never chats), so it sits outside every
    general pool, like Perplexity. Registered when OPENROUTER_API_KEY is set
    and OPENROUTER_WEB_SEARCH_ENABLED is not turned off.

    Environment variables (besides OpenRouter's):
    - OPENROUTER_WEB_SEARCH_ENABLED: default on
    - OPENROUTER_WEB_SEARCH_MODEL: the model that runs the search
    - OPENROUTER_WEB_SEARCH_ENGINE: OpenRouter's engine (auto when unset)
    - OPENROUTER_WEB_SEARCH_MAX_RESULTS: 1-25, default 5
    """

    ENABLED_ENV: ClassVar[str] = "OPENROUTER_WEB_SEARCH_ENABLED"
    MODEL_ENV: ClassVar[str] = "OPENROUTER_WEB_SEARCH_MODEL"
    ENGINE_ENV: ClassVar[str] = "OPENROUTER_WEB_SEARCH_ENGINE"
    MAX_RESULTS_ENV: ClassVar[str] = "OPENROUTER_WEB_SEARCH_MAX_RESULTS"
    # Cheap, with a zero-data-retention endpoint (2026-11-06); it only has
    # to phrase the search and name what it found.
    DEFAULT_MODEL: ClassVar[str] = "anthropic/claude-haiku-5.5"
    NAME: ClassVar[str] = "openrouter-web-search"
    DEFAULT_MAX_RESULTS: ClassVar[int] = 5
    # Its answer is discarded, so it needs few words; the search results
    # come back as annotations whatever it writes.
    MAX_TOKENS: ClassVar[int] = 1024
    # Separate rate-limit state from the drafting models'.
    _rate_limiters: ClassVar[dict[str, RateLimiter]] = {}
    _rate_limiter_lock: ClassVar[threading.Lock] = threading.Lock()

    @property
    def context_only(self):
        return True

    def quality(self) -> int:
        return 80

    @classmethod
    def enabled(cls) -> bool:
        return _env_flag(cls.ENABLED_ENV, True)

    @classmethod
    def search_model(cls) -> str:
        configured = get_env_variable(cls.MODEL_ENV)
        return (configured or "").strip() or cls.DEFAULT_MODEL

    @classmethod
    def max_results(cls) -> int:
        raw = get_env_variable(cls.MAX_RESULTS_ENV)
        try:
            value = int((raw or "").strip())
        except ValueError:
            return cls.DEFAULT_MAX_RESULTS
        return min(max(value, 1), 25)

    @classmethod
    def web_search_tool(cls) -> dict[str, Any]:
        parameters: dict[str, Any] = {"max_results": cls.max_results()}
        engine = (get_env_variable(cls.ENGINE_ENV) or "").strip()
        if engine:
            parameters["engine"] = engine
        return {"type": "openrouter:web_search", "parameters": parameters}

    def get_tier(self) -> str:
        return "speed"

    def _request_extras(self, model: str) -> dict[str, Any]:
        return {
            **super()._request_extras(model),
            "tools": [self.web_search_tool()],
            "max_tokens": self.MAX_TOKENS,
        }

    @classmethod
    def model_catalog(cls) -> List[ModelDescription]:
        return [
            ModelDescription(cost=20, name=cls.NAME, internal_name=cls.search_model())
        ]

    @classmethod
    def models(cls) -> List[ModelDescription]:
        if not get_env_variable(cls.API_KEY_ENV) or not cls.enabled():
            return []
        return cls.model_catalog()

    async def web_search(
        self, question: str, timeout: Optional[float] = None
    ) -> List[WebCitation]:
        """The pages a web search for ``question`` found, or [] when the
        call failed or found none. Never raises (cancellation aside). The
        model's own words are dropped: only the search engine's results,
        each a real URL, are returned."""
        try:
            result = await self._infer(
                system_prompts=[
                    "You search the web for a service that helps patients "
                    "appeal health insurance denials. Search for clinical "
                    "guidelines, coverage policies and published evidence "
                    "about the treatment you are asked about. Answer in one "
                    "or two sentences; the sources you find matter, not your "
                    "answer."
                ],
                prompt=question,
                temperature=0.2,
                timeout=timeout,
            )
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.debug(f"{self}: web search failed ({type(e).__name__})")
            return []
        if not result:
            return []
        _text, citations = result
        return [c for c in (citations or []) if isinstance(c, WebCitation)]


class OpenRouterArena(OpenRouter):
    """Hosted models reached through OpenRouter for the Appeal Arena only,
    registered as ``openrouter-arena/<OpenRouter id>``.

    Synthetic-only, like LunaRoute: the models are registered by name outside
    every general pool (``chat_models``), and chat refuses them even if the
    roster names one, so they only ever see the arena's model-written cases
    (CHOOSER_FORCE_MODEL seats them). Requests carry OpenRouter's usual
    provider preferences (no data collection, zero data retention unless
    OPENROUTER_REQUIRE_ZDR is off); GPT-6.1 Sol had a ZDR endpoint on
    2026-11-11. Claude is called directly instead: AnthropicArena.

    Needs OPENROUTER_API_KEY, as OpenRouter does.
    """

    NAME_PREFIX: ClassVar[str] = "openrouter-arena"
    PROVIDER_LABEL: ClassVar[str] = "OpenRouter (Appeal Arena)"
    # Friendly name -> OpenRouter model id. GPT-6.1 Sol ($2/$10 per million
    # tokens in/out), OpenAI's "high-end model, positioned below the
    # flagship", rather than the flagship itself (GPT-6 Astra), which costs
    # several times as much (OpenRouter's catalog, 2026-11-11).
    ARENA_MODELS: ClassVar[dict[str, str]] = {
        "openrouter-arena/openai/gpt-6.1-sol": "openai/gpt-6.1-sol",
    }
    # Separate rate-limit state from the general OpenRouter models'.
    _rate_limiters: ClassVar[dict[str, RateLimiter]] = {}
    _rate_limiter_lock: ClassVar[threading.Lock] = threading.Lock()

    @property
    def synthetic_only(self):
        return True

    def get_tier(self) -> str:
        return "frontier"

    @classmethod
    def model_catalog(cls) -> List[ModelDescription]:
        """None in the general pools; see chat_models."""
        return []

    @classmethod
    def models(cls) -> List[ModelDescription]:
        return []

    @classmethod
    def chat_models(cls) -> List[ModelDescription]:
        return [
            ModelDescription(cost=0, name=name, internal_name=model_id)
            for name, model_id in cls.ARENA_MODELS.items()
        ]


candidate_model_backends: list[type[RemoteModel]] = all_concrete_subclasses(RemoteModel)  # type: ignore[type-abstract]
