"""Sentry ``before_send`` / ``before_send_transaction`` hooks.

These live here rather than in ``asgi.py`` so tests can import them. The
obstacle is not the ``if should_enable_sentry(...)`` block -- the filters
reference nothing from it -- but ``asgi.py``'s module-level side effects:
importing it runs ``os.environ.setdefault`` for the settings module, builds
the ASGI application, and constructs the ``ProtocolTypeRouter``.

Keep this module Django-free at import time. ``asgi.py`` imports it inside
the Sentry block, after Django is configured, but a stray ``from django.conf
import settings`` here would still be a boot hazard if that ever moves.

**Nothing in this module may raise.** sentry-sdk wraps both hooks in
``capture_internal_exceptions()``, so an exception here does not surface
anywhere -- it silently DISCARDS the event. A malformed payload would
therefore stop real errors from reaching Sentry with no signal at all. Every
field is treated as untrusted shape, not just untrusted content: check types
before traversing, and coerce to text with :func:`as_text` before matching.

**What does NOT belong here: unrouted-404 suppression.** Django answers
``Http404`` (and its ``Resolver404`` subclass) itself, without sending
``got_request_exception`` -- the only exception signal ``DjangoIntegration``
hooks -- so scanner probes never arrive as error events in the first place.
Suppressing them belongs in ``sentry_sdk.init(ignore_errors=...)``, which
matches the real exception class rather than a serialized type string. The
noise those probes *do* generate is one transaction per novel path, handled
by :func:`before_send_transaction_filter`.
"""

import re
from typing import Any, Dict, List, Sequence, Set, Tuple
from urllib.parse import parse_qs, quote, quote_plus, urlsplit

# Ray client connection failures are transient infrastructure noise: Ray
# reconnects on its own, so there is nothing to action in Sentry. They are
# still logged locally. (Ray's *logger names* are suppressed upstream via
# sentry_sdk.integrations.logging.ignore_logger in asgi.py; what remains here
# is the gRPC failure text, which arrives under other loggers.)
RAY_MESSAGE_MARKERS = (
    ("Logstream proxy failed to connect", "Ray logstream proxy connection failed"),
    ("Unrecoverable error in data channel", "Ray data channel error"),
)

# gRPC's channel-state watcher runs on a thread of its own and races Ray's
# client teardown: when the channel closes first, cygrpc raises
# ValueError("Cannot monitor channel state: Channel closed!") out of that
# thread, unhandled. Same class as RAY_MESSAGE_MARKERS above -- Ray reconnects
# and there is nothing to action -- but it arrives under the "threading"
# mechanism with no Ray logger name, so neither ignore_logger nor the markers
# above can see it. Narrow on purpose: paired with the ValueError type, this
# string is grpc's own and appears nowhere in this codebase.
GRPC_CHANNEL_WATCHER_MARKER = "Cannot monitor channel state"

# uvloop refuses to close a loop that is still running, which is precisely
# what asyncio's Runner attempts while unwinding a SIGTERM -- the event
# carries a chained SystemExit: 15. A pod being told to stop (deploy,
# scale-down, node drain) is routine, and this artifact of the shutdown path
# says nothing about why it stopped.
#
# Dropped ONLY when the whole event is a SIGTERM shutdown: a SystemExit whose
# code is 15, and nothing beside it but the runner's own teardown
# RuntimeErrors. On its own the message means code called close() on a
# running loop, which is a bug; a failed exit (SystemExit: 1) is not a routine
# stop; and a real crash that chains into the teardown (a KeyError, or an
# application RuntimeError, then the SIGTERM) must keep its root cause, so
# anything else keeps the whole event (review). More than one RuntimeError is
# admitted because the runner's unwinding raises more than one: the
# production event this filter exists for carried two beside its SystemExit.
EVENT_LOOP_SHUTDOWN_MARKER = "Cannot close a running event loop"
SIGTERM_EXIT_CODE = "15"
SHUTDOWN_RUNTIME_ERROR_MARKERS = (
    EVENT_LOOP_SHUTDOWN_MARKER,
    # asyncio's "Event loop stopped before Future completed."
    "Event loop stopped",
)

# Channels raises this for a websocket path that matches no route. It escapes
# the ASGI app, uvicorn logs it at ERROR with exc_info, and the default
# LoggingIntegration turns that into an event -- one new issue per probe path,
# with the client-supplied path embedded in the message. Same background-noise
# class as an HTTP scanner probe, and the same reasoning applies: a websocket
# route regression must be caught by the connection-failure rate, not by
# waiting for a scanner-shaped error to look different.
UNROUTED_WEBSOCKET_MARKER = "No route found for path"

# sentry-sdk's DjangoIntegration names a transaction after the matched route
# pattern (source "route"). It falls back to the raw, client-controlled
# request path with source "url" only when URL resolution failed -- so this
# value is exactly "this request matched nothing".
UNROUTED_TRANSACTION_SOURCE = "url"


