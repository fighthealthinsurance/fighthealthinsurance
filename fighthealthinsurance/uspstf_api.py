"""
USPSTF (US Preventive Services Task Force) Prevention TaskForce API client.

The USPSTF maintains a public API of evidence-based recommendations for
preventive services (screenings, counseling, preventive medications). Under
the Affordable Care Act, services that receive a USPSTF "A" or "B" grade
generally must be covered without cost-sharing by non-grandfathered private
plans, the ACA marketplace, and Medicaid expansion populations.

This module:
1. Fetches recommendation data from the USPSTF Prevention TaskForce API.
2. Caches recommendations locally in the USPSTFRecommendation Django model.
3. Exposes search and formatting helpers used by the chat tool and the
   denial-classification expert system.

The API needs a key (``USPSTF_API_KEY``, see API_KEYS_SETUP.md). Without a
valid one it does not answer with an error: it sends one placeholder
"recommendation", graded A, whose text says a key is required. That answer is
recognized by its ``apiKeyWarning`` field and never stored.

With no key, or while the API is unreachable, a small bundled set of
high-impact A/B recommendations is used so appeal generation can still cite
preventive guidance. Once a real sync has succeeded the bundled set is
dropped, and a later failed sync leaves the synced data as it is.

The key travels in the query string, so nothing here logs a request URL or
the text of an HTTP error, which can quote it.
"""

import asyncio
import datetime
import re
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Tuple, cast

import aiohttp
from channels.db import database_sync_to_async
from django.db import transaction
from django.utils import timezone
from loguru import logger

from fighthealthinsurance.cms_coverage_api import _excerpt, clean_policy_text
from fighthealthinsurance.env_utils import get_env_variable

DEFAULT_API_URL = "https://data.uspreventiveservicestaskforce.org/api/json"
API_KEY_ENV = "USPSTF_API_KEY"
# A recommendation's own page; the API gives its name there ("uspstfAlias").
RECOMMENDATION_WEB_BASE = (
    "https://www.uspreventiveservicestaskforce.org/uspstf/recommendation/"
)
# The whole data set is around a hundred recommendations. A sync that brings
# back fewer than this is a filtered or broken answer, and must not replace
# what we have.
MIN_SYNC_RECORDS = 10
# How much of a rationale or clinical-considerations text a prompt quotes.
# The API's run to many pages.
PROMPT_TEXT_CHARS = 700
USER_AGENT = (
    "FightHealthInsurance/1.0 (+https://www.fighthealthinsurance.com; "
    "mailto:support@fighthealthinsurance.com)"
)
FETCH_TIMEOUT = 30.0
VALID_GRADES = {"A", "B", "C", "D", "I"}


