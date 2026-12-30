"""Search engine results from Serpent API (https://apiserpent.com/docs), for
ml/web_search_context.py to judge before any reaches a letter.

Up to three searches per denial: the treatment (what OpenRouter's web search
is asked too), the insurance company with the procedure, and the insurance
company with the diagnosis. The last two find what that insurer itself
publishes, which a search on the treatment alone often misses.

Inert until ``APISERPANT_KEY`` (spelled that way) or ``SERPENT_API_KEY`` is set. Nothing here logs a
query, a result or an exception's text: a query goes in the request's URL,
and aiohttp's errors can repeat it.
"""

import asyncio
import html
import time
from typing import Any, List, Optional

import aiohttp
from loguru import logger

from fighthealthinsurance.env_utils import get_env_variable
from fighthealthinsurance.ml.ml_models import (
    WebCitation,
    url_citations_from_annotations,
)

# The first one set is used.
API_KEY_ENVS = ("APISERPANT_KEY", "SERPENT_API_KEY")
# "Standard search": organic results only, one charge per call.
SEARCH_URL = "https://apiserpent.com/api/search/quick"
RESULTS_PER_SEARCH = 5
# How long this process stops asking after a refusal: a bad key or no credit
# does not mend itself in seconds; a rate limit's window is a minute.
REFUSED_COOLDOWN_SECONDS = 900.0
RATE_LIMITED_COOLDOWN_SECONDS = 60.0

_paused_until = float("-inf")


def _api_key() -> str:
    for name in API_KEY_ENVS:
        key = (get_env_variable(name) or "").strip()
        if key:
            return key
    return ""


def available() -> bool:
    """The key is set and the service has not just refused us."""
    return bool(_api_key()) and time.monotonic() >= _paused_until


def _pause(status: int) -> None:
    global _paused_until
    seconds = (
        RATE_LIMITED_COOLDOWN_SECONDS if status == 429 else REFUSED_COOLDOWN_SECONDS
    )
    _paused_until = time.monotonic() + seconds
    logger.warning(
        f"Serpent search refused (HTTP {status}); not asking for {seconds:.0f}s"
    )


def treatment_query(procedure: str, diagnosis: Optional[str]) -> str:
    """The treatment search: what build_question (web_search_context) asks a
    model to look for, as search engine words."""
    terms = f"{procedure} {diagnosis}" if diagnosis else procedure
    return f"{terms} clinical guidelines coverage policy medical necessity"


def insurer_queries(
    insurer: str, procedure: Optional[str], diagnosis: Optional[str]
) -> List[str]:
    """The insurer with the procedure, and the insurer with the diagnosis,
    for whichever of the two there is."""
    return [f"{insurer} {term}" for term in (procedure, diagnosis) if term]


def _unescaped(value: Any) -> str:
    """A title or snippet as plain text, should it arrive HTML-escaped."""
    return html.unescape(value) if isinstance(value, str) else ""


def _url(value: Any) -> str:
    """A result's URL. Serpent sends URLs unescaped, so only a stray "&amp;" is
    undone: html.unescape would also read "&section=2" as "§ion=2" and break a
    link cited in a letter."""
    return value.replace("&amp;", "&") if isinstance(value, str) else ""


def parse(payload: Any) -> List[WebCitation]:
    """The organic results of a search response, one per http(s) URL."""
    results = payload.get("results") if isinstance(payload, dict) else None
    organic = results.get("organic") if isinstance(results, dict) else None
    if not isinstance(organic, list):
        return []
    return url_citations_from_annotations(
        [
            {
                "type": "url_citation",
                "url_citation": {
                    "url": _url(row.get("url")),
                    "title": _unescaped(row.get("title")),
                    "content": _unescaped(row.get("snippet")),
                },
            }
            for row in organic
            if isinstance(row, dict)
        ]
    )


async def search(query: str, timeout: float) -> List[WebCitation]:
    """The pages one search found, or [] when it failed or found none.
    Never raises (cancellation aside)."""
    if not available():
        return []
    try:
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=timeout)
        ) as session:
            async with session.get(
                SEARCH_URL,
                headers={"X-API-Key": _api_key()},
                params={
                    "q": query,
                    "num": str(RESULTS_PER_SEARCH),
                    "country": "us",
                },
            ) as response:
                if response.status in (401, 402, 403, 429):
                    _pause(response.status)
                    return []
                if response.status != 200:
                    logger.debug(f"Serpent search answered HTTP {response.status}")
                    return []
                return parse(await response.json())[:RESULTS_PER_SEARCH]
    except asyncio.CancelledError:
        raise
    except Exception as e:
        logger.debug(f"Serpent search failed ({type(e).__name__})")
        return []