# Code whose local variables can hold a denial letter an AI assistant sent:
# the MCP SDK (the request body), the MCP server (tool arguments) and the
# assistant handoff (the letter, before it is sealed and after it is opened).
# An error event whose stack passes through one of these keeps its stack
# trace but loses the variables of every frame (see
# strip_local_variables_near_assistant_text).
ASSISTANT_TEXT_MODULES = (
    "mcp",
    "fighthealthinsurance.mcp_server",
    "fighthealthinsurance.assistant_handoff",
    "fighthealthinsurance.assistant_handoff_views",
    "fighthealthinsurance.assistant_terms_views",
    "fighthealthinsurance.assistant_continue",
    "fighthealthinsurance.assistant_drafts",
    "fighthealthinsurance.assistant_draft_tools",
)


# The staff letter review (letter_review.py). Its pages carry each reader's
# blind verdict and note, and the letter's text: in the item page's template
# context, which the Django integration copies onto a template.render span;
# in the saving POST, attached as request data; and in the variables of any
# frame that raises. Both readers can read Sentry, so the review would stop
# being blind there. Its transactions are dropped whole, and an error event
# from it keeps its stack but loses the request body and every frame's
# variables. Matched on the transaction name (the route, "/timbit/help/
# letter_review/{packet_id}/...") or the request URL's path.
LETTER_REVIEW_PATH_PREFIX = "/timbit/help/letter_review/"

# The pages where people share plan documents, or tick a box to share a copy
# of what they upload: their posts carry an email, plan details and files.
# An error event from one keeps its stack but loses the request body and
# every frame's variables, as a letter review event does. Matched on the
# request URL's path.
SHARING_FORM_PATHS = (
    "/share-plan-documents",
    "/understand-policy",
    "/v0/combined_collected_view",
)


# The delete-my-data confirmation link (views.send_delete_confirmation_email)
# carries the person's email and their deletion token in its query string.
# Events from that page lose both values wherever the event carries them.
CONFIRM_DELETE_PATH = "/confirm-delete"
CONFIRM_DELETE_KEYS = ("email", "token")
FILTERED = "[Filtered]"


# sentry's logentry/Message interface renders text into "formatted" and keeps
# the pre-substitution template in "message". Everything else it carries --
# "params" above all -- is metadata, not message text.
MESSAGE_TEXT_KEYS = ("formatted", "message")


def as_text(value: Any) -> str:
    """The *message text* of a payload field, for substring matching.

    Deliberately narrow. Stringifying the whole object and matching that
    would drop a legitimate error whose metadata merely quotes a marker --
    ``{"message": "Failed to process %s", "params": ["Logstream proxy failed
    to connect"]}`` is an application failure, not Ray noise, and so is any
    event that happens to carry a marker in a dict *key*. Dropping is the
    destructive outcome, so matching here stays as narrow as the rest of this
    module: only the rendered text, never params or other metadata.

    ``"marker" in value`` cannot be used directly either: it raises
    ``TypeError`` on a non-iterable (an int message) and silently tests
    *keys* on a dict.

    Invoking no user-supplied code -- no ``__str__``, ``__bool__`` or
    ``__len__`` -- is what makes this unable to raise, which the module
    docstring explains is mandatory. That is a stronger guarantee than
    catching the raise after the fact.
    """
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        try:
            for key in MESSAGE_TEXT_KEYS:
                candidate = value.get(key)
                if isinstance(candidate, str):
                    return candidate
        except Exception:  # pragma: no cover - an exotic dict subclass
            return ""
    return ""


def raw_exception_entries(event: Any) -> Sequence[Any]:
    """The event's ``exception.values`` as sent, unfiltered, or empty when
    any level above the entries is malformed (see ``exception_values``)."""
    if not isinstance(event, dict):
        return []
    exception = event.get("exception")
    if not isinstance(exception, dict):
        return []
    values = exception.get("values")
    if not isinstance(values, (list, tuple)):
        return []
    return values


def exception_values(event: Any) -> List[Dict[str, Any]]:
    """The event's exception entries, defensively.

    ``event.get("exception", {})`` is not enough at any level. The key can be
    present with a ``None`` value (``None.get`` raises); ``exception`` can be
    a truthy non-dict -- serialization can substitute a scrubbed string --
    where ``str.get`` raises; ``values`` can be a non-iterable, where the
    comprehension raises; and an individual entry can be a scrubbed string,
    where ``str.get`` raises again. Each of those would discard the event
    rather than surface, so every level is type-checked and a malformed
    payload yields "no exceptions found", which keeps the event.
    """
    return [value for value in raw_exception_entries(event) if isinstance(value, dict)]


def is_sigterm_teardown(exc: dict) -> bool:
    """True for one link of a SIGTERM shutdown's exception chain."""
    exc_type = exc.get("type")
    exc_value = as_text(exc.get("value"))
    if exc_type == "SystemExit":
        return exc_value.strip() == SIGTERM_EXIT_CODE
    if exc_type == "RuntimeError":
        return any(marker in exc_value for marker in SHUTDOWN_RUNTIME_ERROR_MARKERS)
    return False