# A small, hand-curated fallback used when the API is unreachable. These are
# all current A/B graded recommendations and cover common denial categories.
# The structure mirrors what the live API returns so callers can treat both
# sources uniformly.
FALLBACK_RECOMMENDATIONS: List[Dict[str, Any]] = [
    {
        "id": "colorectal-cancer-screening",
        "title": "Colorectal Cancer: Screening",
        "grade": "A",
        "status": "current",
        "topic": "Colorectal Cancer",
        "population": "Adults aged 45 to 75 years",
        "shortDescription": (
            "The USPSTF recommends screening for colorectal cancer in all adults "
            "aged 45 to 75 years."
        ),
        "rationale": (
            "Screening reduces colorectal cancer mortality. Multiple modalities "
            "(colonoscopy, sigmoidoscopy, FIT, FIT-DNA, CT colonography) are "
            "acceptable."
        ),
        "clinicalConsiderations": (
            "Polyp removal during a screening colonoscopy does not change the "
            "preventive classification under ACA guidance."
        ),
        "url": (
            "https://www.uspreventiveservicestaskforce.org/uspstf/recommendation/"
            "colorectal-cancer-screening"
        ),
        "dateIssued": "2021-05-18",
    },
    {
        "id": "breast-cancer-screening",
        "title": "Breast Cancer: Screening",
        "grade": "B",
        "status": "current",
        "topic": "Breast Cancer",
        "population": "Women aged 40 to 74 years",
        "shortDescription": (
            "The USPSTF recommends biennial screening mammography for women aged "
            "40 to 74 years."
        ),
        "rationale": (
            "Screening mammography reduces breast cancer mortality, with the "
            "greatest absolute benefit for women aged 50 to 74."
        ),
        "clinicalConsiderations": (
            "Screening every 2 years offers the best balance of benefit and harm "
            "for most women in this age range."
        ),
        "url": (
            "https://www.uspreventiveservicestaskforce.org/uspstf/recommendation/"
            "breast-cancer-screening"
        ),
        "dateIssued": "2024-04-30",
    },
    {
        "id": "cervical-cancer-screening",
        "title": "Cervical Cancer: Screening",
        "grade": "A",
        "status": "current",
        "topic": "Cervical Cancer",
        "population": "Women aged 21 to 65 years",
        "shortDescription": (
            "The USPSTF recommends screening for cervical cancer with cytology "
            "every 3 years (ages 21-29) or with cytology every 3 years, hrHPV "
            "testing every 5 years, or co-testing every 5 years (ages 30-65)."
        ),
        "rationale": (
            "Screening substantially reduces cervical cancer incidence and "
            "mortality."
        ),
        "clinicalConsiderations": "",
        "url": (
            "https://www.uspreventiveservicestaskforce.org/uspstf/recommendation/"
            "cervical-cancer-screening"
        ),
        "dateIssued": "2018-08-21",
    },
    {
        "id": "lung-cancer-screening",
        "title": "Lung Cancer: Screening",
        "grade": "B",
        "status": "current",
        "topic": "Lung Cancer",
        "population": (
            "Adults aged 50 to 80 years with a 20 pack-year smoking history who "
            "currently smoke or have quit within the past 15 years"
        ),
        "shortDescription": (
            "The USPSTF recommends annual screening for lung cancer with low-dose "
            "computed tomography (LDCT) in eligible adults."
        ),
        "rationale": (
            "Annual LDCT screening reduces lung cancer mortality in high-risk "
            "adults."
        ),
        "clinicalConsiderations": "",
        "url": (
            "https://www.uspreventiveservicestaskforce.org/uspstf/recommendation/"
            "lung-cancer-screening"
        ),
        "dateIssued": "2021-03-09",
    },
    {
        "id": "prep-for-hiv-prevention",
        "title": "Prevention of Acquisition of HIV: Preexposure Prophylaxis",
        "grade": "A",
        "status": "current",
        "topic": "HIV",
        "population": "Adolescents and adults at increased risk of HIV acquisition",
        "shortDescription": (
            "The USPSTF recommends that clinicians prescribe preexposure "
            "prophylaxis (PrEP) using effective antiretroviral therapy to persons "
            "at increased risk of HIV acquisition to decrease the risk of "
            "acquiring HIV."
        ),
        "rationale": (
            "PrEP is highly effective at reducing HIV acquisition when taken as "
            "prescribed."
        ),
        "clinicalConsiderations": (
            "Counseling, baseline labs, and ongoing monitoring are part of the "
            "preventive service and should be covered without cost-sharing under "
            "the ACA."
        ),
        "url": (
            "https://www.uspreventiveservicestaskforce.org/uspstf/recommendation/"
            "prevention-of-human-immunodeficiency-virus-hiv-infection-pre-exposure-prophylaxis"
        ),
        "dateIssued": "2023-08-22",
    },
    {
        "id": "hiv-screening",
        "title": "Human Immunodeficiency Virus (HIV) Infection: Screening",
        "grade": "A",
        "status": "current",
        "topic": "HIV",
        "population": (
            "Adolescents and adults aged 15 to 65 years; younger and older "
            "persons at increased risk; pregnant persons"
        ),
        "shortDescription": (
            "The USPSTF recommends that clinicians screen for HIV infection in "
            "adolescents and adults aged 15 to 65 years and all pregnant persons."
        ),
        "rationale": "Early identification enables timely treatment and reduces transmission.",
        "clinicalConsiderations": "",
        "url": (
            "https://www.uspreventiveservicestaskforce.org/uspstf/recommendation/"
            "human-immunodeficiency-virus-hiv-infection-screening"
        ),
        "dateIssued": "2019-06-11",
    },
    {
        "id": "statin-use-prevention-cvd",
        "title": (
            "Statin Use for the Primary Prevention of Cardiovascular Disease in "
            "Adults: Preventive Medication"
        ),
        "grade": "B",
        "status": "current",
        "topic": "Cardiovascular Disease",
        "population": (
            "Adults aged 40 to 75 years with one or more CVD risk factors and a "
            "10-year CVD event risk of 10% or greater"
        ),
        "shortDescription": (
            "The USPSTF recommends initiating statin therapy for the primary "
            "prevention of cardiovascular disease in eligible adults."
        ),
        "rationale": "Statin therapy reduces the risk of CVD events in higher-risk adults.",
        "clinicalConsiderations": "",
        "url": (
            "https://www.uspreventiveservicestaskforce.org/uspstf/recommendation/"
            "statin-use-in-adults-preventive-medication"
        ),
        "dateIssued": "2022-08-23",
    },
    {
        "id": "diabetes-screening",
        "title": "Prediabetes and Type 2 Diabetes: Screening",
        "grade": "B",
        "status": "current",
        "topic": "Diabetes",
        "population": "Adults aged 35 to 70 years who are overweight or obese",
        "shortDescription": (
            "The USPSTF recommends screening for prediabetes and type 2 diabetes "
            "in adults aged 35 to 70 years who have overweight or obesity."
        ),
        "rationale": "Screening enables early intervention to prevent or delay diabetes complications.",
        "clinicalConsiderations": "",
        "url": (
            "https://www.uspreventiveservicestaskforce.org/uspstf/recommendation/"
            "screening-for-prediabetes-and-type-2-diabetes"
        ),
        "dateIssued": "2021-08-24",
    },
    {
        "id": "perinatal-depression-prevention",
        "title": "Perinatal Depression: Preventive Interventions",
        "grade": "B",
        "status": "current",
        "topic": "Pregnancy",
        "population": "Pregnant and postpartum persons at increased risk of perinatal depression",
        "shortDescription": (
            "The USPSTF recommends that clinicians provide or refer pregnant and "
            "postpartum persons at increased risk to counseling interventions."
        ),
        "rationale": "Counseling reduces the incidence of perinatal depression.",
        "clinicalConsiderations": "",
        "url": (
            "https://www.uspreventiveservicestaskforce.org/uspstf/recommendation/"
            "perinatal-depression-preventive-interventions"
        ),
        "dateIssued": "2019-02-12",
    },
    {
        "id": "obesity-intensive-behavioral-interventions",
        "title": "Weight Loss to Prevent Obesity-Related Morbidity and Mortality in Adults: Behavioral Interventions",
        "grade": "B",
        "status": "current",
        "topic": "Obesity",
        "population": "Adults with a body mass index of 30 or higher",
        "shortDescription": (
            "The USPSTF recommends that clinicians offer or refer adults with a "
            "BMI of 30 or higher to intensive, multicomponent behavioral "
            "interventions."
        ),
        "rationale": "Intensive behavioral interventions improve weight and cardiometabolic outcomes.",
        "clinicalConsiderations": "",
        "url": (
            "https://www.uspreventiveservicestaskforce.org/uspstf/recommendation/"
            "obesity-in-adults-interventions"
        ),
        "dateIssued": "2018-09-18",
    },
]


