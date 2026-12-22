import asyncio
import hashlib
import json
import os
import re
import sys
import tempfile
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import (
    Any,
    AsyncIterator,
    Awaitable,
    Callable,
    Dict,
    List,
    Optional,
    Set,
    Tuple,
    TypeVar,
)
from urllib.parse import quote, urlencode, urljoin

import aiohttp

# Plain asgiref sync_to_async ON PURPOSE: every wrapped callable here is
# metapub/network work with no ORM inside; the channels database variant
# would close the connections this module's interleaved async ORM reuses.
from asgiref.sync import async_to_sync, sync_to_async
from django.core.cache import cache
from django.db.models import Case, IntegerField, Q, QuerySet, Value, When
from django.utils import timezone
from loguru import logger
from metapub import FindIt

from fighthealthinsurance.article_text import (
    is_page_source,
    pmc_article_text,
    printable,
)
from fighthealthinsurance.context_utils import truncate_at_boundary
from fighthealthinsurance.microsites import get_microsite
from fighthealthinsurance.ml import research_judging, spend
from fighthealthinsurance.ml.ml_router import ml_router
from fighthealthinsurance.models import (
    ExternalServiceHealth,
    PubMedArticleJudgment,
    PubMedArticleSummarized,
    PubMedMiniArticle,
    PubMedQueryData,
)
from fighthealthinsurance.pdf_text import acount_pdf_pages, aextract_pdf_page_texts
from fighthealthinsurance.rxnorm_tools import RxNormTools, looks_like_single_drug_query
from fighthealthinsurance.utils import pubmed_fetcher

from .exec import pubmed_executor
from .models import Denial
from .utils import _try_pandoc_engines, markdown_escape, pandoc_convert_command

if sys.version_info >= (3, 11):
    from asyncio import timeout as async_timeout
else:
    from async_timeout import timeout as async_timeout

# Return type for the generic retry helper below.
T = TypeVar("T")

# How long building one denial's research context waits for Jev's article
# judgments (ml/research_judging.py) before going on with the articles as
# they are; judgments that landed in time are stored either way.
JUDGING_BUDGET_SECONDS = 20.0
# What judging leaves of a caller's budget for summarizing the articles
# that have no summary yet, or, when one entry per article is too long, for
# summarizing them together (each summary is cut at the budget, and its
# article goes on with its abstract). The appeal step's 10 seconds more for
# this whole build (50, was 40) go to judging and this reserve, 5 each.
_SUMMARY_RESERVE_SECONDS = 10.0
# The most those summaries take without a caller's budget, and how many are
# written at once (the same backends write appeals).
_SUMMARY_BUDGET_SECONDS = 20.0
_SUMMARY_CONCURRENCY = 3
# The longest summary an article goes into the letter's context with.
_ARTICLE_SUMMARY_CHARS = 800
# The longest the context of one entry per article may be (about 1,500
# tokens). Past it, the articles judged relevant are summarized together
# instead (PubMedTools._condensed_context), the summarizer reading as many
# whole entries as fit in _CONDENSED_INPUT_CHARS.
PUBMED_CONTEXT_MAX_CHARS = 6_000
_CONDENSED_INPUT_CHARS = 20_000


def judgment_rows(
    pmids: list[str], key: str, *, jev: bool = True, own_models: bool = False
) -> "QuerySet[PubMedArticleJudgment]":
    """The stored judgments of these articles for one treatment and
    condition, under the current research rubric: Jev's when ``jev``, our
    own models' when ``own_models`` (only the Appeal Arena reads those).
    Ours before Jev's, then oldest first (the primary key breaking a tie),
    so when they are read into a dict Jev's wins over ours and a newer row
    over an older one."""
    prefixes = [
        prefix
        for prefix, wanted in (
            (research_judging.JEV_SCORER_PREFIX, jev),
            (research_judging.OWN_MODEL_SCORER_PREFIX, own_models),
        )
        if wanted
    ]
    if not prefixes:
        return PubMedArticleJudgment.objects.none()
    by_scorer = Q()
    for prefix in prefixes:
        by_scorer |= Q(scorer__startswith=prefix)
    jev_last = Case(
        When(scorer__startswith=research_judging.JEV_SCORER_PREFIX, then=Value(1)),
        default=Value(0),
        output_field=IntegerField(),
    )
    return PubMedArticleJudgment.objects.filter(
        by_scorer,
        pmid__in=pmids,
        treatment_key=key,
        scorer__endswith=research_judging._RUBRIC_SUFFIX,
    ).order_by(jev_last.asc(), "created_at", "pk")


def judgment_of(row: PubMedArticleJudgment) -> research_judging.Judgment:
    return research_judging.Judgment(
        on_topic=row.on_topic,
        supports=row.supports,
        undermines=row.undermines,
        scorer=row.scorer,
    )


def stored_judgments_for(
    procedure: Optional[str],
    diagnosis: Optional[str],
    pmids: list[str],
    *,
    own_models: bool = False,
) -> dict[str, research_judging.Judgment]:
    """What is already known about these articles for one treatment and
    condition. Reads only; sends nothing anywhere. Jev's judgments only
    while research judging is switched on: the switch is the kill switch for
    the judgments already stored too. Also read for the Appeal Arena's
    synthetic cases (chooser_tasks.annotate_evidence_verdicts), which have
    no denial, and which alone pass ``own_models`` to read our own models'
    judgments as well (its own switch is theirs); Jev's wins where both
    judged an article."""
    jev = research_judging.enabled()
    if not (jev or own_models):
        return {}
    if not (procedure or "").strip() or not pmids:
        return {}
    key = research_judging.treatment_key(procedure, diagnosis)
    return {
        row.pmid: judgment_of(row)
        for row in judgment_rows(pmids, key, jev=jev, own_models=own_models)
    }


def stored_judgments(
    denial: Denial, pmids: list[str]
) -> dict[str, research_judging.Judgment]:
    """stored_judgments_for the denial's treatment and condition."""
    return stored_judgments_for(denial.procedure, denial.diagnosis, pmids)


async def judge_missing(
    articles: list[Any],
    procedure: Optional[str],
    diagnosis: Optional[str],
    known: dict[str, research_judging.Judgment],
    *,
    own_model: Any = None,
) -> dict[str, research_judging.Judgment]:
    """Ask Jev, or our own ``own_model`` when one is given, about up to
    research_judging.MAX_ARTICLES of ``articles`` (anything with ``pmid``,
    ``title`` and ``abstract``) that ``known`` has no judgment for, for this
    treatment and condition, and return ``known`` with the new judgments
    added. Each is stored (PubMedArticleJudgment, so the next case about the
    pair reads it) as it lands, so a caller that stops waiting keeps what
    arrived. Jev's health is noted either way when Jev is asked.

    What it does not do: check the switch, consent or the spend channel.
    Those are the caller's (judge_articles for a denial; the Appeal Arena's
    synthetic cases need no consent, and only the arena passes
    ``own_model``), and the treatment and condition are the only thing
    about the case that is sent (ml/research_judging.py).
    """
    key = research_judging.treatment_key(procedure, diagnosis)
    by_pmid = {a.pmid: a for a in articles if a.pmid}
    missing = [pmid for pmid in by_pmid if pmid not in known][
        : research_judging.MAX_ARTICLES
    ]
    if not missing:
        return known
    gate = asyncio.Semaphore(
        research_judging.CONCURRENCY
        if own_model is None
        else research_judging.OWN_MODEL_CONCURRENCY
    )

    async def note_failure(summary: str) -> None:
        await ExternalServiceHealth.anote_failure(research_judging.SERVICE, summary)

    async def ask(article: Any) -> Optional[research_judging.Judgment]:
        if own_model is not None:
            return await research_judging.judge_article_with(
                own_model, article.title, article.abstract, procedure, diagnosis
            )
        return await research_judging.judge_article(
            article.title,
            article.abstract,
            procedure,
            diagnosis,
            on_failure=note_failure,
        )

    async def one(pmid: str) -> None:
        async with gate:
            judgment = await ask(by_pmid[pmid])
        if judgment is None:
            return
        known[pmid] = judgment
        if own_model is None:
            await ExternalServiceHealth.anote_success(research_judging.SERVICE)
        try:
            await PubMedArticleJudgment.objects.aget_or_create(
                pmid=pmid,
                treatment_key=key,
                scorer=judgment.scorer,
                defaults={
                    "on_topic": judgment.on_topic,
                    "supports": judgment.supports,
                    "undermines": judgment.undermines,
                },
            )
        except Exception as e:
            # Another case stored the same judgment first; ours is kept
            # in memory for this build either way.
            logger.debug(f"article judgment not stored: {type(e).__name__}")

    await asyncio.gather(*(one(pmid) for pmid in missing))
    return known


PER_QUERY = 2

