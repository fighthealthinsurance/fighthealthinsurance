import csv
import re

import icd10
from channels.db import database_sync_to_async
from loguru import logger

from fighthealthinsurance.denial_base import DenialBase
from fighthealthinsurance.medical_code_extractor import (
    extract_cpt_codes,
    extract_hcpcs_codes,
    extract_icd10_codes,
    is_dme_code,
)
from fighthealthinsurance.models import (
    AppealTemplates,
    DenialTypes,
    Diagnosis,
    PlanType,
    Procedures,
    Regulator,
)


# Process all of our "expert system" rules.
class ProcessDenialCodes(DenialBase):
    """Process the denial type based on the procedure codes."""

    def __init__(self):
        self.preventive_denial = DenialTypes.objects.filter(
            name="Preventive Care"
        ).get()
        self.preventive_regex = re.compile(
            r"(exposure to human immunodeficiency virus|preventive|high risk homosexual)",
            re.M | re.UNICODE | re.IGNORECASE,
        )
        try:
            with open("./data/preventitivecodes.csv") as f:
                rows = csv.reader(f)
                self.preventive_codes = {k: v for k, v in rows}
        except Exception:
            self.preventive_codes = {}
        try:
            with open("./data/preventive_diagnosis.csv") as f:
                rows = csv.reader(f)
                self.preventive_diagnosis = {k: v for k, v in rows}
        except Exception:
            self.preventive_diagnosis = {}

    async def get_procedure_and_diagnosis(self, denial_text):
        return (None, None)

    def _extract_codes(self, denial_text: str) -> list[str]:
        """Return ICD-10/CPT/HCPCS codes pulled from the denial text."""
        return list(
            extract_icd10_codes(denial_text)
            | extract_cpt_codes(denial_text)
            | extract_hcpcs_codes(denial_text)
        )

    def find_uspstf_evidence(self, denial_text: str, limit: int = 3) -> list[dict]:
        """Find USPSTF recommendations relevant to codes referenced in a denial.

        Returns an empty list when no codes match. Used by the appeal generator
        to surface ACA-friendly preventive-care evidence; it is intentionally
        independent of ``get_denialtype`` so callers can enrich appeals even
        when the existing CSV-based classifier already flagged the denial.
        """
        try:
            from fighthealthinsurance.uspstf_api import find_recommendations_for_codes

            codes = self._extract_codes(denial_text)
            if not codes:
                return []
            return find_recommendations_for_codes(codes, limit=limit)
        except Exception as e:  # noqa: BLE001 - never fail classification on cache miss
            logger.debug(f"USPSTF lookup failed during denial classification: {e}")
            return []

    async def get_denialtype(self, denial_text, procedure, diagnosis):
        """Get the denial type. For now short circuit logic."""
        for diag in extract_icd10_codes(denial_text):
            tag = icd10.find(diag)
            if tag is not None:
                if re.search("preventive", tag.block_description, re.IGNORECASE):
                    return [self.preventive_denial]
                if diag in self.preventive_diagnosis:
                    return [self.preventive_denial]
        cpt_codes = extract_cpt_codes(denial_text)
        for code in cpt_codes:
            if code in self.preventive_codes:
                return [self.preventive_denial]
        # HCPCS codes (e.g. DME-only denials) may also be present in the
        # preventive_codes CSV - check them too rather than silently
        # ignoring HCPCS-coded preventive items.
        for code in extract_hcpcs_codes(denial_text):
            if code in self.preventive_codes:
                return [self.preventive_denial]
        # Fall back to USPSTF coverage list — only A/B-graded recommendations
        # carry the ACA cost-sharing mandate, so we only reclassify the denial
        # as preventive when at least one match is grade A or B. The lookup
        # touches Django's sync ORM, so it must run off the event loop.
        evidence = await database_sync_to_async(self.find_uspstf_evidence)(denial_text)
        if any((rec.get("grade") or "").upper() in {"A", "B"} for rec in evidence):
            return [self.preventive_denial]
        return []

    async def get_dme_codes(self, denial_text):
        """Return the set of HCPCS Level II codes from *denial_text*
        that identify durable medical equipment (E/K) or orthotic /
        prosthetic items (L)."""
        return {c for c in extract_hcpcs_codes(denial_text) if is_dme_code(c)}

    async def get_regulator(self, text):
        return []

    async def get_plan_type(self, text):
        return []