def _get_api_url() -> str:
    """Resolve the API URL, allowing override via the USPSTF_API_URL env var."""
    return get_env_variable("USPSTF_API_URL", DEFAULT_API_URL)


def _get_api_key() -> str:
    """The USPSTF API key, or "" when none is set."""
    return (get_env_variable(API_KEY_ENV) or "").strip()


class USPSTFError(Exception):
    """The API gave no usable recommendations. The message is ours, and safe
    to log and to show staff: never a URL or a library's error text."""


class USPSTFKeyError(USPSTFError):
    """The API key is missing or was not accepted."""


def _normalize_grade(grade: Optional[str]) -> str:
    """Coerce a raw grade value (e.g. "A", "Grade A", "I (Insufficient)") to a
    single uppercase letter, or empty string when nothing recognizable is found.
    """
    if not grade:
        return ""
    g = str(grade).strip().upper()
    match = re.search(r"\b([A-DI])\b", g)
    return match.group(1) if match else ""


def _coerce_record(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize a raw API record into a stable snake_case dict.

    The USPSTF API has used several field-name conventions over time; we accept
    common variants on input and always emit the canonical snake_case schema
    that matches the database columns.
    """

    def pick(*keys: str) -> str:
        for key in keys:
            value = raw.get(key)
            if value:
                return str(value).strip()
        return ""

    record_id = pick("id", "uspstfId", "topicId", "recommendationId")
    if not record_id:
        title = pick("title", "topic")
        record_id = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or "uspstf"

    return {
        "id": record_id,
        "title": pick("title", "name", "topic"),
        "grade": _normalize_grade(pick("grade", "recommendationGrade", "currentGrade")),
        "status": pick("status", "recommendationStatus") or "current",
        "topic": pick("topic", "category", "specialty"),
        "population": pick("population", "populationDescription", "subgroup"),
        "short_description": pick(
            "shortDescription",
            "summary",
            "recommendationSummary",
            "description",
            "shortDesc",
        ),
        "rationale": pick("rationale", "rationaleStatement", "evidence"),
        "clinical_considerations": pick(
            "clinicalConsiderations", "clinicalConsiderationsHtml", "considerations"
        ),
        "url": pick("url", "permalink", "topicUrl", "link"),
        "date_issued": pick(
            "dateIssued", "datePublished", "publicationDate", "currentDate"
        ),
        "raw": raw,
    }


def _record_to_defaults(record: Dict[str, Any]) -> Dict[str, Any]:
    """Build the ``defaults`` dict for a USPSTFRecommendation upsert."""
    return {
        "title": record.get("title", "") or "",
        "grade": record.get("grade", "") or "",
        "status": record.get("status", "current") or "current",
        "topic": record.get("topic", "") or "",
        "population": record.get("population", "") or "",
        "short_description": record.get("short_description", "") or "",
        "rationale": record.get("rationale", "") or "",
        "clinical_considerations": record.get("clinical_considerations", "") or "",
        "url": record.get("url", "") or "",
        "date_issued": record.get("date_issued", "") or "",
        "raw_data": record.get("raw"),
        "last_synced": timezone.now(),
    }


_KNOWN_LIST_KEYS = ("specifications", "recommendations", "data", "results", "items")


def _find_record_list(payload: Any) -> List[Any]:
    """Locate the list of recommendations inside an arbitrary API payload."""
    if isinstance(payload, list):
        return payload
    if not isinstance(payload, dict):
        return []
    for key in _KNOWN_LIST_KEYS:
        value = payload.get(key)
        if isinstance(value, list):
            return value
    # Fallback: any value that looks like a list of dicts.
    for value in payload.values():
        if isinstance(value, list) and value and isinstance(value[0], dict):
            return value
    return []


def _population(specific: Dict[str, Any]) -> str:
    """Who a specific recommendation is for, from its structured fields."""
    parts: List[str] = []
    sex = clean_policy_text(specific.get("sex"))
    if sex:
        parts.append(sex[:1].upper() + sex[1:])
    ages = specific.get("ageRange")
    if isinstance(ages, list) and len(ages) == 2:
        parts.append(f"ages {ages[0]} to {ages[1]}")
    risk = clean_policy_text(specific.get("riskName"))
    if risk:
        parts.append(f"risk factor: {risk}")
    return ", ".join(parts)


def _live_record(
    specific: Dict[str, Any], general: Dict[str, Any], categories: Dict[str, Any]
) -> Dict[str, Any]:
    """One of the API's specific recommendations in the cache's schema.

    The API splits a recommendation in two: the specific one has the grade,
    the population and the recommendation's text; the general one it points
    at has the topic, the rationale, the clinical considerations, the date
    and the name of its web page. Texts are HTML.
    """
    topics: List[str] = []
    names = [general.get("topic") or general.get("title")]
    for category_id in general.get("categories") or []:
        category = categories.get(str(category_id))
        if isinstance(category, dict):
            names.append(category.get("name"))
    for name in names:
        cleaned = clean_policy_text(name)
        if cleaned and cleaned not in topics:
            topics.append(cleaned)
    alias = str(general.get("uspstfAlias") or "").strip()
    return {
        "id": str(specific.get("id") or "").strip(),
        "title": clean_policy_text(specific.get("title"))
        or clean_policy_text(general.get("title")),
        "grade": _normalize_grade(specific.get("grade")),
        "status": "current",
        "topic": ", ".join(topics),
        "population": _population(specific),
        "short_description": clean_policy_text(specific.get("text")),
        # The general rationale is the one to show; the specific one is the
        # API's fallback for it.
        "rationale": clean_policy_text(general.get("rationale"))
        or clean_policy_text(specific.get("rationale")),
        "clinical_considerations": clean_policy_text(general.get("clinical")),
        "url": (
            f"{RECOMMENDATION_WEB_BASE}{alias}"
            if re.fullmatch(r"[A-Za-z0-9_-]+", alias)
            else ""
        ),
        "date_issued": str(general.get("pubDate") or general.get("topicYear") or ""),
        "raw": specific,
    }


def _extract_live_records(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The recommendations in the documented API response
    (``specificRecommendations`` joined to ``generalRecommendations``)."""
    generals = payload.get("generalRecommendations")
    categories = payload.get("categories")
    generals = generals if isinstance(generals, dict) else {}
    categories = categories if isinstance(categories, dict) else {}
    records = []
    for specific in payload["specificRecommendations"]:
        if not isinstance(specific, dict):
            continue
        general = generals.get(str(specific.get("general")))
        record = _live_record(
            specific, general if isinstance(general, dict) else {}, categories
        )
        if record["id"] and record["title"]:
            records.append(record)
    return records


def _extract_records(payload: Any) -> List[Dict[str, Any]]:
    """Pull a list of normalized recommendation dicts out of an API payload."""
    if isinstance(payload, dict) and isinstance(
        payload.get("specificRecommendations"), list
    ):
        return _extract_live_records(payload)
    return [
        _coerce_record(item)
        for item in _find_record_list(payload)
        if isinstance(item, dict)
    ]


class USPSTFClient:
    """Async client for the USPSTF Prevention TaskForce API."""

    def __init__(
        self,
        api_url: Optional[str] = None,
        timeout: float = FETCH_TIMEOUT,
        api_key: Optional[str] = None,
    ):
        self.api_url = api_url or _get_api_url()
        self.api_key = api_key if api_key is not None else _get_api_key()
        self.timeout = timeout
        # Why the last sync stored nothing from the API, or None.
        self.error: Optional[USPSTFError] = None

    async def fetch(
        self, filters: Optional[Dict[str, str]] = None
    ) -> List[Dict[str, Any]]:
        """Every recommendation the API returns, normalized.

        ``filters`` are the API's own search parameters (age, sex, grade).
        Raises USPSTFKeyError when the key is missing or not accepted, and
        USPSTFError for any other failure, an empty answer included.
        """
        if not self.api_key:
            raise USPSTFKeyError(f"{API_KEY_ENV} is not set")
        params = {**(filters or {}), "key": self.api_key}
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        try:
            async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=self.timeout),
                headers=headers,
                trust_env=True,
            ) as session:
                async with session.get(self.api_url, params=params) as resp:
                    if resp.status in (401, 403):
                        raise USPSTFKeyError(
                            f"the USPSTF API refused {API_KEY_ENV} "
                            f"(HTTP {resp.status})"
                        )
                    # 202 as well as 200: the API uses it for full answers.
                    if resp.status not in (200, 202):
                        raise USPSTFError(f"the USPSTF API returned HTTP {resp.status}")
                    # content_type=None: tolerate misconfigured servers that
                    # return JSON with a non-application/json header.
                    payload = await resp.json(content_type=None)
        except USPSTFError:
            raise
        except asyncio.TimeoutError:
            raise USPSTFError("the USPSTF API timed out") from None
        except ValueError:
            raise USPSTFError("the USPSTF API's answer was not JSON") from None
        except Exception as e:
            # The class only: aiohttp's messages can quote the URL.
            raise USPSTFError(
                f"the USPSTF API request failed ({type(e).__name__})"
            ) from None

        if isinstance(payload, dict) and payload.get("apiKeyWarning"):
            raise USPSTFKeyError(f"the USPSTF API did not accept {API_KEY_ENV}")
        records = _extract_records(payload)
        if not records:
            raise USPSTFError("the USPSTF API's answer had no recommendations")
        return records

    async def fetch_all_recommendations(self) -> List[Dict[str, Any]]:
        """``fetch``, with an empty list for any failure so callers can
        gracefully fall back to the cache or the bundled dataset. The reason
        is logged and kept in ``self.error``."""
        self.error = None
        try:
            records = await self.fetch()
            if len(records) < MIN_SYNC_RECORDS:
                raise USPSTFError(
                    f"the USPSTF API returned only {len(records)} recommendation(s)"
                )
            return records
        except USPSTFError as e:
            self.error = e
            logger.warning(f"USPSTF recommendations not fetched: {e}")
            return []

    async def sync_recommendations(self) -> int:
        """Refresh the local cache from the API. Returns number of records stored.

        A successful sync replaces the cache, so a recommendation the Task
        Force withdrew and the bundled ones it supersedes both go. On
        failure, data from an earlier sync is kept as it is (0 stored); with
        none, the bundled fallback dataset is stored so the cache always has
        *something* to serve. ``self.error`` tells the two apart.
        """
        records = await self.fetch_all_recommendations()
        if records:
            return cast(int, await _store_records(records, replace=True))
        if await database_sync_to_async(lambda: cache_status().live > 0)():
            logger.info("Keeping the USPSTF recommendations from the last sync")
            return 0
        logger.info("Using bundled USPSTF fallback dataset (no data from the API)")
        records = [_coerce_record(item) for item in FALLBACK_RECOMMENDATIONS]
        return cast(int, await _store_records(records))


