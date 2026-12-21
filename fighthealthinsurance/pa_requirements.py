"""
Payer prior authorization requirement lookup.

This module helps Fight Health Insurance answer two questions for any denial
that includes CPT/HCPCS codes:

  1. Was prior authorization actually required for this code under this
     payer's published rules?
  2. If so, what coverage criteria document and submission channel applied?

It indexes payer-published PA requirement / advance notification PDFs (e.g.,
UnitedHealthcare's plan-specific PA requirement lists) into the
``PayerPriorAuthRequirement`` model. Callers either pass an explicit list of
codes or hand in a ``Denial`` and we extract the codes from its text.

The output is rendered as a context block that can be injected into appeal-
generation prompts or chat tool responses, so the LLM can ground its
arguments in the carrier's own published rules (e.g., "UHC's published list
shows code 95810 requires PA via UHCprovider.com").
"""

from __future__ import annotations

import re
import time
from datetime import date
from functools import lru_cache
from typing import Dict, Iterable, Iterator, List, Optional, Sequence, Set, Tuple

from django.db.models import Q
from loguru import logger

from fighthealthinsurance.medical_code_extractor import collect_denial_text
from fighthealthinsurance.models import (
    Denial,
    InsuranceCompany,
    InsuranceCompanyNameReview,
    InsurancePlan,
    LineOfBusiness,
    PayerPriorAuthRequirement,
)

# CPT (5 digits, e.g. 95810) or HCPCS Level II.
#
# HCPCS Level II is restricted to the prefix subset that's actually in active
# use (A,B,C,D,E,G,H,J,K,L,P,Q,R,S,T,V). F/I/M/N/O/U are intentionally
# excluded — they're either retired, never assigned, or overlap heavily with
# ICD-10 musculoskeletal/respiratory diagnosis codes (e.g. ICD-10 ``M54.50``
# becomes ``M5450`` when OCR drops the period, which would otherwise look
# like a HCPCS code). Adding F/I/M/N/O back would re-introduce that
# false-positive risk.
_CPT_HCPCS_PATTERN = re.compile(
    r"\b(?:(?P<cpt>\d{5})|(?P<hcpcs>[ABCDEGHJKLPQRSTV]\d{4}))(?:[-\s]?[A-Z0-9]{2})?\b"
)

# Used to detect ICD-10 codes with their canonical period so we can strip
# them from text before HCPCS extraction (defends against e.g. ``J45.20``
# being mis-extracted as HCPCS J4520 if the period survives the regex).
_ICD10_DOTTED_PATTERN = re.compile(r"\b[A-TV-Z][0-9][0-9AB]\.[0-9A-TV-Z]{1,4}\b")

_LOB_PATTERN_MAP = (
    (
        LineOfBusiness.DSNP,
        re.compile(r"\bdsnp\b|dual[\s-]*special[\s-]*needs", re.IGNORECASE),
    ),
    (
        LineOfBusiness.MEDICARE_ADVANTAGE,
        re.compile(r"medicare\s*(?:advantage|adv)\b|\bma\s*plan\b", re.IGNORECASE),
    ),
    (
        LineOfBusiness.MEDICAID,
        re.compile(r"\bmedicaid\b|community\s*plan", re.IGNORECASE),
    ),
    (
        LineOfBusiness.EXCHANGE,
        re.compile(
            r"marketplace|exchange|individual\s*&?\s*family|aca\s*plan",
            re.IGNORECASE,
        ),
    ),
    (
        LineOfBusiness.COMMERCIAL,
        re.compile(
            r"\bcommercial\b|employer[-\s]*sponsored|group\s*health\s*plan",
            re.IGNORECASE,
        ),
    ),
)


