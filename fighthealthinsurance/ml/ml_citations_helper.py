import asyncio
import datetime
from typing import Any, Callable, Coroutine, List, Optional, cast

from django.utils import timezone
from loguru import logger

from fighthealthinsurance.denial_history_consent import (
    ahistory_may_be_used,
    history_may_be_used,
    still_allowed,
)
from fighthealthinsurance.cms_coverage_api import (
    NCD_CITATION_MARKER,
    get_cms_coverage_citations,
    get_lcd_citations,
    is_retired_ncd_title,
    matcher_stamp,
    without_lcd_citations,
)
from fighthealthinsurance.ecri_guidelines_helper import ECRIGuidelinesHelper
from fighthealthinsurance.extralink_context_helper import (
    ExtraLinkContextHelper,
)
from fighthealthinsurance.microsites import get_microsite
from fighthealthinsurance.ml import llm_usage, spend
from fighthealthinsurance.ml.citation_verification import (
    CHECK_BUDGET_SECONDS,
    verify_citations,
)
from fighthealthinsurance.ml.ml_router import ml_router
from fighthealthinsurance.ml.web_search_context import web_search_citations
from fighthealthinsurance.models import (
    CMSCoverageCache,
    Denial,
    GenericContextGeneration,
)
from fighthealthinsurance.utils import best_within_timelimit

# Refresh CMS coverage cache entries that are older than this. NCD
# documents change rarely, so a long TTL is fine; we just don't want
# entries to live forever in case the public URLs or titles change.
_CMS_CACHE_TTL = datetime.timedelta(days=30)


def _cached_cms_citations(value: Any) -> Optional[List[str]]:
    """The citations a fresh CMSCoverageCache field holds for the current
    NCD matcher, or None when it must be looked up again.

    The field stays a plain list of citation strings, which every version
    of this code can read. The first matcher wrote only non-empty lists
    whose citations lack NCD_CITATION_MARKER; those are looked up again. It
    never wrote an empty list, so a fresh [] is a finished lookup that found
    nothing. Whether the list is the current matcher's at all is the
    caller's check (its matcher stamp).
    """
    if not isinstance(value, list):
        return None
    if not value:
        return []
    if all(
        isinstance(c, str) and NCD_CITATION_MARKER in c
        # The title comes before the marker; the NCD's own text, quoted
        # after it, may say "retired" about something else.
        and not is_retired_ncd_title(c.split(NCD_CITATION_MARKER)[0])
        for c in value
    ):
        return list(value)
    # A retired NCD, cached before they were left out: look it up again.
    return None


def _denial_state(denial: Optional[Denial]) -> Optional[str]:
    """The state on the denial, for picking the Medicare contractor's local
    coverage policies. ``your_state`` is the column of record."""
    if denial is None:
        return None
    for field in ("your_state", "state"):
        value = getattr(denial, field, None)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


async def _may_check_citations_outside(denial: Denial) -> bool:
    """Whether citation identifiers for this denial may be sent to the
    outside registries (doi.org, NCBI, eCFR), read from the database at the
    moment of the requests rather than from the row the run started with.

    The same consent the outside citation backends get: the person allowed
    outside services (``use_external``), and has not refused the use of
    their health history (``health_history_consent`` is not False), since
    citations can be chosen from it. A missing row, or a read that fails,
    counts as no, and so does a "no" already on the row in memory.
    """
    if getattr(denial, "use_external", False) is not True:
        return False
    if getattr(denial, "health_history_consent", None) is False:
        return False
    denial_id = getattr(denial, "denial_id", None)
    if denial_id is None:
        return False
    try:
        row = (
            await Denial.objects.filter(denial_id=denial_id)
            .values("use_external", "health_history_consent")
            .afirst()
        )
    except Exception as e:
        logger.warning(
            f"Could not read consent for denial {denial_id} before checking "
            f"citations ({type(e).__name__}); not checking them"
        )
        return False
    if row is None or not row["use_external"]:
        return False
    return row["health_history_consent"] is not False


# The denial's fields whose text a DOI sent to doi.org must not overlap (see
# citation_verification.guard_text).
_CITATION_GUARD_FIELDS = (
    "denial_text",
    "health_history",
    "raw_email",
    "employer_name",
    "claim_id",
)