def _frames(event: dict) -> List[Dict[str, Any]]:
    """Every stack frame in an event: each exception's and each thread's,
    defensively, the way exception_values reads the entries."""
    frames: List[Dict[str, Any]] = []
    holders: List[Any] = list(raw_exception_entries(event))
    threads = event.get("threads")
    if isinstance(threads, dict) and isinstance(threads.get("values"), (list, tuple)):
        holders += list(threads["values"])
    for holder in holders:
        if not isinstance(holder, dict):
            continue
        stacktrace = holder.get("stacktrace")
        if not isinstance(stacktrace, dict):
            continue
        found = stacktrace.get("frames")
        if isinstance(found, (list, tuple)):
            frames += [frame for frame in found if isinstance(frame, dict)]
    return frames


def _holds_assistant_text(frame: Dict[str, Any]) -> bool:
    module = frame.get("module")
    if not isinstance(module, str):
        return False
    return any(
        module == name or module.startswith(name + ".")
        for name in ASSISTANT_TEXT_MODULES
    )


def strip_local_variables_near_assistant_text(event: Any) -> Any:
    """Drop the local variables of every frame when any frame is in code
    that can hold an assistant's letter (ASSISTANT_TEXT_MODULES).

    Every frame, not only the matching ones: the letter is passed down the
    stack, into the database driver, the template engine or json, whose
    frames are named after their own modules. The frames themselves (file,
    function, line) stay, so the event is still worth reading. Never raises,
    like the rest of this module.
    """
    if not isinstance(event, dict):
        return event
    frames = _frames(event)
    if any(_holds_assistant_text(frame) for frame in frames):
        for frame in frames:
            frame.pop("vars", None)
    return event


def _url_path(url: Any) -> str:
    if not isinstance(url, str):
        return ""
    try:
        return urlsplit(url).path
    except ValueError:  # a malformed URL, e.g. an unbalanced IPv6 bracket
        return ""


def is_letter_review_event(event: Any) -> bool:
    """True when an event comes from a letter review page. Never raises."""
    if not isinstance(event, dict):
        return False
    name = event.get("transaction")
    if isinstance(name, str) and name.startswith(LETTER_REVIEW_PATH_PREFIX):
        return True
    request = event.get("request")
    if not isinstance(request, dict):
        return False
    return _url_path(request.get("url")).startswith(LETTER_REVIEW_PATH_PREFIX)


def strip_letter_review_details(event: Any) -> Any:
    """Drop the request body and every frame's variables from an error event
    raised on a letter review page (see LETTER_REVIEW_PATH_PREFIX). The stack
    itself stays. Never raises."""
    if not is_letter_review_event(event):
        return event
    request = event.get("request")
    if isinstance(request, dict):
        request.pop("data", None)
    for frame in _frames(event):
        frame.pop("vars", None)
    return event


def is_confirm_delete_event(event: Any) -> bool:
    """True when an event comes from the delete confirmation page. Never
    raises."""
    if not isinstance(event, dict):
        return False
    name = event.get("transaction")
    if isinstance(name, str) and _url_path(name).rstrip("/") == CONFIRM_DELETE_PATH:
        return True
    request = event.get("request")
    if not isinstance(request, dict):
        return False
    return _url_path(request.get("url")).rstrip("/") == CONFIRM_DELETE_PATH


def _came_from_confirm_delete(event: Any) -> bool:
    """True when the event's Referer is the delete confirmation link: the
    next page someone opens from it carries the email and token there.
    Never raises."""
    request = event.get("request") if isinstance(event, dict) else None
    headers = request.get("headers") if isinstance(request, dict) else None
    if not isinstance(headers, dict):
        return False
    return any(
        str(k).lower() == "referer" and _url_path(v).rstrip("/") == CONFIRM_DELETE_PATH
        for k, v in headers.items()
    )


def _confirm_delete_values(request: Dict[str, Any]) -> Set[str]:
    """The email and token the request carried, in each form a string in the
    event could hold them."""
    found: Set[Any] = set()  # untrusted shapes; only strings are used below
    queries = [request.get("query_string"), request.get("url")]
    headers = request.get("headers")
    if isinstance(headers, dict):
        queries += [v for k, v in headers.items() if str(k).lower() == "referer"]
    for query in queries:
        if not isinstance(query, str):
            continue
        query = urlsplit(query).query if "?" in query else query
        for key, values in parse_qs(query).items():
            if key in CONFIRM_DELETE_KEYS:
                found.update(values)
    data = request.get("data")
    if isinstance(data, dict):
        for key in CONFIRM_DELETE_KEYS:
            value = data.get(key)
            found.update(value if isinstance(value, list) else [value])
    forms: Set[str] = set()
    for value in found:
        # Shorter is no real address or token, and would match everywhere.
        if isinstance(value, str) and len(value.strip()) >= 3:
            value = value.strip()
            # parse_qs reads an unencoded "+" in an address as a space.
            for v in (value, value.replace(" ", "+")):
                forms.update({v, quote(v, safe=""), quote_plus(v), quote(v)})
    return forms