def extract_cpt_hcpcs_codes(text: Optional[str]) -> List[str]:
    """
    Extract CPT and HCPCS Level II codes from free-form text.

    Returns a de-duplicated list preserving first-occurrence order so the
    caller can prioritize the codes most prominent in the denial.

    ICD-10 diagnosis codes that share the HCPCS shape are partially filtered
    out: dotted ICD-10 codes (e.g. ``J45.20``) are removed from the input
    before scanning, and any HCPCS-shaped match whose compact form *also*
    appears as a dotted ICD-10 code elsewhere in the text is dropped. The
    HCPCS prefix subset itself is also restricted to the active CMS
    Level II letters (excluding F/I/M/N/O/U) which catches OCR'd
    musculoskeletal/symptom ICD-10 codes (``M54.50``, ``N18.6``, ``U07.1``).

    Compact-only ICD-10 codes (e.g. an OCR'd ``J4520`` with no dotted
    counterpart in the same text) are *not* filtered: ``J4520`` and HCPCS
    ``J4520`` are genuinely indistinguishable without surrounding context,
    so any disambiguation has to happen upstream (the caller can supply
    ``denial.diagnosis``-derived ICD-10 codes separately if needed).
    """
    if not text:
        return []

    icd10_compact: Set[str] = {
        m.group(0).replace(".", "").upper()
        for m in _ICD10_DOTTED_PATTERN.finditer(text)
    }
    cleaned_text = _ICD10_DOTTED_PATTERN.sub(" ", text)

    seen: Set[str] = set()
    out: List[str] = []
    for match in _CPT_HCPCS_PATTERN.finditer(cleaned_text):
        hcpcs = match.group("hcpcs")
        code = (match.group("cpt") or hcpcs or "").upper()
        if not code or code in seen:
            continue
        if hcpcs and code in icd10_compact:
            continue
        seen.add(code)
        out.append(code)
    return out


def resolve_insurance_company_by_name(
    payer: Optional[str],
) -> Optional[InsuranceCompany]:
    """
    Resolve a free-form payer name to an ``InsuranceCompany`` row by
    iexact match on ``name``, then by *exact* (case-insensitive) match
    against an alt-name, then by what staff matched the name to
    (``InsuranceCompanyNameReview``), then by the company's stored ``regex``
    pattern. Returns None when the name is empty or no row matches.

    Matching is intentionally strict on both the canonical name and the
    alt-name list — substring matches across either dimension would
    mis-resolve closely-named carriers (e.g. "UnitedHealthcare Community
    Plan" should NOT match an alt-name of "UHC" registered against a
    different carrier just because the substring appears).

    Query strategy: the canonical-name path is a single indexed lookup.
    The alt-name fallback pushes a substring filter
    (``alt_names__icontains``) to the database so we don't pull every
    company into Python just to compare strings; the line-exact check
    still happens in Python to preserve the strict "one alt-name line
    must equal the payer string" semantics. The regex fallback excludes
    rows with an empty ``regex`` column at the database level, then
    applies each surviving pattern in Python. Fallback paths emit
    ``logger.debug`` timing so we can observe how often each path is
    taken in production.
    """
    return (
        exact_company_for_name(payer)
        or InsuranceCompanyNameReview.matched_company(payer)
        or next(regex_companies_for_name(payer), None)
    )


def exact_company_for_name(payer: Optional[str]) -> Optional[InsuranceCompany]:
    """The company whose name, or one of whose alt-name lines, is ``payer``
    (the first two stages of ``resolve_insurance_company_by_name``)."""
    payer_clean = (payer or "").strip()
    if not payer_clean:
        return None

    company = InsuranceCompany.objects.filter(name__iexact=payer_clean).first()
    if company is not None:
        return company

    payer_lower = payer_clean.lower()

    # ``logger.opt(lazy=True)`` skips the format-string interpolation and
    # the ``perf_counter`` diff entirely when the DEBUG sink is filtered
    # out, so the instrumentation costs ~one ``perf_counter`` call per
    # resolve invocation in production rather than building a formatted
    # message that's thrown away.
    alt_start = time.perf_counter()
    alt_candidates = InsuranceCompany.objects.exclude(alt_names="").filter(
        alt_names__icontains=payer_clean
    )
    for candidate in alt_candidates.iterator():
        if not candidate.alt_names:
            continue
        for alt in candidate.alt_names.splitlines():
            alt_norm = alt.strip().lower()
            if alt_norm and alt_norm == payer_lower:
                logger.opt(lazy=True).debug(
                    "resolve_insurance_company_by_name: alt-name fallback hit "
                    "for a {}-character name -> company id {} in {:.1f} ms",
                    lambda p=payer_clean: len(p),
                    lambda c=candidate: c.id,
                    lambda s=alt_start: (time.perf_counter() - s) * 1000,
                )
                return candidate
    logger.opt(lazy=True).debug(
        "resolve_insurance_company_by_name: alt-name fallback miss for "
        "a {}-character name in {:.1f} ms",
        lambda p=payer_clean: len(p),
        lambda s=alt_start: (time.perf_counter() - s) * 1000,
    )
    return None