@dataclass(frozen=True)
class USPSTFCacheStatus:
    """What the local cache holds."""

    live: int
    bundled: int
    last_synced: Optional[datetime.datetime]


def cache_status() -> USPSTFCacheStatus:
    """How many cached recommendations came from the API and how many are the
    bundled ones, and when the API's were last synced. Reads only."""
    from django.db.models import Max

    from fighthealthinsurance.models import USPSTFRecommendation

    bundled_ids = [str(item["id"]) for item in FALLBACK_RECOMMENDATIONS]
    live = USPSTFRecommendation.objects.exclude(uspstf_id__in=bundled_ids)
    return USPSTFCacheStatus(
        live=live.count(),
        bundled=USPSTFRecommendation.objects.filter(uspstf_id__in=bundled_ids).count(),
        last_synced=live.aggregate(last=Max("last_synced"))["last"],
    )


@database_sync_to_async
def _store_records(records: Iterable[Dict[str, Any]], replace: bool = False) -> int:
    """Persist normalized records into the USPSTFRecommendation table. With
    ``replace``, rows not among them are deleted in the same transaction.

    Imports the model lazily so the API client can be imported in contexts
    where Django isn't fully configured (e.g. unit-test bootstrapping).
    """
    from fighthealthinsurance.models import USPSTFRecommendation

    stored = set()
    with transaction.atomic():
        for record in records:
            if not record.get("id"):
                continue
            USPSTFRecommendation.objects.update_or_create(
                uspstf_id=record["id"], defaults=_record_to_defaults(record)
            )
            stored.add(record["id"])
        if replace and stored:
            USPSTFRecommendation.objects.exclude(uspstf_id__in=stored).delete()
    return len(stored)