def _replace_values(node: Any, pattern: "re.Pattern[str]") -> Any:
    if isinstance(node, str):
        return pattern.sub(FILTERED, node)
    if isinstance(node, dict):
        for key in list(node):
            node[key] = _replace_values(node[key], pattern)
    elif isinstance(node, list):
        for i, item in enumerate(node):
            node[i] = _replace_values(item, pattern)
    return node


def strip_confirm_delete_details(event: Any) -> Any:
    """Remove the email and the deletion token from an event raised on, or a
    transaction for, the delete confirmation page (see CONFIRM_DELETE_PATH):
    the query string goes, and every other copy of either value in the event
    (the URL, the Referer header, the form body, breadcrumbs, the transaction
    name, spans) becomes "[Filtered]". An event that cannot be cleaned is
    dropped. An event from a page opened from that link has the values in
    its Referer: those go too, and the page's own URL and query stay. Never
    raises."""
    on_page = is_confirm_delete_event(event)
    if not on_page and not _came_from_confirm_delete(event):
        return event
    try:
        request = event.get("request")
        if not isinstance(request, dict):
            request = {}
        if on_page:
            values = _confirm_delete_values(request)
            request.pop("query_string", None)
            url = request.get("url")
            if isinstance(url, str):
                request["url"] = url.split("?", 1)[0]
        else:
            values = _confirm_delete_values({"headers": request.get("headers")})
        headers = request.get("headers")
        if isinstance(headers, dict):
            for key, value in headers.items():
                if str(key).lower() == "referer" and isinstance(value, str):
                    headers[key] = value.split("?", 1)[0]
        if values:
            pattern = re.compile(
                "|".join(re.escape(v) for v in sorted(values, key=len, reverse=True)),
                re.IGNORECASE,
            )
            _replace_values(event, pattern)
        return event
    except Exception:
        return None


def is_sharing_form_event(event: Any) -> bool:
    """True when an event comes from a page in SHARING_FORM_PATHS. Never raises."""
    if not isinstance(event, dict):
        return False
    request = event.get("request")
    if not isinstance(request, dict):
        return False
    path = _url_path(request.get("url")).rstrip("/")
    return any(
        path == prefix or path.startswith(prefix + "/") for prefix in SHARING_FORM_PATHS
    )


def strip_sharing_form_details(event: Any) -> Any:
    """Drop the request body and every frame's variables from an error event
    raised on a page in SHARING_FORM_PATHS. The stack itself stays. Never
    raises."""
    if not is_sharing_form_event(event):
        return event
    request = event.get("request")
    if isinstance(request, dict):
        request.pop("data", None)
    for frame in _frames(event):
        frame.pop("vars", None)
    return event


# Outbound HTTP requests are recorded by Sentry's httpx, aiohttp and stdlib
# integrations as "http.client" spans and "httplib" breadcrumbs. Those carry
# the request's query string and fragment as separate fields, and the URL
# itself in the span description. Query strings to outside services are built
# from case details and carry API keys, so they never leave this process:
# only scheme, host and (for the hosts below) path are kept.
OUTBOUND_HTTP_SPAN_OP_PREFIX = "http.client"
OUTBOUND_HTTP_BREADCRUMB_CATEGORY = "httplib"
OUTBOUND_HTTP_QUERY_KEYS = (
    "http.query",
    "http.fragment",
    "url.query",
    "url.fragment",
)
OUTBOUND_HTTP_URL_KEYS = ("url", "url.full", "http.url")
PATH_REMOVED = "/[path removed]"