# Single source of truth for the contact identity NCBI / Unpaywall / etc.
# expect alongside high-volume API requests. Used both in the fetch User-Agent
# and the per-API `tool`/`email` query params so the value can't drift between
# call sites.
_TOOL_NAME = "fighthealthinsurance"
_CONTACT_EMAIL = "support@fighthealthinsurance.com"

# Common headers to avoid bot detection when fetching PDFs
_FETCH_HEADERS = {
    "User-Agent": f"FightHealthInsurance/1.0 (mailto:{_CONTACT_EMAIL})",
    "Accept": "application/pdf,text/html,application/xhtml+xml,*/*",
}

# Bounds on a fetched article PDF. A full article, supplements included, fits
# well inside them. Text is read from at most _PDF_MAX_PAGES pages and kept to
# _PDF_MAX_TEXT_CHARS characters, and a PDF with more pages, or a body over
# _PDF_MAX_BYTES, is not attached to an appeal. Reads run in a child process
# stopped at the timeout (see pdf_text).
_PDF_MAX_PAGES = 100
_PDF_MAX_BYTES = 50 * 1024 * 1024  # 50MB
_PDF_READ_TIMEOUT_SECS = 30.0
# The text is stored on the article, summaries read its first 1000 characters,
# and it is the body of the PDF built for an appeal when no article PDF can be
# fetched. 5,000 characters a page across _PDF_MAX_PAGES pages is more than a
# full article holds.
_PDF_MAX_TEXT_CHARS = 500_000
# A PubMed Central article's XML is a few hundred KB, tables included.
_PMC_XML_MAX_BYTES = 5 * 1024 * 1024  # 5MB

# NCBI E-utilities REST API base URL, for direct E-utilities calls.
_EUTILS_BASE = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
# NCBI requests that ``tool`` and ``email`` be supplied per their usage
# guidelines. When NCBI_API_KEY is set, NCBI raises per-IP limits from
# 3 -> 10 req/s for both metapub and direct E-utilities calls.
_NCBI_API_KEY = os.environ.get("NCBI_API_KEY") or None
_EUTILS_PARAMS: Dict[str, str] = {
    "tool": _TOOL_NAME,
    "email": _CONTACT_EMAIL,
}
if _NCBI_API_KEY:
    _EUTILS_PARAMS["api_key"] = _NCBI_API_KEY

# Negative-cache window for queries that legitimately return no PMIDs. Kept
# shorter than the 30-day positive cache because absence is more volatile
# than presence (new articles get indexed).
_EMPTY_QUERY_NEGCACHE_DAYS = 2
_QUERY_CACHE_PREFIX = "pubmed:query:"

# Backoff schedule for retrying transient metapub fetch failures (e.g. a
# dropped connection to dx.doi.org during DOI resolution). metapub swallows
# these into FindIt.reason rather than raising, so we sniff the reason text
# and retry rather than treating a momentary blip as "no PDF available".
_METAPUB_RETRY_ATTEMPTS = 3
_METAPUB_RETRY_BASE_DELAY = 0.5
_METAPUB_RETRY_MAX_DELAY = 4.0

# Lower-cased substrings that mark a FindIt failure as transient/network-level
# (worth a retry) rather than a permanent "this article has no free PDF"
# verdict (not worth retrying). metapub phrases dx.doi.org outages as e.g.
# "TXERROR: dx.doi.org lookup failed ... Connection error for URL ...".
#
# Only HTTP 5xx *reason phrases* are matched (not bare "502"/"503"/"504"
# digits), since those digits routinely appear inside DOIs and other
# identifiers and would otherwise misclassify permanent failures as transient.
_TRANSIENT_FETCH_MARKERS = (
    "connection error",
    "connection aborted",
    "connection reset",
    "connection refused",
    "dx.doi.org lookup failed",
    "failed to establish a new connection",
    "timed out",
    "timeout",
    "temporarily unavailable",
    "max retries exceeded",
    "txerror",
    "bad gateway",  # HTTP 502
    "service unavailable",  # HTTP 503
    "gateway timeout",  # HTTP 504
)


def _looks_transient(text: Optional[str]) -> bool:
    """True if ``text`` (a FindIt reason or exception message) reads like a
    transient network failure that's worth retrying with backoff."""
    if not text:
        return False
    lowered = text.lower()
    return any(marker in lowered for marker in _TRANSIENT_FETCH_MARKERS)


class _TransientFetchError(Exception):
    """Internal signal that a metapub call failed transiently and should be
    retried. Used to funnel both raised exceptions and swallowed
    ``FindIt.reason`` strings through the same backoff path."""


async def _retry_with_backoff(
    make_awaitable: Callable[[], Awaitable[T]],
    *,
    label: str,
    attempts: int = _METAPUB_RETRY_ATTEMPTS,
    base_delay: float = _METAPUB_RETRY_BASE_DELAY,
    max_delay: float = _METAPUB_RETRY_MAX_DELAY,
) -> T:
    """Await ``make_awaitable()`` retrying on transient failures.

    ``make_awaitable`` is a zero-arg callable returning a fresh awaitable on
    each attempt. It retries only on :class:`_TransientFetchError`, so callers
    decide what counts as transient and funnel it through that signal; anything
    else (a programming error, a cancellation, or a permanent "no PDF" outcome)
    propagates immediately. Re-raises the last error once attempts are exhausted
    so callers keep their existing failure handling.
    """
    delay = base_delay
    for attempt in range(1, attempts + 1):
        try:
            return await make_awaitable()
        except _TransientFetchError as e:
            if attempt >= attempts:
                logger.debug(
                    f"[{label}] transient failure after {attempt} attempt(s): {e}"
                )
                raise
            logger.debug(
                f"[{label}] transient failure (attempt {attempt}/{attempts}): "
                f"{e}; retrying in {delay:.1f}s"
            )
            await asyncio.sleep(delay)
            delay = min(delay * 2, max_delay)
    # Unreachable: ``attempts`` >= 1, so the final iteration always returns a
    # value or re-raises. Present to satisfy the type checker.
    raise AssertionError("retry loop exited without returning")


async def _read_body_within(
    response: aiohttp.ClientResponse, max_bytes: int
) -> Optional[bytes]:
    """Return the response body, or None when it is longer than ``max_bytes``.

    A declared Content-Length over the limit is refused before reading, and
    reading stops as soon as the body passes the limit.
    """
    declared = response.headers.get("Content-Length", "")
    if declared.isdigit() and int(declared) > max_bytes:
        return None
    body = bytearray()
    async for chunk in response.content.iter_chunked(64 * 1024):
        body.extend(chunk)
        if len(body) > max_bytes:
            return None
    return bytes(body)


@asynccontextmanager
async def _ensure_session(
    session: Optional[aiohttp.ClientSession],
) -> AsyncIterator[aiohttp.ClientSession]:
    """Yield ``session`` if provided, else open and close one for the caller.

    Lets methods accept an optional shared session for batching while still
    working standalone.
    """
    if session is not None:
        yield session
        return
    async with aiohttp.ClientSession(headers=_FETCH_HEADERS) as new_session:
        yield new_session


def _article_text(article: PubMedArticleSummarized) -> str:
    """The article's stored text, or "" when what is stored is a web page's
    source."""
    text = (article.text or "").strip()
    return "" if is_page_source(text) else text


def _for_pdf(text: Optional[str]) -> str:
    """``text`` as markdown that prints as written with any PDF engine."""
    return re.sub(r"([<>~^])", r"\\\1", markdown_escape(printable(text)))