def _row_to_dict(row: Any) -> Dict[str, Any]:
    """Render a USPSTFRecommendation row as a plain dict."""
    return {
        "id": row.uspstf_id,
        "title": row.title,
        "grade": row.grade,
        "status": row.status,
        "topic": row.topic,
        "population": row.population,
        "short_description": row.short_description,
        "rationale": row.rationale,
        "clinical_considerations": row.clinical_considerations,
        "url": row.url,
        "date_issued": row.date_issued,
    }


_SEARCHABLE_FIELDS = (
    "title",
    "topic",
    "population",
    "short_description",
    "rationale",
    "clinical_considerations",
)


def _ensure_cache_loaded() -> None:
    """If the cache is empty, seed it from the bundled fallback dataset.

    A full API sync is async; doing it synchronously here would block the
    request thread. The fallback gives us a usable result immediately while
    the periodic sync (or an explicit management command) refreshes the real
    data in the background. The seed is wrapped in a transaction so two
    concurrent callers can't both insert duplicates.
    """
    from fighthealthinsurance.models import USPSTFRecommendation

    if USPSTFRecommendation.objects.exists():
        return
    logger.info("Seeding USPSTFRecommendation cache from bundled fallback dataset")
    with transaction.atomic():
        if USPSTFRecommendation.objects.exists():
            return
        for item in FALLBACK_RECOMMENDATIONS:
            record = _coerce_record(item)
            USPSTFRecommendation.objects.update_or_create(
                uspstf_id=record["id"], defaults=_record_to_defaults(record)
            )