def regex_companies_for_name(payer: Optional[str]) -> Iterator[InsuranceCompany]:
    """Each company whose stored pattern finds itself in ``payer``: the last
    stage of ``resolve_insurance_company_by_name``, which takes the first."""
    payer_clean = (payer or "").strip()
    if not payer_clean:
        return

    # Last resort: try the compiled ``regex`` field on each company,
    # excluding any candidate whose ``negative_regex`` matches. Mirrors
    # the established pattern in
    # ``common_view_logic.AppealsBackendHelper._match_insurance_company``
    # so the two resolvers stay consistent. The candidate list itself is
    # cached behind a 5-minute bucket (see ``_regex_candidates``) so we
    # avoid both the full-table scan and the per-row regex re-compile on
    # every call.
    regex_start = time.perf_counter()
    regex_scanned = 0
    for candidate_id, regex, negative in _regex_candidates(_resolver_cache_bucket()):
        if regex is None:
            continue
        regex_scanned += 1
        try:
            if not regex.search(payer_clean):
                continue
            if (
                negative is not None
                and negative.pattern
                and negative.search(payer_clean)
            ):
                continue
            # The cache snapshot can outlive a row that was deleted in
            # between cache-build and now. Skip stale IDs rather than
            # silently returning ``None`` as if it were a successful
            # match. Bind to a fresh name so mypy doesn't compare the
            # ``InsuranceCompany | None`` type here against the
            # alt-name loop's ``InsuranceCompany``-typed ``candidate``.
            resolved = InsuranceCompany.objects.filter(pk=candidate_id).first()
            if resolved is None:
                continue
            logger.opt(lazy=True).debug(
                "resolve_insurance_company_by_name: regex fallback hit for "
                "a {}-character name -> company id {} after {} pattern(s) in {:.1f} ms",
                lambda p=payer_clean: len(p),
                lambda c=resolved: c.id,
                lambda n=regex_scanned: n,
                lambda s=regex_start: (time.perf_counter() - s) * 1000,
            )
        except Exception as e:
            logger.opt(exception=True).debug(
                f"Error applying regex for company {candidate_id}: {e}"
            )
            continue
        yield resolved
    logger.opt(lazy=True).debug(
        "resolve_insurance_company_by_name: regex fallback finished for "
        "a {}-character name after {} pattern(s) in {:.1f} ms",
        lambda p=payer_clean: len(p),
        lambda n=regex_scanned: n,
        lambda s=regex_start: (time.perf_counter() - s) * 1000,
    )


_RESOLVER_CACHE_TTL_SECONDS = 300


def _resolver_cache_bucket() -> int:
    """Coarse time bucket so admin edits become visible within ~5 minutes."""
    return int(time.time()) // _RESOLVER_CACHE_TTL_SECONDS


@lru_cache(maxsize=4)
def _regex_candidates(
    bucket: int,
) -> Tuple[Tuple[int, "re.Pattern[str]", Optional["re.Pattern[str]"]], ...]:
    """Return ``[(id, regex, negative_regex)]`` tuples for the resolver.

    Caching the compiled regex objects per 5-minute bucket avoids both the
    full table scan and the per-row regex recompile on every chat-tool call.
    Admin edits become visible within one bucket-rollover.
    """
    del bucket  # value embedded for cache invalidation only
    out: List[Tuple[int, "re.Pattern[str]", Optional["re.Pattern[str]"]]] = []
    # Push the empty-regex filter to the database so we don't pull every
    # InsuranceCompany row just to discard the ones without a pattern.
    for candidate in InsuranceCompany.objects.exclude(regex="").iterator():
        regex = getattr(candidate, "regex", None)
        if not regex or not getattr(regex, "pattern", ""):
            continue
        out.append((candidate.id, regex, getattr(candidate, "negative_regex", None)))
    return tuple(out)