# Paths are kept only where they match a known fixed API route of the host,
# with any identifier in them replaced by "[id]". Anything else (a path that
# could carry words from a case, such as a PubMed search page, or any path on
# a host not listed here, such as the link and payer policy fetchers' targets)
# becomes PATH_REMOVED. Each entry is (host, path pattern, replacement); the
# host matches as a whole name or a subdomain of it, and the pattern must
# match the whole path.
OUTBOUND_KEPT_ROUTES: Tuple[Tuple[str, "re.Pattern[str]", str], ...] = tuple(
    (host, re.compile(pattern), replacement)
    for host, pattern, replacement in (
        (
            "eutils.ncbi.nlm.nih.gov",
            r"/entrez/eutils/(esearch|esummary|efetch|elink|einfo|epost)\.fcgi",
            r"\g<0>",
        ),
        ("www.ncbi.nlm.nih.gov", r"/pmc/utils/idconv/v1(\.0)?/?", r"\g<0>"),
        ("www.ncbi.nlm.nih.gov", r"/pmc/articles/PMC\d+/?", "/pmc/articles/[id]"),
        ("pubmed.ncbi.nlm.nih.gov", r"/\d+/?", "/[id]"),
        ("www.ebi.ac.uk", r"/europepmc/webservices/rest/search", r"\g<0>"),
        ("api.unpaywall.org", r"/v2/.+", "/v2/[id]"),
        ("api.biorxiv.org", r"/details/(biorxiv|medrxiv)/.+", r"/details/\1/[id]"),
        ("doi.org", r"/api/handles/.+", "/api/handles/[id]"),
        ("doi.org", r"/10\..+", "/[id]"),
        (
            "rxnav.nlm.nih.gov",
            r"/REST/(approximateTerm|rxcui|drugs|spellingsuggestions)\.json",
            r"\g<0>",
        ),
        (
            "rxnav.nlm.nih.gov",
            r"/REST/rxcui/\d+/(properties|related|allrelated)\.json",
            r"\g<0>",
        ),
        ("clinicaltrials.gov", r"/api/v2/studies", r"\g<0>"),
        ("clinicaltrials.gov", r"/api/v2/studies/NCT\d{8}", "/api/v2/studies/[id]"),
        ("api.nice.org.uk", r"/services/search", r"\g<0>"),
        ("data.uspreventiveservicestaskforce.org", r"/api/json", r"\g<0>"),
        (
            "api.coverage.cms.gov",
            r"/v1/(reports/(national-coverage-ncd|local-coverage-final-lcds)"
            r"|data/ncd|metadata/license-agreement)/?",
            r"\g<0>",
        ),
        (
            "www.ecfr.gov",
            r"/api/versioner/v1/(structure|versions|full)/((current|\d{4}-\d{2}-\d{2})/)?title-\d+\.(json|xml)",
            r"\g<0>",
        ),
        (
            "api.deepinfra.com",
            r"/v1/openai/(chat/completions|completions|embeddings|models)",
            r"\g<0>",
        ),
        (
            "api.anthropic.com",
            r"/v1/(messages(/count_tokens)?|complete|models)",
            r"\g<0>",
        ),
        ("api.perplexity.ai", r"/chat/completions", r"\g<0>"),
        (
            "openai.azure.com",
            r"/openai/deployments/[A-Za-z0-9._-]+/(chat/completions|completions|embeddings)",
            r"/openai/deployments/[id]/\1",
        ),
        (
            "services.ai.azure.com",
            r"/(anthropic/v1/messages|models/chat/completions|openai/v1/chat/completions)",
            r"\g<0>",
        ),
    )
)

# Where Sentry may send its trace headers (sentry-trace, baggage): our own
# sites, in-cluster services (a bare single-label name such as temporal-web
# cannot be an internet host, and *.svc names are the cluster's) and local
# development. By default the SDK sends them to every host, outside services
# included. Anchored, because the SDK matches these with re.search against
# the full URL.
FHI_TRACE_PROPAGATION_TARGETS = [
    r"(?i)^https?://([a-z0-9-]+\.)*(fighthealthinsurance\.com|fightpaperwork\.com"
    r"|fightinsurance\.ai|fuckhealthinsurance\.com)(:\d+)?(/|$)",
    r"(?i)^https?://[a-z0-9.-]+\.svc(\.cluster\.local)?(:\d+)?(/|$)",
    r"(?i)^https?://[a-z0-9-]+(:\d+)?(/|$)",
    r"(?i)^https?://127\.0\.0\.1(:\d+)?(/|$)",
]

# An absolute URL inside free text, such as a log line recorded as a
# breadcrumb ("HTTP Request: GET https://...?q=...") or an exception message.
# The part before any "?" or "#" is matched separately: everything from "?" or
# "#" up to the next whitespace is dropped, so a quote or apostrophe inside a
# query ("term=Crohn's+disease") can't end the match early.
_URL_IN_TEXT = re.compile(
    r"(https?://(?:\[[0-9A-Fa-f:.]+\](?::\d+)?|[^\s?#'\"<>()\[\]/]+)"
    r"(?:/[^\s?#\"<>()\[\]]*)?)([?#]\S*)?"
)
# A relative URL with a query, as requests and urllib3 put in their errors
# ("Max retries exceeded with url: /search?term=..."). Only the query goes.
_RELATIVE_QUERY_IN_TEXT = re.compile(r"(?<![\w:/.])(/[^\s?#'\"<>]*)[?#]\S*")
# Our own hosts, whose paths in messages (such as a Referer in a CSRF log
# line) stay readable; only their query strings are dropped.
_OUR_HOST = re.compile(
    r"(?i)^(([a-z0-9-]+\.)*(fighthealthinsurance\.com|fightpaperwork\.com"
    r"|fightinsurance\.ai|fuckhealthinsurance\.com)|localhost|127\.0\.0\.1)$"
)
# Bounds for cleaning log parameters, which can nest.
_PARAMS_MAX_DEPTH = 4
_PARAMS_MAX_ITEMS = 200