def _grade_priority_case() -> Any:
    """Annotation that orders results A < B < C < D < I < unknown."""
    from django.db.models import Case, IntegerField, Value, When

    return Case(
        When(grade="A", then=Value(0)),
        When(grade="B", then=Value(1)),
        When(grade="C", then=Value(2)),
        When(grade="D", then=Value(3)),
        When(grade="I", then=Value(4)),
        default=Value(5),
        output_field=IntegerField(),
    )


def search_recommendations(
    query: str = "",
    grade: str = "",
    topic: str = "",
    limit: int = 5,
) -> List[Dict[str, Any]]:
    """Search the cached USPSTF recommendations.

    Args:
        query: free-text search applied to title/topic/population/description.
        grade: filter to a specific letter grade (A/B/C/D/I).
        topic: substring match against the topic field.
        limit: maximum results to return (1-25).

    Returns:
        A list of recommendation dicts ordered by grade (A first) then title.
    """
    from django.db.models import Q

    from fighthealthinsurance.models import USPSTFRecommendation

    _ensure_cache_loaded()

    qs = USPSTFRecommendation.objects.all()
    grade = _normalize_grade(grade)
    if grade:
        qs = qs.filter(grade=grade)
    if topic:
        qs = qs.filter(topic__icontains=topic)

    # Push free-text term filtering down to the database: each term must appear
    # in at least one searchable field (AND across terms, OR across fields).
    for term in (t.strip() for t in (query or "").split() if t.strip()):
        field_match = Q()
        for field in _SEARCHABLE_FIELDS:
            field_match |= Q(**{f"{field}__icontains": term})
        qs = qs.filter(field_match)

    qs = qs.annotate(_grade_priority=_grade_priority_case()).order_by(
        "_grade_priority", "title"
    )

    try:
        limit_int = max(1, min(int(limit), 25))
    except (TypeError, ValueError):
        limit_int = 5
    return [_row_to_dict(r) for r in qs[:limit_int]]