def infer_line_of_business(denial: Denial) -> Optional[str]:
    """
    Best-effort inference of line of business from denial text and plan
    metadata. Returns None when we cannot tell.

    Note for callers: ``lookup_pa_requirements`` interprets a None LOB as
    "narrow to LOB-agnostic rules only" (rules tagged
    ``LineOfBusiness.ALL``), not "match every LOB". That's deliberate —
    surfacing a Medicare-Advantage-only rule on an unknown-LOB denial
    would mis-attribute the rule.
    """
    blob = collect_denial_text(
        denial,
        "denial_text",
        "plan_context",
        "employer_name",
        "insurance_company",
    )
    if not blob:
        return None
    for lob, pat in _LOB_PATTERN_MAP:
        if pat.search(blob):
            return lob
    return None


def lookup_pa_requirements(
    codes: Sequence[str],
    insurance_company: Optional[InsuranceCompany] = None,
    state: Optional[str] = None,
    line_of_business: Optional[str] = None,
    plan: Optional["InsurancePlan"] = None,
    on_date: Optional[date] = None,
    broaden_unknown_lob: bool = False,
) -> List[PayerPriorAuthRequirement]:
    """
    Return ``PayerPriorAuthRequirement`` rows that match any of the given
    codes for the supplied payer / plan / state / LOB context.

    Scoping rules — the unknown side narrows to *generic* rows so we don't
    leak rules across scopes when the caller can't tell:

      * ``state`` known → match rules for that state OR national rules
        (state="").  ``state`` is None/unknown → only national rules.
      * ``line_of_business`` known → match that LOB OR rules tagged "all".
        Unknown → only "all"-LOB rules, unless ``broaden_unknown_lob=True``
        in which case the LOB filter is dropped entirely.
      * ``plan`` known → match rules for that plan OR plan-agnostic
        (plan IS NULL).  Unknown → only plan-agnostic rules.
      * Codes match either via exact ``cpt_hcpcs_code`` or
        ``code_range_start..code_range_end`` (inclusive, alphanumeric compare).
      * ``insurance_company`` None searches across all payers (callers that
        require payer-attribution must pre-resolve and not pass None).
      * Date filter (defaults to today) excludes expired or not-yet-effective
        rules.
    """
    if not codes:
        return []

    on_date = on_date or date.today()
    qs = PayerPriorAuthRequirement.objects.all()

    if insurance_company is not None:
        qs = qs.filter(insurance_company=insurance_company)

    code_q = Q()
    has_clause = False
    for code in codes:
        normalized = (code or "").upper().strip()
        if not normalized:
            continue
        code_q |= Q(cpt_hcpcs_code=normalized)
        code_q |= Q(
            code_range_start__lte=normalized,
            code_range_end__gte=normalized,
            code_range_start__gt="",
        )
        has_clause = True
    if not has_clause:
        return []
    qs = qs.filter(code_q)

    if state:
        qs = qs.filter(Q(state__iexact=state) | Q(state=""))
    else:
        qs = qs.filter(state="")

    if line_of_business:
        qs = qs.filter(
            Q(line_of_business=line_of_business)
            | Q(line_of_business=LineOfBusiness.ALL)
        )
    elif not broaden_unknown_lob:
        qs = qs.filter(line_of_business=LineOfBusiness.ALL)
    # When broaden_unknown_lob is True and the caller couldn't infer a LOB,
    # don't filter on it at all — surface every applicable rule and let
    # the caller (typically the chat tool) disambiguate. The denial-driven
    # path keeps the conservative default so PA context isn't mis-attributed
    # in appeal-letter prompts.

    if plan is not None:
        qs = qs.filter(Q(plan=plan) | Q(plan__isnull=True))
    else:
        qs = qs.filter(plan__isnull=True)

    qs = qs.filter(Q(effective_date__isnull=True) | Q(effective_date__lte=on_date))
    qs = qs.filter(Q(end_date__isnull=True) | Q(end_date__gte=on_date))

    # Avoid select_related on insurance_company / plan: the regex_field
    # library raises ValidationError when those rows have a NULL regex
    # column (a real possibility because some seed data omits negative_regex).
    # Result sets here are small (typically a handful of rules per denial),
    # so the extra per-row fetches are negligible.
    return list(qs.distinct())


