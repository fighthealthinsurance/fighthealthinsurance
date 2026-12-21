"""
Link checker for the chat interface.

When the model emits ``check_links {"urls": [...]}``, this checks that each
link works before the model hands it to a patient: an insurer's provider
directory, a state insurance department's page, a CMS guide. Models invent
and misremember URLs, and a dead link sent to someone in the middle of a
billing fight is worse than no link.

Each link gets one of three verdicts:

* ``works``: it answered 2xx (after redirects) and doesn't look like a
  "page not found" page. Its title comes back too, so the model can see the
  page is the one it meant.
* ``broken``: no such host, 404 or 410, or a 2xx page whose title says it
  wasn't found. The model must not give it.
* ``unconfirmed``: the site refused or failed the check (401, 403, 405,
  429, 5xx, a timeout). Many government and insurer sites block automated
  requests, so this does not mean the link is dead; the model may give it
  but has to say it couldn't check it.

Requests go through the same SSRF guard as fetch_doc (``validate_url``) for
the first URL and every redirect, read at most the first ``MAX_BODY_BYTES``
of a page (enough for its title), and never store anything. Logs carry the
scheme, the size of the path and the verdict, never the URL itself.
"""

import asyncio
import html
import re
from dataclasses import dataclass
from typing import Awaitable, Callable, List, Optional, Protocol, Tuple
from urllib.parse import urljoin

import aiohttp
from loguru import logger

from fighthealthinsurance.utils import (
    sanitize_url_for_display as _sanitize_url_for_display,
)

from .doc_fetcher_tool import _url_summary_for_log, validate_url
from .json_followup_tool import JsonFollowupTool
from .patterns import CHECK_LINKS_REGEX

# Links checked per call, and calls run per chat session: enough to vet the
# handful of links one reply gives, not a crawler.
MAX_LINKS_PER_CALL = 5
MAX_CHECKS_PER_SESSION = 6
MAX_REDIRECTS = 5
TIMEOUT_SECONDS = 10.0
MAX_BODY_BYTES = 64 * 1024
USER_AGENT = (
    "FightHealthInsurance/1.0 (https://www.fighthealthinsurance.com; " "link checker)"
)

WORKS = "works"
BROKEN = "broken"
UNCONFIRMED = "unconfirmed"

_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_GONE_STATUSES = frozenset({404, 410})
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
# A page that answers 200 but tells the reader it wasn't found.
_NOT_FOUND_TITLE_RE = re.compile(
    r"\b(?:404|page not found|not found|page (?:does not|doesn't) exist|"
    r"page (?:is )?(?:unavailable|no longer available))\b",
    re.IGNORECASE,
)

# One request: (status, Location header, first bytes of the body).
FetchOnce = Callable[[str], Awaitable[Tuple[int, str, bytes]]]
Validator = Callable[[str], Awaitable[None]]


@dataclass(frozen=True)
class LinkCheck:
    url: str
    verdict: str
    detail: str
    final_url: str = ""
    title: str = ""


def _title_of(body: bytes) -> str:
    match = _TITLE_RE.search(body.decode("utf-8", errors="replace"))
    if not match:
        return ""
    return " ".join(html.unescape(match.group(1)).split())[:200]


async def check_link(
    url: str, fetch_once: FetchOnce, validator: Optional[Validator] = None
) -> LinkCheck:
    """Check one link, following redirects with the SSRF guard on each hop."""
    # Looked up per call, not bound as a default, so it can be swapped in tests.
    validator = validator or validate_url
    current = url
    try:
        for _ in range(MAX_REDIRECTS + 1):
            try:
                await validator(current)
            except ValueError as e:
                if "resolve" in str(e):
                    return LinkCheck(url, BROKEN, "no such website (DNS lookup failed)")
                return LinkCheck(url, BROKEN, "not a public web address")
            status, location, body = await fetch_once(current)
            if status in _REDIRECT_STATUSES and location:
                current = urljoin(current, location)
                continue
            final = _sanitize_url_for_display(current)
            if 200 <= status < 300:
                title = _title_of(body)
                if title and _NOT_FOUND_TITLE_RE.search(title):
                    return LinkCheck(
                        url, BROKEN, "loads a 'page not found' page", final, title
                    )
                return LinkCheck(url, WORKS, f"HTTP {status}", final, title)
            if status in _GONE_STATUSES:
                return LinkCheck(url, BROKEN, f"HTTP {status}, not found", final)
            return LinkCheck(
                url,
                UNCONFIRMED,
                f"HTTP {status}: the site refused or failed the check",
                final,
            )
        return LinkCheck(url, UNCONFIRMED, "too many redirects")
    except (asyncio.TimeoutError, aiohttp.ClientError) as e:
        return LinkCheck(url, UNCONFIRMED, f"could not connect ({type(e).__name__})")
    except Exception as e:
        # One odd link must not sink the others' results.
        logger.warning(
            f"check_links: unexpected {type(e).__name__} for {_url_summary_for_log(url)}"
        )
        return LinkCheck(url, UNCONFIRMED, "could not check it")