def _kept_path(host: str, path: str) -> str:
    host = host.lower().rstrip(".")
    for kept_host, pattern, replacement in OUTBOUND_KEPT_ROUTES:
        if host != kept_host and not host.endswith("." + kept_host):
            continue
        match = pattern.fullmatch(path)
        if match:
            return match.expand(replacement)
    return PATH_REMOVED


def clean_outbound_url(url: Any) -> Any:
    """``url`` without its query string, fragment or credentials, and with its
    path kept only where it matches OUTBOUND_KEPT_ROUTES. Anything that is not
    a parseable absolute URL becomes FILTERED. Never raises."""
    if not isinstance(url, str):
        return url
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        if not parts.scheme or not host:
            return FILTERED if url else url
        shown_host = f"[{host}]" if ":" in host else host
        netloc = shown_host if parts.port is None else f"{shown_host}:{parts.port}"
        path = parts.path
        if path not in ("", "/"):
            path = _kept_path(host, path)
        return f"{parts.scheme}://{netloc}{path}"
    except Exception:
        return FILTERED


def _clean_url_match(match: "re.Match[str]") -> str:
    base = match.group(1)
    # Trailing sentence punctuation isn't part of the URL.
    stripped = base.rstrip(".,;:!'")
    trailer = base[len(stripped) :]
    try:
        host = urlsplit(stripped).hostname or ""
    except Exception:
        return FILTERED
    if _OUR_HOST.match(host):
        # Our own path stays; only the query (which can carry input) goes.
        return stripped + ("" if match.group(2) else trailer)
    return str(clean_outbound_url(stripped)) + ("" if match.group(2) else trailer)


def clean_urls_in_text(text: Any) -> Any:
    """Best effort: every URL inside ``text`` loses its query string and
    fragment, and an outside URL keeps its path only on a known route.
    Relative URLs lose their query strings too. Non-text passes through.
    Never raises."""
    if not isinstance(text, str) or ("://" not in text and "?" not in text):
        return text
    try:
        text = _URL_IN_TEXT.sub(_clean_url_match, text)
        return _RELATIVE_QUERY_IN_TEXT.sub(r"\1", text)
    except Exception:
        return FILTERED


def _clean_params(value: Any, depth: int = 0) -> Any:
    """URLs cleaned inside log parameters: strings, and strings nested in
    lists, tuples and dicts, to a bounded depth and size. Never raises."""
    if isinstance(value, str):
        return clean_urls_in_text(value)
    if depth >= _PARAMS_MAX_DEPTH:
        return value
    if isinstance(value, (list, tuple)):
        cleaned = [
            _clean_params(item, depth + 1) for item in value[:_PARAMS_MAX_ITEMS]
        ] + list(value[_PARAMS_MAX_ITEMS:])
        return type(value)(cleaned) if isinstance(value, tuple) else cleaned
    if isinstance(value, dict):
        return {
            key: _clean_params(item, depth + 1) if index < _PARAMS_MAX_ITEMS else item
            for index, (key, item) in enumerate(value.items())
        }
    return value


def _scrub_outbound_http_data(data: Any) -> None:
    if not isinstance(data, dict):
        return
    for key in OUTBOUND_HTTP_QUERY_KEYS:
        data.pop(key, None)
    for key in OUTBOUND_HTTP_URL_KEYS:
        if key in data:
            data[key] = clean_outbound_url(data[key])


def _scrub_http_span_like(span: Any) -> None:
    """Clean an outbound HTTP span, or a trace context taken from one."""
    if not isinstance(span, dict):
        return
    if not as_text(span.get("op")).startswith(OUTBOUND_HTTP_SPAN_OP_PREFIX):
        return
    _scrub_outbound_http_data(span.get("data"))
    description = span.get("description")
    if isinstance(description, str) and " " in description:
        method, _, url = description.partition(" ")
        span["description"] = f"{method} {clean_outbound_url(url)}"
    elif isinstance(description, str):
        span["description"] = clean_outbound_url(description)


def scrub_outbound_http_breadcrumb(crumb: Any) -> Any:
    """Clean one breadcrumb in place and return it: an outbound HTTP
    breadcrumb loses its query fields, and any breadcrumb's message (a log
    line such as httpx's "HTTP Request: GET <url>") has its URLs cleaned.
    Never raises."""
    try:
        if not isinstance(crumb, dict):
            return crumb
        if crumb.get("category") == OUTBOUND_HTTP_BREADCRUMB_CATEGORY:
            _scrub_outbound_http_data(crumb.get("data"))
        if "message" in crumb:
            crumb["message"] = clean_urls_in_text(crumb["message"])
    except Exception:
        pass
    return crumb