def _matches_any_requirement(
    code: str, requirements: Iterable[PayerPriorAuthRequirement]
) -> bool:
    return any(req.covers_code(code) for req in requirements)


def format_pa_context(
    requirements: Iterable[PayerPriorAuthRequirement],
    requested_codes: Optional[Sequence[str]] = None,
    include_unmatched: bool = True,
) -> str:
    """
    Render a list of PA requirements as a readable context block for ML
    prompts. Returns an empty string when there is nothing actionable to say.

    ``include_unmatched`` adds a line naming requested codes our index has no
    rule for. That is a note about our own index, not something the payer
    said, so the appeal prompt leaves it out: letters read it as the payer's
    word, or as proof no prior authorization was needed.
    """
    requirements_list = list(requirements)
    unmatched: List[str] = []
    if requested_codes and include_unmatched:
        unmatched = [
            code
            for code in requested_codes
            if not _matches_any_requirement(code, requirements_list)
        ]

    if not requirements_list and not unmatched:
        return ""

    lines: List[str] = [
        "Payer prior authorization requirements (from carrier-published PA lists):"
    ]

    for req in requirements_list:
        code_label = req.cpt_hcpcs_code or (
            f"{req.code_range_start}-{req.code_range_end}"
            if req.code_range_start and req.code_range_end
            else "(category)"
        )
        # Build a complete verb phrase so the final sentence reads cleanly
        # whether the rule requires PA, just notification, or neither —
        # avoids awkward "requires NOTIFICATION (not full PA) prior
        # authorization" double-up.
        if not req.requires_pa:
            verb_phrase = "does NOT require prior authorization"
        elif req.notification_only:
            verb_phrase = "requires advance notification (not full prior authorization)"
        else:
            verb_phrase = "REQUIRES prior authorization"
        scope_parts = [f"LOB={req.get_line_of_business_display()}"]
        if req.state:
            scope_parts.append(f"state={req.state}")
        if req.plan_id:
            try:
                plan = req.plan
                if plan is not None:
                    scope_parts.append(f"plan={plan.plan_name}")
            except Exception as e:
                logger.opt(exception=True).debug(
                    f"Could not load plan {req.plan_id} for PA requirement {req.id}: {e}"
                )
        scope = ", ".join(scope_parts)
        lines.append(
            f"- {req.insurance_company.name}: code {code_label} {verb_phrase} ({scope})."
        )
        if req.code_description:
            lines.append(f"    Description: {req.code_description}")
        if req.pa_category:
            lines.append(f"    Category: {req.pa_category}")
        if req.criteria_reference:
            lines.append(f"    Coverage criteria: {req.criteria_reference}")
        if req.criteria_url:
            lines.append(f"    Criteria URL: {req.criteria_url}")
        if req.submission_channel:
            lines.append(f"    Submission channel: {req.submission_channel}")
        if req.source_document:
            date_part = (
                f" (effective {req.source_document_date.isoformat()})"
                if req.source_document_date
                else ""
            )
            lines.append(f"    Source: {req.source_document}{date_part}")
        if req.notes:
            lines.append(f"    Notes: {req.notes}")

    if unmatched:
        lines.append(
            "- No published PA rule was found in this payer's indexed list for: "
            + ", ".join(sorted(set(c.upper() for c in unmatched)))
            + ". Treat this as 'not in our index' rather than confirmation that PA was not required."
        )

    return "\n".join(lines)