class ProcessDenialRegex(DenialBase):
    """Process the denial type based on the regexes stored in the database."""

    def __init__(self):
        self.planTypes = PlanType.objects.all()
        self.denialTypes = DenialTypes.objects.all()
        self.diagnosis = Diagnosis.objects.all()
        self.procedures = Procedures.objects.all()
        self.templates = AppealTemplates.objects.all()

    async def get_procedure(self, text):
        logger.debug(f"Getting procedure types ({len(text)} chars)")
        procedure = None
        async for d in self.procedures:
            logger.debug(f"Exploring {d} w/ {d.regex}")
            if d.regex.pattern != "":
                s = d.regex.search(text)
                if s is not None:
                    logger.debug("positive regex match")
                    return s.groups("procedure")[0]
        return None

    async def get_diagnosis(self, text):
        logger.debug(f"Getting diagnosis types ({len(text)} chars)")
        procedure = None
        async for d in self.diagnosis:
            logger.debug(f"Exploring {d} w/ {d.regex}")
            if d.regex.pattern != "":
                s = d.regex.search(text)
                if s is not None:
                    logger.debug("positive regex match")
                    return s.groups("diagnosis")[0]
        return None

    async def get_procedure_and_diagnosis(self, text):
        logger.debug("Getting procedure and diagnosis")
        return (await self.get_procedure(text), await self.get_diagnosis(text))

    async def get_denialtype(self, denial_text, procedure, diagnosis):
        logger.debug(f"Getting denial types ({len(denial_text)} chars)")
        denials = []
        async for d in self.denialTypes:
            if (
                (
                    d.regex is not None
                    and d.regex.pattern != ""
                    and d.regex.search(denial_text) is not None
                )
                or (
                    procedure is not None
                    and (
                        d.procedure_regex is not None
                        and d.procedure_regex.search(procedure) is not None
                    )
                )
                or (
                    diagnosis is not None
                    and (
                        d.diagnosis_regex is not None
                        and d.diagnosis_regex.search(diagnosis) is not None
                    )
                )
            ):
                if (
                    d.negative_regex.pattern == ""
                    or d.negative_regex.search(denial_text) is None
                ):
                    logger.debug(f"Found denial type match: {d.name}")
                    denials.append(d)
        logger.debug(f"Collected {len(denials)} denial types")
        return denials

    async def get_denial_types(self, denial_text):
        """
        Get the denial types based on text only (no procedure/diagnosis matching).

        Args:
            denial_text: The text of the denial letter

        Returns:
            List of DenialTypes objects that match the text
        """
        return await self.get_denialtype(denial_text, procedure=None, diagnosis=None)

    async def get_regulator(self, text):
        regulators = []
        # Query fresh (not a cached instance queryset) so admin/runtime edits
        # to regulators are picked up without a restart, and order by pk so the
        # match list is deterministic — extract_set_regulator persists
        # regulators[0], so a stable first match matters.
        async for r in Regulator.objects.order_by("pk"):
            # An empty pattern compiles to a match-everything regex, so an
            # unset negative_regex would otherwise veto every regulator.
            if r.regex.pattern != "" and r.regex.search(text) is not None:
                if (
                    r.negative_regex.pattern == ""
                    or r.negative_regex.search(text) is None
                ):
                    regulators.append(r)
        return regulators

    async def get_plan_type(self, text):
        plans = []
        async for p in self.planTypes:
            if p.regex.pattern != "" and p.regex.search(text) is not None:
                logger.debug(f"positive regex match for plan {p}")
                if (
                    p.negative_regex.pattern == ""
                    or p.negative_regex.search(text) is None
                ):
                    plans.append(p)
            else:
                logger.debug(f"no match {p}")
        return plans

    async def get_appeal_templates(self, text, diagnosis):
        templates = []
        async for t in self.templates:
            if t.regex.pattern != "" and t.regex.search(text) is not None:
                # Check if this requires a specific diagnosis
                if t.diagnosis_regex.pattern != "":
                    if (
                        t.diagnosis_regex.search(diagnosis) is not None
                        or diagnosis == ""
                    ):
                        templates.append(t)
                else:
                    templates.append(t)
                logger.debug("yay match")
            else:
                logger.debug(f"no match on {t.regex.pattern}")
        return templates