# What a code's topic keywords are looked for in. Not the long texts: a
# recommendation's clinical considerations mention many conditions it is not
# about.
_TOPIC_FIELDS = ("title", "topic")


# Conservative mapping from preventive ICD-10 / CPT codes (matched as prefixes)
# to USPSTF topic keywords. Prefixes are written in their canonical dotted form
# for readability; both the prefix and the incoming code are normalized
# (uppercased, dots/whitespace stripped) by ``_strip_code_punct`` before
# comparison, so denials that reference either "Z12.11" or "Z1211" both match.
_CODE_TOPIC_KEYWORDS: List[Tuple[str, List[str]]] = [
    ("Z12.11", ["colorectal"]),  # Colon screening
    ("Z12.31", ["breast"]),  # Routine mammogram
    ("Z11.4", ["hiv"]),
    ("Z12.4", ["cervical"]),
    ("Z13.1", ["diabetes"]),
    ("Z13.6", ["cardiovascular"]),
    ("Z12.2", ["lung"]),  # Respiratory-organ screening (lung), not colorectal
    ("Z11.3", ["hiv"]),
    ("Z32.2", ["pregnancy", "perinatal"]),
    ("99401", ["counseling"]),
    ("99403", ["counseling"]),
    ("G0297", ["lung"]),  # Lung CT screening
    ("77067", ["breast"]),  # Screening mammography
    ("45378", ["colorectal"]),  # Diagnostic colonoscopy
    ("45380", ["colorectal"]),
    ("82270", ["colorectal"]),  # FOBT
]


def _strip_code_punct(code: str) -> str:
    """Normalize a CPT/ICD-10 code for prefix matching: uppercase, no dots/spaces."""
    return re.sub(r"[.\s]", "", (code or "").strip().upper())


def find_recommendations_for_codes(
    codes: Iterable[str],
    limit: int = 5,
    grades: Iterable[str] = ("A", "B"),
) -> List[Dict[str, Any]]:
    """Match preventive ICD-10 / CPT codes to USPSTF recommendations.

    The mapping is deliberately conservative: it keys off well-known topic
    keywords associated with the most common preventive codes. By default we
    only return A/B-graded recommendations because those are the ones backed
    by an ACA cost-sharing mandate, which is the whole point of using this
    helper from the denial classifier. Pass ``grades=()`` to disable the grade
    filter entirely.

    Codes are normalized (uppercased, dots stripped) before comparison so the
    same mapping covers both "Z12.11" and "Z1211"-style inputs. Returns up to
    ``limit`` matched recommendations; an empty list when nothing matches.
    """
    from django.db.models import Q

    from fighthealthinsurance.models import USPSTFRecommendation

    keywords: List[str] = []
    seen_keywords: set = set()
    normalized_prefixes = [
        (_strip_code_punct(prefix), kws) for prefix, kws in _CODE_TOPIC_KEYWORDS
    ]
    for code in codes:
        normalized = _strip_code_punct(code)
        if not normalized:
            continue
        for prefix, kws in normalized_prefixes:
            if normalized.startswith(prefix):
                for kw in kws:
                    if kw not in seen_keywords:
                        seen_keywords.add(kw)
                        keywords.append(kw)
                break

    if not keywords:
        return []

    _ensure_cache_loaded()

    # Single DB query: the title or topic contains any of the keywords. This
    # avoids both the N+1 of per-keyword searches and the row-count cap that
    # ``search_recommendations`` would impose on the candidate pool.
    keyword_match = Q()
    for keyword in keywords:
        for field in _TOPIC_FIELDS:
            keyword_match |= Q(**{f"{field}__icontains": keyword})

    qs = USPSTFRecommendation.objects.filter(keyword_match)
    grade_set = {g.upper() for g in grades if g}
    if grade_set:
        qs = qs.filter(grade__in=grade_set)
    qs = qs.annotate(_grade_priority=_grade_priority_case()).order_by(
        "_grade_priority", "title"
    )

    try:
        limit_int = max(1, int(limit))
    except (TypeError, ValueError):
        limit_int = 5
    return [_row_to_dict(r) for r in qs[:limit_int]]