def _denial_lookup(
    denial: Denial,
) -> Tuple[List[PayerPriorAuthRequirement], List[str]]:
    """
    Run a PA lookup against a Denial and return ``(requirements, codes)``.

    Returns ``([], [])`` when the denial has no procedure codes, no
    identifiable payer, or the lookup fails. The payer guard is critical:
    without it we would search across all carriers and surface rules from
    the wrong insurer in payer-attributed appeal context.
    """
    combined = collect_denial_text(
        denial,
        "denial_text",
        "procedure",
        "candidate_procedure",
        "verified_procedure",
    )
    if not combined:
        return [], []

    codes = extract_cpt_hcpcs_codes(combined)
    if not codes:
        return [], []

    insurance_company = getattr(denial, "insurance_company_obj", None)
    if insurance_company is None:
        # Fall back to the free-text insurer field; if that doesn't resolve
        # to a known carrier, refuse the lookup so we don't bleed rules
        # across payers. Return empty codes too so the caller doesn't
        # emit a misleading "no rule found in this payer's list" message.
        insurance_company = resolve_insurance_company_by_name(
            getattr(denial, "insurance_company", None)
        )
        if insurance_company is None:
            return [], []

    line_of_business = infer_line_of_business(denial)
    state = (getattr(denial, "state", "") or "").upper().strip() or None
    plan = getattr(denial, "insurance_plan_obj", None)
    # ``Denial.denial_date`` is a real DateField; ``date_of_service`` is a
    # free-form CharField, so we don't try to parse it here.
    on_date = getattr(denial, "denial_date", None)

    try:
        requirements = lookup_pa_requirements(
            codes=codes,
            insurance_company=insurance_company,
            state=state,
            line_of_business=line_of_business,
            plan=plan,
            on_date=on_date,
        )
    except Exception as e:
        # Return empty codes too so the caller emits no context block at all.
        # Keeping ``codes`` here would make ``format_pa_context`` emit the
        # "no published PA rule found in this payer's indexed list" line,
        # which implies the DB was queried and returned nothing — but the
        # query failed, so we don't actually know.
        logger.opt(exception=True).debug(f"PA requirement lookup failed: {e}")
        return [], []

    return requirements, codes


def get_pa_context_for_denial(denial: Denial) -> str:
    """
    Compute a PA-requirement context string for a denial.

    Extracts CPT/HCPCS codes from the denial text and procedure fields,
    looks them up against the payer's indexed PA rules, and returns a
    formatted context block. Returns an empty string when no codes are
    found or no rules match.
    """
    requirements, codes = _denial_lookup(denial)
    if not codes:
        return ""
    return format_pa_context(
        requirements, requested_codes=codes, include_unmatched=False
    )


# Category-keyed clarifying questions. Each entry is a list of
# ``(question, default_answer)`` tuples in the same shape used by
# ``MLAppealQuestionsHelper`` so they can be merged into the denial's
# ``generated_questions`` directly. Keys match ``pa_category`` values used
# in the seed data — adding a new category here is the only step needed
# to surface PA-aware questions for it.
_PA_CATEGORY_QUESTIONS: Dict[str, List[Tuple[str, str]]] = {
    "Genetic and Molecular Testing": [
        (
            "Did the patient receive genetic counseling from a qualified provider before testing?",
            "",
        ),
        (
            "What personal or family history of cancer triggered the test order?",
            "",
        ),
        (
            "Will the result change clinical management (treatment, surveillance, or screening)?",
            "",
        ),
    ],
    "Sleep Medicine": [
        (
            "Has the patient completed a validated sleep questionnaire (Epworth, STOP-BANG)?",
            "",
        ),
        (
            "Does the patient have witnessed apneas, loud snoring, or daytime sleepiness?",
            "",
        ),
        (
            "Has a home sleep study been attempted, or is one contraindicated?",
            "",
        ),
    ],
    "Durable Medical Equipment - CGM": [
        (
            "Is the patient on intensive insulin therapy (3+ injections/day or insulin pump)?",
            "",
        ),
        (
            "Has the patient documented frequent self-monitoring (4+ fingersticks/day)?",
            "",
        ),
        (
            "Is there a history of hypoglycemia unawareness or recurrent severe hypoglycemia?",
            "",
        ),
    ],
    "Outpatient Injectable Medication": [
        (
            "Which formulary alternatives have been tried, and what was the response or adverse reaction?",
            "",
        ),
        (
            "Is there an FDA-approved indication or established off-label use that supports this drug?",
            "",
        ),
        (
            "Will the drug be administered in a site of care covered by the plan (office vs. infusion center vs. hospital outpatient)?",
            "",
        ),
    ],
    "Advanced Outpatient Imaging": [
        (
            "What lower-cost imaging (e.g., x-ray, ultrasound) has already been performed and what did it show?",
            "",
        ),
        (
            "Are there red-flag symptoms (neurologic deficit, suspected malignancy, trauma) that justify advanced imaging?",
            "",
        ),
        (
            "How will the imaging result change management?",
            "",
        ),
    ],
    "Spine Surgery": [
        (
            "What conservative therapies (physical therapy, NSAIDs, injections) have been trialed and for how long?",
            "",
        ),
        (
            "Are there imaging findings (compression fracture, instability) that match the patient's symptoms?",
            "",
        ),
        (
            "Is there evidence of progressive neurologic deficit or intractable pain?",
            "",
        ),
    ],
    "Evaluation and Management": [
        (
            "Was the office visit billed as a routine E&M code that does not require PA under this plan?",
            "",
        ),
    ],
}