class _Readable(Protocol):
    async def read(self, n: int = -1) -> bytes: ...


async def read_page_head(content: _Readable) -> bytes:
    """The start of a page: up to MAX_BODY_BYTES, stopping once the title ends.

    ``StreamReader.read(n)`` returns whatever has arrived, up to n bytes, not
    n bytes, so one read can stop before ``</title>`` when a server sends the
    page in pieces; and a page with no title would then read as working even
    when it is a "not found" page. Read until the title closes, the limit or
    the end of the page (the session's timeout bounds the wait).
    """
    body = b""
    while len(body) < MAX_BODY_BYTES:
        chunk = await content.read(MAX_BODY_BYTES - len(body))
        if not chunk:
            break
        body += chunk
        if b"</title>" in body.lower():
            break
    return body


async def check_links(
    urls: List[str],
    fetch_once: Optional[FetchOnce] = None,
    validator: Optional[Validator] = None,
) -> List[LinkCheck]:
    """Check several links at once. ``fetch_once`` is for tests."""
    if fetch_once is not None:
        return list(
            await asyncio.gather(*(check_link(u, fetch_once, validator) for u in urls))
        )

    timeout = aiohttp.ClientTimeout(total=TIMEOUT_SECONDS)
    async with aiohttp.ClientSession(
        timeout=timeout, headers={"User-Agent": USER_AGENT}
    ) as session:

        async def _fetch_once(target: str) -> Tuple[int, str, bytes]:
            async with session.get(target, allow_redirects=False) as response:
                body = b""
                if 200 <= response.status < 300:
                    body = await read_page_head(response.content)
                return response.status, response.headers.get("Location", ""), body

        return list(
            await asyncio.gather(*(check_link(u, _fetch_once, validator) for u in urls))
        )


def _urls_from(params: dict) -> List[str]:
    raw = params.get("urls", params.get("url", []))
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    urls: List[str] = []
    for item in raw:
        if isinstance(item, str) and item.strip() and item.strip() not in urls:
            urls.append(item.strip())
    return urls


def format_results(results: List[LinkCheck]) -> str:
    lines = ["Link check results (checked just now):"]
    for r in results:
        line = f"- {_sanitize_url_for_display(r.url)}: {r.verdict.upper()} ({r.detail})"
        if r.final_url and r.final_url != _sanitize_url_for_display(r.url):
            line += f"; ends up at {r.final_url}"
        if r.title:
            line += f'; page title "{r.title}"'
        lines.append(line)
    lines.append(
        "Give the person only links marked WORKS, and check that each title is "
        "the page you meant. Never give a BROKEN link: find the right page "
        "another way or tell them where to look instead (for example, the "
        "member services number on their insurance card). An UNCONFIRMED link "
        "may still work, since many sites block automated checks: you may give "
        "it, but say you couldn't verify it."
    )
    return "\n".join(lines)


class LinkCheckTool(JsonFollowupTool):
    """Check that links work before the model gives them to someone."""

    pattern = CHECK_LINKS_REGEX
    name = "Link Check"
    followup_keeps_context_summary = True

    def __init__(
        self,
        send_status_message,
        call_llm_callback=None,
        check_count: Optional[list[int]] = None,
        fetch_once: Optional[FetchOnce] = None,
    ):
        super().__init__(send_status_message, call_llm_callback)
        self._check_count = check_count if check_count is not None else [0]
        self._fetch_once = fetch_once

    async def run(
        self, params: dict, *, current_message_for_llm: str = ""
    ) -> Tuple[str, str]:
        urls = _urls_from(params)
        if not urls:
            return "", ""
        if self._check_count[0] >= MAX_CHECKS_PER_SESSION:
            logger.warning(
                f"check_links limit reached ({MAX_CHECKS_PER_SESSION} per session)"
            )
            return (
                "Link check unavailable: this chat has used its link checks. "
                "Give only links you got from a tool result or the user, or "
                "say you couldn't verify a link.",
                "",
            )
        self._check_count[0] += 1
        if len(urls) > MAX_LINKS_PER_CALL:
            logger.info(f"check_links: checking {MAX_LINKS_PER_CALL} of {len(urls)}")
            urls = urls[:MAX_LINKS_PER_CALL]

        results = await check_links(urls, fetch_once=self._fetch_once)
        for r in results:
            logger.info(f"check_links: {_url_summary_for_log(r.url)} -> {r.verdict}")
        noun = "link" if len(results) == 1 else "links"
        return format_results(results), f"Checked {len(results)} {noun}."

    def build_followup_prompt(self, note: str, current_message_for_llm: str) -> str:
        return (
            f"{note}\n\nNow answer the person's message, using only links the "
            f"rules above allow: {current_message_for_llm}"
        )