def format_recommendation(rec: Dict[str, Any]) -> str:
    """Format a single recommendation for inclusion in an LLM prompt or appeal."""
    parts: List[str] = []
    title = rec.get("title")
    grade = rec.get("grade")
    if title and grade:
        parts.append(f"{title} (Grade {grade})")
    elif title:
        parts.append(str(title))
    if rec.get("population"):
        parts.append(f"Population: {rec['population']}")
    if rec.get("short_description"):
        parts.append(f"Recommendation: {rec['short_description']}")
    if rec.get("rationale"):
        parts.append(f"Rationale: {_excerpt(rec['rationale'], PROMPT_TEXT_CHARS)}")
    if rec.get("clinical_considerations"):
        considerations = _excerpt(rec["clinical_considerations"], PROMPT_TEXT_CHARS)
        parts.append(f"Clinical considerations: {considerations}")
    if rec.get("date_issued"):
        parts.append(f"Date issued: {rec['date_issued']}")
    if rec.get("url"):
        parts.append(f"URL: {rec['url']}")
    return "\n".join(parts)


def get_uspstf_info(query: Dict[str, Any]) -> str:
    """Return a human/LLM-friendly summary of matching USPSTF recommendations.

    query example: ``{"query": "colon cancer", "grade": "A", "limit": 3}``.
    ``query`` is the free-text search; ``topic`` is a separate substring
    filter on the topic field; ``grade`` filters to a single letter.

    The output mirrors the style of :func:`get_medicaid_info` so the chat
    surface stays consistent.
    """
    text_query = (query.get("query") or "").strip()
    grade = (query.get("grade") or "").strip()
    topic = (query.get("topic") or "").strip()
    limit = query.get("limit") or 5

    results = search_recommendations(
        query=text_query, grade=grade, topic=topic, limit=limit
    )
    if not results:
        descriptor = text_query or topic or grade or "your query"
        return f"No USPSTF recommendations found matching {descriptor}."

    intro = (
        "USPSTF recommendations are evidence-based preventive service ratings. "
        "Under the ACA, services with an A or B grade generally must be covered "
        "without cost-sharing by non-grandfathered private plans, the marketplace, "
        "and Medicaid expansion populations.\n"
    )
    blocks = [format_recommendation(r) for r in results]
    return intro + "\n\n".join(blocks)


# Header used on the formatted USPSTF context block injected into appeal
# prompts. Kept as a module-level constant so the appeal-prompt builder and
# tests can reference the exact text without duplicating it.
USPSTF_APPEAL_CONTEXT_HEADER = (
    "USPSTF preventive-service recommendations relevant to this denial. "
    "Under the ACA, non-grandfathered private plans, the marketplace, and "
    "Medicaid expansion populations generally must cover Grade A or B "
    "preventive services without cost-sharing. Cite the specific "
    "recommendation (title, grade, source URL) when arguing this point; "
    "do not assert ACA coverage for non-A/B services."
)


def get_uspstf_context_for_denial(denial: Any) -> str:
    """Compute a USPSTF preventive-services context block for a denial.

    Extracts CPT/HCPCS and ICD-10 codes from the denial's text fields, maps
    them to USPSTF topics via :func:`find_recommendations_for_codes`, and
    returns a formatted context string suitable for inclusion in an appeal
    prompt. Returns an empty string when no preventive codes are present
    or no matching recommendations are found.

    This is the appeal-generation counterpart to :func:`get_uspstf_info`,
    which is wired into the chat surface. It runs as a cheap synchronous
    ORM lookup wrapped via ``database_sync_to_async`` in the gather block.
    """
    from fighthealthinsurance.medical_code_extractor import (
        collect_denial_text,
        extract_icd10_codes,
        extract_procedure_codes,
    )

    combined = collect_denial_text(
        denial,
        "denial_text",
        "procedure",
        "diagnosis",
        "candidate_procedure",
        "verified_procedure",
        "candidate_diagnosis",
        "verified_diagnosis",
    )
    if not combined:
        return ""

    codes = extract_procedure_codes(combined) | extract_icd10_codes(combined)
    if not codes:
        return ""

    try:
        recs = find_recommendations_for_codes(codes, limit=5)
    except Exception as e:
        logger.opt(exception=True).debug(f"USPSTF context lookup failed: {e}")
        return ""

    if not recs:
        return ""

    blocks = [format_recommendation(r) for r in recs]
    return USPSTF_APPEAL_CONTEXT_HEADER + "\n\n" + "\n\n".join(blocks)


__all__ = [
    "API_KEY_ENV",
    "DEFAULT_API_URL",
    "FALLBACK_RECOMMENDATIONS",
    "USPSTFClient",
    "USPSTFError",
    "USPSTFKeyError",
    "USPSTF_APPEAL_CONTEXT_HEADER",
    "cache_status",
    "find_recommendations_for_codes",
    "format_recommendation",
    "get_uspstf_context_for_denial",
    "get_uspstf_info",
    "search_recommendations",
]