# Generic question templates used when a matched rule has no recognised
# category — keyed by sub-shape of the rule (criteria reference present,
# negative rule, notification-only, etc.).
_GENERIC_PA_QUESTION_TEMPLATES = {
    "criteria": (
        "Does the patient meet the medical-necessity criteria in {criteria}?",
        "",
    ),
    "negative_rule": (
        "Was this code billed under the same plan and line of business listed in the payer's PA list (where PA is not required)?",
        "",
    ),
    "notification": (
        "Was the payer notified per its advance-notification requirement (typically before the date of service)?",
        "",
    ),
    "submission_channel": (
        "Was the PA request submitted through the payer's published channel ({channel})?",
        "",
    ),
}


def generate_pa_questions(
    requirements: Iterable[PayerPriorAuthRequirement],
    max_questions: int = 4,
) -> List[Tuple[str, str]]:
    """
    Derive clarifying questions from matched PA requirements.

    Picks category-specific questions when the rule's ``pa_category`` matches
    a known template, otherwise falls back to generic templates keyed off
    the rule's coverage criteria, submission channel, and PA-required flag.
    De-duplicates questions and caps the list at ``max_questions``.
    """
    requirements_list = list(requirements)
    if not requirements_list:
        return []

    seen: Set[str] = set()
    out: List[Tuple[str, str]] = []

    def add(question: str, default: str = "") -> None:
        key = question.strip().lower()
        if key in seen or len(out) >= max_questions:
            return
        seen.add(key)
        out.append((question, default))

    # Prefer category-specific questions first.
    for req in requirements_list:
        if len(out) >= max_questions:
            break
        for question, default in _PA_CATEGORY_QUESTIONS.get(req.pa_category, []):
            add(question, default)

    # Fill any remaining slots with generic, rule-shape-driven questions.
    for req in requirements_list:
        if len(out) >= max_questions:
            break
        if not req.requires_pa:
            q, d = _GENERIC_PA_QUESTION_TEMPLATES["negative_rule"]
            add(q, d)
            continue
        if req.notification_only:
            q, d = _GENERIC_PA_QUESTION_TEMPLATES["notification"]
            add(q, d)
        if req.criteria_reference:
            q, d = _GENERIC_PA_QUESTION_TEMPLATES["criteria"]
            add(q.format(criteria=req.criteria_reference), d)
        if req.submission_channel and len(out) < max_questions:
            q, d = _GENERIC_PA_QUESTION_TEMPLATES["submission_channel"]
            # Trim very long channel strings so the question stays readable.
            channel = req.submission_channel.split(";")[0].strip()
            add(q.format(channel=channel), d)

    return out


def get_pa_questions_for_denial(
    denial: Denial, max_questions: int = 4
) -> List[Tuple[str, str]]:
    """
    Convenience entry point: run a PA lookup against the denial and return
    a list of clarifying questions. Returns an empty list when no rules
    match.
    """
    requirements, codes = _denial_lookup(denial)
    if not requirements:
        return []
    return generate_pa_questions(requirements, max_questions=max_questions)