def scrub_outbound_http(event: Any) -> Any:
    """Clean every outbound HTTP span, the trace context when the event was
    captured inside an outbound HTTP span, every breadcrumb, and URLs inside
    exception messages and log messages. Never raises; anything whose shape
    it cannot read is left as it is."""
    if not isinstance(event, dict):
        return event
    try:
        spans = event.get("spans")
        if isinstance(spans, list):
            for span in spans:
                _scrub_http_span_like(span)
        contexts = event.get("contexts")
        if isinstance(contexts, dict):
            _scrub_http_span_like(contexts.get("trace"))
        breadcrumbs = event.get("breadcrumbs")
        if isinstance(breadcrumbs, dict):
            breadcrumbs = breadcrumbs.get("values")
        if isinstance(breadcrumbs, list):
            for crumb in breadcrumbs:
                scrub_outbound_http_breadcrumb(crumb)
        for exc in raw_exception_entries(event):
            if isinstance(exc, dict) and "value" in exc:
                exc["value"] = clean_urls_in_text(exc["value"])
        logentry = event.get("logentry")
        if isinstance(logentry, dict):
            for key in MESSAGE_TEXT_KEYS:
                if key in logentry:
                    logentry[key] = clean_urls_in_text(logentry[key])
            if "params" in logentry:
                logentry["params"] = _clean_params(logentry["params"])
        if "message" in event:
            event["message"] = clean_urls_in_text(event["message"])
    except Exception:
        pass
    return event


def loguru_integration() -> Any:
    """Sentry's loguru integration, sending each log line without its traceback.

    Its sinks are separate from the one settings.py sets up for Prod. Left to
    their defaults, loguru appends the traceback to the message with every
    variable's value, whatever ``include_local_variables`` says, and Sentry
    cuts the message off before the error at its end. The event carries the
    traceback in its own field either way.
    """
    from sentry_sdk.integrations.loguru import DEFAULT_FORMAT, LoguruIntegration

    # loguru appends the traceback to a string format, but not to a function's.
    def line_only(record: Any) -> str:
        return str(DEFAULT_FORMAT)

    return LoguruIntegration(event_format=line_only, breadcrumb_format=line_only)


def before_breadcrumb_filter(crumb: Any, hint: Any) -> Any:
    """Sentry ``before_breadcrumb`` hook: breadcrumbs lose outbound query
    strings when recorded, not only when an event is sent."""
    return scrub_outbound_http_breadcrumb(crumb)


def before_send_filter(event: Any, hint: Any) -> Any:
    """Drop known-noise error events. Returns the event, or None to discard.

    ``event``/``hint`` are ``Any`` on purpose. sentry-sdk types these hooks
    against its own ``Event`` TypedDict, which lives behind ``TYPE_CHECKING``
    and under a private module path -- and the SDK is unpinned. Claiming a
    concrete dict shape here would also contradict the point of the function:
    it exists because the payload cannot be trusted to have one.
    """
    from loguru import logger

    if not isinstance(event, dict):
        return event

    message = as_text(event.get("message"))
    for marker, description in RAY_MESSAGE_MARKERS:
        if marker in message:
            logger.warning(f"{description} (filtered from Sentry)")
            return None

    values = exception_values(event)
    # The whole-event drops below judge every entry, so they need every
    # entry readable: one scrubbed to a non-dict could be the real crash in
    # the chain (review).
    whole_chain = len(values) == len(raw_exception_entries(event))
    shutdown_artifact = (
        whole_chain
        and any(exc.get("type") == "SystemExit" for exc in values)
        and all(is_sigterm_teardown(exc) for exc in values)
        and any(
            exc.get("type") == "RuntimeError"
            and EVENT_LOOP_SHUTDOWN_MARKER in as_text(exc.get("value"))
            for exc in values
        )
    )
    # Same guard as shutdown_artifact: a real crash chained with the watcher
    # race must still reach Sentry, so the event is dropped only when the
    # race is all it holds (review).
    only_grpc_watcher_race = (
        whole_chain
        and bool(values)
        and all(
            exc.get("type") == "ValueError"
            and GRPC_CHANNEL_WATCHER_MARKER in as_text(exc.get("value"))
            for exc in values
        )
    )
    # Both are verdicts on the whole event, so they are made once, here.
    if only_grpc_watcher_race:
        logger.warning(
            f"gRPC channel watcher race (filtered from Sentry): "
            f"{as_text(values[0].get('value'))[:200]}"
        )
        return None
    if shutdown_artifact:
        logger.debug("Event loop shutdown artifact (filtered from Sentry)")
        return None
    for exc in values:
        exc_value = as_text(exc.get("value"))
        if "Logstream proxy failed to connect" in exc_value:
            logger.warning(
                f"Ray gRPC logstream error (filtered from Sentry): {exc_value[:200]}"
            )
            return None
        if "grpc_status:5" in exc_value and "Channel for client" in exc_value:
            logger.warning(
                f"Ray gRPC channel error (filtered from Sentry): {exc_value[:200]}"
            )
            return None
        # Narrow on purpose: only channels' own "nothing matched" ValueError,
        # never a ValueError raised inside a consumer.
        if exc.get("type") == "ValueError" and UNROUTED_WEBSOCKET_MARKER in exc_value:
            # debug, not info: the LogAnalyticsHandler sink is attached at
            # INFO and ships one un-batched POST per record through a bounded
            # queue, so an INFO line here would hand a scanner the fill rate
            # of the log pipeline. stderr keeps it visible locally.
            logger.debug("Unrouted websocket path (filtered from Sentry)")
            return None

    if UNROUTED_WEBSOCKET_MARKER in message:
        logger.debug("Unrouted websocket path (filtered from Sentry)")
        return None

    event = strip_letter_review_details(event)
    event = strip_sharing_form_details(event)
    event = strip_confirm_delete_details(event)
    event = scrub_outbound_http(event)
    return strip_local_variables_near_assistant_text(event)