def _citation_guard_text(denial: Denial) -> str:
    """The person's own text on the denial, for the citation checker's
    overlap guard. Read from the row in memory; nothing here is sent."""
    parts: List[str] = []
    for field in _CITATION_GUARD_FIELDS:
        value = getattr(denial, field, None)
        if isinstance(value, str) and value:
            parts.append(value)
    return "\n".join(parts)


async def _denial_is_medicare_plan(denial: Optional[Denial]) -> bool:
    """Return True if the denial's plan_source indicates a Medicare plan.

    Medicare and Medicare Advantage denials get stronger CMS-binding
    framing in the citations we return.
    """
    if denial is None or denial.pk is None:
        return False
    try:
        return await denial.plan_source.filter(
            name__in=["Medicare Advantage", "Medicare Regular"]
        ).aexists()
    except Exception as e:
        logger.debug(f"Could not determine Medicare plan source ({type(e).__name__})")
        return False


class MLCitationsHelper:
    """Helper class for generating citations using ML models"""

    @staticmethod
    def make_score_fn(factor: Callable[[Any], float] = lambda _: 1.0):
        """
        Create a scoring function for citation results.

        Args:
            factor: A callable that takes an awaitable and returns a float multiplier

        Returns:
            A scoring function for use with best_within_timelimit
        """

        def score_fn(result: Optional[List[str]], awaitable: Any) -> float:
            multiplier = factor(awaitable)
            # Score the result based on a mixture of source and length
            if not result:
                return -1.0
            return float(len(result)) * multiplier

        return score_fn

    @classmethod
    async def generate_specific_citations(
        cls,
        denial: Denial,
        timeout: int = 60,
        used_history_sink: Optional[dict] = None,
    ) -> List[str]:
        """
        Generates patient-specific citations for an insurance denial using ML models.

        Uses detailed patient context—including denial text, plan context, and health history—along with procedure and diagnosis to retrieve citations from ML backends. Returns an empty list if all patient-specific context fields are missing or if no suitable backends are available.

        Args:
            denial: The insurance denial object containing relevant context.
            timeout: Maximum time in seconds to wait for citation generation.

        Returns:
            A list of citation strings generated by ML models.
        """
        # Normalize inputs - trim whitespace and convert to lowercase
        procedure = denial.procedure.strip().lower() if denial.procedure else ""
        diagnosis = denial.diagnosis.strip().lower() if denial.diagnosis else ""
        denial_text = denial.denial_text
        plan_context = denial.plan_context
        # The history only if they said it could be used. Citations go to a
        # model and, with use_external, to an outside provider.
        patient_context = (
            denial.health_history if await ahistory_may_be_used(denial) else None
        )
        # The decision this call actually used, for the caller deciding
        # whether the result may be stored. Reading consent again somewhere
        # else can disagree with this one: a read that fails comes back as a
        # refusal, and the next may not.
        if used_history_sink is not None:
            used_history_sink["used"] = bool(patient_context)

        if (
            (not denial_text or denial_text == "")
            and (not plan_context or plan_context == "")
            and (not patient_context or patient_context == "")
        ):
            logger.debug(
                f"Specific citations for {denial}: skipping, no patient context"
            )
            return []
        logger.debug(f"Generating specific citations for {denial}")
        result: List[str] = []
        try:
            # Get the appropriate citation backends. Citations run on
            # context-only EXTERNAL backends (Perplexity), so this must carry
            # the user's consent: without the argument the default
            # (use_external=False) returned [] unconditionally -- specific,
            # denial-text-informed citations were dead code in every
            # deployment, for consenting users too.
            full_citation_backends = ml_router.full_find_citation_backends(
                use_external=bool(denial.use_external)
            )

            # Only proceed if we have backends to use
            if not full_citation_backends:
                logger.debug("No citation backends available for generic citations")
                return []

            # Create tasks for full backends
            full_awaitables = []
            for backend in full_citation_backends:
                full_awaitables.append(
                    backend.get_citations(
                        denial_text=denial_text,
                        procedure=procedure,
                        diagnosis=diagnosis,
                        patient_context=patient_context,
                        plan_context=plan_context,
                    )
                )

            # Get the best result within the timeout
            try:
                result = (
                    await best_within_timelimit(
                        full_awaitables,
                        score_fn=cls.make_score_fn(),
                        timeout=timeout,
                    )
                    or []
                )
                logger.debug(
                    f"Got best citations within time limit: {len(result)} results"
                )
                return result
            except Exception as e:
                logger.debug(
                    f"Failed to get best citations within timelimit ({type(e).__name__})"
                )
                return []
        except Exception as e:
            logger.warning(
                f"Failed to generate specific citations ({type(e).__name__})"
            )
            return []

    @classmethod
    async def _get_supplemental_citations(
        cls,
        denial: Optional[Denial],
        procedure: str,
        diagnosis: str,
    ) -> List[str]:
        """Collect citations from non-ML sources for a procedure/diagnosis.

        Returns the concatenation of (in order):
        - microsite ``evidence_snippets`` (when the denial has a microsite_slug)
        - extralink citations for that microsite (top 3)
        - ECRI Guidelines Trust citations matched on procedure/diagnosis (top 3)
        """
        extras: List[str] = []
        if denial and denial.microsite_slug:
            try:
                microsite = get_microsite(denial.microsite_slug)
                if microsite and microsite.evidence_snippets:
                    extras.extend(microsite.evidence_snippets)
                extralink_citations = (
                    await ExtraLinkContextHelper.get_extralink_citations(
                        denial.microsite_slug,
                        max_citations=3,
                    )
                )
                if extralink_citations:
                    extras.extend(extralink_citations)
            except Exception as e:
                logger.warning(
                    f"Failed to load microsite evidence snippets/extralinks ({type(e).__name__})"
                )

        try:
            ecri_citations = await ECRIGuidelinesHelper.get_citations(
                procedure=procedure,
                diagnosis=diagnosis,
                max_citations=3,
            )
            if ecri_citations:
                extras.extend(ecri_citations)
        except Exception as e:
            logger.warning(
                f"Failed to load ECRI guideline citations ({type(e).__name__})"
            )
        return extras

    @classmethod
    async def generate_generic_citations(
        cls,
        denial: Optional[Denial] = None,
        procedure_opt: Optional[str] = None,
        diagnosis_opt: Optional[str] = None,
        timeout: int = 60,
        use_external: bool = False,
    ) -> List[str]:
        """
        Generate generic citations using ML models based only on procedure and diagnosis.
        These are cached for reuse across multiple patients with the same procedure/diagnosis.

        If the denial has a microsite_slug, also includes the microsite's evidence_snippets.

        Args:
            denial: the denial; its ``use_external`` consent governs whether
                external citation backends may be called (overriding the
                ``use_external`` argument below)
            timeout: Maximum time to wait for citation generation
            use_external: consent flag for denial-less callers; defaults to
                False so no external backend is contacted without an explicit
                opt-in

        Returns:
            List of citation strings
        """
        # Normalize inputs - trim whitespace and convert to lowercase

        if denial:
            procedure = denial.procedure.strip().lower() if denial.procedure else ""
            diagnosis = denial.diagnosis.strip().lower() if denial.diagnosis else ""
        else:
            procedure = procedure_opt.strip().lower() if procedure_opt else ""
            diagnosis = diagnosis_opt.strip().lower() if diagnosis_opt else ""

        # Skip if we don't have enough information
        if not procedure and not diagnosis:
            logger.debug(f"Missing procedure or diagnosis for generic citations")
            return []

        # Check for existing cached citations first
        result: List[str] = []
        try:
            cached = await GenericContextGeneration.objects.filter(
                procedure=procedure, diagnosis=diagnosis
            ).afirst()

            if cached:
                logger.debug(
                    f"Found {len(cached.generated_context or [])} cached generic "
                    f"citations"
                )
                # Create a new list to avoid modifying cached data
                result = list(cached.generated_context)
                extras = await cls._get_supplemental_citations(
                    denial=denial, procedure=procedure, diagnosis=diagnosis
                )
                if extras:
                    logger.debug(
                        f"Adding {len(extras)} supplemental citations to cached result"
                    )
                    result.extend(extras)
                return result
            else:
                logger.debug("No cached generic citations found")
        except Exception as e:
            logger.warning(
                f"Error fetching cached generic citations ({type(e).__name__})"
            )

        # If no cached citations exist, generate them
        try:
            # Only partial backends for generic citations -- and those are
            # context-only EXTERNAL models (Perplexity), so the user's opt-out
            # must gate them even though only procedure/diagnosis are sent:
            # that pair is still health data derived from the denial. Serving
            # a CACHED result above is fine (nothing leaves the perimeter);
            # making a fresh external call for an opted-out user is not.
            # denial=None callers use the explicit use_external argument
            # (default False: no external call without an opt-in).
            if denial:
                use_external = bool(denial.use_external)
            partial_citation_backends = (
                ml_router.partial_find_citation_backends() if use_external else []
            )

            # Only proceed if we have backends to use
            if not partial_citation_backends:
                logger.debug("No citation backends available for generic citations")
                # Even without backends, fall back to supplemental evidence
                return await cls._get_supplemental_citations(
                    denial=denial, procedure=procedure, diagnosis=diagnosis
                )

            # Create tasks for partial backends
            partial_awaitables = []
            for backend in partial_citation_backends:
                partial_awaitables.append(
                    backend.get_citations(
                        denial_text=None,
                        procedure=procedure,
                        diagnosis=diagnosis,
                        patient_context=None,
                        plan_context=None,
                    )
                )

            # Get the best result within the timeout
            try:
                logger.debug(
                    f"Generating best generic citations across "
                    f"{len(partial_awaitables)} model(s)"
                )
                result = []
                try:
                    result = (
                        await best_within_timelimit(
                            partial_awaitables,
                            score_fn=cls.make_score_fn(),
                            timeout=timeout,
                        )
                        or []
                    )
                except Exception as e:
                    logger.debug(f"Error in citation generation ({type(e).__name__})")
                    result = []

                # Cache ONLY the ML-generated citations, before the
                # supplemental extras are appended. The cache is shared
                # across patients by (procedure, diagnosis), while the extras
                # can be denial-specific (microsite evidence snippets and
                # extralinks) -- caching the combined list both leaked one
                # patient's microsite content into everyone else's citations
                # and duplicated the extras on every cache hit, since the
                # cached-read path appends them again.
                # `aupdate_or_create` is atomic against the
                # (procedure, diagnosis) unique constraint
                # (generic_ctx_proc_diag_uniq), which closes the race where
                # two concurrent cache misses could otherwise create
                # duplicate rows (the loser now refreshes the winner's row).
                if result:
                    try:
                        await GenericContextGeneration.objects.aupdate_or_create(
                            procedure=procedure,
                            diagnosis=diagnosis,
                            defaults={"generated_context": result},
                        )
                        logger.debug(f"Stored {len(result)} cached generic citations")
                    except Exception as e:
                        logger.warning(
                            f"Error caching generic citations ({type(e).__name__})"
                        )

                extras = await cls._get_supplemental_citations(
                    denial=denial, procedure=procedure, diagnosis=diagnosis
                )
                if extras:
                    logger.debug(
                        f"Adding {len(extras)} supplemental citations to generated result"
                    )
                    result.extend(extras)

                return result
            except Exception as e:
                logger.debug(
                    f"Failed to get best citations within timelimit ({type(e).__name__})"
                )
                return []
        except Exception as e:
            logger.warning(f"Failed to generate generic citations ({type(e).__name__})")
            return []

    @classmethod
    async def generate_cms_coverage_citations(
        cls,
        denial: Optional[Denial] = None,
        procedure_opt: Optional[str] = None,
        diagnosis_opt: Optional[str] = None,
        max_results: int = 3,
        state_opt: Optional[str] = None,
    ) -> List[str]:
        """Pull CMS Medicare Coverage Database citations for procedure/diagnosis:
        national coverage determinations (NCDs), then the local ones (LCDs)
        of the Medicare contractor for the denial's state, when it has one.

        NCD results are cached in CMSCoverageCache keyed by procedure+diagnosis
        with a 30-day TTL. Two parallel cached lists are kept — generic and
        Medicare-binding — and the right one is returned based on the
        denial's plan_source. LCD results depend on the state too and come
        from the client's in-memory copy of that state's list.

        ``max_results`` caps the NCDs; at most two LCDs follow them.

        Returns an empty list if procedure and diagnosis are both missing
        or the CMS API is unreachable.
        """
        if denial is not None:
            procedure = denial.procedure.strip().lower() if denial.procedure else ""
            diagnosis = denial.diagnosis.strip().lower() if denial.diagnosis else ""
        else:
            procedure = procedure_opt.strip().lower() if procedure_opt else ""
            diagnosis = diagnosis_opt.strip().lower() if diagnosis_opt else ""

        if not procedure and not diagnosis:
            return []

        medicare_plan = await _denial_is_medicare_plan(denial)
        state = _denial_state(denial) if denial is not None else state_opt
        ncd_citations, lcd_citations = await asyncio.gather(
            cls._ncd_citations(procedure, diagnosis, medicare_plan, max_results),
            cls._lcd_citations(procedure, diagnosis, state, medicare_plan),
        )
        return [*ncd_citations, *(c for c in lcd_citations if c not in ncd_citations)]

    @staticmethod
    async def _store_citations(
        rows: Any, field: str, citations: List[str], denial: Denial
    ) -> tuple[List[str], int]:
        """Write ``citations`` to ``field`` of ``rows``; returns what was
        written and how many rows took it.

        LCDs are one state's, and some readers take the stored list as it
        stands, so a list holding LCDs is written only where the denial's
        state is still the one this run was handed. The test is part of the
        update itself: a state change landing between a check and a write
        would otherwise leave the old state's LCDs on the row. Where the
        state has moved, the list goes in without its LCDs.
        """
        kept = without_lcd_citations(citations)
        if kept is None:
            return citations, await rows.aupdate(**{field: citations})
        same_state = rows.filter(your_state=denial.your_state, state=denial.state)
        if await same_state.aupdate(**{field: citations}):
            return citations, 1
        return kept, await rows.aupdate(**{field: kept})

    @classmethod
    async def _with_current_lcds(
        cls, denial: Denial, citations: List[str]
    ) -> List[str]:
        """A stored citation list with its LCDs replaced by the ones for the
        denial's state as it is now (none, without a state)."""
        kept = without_lcd_citations(citations)
        kept = list(citations) if kept is None else kept
        procedure = denial.procedure.strip().lower() if denial.procedure else ""
        diagnosis = denial.diagnosis.strip().lower() if denial.diagnosis else ""
        state = _denial_state(denial)
        if not state or not (procedure or diagnosis):
            return kept
        medicare_plan = await _denial_is_medicare_plan(denial)
        lcds = await cls._lcd_citations(procedure, diagnosis, state, medicare_plan)
        return [*kept, *(c for c in lcds if c not in kept)]

    @staticmethod
    async def _lcd_citations(
        procedure: str, diagnosis: str, state: Optional[str], medicare_plan: bool
    ) -> List[str]:
        """The state's LCD citations; [] without a state or on any failure."""
        if not state:
            return []
        try:
            return list(
                await get_lcd_citations(
                    procedure=procedure or None,
                    diagnosis=diagnosis or None,
                    state=state,
                    medicare_plan=medicare_plan,
                )
            )
        except Exception as e:
            logger.debug(f"CMS LCD citation fetch failed ({type(e).__name__})")
            return []

    @staticmethod
    async def _ncd_citations(
        procedure: str, diagnosis: str, medicare_plan: bool, max_results: int
    ) -> List[str]:
        """The NCD citations, from CMSCoverageCache when it holds a fresh
        answer from the current matcher, else looked up and stored."""
        cache_field = "medicare_citations" if medicare_plan else "generic_citations"
        timestamp_field = (
            "medicare_updated_at" if medicare_plan else "generic_updated_at"
        )
        stamp_field = (
            "medicare_matcher_stamp" if medicare_plan else "generic_matcher_stamp"
        )

        cache_entry: Optional[CMSCoverageCache] = None
        try:
            cache_entry = await CMSCoverageCache.objects.filter(
                procedure=procedure, diagnosis=diagnosis
            ).afirst()
        except Exception as e:
            logger.debug(f"Could not read CMSCoverageCache ({type(e).__name__})")

        if cache_entry is not None:
            variant_updated_at = getattr(cache_entry, timestamp_field, None)
            # A list from an older matcher answers nothing: its stamp is
            # blank, an older version's, or left behind by a later write
            # from code that doesn't know the stamp (see matcher_stamp).
            current = variant_updated_at is not None and getattr(
                cache_entry, stamp_field, None
            ) == matcher_stamp(variant_updated_at)
            cached = _cached_cms_citations(getattr(cache_entry, cache_field))
            fresh = (
                variant_updated_at is not None
                and (timezone.now() - variant_updated_at) < _CMS_CACHE_TTL
            )
            # None is an entry that can't be used as it stands (see
            # _cached_cms_citations): look it up again. An empty list is a
            # finished lookup that found nothing; ``fresh`` also means this
            # variant's timestamp was set, which the field default never is.
            if current and cached is not None and fresh:
                logger.debug(
                    f"Using {len(cached)} cached CMS citations "
                    f"(cache entry {cache_entry.pk}, variant {cache_field}, "
                    f"updated {variant_updated_at})"
                )
                return cached[:max_results]

        # Whether this lookup searched every keyword against one fresh,
        # valid NCD report. A plain list (no flag) counts as incomplete.
        lookup_complete = False
        try:
            found = await get_cms_coverage_citations(
                procedure=procedure or None,
                diagnosis=diagnosis or None,
                medicare_plan=medicare_plan,
                max_results=max_results,
            )
            citations = list(found)
            lookup_complete = bool(getattr(found, "complete", False))
        except Exception as e:
            logger.debug(f"CMS coverage citation fetch failed ({type(e).__name__})")
            citations = []

        # Only a complete lookup is stored. An empty result from an outage or
        # a bad report isn't remembered as "nothing applies", and a partial
        # one isn't remembered as the whole answer: a dropped record might
        # have matched. A partial result still serves this request.
        if lookup_complete:
            # `aupdate_or_create` is atomic against the (procedure, diagnosis)
            # unique constraint, which closes the race where two concurrent
            # cache misses could otherwise create duplicate rows. We write
            # the variant timestamp explicitly because `aupdate` bypasses
            # `auto_now`.
            now = timezone.now()
            defaults: dict[str, Any] = {
                cache_field: citations,
                timestamp_field: now,
                stamp_field: matcher_stamp(now),
            }
            try:
                await CMSCoverageCache.objects.aupdate_or_create(
                    procedure=procedure,
                    diagnosis=diagnosis,
                    defaults=defaults,
                )
            except Exception as e:
                logger.debug(
                    f"Failed to persist CMS coverage cache ({type(e).__name__})"
                )

        return citations

    @classmethod
    async def _generate_citations_for_denial(
        cls,
        denial: Denial,
        timeout: int = 45,
        used_history_sink: Optional[dict] = None,
    ) -> List[str]:
        """
        Chooses the best citations for a denial object based on the available context.

        Args:
            denial: Denial

        Returns:
            List of citation strings
        """
        # The same test as generate_citations_for_denial: a stored [] is a
        # finished run's answer, not a missing one.
        if denial.ml_citation_context is not None:
            return denial.ml_citation_context  # type: ignore

        # Run CMS Medicare Coverage Database lookup alongside the ML
        # backends. It hits a public API + DB cache, so it won't compete for
        # ML capacity, and we want its output to augment whatever the
        # backends produce rather than replace it.
        cms_task = asyncio.create_task(
            cls.generate_cms_coverage_citations(denial=denial)
        )
        # The web searches, when configured, also alongside the backends.
        # They send only the procedure and diagnosis, as the PubMed search
        # does, and (Serpent's) the matched insurance company's name, so they
        # run with or without use_external. Their own time
        # box ends before this run's, so awaiting it below never makes the
        # run longer than ``timeout``; with nothing to search or nothing
        # judged relevant it gives [] (see ml/web_search_context.py).
        web_task = asyncio.create_task(
            web_search_citations(denial, budget_seconds=max(0.0, timeout - 5))
        )

        try:
            try:
                model_timeout = timeout - 10

                no_context_awaitable = cls.generate_generic_citations(
                    denial=denial,
                    timeout=model_timeout,
                )

                # If we have context look for it otherwise short circuit:
                usable_history = (
                    denial.health_history if history_may_be_used(denial) else None
                )
                if (not denial.denial_text or len(denial.denial_text) < 5) and (
                    not usable_history or len(usable_history) < 5
                ):
                    ml_result = await no_context_awaitable
                else:
                    context_awaitable = cls.generate_specific_citations(
                        denial=denial,
                        timeout=model_timeout,
                        used_history_sink=used_history_sink,
                    )

                    def is_full_backend(awaitable: Coroutine) -> int:
                        if awaitable == context_awaitable:
                            return 2
                        return 1

                    ml_result = (
                        await best_within_timelimit(
                            [no_context_awaitable, context_awaitable],
                            score_fn=cls.make_score_fn(is_full_backend),
                            timeout=timeout,
                        )
                        or []
                    )
            except Exception as e:
                logger.warning(f"Failed to generate citations ({type(e).__name__})")
                ml_result = []

            # Check the identifiers the backends wrote (DOIs, PubMed IDs, CFR
            # sections) before they can reach a letter: malformed or missing ones
            # go, ones that could not be checked are labelled unverified (see
            # ml/citation_verification.py). Time-boxed to a tenth of this run's
            # timeout, between 2 and 6 seconds. The lookups only happen if the
            # person's consent allows them, read again right before the first
            # request; without it nothing is sent and every citation with an
            # identifier is labelled unverified, as when a registry is down.
            # CMS citations come from the coverage database itself and are added
            # after the check.
            ml_result = await verify_citations(
                ml_result,
                budget_seconds=min(CHECK_BUDGET_SECONDS, max(2.0, timeout / 10)),
                may_send=lambda: _may_check_citations_outside(denial),
                guard_text=_citation_guard_text(denial),
            )

            try:
                cms_citations = await cms_task
            except Exception as e:
                logger.debug(f"CMS coverage task failed ({type(e).__name__})")
                cms_citations = []

            try:
                web_citations = await web_task
            except Exception as e:
                logger.debug(f"Web search task failed ({type(e).__name__})")
                web_citations = []

            # Append CMS citations, then the web search's, after ML citations,
            # dedup by exact string. Both come from their sources rather than a
            # model's pen, so they skip the identifier check above, as CMS's
            # always have.
            seen = {c for c in ml_result if isinstance(c, str)}
            for c in [*cms_citations, *web_citations]:
                if c not in seen:
                    ml_result.append(c)
                    seen.add(c)
            return ml_result
        finally:
            # Cancelled (the caller stopped waiting) or failed before they
            # were awaited, the lookups stop too: the web search would keep
            # searching, paying for searches and judging on the backends
            # that write appeals, with no one to read what it found.
            for task in (cms_task, web_task):
                if not task.done():
                    task.cancel()

    @classmethod
    @spend.for_denial_channel
    @llm_usage.for_denial(task="citations")
    async def generate_citations_for_denial(
        cls, denial: Denial, speculative: bool
    ) -> List[str]:
        """
        Generate citations for a denial object if no run has finished for it.
        Pulls the speculative/candidate value if nothing changed since computed.
        A stored [] (a run that finished and found nothing) counts as finished.

        Args:
            denial: The Denial object to generate citations for
            speculative: Whether to store on the speculative field

        Returns:
            List of generated citation strings
        """
        # Check if we already have citations for this denial
        logger.debug(f"Generating citations for {denial}")
        citations: List[str] = []
        # Filled in by the call that builds the patient context, so this is
        # the decision that call used rather than a second read of the
        # column that can disagree with it.
        used_history_sink: dict = {}
        # Set once a generation run returns, empty or not; a run that raised
        # leaves it unset and stores nothing.
        generated = False
        # None means no run has finished; [] is one that finished and found
        # nothing (see the store below). Going again on [] ran the whole
        # generation a second time: the appeal step's barrier releases on
        # that [] and then calls here, so the appeal waited on a rerun that,
        # with the backend still down, found nothing again.
        if denial.ml_citation_context is not None:
            logger.debug(f"Citations already exist for denial {denial.denial_id}")
            # Its LCDs are taken out when the state changes, so the ones for
            # the state as it is now are put (back) here; the lookup is
            # served from the per-state list held in process.
            return await cls._with_current_lcds(
                denial, cast(List[str], denial.ml_citation_context)
            )

        elif (
            denial.candidate_ml_citation_context is not None
            # An empty field matches anything, unless the person emptied it.
            and (
                denial.candidate_procedure == denial.procedure
                or not (denial.procedure or denial.cleared_on_review("procedure"))
            )
            and (
                denial.candidate_diagnosis == denial.diagnosis
                or not (denial.diagnosis or denial.cleared_on_review("diagnosis"))
            )
        ):
            # A speculative [] for the same procedure and diagnosis is the
            # same "done, found nothing"; it is handed back without a store,
            # since citations stays [] and nothing was generated.
            logger.debug(f"Using candidate citations for denial {denial.denial_id}")
            # The candidates were chosen for the procedure and diagnosis,
            # checked above. Their LCDs were also chosen for a state, and
            # the state is often only known, or corrected, after them.
            citations = await cls._with_current_lcds(
                denial, cast(List[str], denial.candidate_ml_citation_context)
            )

        else:
            # Setup timeout based on whether this is speculative or not
            timeout = 75 if speculative else 30

            try:
                if (
                    denial.denial_text
                    or (denial.health_history and history_may_be_used(denial))
                    or denial.procedure
                    or denial.diagnosis
                ):
                    logger.debug(f"Generating citations for denial {denial.denial_id}")

                    citations = await cls._generate_citations_for_denial(
                        denial=denial,
                        timeout=timeout,
                        used_history_sink=used_history_sink,
                    )
                    generated = True

                    if citations:
                        logger.debug(
                            f"Generated {len(citations)} citations for denial {denial.denial_id}"
                        )
                else:
                    logger.debug("Nothing to generate citations for")
                    return []
            except Exception as e:
                logger.warning(
                    f"Error generating citations for denial {denial.denial_id} ({type(e).__name__})"
                )

        # Store citations in the denial object directly using aupdate. A run
        # that finished and found nothing stores [] too, so the appeal step's
        # barrier (which waits for these columns) can tell "done, nothing
        # found" from "still running" instead of sitting out its timeout, and
        # the call after it takes that [] as the answer (see the top).
        # The cost: a run that found nothing because no citation backend
        # could answer (paused, refused, out of credit, timed out) is kept as
        # [] as well, so this denial is not tried again once the backend is
        # back; a new letter clears both columns and starts over. That
        # includes runs that asked no backend at all (none selectable, or
        # no consent to outside models). Leaving those at None for a later
        # retry would bring the barrier's wait back on every appeal while
        # the backend is down, and the column has no room to tell "asked
        # nobody" from "asked, found nothing" without changing its shape.
        if citations or generated:
            used_history = bool(used_history_sink.get("used"))
            # The consent test goes inside the write rather than in front of
            # it: a refusal landing between a check and an update would be
            # overwritten by the update, and the material chosen out of the
            # history would be back on the row. A run that never had the
            # history is written without that test, so saying no does not
            # cost a case its cache for good.
            # The letter goes inside the write for the same reason: these
            # were chosen for the letter on the copy this run was handed, and
            # a different letter submitted meanwhile has cleared both sets.
            rows = Denial.objects.filter(
                denial_id=denial.denial_id, denial_text=denial.denial_text
            )
            if used_history:
                rows = rows.filter(still_allowed())
            field = (
                "candidate_ml_citation_context"
                if speculative
                else "ml_citation_context"
            )
            if not citations:
                # Only where the column is still NULL: citations another run
                # stored meanwhile are worth more than this run's nothing.
                # Best-effort: without the marker the barrier waits out its
                # timeout and the next call runs again, nothing worse.
                try:
                    await rows.filter(**{f"{field}__isnull": True}).aupdate(
                        **{field: []}
                    )
                except Exception as e:
                    logger.debug(
                        f"Could not mark citations for denial "
                        f"{denial.denial_id} as found empty ({type(e).__name__})"
                    )
                return citations
            citations, stored = await cls._store_citations(
                rows, field, citations, denial
            )
            if stored:
                logger.debug(
                    f"Stored {len(citations)} citations for denial {denial.denial_id}"
                )
            elif used_history:
                logger.info(
                    f"Health history consent was withdrawn, or the letter "
                    f"replaced, while citations for denial {denial.denial_id} "
                    "were being generated; keeping neither the result nor a "
                    "copy of it"
                )
                return []
            else:
                # The caller is working on the letter it handed in, so the
                # result still goes back to it; only the row does without.
                logger.info(
                    f"The letter on denial {denial.denial_id} was replaced while "
                    "its citations were being generated; not storing them"
                )

        return citations