class PubMedTools(object):
    # Rough bias to "recent" articles
    since_list = ["2024", None]

    # Maximum extra search terms we'll add per drug-like query. Each extra
    # term costs one PubMed search round-trip, so we cap this aggressively.
    _MAX_DRUG_EXPANSIONS = 2

    def __init__(self, rxnorm_tools: Optional[RxNormTools] = None) -> None:
        # Accept an injected RxNormTools so callers can share one instance
        # across PubMedTools and chat handlers; lazy-create on first use
        # otherwise so existing call sites keep working unchanged.
        self._rxnorm_tools = rxnorm_tools

    def _get_rxnorm_tools(self) -> RxNormTools:
        if self._rxnorm_tools is None:
            self._rxnorm_tools = RxNormTools()
        return self._rxnorm_tools

    async def _expand_drug_term_for_search(
        self, term: str, max_extra: int = _MAX_DRUG_EXPANSIONS
    ) -> List[str]:
        """Return up to ``max_extra`` RxNorm-derived synonyms for ``term``.

        Used to broaden PubMed/policy searches when the procedure or a
        microsite search term is a drug name. Returns ``[]`` when the term
        doesn't look like a single drug, when RxNorm has no match, or when
        the match is below the confidence threshold the chat tools use.

        The returned terms are guaranteed to differ from ``term`` (case-
        insensitive) and from each other; callers can append them to an
        existing query list without further deduplication of these.
        """
        if not looks_like_single_drug_query(term):
            return []
        try:
            normalized = await self._get_rxnorm_tools().normalize(term)
        except Exception as e:
            logger.opt(exception=True).debug(
                f"RxNorm expansion failed for {term!r}: {e}"
            )
            return []
        if not normalized.matched:
            return []
        # Same threshold as PubMedTool / RxNormLookupTool: low scores from
        # approximate matching are too noisy to bias a real search on.
        if normalized.score is not None and normalized.score < 75:
            return []
        out: List[str] = []
        seen: set[str] = {term.strip().lower()}

        def add(name: str) -> None:
            cleaned = (name or "").strip()
            if not cleaned:
                return
            key = cleaned.lower()
            if key in seen or len(out) >= max_extra:
                return
            seen.add(key)
            out.append(cleaned)

        # Canonical name first — this is the highest-signal synonym.
        add(normalized.canonical_name)
        # Then plain ingredients (most useful for drug-evidence queries).
        for ingredient in normalized.related.get("IN", []):
            add(ingredient.get("name", ""))
        # Then a couple of brand names, in case PubMed indexes evidence
        # under the brand name rather than the generic.
        for brand in normalized.related.get("BN", []):
            add(brand.get("name", ""))
        return out

    def _url_sources(
        self,
        pmid: str,
        doi: Optional[str],
        session: aiohttp.ClientSession,
        per_source_timeout: float,
    ) -> List[Tuple[str, Any]]:
        """Build the ordered list of (name, coroutine-factory) pairs for URL resolution.

        Returns callables (not live coroutines) so the caller can create them lazily,
        avoiding "coroutine was never awaited" warnings on early return.
        """
        t = per_source_timeout
        sources: List[Tuple[str, Any]] = [
            ("FindIt", lambda: self._try_findit(pmid, t)),
            ("PMC", lambda: self._try_pmc(pmid, session, t)),
            ("Europe PMC", lambda: self._try_europe_pmc(pmid, session, t)),
        ]
        if doi:
            sources += [
                ("Unpaywall", lambda: self._try_unpaywall(doi, session, t)),
                (
                    "preprint server",
                    lambda: self._try_preprint_servers(doi, session, t),
                ),
                ("DOI resolution", lambda: self._try_doi_resolution(doi, session, t)),
            ]
        return sources

    async def _find_article_url(
        self,
        pmid: str,
        doi: Optional[str] = None,
        session: Optional[aiohttp.ClientSession] = None,
        per_source_timeout: float = 10.0,
    ) -> Optional[str]:
        """Try multiple sources in order to find a PDF/full-text URL for an article."""
        async with _ensure_session(session) as s:
            for name, make_coro in self._url_sources(pmid, doi, s, per_source_timeout):
                url: Optional[str] = await make_coro()
                if url:
                    logger.debug(f"[{pmid}] Found URL via {name}: {url}")
                    return url
        logger.debug(f"[{pmid}] No PDF URL found from any source")
        return None

    async def _try_findit(self, pmid: str, timeout_secs: float) -> Optional[str]:
        """Try metapub's FindIt to locate article URL.

        FindIt resolves DOIs against dx.doi.org, which occasionally drops
        connections. metapub records that as a ``reason`` string rather than
        raising, so a momentary blip otherwise looks identical to "no free PDF
        exists". We detect transient reasons (and any raised connection errors)
        and retry with exponential backoff before giving up.
        """

        async def _attempt() -> Optional[str]:
            try:
                src = await asyncio.wait_for(
                    sync_to_async(FindIt)(pmid),
                    timeout=timeout_secs,
                )
            except asyncio.CancelledError:
                # Let cancellation/upstream timeouts propagate untouched.
                raise
            except asyncio.TimeoutError:
                # A slow FindIt isn't a quick-retry candidate: the underlying
                # sync call keeps running in asgiref's thread-sensitive executor,
                # so a retry would just queue behind it. Treat a timeout as a
                # terminal miss (the behavior before retries were added).
                raise
            except Exception as e:
                # A raised connection error is transient; re-raise as a
                # retryable signal. Non-transient errors propagate and become a
                # single miss.
                if _looks_transient(str(e)):
                    raise _TransientFetchError(str(e)) from e
                raise
            url: Optional[str] = src.url
            if not url:
                reason = getattr(src, "reason", None)
                if _looks_transient(reason):
                    raise _TransientFetchError(reason or "")
            return url

        try:
            return await _retry_with_backoff(_attempt, label=f"FindIt {pmid}")
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.debug(f"[{pmid}] FindIt failed")
            return None

    async def _fetch_json(
        self,
        session: aiohttp.ClientSession,
        url: str,
        timeout_secs: float,
        label: str = "",
    ) -> Optional[Dict]:
        """Fetch JSON from url with timeout. Returns None on any failure."""
        try:
            async with async_timeout(timeout_secs):
                async with session.get(url) as resp:
                    if resp.status == 200:
                        result: Dict = await resp.json()
                        return result
        except Exception as e:
            logger.debug(f"[{label}] JSON fetch failed: {e}")
        return None

    async def _try_pmc(
        self, pmid: str, session: aiohttp.ClientSession, timeout_secs: float
    ) -> Optional[str]:
        """Check if article is in PubMed Central and get its PDF URL."""
        params = urlencode({**_EUTILS_PARAMS, "ids": pmid, "format": "json"})
        url = f"https://www.ncbi.nlm.nih.gov/pmc/utils/idconv/v1.0/?{params}"
        data = await self._fetch_json(session, url, timeout_secs, pmid)
        if data:
            records = data.get("records", [])
            if records and records[0].get("pmcid"):
                return f"https://www.ncbi.nlm.nih.gov/pmc/articles/{records[0]['pmcid']}/pdf/"
        return None

    async def _try_europe_pmc(
        self, pmid: str, session: aiohttp.ClientSession, timeout_secs: float
    ) -> Optional[str]:
        """Try Europe PMC for full text PDF."""
        url = f"https://www.ebi.ac.uk/europepmc/webservices/rest/search?query=EXT_ID:{pmid}%20AND%20SRC:MED&resultType=core&format=json"
        data = await self._fetch_json(session, url, timeout_secs, pmid)
        if not data:
            return None
        results = data.get("resultList", {}).get("result", [])
        if not results:
            return None
        ft_urls = results[0].get("fullTextUrlList", {}).get("fullTextUrl", [])
        fallback = None
        for ft in ft_urls:
            if ft.get("availabilityCode") not in ("OA", "F") or not ft.get("url"):
                continue
            if ft.get("documentStyle") == "pdf":
                return str(ft["url"])
            if fallback is None:
                fallback = str(ft["url"])
        return fallback

    async def _try_unpaywall(
        self, doi: str, session: aiohttp.ClientSession, timeout_secs: float
    ) -> Optional[str]:
        """Try Unpaywall API to find open access PDF."""
        url = (
            f"https://api.unpaywall.org/v2/{quote(doi, safe='')}?email={_CONTACT_EMAIL}"
        )
        data = await self._fetch_json(session, url, timeout_secs, f"DOI:{doi}")
        if not data:
            return None
        best_oa = data.get("best_oa_location")
        if best_oa and best_oa.get("url_for_pdf"):
            return str(best_oa["url_for_pdf"])
        for oa_loc in data.get("oa_locations", []):
            if oa_loc.get("url_for_pdf"):
                return str(oa_loc["url_for_pdf"])
        if best_oa and best_oa.get("url_for_landing_page"):
            return str(best_oa["url_for_landing_page"])
        return None

    async def _query_biorxiv(
        self,
        server: str,
        doi: str,
        endpoint: str,
        session: aiohttp.ClientSession,
        timeout_secs: float,
    ) -> Optional[str]:
        """Query biorxiv/medrxiv API. endpoint is 'details' or 'pubs'."""
        url = f"https://api.biorxiv.org/{endpoint}/{server}/{doi}"
        data = await self._fetch_json(session, url, timeout_secs, f"DOI:{doi}")
        if not data:
            return None
        results = data.get("collection", [])
        if not results:
            return None
        last = results[-1]
        if endpoint == "details":
            jatsxml = last.get("jatsxml")
            if jatsxml and ".source.xml" in str(jatsxml):
                return str(jatsxml).replace(".source.xml", ".full.pdf")
            doi_val = last.get("doi") or ""
        else:
            doi_val = last.get("preprint_doi") or ""
        if doi_val:
            return f"https://www.{server}.org/content/{doi_val}.full.pdf"
        return None

    async def _try_preprint_servers(
        self, doi: str, session: aiohttp.ClientSession, timeout_secs: float
    ) -> Optional[str]:
        """Try medRxiv and bioRxiv for preprint PDFs."""
        doi_lower = doi.lower()
        is_preprint = (
            "10.1101/" in doi or "medrxiv" in doi_lower or "biorxiv" in doi_lower
        )
        if is_preprint:
            for server in ("medrxiv", "biorxiv"):
                result = await self._query_biorxiv(
                    server, doi, "details", session, timeout_secs
                )
                if result:
                    return result
        else:
            # Only try medrxiv to limit HTTP calls (most relevant for health appeals)
            result = await self._query_biorxiv(
                "medrxiv", doi, "pubs", session, timeout_secs
            )
            if result:
                return result
        return None

    async def _try_doi_resolution(
        self,
        doi: str,
        session: aiohttp.ClientSession,
        timeout_secs: float,
    ) -> Optional[str]:
        """Resolve DOI and look for PDF links on the landing page."""
        try:
            doi_url = f"https://doi.org/{quote(doi, safe='')}"
            async with async_timeout(timeout_secs):
                async with session.get(
                    doi_url, allow_redirects=True, headers=_FETCH_HEADERS
                ) as resp:
                    if resp.status == 200:
                        final_url = str(resp.url)
                        content_type = resp.headers.get("Content-Type", "")

                        if "application/pdf" in content_type:
                            return final_url

                        if "text/html" in content_type:
                            html = await resp.text()
                            pdf_url = self._extract_pdf_url_from_html(html, final_url)
                            if pdf_url:
                                return pdf_url
        except Exception as e:
            logger.debug(f"[DOI:{doi}] DOI resolution failed: {e}")
        return None

    @staticmethod
    def _is_pdf_response(url: str, content_type: str) -> bool:
        """Check if a URL or content-type indicates a PDF response."""
        if "application/pdf" in content_type.lower():
            return True
        return url.lower().split("?", 1)[0].endswith(".pdf")

    @staticmethod
    def _extract_pdf_url_from_html(html: str, base_url: str) -> Optional[str]:
        """Extract PDF URL from publisher HTML page using common patterns."""
        patterns = [
            r'<meta[^>]*name=["\']citation_pdf_url["\'][^>]*content=["\'](.*?)["\']',
            r'<meta[^>]*content=["\'](.*?)["\'][^>]*name=["\']citation_pdf_url["\']',
            r'<a[^>]*href=["\'](.*?\.pdf(?:\?[^"\']*)?)["\'][^>]*>(?:[^<]*(?:pdf|full.text|download))',
        ]
        for pattern in patterns:
            match = re.search(pattern, html, re.IGNORECASE)
            if match:
                pdf_url = match.group(1)
                if not pdf_url.startswith("http"):
                    pdf_url = urljoin(base_url, pdf_url)
                return pdf_url
        return None

    async def find_pubmed_article_ids_for_query(
        self,
        query: str,
        since: Optional[str] = None,
        timeout: float = 60.0,
    ) -> List[str]:
        """
        Asynchronously retrieves PubMed article IDs matching a search query, optionally filtered by year.

        Checks for recent cached results in the database and returns them if available. If not cached or if parsing fails, queries the PubMed API, stores new results in the database, and returns the list of PMIDs. Returns an empty list if a timeout or cancellation occurs.

        Args:
            query: The PubMed search query string.
            since: Optional year to filter articles published since this year.
            timeout: Maximum time in seconds to spend on the operation.

        Returns:
            A list of PubMed article IDs (PMIDs) matching the query.
        """
        pmids: List[str] = []
        cache_key = self._pubmed_query_cache_key(query=query, since=since)
        cache_sentinel = object()

        try:
            async with async_timeout(timeout):
                cached_pmids = await self._query_cache_get(cache_key, cache_sentinel)
                if cached_pmids is not cache_sentinel:
                    # Distinguish a real negative cache hit ([]) from a miss.
                    return cached_pmids or []

                # Use timezone-aware "now" so comparisons against the DB's
                # tz-aware ``created`` field work without raising.
                now = timezone.now()
                month_ago = now - timedelta(days=30)
                neg_cache_cutoff = now - timedelta(days=_EMPTY_QUERY_NEGCACHE_DAYS)
                existing_queries = PubMedQueryData.objects.filter(
                    query=query,
                    created__gte=month_ago,
                    since=since,
                    denial_id__isnull=True,
                ).order_by("-created")

                async for query_data in existing_queries:
                    if not query_data.articles:
                        # Legacy row with NULL/empty payload: treat as miss
                        # rather than risk an unbounded negative cache.
                        continue
                    try:
                        article_ids: list[str] = json.loads(
                            query_data.articles.replace("\x00", "")
                        )
                    except json.JSONDecodeError:
                        logger.error(f"Error parsing cached articles JSON for {query}")
                        continue
                    if article_ids:
                        await self._query_cache_set(
                            cache_key,
                            article_ids,
                            timeout=int(timedelta(days=30).total_seconds()),
                        )
                        return article_ids
                    # The most recent informative row is an empty result.
                    # Honor it as a cache hit inside the shorter negative-
                    # cache window.
                    if (
                        query_data.created is not None
                        and query_data.created >= neg_cache_cutoff
                    ):
                        await self._query_cache_set(
                            cache_key,
                            [],
                            timeout=int(
                                timedelta(
                                    days=_EMPTY_QUERY_NEGCACHE_DAYS
                                ).total_seconds()
                            ),
                        )
                        return []
                    # Stale empty: the newest signal says "no hits", but it
                    # is past the negative-cache window. Don't fall back to
                    # an even-older non-empty row — that would serve PMIDs
                    # we already know are no longer matching. Re-query NCBI.
                    break

                # If no cache or cache error, fetch from PubMed API
                pmids = await sync_to_async(pubmed_fetcher.pmids_for_query)(
                    query, since=since
                )
                logger.debug(
                    f"Pubmed query {query!r} returned {len(pmids) if pmids else 0} pmids"
                )
                # Reaching this line means metapub returned without raising:
                # safe to persist whatever it returned (including []) so the
                # next caller gets a cheap negative-cache hit for a couple of
                # days. We only skip the write on timeout/cancel/error below.
                pmids = pmids or []
                articles_json = json.dumps(pmids).replace("\x00", "")
                await PubMedQueryData.objects.acreate(
                    query=query,
                    since=since,
                    articles=articles_json,
                )
                await self._query_cache_set(
                    cache_key,
                    pmids,
                    timeout=int(
                        timedelta(
                            days=30 if pmids else _EMPTY_QUERY_NEGCACHE_DAYS
                        ).total_seconds()
                    ),
                )
                return pmids
        except asyncio.TimeoutError:
            # Expected now and then; one line, not a traceback at DEBUG.
            logger.debug(f"PubMed search timed out after {timeout}s for {query!r}")
        except asyncio.exceptions.CancelledError:
            # The caller's deadline passed; the search was optional to it.
            logger.debug(f"PubMed search cancelled for {query!r}")
        return pmids

    @staticmethod
    def _pubmed_query_cache_key(query: str, since: Optional[str]) -> str:
        normalized_query = " ".join((query or "").strip().lower().split())
        normalized_since = (since or "").strip().lower()
        key_material = f"{normalized_query}|{normalized_since}"
        digest = hashlib.sha256(key_material.encode("utf-8")).hexdigest()
        return f"{_QUERY_CACHE_PREFIX}{digest}"

    @staticmethod
    async def _query_cache_get(key: str, default: Any) -> Any:
        """Best-effort query-cache read. A cache-backend failure must not
        break an otherwise-working lookup; on failure we return ``default`` so
        the caller falls through to the DB/NCBI path."""
        try:
            return await cache.aget(key, default=default)
        except Exception as e:
            logger.warning(f"PubMed query cache read failed for {key}: {e}")
            return default

    @staticmethod
    async def _query_cache_set(key: str, value: Any, *, timeout: int) -> None:
        """Best-effort query-cache write. The DB row and the returned PMIDs are
        the source of truth; a cache write failure should be logged and
        swallowed rather than failing a query that already succeeded."""
        try:
            await cache.aset(key, value, timeout=timeout)
        except Exception as e:
            logger.warning(f"PubMed query cache write failed for {key}: {e}")

    async def find_pubmed_articles_for_denial(
        self, denial: Denial, timeout=70.0
    ) -> List[PubMedMiniArticle]:
        """
        Asynchronously retrieves and returns a list of PubMedMiniArticle objects relevant to a medical denial.

        Constructs a PubMed search query from the denial's procedure and diagnosis, searches for recent articles across multiple years, and limits the number of articles per query. For each unique PubMed ID found, attempts to retrieve a cached article from the database or fetches metadata from PubMed and stores it if not present. Handles timeouts and logs errors, returning all successfully retrieved articles.

        If the denial has a microsite_slug, also uses the microsite's pubmed_search_terms.
        """
        pmids: List[str] = []
        articles: List[PubMedMiniArticle] = []

        # Re-fetch denial to ensure procedure/diagnosis/microsite_slug are current,
        # since this method may run in a fire-and-forget after the caller has moved on.
        denial = await Denial.objects.aget(pk=denial.denial_id)

        procedure_opt = denial.procedure if denial.procedure else ""
        diagnosis_opt = denial.diagnosis if denial.diagnosis else ""
        query = f"{procedure_opt} {diagnosis_opt}".strip()
        # Build an ordered, deduplicated list of queries: base query first,
        # then RxNorm-derived synonyms when the procedure looks like a
        # drug name, then microsite search terms (also RxNorm-expanded).
        # Order matters for deterministic PER_QUERY truncation when queries
        # share overlapping PubMed results.
        queries: List[str] = []
        # Dedup is case-insensitive — PubMed treats "Lipitor" and "lipitor"
        # as the same query, and we don't want a brand expansion to fire a
        # second identical search just because the casing differs.
        seen_queries: Set[str] = set()
        if query:
            queries.append(query)
            seen_queries.add(query.casefold())

        # If the procedure is a single drug-like term, add searches that
        # use the canonical name plus a couple of synonyms (e.g. brand
        # name → generic ingredient). Brand-only or misspelled procedures
        # would otherwise miss evidence indexed under the canonical name.
        if procedure_opt:
            for synonym in await self._expand_drug_term_for_search(procedure_opt):
                expanded = f"{synonym} {diagnosis_opt}".strip()
                key = expanded.casefold()
                if expanded and key not in seen_queries:
                    queries.append(expanded)
                    seen_queries.add(key)

        if denial.microsite_slug:
            try:
                microsite = get_microsite(denial.microsite_slug)
                if microsite and microsite.pubmed_search_terms:
                    for term in microsite.pubmed_search_terms:
                        stripped = term.strip()
                        key = stripped.casefold()
                        if stripped and key not in seen_queries:
                            queries.append(stripped)
                            seen_queries.add(key)
                        # Microsite search terms are often single drug
                        # names; expand them too so brand/generic variants
                        # don't slip past the search.
                        for synonym in await self._expand_drug_term_for_search(
                            stripped
                        ):
                            syn_key = synonym.casefold()
                            if syn_key not in seen_queries:
                                queries.append(synonym)
                                seen_queries.add(syn_key)
                    if microsite.pubmed_search_terms:
                        logger.debug(
                            f"Adding {len(microsite.pubmed_search_terms)} microsite search terms for {denial.microsite_slug}"
                        )
            except Exception as e:
                logger.opt(exception=True).warning(
                    f"Failed to load microsite search terms: {e}"
                )

        try:
            async with async_timeout(timeout):
                # Allow us to remove duplicates while preserving order
                unique_pmids: Set[str] = set()

                for since in self.since_list:
                    for q in queries:
                        count = 0
                        if q is None or q.strip() == "":
                            continue
                        new_pmids = await self.find_pubmed_article_ids_for_query(
                            q, since=since
                        )
                        for pmid in new_pmids:
                            if pmid not in unique_pmids:
                                count = count + 1
                                unique_pmids.add(pmid)
                                pmids.append(pmid)
                                if count >= PER_QUERY:
                                    break

                # Check if articles already exist in database
                url_timeout = timeout / 5.0
                per_source = url_timeout / 6
                async with aiohttp.ClientSession(headers=_FETCH_HEADERS) as session:
                    for pmid in pmids:
                        mini_article = await PubMedMiniArticle.objects.filter(
                            pmid=pmid
                        ).afirst()
                        if mini_article:
                            if not mini_article.article_url:
                                try:
                                    fetched = await sync_to_async(
                                        pubmed_fetcher.article_by_pmid
                                    )(pmid)
                                    doi = (
                                        getattr(fetched, "doi", None)
                                        if fetched
                                        else None
                                    )
                                    url = await asyncio.wait_for(
                                        self._find_article_url(
                                            pmid,
                                            doi=doi,
                                            session=session,
                                            per_source_timeout=per_source,
                                        ),
                                        timeout=url_timeout,
                                    )
                                    if url:
                                        await PubMedMiniArticle.objects.filter(
                                            pmid=pmid
                                        ).aupdate(article_url=url)
                                        mini_article.article_url = url
                                except Exception as e:
                                    logger.debug(
                                        f"URL re-resolution failed for cached {pmid}: {e}"
                                    )
                            articles.append(mini_article)
                        else:
                            # Create a new mini article
                            try:
                                fetched = await sync_to_async(
                                    pubmed_fetcher.article_by_pmid
                                )(pmid)
                                if fetched:
                                    doi = getattr(fetched, "doi", None)
                                    url = None
                                    try:
                                        url = await asyncio.wait_for(
                                            self._find_article_url(
                                                pmid,
                                                doi=doi,
                                                session=session,
                                                per_source_timeout=per_source,
                                            ),
                                            timeout=url_timeout,
                                        )
                                    except Exception as e:
                                        logger.debug(
                                            f"URL discovery failed for {pmid}: {e}"
                                        )
                                    # Always create the article, even without a URL
                                    mini_article = (
                                        await PubMedMiniArticle.objects.acreate(
                                            pmid=pmid,
                                            title=(
                                                fetched.title.replace("\x00", "")
                                                if fetched.title
                                                else ""
                                            ),
                                            abstract=(
                                                fetched.abstract.replace("\x00", "")
                                                if fetched.abstract
                                                else ""
                                            ),
                                            article_url=url,
                                        )
                                    )
                                    articles.append(mini_article)
                            except Exception as e:
                                logger.opt(exception=True).debug(
                                    f"Error fetching article {pmid}: {e}"
                                )
        except asyncio.TimeoutError as e:
            logger.debug(
                f"Timeout in find_pubmed_articles_for_denial: {e} so far got {articles}"
            )
        except asyncio.exceptions.CancelledError:
            logger.opt(exception=True).debug(
                f"Cancelled in find_pubmed_articles_for_denial; so far got {articles}"
            )
            pass
        except Exception as e:
            logger.opt(exception=True).debug(f"Unexpected error {e}")
            raise e
        # queries is already deduplicated and stripped; sort for stable summary string
        valid_queries = sorted(queries)
        if valid_queries and pmids:
            articles_json = json.dumps(pmids)
            all_queries_str = " | ".join(valid_queries)
            await PubMedQueryData.objects.acreate(
                denial_id=denial,
                articles=articles_json,
                query=all_queries_str,
            )
        logger.debug(f"Found {articles} for denial {denial}")
        return articles

    async def find_context_for_denial(
        self, denial: Denial, timeout=70.0, budget: Optional[float] = None
    ) -> str:
        """``budget``: how long the caller waits for this whole call, if it
        cuts it off; judging and the summary then get only what's left of it,
        so neither can push the call past the cut and lose the articles
        already found."""
        result = await self._find_context_for_denial(denial, timeout, budget)
        if result is not None and len(result) > 1:
            await self._this_letter(denial).aupdate(pubmed_context=result)
        return result

    @staticmethod
    def _this_letter(denial: Denial) -> QuerySet[Denial]:
        """The row, while it still holds the letter on ``denial``.

        The context is built from the procedure and diagnosis on the copy it
        was handed. A different letter submitted while it is built clears
        what is stored here, and a write filtered on the letter leaves it
        cleared.
        """
        return Denial.objects.filter(
            denial_id=denial.denial_id, denial_text=denial.denial_text
        )

    async def _find_context_for_denial(
        self, denial: Denial, timeout=70.0, budget: Optional[float] = None
    ) -> str:
        """
        Kind of hacky RAG routine that uses PubMed.
        """
        started = asyncio.get_running_loop().time()
        if denial.pubmed_context and len(denial.pubmed_context) > 1:
            return denial.pubmed_context
        procedure_opt = denial.procedure if denial.procedure else ""
        diagnosis_opt = denial.diagnosis if denial.diagnosis else ""
        query = f"{procedure_opt} {diagnosis_opt}".strip()
        articles: list[PubMedArticleSummarized] = []
        missing_pmids: list[str] = []
        # Whether the articles came from our search rather than from a
        # selection already on the row: only ours may be cut by judging.
        searched = False

        try:
            async with async_timeout(timeout):
                # Check if the denial has specific pubmed IDs selected already
                selected_pmids: Optional[list[str]] = None
                if denial.pubmed_ids_json and len(denial.pubmed_ids_json) > 0:
                    try:
                        selected_pmids = denial.pubmed_ids_json
                        if selected_pmids:  # Check if not None
                            logger.info(
                                f"Using {len(selected_pmids)} pre-selected PubMed articles for denial {denial.denial_id}"
                            )
                    except json.JSONDecodeError:
                        logger.error(
                            f"Error parsing pubmed_ids_json for denial {denial.denial_id}"
                        )
                # If we still don't have any articles (no selected PMIDs or couldn't find them), search for some
                if not selected_pmids or len(selected_pmids) == 0:
                    if not query or query.strip() == "":
                        return ""  # Return empty string if no query available

                    possible_articles = await asyncio.wait_for(
                        self.find_pubmed_articles_for_denial(
                            denial, timeout=(timeout / 2.5)
                        ),
                        timeout=timeout / 1.5,
                    )

                    selected_pmids = list(map(lambda x: x.pmid, possible_articles))
                    searched = True

                # Use aupdate instead of asave to avoid race conditions
                await self._this_letter(denial).aupdate(pubmed_ids_json=selected_pmids)
                # Directly fetch the selected articles from the database
                articles = [
                    article
                    async for article in PubMedArticleSummarized.objects.filter(
                        pmid__in=selected_pmids
                    )
                ]
                logger.debug(
                    f"PubMed context for denial {denial.denial_id}: "
                    f"{len(selected_pmids)} selected, {len(articles)} found in DB"
                )

                # If we couldn't find all the articles in the database, try to fetch them
                if articles and len(articles) < len(selected_pmids):
                    for pmid in selected_pmids:
                        if not any(a.pmid == pmid for a in articles):
                            missing_pmids.append(pmid)
                elif articles and len(articles) == len(selected_pmids):
                    missing_pmids = []
                else:
                    missing_pmids = selected_pmids

                if missing_pmids and len(missing_pmids) > 0:
                    logger.debug(f"Fetching {len(missing_pmids)} missing articles")
                    # Fetch in-order so we can be interrupted
                    for pmid in missing_pmids:
                        articles.extend(await self.get_articles([pmid]))
        except asyncio.TimeoutError as e:
            # Use aupdate instead of asave to avoid race conditions
            logger.debug(f"Timed out saving articles so far.")
            logger.debug(
                f"Timeout in find_context_for_denial: {e} so far got {articles}"
            )
        except asyncio.exceptions.CancelledError:
            logger.opt(exception=True).debug(
                f"Cancelled in find_context_for_denial; so far got {articles}"
            )
            pass
        except Exception as e:
            logger.opt(exception=True).debug(f"Non-timeout error -- {e}?")
            raise
        finally:
            if selected_pmids:
                logger.debug(f"Writing back selected pmids {selected_pmids}")
                await self._this_letter(denial).aupdate(pubmed_ids_json=selected_pmids)

        off_topic: set[str] = set()
        if articles:
            judging_budget = JUDGING_BUDGET_SECONDS
            if budget is not None:
                left = budget - (asyncio.get_running_loop().time() - started)
                judging_budget = min(judging_budget, left - _SUMMARY_RESERVE_SECONDS)
            articles, off_topic = await self._judged_for_context(
                denial,
                articles,
                searched=searched,
                selected=selected_pmids,
                budget=judging_budget,
            )

        # Each article goes to the letter's model as its own entry, with its
        # own summary and its own relevance note. (A summary of all of them
        # together was cut to the summarizer's input cap, so it read only the
        # first article or two, and merged away which one a note was about.)
        # Only when that is too long (PUBMED_CONTEXT_MAX_CHARS) does it fall
        # back to one summary of the relevant articles (_condensed_context).
        if not articles:
            return ""
        loop = asyncio.get_running_loop()
        summary_budget = _SUMMARY_BUDGET_SECONDS
        if budget is not None:
            # Leave a moment before the caller's own cut.
            summary_budget = min(summary_budget, budget - (loop.time() - started) - 0.5)
        summary_deadline = loop.time() + summary_budget

        def entries() -> list[str]:
            return [
                self.format_article_short(
                    article, probably_off_topic=article.pmid in off_topic
                )
                for article in articles
            ]

        # Already too long with what is on file: the summary of the
        # summaries reads the abstracts as they are, so the time goes to it
        # rather than to summarizing each article first.
        if len("\n".join(entries())) <= PUBMED_CONTEXT_MAX_CHARS:
            await self._summarize_unsummarized(articles, summary_budget)
        per_article = entries()
        if len("\n".join(per_article)) <= PUBMED_CONTEXT_MAX_CHARS:
            return "\n".join(per_article)
        return await self._condensed_context(
            articles,
            per_article,
            off_topic,
            summary_deadline - loop.time(),
            selected=not searched,
        )

    @staticmethod
    async def _condensed_context(
        articles: list[PubMedArticleSummarized],
        per_article: list[str],
        off_topic: set[str],
        budget: float,
        *,
        selected: bool = False,
    ) -> str:
        """The PubMed context when one entry per article (``per_article``,
        in the order of ``articles``) is too long: one summary of the
        entries of the articles not judged probably off topic (those are
        left out of it entirely), then a short list of those articles' ids
        so a citation can still name and be checked against one. Without a
        summary in ``budget`` seconds (none to read, no time, a failure),
        as many whole entries as fit in PUBMED_CONTEXT_MAX_CHARS, at least
        one: the relevant ones first, strongest first (``articles`` is in
        that order), then the probably off-topic ones.

        ``selected``: the articles are a selection already on the row
        (possibly the person's own), which is labelled but never cut, as in
        _judged_for_context. Every one of them is summarized, a probably
        off-topic one with its note (its entry carries it, and the list
        after the summary repeats it), and without a summary every entry is
        kept, however long."""
        relevant = [
            (article, entry)
            for article, entry in zip(articles, per_article)
            if selected or article.pmid not in off_topic
        ]
        # The summarizer reads only so much: the whole entries that fit in
        # _CONDENSED_INPUT_CHARS (at least one) are what it summarizes, and
        # only those are listed as summarized. The rest, the weakest of our
        # search's, are left out; a selection's are listed apart, as not in
        # the summary, so nothing is credited with findings never read.
        read: list[tuple[PubMedArticleSummarized, str]] = []
        for article, entry in relevant:
            joined = "\n".join([*(e for _, e in read), entry])
            if read and len(joined) > _CONDENSED_INPUT_CHARS:
                break
            read.append((article, entry))
        unread = relevant[len(read) :]
        summary: Optional[str] = None
        if read and budget > 0:
            text = "\n".join(entry for _, entry in read)
            try:
                summary = await asyncio.wait_for(
                    ml_router.summarize(
                        title="Published studies on the denied treatment",
                        text=text,
                        literature=True,
                        max_input_chars=len(text),
                    ),
                    timeout=budget,
                )
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.debug(
                    f"Summary of the article summaries failed ({type(e).__name__})"
                )

        def cited(pairs: list[tuple[PubMedArticleSummarized, str]]) -> str:
            return "; ".join(
                f"PMID {a.pmid}"
                + (f" ({(a.title or '').strip()})" if (a.title or "").strip() else "")
                + (f", DOI {a.doi}" if a.doi else "")
                + (
                    f", judged {research_judging.PROBABLY_OFF_TOPIC_NOTE}"
                    if a.pmid in off_topic
                    else ""
                )
                for a, _ in pairs
                if a.pmid
            )

        if (summary or "").strip():
            logger.debug(
                f"PubMed context too long; summarized {len(read)} of "
                f"{len(articles)} article(s)"
                + (f", {len(unread)} more not read" if unread else "")
            )
            parts = [(summary or "").strip()]
            references = cited(read)
            if references:
                parts.append(f"Articles summarized above: {references}")
            not_read = cited(unread) if selected else ""
            if not_read:
                parts.append(
                    "Also selected, but not in the summary above (cite one "
                    f"only by what you know it to report): {not_read}"
                )
            return "\n".join(parts)
        if selected:
            logger.debug(
                "PubMed context too long and not summarized; a selection on "
                f"the row is never cut, so all {len(per_article)} kept"
            )
            return "\n".join(per_article)
        # The relevant ones get the room first.
        off = [e for a, e in zip(articles, per_article) if a.pmid in off_topic]
        kept: list[str] = []
        for entry in [e for _, e in relevant] + off:
            if kept and len("\n".join([*kept, entry])) > PUBMED_CONTEXT_MAX_CHARS:
                # A shorter one further down may still fit.
                continue
            kept.append(entry)
        logger.debug(
            f"PubMed context too long and not summarized; kept {len(kept)} of "
            f"{len(per_article)} article(s)"
        )
        return "\n".join(kept)

    @staticmethod
    async def _summarize_unsummarized(
        articles: list[PubMedArticleSummarized], budget: float
    ) -> None:
        """Give each of ``articles`` without a summary one of its own
        (ml_router.summarize, as do_article_summary does), a few at once,
        within ``budget`` seconds, storing it on the row for the next case
        about it. Articles not summarized in time, or whose summary failed,
        go on with the start of their abstract (format_article_short).
        Never raises (cancellation aside)."""
        missing = [
            a
            for a in articles
            if not (a.basic_summary or "").strip()
            and ((a.abstract or "").strip() or _article_text(a))
        ]
        if not missing or budget <= 0:
            return
        gate = asyncio.Semaphore(_SUMMARY_CONCURRENCY)

        async def one(article: PubMedArticleSummarized) -> None:
            async with gate:
                summary = await ml_router.summarize(
                    title=article.title or "",
                    abstract=article.abstract,
                    text=_article_text(article),
                    literature=True,
                )
            if not (summary or "").strip():
                return
            article.basic_summary = summary
            if article.pk is not None:
                # Only over a summary still missing (NULL or blank), never
                # over one another build stored meanwhile.
                await PubMedArticleSummarized.objects.filter(
                    Q(basic_summary__isnull=True) | Q(basic_summary__regex=r"^\s*$"),
                    pk=article.pk,
                ).aupdate(basic_summary=summary)

        tasks = [asyncio.ensure_future(one(a)) for a in missing]
        try:
            await asyncio.wait(tasks, timeout=budget)
        finally:
            unfinished = [t for t in tasks if not t.done()]
            for task in unfinished:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        failed = sum(
            1 for t in tasks if not t.cancelled() and t.exception() is not None
        )
        if unfinished or failed:
            logger.debug(
                f"Article summaries: {len(unfinished)} ran out of time and "
                f"{failed} failed of {len(missing)}; those use their abstracts"
            )

    async def judge_articles(
        self, denial: Denial, articles: list[PubMedArticleSummarized]
    ) -> dict[str, research_judging.Judgment]:
        """Jev's judgment of each article for this denial's treatment and
        condition: the stored ones, plus new ones for up to
        research_judging.MAX_ARTICLES others when judging is on and the
        person allowed external models. Each new judgment is stored as it
        lands, so a caller that stops waiting keeps what arrived. Nothing
        while judging is switched off, stored judgments included (the switch
        is their kill switch too)."""
        if not research_judging.enabled() or not (denial.procedure or "").strip():
            return {}
        key = research_judging.treatment_key(denial.procedure, denial.diagnosis)
        pmids = list(dict.fromkeys(a.pmid for a in articles if a.pmid))
        judgments = {
            row.pmid: judgment_of(row) async for row in judgment_rows(pmids, key)
        }
        # Consent as it stands now, not on the copy the (possibly long)
        # search started from: the person may have withdrawn it meanwhile.
        if not await Denial.objects.filter(
            denial_id=denial.denial_id,
            denial_text=denial.denial_text,
            use_external=True,
        ).aexists():
            return judgments
        # The spend channel (site or assistant) is a context variable, so the
        # tasks the gather inside starts inherit it.
        with spend.for_channel(spend.channel_of(denial)):
            return await judge_missing(
                articles, denial.procedure, denial.diagnosis, judgments
            )

    async def _judged_for_context(
        self,
        denial: Denial,
        articles: list[PubMedArticleSummarized],
        *,
        searched: bool,
        selected: Optional[list[str]] = None,
        budget: float = JUDGING_BUDGET_SECONDS,
    ) -> tuple[list[PubMedArticleSummarized], set[str]]:
        """The articles to quote, ordered by how strongly Jev finds each
        supports the treatment, and the PMIDs of those among them Jev finds
        probably off topic (the letter's model is told so, see
        format_article_short). Articles our search found that Jev finds off
        topic or against the treatment are left out, and so, once at least
        research_judging.FOCUS_MIN_ON_TOPIC are plainly on topic, are the
        rest (research_judging.focus); the row's article list is rewritten
        to match. A selection already on the row (possibly the person's own)
        is only reordered, never cut. ``selected`` is the list written to
        the row for this build: an id in it whose article was not fetched in
        time (the fetch is cut by the timeout) was never judged, so it stays
        on the row. Waits at most ``budget`` seconds (none left: no
        judging); past that, or on any failure, the articles go on as they
        are."""
        if budget <= 0:
            logger.debug("article judging skipped: no time left")
            return articles, set()
        try:
            judgments = await asyncio.wait_for(
                self.judge_articles(denial, articles),
                timeout=budget,
            )
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.debug(f"article judging skipped: {type(e).__name__}")
            return articles, set()
        if not judgments:
            return articles, set()

        def pmid_of(article: PubMedArticleSummarized) -> str:
            return article.pmid or ""

        kept, dropped = research_judging.order(articles, judgments, pmid_of=pmid_of)
        if not searched:
            ordered = kept + dropped
            return ordered, research_judging.probably_off_topic(
                ordered, judgments, pmid_of=pmid_of
            )
        kept, set_aside = research_judging.focus(kept, judgments, pmid_of=pmid_of)
        selection = list(
            dict.fromkeys(
                pmid
                for pmid in (
                    selected if selected is not None else [a.pmid for a in articles]
                )
                if pmid
            )
        )
        kept_pmids = [a.pmid for a in kept]
        judged = (
            set(kept_pmids) | {a.pmid for a in dropped} | {a.pmid for a in set_aside}
        )
        # The kept articles first, then the selected ids no article was
        # fetched for: dropping those would lose them from the row for good.
        rewritten = kept_pmids + [pmid for pmid in selection if pmid not in judged]
        if rewritten != selection:
            if dropped or set_aside:
                logger.debug(
                    f"PubMed context for denial {denial.denial_id}: left out "
                    f"{len(dropped)} article(s) judged off topic or against "
                    f"the treatment and {len(set_aside)} probably off topic or "
                    "unjudged beside enough on topic"
                )
            await self._this_letter(denial).aupdate(pubmed_ids_json=rewritten)
        return kept, research_judging.probably_off_topic(
            kept, judgments, pmid_of=pmid_of
        )

    @staticmethod
    def format_article_short(
        article: PubMedArticleSummarized, probably_off_topic: bool = False
    ) -> str:
        """Helper function to format an article for context with full
        citation metadata, and, when it was judged ``probably_off_topic``,
        a note saying so (research_judging.PROBABLY_OFF_TOPIC_NOTE)."""
        summary = None
        own_summary = (article.basic_summary or "").strip()
        if own_summary:
            summary = truncate_at_boundary(own_summary, _ARTICLE_SUMMARY_CHARS)
        elif article.abstract:
            summary = truncate_at_boundary(article.abstract, 500)

        parts = []
        if article.authors:
            parts.append(f"Authors: {article.authors}")
        if article.title:
            parts.append(f"Title: {article.title}")
        if article.journal:
            parts.append(f"Journal: {article.journal}")
        if article.year:
            parts.append(f"Year: {article.year}")
        if article.doi:
            parts.append(f"DOI: {article.doi}")
        if article.pmid:
            parts.append(f"PMID: {article.pmid}")
        if article.article_url:
            parts.append(f"URL: {article.article_url}")
        if summary:
            parts.append(f"Summary: {summary}")
        if probably_off_topic:
            parts.append(
                f"Relevance note: judged {research_judging.PROBABLY_OFF_TOPIC_NOTE}"
            )

        return "; ".join(parts)

    async def get_articles(
        self, pubmed_ids: List[str]
    ) -> List[PubMedArticleSummarized]:
        """Get PubMed articles by their IDs."""
        if not pubmed_ids:
            return []

        pubmed_docs: List[PubMedArticleSummarized] = []
        for pmid in pubmed_ids:
            if pmid is None or pmid == "":
                continue

            try:
                # Look for existing articles in the database first
                matching_articles = PubMedArticleSummarized.objects.filter(pmid=pmid)
                if await matching_articles.aexists():
                    article = await matching_articles.afirst()
                    if article is not None:
                        pubmed_docs.append(article)
                else:
                    # Article not in database, fetch it
                    article = await self.do_article_summary(pmid)
                    if article is not None:
                        pubmed_docs.append(article)
            except Exception as e:
                logger.debug(f"Skipping {pmid}: {e}")

        return pubmed_docs

    async def _fetch_pmc_text(
        self,
        pmcid: Optional[str],
        session: aiohttp.ClientSession,
        timeout_secs: float = 15.0,
    ) -> str:
        """Article text from NCBI's API for PubMed Central, or "" when the
        article is not there or its publisher does not share the text.

        ``pmcid`` is the number alone, as metapub gives it. PubMed Central's
        own PDF links answer with a page that checks for a browser.
        """
        if not isinstance(pmcid, str) or not pmcid.isdigit():
            return ""
        params = urlencode({**_EUTILS_PARAMS, "db": "pmc", "id": pmcid})
        url = f"{_EUTILS_BASE}/efetch.fcgi?{params}"

        async def _attempt() -> Optional[bytes]:
            async with session.get(url, headers=_FETCH_HEADERS) as response:
                if response.status == 429 or response.status >= 500:
                    raise _TransientFetchError(f"HTTP {response.status}")
                if response.status != 200:
                    return None
                return await _read_body_within(response, _PMC_XML_MAX_BYTES)

        try:
            async with async_timeout(timeout_secs):
                xml = await _retry_with_backoff(_attempt, label=f"PMC{pmcid}")
        except Exception as e:
            # The type alone: the message can repeat the whole request URL.
            logger.debug(f"[PMC{pmcid}] text fetch failed: {type(e).__name__}")
            return ""
        if xml is None:
            return ""
        text = pmc_article_text(xml, _PDF_MAX_TEXT_CHARS)
        if not text:
            return ""
        return (
            f"{text}\n\nThis is the article's text from PubMed Central, without "
            "its tables, figures and formulas. The full article is at "
            f"https://pmc.ncbi.nlm.nih.gov/articles/PMC{pmcid}/"
        )

    async def _fetch_text_from_url(
        self,
        url: str,
        session: aiohttp.ClientSession,
        timeout_secs: float = 15.0,
    ) -> str:
        """Fetch article text from a URL: a PDF's text, or plain text.

        A web page gives "": its source is not the article's text.
        ``timeout_secs`` bounds the download. A PDF body over _PDF_MAX_BYTES
        is dropped; a PDF is read after the connection is released, under its
        own page cap, character cap and timeout.
        """
        article_text = ""
        pdf_bytes: Optional[bytes] = None
        try:
            async with async_timeout(timeout_secs):
                async with session.get(url, headers=_FETCH_HEADERS) as response:
                    response.raise_for_status()
                    content_type = response.headers.get("Content-Type", "")
                    if self._is_pdf_response(url, content_type):
                        pdf_bytes = await _read_body_within(response, _PDF_MAX_BYTES)
                    elif "html" not in content_type.lower():
                        text = (await response.text()).strip()
                        if " " in text and len(text) > 50 and not is_page_source(text):
                            article_text = text
            if pdf_bytes is not None:
                article_text = "".join(
                    await aextract_pdf_page_texts(
                        pdf_bytes,
                        _PDF_MAX_PAGES,
                        _PDF_MAX_TEXT_CHARS,
                        _PDF_READ_TIMEOUT_SECS,
                    )
                )
        except Exception as e:
            logger.debug(f"Error fetching text from {url}: {e}")
        return article_text

    async def do_article_summary(self, article_id) -> Optional[PubMedArticleSummarized]:
        article: Optional[PubMedArticleSummarized] = (
            await PubMedArticleSummarized.objects.filter(
                pmid=article_id,
                basic_summary__isnull=False,
            ).afirst()
        )

        if article is None:
            try:
                fetched = pubmed_fetcher.article_by_pmid(article_id)
                article_text = ""
                url = None
                doi = getattr(fetched, "doi", None) if fetched else None

                async with aiohttp.ClientSession(headers=_FETCH_HEADERS) as session:
                    url = await self._find_article_url(
                        article_id, doi=doi, session=session
                    )

                    article_text = await self._fetch_pmc_text(
                        getattr(fetched, "pmc", None), session
                    )
                    if url is not None and not article_text:
                        article_text = await self._fetch_text_from_url(url, session)

                if (
                    (article_text is None or article_text == "")
                    and fetched
                    and hasattr(fetched, "content")
                    and hasattr(fetched.content, "text")
                ):
                    article_text = fetched.content.text

                title = (getattr(fetched, "title", "") or "").strip()
                abstract = (getattr(fetched, "abstract", "") or "").strip()
                if article_text:
                    article_text = article_text.strip()
                authors = getattr(fetched, "authors", None)
                authors_str = ", ".join(authors) if authors else ""
                journal_str = getattr(fetched, "journal", "") or ""
                year_val = getattr(fetched, "year", None)
                year_str = str(year_val) if year_val else ""

                if fetched is not None and (
                    (abstract and len(abstract) > 40)
                    or (article_text and len(article_text) > 40)
                ):
                    article = await PubMedArticleSummarized.objects.acreate(
                        pmid=article_id,
                        doi=getattr(fetched, "doi", "") or "",
                        title=title,
                        authors=authors_str,
                        journal=journal_str,
                        year=year_str,
                        abstract=abstract,
                        text=article_text,
                        article_url=url,
                        basic_summary=await ml_router.summarize(
                            title=title,
                            abstract=abstract,
                            text=article_text,
                            literature=True,
                        ),
                    )
                    return article
            except Exception as e:
                logger.debug(f"Error in do_article_summary for {article_id}: {e}")
                return None

        return article

    async def _try_fetch_pdf_to_file(
        self,
        url: str,
        prefix: str,
        session: aiohttp.ClientSession,
    ) -> Optional[str]:
        """Try to fetch a PDF from a URL and save to a temp file. Returns path or None.

        The PDF is kept only if its body is at most _PDF_MAX_BYTES and pypdf
        reads it as at most _PDF_MAX_PAGES pages within the read timeout. The
        page count is read after the connection is released.
        """
        content: Optional[bytes] = None
        try:
            async with session.get(url, headers=_FETCH_HEADERS) as response:
                if response.status == 200:
                    content_type = response.headers.get("Content-Type", "")
                    if self._is_pdf_response(url, content_type):
                        content = await _read_body_within(response, _PDF_MAX_BYTES)
                        if content is None:
                            logger.debug(
                                f"PDF from {url} is over {_PDF_MAX_BYTES} bytes"
                            )
            if (
                content is not None
                and len(content) > 512
                and content.lstrip().startswith(b"%PDF")
            ):
                page_count = await acount_pdf_pages(content, _PDF_READ_TIMEOUT_SECS)
                if page_count > _PDF_MAX_PAGES:
                    logger.debug(
                        f"PDF from {url} has {page_count} pages "
                        f"(max {_PDF_MAX_PAGES})"
                    )
                    return None
                with tempfile.NamedTemporaryFile(
                    prefix=prefix, suffix=".pdf", delete=False
                ) as my_data:
                    my_data.write(content)
                    my_data.flush()
                    return my_data.name
        except Exception as e:
            logger.debug(f"Error fetching PDF from {url}: {e}")
        return None

    async def _reread_text(self, article: PubMedArticleSummarized) -> str:
        """Text for an article stored without any, from PubMed Central, and
        stored for next time. "" when there is none."""
        try:
            async with async_timeout(20.0):
                fetched = await sync_to_async(pubmed_fetcher.article_by_pmid)(
                    article.pmid
                )
                async with aiohttp.ClientSession(headers=_FETCH_HEADERS) as session:
                    text = await self._fetch_pmc_text(
                        getattr(fetched, "pmc", None), session
                    )
        except Exception as e:
            logger.debug(f"[{article.pmid}] rereading failed: {type(e).__name__}")
            return ""
        if text and article.pk is not None:
            changes: Dict[str, Optional[str]] = {"text": text}
            if is_page_source(article.text) and not (article.abstract or "").strip():
                # Its summary had only the page to go on.
                changes["basic_summary"] = None
            try:
                await PubMedArticleSummarized.objects.filter(pk=article.pk).aupdate(
                    **changes
                )
            except Exception as e:
                logger.debug(f"[{article.pmid}] text not stored: {type(e).__name__}")
        return text

    async def article_as_pdf(self, article: PubMedArticleSummarized) -> Optional[str]:
        """Return the best PDF we can find of the article."""
        article_id = article.pmid

        try:
            async with async_timeout(30.0):
                async with aiohttp.ClientSession(headers=_FETCH_HEADERS) as session:
                    # Try the stored URL first
                    if article.article_url:
                        result = await self._try_fetch_pdf_to_file(
                            article.article_url, prefix=f"{article_id}", session=session
                        )
                        if result:
                            return result
                        logger.debug(
                            f"Stored URL {article.article_url} didn't yield PDF, trying other sources"
                        )

                    # Iterate sources individually so non-PDF results don't block fallbacks
                    for name, make_coro in self._url_sources(
                        article_id, article.doi, session, 5.0
                    ):
                        url = await make_coro()
                        if not url:
                            continue
                        result = await self._try_fetch_pdf_to_file(
                            url, prefix=f"{article_id}", session=session
                        )
                        if result:
                            if url != article.article_url:
                                try:
                                    await PubMedArticleSummarized.objects.filter(
                                        pmid=article_id
                                    ).aupdate(article_url=url)
                                except Exception as e:
                                    logger.debug(
                                        f"[{article_id}] Failed to update article_url to {url}: {e}"
                                    )
                            return result
                        logger.debug(
                            f"[{article_id}] {name} URL {url} didn't yield PDF, continuing"
                        )
        except Exception as e:
            logger.debug(f"Error {e} fetching article PDF for {article}")

        # Backup: markdown & pandoc -- but only if we have something to write
        abstract = (article.abstract or "").strip()
        text = _article_text(article) or await self._reread_text(article)
        if not abstract and not text:
            return None

        markdown_text = "\n\n".join(
            part
            for part in (
                f"# {_for_pdf(article.title)}",
                f"PMID {article.pmid} / DOI {article.doi}",
                _for_pdf(abstract),
                _for_pdf(text),
            )
            if part
        )
        with tempfile.NamedTemporaryFile(
            prefix=f"{article.pmid}",
            suffix=".md",
            delete=False,
            encoding="utf-8",
            mode="w",
        ) as my_data:
            my_data.write(markdown_text)
            my_data.flush()
            command = pandoc_convert_command(my_data.name)
            try:
                await _try_pandoc_engines(command)
                return f"{my_data.name}.pdf"
            except Exception as e:
                logger.debug(f"Error processing {command}: {e}")
        return None