def before_send_transaction_filter(event: Any, hint: Any) -> Any:
    """Drop transactions for requests that matched no URL route, and every
    transaction from a letter review page (see LETTER_REVIEW_PATH_PREFIX).
    A delete confirmation transaction is kept without the email and token
    its link carried (see strip_confirm_delete_details).

    This is the half of the scanner-noise problem that ``before_send`` cannot
    reach: sentry-sdk calls ``before_send`` only for error events, so at
    ``traces_sample_rate=1.0`` every probe still shipped a transaction named
    after the raw path. That both fingerprinted each novel path as its own
    entry and wrote a client-controlled string -- a mistyped follow-up link
    still carries its token and hashed email -- into Sentry.

    Routed requests carry source "route" and are kept; see
    :data:`UNROUTED_TRANSACTION_SOURCE`. Anything whose shape we cannot read
    is also kept: dropping is the destructive outcome, so it needs a positive
    match, never a failure to parse.
    """
    if not isinstance(event, dict):
        return event
    if is_letter_review_event(event):
        return None
    transaction_info = event.get("transaction_info")
    if (
        isinstance(transaction_info, dict)
        and transaction_info.get("source") == UNROUTED_TRANSACTION_SOURCE
    ):
        return None
    return scrub_outbound_http(strip_confirm_delete_details(event))


# Requests that infrastructure makes on a timer, never a person: the kubelet's
# startup, readiness and liveness probes (k8s/deploy.yaml, ~4 a minute per pod
# once started) and the Prometheus PodMonitor scrape plus UptimeRobot
# (k8s/fhi-web-podmonitor.yaml, every 30s). With every request traced, these
# were ~6 transactions a minute per pod -- at 6 replicas, ~1.5M a month, each
# with its own spans -- and every one is the same fast, uninteresting request.
# Their health is watched by the probes themselves and by django_prometheus, so
# nothing is lost by never tracing them. Exact paths, compared without a
# trailing slash: a prefix would also silence anything mounted beneath them.
UNTRACED_PATHS = frozenset({"/ziggy/rest/ping", "/metrics"})

DEFAULT_TRACES_SAMPLE_RATE = 1.0


def parse_traces_sample_rate(value: Any) -> float:
    """``SENTRY_TRACES_SAMPLE_RATE`` as a rate in [0, 1].

    Unset, blank or unreadable values fall back to
    :data:`DEFAULT_TRACES_SAMPLE_RATE` rather than raising: a typo in a
    deployment's env must not stop the app from booting, and must not turn
    tracing off by surprise either. Out-of-range values are clamped.
    """
    if not isinstance(value, str):
        return DEFAULT_TRACES_SAMPLE_RATE
    try:
        rate = float(value.strip())
    except ValueError:
        return DEFAULT_TRACES_SAMPLE_RATE
    if rate != rate:  # NaN
        return DEFAULT_TRACES_SAMPLE_RATE
    return min(1.0, max(0.0, rate))


def _sampled_request_path(sampling_context: Any) -> str:
    """The request path a transaction is about to be started for, or ""."""
    if not isinstance(sampling_context, dict):
        return ""
    scope = sampling_context.get("asgi_scope")
    if isinstance(scope, dict):
        path = scope.get("path")
        if isinstance(path, str):
            return path
    return ""


def make_traces_sampler(rate: float) -> Any:
    """A ``traces_sampler`` that never traces :data:`UNTRACED_PATHS` and
    samples everything else at ``rate``.

    An incoming trace's own decision (``parent_sampled``) is kept for every
    other request, so a trace started by one of our services is recorded
    whole or not at all rather than in fragments.

    sentry-sdk unsamples the trace if the sampler raises, so like the hooks
    above this treats the context as untrusted shape and never raises.
    """

    def traces_sampler(sampling_context: Any) -> float:
        path = _sampled_request_path(sampling_context)
        if path and (path.rstrip("/") or "/") in UNTRACED_PATHS:
            return 0.0
        if isinstance(sampling_context, dict):
            parent_sampled = sampling_context.get("parent_sampled")
            if isinstance(parent_sampled, bool):
                return 1.0 if parent_sampled else 0.0
        return rate

    return traces_sampler
