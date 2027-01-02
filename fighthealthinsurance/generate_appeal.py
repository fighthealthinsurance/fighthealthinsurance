import asyncio
import itertools
import json
import random
import re
import time
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FuturesTimeoutError
from concurrent.futures import as_completed as futures_as_completed
from concurrent.futures import wait as futures_wait
from dataclasses import dataclass
from typing import (
    Any,
    Callable,
    Coroutine,
    Iterator,
    List,
    Optional,
    Sequence,
    Tuple,
    TypeVar,
)

from django.utils import timezone
from loguru import logger


@dataclass
class GeneratedAppeal:
    """An appeal text along with the model that produced it.

    Threaded through the streaming pipeline so ProposedAppeal rows can be
    saved with their originating model_name for downstream analytics.

    ``synthesized`` marks appeals combined from multiple drafts rather than
    produced by a single model pass, so synthesis provenance is tracked
    independently of the model label.

    ``context_level`` records how much context shedding produced this appeal
    (one of context_utils.CONTEXT_LEVEL_*: full / tier1_shed / tier2_shed /
    template), stamped from the tier of the model call that produced it, so
    analytics can see whether shed appeals are the ones users choose.
    """

    text: str
    model_name: Optional[str]
    synthesized: bool = False
    context_level: Optional[str] = None
    # The call variant and backend instance that produced this draft, stamped
    # by _generated_to_appeals_text, so an item the ladder's peek rejects is
    # recorded with the same attribution as the mapper's own row.
    infer_type: str = ""
    backend: str = ""
    # The appeal prompt version that wrote this draft (see
    # ml/appeal_prompt_versions). None for templated, synthesized and
    # medically-necessary drafts, which no letter prompt wrote.
    prompt_version: Optional[str] = None


from fighthealthinsurance.denial_history_consent import history_may_be_used_now
from fighthealthinsurance.ml.appeal_prompt_versions import (
    apply_prompt_version,
    choose_prompt_version,
    PROMPT_V6,
    current_letter_prompt_mode,
    shared_context_stages,
    uses_sectioned_prompt,
    uses_shared_context_prompt,
)
from fighthealthinsurance.ml.appeal_context import (
    AppealContext,
    format_qa_context,
    AppealPrompt,
    research_text,
)
from fighthealthinsurance.letter_openings import (
    APPEAL_SALUTATION_INSTRUCTION,
    strip_letter_preamble,
)
from fighthealthinsurance.ml import llm_usage, spend
from fighthealthinsurance.ml.web_search_context import is_web_citation
from fighthealthinsurance.ml.ml_metrics import ml_call_purpose
from fighthealthinsurance.ml.model_identity import TEMPLATE_MODEL_NAME
from fighthealthinsurance.context_utils import (
    CONTEXT_LEVEL_FULL,
    CONTEXT_LEVEL_TEMPLATE,
    CONTEXT_LEVEL_TIER1_SHED,
    CONTEXT_LEVEL_TIER2_SHED,
    estimate_tokens,
    truncate_at_boundary,
)
from fighthealthinsurance.denial_base import DenialBase
from fighthealthinsurance.regulator_routing import (
    RoutingAnswer,
    letter_names_regulator,
)

from .exec import background_executor, executor
from .ml.ml_models import (
    error_kind_for_log,
    MODEL_TRANSPORT_ERRORS,
    DeadlineSkipped,
    ProviderUnavailable,
    RemoteFullOpenLike,
    RemoteModelLike,
    can_be_asked,
    context_already_in_prompt,
    describe_model_error,
    is_blank_context,
    render_citations_context,
    repetition_penalty,
    PATIENT_VOICE_INSTRUCTION,
    PROFESSIONAL_VOICE_INSTRUCTION,
)
from .ml.ml_router import (
    SIDE_BY_SIDE_OUTSIDE,
    appeal_pass_names,
    is_external_name,
    ml_router,
)


class ExtractionUnavailable(Exception):
    """No model answered: every one asked raised or ran out of time.

    Distinct from a model that answered and found nothing, which is ``None``.
    A page that reads ``None`` as "not in this letter" must not read this
    the same way.
    """


from .ml.model_attempt_log import (
    MAX_RESPONSE_CHARS,
    OUTCOME_REJECTED_AT_PEEK,
    ModelAttemptRecord,
    ModelAttemptRecorder,
    # Re-exported under its historical private name: it lives with the recorder
    # that owns the records now, but this module is where callers (and tests)
    # have always found it.
    summarize_model_outcomes as _summarize_model_outcomes,
)
from .payer_policy_helper import (
    get_combined_payer_policy_context,
    resolve_company_from_text,
)
from .process_denial import ProcessDenialRegex
from .utils import (
    best_within_timelimit,
    describe_unusable_appeal,
    is_real_appeal,
)


class AppealTemplateGenerator(object):
    def __init__(self, prefaces: list[str], main: list[str], footer: list[str]):
        self.prefaces = prefaces
        self.main = main
        self.footer = footer
        self.combined = str("\n".join(prefaces + main + footer))

    def generate_static(self):
        if "{medical_reason}" not in self.combined and self.combined != "":
            return self.combined
        else:
            return None

    def generate(self, medical_reason: str):
        if self.combined == "":
            # No template configured (always the case for the speculative
            # precompute, which builds this generator with empty parts).
            # Returning None here used to throw away EVERY
            # medically_necessary result on this path -- the model's reason
            # text is a perfectly good appeal seed on its own, and the
            # is_real_appeal delivery filter still drops runts downstream.
            stripped = (medical_reason or "").strip()
            return stripped or None
        result = self.combined.replace("{medical_reason}", medical_reason)
        if result != "":
            return result
        else:
            return None


class SpecializedDenialTemplate(object):
    """Base class for specialized denial-type appeal templates.

    Subclasses encode the specific laws/regulations to cite, a detection
    rule, a fully-formed static letter (suitable for ``non_ai_appeals``),
    and a prompt hint to nudge the largest model toward the right citations.

    Placeholders ``{insurance_company}``, ``{claim_id}``, ``{procedure}``,
    and ``{diagnosis}`` are filled in downstream by ``sub_in_appeals``.
    """

    name: str = ""
    text_patterns: tuple[str, ...] = ()
    procedure_patterns: tuple[str, ...] = ()
    diagnosis_patterns: tuple[str, ...] = ()
    negative_patterns: tuple[str, ...] = ()
    citations: tuple[str, ...] = ()
    # Extra instructions for the model, after the citation list.
    prompt_notes: tuple[str, ...] = ()

    # IGNORECASE for forgiving matching across denial-letter prose;
    # DOTALL so `.*` between key phrases (used in multi-keyword patterns
    # like "post-surgical … rehab") still matches when the phrases are
    # split across newlines, which is common in real denial letters.
    _MATCH_FLAGS = re.IGNORECASE | re.DOTALL

    @classmethod
    def matches(
        cls,
        denial_text: Optional[str],
        procedure: Optional[str] = None,
        diagnosis: Optional[str] = None,
    ) -> bool:
        text = denial_text or ""
        proc = procedure or ""
        diag = diagnosis or ""

        # Negative patterns are checked against every field we match on,
        # not just denial_text — otherwise an exclusion phrase that lives
        # in the procedure or diagnosis (e.g., a "physician assistant"
        # specialty noted in the procedure field) would not block a
        # spurious match.
        if cls.negative_patterns:
            for p in cls.negative_patterns:
                for field in (text, proc, diag):
                    if field and re.search(p, field, cls._MATCH_FLAGS):
                        return False

        if cls.text_patterns and any(
            re.search(p, text, cls._MATCH_FLAGS) for p in cls.text_patterns
        ):
            return True
        if (
            cls.procedure_patterns
            and proc
            and any(
                re.search(p, proc, cls._MATCH_FLAGS) for p in cls.procedure_patterns
            )
        ):
            return True
        if (
            cls.diagnosis_patterns
            and diag
            and any(
                re.search(p, diag, cls._MATCH_FLAGS) for p in cls.diagnosis_patterns
            )
        ):
            return True
        return False

    @classmethod
    def static_appeal(cls) -> str:
        raise NotImplementedError

    @classmethod
    def model_prompt_hint(cls) -> str:
        bullets = "\n".join(f"- {c}" for c in cls.citations)
        notes = "".join(f"{n}\n" for n in cls.prompt_notes)
        return (
            f"This denial appears to involve {cls.name}. "
            "When writing the appeal, ground the argument in the following "
            "authorities and cite them by name where they support the patient's "
            f"position:\n{bullets}\n"
            "Where an authority is marked for certain plans or benefits only, "
            "cite it only when the patient's plan and the denied benefit are "
            "among them.\n"
            f"{notes}"
            "Do not fabricate case numbers, regulatory paragraphs, or quote text "
            "you cannot verify; cite the laws/rules by name and section only."
        )


# Authority for asking how a commercial plan decided a claim.
_CLAIMS_RULE_CITATION = (
    "Federal claims and appeals rules, 29 CFR 2560.503-1 (employer plans) and "
    "45 CFR 147.136 (most individual and state or local government plans): "
    "the internal rule or guideline relied on and the clinical judgment "
    "applied to the patient's circumstances (paragraph (g)(1)(v)); free access "
    "to all relevant documents, including those generated in deciding the "
    "claim (paragraphs (h)(2)(iii) and (m)(8)); and, on appeal, consultation "
    "with a health care professional with appropriate training and experience "
    "(paragraph (h)(3)(iii))"
)

# Only non-grandfathered individual and small-group insured plans owe these.
_EHB_REHAB_CITATION = (
    "Non-grandfathered individual, Marketplace and small-group plans only: "
    "Affordable Care Act Essential Health Benefits, 42 U.S.C. § 18022(b)(1)(G) "
    "(rehabilitative and habilitative services and devices)"
)

# CMS's algorithm guidance binds Medicare Advantage Part A and B benefits only.
_MEDICARE_ADVANTAGE_ONLY_CITATION = (
    "Medicare Advantage plans only, for Part A and Part B benefits, not Part D "
    "prescription drugs (those follow 42 CFR Part 423, Subpart M): "
    "42 CFR 422.101(c)(1)(i) (medical necessity "
    "decisions must rest on the enrollee's medical history, physician "
    "recommendations, and clinical notes), 422.101(b)(6) (internal coverage "
    "criteria must be public, with their supporting evidence), 422.566(d) and "
    "422.590(h)(2) (review of a medical necessity denial by a physician or "
    "other appropriate health care professional), as amended by CMS-4201-F, "
    "the Contract Year 2024 Medicare Advantage final rule (88 FR 22120, "
    "April 12, 2023); CMS memo to Medicare Advantage organizations, "
    "February 6, 2024 (an algorithm may assist with, but cannot replace, "
    "that individual assessment)"
)


def _automated_review_paragraph(number: int, tool: str, drug: bool = False) -> str:
    """The letter's request about automated tools, for any plan type."""
    # Part 422 covers Part B drugs; Part D drugs follow Part 423.
    ma_scope = (
        "For a Part B drug covered by a Medicare Advantage plan"
        if drug
        else "For a Medicare Advantage plan"
    )
    part_d = (
        " A denial under a Medicare Advantage plan's Part D prescription drug "
        "benefit follows separate rules (42 CFR Part 423, Subpart M)."
        if drug
        else ""
    )
    return (
        f"{number}. Automated review tools. If {tool} was used in deciding "
        "this claim, please identify it and provide its output, the criteria "
        "it applied, and the reviewing clinician's rationale for this case. "
        "For employer plans and most individual plans, documents generated in "
        "making the decision are part of the claim file (29 CFR "
        "2560.503-1(m)(8)), and a denial based on medical necessity, "
        "experimental treatment, or a similar limit must explain, or provide "
        "on request, the clinical judgment applied to the patient's "
        "circumstances (29 CFR 2560.503-1(g)(1)(v)(B); 45 CFR 147.136). "
        f"{ma_scope}, the decision must "
        "rest on the patient's medical history, the treating physician's "
        "recommendations, and the clinical notes (42 CFR 422.101(c)(1)(i)), "
        "and CMS has told Medicare Advantage plans that an algorithm may "
        "assist with, but cannot replace, that individual assessment (CMS "
        f"memo to Medicare Advantage organizations, February 6, 2024).{part_d}"
        "\n\n"
    )


class MentalHealthParityAppeal(SpecializedDenialTemplate):
    name = "Mental Health Parity / behavioral-health denial"
    text_patterns = (
        r"\bmental\s+health\b",
        r"\bbehavioral\s+health\b",
        r"\bsubstance\s+(?:use|abuse)\b",
        r"\bpsychiatric\b",
        r"\bpsychotherap",
        r"\b(?:addiction|opioid\s+use\s+disorder|alcohol\s+use\s+disorder)\b",
        r"\beating\s+disorder\b",
        r"\bresidential\s+treatment\b",
        r"\bpartial\s+hospitalization\b",
        r"\bintensive\s+outpatient\b",
        r"\b(?:applied\s+behavior\s+analysis|ABA\s+therapy)\b",
    )
    diagnosis_patterns = (
        r"\b(?:depression|major\s+depressive|anxiety|bipolar|schizophreni|"
        r"ptsd|adhd|autism|substance\s+use\s+disorder|alcohol\s+use\s+disorder|"
        r"eating\s+disorder|anorexia|bulimia)\b",
    )
    # Statute and 2013 rule only; the 2024 rule's new parts go unenforced.
    citations = (
        "Mental Health Parity and Addiction Equity Act (MHPAEA): ERISA § 712, "
        "29 U.S.C. § 1185a (private employer plans); Public Health Service Act "
        "§ 2726, 42 U.S.C. § 300gg-26 (individual and Marketplace coverage, "
        "insured group coverage, and state and local government plans)",
        "MHPAEA 2013 final rule, 29 CFR 2590.712, 45 CFR 146.136, and "
        "45 CFR 147.160: nonquantitative treatment limitations must be "
        "comparable to, and applied no more stringently than, those for "
        "medical/surgical benefits, as written and in operation (paragraph "
        "(c)(4)(i)); medical necessity criteria and the reason for a denial "
        "must be available on request (paragraph (d))",
        "MHPAEA comparative analysis requirement added by the Consolidated "
        "Appropriations Act, 2021: ERISA § 712(a)(8), 29 U.S.C. § 1185a(a)(8); "
        "PHSA § 2726(a)(8), 42 U.S.C. § 300gg-26(a)(8); participants may "
        "request the analyses (Departments of Labor, HHS, and the Treasury, "
        "FAQs about Mental Health and Substance Use Disorder Parity "
        "Implementation and the Consolidated Appropriations Act, 2021, Part 45, "
        "Q6, April 2, 2021; for employer plans, also ERISA § 104(b)(4), "
        "29 U.S.C. § 1024(b)(4))",
        _CLAIMS_RULE_CITATION,
        "ACA essential health benefits, for non-grandfathered individual and "
        "small-group coverage only: 42 U.S.C. § 18022(b)(1)(E); "
        "42 U.S.C. § 300gg-6(a); 45 CFR 156.110(a)(5) and 156.115(a)(4)",
        "Medicaid managed care plans only: 42 CFR 438.910(d) and 438.915 "
        "(parity and disclosure of criteria); 42 CFR 438.210(b)(3) and "
        "438.406(b)(2) and (b)(5) (clinical expertise for denials and appeals; "
        "free case file)",
        _MEDICARE_ADVANTAGE_ONLY_CITATION,
    )
    prompt_notes = (
        "Do not cite the 2024 MHPAEA final rule (89 FR 77586, September 23, "
        "2024) as a source of obligations: on May 15, 2025 the Departments of "
        "Labor, HHS, and the Treasury said they will not enforce its provisions "
        "that are new relative to the 2013 rule. Rely on the statute, as "
        "amended by the Consolidated Appropriations Act, 2021, and the 2013 "
        "rule.",
        "MHPAEA does not apply to Medicare, including Medicare Advantage.",
    )

    @classmethod
    def static_appeal(cls) -> str:
        return (
            "Re: Appeal of denied behavioral-health claim {claim_id}\n\n"
            "Dear {insurance_company},\n\n"
            "I am appealing the denial of {procedure} (diagnosis: {diagnosis}), a "
            "mental health or substance use disorder service. For most employer, "
            "individual, Marketplace, and state or local government plans, federal "
            "parity law and the federal claims rule govern this claim. That rule, "
            "29 CFR 2560.503-1, applies directly to private employer plans covered by "
            "ERISA and to most other plans through 45 CFR 147.136.\n\n"
            "1. Parity. Under MHPAEA (ERISA § 712, 29 U.S.C. § 1185a; Public Health "
            "Service Act § 2726, 42 U.S.C. § 300gg-26), a plan may not apply a limit "
            "such as medical necessity criteria, prior authorization, or concurrent "
            "review to this care unless the processes, strategies, evidentiary "
            "standards, and other factors behind it are comparable to, and applied no "
            "more stringently than, those used for medical and surgical care in the "
            "same classification, as written and in operation "
            "(29 CFR 2590.712(c)(4)(i); 45 CFR 146.136(c)(4)(i); 45 CFR 147.160). A plan "
            "also may not "
            "impose limits that apply only to this care "
            "(29 U.S.C. § 1185a(a)(3)(A)(ii); 42 U.S.C. § 300gg-26(a)(3)(A)(ii)).\n\n"
            "2. Comparative analysis and criteria. A plan subject to MHPAEA must "
            "document a comparative analysis of each such limit "
            "(29 U.S.C. § 1185a(a)(8); 42 U.S.C. § 300gg-26(a)(8)). Please send, free "
            "of charge: (a) that analysis for each limit used in this denial; (b) the "
            "medical necessity criteria for my claim and for comparable medical and "
            "surgical care (29 U.S.C. § 1185a(a)(4); 29 CFR 2590.712(d); "
            "45 CFR 146.136(d)); and (c) every guideline and other document relevant "
            "to my claim (29 CFR 2560.503-1(g)(1)(v) and (h)(2)(iii); MHPAEA FAQs Part "
            "45, Q6). If ERISA covers my plan, this is also an ERISA § 104(b)(4) "
            "request. [Specify the plan administrator named in your summary plan "
            "description if you are sending them a copy, or delete this sentence]\n\n"
            "3. Clinical review and automated tools. A denial based on medical "
            "necessity must explain, on request, the clinical judgment applied to my "
            "circumstances (29 CFR 2560.503-1(g)(1)(v)(B)); I request it. Please name "
            "the clinician who reviewed my records, their specialty, and any medical "
            "experts consulted; my appeal must be decided in consultation with a "
            "clinician trained in this field (29 CFR 2560.503-1(h)(3)(iii) and (iv)). "
            "Please also say whether an algorithm or other automated tool was used; if "
            "so, send its output and criteria, which belong to my claim file "
            "(29 CFR 2560.503-1(m)(8)).\n\n"
            "4. Essential health benefits. A non-grandfathered individual, "
            "Marketplace, or small-group plan must cover this care as an essential "
            "health benefit, with parity (42 U.S.C. § 18022(b)(1)(E); "
            "42 U.S.C. § 300gg-6(a); 45 CFR 156.110(a)(5) and 156.115(a)(4)).\n\n"
            "5. Medicaid and Medicare Advantage. A Medicaid managed care plan must "
            "meet parity and disclosure rules, and an uninvolved clinician with "
            "appropriate expertise must decide the appeal (42 CFR 438.910, 438.915, "
            "and 438.406(b)(2)). If my plan is a Medicare Advantage plan, federal "
            "parity law does not apply, but for a service or a Part B drug the "
            "decision must rest on my medical history, physician's recommendations, "
            "and clinical notes, and a physician with suitable expertise must decide a "
            "medical necessity appeal (42 CFR 422.101(c)(1)(i) and 422.590(h)(2)). "
            "Part D drug denials follow 42 CFR Part 423, Subpart M.\n\n"
            "I respectfully request that you overturn this denial and send the "
            "documents above. If you uphold it, please tell me the next level of "
            "review available to me, including any independent external review my plan "
            "must offer (45 CFR 147.136; 29 CFR 2590.715-2719).\n\n"
            "Sincerely,\n[Name]\n"
        )


class AdvancedImagingAppeal(SpecializedDenialTemplate):
    name = "Advanced imaging denial (MRI/CT/PET)"
    text_patterns = (
        r"\bMRI\b",
        r"\bmagnetic\s+resonance\b",
        r"\bMRA\b",
        r"\bMRCP\b",
        r"\bCT\s+scan\b",
        r"\bcomputed\s+tomograph",
        r"\bPET\s+(scan|/CT)\b",
        r"\bpositron\s+emission\b",
        r"\bnuclear\s+medicine\b",
        r"\badvanced\s+imaging\b",
    )
    procedure_patterns = (
        r"\b(MRI|MRA|MRCP|CT|CTA|PET|SPECT)\b",
        r"\bimaging\b",
    )
    citations = (
        "American College of Radiology (ACR) Appropriateness Criteria: check "
        "whether they rate the requested study usually appropriate for the "
        "stated indication, and cite the specific scenario only if one fits",
        "Medicare plans only: CMS National Coverage Determinations for "
        "diagnostic imaging (NCD Manual chapter 220) may apply; cite a "
        "specific NCD only if one fits this study and indication",
        _CLAIMS_RULE_CITATION,
        _MEDICARE_ADVANTAGE_ONLY_CITATION,
    )
    # The letter can't know whether the study meets a published criterion,
    # so the model must not say it does unless the record shows it.
    prompt_notes = (
        "Do not state that the study meets ACR criteria or an NCD's "
        "indications unless the denial or the patient's history supports "
        "it; otherwise ask the plan which criterion it applied.",
    )

    @classmethod
    def static_appeal(cls) -> str:
        return (
            "Re: Appeal of denied advanced imaging claim {claim_id}\n\n"
            "Dear {insurance_company},\n\n"
            "I am appealing the denial of {procedure} ordered for {diagnosis}. "
            "Advanced imaging decisions should be made under nationally "
            "recognized appropriateness criteria, not blanket utilization-"
            "management rules.\n\n"
            "1. ACR Appropriateness Criteria. The American College of "
            "Radiology publishes evidence-based criteria identifying the "
            "appropriate imaging modality for specific clinical scenarios. "
            "[Specify the ACR Appropriateness Criteria scenario that rates this "
            "study usually appropriate, and why a lower-cost study was not "
            "enough, or delete this sentence] Please identify the criterion you "
            "applied to deny the study and explain how this presentation "
            "fails it.\n\n"
            "2. Medicare coverage policy. If my plan is a Medicare plan, CMS "
            "National Coverage Determinations for diagnostic imaging (NCD "
            "Manual chapter 220) may set coverage for this study. [Specify the "
            "NCD and the covered indication that matches this order, or delete "
            "this sentence]\n\n"
            + _automated_review_paragraph(3, "an automated utilization-management tool")
            + "If the study has not yet been done, delaying it risks missed "
            "diagnoses and downstream cost from lower-yield workups. I respectfully "
            "request that the denial be overturned.\n\n"
            "Sincerely,\n[Name]\n"
        )


class SpecialtyMedicationAppeal(SpecializedDenialTemplate):
    name = "Specialty medication denial"
    text_patterns = (
        r"\bspecialty\s+(?:drug|medication|pharmac)",
        r"\bbiologic\b",
        r"\b(?:infliximab|adalimumab|etanercept|ustekinumab|secukinumab|"
        r"vedolizumab|rituximab|tocilizumab|dupilumab|omalizumab)\b",
        r"\b(?:humira|enbrel|stelara|remicade|cosentyx|entyvio|dupixent)\b",
        r"\b(?:GLP-?1|semaglutide|tirzepatide|liraglutide)\b",
        r"\b(?:ozempic|wegovy|mounjaro|zepbound)\b",
        r"\bgene\s+therapy\b",
        r"\bcar[\s\-]t\b",
        r"\boncology\s+(?:infusion|drug|therapy)\b",
        r"\bstep\s+therapy\b",
        r"\bfail[\s\-]first\b",
        r"\bnon[\s\-]formulary\b",
    )
    procedure_patterns = (
        r"\bspecialty\b",
        r"\binfusion\b",
        r"\bbiologic\b",
    )
    citations = (
        "Non-grandfathered individual, Marketplace and small-group plans only, "
        "for a drug that is not on the formulary: the exceptions process with "
        "independent review, 45 CFR 156.122(c)",
        "Medicare Part D plans only: the exceptions process, 42 CFR 423.578(b)",
        _CLAIMS_RULE_CITATION,
        "State step-therapy override statutes (insured plans in states that have "
        "one, not self-funded employer plans; typically the "
        "exception is required when stepping has been tried, is "
        "contraindicated, or is expected to be ineffective)",
        _MEDICARE_ADVANTAGE_ONLY_CITATION,
    )

    @classmethod
    def static_appeal(cls) -> str:
        return (
            "Re: Appeal of denied specialty-medication claim {claim_id}\n\n"
            "Dear {insurance_company},\n\n"
            "I am appealing the denial of {procedure} for {diagnosis}. "
            "Specialty medications are typically prescribed because lower-"
            "tier alternatives are unsuitable for a patient's clinical "
            "circumstances. Please show the individualized analysis of this "
            "patient's circumstances behind the denial.\n\n"
            "1. Step therapy and formulary exceptions. Where the "
            "denial relies on step therapy, many state laws (for insured plans) "
            "and plan terms require an override when preferred agents are "
            "contraindicated, have been tried and failed, or are expected to "
            "be ineffective for this indication. [Specify which applies and "
            "list the agents tried, with dates] If the drug is not on the "
            "formulary, please also treat this letter as an exception request. "
            "Individual, Marketplace and small-group plans must have that process "
            "(45 CFR 156.122(c)), and so must Medicare Part D plans "
            "(42 CFR 423.578(b)).\n\n"
            "2. Full and fair review (29 C.F.R. § 2560.503-1 for ERISA "
            "employer plans; 45 CFR 147.136 for most others). Please produce, with the appeal "
            "decision, (a) the specific clinical criteria relied on, "
            "(b) the credentials of the reviewing clinician, and (c) any "
            "internal rule, guideline, protocol, or similar criterion that "
            "was used. Generic 'not medically necessary' language without "
            "this disclosure does not satisfy the regulation.\n\n"
            + _automated_review_paragraph(3, "an automated tool", drug=True)
            + "I respectfully request that the denial be overturned and the "
            "medication authorized without further delay.\n\n"
            "Sincerely,\n[Name]\n"
        )


class PhysicalTherapyContinuationAppeal(SpecializedDenialTemplate):
    name = "Physical, occupational or speech therapy denial"
    text_patterns = (
        r"\bphysical\s+therapy\b",
        r"\bPT\s+(?:visits|sessions|services)\b",
        r"\boccupational\s+therapy\b",
        r"\bOT\s+(?:visits|sessions|services)\b",
        r"\bspeech\s+therapy\b",
        r"\bvisit\s+limit\b",
        r"\bmaximum\s+(number\s+of\s+)?visits\b",
        r"\badditional\s+(visits|sessions)\b",
        r"\bcontinued\s+(therapy|treatment)\b",
        r"\bplateau\b",
        r"\bmaintenance\s+(therapy|care)\b",
    )
    procedure_patterns = (
        r"\b(?:physical\s+therapy|PT)\b",
        r"\b(?:occupational\s+therapy|OT)\b",
    )
    negative_patterns = (r"\bphysician\s+assistant\b",)
    citations = (
        "Medicare plans only: Jimmo v. Sebelius (5:11-cv-00017, D. Vt. 2013) — "
        "coverage may not be denied solely because a patient has reached a 'plateau' or is "
        "not improving; skilled therapy to maintain function or slow "
        "decline is covered when otherwise medically necessary",
        "Medicare plans only: Medicare Benefit Policy Manual, chapter 15 (skilled therapy "
        "and the maintenance-coverage standard)",
        _EHB_REHAB_CITATION,
        _CLAIMS_RULE_CITATION,
        _MEDICARE_ADVANTAGE_ONLY_CITATION,
    )

    @classmethod
    def static_appeal(cls) -> str:
        return (
            "Re: Appeal of denied therapy, claim {claim_id}\n\n"
            "Dear {insurance_company},\n\n"
            "I am appealing the denial of {procedure} for {diagnosis}. If "
            "the denial rests on a visit cap or a finding that the patient "
            "has stopped improving, please quote the plan term that sets that "
            "limit or requires improvement, and say whether the plan allows more "
            "visits when they are medically necessary.\n\n"
            "1. Maintenance therapy. If my plan is a Medicare or Medicare "
            "Advantage plan, improvement is not the standard. Under Jimmo v. "
            "Sebelius and chapter 15 of the Medicare Benefit Policy Manual "
            "(section 220.2), therapy that needs a therapist's skills is covered "
            "when it is reasonable and necessary to maintain the patient's "
            "condition or to slow further decline. For any other plan, therapy "
            "that preserves function can still be medically necessary under the "
            "plan's own terms; please apply that definition to this patient.\n\n"
            "2. Rehabilitative and habilitative benefits. Non-grandfathered "
            "individual, Marketplace and small-group plans must cover "
            "rehabilitative and habilitative services and devices as an "
            "essential health benefit (42 U.S.C. § 18022(b)(1)(G)), may not limit "
            "habilitative care more than rehabilitative care, and may not combine "
            "the two under one limit (45 CFR 156.115(a)(6)).\n\n"
            + _automated_review_paragraph(3, "a utilization-management algorithm")
            + "I respectfully request the denial be overturned and the "
            "requested sessions authorized.\n\n"
            "Sincerely,\n[Name]\n"
        )


class PostSurgicalRehabAppeal(SpecializedDenialTemplate):
    name = (
        "Rehabilitation or skilled nursing denial (after surgery, if it followed one)"
    )
    # Every pattern requires explicit rehab/therapy/SNF/IRF context so we
    # don't mistake denials of the surgery itself (e.g., a bare "ACL
    # repair" denial) for denials of the post-surgical rehabilitation.
    # Specific surgery names without rehab context are intentionally not
    # listed here.
    text_patterns = (
        r"\bpost[\s\-]?(surgical|operative|op)\b.*\b(rehab|therapy|care)\b",
        r"\b(rehab|therapy|care)\b.*\bpost[\s\-]?(surgical|operative|op)\b",
        r"\bafter\s+surgery\b.*\b(rehab|therapy)\b",
        r"\binpatient\s+rehab(ilitation)?\b",
        r"\bskilled\s+nursing\b",
        r"\bSNF\b",
        r"\bacute\s+rehab\b",
        r"\bjoint\s+replacement\b.*\b(rehab|therapy)\b",
        r"\bspinal\s+(fusion|surgery)\b.*\b(rehab|therapy)\b",
    )
    procedure_patterns = (
        # Procedure-only matches must be unambiguous rehab/post-acute
        # contexts; "post-op" alone can describe the surgical episode and
        # is intentionally excluded here.
        r"\binpatient\s+rehab",
        r"\bskilled\s+nursing\b|\bSNF\b",
    )
    citations = (
        "Medicare plans only: Jimmo v. Sebelius (5:11-cv-00017, D. Vt. 2013) — "
        "skilled maintenance and slow-decline therapy is covered; improvement is not the standard",
        "Medicare plans only: 42 CFR 412.622(a)(3) and 409.31 to 409.32, and the "
        "Medicare Benefit Policy Manual, chapter 1 (inpatient "
        "rehabilitation facility coverage) and chapter 8 (skilled nursing "
        "facility coverage)",
        _EHB_REHAB_CITATION,
        _CLAIMS_RULE_CITATION,
        _MEDICARE_ADVANTAGE_ONLY_CITATION,
    )

    @classmethod
    def static_appeal(cls) -> str:
        return (
            "Re: Appeal of denied rehabilitation, claim {claim_id}\n\n"
            "Dear {insurance_company},\n\n"
            "I am appealing the denial of {procedure} for {diagnosis}. "
            "[Specify the surgery and its date if this care follows surgery, "
            "as recovery from surgery often makes skilled rehabilitation "
            "necessary, or delete this sentence]\n\n"
            "1. Level of care. Please identify the criteria used to deny this "
            "level of care and show how the reviewer applied them to this "
            "patient's actual condition. If my plan is a Medicare or Medicare "
            "Advantage plan, the criteria are Medicare's: for an inpatient "
            "rehabilitation facility, the need for intensive rehabilitation in "
            "more than one therapy under a rehabilitation physician (42 CFR "
            "412.622(a)(3)); for a skilled nursing facility, a daily need for "
            "skilled care (42 CFR 409.31; Medicare Benefit Policy Manual, "
            "chapters 1 and 8). A Medicare Advantage plan must follow them (42 CFR "
            "422.101(b)(2)).\n\n"
            "2. Improvement. If my plan is a Medicare or Medicare Advantage plan, "
            "a skilled nursing or therapy denial may not rest on a lack of "
            "improvement or a 'plateau' alone: coverage turns on the need for "
            "skilled care (Jimmo v. Sebelius; 42 CFR 409.32(c)).\n\n"
            "3. Rehabilitative benefits. Non-grandfathered individual, "
            "Marketplace and small-group plans must cover rehabilitative and "
            "habilitative services and devices as an essential health benefit "
            "(42 U.S.C. § 18022(b)(1)(G)).\n\n"
            + _automated_review_paragraph(
                4, "a length-of-stay algorithm or similar tool"
            )
            + "I respectfully request that the denial be overturned and the "
            "requested rehabilitation authorized.\n\n"
            "Sincerely,\n[Name]\n"
        )


class GLP1WeightLossAppeal(SpecializedDenialTemplate):
    name = "GLP-1 / anti-obesity medication denial (Wegovy, Zepbound, Saxenda)"
    # Scoped to weight-management / anti-obesity GLP-1 use. Diabetes-only
    # GLP-1 denials (e.g., Ozempic/Mounjaro for type 2 diabetes) are left to
    # SpecialtyMedicationAppeal; this template adds the obesity-as-disease,
    # "not cosmetic," and FDA-comorbidity-indication arguments that are
    # specific to weight-loss coverage fights. SpecialtyMedicationAppeal may
    # also fire on the drug name — detect_specialized_templates returns every
    # match by design, so the two are complementary, not exclusive.
    # Match only when the denial actually references an anti-obesity / GLP-1
    # *medication* (brand or generic) or an explicit weight-loss/anti-obesity
    # drug phrase — never an obesity/overweight diagnosis alone, which would
    # otherwise attach a weight-management-medication letter to unrelated
    # denials (bariatric surgery, nutrition counseling, or sleep-study care
    # that merely carry an obesity diagnosis).
    text_patterns = (
        r"\b(?:wegovy|zepbound|saxenda)\b",
        r"\banti[\s\-]?obesity\s+"
        r"(?:drug|medication|medications|agent|agents|rx|therap|pharmacotherap)",
        r"\bweight[\s\-]?(?:loss|management)\s+"
        r"(?:drug|medication|medications|agent|agents|injection|injections|rx|pill|pills|therap)",
        r"\bGLP[\s\-]?1\b.*\b(?:weight|obesit)",
        r"\b(?:semaglutide|tirzepatide|liraglutide)\b.*\b(?:weight|obesit)",
    )
    procedure_patterns = (
        r"\b(?:wegovy|zepbound|saxenda)\b",
        r"\banti[\s\-]?obesity\s+(?:drug|medication|medications|agent|agents)\b",
        r"\bweight[\s\-]?(?:loss|management)\s+"
        r"(?:drug|medication|medications|agent|agents|injection|injections)\b",
    )
    # No diagnosis_patterns by design: an obesity/overweight diagnosis alone is
    # not sufficient — a GLP-1 / anti-obesity medication must be referenced.
    citations = (
        "American Medical Association recognition of obesity as a disease "
        "(AMA Policy H-440.842, adopted 2013)",
        "FDA labeling for the prescribed medication, if it is approved for "
        "the patient's use, e.g. Wegovy (semaglutide 2.4 mg) for chronic weight management and, "
        "under its 2024 SELECT-trial indication, reduction of major adverse "
        "cardiovascular events; Zepbound (tirzepatide) for chronic weight "
        "management and for moderate-to-severe obstructive sleep apnea in "
        "adults with obesity",
        "Medicare Part D plans only: 42 U.S.C. § 1395w-102(e)(2)(A) leaves out "
        "drugs when used for weight loss, but not the same drug prescribed for "
        "another FDA-approved use",
        _CLAIMS_RULE_CITATION,
        _MEDICARE_ADVANTAGE_ONLY_CITATION,
    )

    @classmethod
    def static_appeal(cls) -> str:
        return (
            "Re: Appeal of denied weight-management medication, "
            "claim {claim_id}\n\n"
            "Dear {insurance_company},\n\n"
            "I am appealing the denial of {procedure} for {diagnosis}. "
            "Several GLP-1 and GIP/GLP-1 receptor agonists are FDA-approved "
            "treatments for obesity, a recognized disease. Please show the "
            "individualized clinical analysis behind this denial.\n\n"
            "1. Obesity is a disease, not a cosmetic concern. The American "
            "Medical Association formally recognized obesity as a disease in "
            "2013 (Policy H-440.842). To the extent this denial relies on a "
            "'cosmetic,' 'lifestyle,' or 'weight-loss' exclusion, and the "
            "medication is FDA-approved for the patient's use, please quote the "
            "exact plan language relied upon and explain how it reaches treatment "
            "of a diagnosed disease.\n\n"
            "2. FDA-approved indication. [Specify the drug's FDA-approved "
            "indication that matches this patient, with the patient's BMI and "
            "any weight-related comorbidity, or delete this paragraph] Some of "
            "these drugs carry further approved indications (Wegovy for "
            "reducing major adverse cardiovascular events in adults with "
            "established cardiovascular disease; Zepbound for "
            "moderate-to-severe obstructive sleep apnea in adults with "
            "obesity). Where the patient is being treated for an approved "
            "indication, the therapy treats a recognized medical condition; if "
            "the plan finds it not medically necessary for this patient, "
            "please explain why.\n\n"
            "3. Individualized, full-and-fair review. Under the federal claims "
            "rules (29 C.F.R. § 2560.503-1 for employer plans; 45 CFR 147.136 "
            "for most others), please produce the specific clinical criteria applied, "
            "the credentials of the reviewing clinician, and any internal rule "
            "or guideline relied upon. Where the patient has already been "
            "stabilized on this therapy, I request continuity-of-care "
            "protection so that treatment is not interrupted during this "
            "appeal.\n\n"
            + _automated_review_paragraph(4, "an automated tool", drug=True)
            + "I respectfully request that the denial be overturned and the "
            "medication authorized without further delay.\n\n"
            "Sincerely,\n[Name]\n"
        )


SPECIALIZED_DENIAL_TEMPLATES: tuple[type[SpecializedDenialTemplate], ...] = (
    MentalHealthParityAppeal,
    AdvancedImagingAppeal,
    SpecialtyMedicationAppeal,
    PhysicalTherapyContinuationAppeal,
    PostSurgicalRehabAppeal,
    GLP1WeightLossAppeal,
)


def detect_specialized_templates(
    denial_text: Optional[str],
    procedure: Optional[str] = None,
    diagnosis: Optional[str] = None,
) -> list[type[SpecializedDenialTemplate]]:
    """Return the specialized templates that match a denial.

    A denial can match more than one template — for example, a denial
    that says "outpatient substance use disorder therapy has reached the
    maximum number of visits" matches both MentalHealthParityAppeal (via
    the substance-use-disorder cue) and PhysicalTherapyContinuationAppeal
    (via the visit-cap cue). We return every match and let the caller
    decide what to surface.
    """
    if not denial_text and not procedure and not diagnosis:
        return []
    return [
        t
        for t in SPECIALIZED_DENIAL_TEMPLATES
        if t.matches(denial_text, procedure, diagnosis)
    ]


try:
    from english_words import get_english_words_set

    _ENGLISH_WORDS: frozenset[str] = frozenset(
        get_english_words_set(["gcide", "web2"], lower=True)
    )
except (ImportError, ModuleNotFoundError):
    logger.warning("english-words package not available, using empty word set")
    _ENGLISH_WORDS = frozenset()
except Exception as e:
    logger.error(f"Unexpected error loading english-words package: {e}")
    raise


def _is_english_word(word: str) -> bool:
    """Check if a word (or its likely stem) is a known English word."""
    if word in _ENGLISH_WORDS:
        return True
    # Check common inflected forms by stripping suffixes
    # This catches "covers" (cover), "denied" (deny), "approved" (approve), etc.
    for suffix in ("s", "es", "ed", "ing", "er", "ers", "tion", "ly", "ment"):
        if word.endswith(suffix) and len(word) > len(suffix) + 2:
            stem = word[: -len(suffix)]
            if stem in _ENGLISH_WORDS:
                return True
            # "approved" -> "approv" -> "approve" (stem + "e")
            if (stem + "e") in _ENGLISH_WORDS:
                return True
    # "denied" -> "deny" (strip "ied", add "y")
    if word.endswith("ied") and len(word) > 4:
        stem = word[:-3] + "y"
        if stem in _ENGLISH_WORDS:
            return True
    return False


_LABEL_PREFIX_RE = re.compile(
    r"^(?:plan|claim|member|group|policy|subscriber|id|number|no|#)" r"[\s:.\-/#]*",
    re.IGNORECASE,
)


def is_plausible_identifier(value: Optional[str]) -> bool:
    """Check whether a string looks like a plausible plan/claim/member ID.

    Real IDs are typically alphanumeric codes like 'ABC123456', 'H5521-001',
    'PLAN987654', or occasionally pure-alpha codes like 'BCBSMA'.
    They are not common English words or labeled phrases like 'Plan ID: ABC123'.
    """
    if value is None:
        return False
    stripped = value.strip()
    if not stripped:
        return False
    # Strip common label prefixes (e.g. "Plan ID: ", "Claim #", "Member: ")
    # Apply repeatedly to handle stacked prefixes like "Plan ID:"
    prev = None
    while stripped != prev:
        prev = stripped
        stripped = _LABEL_PREFIX_RE.sub("", stripped).strip()
    if not stripped:
        return False
    # Reject very short or very long values
    if len(stripped) < 3 or len(stripped) > 50:
        return False
    # Must be primarily alphanumeric (allow hyphens, underscores, spaces, dots, slashes)
    # Colons are not valid in IDs — they indicate labels.
    if not re.match(r"^[A-Za-z0-9\s\-_./#]+$", stripped):
        return False
    # Reject if the lowercased value is a known English word (including inflected forms)
    lowered = stripped.lower()
    if _is_english_word(lowered):
        return False
    # Reject multi-word phrases where every word is English
    words = re.split(r"[\s\-_./#]+", lowered)
    if len(words) > 1 and all(_is_english_word(w) for w in words if w):
        return False
    return True


def _identifier_score(result: Optional[str], denial_text: str) -> float:
    """Shared scoring function for plan_id and claim_id extraction."""
    if result is None:
        return -1.0
    if not is_plausible_identifier(result):
        return -1.0
    # Check that the identifier is found in the source document
    if not identifier_found_in_text(result, denial_text):
        return -0.5
    score = 1.0
    length = len(result.strip())
    if 5 <= length <= 20:
        score += 1.0
    elif 3 <= length <= 30:
        score += 0.5
    # Bonus for having digits (most IDs do)
    if re.search(r"\d", result):
        score += 0.3
    # Bonus for mixed alphanumeric (common in IDs)
    if re.search(r"[A-Za-z]", result) and re.search(r"\d", result):
        score += 0.5
    return score


def identifier_found_in_text(identifier: str, text: str) -> bool:
    """Check if an identifier appears in text with flexible matching.

    Handles format variations like hyphens vs spaces vs no separator.
    For example, 'H5521-001' should match 'H5521 001' or 'H5521001' in text.
    """
    if not identifier or not text:
        return False

    # Normalize: remove common separators and lowercase
    def normalize(s: str) -> str:
        return re.sub(r"[\s\-_./#:]+", "", s).lower()

    norm_id = normalize(identifier)
    norm_text = normalize(text)

    if norm_id in norm_text:
        return True

    # Also try the original (lowercased) as-is in the lowered text
    if identifier.lower() in text.lower():
        return True

    return False


# The label on the PubMed block in every appeal prompt version. Article
# summaries stored before the summarizer wrote in the third person can read
# like a patient profile ("the patient presents with..."), and a model copied
# those as the person's own facts, so the label says whose facts they are.
PUBMED_REFERENCES_LABEL = (
    "PubMed references (published literature about people in studies, not "
    "this patient's own history; use these):"
)


# Tier-shed retry: reduce prompt size when zero-result failures may stem
# from context-window overflow. Each enrichment context appears on TWO
# surfaces and both need to shrink in lockstep, otherwise we'd null the
# call-dict copy while the prompt-baked copy still pins the token count
# above the limit.
#
#   * make_open_prompt bakes enrichment (pubmed, ml citations, rag, nice,
#     uspstf, clinical trials, regulatory citations, ucr, pa, payer-policy,
#     medication, the matched public plan documents) into the prompt
#     string. To shed those we re-render the prompt with the matching
#     kwargs set to None / truncated. v3's
#     make_sectioned_open_prompt takes the same kwargs and is re-rendered
#     the same way for the calls written with it.
#   * The same call dict also carries pubmed_context, ml_citations_context,
#     plan_context, and patient_context as separate keys. The model injects
#     those via ``context_extra`` only when the prompt does not already carry
#     them verbatim (see RemoteFullOpenLike._build_context_extra), but they
#     still feed the token estimate and the trusted-URL registration, so we
#     null/truncate them alongside the prompt re-render to keep the two
#     surfaces consistent.

# In-prompt enrichment dropped entirely at tier 1+. Names match the
# ``make_open_prompt`` parameters (note: ``ml_context`` is the prompt-side
# rendered form of ``ml_citations_context``).
_PROMPT_TIER1_NULLS: tuple[str, ...] = (
    "ml_context",
    "pubmed_context",
    "rag_context",
    "nice_context",
    "uspstf_context",
    "clinical_trials_context",
    "regulatory_citation_context",
    "ucr_context",
    "pa_context",
    "payer_policy_context",
    "medication_context",
)
# ``plan_law_context`` is deliberately NOT sheddable: a few hundred characters
# naming which appeal law governs the plan, the one legal instruction every
# letter gets (Melanie, 2026-09-07). Shedding it would drop the citation from
# exactly the long, complicated denials where it helps most.

# The tier-1 sections ``make_open_prompt`` gates on a non-blank value rather
# than ``!= ""``: a whitespace-only value renders nothing there, so it must
# NOT be treated as sheddable: nulling it would only force a needless prompt
# rebuild (which reshuffles the randomized GOOD EXAMPLEs) with no size
# reduction. See ``_shed_context``.
_PROMPT_TIER1_STRIP_GATED: frozenset[str] = frozenset(
    {"pa_context", "pubmed_context", "ml_context"}
)

# Tier-2 truncation caps. ``plan_context`` lives on BOTH the prompt and the
# call-dict surface and is truncated to the same length on each, so the cap
# is a single shared constant rather than two literals that could drift.
_PLAN_CONTEXT_TIER2_CAP = 4000
_PATIENT_CONTEXT_TIER2_CAP = 6000
# The matched public plan documents (plan_document_matcher) are the
# member's own plan terms, so like plan_context they are cut, not dropped.
_PLAN_DOCUMENT_CONTEXT_TIER2_CAP = 3500

# In-prompt patient-specific context truncated (not dropped) at tier 2+.
# plan_context stays first: a test unpacks the first entry.
_PROMPT_TIER2_TRUNCATIONS: tuple[tuple[str, int], ...] = (
    ("plan_context", _PLAN_CONTEXT_TIER2_CAP),
    ("plan_document_context", _PLAN_DOCUMENT_CONTEXT_TIER2_CAP),
)

# Call-dict copies (the ``context_extra`` injection surface) sheddable at
# tier 1+. These mirror their ``_PROMPT_TIER1_NULLS`` counterparts.
_SHEDDABLE_TIER1 = ("pubmed_context", "ml_citations_context")

# Call-dict patient/plan context truncated at tier 2+. ``patient_context``
# (``medical_context`` in the caller) is not in the prompt string, so it
# only needs trimming on the call-dict surface.
_TIER2_TRUNCATIONS = (
    ("plan_context", _PLAN_CONTEXT_TIER2_CAP),
    ("patient_context", _PATIENT_CONTEXT_TIER2_CAP),
)


def _apply_tier2_truncations(
    target: dict,
    truncations: tuple[tuple[str, int], ...],
    changed: set[str],
    *,
    label: str,
) -> None:
    """Boundary-aware truncate over-cap string values in ``target`` in place.

    Shared by the prompt-kwargs and call-dict surfaces so both truncate
    identically (same boundary-aware helper, same caps). ``label`` prefixes
    the ``changed`` entry (``"prompt."`` for the prompt surface, ``""`` for
    the call dict). ``ellipsis=""`` because this text is fed to the model,
    not displayed, so a trailing marker would only waste budget.
    """
    for key, cap in truncations:
        val = target.get(key)
        if isinstance(val, str) and len(val) > cap:
            if key == "plan_document_context":
                # The section closes with a marker that keeps what follows
                # it in the prompt outside the quoted plan text; a blind
                # cut would drop it.
                from fighthealthinsurance.plan_document_matcher import (
                    truncate_plan_document_context,
                )

                target[key] = truncate_plan_document_context(val, cap)
            else:
                target[key] = truncate_at_boundary(val, cap, ellipsis="")
            changed.add(f"{label}{key}(truncated)")


def _without_web_citations(value: Any) -> Any:
    """``value`` (a citation list, or the prompt's rendering of one: one
    citation per line) less the web search's citations
    (web_search_context.is_web_citation); anything else as it is."""
    if isinstance(value, list):
        return [c for c in value if not is_web_citation(c)]
    if isinstance(value, str):
        return "\n".join(
            line for line in value.split("\n") if not is_web_citation(line)
        )
    return value


def _shed_context(
    calls: list[dict],
    tier: int,
    *,
    open_prompt_kwargs: Optional[dict] = None,
    rebuild_prompt: Optional[Callable[..., Optional[str]]] = None,
    original_open_prompt: Optional[str] = None,
    other_open_prompts: Sequence[Tuple[str, Callable[..., Optional[str]]]] = (),
    web_only: bool = False,
) -> tuple[list[dict], list[str]]:
    """Return (new_calls, changed_names) with context reduced by tier.

    ``web_only`` (with tier 1) is the lightest shed: only the web search's
    citations leave the citation list, on both surfaces, and the PubMed
    references and every other context stay. Tried first when a prompt is
    too long (``_add_proactive_shed_variants``): published literature is
    worth more to an appeal than a web page. Its calls are stamped as tier-1
    shed, a partial one.

    Tier 1 nulls the enrichment contexts on both surfaces: in the
    re-rendered prompt (when ``open_prompt_kwargs`` + ``rebuild_prompt`` +
    ``original_open_prompt`` are provided) and in the call-dict copies.
    Tier 2 additionally truncates ``plan_context`` (in-prompt) and
    ``plan_context`` + ``patient_context`` (call-dict). Higher tiers
    include all lower-tier reductions.

    ``other_open_prompts`` holds an (open prompt as built, builder) pair for
    each other prompt layout the calls were written with (v3's sections).
    Each is re-rendered from the same shed kwargs and swapped into the calls
    that start with it, the same way as ``original_open_prompt``.

    When the prompt-rebuild arguments are omitted the function falls back
    to call-dict-only shedding — kept for direct unit testing of the
    call-dict surface.
    """
    changed: set[str] = set()

    # Every open prompt the calls were built from, with its builder.
    builds = [
        (built, rebuild)
        for built, rebuild in (
            (original_open_prompt, rebuild_prompt),
            *other_open_prompts,
        )
        if built is not None and rebuild is not None
    ]
    # (open prompt as built, its shed re-render) for each rebuilt layout.
    swaps: list[tuple[str, str]] = []
    if web_only and open_prompt_kwargs is not None and builds:
        shed_kwargs = dict(open_prompt_kwargs)
        ml_context = shed_kwargs.get("ml_context")
        lighter = _without_web_citations(ml_context)
        if isinstance(ml_context, str) and lighter != ml_context:
            shed_kwargs["ml_context"] = (
                lighter if not is_blank_context(lighter) else None
            )
            changed.add("prompt.ml_context(web)")
            for built, rebuild in builds:
                shed_prompt = rebuild(**shed_kwargs)
                if built and shed_prompt is not None:
                    swaps.append((built, shed_prompt))
    elif tier >= 1 and open_prompt_kwargs is not None and builds:
        shed_kwargs = dict(open_prompt_kwargs)
        prompt_changed_before = len(changed)
        for key in _PROMPT_TIER1_NULLS:
            # Match ``make_open_prompt``'s per-field render gate so we only
            # null (and rebuild for) a section that actually contributes
            # prompt bytes there. Most sections render on ``!= ""`` — a
            # whitespace-only value still trips ``has_citations`` and renders
            # the section header, so it must be shed. The strip-gated ones
            # (``pa_context``, ``pubmed_context``, ``ml_context``) render
            # nothing when blank, so a blank one is already a no-op; nulling
            # it would only force a needless rebuild (which reshuffles the
            # randomized GOOD EXAMPLEs) with no size reduction.
            val = shed_kwargs.get(key)
            if not isinstance(val, str):
                continue
            rendered = (
                not is_blank_context(val)
                if key in _PROMPT_TIER1_STRIP_GATED
                else val != ""
            )
            if rendered:
                shed_kwargs[key] = None
                changed.add(f"prompt.{key}")
        if tier >= 2:
            _apply_tier2_truncations(
                shed_kwargs, _PROMPT_TIER2_TRUNCATIONS, changed, label="prompt."
            )
        # Only rebuild if the prompt-surface actually shrank — otherwise the
        # original ``open_prompt`` is reused as-is.
        if len(changed) > prompt_changed_before:
            for built, rebuild in builds:
                shed_prompt = rebuild(**shed_kwargs)
                if built and shed_prompt is not None:
                    swaps.append((built, shed_prompt))

    new_calls = []
    for call in calls:
        new = dict(call)
        # Swap the shed prompt into any call whose prompt is an open prompt
        # or starts with it (the specialized variant appends a hint block,
        # and v2 and v3 append the contract), keeping the tail. The layouts
        # never start with one another (v3 opens with its TASK section), so
        # a call matches only the prompt it was built from. The
        # medically-necessary prompt is unrelated and is left untouched.
        prompt = new.get("prompt")
        if isinstance(prompt, AppealPrompt):
            # The shared layout: the call's prompt is the built one plus a
            # task suffix (hint block, contract), kept on the shed one. A
            # shared-context medical-necessity prompt carries the letter's
            # sections under its own task: it gets the shed sections.
            for built, shed_prompt in swaps:
                if not (
                    isinstance(built, AppealPrompt)
                    and isinstance(shed_prompt, AppealPrompt)
                ):
                    continue
                if prompt.base == built:
                    new["prompt"] = shed_prompt.with_task_suffix(prompt.task_suffix)
                    break
                if prompt.context_sections == built.context_sections:
                    new["prompt"] = AppealPrompt(
                        shed_prompt.context_sections, prompt.task, prompt.task_suffix
                    )
                    break
        elif isinstance(prompt, str):
            for built, shed_prompt in swaps:
                if isinstance(built, AppealPrompt):
                    continue
                if prompt.startswith(built):
                    new["prompt"] = shed_prompt + prompt[len(built) :]
                    break
        if web_only:
            citations = new.get("ml_citations_context")
            lighter = _without_web_citations(citations)
            if lighter != citations:
                new["ml_citations_context"] = lighter
                changed.add("ml_citations_context(web)")
        elif tier >= 1:
            for key in _SHEDDABLE_TIER1:
                # A blank context sends nothing, so nulling it is no
                # reduction and must not count as one.
                if not is_blank_context(new.get(key)):
                    new[key] = None
                    changed.add(key)
        if tier >= 2 and not web_only:
            _apply_tier2_truncations(new, _TIER2_TRUNCATIONS, changed, label="")
        # Stamp the shed level so each produced appeal records the tier it came
        # from (tier 0 leaves the inherited "full" level untouched).
        if tier >= 2:
            new["context_level"] = CONTEXT_LEVEL_TIER2_SHED
        elif tier >= 1:
            new["context_level"] = CONTEXT_LEVEL_TIER1_SHED
        new_calls.append(new)
    return new_calls, sorted(changed)


def _model_can_be_asked(model_name: Optional[str]) -> bool:
    """Whether any instance of ``model_name`` could be asked right now:
    ``can_be_asked``, the in-memory test _checked_infer makes before raising
    ProviderUnavailable (not parked, refused or cooling down, and its
    provider not out of budget). Deliberately not the router's health-sweep
    view: a model the sweep marked down may have been asked on the router's
    fail-open and overflowed its context, which is what the shed ladder is
    for."""
    for model in ml_router.models_by_name.get(model_name, []):
        try:
            if can_be_asked(model):
                return True
        except Exception:
            # An unreadable signal keeps the call, as healthy_first does.
            return True
    return False


def _calls_worth_shedding(calls: List[dict]) -> List[dict]:
    """The primary calls the context-shed ladder should retry.

    Shedding context helps a model that overflowed it or answered with
    nothing; it cannot help one that could not be asked. So a call is dropped
    only when its model can no longer be asked (``_model_can_be_asked``).

    The attempt rows are deliberately not read: an "unavailable:" row says
    the model was not reached on that call, not that it cannot be asked now
    (a model that was reached, with an overflow or an empty answer, reads
    no_completion whatever its other leg did).
    """
    return [c for c in calls if _model_can_be_asked(c.get("model_name"))]


# Proactive dual-call threshold. When a call's estimated token footprint
# exceeds this fraction of a model's advertised context window, we fan out a
# context-shed variant alongside the full call on the FIRST iteration. The
# ratio is < 1.0 because (a) the window must also hold the generated appeal
# and (b) both the char-based token estimate and the advertised max_len are
# approximate — better to shed a little early than to overflow and waste a
# full primary+backup cycle discovering it.
_DUAL_CALL_CONTEXT_RATIO = 0.8


def _estimate_call_token_footprint(
    call: dict, *, patient_context_char_cap: Optional[int] = None
) -> int:
    """Rough token estimate of what a model call actually sends.

    Sums the prompt with the patient/plan/pubmed/citation context that the
    model injects via ``context_extra`` (see
    ``ml_models.RemoteOpenLike._build_context_extra``). A call-dict context
    the prompt already carries verbatim is not injected again, so it is not
    counted again either (``context_already_in_prompt`` is the shared rule);
    the rest are added on top because that mirrors what is sent on the wire.

    ``patient_context_char_cap`` mirrors the on-the-wire truncation that
    ``_build_context_extra`` applies (``patient_context[0:max_len/2]``): the
    caller passes the model's cap so a huge ``patient_context`` is counted at
    the size actually sent, not at its full size. Without this the estimate
    over-counts patient context and false-positives the over-budget check on
    a field that tier-1 shedding cannot reduce anyway.
    """
    patient_context = call.get("patient_context")
    if (
        patient_context_char_cap is not None
        and isinstance(patient_context, str)
        and len(patient_context) > patient_context_char_cap
    ):
        patient_context = patient_context[:patient_context_char_cap]
    prompt = call.get("prompt")
    # A citation list goes on the wire one citation per line (see
    # render_citations_context), not as its Python repr, so count that.
    citations = call.get("ml_citations_context")
    if isinstance(citations, (list, tuple)):
        citations = render_citations_context(list(citations))
    total = estimate_tokens(prompt)
    for value in (patient_context, call.get("plan_context")):
        if not context_already_in_prompt(prompt, value):
            total += estimate_tokens(value)
    # A blank PubMed or citation block is not sent, so it is not counted.
    for value in (call.get("pubmed_context"), citations):
        if not is_blank_context(value) and not context_already_in_prompt(prompt, value):
            total += estimate_tokens(value)
    return total


def _model_context_limit(model_name: Optional[str]) -> Optional[int]:
    """Advertised context window (tokens) of the first backend serving
    ``model_name``, or ``None`` when unknown.

    First-in-routing-order rather than ``min()`` across the pool because
    ``get_model_result`` submits to backends in order and returns the first
    successful submission — so the first backend is the one that actually
    receives the call, and sizing against a smaller later backend would
    over-trigger shed siblings. Never raises — an unexpected backend
    degrades to "unknown" (no proactive shed) rather than aborting
    generation.
    """
    if not model_name:
        return None
    backends = ml_router.healthy_first(ml_router.models_by_name.get(model_name, []))
    if not backends:
        return None
    for backend in backends:
        try:
            return int(backend.get_max_context())
        except Exception as e:
            logger.debug(
                f"_model_context_limit: backend {backend} for "
                f"{model_name} has no usable max context: {e}"
            )
    return None


def _calls_over_context_budget(calls: List[dict]) -> List[dict]:
    """Return the subset of ``calls`` whose estimated footprint exceeds the
    fuzzy context window (``_DUAL_CALL_CONTEXT_RATIO`` * limit) of their
    model. Calls whose model window is unknown are left out (no proactive
    shed)."""
    over: List[dict] = []
    for call in calls:
        limit = _model_context_limit(call.get("model_name"))
        if limit is None:
            continue
        # ``_build_context_extra`` only sends ``patient_context[0:max_len/2]``
        # chars on the wire, so size patient context against that same cap;
        # otherwise an oversized patient_context (which tier-1 cannot shed)
        # yields a false-positive flag and a useless no-op sibling.
        footprint = _estimate_call_token_footprint(
            call, patient_context_char_cap=limit // 2
        )
        if footprint > limit * _DUAL_CALL_CONTEXT_RATIO:
            over.append(call)
    return over


def _add_proactive_shed_variants(
    calls: List[dict],
    *,
    open_prompt_kwargs: dict,
    rebuild_prompt: Callable[..., Optional[str]],
    original_open_prompt: Optional[str],
    other_open_prompts: Sequence[Tuple[str, Callable[..., Optional[str]]]] = (),
    denial_id: Any = None,
) -> List[dict]:
    """Return ``calls`` plus a context-shed sibling for each call whose
    estimated footprint exceeds its model's fuzzy context window: the
    web-only shed (``_shed_context(web_only=True)``: the web search's
    citations go, the PubMed references stay) where that alone brings the
    call within the window, else the full tier-1 shed.

    This is the proactive half of the dual-call: rather than waiting for the
    primary+backup cycle to fail before shedding, fan out a shed variant
    alongside the full call on the first iteration. ``calls`` is never
    mutated (a new list is returned) so the reactive tier-shed ladder still
    sees the original full calls. No-op variants — a call not actually
    reduced by tier-1 shedding (e.g. over budget purely from ``plan_context``,
    which only truncates at tier 2) — are dropped so we don't merely
    duplicate the full call. Returns ``calls`` unchanged when nothing is over
    budget or every variant was a no-op.
    """
    over_budget_calls = _calls_over_context_budget(calls)
    if not over_budget_calls:
        return calls
    shed_args: dict = dict(
        open_prompt_kwargs=open_prompt_kwargs,
        rebuild_prompt=rebuild_prompt,
        original_open_prompt=original_open_prompt,
        other_open_prompts=other_open_prompts,
    )
    variants, changed = _shed_context(over_budget_calls, tier=1, **shed_args)
    web_variants, web_changed = _shed_context(
        over_budget_calls, tier=1, web_only=True, **shed_args
    )
    if web_changed:
        # Where dropping the web pages alone is enough, the PubMed
        # references (and the rest) stay.
        still_over = {id(c) for c in _calls_over_context_budget(web_variants)}
        lighter = [id(v) not in still_over for v in web_variants]
        if any(lighter):
            variants = [
                web if light else full
                for web, full, light in zip(web_variants, variants, lighter)
            ]
            changed = sorted(
                set(web_changed) | (set(changed) if not all(lighter) else set())
            )

    # _shed_context stamps context_level on every variant, so compare on the
    # shed-relevant content (everything but the level) to detect no-op variants
    # -- otherwise the added level key alone would make v != src and we'd
    # duplicate the full call.
    # A blank call-dict context and None send the same bytes, so they compare
    # equal here too.
    def _without_level(d: dict) -> dict:
        return {
            k: (None if k in _SHEDDABLE_TIER1 and is_blank_context(v) else v)
            for k, v in d.items()
            if k != "context_level"
        }

    shed_variants = [
        v
        for v, src in zip(variants, over_budget_calls)
        if _without_level(v) != _without_level(src)
    ]
    if not shed_variants:
        return calls
    logger.info(
        f"make_appeals: {len(shed_variants)} of {len(over_budget_calls)} "
        f"over-budget call(s) for denial {denial_id} get a first-iteration "
        f"tier-1 shed variant alongside the full call (changed={changed})"
    )
    return calls + shed_variants


_T_peek = TypeVar("_T_peek")


def _peek_or_none(
    it: Iterator[_T_peek],
) -> Tuple[Optional[_T_peek], Iterator[_T_peek]]:
    """Pull one item or return (None, empty). Chains the pulled item back
    so callers can use the returned iterator without losing the head."""
    try:
        first = next(it)
        return first, itertools.chain([first], it)
    except StopIteration:
        return None, iter([])


def backend_label(model: Any) -> str:
    """What to persist as ``ModelCallAttempt.backend`` for a backend instance.

    ``str(model)`` is the router-stamped friendly name -- the very string
    stored as ``model_name`` -- and several instances share it, so it cannot
    say which endpoint answered. Prefer the instance's endpoint descriptor;
    anything without one (hand-built stand-ins) falls back to ``str``.
    """
    describe = getattr(model, "backend_descriptor", None)
    if callable(describe):
        try:
            label = describe()
        except Exception:
            label = None
        if isinstance(label, str) and label.strip():
            return label
    return str(model)


def _generated_to_appeals_text(
    model_name: Optional[str],
    k_text_future: Future,
    template_generator: AppealTemplateGenerator,
    context_level: Optional[str] = None,
    recorder: Optional[ModelAttemptRecorder] = None,
    stage: str = "",
    infer_type: str = "",
    backend: str = "",
    prompt_tokens_est: Optional[int] = None,
    submitted_at: Optional[float] = None,
    submitted_wall: Optional[Any] = None,
    deadline: Optional[float] = None,
    prompt_version: Optional[str] = None,
) -> Iterator[GeneratedAppeal]:
    """Map one model future's (infer_type, text) results to GeneratedAppeals.

    Contains that model's failure END TO END: an uncaught error from one
    backend (a provider 500 on future retrieval, or an exception while
    templating/iterating its results) would otherwise abort the whole appeal
    stream and drop every other model's results. Instead we log one concise
    line and yield nothing further from this model only.

    ``context_level`` (full/tier1_shed/... provenance) is stamped onto each
    emitted appeal. When ``recorder`` is provided, this model's outcome plus
    what it returned, how long it took and why it failed are recorded for the
    models_tried diagnostic AND for persistence against the denial (see
    ModelCallAttempt) -- the response text especially, because the runt and
    refusal cases below are otherwise discarded with no record of what the
    model actually said.
    """
    produced = False
    runt_only = False
    failed = False
    abandoned = False
    error_detail = ""
    # What this model returned, kept so the persisted row shows what was said
    # even when nothing was deliverable. Capped as we go rather than at write
    # time: the row is clipped either way, and holding a runaway model's full
    # output in memory until the generator finishes buys nothing -- with one
    # ASGI worker per pod, several such generators in flight is real memory
    # pressure. `returned_chars` keeps the true total so the row can still say
    # how much was produced.
    returned_texts: List[str] = []
    returned_chars = 0

    def _note_returned(text: str) -> None:
        nonlocal returned_chars
        returned_chars += len(text)
        room = MAX_RESPONSE_CHARS - sum(len(t) for t in returned_texts)
        if room > 0:
            returned_texts.append(text[:room])

    try:
        try:
            # With a requester deadline, don't wait on the inner future past
            # it: threads can't be cancelled, so an unbounded result() here is
            # how abandoned generations used to pin pool threads long after
            # the client was gone. We stop ~10s BEFORE the deadline rather
            # than granting grace past it -- the caller (WS consumer /
            # streaming budget) enforces the same deadline, and finishing
            # inside it is what lets the attempt rows flush and an error
            # frame reach the client instead of the whole task being killed
            # mid-drain. futures_wait (not result(timeout=...)) distinguishes
            # "still pending at the deadline" from a TimeoutError RAISED BY
            # the model call itself (the same builtin class on 3.11+), which
            # must keep its normal "timed out" classification below.
            if deadline is not None and not k_text_future.done():
                remaining = deadline - time.monotonic() - 10.0
                if remaining <= 0.0:
                    # Margin already blown: abandon immediately. Even a 1s
                    # floor here compounds -- the post-deadline drain walks
                    # every leftover mapper SERIALLY, so N pending models
                    # would eat N extra seconds out of the margin that
                    # exists to flush attempt rows and error frames.
                    abandoned = True
                    error_detail = "abandoned: requester deadline passed"
                    logger.warning(
                        f"Appeal generation via {model_name} abandoned -- "
                        f"requester deadline passed"
                    )
                    return
                _done, not_done = futures_wait([k_text_future], timeout=remaining)
                if not_done:
                    abandoned = True
                    error_detail = "abandoned: requester deadline passed"
                    logger.warning(
                        f"Appeal generation via {model_name} abandoned -- "
                        f"requester deadline passed"
                    )
                    return
            model_results = k_text_future.result()
        except DeadlineSkipped:
            # _checked_infer asked the model nothing: too little of the
            # requester's deadline (or the attempt's budget) was left for a
            # letter when the worker started, as when the pool is saturated. A skip for time is a budget problem,
            # filed like a call the deadline cut off, not as a failed model.
            abandoned = True
            error_detail = "skipped: requester deadline passed"
            logger.debug(
                f"Appeal generation via {model_name} skipped -- "
                f"requester deadline passed"
            )
            return
        except Exception as e:
            # Same split as _log_fanout_task_error: expected transport failures
            # get one concise classified line, but an unexpected exception (a
            # code bug in the pipeline) keeps its traceback -- otherwise an
            # all-models-empty run caused by a defect would be indistinguishable
            # from ordinary backend downtime.
            failed = True
            error_detail = describe_model_error(e)
            if isinstance(e, ProviderUnavailable):
                # Known gone, refused, out of credit or cooling down, or not
                # reached on the first call or the retry (a 5xx, refused,
                # timeout): the transport logged the cause, and the attempt
                # row carries it as "unavailable: ...".
                logger.debug(
                    f"Appeal generation via {model_name} not answered -- "
                    f"{error_detail}"
                )
            elif isinstance(e, MODEL_TRANSPORT_ERRORS):
                logger.warning(
                    f"Appeal generation via {model_name} failed -- {error_detail}"
                )
            else:
                logger.opt(exception=True).warning(
                    f"Appeal generation via {model_name} failed: {error_kind_for_log(e)}"
                )
            return
        if model_results is None:
            error_detail = "backend returned no result set"
            return
        try:
            for k, text in model_results:
                if text is None:
                    continue
                # It's either full or a reason to plug into a template
                if k == "full":
                    logger.debug(f"Bubbling up full response ({len(text)} chars)")
                    _note_returned(text)
                    # Gate on is_real_appeal, NOT merely on having text: the
                    # ladder rejects runts downstream (_peek_real_or_none), so
                    # counting one as "ok" would report a model as working in
                    # the very zero-appeal log that exists to say which models
                    # failed -- and "ok" then masks that model's real failures
                    # at every other tier.
                    if is_real_appeal(text):
                        produced = True
                    else:
                        runt_only = True
                        if not error_detail:
                            error_detail = describe_unusable_appeal(text)
                    yield GeneratedAppeal(
                        text=text,
                        model_name=model_name,
                        context_level=context_level,
                        infer_type=infer_type,
                        backend=backend,
                        prompt_version=prompt_version,
                    )
                else:
                    _note_returned(text)
                    templated = template_generator.generate(text)
                    if templated is not None:
                        if is_real_appeal(templated):
                            produced = True
                        else:
                            runt_only = True
                            if not error_detail:
                                error_detail = describe_unusable_appeal(templated)
                        yield GeneratedAppeal(
                            text=templated,
                            model_name=model_name,
                            context_level=context_level,
                            infer_type=infer_type,
                            backend=backend,
                        )
        except Exception as e:
            # The containment this function promises must cover the mapping
            # BODY, not just the future retrieval above: an exception here
            # (templating, results iteration) used to propagate through the
            # whole a.map chain, permanently closing the appeal stream --
            # everything not yet streamed was dropped and the run still ended
            # with a clean 'done' frame, so neither side noticed the loss.
            # (Cancellation/GeneratorExit are BaseExceptions and still
            # propagate, so client-disconnect teardown is unaffected.)
            failed = True
            error_detail = f"appeal mapping failed: {e}"
            logger.opt(exception=True).error(
                f"Appeal mapping for {model_name} failed mid-results; dropping "
                f"the remainder of this model's output only: {error_kind_for_log(e)}"
            )
            return
    finally:
        # Record whether this model produced any deliverable text, for the
        # models_tried diagnostic and the persisted attempt row.
        #
        # Caveat, deliberate: this runs when the generator is exhausted or
        # collected. The zero-appeal ladder drains every stage, so the failure
        # case this diagnostic exists for is covered -- but a generator that is
        # never started records nothing, so on a run where an early model wins
        # the list is partial by design (see the note at the diagnostics_sink
        # assignment). The recorder's second, async flush picks up the rest.
        if recorder is not None:
            if produced:
                outcome = "ok"
            elif abandoned:
                # Deadline pressure is a budget/capacity problem, not a
                # backend fault: its own outcome, so a triage query over
                # error rows does not mix the two.
                outcome = "abandoned"
            elif failed:
                # An actual raised failure outranks runt_only: a model that
                # yielded a runt and THEN crashed mid-results should read as
                # the error it hit, not as "answered too briefly". (error
                # itself used to be filed as `no_output` -- indistinguishable
                # from a model that answered with nothing, a completely
                # different problem.)
                outcome = "error"
            elif runt_only:
                outcome = "runt_only"
            elif error_detail:
                outcome = "error"
            else:
                outcome = "no_output"
            joined = "\n---\n".join(returned_texts) if returned_texts else None
            recorder.record(
                ModelAttemptRecord(
                    model_name=model_name,
                    outcome=outcome,
                    stage=stage,
                    context_level=context_level,
                    infer_type=infer_type,
                    backend=backend,
                    error_detail=error_detail,
                    response_text=joined,
                    # The true total, not len(joined): joined may already be
                    # capped, and "how much did it produce" is the question a
                    # truncated-output diagnosis turns on.
                    response_chars=returned_chars if returned_texts else None,
                    prompt_tokens_est=prompt_tokens_est,
                    duration_ms=(
                        int((time.monotonic() - submitted_at) * 1000)
                        if submitted_at is not None
                        else None
                    ),
                    started_at=submitted_wall,
                )
            )


def _appeals_as_futures_complete(
    pairs: List[Tuple[Future, Iterator["GeneratedAppeal"]]],
    deadline: Optional[float] = None,
) -> Iterator["GeneratedAppeal"]:
    """Yield each mapper's appeals in the order the MODEL futures complete.

    Completion is keyed on the model futures, not on pool-submitted mappers:
    ``_generated_to_appeals_text`` is a generator FUNCTION, so a pool future
    for it resolves at once and says nothing about when the model answers.
    Keyed that way, the mappers drain in arbitrary order, and one hung
    backend at the front blocks every other model's finished appeals until
    make_appeals' overall budget expires and they are abandoned with it.

    Here the mappers stay lazy (no pool round-trip; the model calls themselves
    were already submitted by parallel_infer) and we key completion on the
    REAL model futures: whichever model answers first is streamed first.

    On a requester deadline expiring while futures are still pending, the
    leftover mappers are drained anyway: each notices the passed deadline
    itself (bounded ~1s wait) and records its 'abandoned' attempt row, keeping
    the zero-appeal models_tried diagnostic complete.
    """
    gens_by_future: dict[Future, List[Iterator["GeneratedAppeal"]]] = {}
    for fut, gen in pairs:
        gens_by_future.setdefault(fut, []).append(gen)
    timeout = None
    if deadline is not None:
        # Stop ~10s BEFORE the requester deadline (not after): the caller
        # enforces the same deadline, and giving up inside it leaves time to
        # drain the leftover mappers and flush their attempt rows before the
        # surrounding task is torn down. Zero (not a 1s floor) once the
        # margin is blown -- as_completed with timeout=0 raises immediately
        # for still-pending futures, which is exactly the drain path.
        timeout = max(0.0, deadline - time.monotonic() - 10.0)
    try:
        for fut in futures_as_completed(list(gens_by_future), timeout=timeout):
            for gen in gens_by_future.pop(fut):
                yield from gen
    except FuturesTimeoutError:
        logger.warning(
            f"appeal fan-in: requester deadline passed with "
            f"{len(gens_by_future)} model future(s) still pending; draining "
            f"their mappers for the attempt log"
        )
        for gens in gens_by_future.values():
            for gen in gens:
                yield from gen


def _peek_real_or_none(
    it: Iterator["GeneratedAppeal"], denial_id: Any, stage: str, recorder=None
) -> Tuple[Optional["GeneratedAppeal"], Iterator["GeneratedAppeal"]]:
    """Like _peek_or_none, but scans FORWARD past items that fail
    is_real_appeal until it finds a usable one (or the stage runs dry).
    Returning None on the first runt used to abandon the whole stage: with
    several models fanned out, one fast model answering with an unusable
    stub sent the ladder to the next stage even though a slower model in the
    SAME stage was about to deliver a real appeal.

    Records each rejected item when a ``recorder`` is given. Those rows would
    otherwise be the ones missing from the persisted attempt log: peeking
    pulls items WITHOUT exhausting the producing generator, so the
    generator's own end-of-iteration recording never runs for the stage that
    fell through -- and the items that caused the fallthrough are the most
    useful thing to look at afterwards. Recorded under their own outcome
    rather than as a plain ``runt_only``, both because it is a different fact
    ("this is what made us keep looking / try the next stage") and so it
    can't be mistaken for a duplicate of the row the abandoned generator may
    still write if it is drained or collected later.
    """
    while True:
        first, it = _peek_or_none(it)
        if first is None or is_real_appeal(first.text):
            return first, it
        reason = describe_unusable_appeal(first.text)
        logger.warning(
            f"make_appeals: {stage} produced an unusable item "
            f"({reason}) for denial {denial_id}; "
            f"skipping it and scanning the rest of the stage"
        )
        if recorder is not None:
            recorder.record(
                ModelAttemptRecord(
                    model_name=first.model_name,
                    outcome=OUTCOME_REJECTED_AT_PEEK,
                    stage=stage,
                    context_level=first.context_level,
                    infer_type=first.infer_type,
                    backend=first.backend,
                    error_detail=reason,
                    response_text=first.text,
                    response_chars=len(first.text) if first.text else 0,
                )
            )
        # Drop the unusable head and keep scanning.
        next(it, None)


class AppealGenerator(object):
    QUALITY_KEYWORDS = (
        "evidence",
        "medical necessity",
        "medically necessary",
        "appeal",
        "policy",
        "clinical",
    )

    MAX_SYNTHESIS_DRAFTS = 3
    # The synthesis race: every model asked starts at once (hosted ones too,
    # with the user's external-model consent), and the best letter within
    # the window wins.
    SYNTHESIS_TIMEOUT_SECONDS = 60
    # Shorter than this is not a letter: a fine-tune asked to merge drafts
    # answers "0.000", and a model that gave up early returns a fragment.
    MIN_SYNTHESIS_CHARS = 50

    @staticmethod
    def _score_appeal_text(text: str, diagnosis: Optional[str] = None) -> float:
        """Score an appeal text by length, keyword presence, diagnosis match,
        and repetition quality.

        Appeals with repeated sentences or blocks are penalized proportionally
        so that cleaner appeals are preferred during synthesis selection.
        """
        stripped = text.strip()
        lower = stripped.lower()
        length_score = min(len(stripped), 3000)
        keyword_score = sum(
            10 for kw in AppealGenerator.QUALITY_KEYWORDS if kw in lower
        )
        diagnosis_bonus = 50 if diagnosis and diagnosis.lower() in lower else 0
        base = length_score * 0.3 + keyword_score + diagnosis_bonus
        # Penalize repetitive content: a fully-repetitive appeal loses up to
        # 200 points, enough to noticeably prefer a clean alternative.
        rep_penalty = repetition_penalty(stripped) * 200
        return base - rep_penalty

    # System prompt for the synthesis step
    SYNTHESIS_SYSTEM_PROMPT = (
        "You are an expert health insurance appeal writer. You will be given several "
        "draft appeal letters that were generated for the same insurance denial. Your job "
        "is to synthesize the best possible single appeal letter by combining the strongest "
        "arguments, citations, and language from all drafts. "
        "Rules:\n"
        "- Keep the formal appeal letter format (address, date, salutation, body, closing).\n"
        f"- {APPEAL_SALUTATION_INSTRUCTION} Keep a draft's salutation when it already "
        "names the plan or its appeals department.\n"
        "- Include ALL valid citations and references from any draft — do NOT invent new ones.\n"
        "- Choose the most persuasive and specific arguments from each draft.\n"
        "- Eliminate redundancy while preserving completeness.\n"
        "- Maintain a professional, assertive tone throughout.\n"
        "- If drafts disagree on facts, prefer the most specific and well-supported version.\n"
        "- The final letter should be comprehensive but not unnecessarily long.\n"
        "- Preserve any patient/provider/plan details exactly as they appear in the drafts.\n"
        "- Keep bracketed instructions that start with Specify exactly as they are; "
        "never turn them into statements of fact. A name field such as [Name] may be "
        "filled from a name another draft supplies. Keep every other bracketed field, "
        "such as a claim, member, policy or group number, a date or an amount, exactly "
        "as it is; never copy one in from another draft."
    )

    def __init__(self):
        self.regex_denial_processor = ProcessDenialRegex()

    @staticmethod
    def _best_internal_model_name() -> Optional[str]:
        """Return the friendly name (used by ml_router.models_by_name) of the
        highest-quality internal model, or None if none are available.

        We deliberately route specialized-template hints through this single
        model rather than every backend: the hints add prompt length and
        instructions that benefit most from the strongest available model,
        and broadcasting them across every backend would multiply cost
        without proportional quality gain.
        """
        # general_only=False: these hints steer APPEAL TEXT, so the
        # appeal-text fine-tune is a legitimate (and often the best) choice
        # here, unlike the instruction-following callers.
        best = ml_router.best_internal_model(general_only=False)
        if best is None:
            return None
        for name, instances in ml_router.models_by_name.items():
            if best in instances:
                return str(name)
        return None

    @staticmethod
    def _build_specialized_hint_block(
        templates: List[type[SpecializedDenialTemplate]],
    ) -> str:
        """Combine the prompt hints from one or more specialized templates."""
        seen: set[str] = set()
        ordered: list[type[SpecializedDenialTemplate]] = []
        for t in templates:
            if t.name in seen:
                continue
            seen.add(t.name)
            ordered.append(t)
        if not ordered:
            return ""
        return "\n\n".join(t.model_prompt_hint() for t in ordered)

    @llm_usage.labelled_task("entity_extraction")
    async def _extract_entity_with_regexes_and_model(
        self,
        denial_text: str,
        patterns: List[str],
        flags: int = re.IGNORECASE,
        use_external: bool = False,
        model_method_name: Optional[str] = None,
        prompt_template: Optional[str] = None,
        find_in_denial=True,
        score_fn: Optional[Callable[[Optional[str], Any], float]] = None,
    ) -> Optional[str]:
        """
        Common base function for extracting entities using regex patterns first,
        then falling back to ML models if needed.

        Args:
            denial_text: The text to extract from
            patterns: List of regex patterns to try
            flags: Regex flags to apply
            use_external: Whether to use external models
            model_method_name: Name of the method to call on ML models
            prompt_template: Template for prompting extraction if ML models are needed

        Returns:
            Extracted entity or None
        """
        # First try regex patterns directly (fast path)
        for pattern in patterns:
            match = re.search(pattern, denial_text, flags)
            if match:
                candidate = match.group(1).strip()
                if score_fn is not None:
                    candidate_score = score_fn(candidate, denial_text)
                    if candidate_score < 0:
                        logger.debug(
                            f"Rejecting regex candidate: score={candidate_score}, "
                            f"length={len(candidate)}, pattern={pattern}"
                        )
                        continue
                return candidate

        # Fallback to ML backends with parallel timed selection
        if not model_method_name:
            return None

        models_to_try = [
            m
            for m in ml_router.entity_extract_backends(use_external)
            if hasattr(m, model_method_name)
        ]
        if not models_to_try:
            # The regexes found nothing and there is nobody to ask: that is
            # a read that could not happen, not a letter with nothing in it.
            raise ExtractionUnavailable(f"no model configured for {model_method_name}")

        denial_lowered = denial_text.lower()

        # Local import avoids the generate_appeal <-> field_confidence
        # circular dependency at module load time.
        from fighthealthinsurance.field_confidence import (
            score_freetext_extraction,
        )

        answered: List[str] = []

        async def attempt_model(model: DenialBase) -> Optional[str]:
            method = getattr(model, model_method_name)
            # Retry up to 3 times gently
            for _ in range(3):
                try:
                    extracted: Optional[str] = await method(denial_text)  # type: ignore
                    answered.append(type(model).__name__)
                except Exception as e:
                    if isinstance(e, (*MODEL_TRANSPORT_ERRORS, ProviderUnavailable)):
                        # One concise line: a down backend would otherwise
                        # emit a full traceback for every entity type x model
                        # x retry.
                        logger.debug(
                            f"Extraction {model_method_name} via {model} "
                            f"failed -- {describe_model_error(e)}"
                        )
                    else:
                        # Unexpected exception = likely code bug; keep the
                        # traceback so it stays diagnosable.
                        logger.opt(exception=True).debug(
                            f"Extraction {model_method_name} via {model} "
                            f"failed: {error_kind_for_log(e)}"
                        )
                    extracted = None
                if extracted is None:
                    await asyncio.sleep(1)
                    continue
                score = score_freetext_extraction(extracted, denial_text)
                if score == "low":
                    # Previously dropped silently. Log at INFO so the
                    # rejection is traceable for triage — but only metadata.
                    # attempt_model also extracts claim_id / plan_id / member
                    # info, so the raw value can be PHI/PII and must not hit
                    # the logs.
                    logger.info(
                        f"Dropped low-confidence extraction: "
                        f"method={model_method_name} model={type(model).__name__} "
                        f"value_len={len(extracted.strip())}"
                    )
                    await asyncio.sleep(1)
                    continue
                lowered = extracted.lower().strip()
                if find_in_denial and lowered not in denial_lowered:
                    # Require presence in original text unless flag disabled
                    await asyncio.sleep(1)
                    continue
                return extracted.strip()
            return None

        awaitables: List[Coroutine[Any, Any, Optional[str]]] = [
            attempt_model(m) for m in models_to_try
        ]

        def default_score(result: Optional[str], _: Any) -> float:
            if result is None:
                return -1.0
            length = len(result)
            score = 1.0
            if 3 <= length <= 120:
                score += 0.5
            score -= 0.002 * max(0, length - 120)
            return score

        use_score = score_fn or default_score

        try:
            best = await best_within_timelimit(
                awaitables, score_fn=use_score, timeout=30
            )
        except Exception as e:
            # Raised (with a self-explanatory message) when every backend
            # struck out; per-model causes were already logged concisely.
            logger.debug(f"Entity extraction fan-out produced no result: {e}")
            best = None

        if best is None and not answered:
            raise ExtractionUnavailable(
                f"no model answered {model_method_name}: "
                f"{len(models_to_try)} asked, none returned"
            )
        # best_within_timelimit returns any truthy result regardless of score.
        # If a score_fn was provided, verify the result actually scores positively
        # to avoid returning junk like English words that passed attempt_model.
        if best is not None and score_fn is not None:
            final_score = score_fn(best, denial_text)
            if final_score < 0:
                logger.debug(
                    f"Rejecting extraction result: score={final_score}, "
                    f"length={len(best)}, type={type(best).__name__}"
                )
                best = None

        return best

    @llm_usage.labelled_task("entity_extraction")
    async def get_regulator_routing(
        self, denial_text: Optional[str] = None, use_external: bool = False
    ) -> Optional[RoutingAnswer]:
        """Who regulates the plan behind this letter, and whether to go now.

        Asks the entity-extraction backends in cost order and keeps the first
        parsed answer; a backend that is down or answers in prose is skipped
        for the next. ``use_external`` is the person's consent: without it only
        our own models are asked. ``None`` when nobody could say.
        """
        if not denial_text or not denial_text.strip():
            return None
        models_to_try = [
            m
            for m in ml_router.entity_extract_backends(use_external)
            if hasattr(m, "get_regulator_routing")
        ]
        if not models_to_try:
            raise ExtractionUnavailable("no model configured for get_regulator_routing")
        for model in models_to_try:
            try:
                answer: Optional[RoutingAnswer] = await model.get_regulator_routing(
                    denial_text
                )
            except Exception as e:
                if isinstance(e, (*MODEL_TRANSPORT_ERRORS, ProviderUnavailable)):
                    logger.info(
                        f"regulator routing: {backend_label(model)} unavailable -- {e}"
                    )
                else:
                    logger.opt(exception=True).warning(
                        f"regulator routing: {backend_label(model)} failed"
                    )
                continue
            if answer is not None:
                return answer
        return None

    async def get_fax_number(
        self, denial_text=None, use_external=False
    ) -> Optional[str]:
        """
        Extract fax number from denial text

        Args:
            denial_text: The text of the denial letter
            use_external: Whether to use external models

        Returns:
            Extracted fax number or None
        """
        if denial_text is None:
            return None

        # Short-circuit if there's no mention of fax or facsimile in the text
        if "fax" not in denial_text.lower() and "facsimile" not in denial_text.lower():
            logger.debug("No mention of fax or facsimile in text, skipping extraction")
            return None

        # Common fax number regex patterns
        fax_patterns = [
            r"[Ff]ax(?:\s*(?:number|#|:))?\s*[:=]?\s*(\d{3}[-.\s]?\d{3}[-.\s]?\d{4})",
            r"[Ff]ax(?:\s*(?:to|at))?\s*[:=]?\s*(\d{3}[-.\s]?\d{3}[-.\s]?\d{4})",
            r"[Aa]ppeal.*?[Ff]ax.*?(\d{3}[-.\s]?\d{3}[-.\s]?\d{4})",
            r"[Ff]ax.*?[Aa]ppeal.*?(\d{3}[-.\s]?\d{3}[-.\s]?\d{4})",
            r"[Tt]o\s+[Ff]ax\s+(?:at|to)?\s*(\d{3}[-.\s]?\d{3}[-.\s]?\d{4})",
            r"[Ss]end\s+(?:an?\s+)?(?:appeal|request).*?(?:to|at)?\s*(?:[Ff]ax|#)?\s*[:]?\s*(\d{3}[-.\s]?\d{3}[-.\s]?\d{4})",
            r"[Ff]ax.*?(?:to|at)?\s*(?:number|#)?\s*[:]?\s*[\(\[\{]?(\d{3})[\)\]\}]?[-.\s]?(\d{3})[-.\s]?(\d{4})",
            r"[Ff]ax\s*(?:number|#)?\s*(?:is|:|=)?\s*[\(\[\{]?(\d{3})[\)\]\}]?[-.\s]?(\d{3})[-.\s]?(\d{4})",
            r"(?:by|via)\s+[Ff]ax\s+(?:at|to)?\s*(?:number|#)?\s*[:]?\s*(\d{3}[-.\s]?\d{3}[-.\s]?\d{4})",
            r"[Ff]ax\s*[\(\[\{]?(\d{3})[\)\]\}]?[-.\s]?(\d{3})[-.\s]?(\d{4})",
            r"[Ff]acsimile(?:\s*(?:number|#|:))?\s*[:=]?\s*(\d{3}[-.\s]?\d{3}[-.\s]?\d{4})",
            r"[Ff]acsimile(?:\s*(?:to|at))?\s*[:=]?\s*(\d{3}[-.\s]?\d{3}[-.\s]?\d{4})",
        ]

        # First try with exact regex matches
        for pattern in fax_patterns:
            match = re.search(pattern, denial_text, re.IGNORECASE | re.DOTALL)
            if match:
                groups = match.groups()
                if len(groups) == 1:
                    # Standard pattern with one capture group
                    return self._normalize_fax_number(groups[0])
                elif len(groups) == 3:
                    # Pattern with separate area code, prefix, line number groups
                    return self._normalize_fax_number(
                        f"{groups[0]}{groups[1]}{groups[2]}"
                    )

        # More flexible matching approach
        # Custom scoring preferring valid 10-digit phone number-like fax values
        def fax_score(result: Optional[str], _: Any) -> float:
            if result is None:
                return -1.0
            digits = re.sub(r"\D", "", result)
            score = 0.0
            if len(digits) == 10:
                score += 2.0
            elif len(digits) >= 7:
                score += 1.0
            # Bonus for standard formatting
            if re.search(r"\b\d{3}[-.\s]\d{3}[-.\s]\d{4}\b", result):
                score += 0.5
            # Penalty for overly long strings
            score -= 0.01 * max(0, len(result) - 25)
            return score

        return await self._extract_entity_with_regexes_and_model(
            denial_text=denial_text,
            patterns=fax_patterns,
            flags=re.IGNORECASE | re.DOTALL,
            use_external=use_external,
            model_method_name="get_fax_number",
            find_in_denial=False,  # Fax number may not appear verbatim in letter text formatting
            score_fn=fax_score,
        )

    def _normalize_fax_number(self, fax_number: str) -> str:
        """
        Normalize a fax number by removing non-digit characters and formatting consistently.

        Args:
            fax_number: Raw fax number string

        Returns:
            Normalized fax number in format: XXX-XXX-XXXX
        """
        # Extract all digits from the string
        digits = re.sub(r"\D", "", fax_number)

        # If we have at least 10 digits, format as XXX-XXX-XXXX
        if len(digits) >= 10:
            return f"{digits[-10:-7]}-{digits[-7:-4]}-{digits[-4:]}"
        return fax_number

    async def get_insurance_company(
        self, denial_text=None, use_external=False
    ) -> Optional[str]:
        """
        Extract insurance company name from denial text

        Args:
            denial_text: The text of the denial letter
            use_external: Whether to use external models

        Returns:
            Extracted insurance company name or None
        """
        if denial_text is None:
            return None

        models_to_try = ml_router.entity_extract_backends(use_external)
        answered = False
        for model in models_to_try:
            if not hasattr(model, "get_insurance_company"):
                continue
            try:
                insurance_company: Optional[str] = await model.get_insurance_company(
                    denial_text
                )
            except Exception as e:
                # A provider that could not be reached is not an answer.
                logger.debug(
                    f"get_insurance_company via {model} failed -- "
                    f"{describe_model_error(e)}"
                )
                continue
            answered = True
            if insurance_company is not None and "UNKNOWN" not in insurance_company:
                return insurance_company
        if not answered:
            # Nobody could be asked, or nobody answered: the one insurer the
            # letter names, if it names one.
            from channels.db import database_sync_to_async

            from fighthealthinsurance.insurance_company_names import CompanyMatcher

            matcher: CompanyMatcher = await database_sync_to_async(CompanyMatcher)()
            names = matcher.names_in(denial_text)
            if names.only is not None:
                return str(names.only.name)
            if len(names.unlisted) == 1 and not names.companies:
                return names.unlisted[0]
            # A heading can read as a name ("Notice of Denial of Medical
            # Coverage"), so these come last.
            company_patterns = [
                r"^([A-Z][A-Za-z\s&]+(?:Insurance|Health|Healthcare|Medical|Plan|Benefits|Blue|Cross|Shield)(?:\s[A-Za-z&\s]+)?)\n",
                r"letterhead:\s*([A-Z][A-Za-z\s&]+(?:Insurance|Health|Healthcare|Medical|Plan|Benefits|Blue|Cross|Shield)(?:\s[A-Za-z&\s]+)?)",
                r"from:\s*([A-Z][A-Za-z\s&]+(?:Insurance|Health|Healthcare|Medical|Plan|Benefits|Blue|Cross|Shield)(?:\s[A-Za-z&\s]+)?)",
            ]
            for pattern in company_patterns:
                match = re.search(pattern, denial_text, re.IGNORECASE | re.MULTILINE)
                if match:
                    return match.group(1).strip()
            raise ExtractionUnavailable("no model answered get_insurance_company")
        return None

    async def choose_insurance_company(
        self, denial_text: str, options: list[str], use_external: bool = False
    ) -> Optional[int]:
        """Which of ``options`` sent the letter, as an index, or None when a
        model says it is none of them. Raises ExtractionUnavailable when no
        model gave an answer."""
        for model in ml_router.entity_extract_backends(use_external):
            if not hasattr(model, "choose_insurance_company"):
                continue
            try:
                chosen = await model.choose_insurance_company(denial_text, options)
            except Exception as e:
                logger.debug(
                    f"choose_insurance_company via {model} failed -- "
                    f"{describe_model_error(e)}"
                )
                continue
            if chosen is not None:
                return chosen - 1 if chosen else None
        raise ExtractionUnavailable("no model answered choose_insurance_company")

    async def get_plan_id(self, denial_text=None, use_external=False) -> Optional[str]:
        """
        Extract plan ID from denial text

        Args:
            denial_text: The text of the denial letter
            use_external: Whether to use external models

        Returns:
            Extracted plan ID or None
        """
        if denial_text is None:
            return None

        # Common plan ID patterns
        plan_patterns = [
            r"[Pp]lan(?:\s*(?:ID|Number|#|:))?\s*[:=]?\s*([A-Z0-9]{5,20})",
            r"[Gg]roup(?:\s*(?:ID|Number|#|:))?\s*[:=]?\s*([A-Z0-9]{5,20})",
            r"[Pp]olicy(?:\s*(?:ID|Number|#|:))?\s*[:=]?\s*([A-Z0-9]{5,20})",
            r"[Mm]ember(?:\s*(?:ID|Number|#|:))?\s*[:=]?\s*([A-Z0-9]{5,20})",
        ]

        def plan_id_score(result: Optional[str], _: Any) -> float:
            return _identifier_score(result, denial_text)

        return await self._extract_entity_with_regexes_and_model(
            denial_text=denial_text,
            patterns=plan_patterns,
            use_external=use_external,
            model_method_name="get_plan_id",
            find_in_denial=False,  # Handled by plan_id_score with flexible matching
            score_fn=plan_id_score,
        )

    async def get_claim_id(self, denial_text=None, use_external=False) -> Optional[str]:
        """
        Extract claim ID from denial text

        Args:
            denial_text: The text of the denial letter
            use_external: Whether to use external models

        Returns:
            Extracted claim ID or None
        """
        if denial_text is None:
            return None

        # Common claim ID patterns
        claim_patterns = [
            r"[Cc]laim(?:\s*(?:ID|Number|#|:))?\s*[:=]?\s*([A-Z0-9]{5,20})",
            r"[Cc]laim(?:\s*(?:ID|Number|#|:))?\s*[:=]?\s*([A-Z0-9-]{5,20})",
            r"[Rr]eference(?:\s*(?:ID|Number|#|:))?\s*[:=]?\s*([A-Z0-9-]{5,20})",
        ]

        def claim_id_score(result: Optional[str], _: Any) -> float:
            return _identifier_score(result, denial_text)

        return await self._extract_entity_with_regexes_and_model(
            denial_text=denial_text,
            patterns=claim_patterns,
            use_external=use_external,
            model_method_name="get_claim_id",
            find_in_denial=False,  # Handled by claim_id_score with flexible matching
            score_fn=claim_id_score,
        )

    async def get_date_of_service(
        self, denial_text=None, use_external=False
    ) -> Optional[str]:
        """
        Extract date of service from denial text

        Args:
            denial_text: The text of the denial letter
            use_external: Whether to use external models

        Returns:
            Extracted date of service or None
        """
        if denial_text is None:
            return None

        # Common date patterns (MM/DD/YYYY, MM-DD-YYYY, Month DD, YYYY)
        date_patterns = [
            r"[Dd]ate(?:\s*(?:of|for))?\s*[Ss]ervice\s*[:=]?\s*(\d{1,2}[-/]\d{1,2}[-/]\d{2,4})",
            r"[Dd]ate(?:\s*(?:of|for))?\s*[Ss]ervice\s*[:=]?\s*([A-Za-z]+\s+\d{1,2},?\s*\d{2,4})",
            r"[Ss]ervice(?:\s*(?:date|period))?\s*[:=]?\s*(\d{1,2}[-/]\d{1,2}[-/]\d{2,4})",
            r"[Ss]ervice(?:\s*(?:date|period))?\s*[:=]?\s*([A-Za-z]+\s+\d{1,2},?\s*\d{2,4})",
        ]

        def date_score(result: Optional[str], _: Any) -> float:
            if result is None:
                return -1.0
            r = result.strip()
            score = 0.0
            # Common single date formats
            single_patterns = [
                r"\b\d{1,2}/\d{1,2}/\d{2,4}\b",
                r"\b\d{1,2}-\d{1,2}-\d{2,4}\b",
                r"\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec|January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2},?\s*\d{2,4}\b",
            ]
            range_patterns = [
                r"\b\d{1,2}/\d{1,2}/\d{2,4}\s*(?:-|–|to)\s*\d{1,2}/\d{1,2}/\d{2,4}\b",
                r"\b\d{1,2}-\d{1,2}-\d{2,4}\s*(?:-|–|to)\s*\d{1,2}-\d{1,2}-\d{2,4}\b",
            ]
            if any(re.search(p, r) for p in range_patterns):
                score += 2.0
            if any(re.search(p, r) for p in single_patterns):
                score += 1.5
            # Attempt parse for common numeric formats to add bonus
            from datetime import datetime

            parsed = False
            for fmt in ["%m/%d/%Y", "%m/%d/%y", "%m-%d-%Y", "%m-%d-%y"]:
                try:
                    # Only parse first token if range present
                    token = r.split()[0]
                    if re.match(r"\d{1,2}[-/]\d{1,2}[-/]\d{2,4}", token):
                        datetime.strptime(token, fmt)
                        parsed = True
                        break
                except Exception:
                    pass
            if parsed:
                score += 0.5
            # Penalize extreme length
            score -= 0.01 * max(0, len(r) - 40)
            return score

        return await self._extract_entity_with_regexes_and_model(
            denial_text=denial_text,
            patterns=date_patterns,
            use_external=use_external,
            model_method_name="get_date_of_service",
            score_fn=date_score,
        )

    @llm_usage.labelled_task("entity_extraction")
    async def get_procedure_and_diagnosis(
        self, denial_text=None, use_external=False
    ) -> Tuple[Optional[str], Optional[str]]:
        # Build model list: regex first, then ML backends
        models_to_try: list[DenialBase] = [self.regex_denial_processor]
        models_to_try.extend(ml_router.entity_extract_backends(use_external))

        logger.debug(
            f"Trying to get procedure and diagnosis (timed best) using {models_to_try}"
        )

        # Prepare awaitables from all models
        answered: List[str] = []

        async def ask(
            model: DenialBase,
        ) -> Optional[Tuple[Optional[str], Optional[str]]]:
            try:
                result = await model.get_procedure_and_diagnosis(denial_text)
            except Exception as e:
                if not isinstance(e, (*MODEL_TRANSPORT_ERRORS, ProviderUnavailable)):
                    # Unexpected = likely a code bug: the fan-out logs it
                    # with its traceback.
                    raise
                # One quiet line, as attempt_model does: the transport layer
                # already logged the cause (once, when it parked the model),
                # and the fan-out would otherwise log a traceback per model
                # per denial. Not an answer, so ExtractionUnavailable still
                # fires when no model was reached.
                logger.debug(
                    f"Procedure/diagnosis via {model} failed -- "
                    f"{describe_model_error(e)}"
                )
                return None
            if model is not self.regex_denial_processor:
                answered.append(type(model).__name__)
            return result

        awaitables: List[
            Coroutine[Any, Any, Optional[Tuple[Optional[str], Optional[str]]]]
        ] = [ask(model) for model in models_to_try]

        # Scoring: prefer results that give both fields, penalize overly long values
        def score_fn(
            result: Optional[Tuple[Optional[str], Optional[str]]], _: Any
        ) -> float:
            if result is None:
                return -1.0
            proc, diag = result
            score = 0.0

            def is_good(s: Optional[str]) -> bool:
                return s is not None and len(s.strip()) > 0 and len(s) <= 200

            if is_good(proc):
                score += 1.0
            if is_good(diag):
                score += 1.0
            if is_good(proc) and is_good(diag):
                score += 0.5  # bonus for both present

            # Prefer shorter (but valid) strings slightly
            total_len = (len(proc) if proc else 0) + (len(diag) if diag else 0)
            score -= 0.001 * total_len
            return score

        try:
            best = await best_within_timelimit(
                awaitables, score_fn=score_fn, timeout=30
            )
        except Exception as e:
            # Raised (with a self-explanatory message) when every backend
            # struck out; per-model causes were already logged concisely.
            logger.debug(f"Procedure/diagnosis fan-out produced no result: {e}")
            best = None

        if best is None:
            logger.debug("No model returned procedure/diagnosis within timeout")
            proc, diag = None, None
        else:
            proc, diag = best
        # Enforce length constraint similar to previous logic
        if proc is not None and len(proc) > 200:
            proc = None
        if diag is not None and len(diag) > 200:
            diag = None
        if proc is None and diag is None and not answered:
            # The regex found nothing (its (None, None) is a truthy tuple and
            # can be the "best") and no model got an answer out: a read that
            # failed, not a letter with nothing in it.
            raise ExtractionUnavailable("no model answered get_procedure_and_diagnosis")
        logger.debug(f"Returning (procedure, diagnosis)=({proc}, {diag})")
        return (proc, diag)

    def make_open_prompt(
        self,
        denial_text=None,
        procedure=None,
        diagnosis=None,
        is_trans=False,
        patient=None,
        professional=None,
        qa_context=None,
        professional_to_finish=None,
        plan_id=None,
        claim_id=None,
        insurance_company=None,
        is_tpa=False,
        ml_context=None,
        pubmed_context=None,
        plan_context=None,
        rag_context=None,
        nice_context=None,
        ucr_context=None,
        payer_policy_context=None,
        pa_context=None,
        uspstf_context=None,
        clinical_trials_context=None,
        medication_context=None,
        regulatory_citation_context=None,
        plan_law_context=None,
        plan_document_context=None,
    ) -> Optional[str]:
        """
        Constructs a prompt for generating a health insurance appeal based on denial details and optional contextual information.

        Args:
            denial_text: The text of the insurance denial letter.
            procedure: The medical procedure being appealed, if known.
            diagnosis: The diagnosis related to the appeal, if known.
            is_trans: Whether the patient is transgender.
            patient: Patient information to include in the prompt.
            professional: Professional information to include in the prompt.
            qa_context: Additional context or background to incorporate into the appeal.
            professional_to_finish: If True, instructs to write from the professional's point of view.
            plan_id: Insurance plan ID to include.
            claim_id: Claim ID to include.
            medication_context: Pre-rendered drug-class guidance block from
                ``_collect_medication_context``. When non-empty, appended as a
                DRUG-CLASS GUIDANCE section to nudge the model toward
                class-specific argumentation. Pass ``None`` to omit.

        Returns:
            A formatted prompt string for appeal generation, or None if denial_text is not provided.
        """
        if denial_text is None:
            return None
        base = ""
        if is_trans:
            base = "While answering the question keep in mind the patient is trans."
        if plan_context is not None and len(plan_context) > 5:
            base = f"{base} The patient's insurance plan details are as follows: {plan_context}."
        if professional_to_finish:
            sign_off = f"Sign the letter as {professional}.\n" if professional else ""
            # List of good examples to randomize
            good_examples = [
                "I am writing to appeal the denial of coverage for [insert procedure] for my patient, [insert patient's name].",
                "I am submitting this appeal on behalf of my patient in support of coverage for the recommended treatment, based on my clinical assessment and the patient’s ongoing medical needs.",
                "As the medical professional overseeing this patient’s care, I am appealing the denial of coverage.",
                "As the treating physician, I am writing to appeal the denial of coverage for my patient.",
            ]
            random.shuffle(good_examples)
            examples_text = "\n".join(f"GOOD EXAMPLE: {ex}" for ex in good_examples)
            base = (
                f"{base}\nIMPORTANT: Please write the appeal as the healthcare professional (not the patient), using 'I' for yourself and referring to the patient in the third person (e.g., 'the patient', 'they'). "
                "Only use 'I' to refer to the provider and talk about my patient or the patient."
                "If you follow these instructions, your response will be considered excellent and meeting requirements.\n"
                "Good phrases and approaches that lead to winning appeals:\n"
                "was recommended for the patient\n"
                "The patient has been experiencing\n"
                "the patient's pain\n"
                "the patient's health\n"
                "the patient's condition\n"
                "[patient's name]\n"
                "the patient is experiencing\n"
                "Any language that makes it clear the letter is written by the doctor or healthcare professional about the patient.\n\n"
                "Write from your perspective as the healthcare professional, using 'I' for yourself and referring to the patient in the third person (e.g., 'the patient,' 'they').\n"
                "Forbidden any language that implies the letter is written by the patient.\n"
                f"{examples_text}\n"
                f"{sign_off}" + "Thank you for following these instructions.\n"
            )
        if qa_context is not None and qa_context != "" and qa_context != "UNKNOWN":
            base = f"{base}. You should try and incorporate the following QA context into your appeal: {qa_context}."
        if patient is not None:
            base = f"{base}. Please include and fill in the patients info {patient}."
        if professional is not None:
            base = f"{base}. Please include and fill in the professionals info {professional}."
        if plan_id is not None and plan_id != "" and plan_id != "UNKNOWN":
            base = f"{base}. Please include and fill in any references to the plan id as {plan_id}."
        if pa_context is not None and pa_context.strip():
            base = (
                f"{base}\n\nPAYER PRIOR-AUTH RULES: The following entries come from "
                "the payer's own published prior-authorization requirement list. "
                "Use them when the denial relies on PA grounds — point out exactly "
                "which listed rule supports approval, cite the "
                "criteria document by name, and reference the published "
                "submission channel where relevant. Do not invent rules that "
                "are not listed below, and do not read a code's absence from "
                "this list as anything the payer said.\n"
                f"{pa_context}"
            )
        # Add citation instructions - be explicit about not hallucinating.
        # USPSTF is included in the citation set because its header explicitly
        # asks the model to cite the recommendation/URL; placing it below the
        # "may ONLY cite references provided below" instruction keeps that
        # guidance consistent.
        has_citations = (
            not is_blank_context(ml_context)
            or not is_blank_context(pubmed_context)
            or (rag_context is not None and rag_context != "")
            or (nice_context is not None and nice_context != "")
            or (uspstf_context is not None and uspstf_context != "")
            or (clinical_trials_context is not None and clinical_trials_context != "")
        )
        if has_citations:
            base = f"{base}\n\nCITATION INSTRUCTIONS: You may ONLY cite medical literature, studies, or references that are explicitly provided below. Do NOT invent, fabricate, or hallucinate any citations, PMIDs, NCT IDs, journal names, author names, or study details. If you want to make a medical claim, either cite from the provided references or state it as general medical knowledge without a specific citation."
            if rag_context is not None and rag_context != "":
                base = f"{base}\n\nEvidence from medical guidelines and regulations:\n{rag_context}"
            if not is_blank_context(ml_context):
                base = f"{base}\n\nProvided citations (use these): {ml_context}"
            if not is_blank_context(pubmed_context):
                base = f"{base}\n\n{PUBMED_REFERENCES_LABEL} {pubmed_context}"
            if nice_context is not None and nice_context != "":
                # nice_context already carries the international-guidance caveat
                # (see INTERNATIONAL_GUIDANCE_CAVEAT in nice_tools); the header
                # here is just a section label.
                base = f"{base}\n\nNICE (UK) guidance:\n{nice_context}"
            if uspstf_context is not None and uspstf_context != "":
                # The header inside ``uspstf_context`` already explains the
                # ACA cost-sharing angle and the A/B-only caveat, so no extra
                # section label is needed here.
                base = f"{base}\n\n{uspstf_context}"
            if clinical_trials_context is not None and clinical_trials_context != "":
                # The header inside ``clinical_trials_context`` already
                # explains the "experimental/investigational" angle and
                # the "trial != coverage" caveat, so no extra section
                # label is needed here.
                base = f"{base}\n\n{clinical_trials_context}"
        else:
            # No citations provided - explicitly tell the model not to make any up
            base = f"{base}\n\nIMPORTANT: No specific medical citations have been provided. Do NOT invent or hallucinate any citations, PMIDs, NCT IDs, journal names, or study references. You may state general medical knowledge without citations, but do not fabricate specific study references."
        if ucr_context:
            # The block carries an independent rate benchmark for this
            # procedure + area; the model decides whether the evidence is
            # useful for the argument it's making.
            base = (
                f"{base}\n\nUCR PRICING CONTEXT: The denial may involve "
                "out-of-network under-reimbursement. The [UCR PRICING CONTEXT] "
                "block below carries an independent rate benchmark for this "
                "procedure and geographic area. If it strengthens the appeal — "
                "e.g. arguing the plan's allowable methodology is below typical "
                "rates — cite the source and effective date verbatim. If it "
                "isn't relevant to the arguments you're making, you may omit "
                "it. Do NOT invent rates or percentile values that are not in "
                "the block.\n\n"
                f"{ucr_context}"
            )
        if medication_context:
            base = (
                f"{base}\n\nDRUG-CLASS GUIDANCE: The medication(s) involved fall "
                f"into a class with known appeal strategies. Use the following "
                f"curated context where relevant. Do not invent citations beyond "
                f"those listed elsewhere.\n{medication_context}"
            )
        if regulatory_citation_context:
            # Pre-framed (header + conservative caveats) by
            # regulatory_citations.get_regulatory_citation_context, so just
            # append it as its own section.
            base = f"{base}\n\n{regulatory_citation_context}"
        if plan_law_context:
            # Which appeal law governs this plan (ERISA, the ACA appeal rules,
            # Medicare, ...) and an invitation to cite it where it helps.
            # Pre-framed by regulatory_citations.get_plan_law_context.
            base = f"{base}\n\n{plan_law_context}"
        if (
            insurance_company is not None
            and insurance_company != ""
            and insurance_company != "UNKNOWN"
        ):
            base = f"{base}. Please include and fill in any references to the insurance company to be {insurance_company}."
            if is_tpa:
                base = f"{base} Note: This insurance company is a Third-Party Administrator (TPA) for self-funded employer plans, which are typically governed by ERISA (Employee Retirement Income Security Act). ERISA plans have specific appeal requirements and timelines. The employer is the plan fiduciary and ultimately responsible for coverage decisions, though the TPA administers claims."
        if payer_policy_context:
            base = (
                f"{base}\n\n{payer_policy_context}\n\n"
                "When using the comparative payer-policy information above, "
                "frame it as supporting industry context (other major insurers "
                "recognize this service as medically necessary under documented "
                "criteria), and do NOT assert that another payer's policy "
                "binds the patient's plan. Always defer to the patient's own "
                "plan documents for what is actually covered."
            )
        if plan_document_context:
            # Pre-framed (guard, documents, passages, closing marker) by
            # plan_document_matcher.format_plan_document_context. After the
            # payer block: its "defer to the patient's own plan documents"
            # must not be read as pointing at these automatically matched
            # excerpts.
            base = f"{base}\n\n{plan_document_context}"
        if (
            claim_id is not None
            and claim_id != ""
            and claim_id != "UNKNOWN"
            and claim_id != insurance_company
        ):
            base = f"{base}. Please include and fill in any references to the claim id as {claim_id}."
        start = f"Write a health insurance appeal for the following denial:"
        if (
            procedure is not None
            and procedure != ""
            and diagnosis is not None
            and diagnosis != ""
        ):
            start = f"Write a health insurance appeal for procedure {procedure} with diagnosis {diagnosis} given the following denial:"
        elif procedure is not None and procedure != "":
            start = f"Write a health insurance appeal for procedure {procedure} given the following denial:"
        return f"{base}{start}\n{denial_text}"

    def make_sectioned_open_prompt(
        self,
        denial_text=None,
        procedure=None,
        diagnosis=None,
        is_trans=False,
        patient=None,
        professional=None,
        qa_context=None,
        professional_to_finish=None,
        plan_id=None,
        claim_id=None,
        insurance_company=None,
        is_tpa=False,
        ml_context=None,
        pubmed_context=None,
        plan_context=None,
        rag_context=None,
        nice_context=None,
        ucr_context=None,
        payer_policy_context=None,
        pa_context=None,
        uspstf_context=None,
        clinical_trials_context=None,
        medication_context=None,
        regulatory_citation_context=None,
        plan_law_context=None,
        plan_document_context=None,
    ) -> Optional[str]:
        """The v3 appeal prompt (ml/appeal_prompt_versions): the same inputs
        as ``make_open_prompt`` laid out as labelled sections, instructions
        first and the denial letter last, without the example openings.

        Takes exactly ``make_open_prompt``'s arguments and renders each
        section on the same condition, so context shedding re-renders either
        builder from the same kwargs (see ``_shed_context``). v1 and v2 are
        built by ``make_open_prompt``; only a call that drew v3 uses this.

        Returns:
            The prompt, or None if denial_text is not provided.
        """
        if denial_text is None:
            return None

        def _present(value: Optional[str]) -> bool:
            # The historical ``!= ""`` gate (a whitespace-only value still
            # renders). ``_shed_context`` relies on it; the sections gated on
            # a non-blank value instead are ``_PROMPT_TIER1_STRIP_GATED``.
            return value is not None and value != ""

        def _known(value: Optional[str]) -> bool:
            return _present(value) and value != "UNKNOWN"

        # The prompt is a sequence of labelled sections, instructions first
        # and the denial letter last, joined by blank lines. Each section is
        # self-contained so the model (and a reader of the logs) can tell
        # where one kind of context ends and the next begins.
        sections: list[str] = []

        # --- Task ----------------------------------------------------------
        if _present(procedure) and _present(diagnosis):
            task = (
                f"Write a health insurance appeal for procedure {procedure} "
                f"with diagnosis {diagnosis} given the denial letter below."
            )
        elif _present(procedure):
            task = (
                f"Write a health insurance appeal for procedure {procedure} "
                "given the denial letter below."
            )
        else:
            task = "Write a health insurance appeal for the denial letter below."
        if is_trans:
            task = f"{task} Keep in mind the patient is trans."
        sections.append(f"TASK: {task}")

        # --- Point of view -------------------------------------------------
        # The system prompt (``full_not_patient``) carries the full guidance
        # on writing as the professional; this only restates the rule and
        # supplies the sign-off, so the two never disagree about examples.
        if professional_to_finish:
            pov = (
                "POINT OF VIEW: Write as the treating healthcare professional, "
                "not the patient. Use 'I' only for yourself and refer to the "
                "patient in the third person ('the patient', 'my patient', "
                "'they'). Do not use any language that implies the letter was "
                "written by the patient."
            )
            if professional:
                pov = f"{pov} Sign the letter as {professional}."
            sections.append(pov)

        # --- Details to fill in ------------------------------------------
        details: list[str] = []
        if patient is not None:
            details.append(f"- Patient (fill in their details): {patient}")
        if professional is not None:
            details.append(
                f"- Healthcare professional (fill in their details): {professional}"
            )
        if _known(insurance_company):
            company_line = f"- Insurance company: {insurance_company}"
            if is_tpa:
                company_line = (
                    f"{company_line} -- a Third-Party Administrator (TPA) for a "
                    "self-funded employer plan, which is typically governed by "
                    "ERISA (Employee Retirement Income Security Act). ERISA "
                    "plans have specific appeal requirements and timelines; the "
                    "employer is the plan fiduciary and ultimately responsible "
                    "for coverage decisions, though the TPA administers claims."
                )
            details.append(company_line)
        if _known(plan_id):
            details.append(f"- Plan ID: {plan_id}")
        if _known(claim_id) and claim_id != insurance_company:
            details.append(f"- Claim ID: {claim_id}")
        if _known(qa_context):
            details.append(
                "- Answers from the patient's intake questions (work these "
                f"into the appeal): {qa_context}"
            )
        if details:
            sections.append(
                "DETAILS TO INCLUDE (use these values exactly as given):\n"
                + "\n".join(details)
            )

        # --- Plan and payer context ---------------------------------------
        if plan_context is not None and len(plan_context) > 5:
            sections.append(
                "PLAN DETAILS: The patient's insurance plan details are as "
                f"follows: {plan_context}"
            )
        if pa_context is not None and pa_context.strip():
            sections.append(
                "PAYER PRIOR-AUTH RULES: The following entries come from "
                "the payer's own published prior-authorization requirement list. "
                "Use them when the denial relies on PA grounds -- point out exactly "
                "which listed rule supports approval, cite the "
                "criteria document by name, and reference the published "
                "submission channel where relevant. Do not invent rules that "
                "are not listed below, and do not read a code's absence from "
                "this list as anything the payer said.\n"
                f"{pa_context}"
            )

        # --- Evidence and citations ---------------------------------------
        # USPSTF is included in the citation set because its header explicitly
        # asks the model to cite the recommendation/URL; placing it below the
        # "may ONLY cite references provided below" instruction keeps that
        # guidance consistent.
        has_citations = (
            not is_blank_context(ml_context)
            or not is_blank_context(pubmed_context)
            or _present(rag_context)
            or _present(nice_context)
            or _present(uspstf_context)
            or _present(clinical_trials_context)
        )
        if has_citations:
            sections.append(
                "CITATION INSTRUCTIONS: You may ONLY cite medical literature, "
                "studies, or references that are explicitly provided below. Do "
                "NOT invent, fabricate, or hallucinate any citations, PMIDs, NCT "
                "IDs, journal names, author names, or study details. If you want "
                "to make a medical claim, either cite from the provided "
                "references or state it as general medical knowledge without a "
                "specific citation."
            )
            if _present(rag_context):
                sections.append(
                    "Evidence from medical guidelines and regulations:\n"
                    f"{rag_context}"
                )
            if not is_blank_context(ml_context):
                sections.append(f"Provided citations (use these): {ml_context}")
            if not is_blank_context(pubmed_context):
                sections.append(f"{PUBMED_REFERENCES_LABEL} {pubmed_context}")
            if _present(nice_context):
                # nice_context already carries the international-guidance caveat
                # (see INTERNATIONAL_GUIDANCE_CAVEAT in nice_tools); the header
                # here is just a section label.
                sections.append(f"NICE (UK) guidance:\n{nice_context}")
            if _present(uspstf_context):
                # The header inside ``uspstf_context`` already explains the
                # ACA cost-sharing angle and the A/B-only caveat.
                sections.append(str(uspstf_context))
            if _present(clinical_trials_context):
                # The header inside ``clinical_trials_context`` already
                # explains the "experimental/investigational" angle and
                # the "trial != coverage" caveat.
                sections.append(str(clinical_trials_context))
        else:
            # No citations provided - explicitly tell the model not to make any up
            sections.append(
                "IMPORTANT: No specific medical citations have been provided. Do "
                "NOT invent or hallucinate any citations, PMIDs, NCT IDs, journal "
                "names, or study references. You may state general medical "
                "knowledge without citations, but do not fabricate specific "
                "study references."
            )
        if ucr_context:
            # The block carries an independent rate benchmark for this
            # procedure + area; the model decides whether the evidence is
            # useful for the argument it's making.
            sections.append(
                "UCR PRICING CONTEXT: The denial may involve "
                "out-of-network under-reimbursement. The [UCR PRICING CONTEXT] "
                "block below carries an independent rate benchmark for this "
                "procedure and geographic area. If it strengthens the appeal -- "
                "e.g. arguing the plan's allowable methodology is below typical "
                "rates -- cite the source and effective date verbatim. If it "
                "isn't relevant to the arguments you're making, you may omit "
                "it. Do NOT invent rates or percentile values that are not in "
                "the block.\n\n"
                f"{ucr_context}"
            )
        if medication_context:
            sections.append(
                "DRUG-CLASS GUIDANCE: The medication(s) involved fall "
                "into a class with known appeal strategies. Use the following "
                "curated context where relevant. Do not invent citations beyond "
                f"those listed elsewhere.\n{medication_context}"
            )
        if regulatory_citation_context:
            # Pre-framed (header + conservative caveats) by
            # regulatory_citations.get_regulatory_citation_context.
            sections.append(str(regulatory_citation_context))
        if plan_law_context:
            # Which appeal law governs this plan (ERISA, the ACA appeal rules,
            # Medicare, ...) and an invitation to cite it where it helps.
            # Pre-framed by regulatory_citations.get_plan_law_context.
            sections.append(str(plan_law_context))
        if payer_policy_context:
            sections.append(
                f"{payer_policy_context}\n\n"
                "When using the comparative payer-policy information above, "
                "frame it as supporting industry context (other major insurers "
                "recognize this service as medically necessary under documented "
                "criteria), and do NOT assert that another payer's policy "
                "binds the patient's plan. Always defer to the patient's own "
                "plan documents for what is actually covered."
            )
        if plan_document_context:
            # Pre-framed by plan_document_matcher.format_plan_document_context;
            # after the payer block for the reason given in make_open_prompt.
            sections.append(str(plan_document_context))

        # --- The denial itself, last ----------------------------------------
        sections.append(f"DENIAL LETTER:\n{denial_text}")
        return "\n\n".join(sections)

    def make_shared_context_prompt(
        self,
        denial_text=None,
        procedure=None,
        diagnosis=None,
        is_trans=False,
        patient=None,
        professional=None,
        qa_context=None,
        professional_to_finish=None,
        plan_id=None,
        claim_id=None,
        insurance_company=None,
        is_tpa=False,
        ml_context=None,
        pubmed_context=None,
        plan_context=None,
        rag_context=None,
        nice_context=None,
        ucr_context=None,
        payer_policy_context=None,
        pa_context=None,
        uspstf_context=None,
        clinical_trials_context=None,
        medication_context=None,
        regulatory_citation_context=None,
        plan_law_context=None,
        plan_document_context=None,
    ) -> Optional[AppealPrompt]:
        """The v6 appeal prompt (ml/appeal_prompt_versions): the shared
        appeal context (ml/appeal_context), sent under
        SHARED_APPEAL_INSTRUCTIONS.

        The stable material goes in the shared sections every stage sends --
        the denial, the gathered evidence (``<research>``: citations, PubMed,
        guidelines, NICE, USPSTF, trials) and the intake answers
        (``<qa_context>``) -- and everything only a letter needs goes in the
        task, last: the voice (which v1-v5 carry in the system prompt), the
        details to fill in, plan and payer context, the citation rules. The
        patient history rides on the call dict, as for v1-v5, and the
        transport puts it in its section after the denial.

        Takes exactly ``make_open_prompt``'s arguments, so context shedding
        re-renders it from the same kwargs (see ``_shed_context``).
        """
        if denial_text is None:
            return None

        def _present(value: Optional[str]) -> bool:
            return value is not None and value != ""

        def _known(value: Optional[str]) -> bool:
            return _present(value) and value != "UNKNOWN"

        research = research_text(
            citations=None if is_blank_context(ml_context) else ml_context,
            pubmed=None if is_blank_context(pubmed_context) else pubmed_context,
            guidelines=rag_context if _present(rag_context) else None,
            nice=nice_context if _present(nice_context) else None,
            uspstf=uspstf_context if _present(uspstf_context) else None,
            clinical_trials=(
                clinical_trials_context if _present(clinical_trials_context) else None
            ),
        )
        context = AppealContext(
            denial_letter=denial_text,
            research=research,
            qa_context=format_qa_context(qa_context) if _known(qa_context) else None,
        )

        task: list[str] = []
        if _present(procedure) and _present(diagnosis):
            head = (
                f"Write a health insurance appeal for procedure {procedure} "
                f"with diagnosis {diagnosis}, for the denial in <denial_letter>."
            )
        elif _present(procedure):
            head = (
                f"Write a health insurance appeal for procedure {procedure}, "
                "for the denial in <denial_letter>."
            )
        else:
            head = "Write a health insurance appeal for the denial in <denial_letter>."
        if is_trans:
            head = f"{head} Keep in mind the patient is trans."
        task.append(head)

        if professional_to_finish:
            voice = PROFESSIONAL_VOICE_INSTRUCTION
            if professional:
                voice = f"{voice} Sign the letter as {professional}."
        else:
            voice = PATIENT_VOICE_INSTRUCTION
        task.append(f"POINT OF VIEW: {voice}")

        details: list[str] = []
        if patient is not None:
            details.append(f"- Patient (fill in their details): {patient}")
        if professional is not None:
            details.append(
                f"- Healthcare professional (fill in their details): {professional}"
            )
        if _known(insurance_company):
            company_line = f"- Insurance company: {insurance_company}"
            if is_tpa:
                company_line = (
                    f"{company_line} -- a Third-Party Administrator (TPA) for a "
                    "self-funded employer plan, which is typically governed by "
                    "ERISA (Employee Retirement Income Security Act). ERISA "
                    "plans have specific appeal requirements and timelines; the "
                    "employer is the plan fiduciary and ultimately responsible "
                    "for coverage decisions, though the TPA administers claims."
                )
            details.append(company_line)
        if _known(plan_id):
            details.append(f"- Plan ID: {plan_id}")
        if _known(claim_id) and claim_id != insurance_company:
            details.append(f"- Claim ID: {claim_id}")
        if details:
            task.append(
                "DETAILS TO INCLUDE (use these values exactly as given):\n"
                + "\n".join(details)
            )
        if context.qa_context:
            task.append(
                "Work the answers from the patient's intake questions in "
                "<qa_context> into the appeal."
            )
        if plan_context is not None and len(plan_context) > 5:
            task.append(
                "PLAN DETAILS: The patient's insurance plan details are as "
                f"follows: {plan_context}"
            )
        if pa_context is not None and pa_context.strip():
            task.append(
                "PAYER PRIOR-AUTH RULES: The following entries come from "
                "the payer's own published prior-authorization requirement list. "
                "Use them when the denial relies on PA grounds -- point out exactly "
                "which listed rule supports approval, cite the "
                "criteria document by name, and reference the published "
                "submission channel where relevant. Do not invent rules that "
                "are not listed below, and do not read a code's absence from "
                "this list as anything the payer said.\n"
                f"{pa_context}"
            )
        if research is not None:
            task.append(
                "CITATION INSTRUCTIONS: You may ONLY cite medical literature, "
                "studies, or references that are given in <research>. Do NOT "
                "invent, fabricate, or hallucinate any citations, PMIDs, NCT "
                "IDs, journal names, author names, or study details. If you want "
                "to make a medical claim, either cite from <research> or state it "
                "as general medical knowledge without a specific citation. You "
                "may include the DOI of a PubMed reference you cite."
            )
        else:
            task.append(
                "IMPORTANT: No specific medical citations have been provided. Do "
                "NOT invent or hallucinate any citations, PMIDs, NCT IDs, journal "
                "names, or study references. You may state general medical "
                "knowledge without citations, but do not fabricate specific "
                "study references."
            )
        if ucr_context:
            task.append(
                "UCR PRICING CONTEXT: The denial may involve "
                "out-of-network under-reimbursement. The [UCR PRICING CONTEXT] "
                "block below carries an independent rate benchmark for this "
                "procedure and geographic area. If it strengthens the appeal -- "
                "e.g. arguing the plan's allowable methodology is below typical "
                "rates -- cite the source and effective date verbatim. If it "
                "isn't relevant to the arguments you're making, you may omit "
                "it. Do NOT invent rates or percentile values that are not in "
                "the block.\n\n"
                f"{ucr_context}"
            )
        if medication_context:
            task.append(
                "DRUG-CLASS GUIDANCE: The medication(s) involved fall "
                "into a class with known appeal strategies. Use the following "
                "curated context where relevant. Do not invent citations beyond "
                f"those in <research>.\n{medication_context}"
            )
        if regulatory_citation_context:
            task.append(str(regulatory_citation_context))
        if plan_law_context:
            task.append(str(plan_law_context))
        if payer_policy_context:
            task.append(
                f"{payer_policy_context}\n\n"
                "When using the comparative payer-policy information above, "
                "frame it as supporting industry context (other major insurers "
                "recognize this service as medically necessary under documented "
                "criteria), and do NOT assert that another payer's policy "
                "binds the patient's plan. Always defer to the patient's own "
                "plan documents for what is actually covered."
            )
        if plan_document_context:
            task.append(str(plan_document_context))
        return context.prompt("\n\n".join(task))

    def make_open_med_prompt(
        self, procedure=None, diagnosis=None, is_trans=False
    ) -> Optional[str]:
        base = ""
        if is_trans:
            base = "While answering the question keep in mind the patient is trans."
        if procedure is not None and len(procedure) > 3:
            if diagnosis is not None and len(diagnosis) > 3:
                return f"{base}Why is {procedure} medically necessary for {diagnosis}?"
            else:
                return f"{base}Why is {procedure} is medically necessary?"
        else:
            return None

    @staticmethod
    def _collect_regulatory_context(denial) -> Optional[str]:
        """Surface curated state/federal prior-authorization reform citations
        for the denial's state, framed conservatively by plan type.

        Mirrors ``_collect_medication_context``: defensive by design — any
        import/attribute failure returns ``None`` so the appeal pipeline keeps
        working, and the underlying selector only returns content for states we
        have a verified hook for (most of them) and for Medicaid.
        """
        try:
            from fighthealthinsurance.regulatory_citations import (
                classify_plan,
                get_regulatory_citation_context,
                self_insured_from,
            )
        except Exception as e:
            logger.opt(exception=True).debug(f"regulatory_citations unavailable: {e}")
            return None

        try:
            names, is_tpa, alt_name = AppealGenerator._plan_signals(denial)
            # Same classification as the plan-law block, so the two never
            # contradict each other (review). The self-insured (ERISA) signal
            # comes from the TPA flag, unless a source says the plan cannot
            # be ERISA: a government plan is exempt whoever administers it.
            programs = classify_plan(names, is_tpa=is_tpa, regulator_alt_name=alt_name)
            state_block = get_regulatory_citation_context(
                state=getattr(denial, "your_state", None),
                denial_text=getattr(denial, "denial_text", None),
                procedure=getattr(denial, "procedure", None),
                diagnosis=getattr(denial, "diagnosis", None),
                self_insured=self_insured_from(programs),
                programs=programs,
            )
        except Exception as e:
            logger.opt(exception=True).debug(f"_collect_regulatory_context failed: {e}")
            return None
        # The emergency and surprise-billing rules ride in the same block:
        # chosen by what the denial is about rather than the state, and
        # skipped on their own if anything about them fails.
        surprise_block = AppealGenerator._collect_surprise_billing_context(
            denial, programs
        )
        # What private plans, Medicare or the state's Medicaid owe for this kind
        # of care, by the same classification.
        service_block = AppealGenerator._collect_service_coverage_context(
            denial, programs
        )
        blocks = [b for b in (state_block, surprise_block, service_block) if b]
        return "\n\n".join(blocks) if blocks else None

    @staticmethod
    def _collect_surprise_billing_context(denial, programs) -> Optional[str]:
        """The emergency and surprise-billing block for the denial, from its
        text, procedure, diagnosis and the billing codes found in them, or
        None. Defensive like the rest: a failure returns None."""
        try:
            from fighthealthinsurance.medical_code_extractor import (
                collect_denial_text,
                extract_procedure_codes,
            )
            from fighthealthinsurance.regulatory_citations import (
                get_surprise_billing_citation_context,
            )

            text = collect_denial_text(denial, "denial_text", "procedure", "diagnosis")
            return get_surprise_billing_citation_context(
                denial_text=getattr(denial, "denial_text", None),
                procedure=getattr(denial, "procedure", None),
                diagnosis=getattr(denial, "diagnosis", None),
                # The extractor's HCPCS pattern is uppercase only, so a code
                # typed as "a0431" would be missed without this.
                codes=extract_procedure_codes(text.upper()),
                programs=programs,
            )
        except Exception as e:
            logger.opt(exception=True).debug(
                f"_collect_surprise_billing_context failed: {e}"
            )
            return None

    @staticmethod
    def _collect_service_coverage_context(denial, programs) -> Optional[str]:
        """The coverage rules for the kind of care denied, for the patient's
        own coverage, or None. Defensive like the rest: a failure returns
        None."""
        try:
            from fighthealthinsurance.service_coverage import (
                get_service_coverage_context,
                service_cases_for,
            )

            return get_service_coverage_context(
                service_cases_for(denial),
                programs,
                # Medicaid is the state's own, so the service state will do
                # when the patient's home state was not given.
                state=getattr(denial, "your_state", None)
                or getattr(denial, "state", None),
            )
        except Exception as e:
            logger.opt(exception=True).debug(
                f"_collect_service_coverage_context failed: {e}"
            )
            return None

    @staticmethod
    def _plan_signals(denial) -> tuple[list[str], bool, Optional[str]]:
        """What intake and the denial say about the plan: the plan source
        names, the carrier's TPA flag, and the matched regulator's alt name.
        Every read is defensive; a relation that fails reads as unknown, so
        one bad lookup never costs the whole block."""
        names: list[str] = []
        try:
            manager = getattr(denial, "plan_source", None)
            if manager is not None and hasattr(manager, "all"):
                names = [getattr(s, "name", "") or "" for s in manager.all()]
        except Exception as e:
            logger.opt(exception=True).debug(f"plan_source unavailable: {e}")
            names = []
        is_tpa = False
        try:
            ico = getattr(denial, "insurance_company_obj", None)
            is_tpa = bool(ico is not None and getattr(ico, "is_tpa", False))
        except Exception:
            is_tpa = False
        alt_name: Optional[str] = None
        try:
            regulator = getattr(denial, "regulator", None)
            # ERISA_LETTER means the letter named ERISA, so a regulator the
            # model only inferred does not count.
            if regulator is not None and letter_names_regulator(denial):
                alt_name = getattr(regulator, "alt_name", None)
        except Exception:
            alt_name = None
        return names, is_tpa, alt_name

    @staticmethod
    def _collect_plan_law_context(denial) -> Optional[str]:
        """Which appeal law governs this plan, for the prompt: ERISA for
        private employer and union plans, the ACA appeal rules for
        marketplace plans, the Medicare and Medicaid processes, and so on,
        from what intake collected (plan sources, the carrier's TPA flag,
        the ERISA regulator match).

        Always returns a block when it can (an unknown plan gets hedged
        guidance, and so does a plan whose lookup failed); None only when the
        block itself cannot be built, so generation never depends on it. Runs
        where make_appeals runs, in a sync context, like the sibling
        collectors.
        """
        try:
            from fighthealthinsurance.regulatory_citations import (
                get_plan_law_context,
            )
        except Exception as e:
            logger.opt(exception=True).debug(f"regulatory_citations unavailable: {e}")
            return None

        try:
            names, is_tpa, alt_name = AppealGenerator._plan_signals(denial)
            return get_plan_law_context(
                names, is_tpa=is_tpa, regulator_alt_name=alt_name
            )
        except Exception as e:
            logger.opt(exception=True).debug(f"_collect_plan_law_context failed: {e}")
            return None

    @staticmethod
    def _collect_medication_context(denial, may_use_history: bool) -> Optional[str]:
        """Find curated MedicationContext entries that match the denial's
        text/diagnosis/procedure and return a single rendered block to inject
        into the appeal prompt. Returns None if no matches.

        Designed to be defensive: any DB / import failure returns None so the
        appeal pipeline keeps working even if the table is empty or absent
        (e.g. during a partially-applied migration).

        Query strategy: skips inactive rows and rows with an empty ``regex``
        at the database level so Python only iterates patterns that could
        actually match. Each invocation emits ``logger.debug`` with the
        scanned-count and elapsed time so we can monitor how the per-denial
        cost grows as new drug classes are seeded.
        """
        try:
            from fighthealthinsurance.models import MedicationContext
            from fighthealthinsurance.medical_code_extractor import (
                collect_denial_text,
            )
        except Exception as e:
            logger.opt(exception=True).debug(f"MedicationContext unavailable: {e}")
            return None

        # Same answer governs this scan. The patient's words never leave, but
        # the guidance a match adds to the letter was chosen because of them,
        # so a history they asked us not to use must not steer it either.
        scanned_fields = ["denial_text", "diagnosis", "procedure", "qa_context"]
        if may_use_history:
            scanned_fields.insert(3, "health_history")
        haystack = collect_denial_text(denial, *scanned_fields)
        if not haystack.strip():
            return None

        matches: list[MedicationContext] = []
        start = time.perf_counter()
        scanned = 0
        try:
            candidates = MedicationContext.objects.filter(active=True).exclude(regex="")
            for ctx in candidates:
                scanned += 1
                if ctx.matches(haystack):
                    matches.append(ctx)
        except Exception as e:
            logger.opt(exception=True).debug(f"MedicationContext lookup failed: {e}")
            return None

        # ``logger.opt(lazy=True)`` avoids paying the perf_counter diff +
        # format-string cost on every appeal generation when the DEBUG
        # sink is filtered out in production.
        logger.opt(lazy=True).debug(
            "_collect_medication_context: {} match(es) of {} candidate(s) "
            "in {:.1f} ms",
            lambda: len(matches),
            lambda n=scanned: n,
            lambda s=start: (time.perf_counter() - s) * 1000,
        )

        if not matches:
            return None

        rendered: list[str] = []
        for ctx in matches:
            block = [f"--- {ctx.drug_class} ---", ctx.appeal_context.strip()]
            if ctx.fda_indications:
                block.append(f"FDA-approved indications: {ctx.fda_indications.strip()}")
            if ctx.common_denial_reasons:
                block.append(
                    f"Common denial reasons to rebut: {ctx.common_denial_reasons.strip()}"
                )
            rendered.append("\n".join(block))
        return "\n\n".join(rendered)

    def make_appeals(
        self,
        denial,
        template_generator,
        medical_reasons=None,
        non_ai_appeals=None,
        pubmed_context=None,
        ml_citations_context=None,
        plan_context=None,
        rag_context=None,
        nice_context=None,
        payer_policy_context=None,
        plan_document_context: Optional[str] = None,
        specialized_templates: Optional[List[type[SpecializedDenialTemplate]]] = None,
        pa_context=None,
        uspstf_context=None,
        clinical_trials_context=None,
        generation_id: Optional[str] = None,
        diagnostics_sink: Optional[dict] = None,
        denial_text_override: Optional[str] = None,
        run_kind: str = "live",
        deadline: Optional[float] = None,
        prompt_mode: Optional[str] = None,
    ) -> Iterator[GeneratedAppeal]:
        """
        Generates an iterator of appeal texts for a given insurance denial using templates, non-AI sources, and AI models.

        Combines static template-based appeals, user-provided appeals, and dynamically generated appeals from multiple machine learning models. Incorporates contextual information such as patient details, professional information, QA context, plan ID, and claim ID to enrich the generated appeals. If AI-generated results are unavailable, falls back to backup model calls. Appeals are yielded as they become available, with randomized delays for initial static appeals to ensure varied ordering.

        Args:
            denial: The denial object containing all relevant information for appeal generation.
            template_generator: An instance used to generate appeal text templates.
            medical_reasons: Optional list of medical reasons to fill into templates.
            non_ai_appeals: Optional list of pre-written appeals to include.
            pubmed_context: Optional PubMed context to provide to AI models.
            ml_citations_context: Optional list of citation contexts for AI models.
            plan_context: Optional plan context to provide to AI models
            plan_document_context: The public plan documents matched to the
                denial, as plan_document_matcher renders them. None (the
                default) reads the denial's stored match rows, so the chat
                and speculative paths get them too; "" sends none.
            specialized_templates: Optional list of specialized denial-type
                templates whose citation hints should be passed to the
                highest-quality internal model only (one extra call).
            run_kind: "live" for a user-facing generation, "speculative" for
                the background precompute. Recorded on the persisted
                ModelCallAttempt rows so the two runs against the same denial
                can be told apart when debugging. Speculative runs also submit
                to the background executor pool so precompute can never queue
                ahead of a waiting user.
            deadline: Optional time.monotonic()-based cutoff after which the
                submitted model calls exit cooperatively (threads cannot be
                cancelled) instead of continuing work nobody will read.
            prompt_mode: Which appeal prompt versions the full-letter calls
                use (ml/appeal_prompt_versions MODE_*). None reads the staff
                setting. Each full-letter call draws its version once, and
                every draft it yields records it.

        Returns:
            An iterator of ``GeneratedAppeal`` items (each carries the
            appeal text plus the originating model_name, or ``None`` for
            template-based / non-AI appeals).
        """
        logger.debug("Starting to make appeals...")
        if prompt_mode is None:
            prompt_mode = current_letter_prompt_mode()
        # Background/speculative work uses its own pool so it can't starve
        # interactive generations that a user is actively waiting on.
        submit_pool = background_executor if run_kind == "speculative" else executor
        if medical_reasons is None:
            medical_reasons = []
        if non_ai_appeals is None:
            non_ai_appeals = []

        # Prefer structured insurance company name if available, but keep text as fallback
        insurance_company_name = denial.insurance_company
        is_tpa = False
        if denial.insurance_company_obj is not None:
            insurance_company_name = denial.insurance_company_obj.name
            is_tpa = denial.insurance_company_obj.is_tpa

        ucr_narrative = None
        ucr_ctx = getattr(denial, "ucr_context", None)
        if isinstance(ucr_ctx, dict):
            ucr_narrative = ucr_ctx.get("narrative") or None

        # Auto-build payer-policy context from the denial when the caller
        # didn't supply one. Back-fills the structured InsuranceCompany from
        # the legacy text field so the denying payer is excluded from the
        # comparative section even on older denials that never linked to a
        # company row. Payer-policy context is supplementary evidence -- a
        # transient DB error here must NOT abort appeal generation.
        if not payer_policy_context:
            try:
                resolved_company = denial.insurance_company_obj
                if resolved_company is None:
                    resolved_company = resolve_company_from_text(
                        denial.insurance_company
                    )
                payer_policy_context = get_combined_payer_policy_context(
                    company=resolved_company,
                    procedure=denial.procedure,
                    diagnosis=denial.diagnosis,
                )
            except Exception:
                logger.opt(exception=True).warning(
                    "Failed to build payer-policy context; "
                    "proceeding with appeal generation without it"
                )
                payer_policy_context = ""

        # The public plan documents matched to this denial, from the rows the
        # extraction step or the appeal-time refresh stored. Read here, off
        # the denial, so every caller of make_appeals gets them; a DB error
        # costs the section, never the appeal.
        if plan_document_context is None:
            try:
                from fighthealthinsurance import plan_document_matcher

                plan_document_context = (
                    plan_document_matcher.get_plan_document_context_for_denial(denial)
                    if plan_document_matcher.enabled()
                    else ""
                )
            except Exception:
                logger.opt(exception=True).warning(
                    "Failed to build plan-document context; "
                    "proceeding with appeal generation without it"
                )
                plan_document_context = ""

        # One decision for everything the history touches, read once here.
        # Reading it separately for each use let consent change in between,
        # so the raw history came out of the prompt while the guidance that
        # was chosen because of it stayed in.
        may_use_history = history_may_be_used_now(denial)
        medication_context = self._collect_medication_context(denial, may_use_history)
        regulatory_citation_context = self._collect_regulatory_context(denial)
        plan_law_context = self._collect_plan_law_context(denial)

        # Captured as a dict so the tier-shed retry path can re-render the
        # prompt with enrichment kwargs nulled or truncated — otherwise the
        # prompt-baked copies of pubmed/citations/rag/etc. would still pin
        # the token count even after the call-dict copies are dropped.
        open_prompt_kwargs = dict(
            # denial_text_override is a summary substituted only when the raw
            # denial text is very large (see maybe_summarize_denial_text);
            # None for normal denials, so full context is preferred.
            denial_text=denial_text_override or denial.denial_text,
            procedure=denial.procedure,
            diagnosis=denial.diagnosis,
            patient=denial.patient_user,
            professional=denial.primary_professional,
            qa_context=denial.qa_context,
            professional_to_finish=denial.professional_to_finish,
            plan_id=denial.plan_id,
            claim_id=denial.claim_id,
            insurance_company=insurance_company_name,
            is_tpa=is_tpa,
            ml_context=(
                "\n".join(str(c) for c in ml_citations_context if c)
                if isinstance(ml_citations_context, list)
                else ml_citations_context
            ),
            pubmed_context=pubmed_context,
            plan_context=plan_context,
            rag_context=rag_context,
            nice_context=nice_context,
            ucr_context=ucr_narrative,
            payer_policy_context=payer_policy_context,
            pa_context=pa_context,
            uspstf_context=uspstf_context,
            clinical_trials_context=clinical_trials_context,
            medication_context=medication_context,
            regulatory_citation_context=regulatory_citation_context,
            plan_law_context=plan_law_context,
            plan_document_context=plan_document_context,
        )
        open_prompt = self.make_open_prompt(**open_prompt_kwargs)
        open_medically_necessary_prompt = self.make_open_med_prompt(
            procedure=denial.procedure,
            diagnosis=denial.diagnosis,
        )

        # TODO: use the streaming and cancellable APIs (maybe some fancy JS on the client side?)

        # Per-model attempt records, for the "which models did we try and why
        # did each fail" diagnostic AND for persistence against the denial (see
        # ModelCallAttempt / model_attempt_log). Appended by the nested
        # get_model_result (synchronous reasons) and generated_to_appeals_text
        # (ok/runt_only/error/no_output). Folded into
        # diagnostics_sink["models_tried"] and flushed to the DB at the end.
        recorder = ModelAttemptRecorder(
            denial_id=denial.denial_id,
            generation_id=generation_id,
            run_kind=run_kind,
        )

        # For any model that we have a prompt for, try to call it and return
        # its futures plus the label of the backend instance that accepted
        # the call (backend_label), so the attempt rows for those futures
        # name the endpoint rather than just the registry name. Returned per
        # call rather than kept in a map keyed by model name: several calls
        # share a name (full + medically_necessary, the specialized-hint
        # call), and a shared map could hand one call another's backend.
        def get_model_result(
            model_name: str,
            prompt: str,
            patient_context: Optional[str],
            plan_context: Optional[str],
            infer_type: str,
            pubmed_context: Optional[str] = None,
            ml_citations_context: Optional[List[str]] = None,
            prof_pov: bool = False,
            stage: str = "",
            context_level: Optional[str] = None,
            prompt_version: Optional[str] = None,
        ) -> Tuple[List[Future[Tuple[str, Optional[str]]]], str]:
            if model_name not in ml_router.models_by_name:
                sample = list(itertools.islice(ml_router.models_by_name.keys(), 10))
                logger.warning(
                    f"get_model_result: requested model {model_name!r} "
                    f"not in ml_router.models_by_name "
                    f"(available sample: {sample})"
                )
                recorder.record(
                    ModelAttemptRecord(
                        model_name=model_name,
                        outcome="not_registered",
                        stage=stage,
                        context_level=context_level,
                        infer_type=infer_type,
                        error_detail=(
                            f"not in ml_router.models_by_name "
                            f"(available sample: {sample})"
                        ),
                    )
                )
                return [], ""
            model_backends = ml_router.healthy_first(
                ml_router.models_by_name[model_name]
            )
            if prompt is None:
                logger.debug(f"get_model_result: no prompt for {model_name}, skipping")
                recorder.record(
                    ModelAttemptRecord(
                        model_name=model_name,
                        outcome="no_prompt",
                        stage=stage,
                        context_level=context_level,
                        infer_type=infer_type,
                    )
                )
                return [], ""
            # Per-backend failures on the way to a working one. Kept so the
            # all_backends_failed row says which endpoints failed and how,
            # rather than just "all of them".
            backend_errors: List[str] = []
            for model in model_backends:
                try:
                    result = _get_model_result(
                        model=model,
                        prompt=prompt,
                        patient_context=patient_context,
                        plan_context=plan_context,
                        infer_type=infer_type,
                        pubmed_context=pubmed_context,
                        ml_citations_context=ml_citations_context,
                        prof_pov=prof_pov,
                        prompt_version=prompt_version,
                    )

                    # Truthiness matters: an empty futures list is a FAILED
                    # backend, not a success -- returning [] here used to end
                    # the whole model_name's attempt with zero futures and no
                    # attempt row, one of the silent zero-appeal causes.
                    if result:
                        return result, backend_label(model)
                    backend_errors.append(
                        f"{backend_label(model)}: returned no futures"
                    )
                except Exception as e:
                    backend_errors.append(
                        f"{backend_label(model)}: {describe_model_error(e)}"
                    )
                    logger.opt(exception=True).warning(
                        f"get_model_result: backend {model} "
                        f"(for model_name={model_name}) failed: {error_kind_for_log(e)}"
                    )
            logger.warning(
                f"get_model_result: all {len(model_backends)} backend(s) "
                f"for model_name={model_name} failed"
            )
            recorder.record(
                ModelAttemptRecord(
                    model_name=model_name,
                    outcome="all_backends_failed",
                    stage=stage,
                    context_level=context_level,
                    infer_type=infer_type,
                    error_detail="; ".join(backend_errors),
                )
            )
            return [], ""

        def _get_model_result(
            model: RemoteModelLike,
            prompt: str,
            patient_context: Optional[str],
            plan_context: Optional[str],
            infer_type: str,
            pubmed_context: Optional[str],
            ml_citations_context: Optional[List[str]],
            prof_pov: bool = False,
            prompt_version: Optional[str] = None,
        ) -> List[Future[Tuple[str, Optional[str]]]]:
            # If the model has parallelism use it.
            if isinstance(model, RemoteFullOpenLike):
                logger.debug(f"Using {model}'s parallel inference")
                return model.parallel_infer(
                    prompt=prompt,
                    infer_type=infer_type,
                    patient_context=patient_context,
                    plan_context=plan_context,
                    pubmed_context=pubmed_context,
                    ml_citations_context=ml_citations_context,
                    prof_pov=prof_pov,
                    submit_executor=submit_pool,
                    deadline=deadline,
                    # v4 changes the system prompt, so the version reaches
                    # the backend as well as the draft's provenance.
                    prompt_version=prompt_version,
                )
            # Otherwise submit the backend's own sync ``infer`` -- but ONLY a
            # real override (this is also the seam tests use to inject fake
            # backends). The BASE-CLASS ``infer`` is a stub that always
            # returns None, and submitting it used to burn executor threads
            # producing guaranteed-empty futures that looked like working
            # submissions; a backend that never overrode it is an explicit
            # failure, and a submission error propagates to the caller's
            # per-backend handler where it lands in the attempt row.
            infer_impl = getattr(model, "infer", None)
            if infer_impl is not None and (
                getattr(infer_impl, "__func__", None) is not RemoteModelLike.infer
            ):
                logger.debug(f"Using system level parallel inference for {model}")
                return [
                    submit_pool.submit(
                        model.infer,
                        prompt=prompt,
                        patient_context=patient_context,
                        plan_context=plan_context,
                        infer_type=infer_type,
                        pubmed_context=pubmed_context,
                        ml_citations_context=ml_citations_context,
                        prof_pov=prof_pov,
                    )
                ]
            logger.error(
                f"Model {model} has no working inference implementation "
                f"(base-class stub); skipping this backend"
            )
            return []

        medical_context = ""
        if denial.qa_context is not None:
            try:
                qa_context = json.loads(denial.qa_context)
                formatted = "\n".join(f"{k}:{v}" for k, v in qa_context.items())
                medical_context += formatted
            except (json.JSONDecodeError, TypeError) as e:
                # Fall back to original string if JSON parsing fails
                medical_context += denial.qa_context
        if denial.health_history is not None and may_use_history:
            medical_context += denial.health_history
        prof_pov = denial.professional_to_finish
        # Combine plan_context (from forms like WPATH detection) with plan_documents_summary
        plan_context_parts = []
        if denial.plan_context:
            plan_context_parts.append(denial.plan_context)
        if denial.plan_documents_summary:
            plan_context_parts.append(
                f"Summary of relevant plan document sections:\n{denial.plan_documents_summary}"
            )
        plan_context = "\n\n".join(plan_context_parts) if plan_context_parts else None
        # Primary is internal-only (fast, local); backup picks up external
        # models only if the user opted in. The privacy boundary lives here:
        # use_external=False means no external model name ever reaches a call.
        use_ext = bool(denial.use_external)
        # Opted in, with a hosted model to fall back on, the first pass lists
        # only our models that are up, possibly none (see appeal_pass_names).
        model_names, backup_model_names, hosted_backup = appeal_pass_names(
            ml_router, use_ext
        )
        # Side by side, the outside model writes beside ours only while
        # today's budget allows (spend.side_by_side_budget_left); past it the
        # letter is written as before, the outside models as the backup.
        if SIDE_BY_SIDE_OUTSIDE in model_names and not spend.side_by_side_budget_left():
            logger.info(
                f"make_appeals: side-by-side budget spent or unread for "
                f"denial {denial.denial_id}; writing as before"
            )
            model_names, backup_model_names, hosted_backup = appeal_pass_names(
                ml_router, use_ext, side_by_side=False
            )
        # Side by side, only the full letter goes to the outside model
        # writing beside ours: the helper calls (the one-line
        # medical-necessity answers) and the context-shed retries stay with
        # our models. Otherwise the lists are as they always were.
        side_by_side_outside = (
            SIDE_BY_SIDE_OUTSIDE if SIDE_BY_SIDE_OUTSIDE in model_names else None
        )
        helper_model_names = [
            name for name in model_names if name != side_by_side_outside
        ]
        if side_by_side_outside is not None and not helper_model_names:
            # Nemotron writes alone (our alpha model is down): the helper
            # calls go to the first internal model in the backup that can be
            # asked, as they would have before, and to none only when none is.
            helper_model_names = [
                name
                for name in backup_model_names
                if not is_external_name(ml_router, name) and _model_can_be_asked(name)
            ][:1]
        if not model_names and hosted_backup:
            logger.info(
                f"make_appeals: no internal model is up for denial "
                f"{denial.denial_id}; the hosted backup answers"
            )
        elif not model_names:
            logger.error(
                f"make_appeals: zero internal model names available for "
                f"denial {denial.denial_id}"
            )

        # Each full-letter call is written with one appeal prompt version,
        # drawn before its prompt is built: the staff setting picks one
        # version for every letter or a random draw per call
        # (ml/appeal_prompt_versions). v1 and v2 are built from open_prompt;
        # v3 is a different build of the same inputs (labelled sections),
        # made once, by the first call that draws it. The contract goes on
        # last, after any specialized hint block, and the call keeps its
        # version through context shedding (which copies the call and keeps
        # what follows the prompt's start). The medically-necessary calls ask
        # a one-line question whose answer goes into a template, so no letter
        # prompt is involved and they carry no version.
        sectioned_open_prompt: Optional[str] = None
        # v6 (the shared appeal context): built once, like v3. Its calls
        # send the health history alone as their patient context -- the
        # intake answers have their own section -- so every v6 call, and
        # the shared-context medical-necessity calls, send one identical
        # prefix through the evidence (ml/appeal_context, boundary B).
        shared_open_prompt: Optional[AppealPrompt] = None
        shared_patient_context = (
            denial.health_history
            if denial.health_history is not None and may_use_history
            else None
        )

        def open_prompt_for(version: str) -> Optional[str]:
            nonlocal sectioned_open_prompt, shared_open_prompt
            if uses_shared_context_prompt(version):
                if shared_open_prompt is None:
                    shared_open_prompt = self.make_shared_context_prompt(
                        **open_prompt_kwargs
                    )
                return shared_open_prompt
            if not uses_sectioned_prompt(version):
                return open_prompt
            if sectioned_open_prompt is None:
                sectioned_open_prompt = self.make_sectioned_open_prompt(
                    **open_prompt_kwargs
                )
            return sectioned_open_prompt

        def full_letter_call(model_name: str, hint_block: str = "") -> dict:
            version = choose_prompt_version(prompt_mode)
            prompt = open_prompt_for(version)
            if prompt is not None:
                if hint_block and isinstance(prompt, AppealPrompt):
                    # At the end of the task: after the shared prefix.
                    prompt = prompt.with_task_suffix(
                        f"--- Denial-type guidance ---\n{hint_block}"
                    )
                elif hint_block:
                    prompt = f"{prompt}\n\n--- Denial-type guidance ---\n{hint_block}"
                prompt = apply_prompt_version(prompt, version)
            return {
                "model_name": model_name,
                "prompt": prompt,
                "patient_context": (
                    shared_patient_context
                    if uses_shared_context_prompt(version)
                    else medical_context
                ),
                "plan_context": plan_context,
                "infer_type": "full",
                "pubmed_context": pubmed_context,
                "ml_citations_context": ml_citations_context,
                "prof_pov": prof_pov,
                # No prompt (no denial text) writes no letter, so no version.
                "prompt_version": version if prompt is not None else None,
            }

        calls = [full_letter_call(model_name) for model_name in model_names]

        # Backup: only backends the primary did not already run. For an
        # opt-out denial that is nothing (the internal names ARE the primary
        # list) and the stage is skipped, so the shed ladder no longer waits
        # for a round of the same calls to fail the same way; for an opt-in
        # denial it is the external backends. The privacy boundary is
        # unchanged: use_external=False never yields an external name here.
        backup_calls = [
            full_letter_call(model_name) for model_name in backup_model_names
        ]

        # Specialized: when one or more specialized denial-type templates
        # match, append a single extra call to the highest-quality internal
        # model with the specialized citation hints embedded in the prompt.
        # Hints are NOT broadcast to every model — only the best internal
        # one — to keep cost down and let the strongest model use the
        # additional structure. Not when the first pass was left empty for
        # the hosted backup: no internal model is up then, and the router's
        # last-resort pick would hold the first pass open for its whole
        # timeout before the backup could start.
        if (
            specialized_templates
            and open_prompt is not None
            and (model_names or not hosted_backup)
        ):
            best_model_name = self._best_internal_model_name()
            if best_model_name is not None:
                hint_block = self._build_specialized_hint_block(specialized_templates)
                if hint_block:
                    calls.append(full_letter_call(best_model_name, hint_block))

        # If we need to know the medical reason ask our friendly LLMs
        static_appeal = template_generator.generate_static()
        initial_appeals = non_ai_appeals
        if static_appeal is None:
            # Under the shared appeal context the one-line medical-necessity
            # question is asked in the same layout as the letters, after the
            # same denial, history and evidence, so it reuses their cached
            # prefix (each backend folds its own medically_necessary
            # instructions into the task; see RemoteOpenLike.parallel_infer).
            med_prompt: Optional[str] = open_medically_necessary_prompt
            med_patient_context: Optional[str] = medical_context
            if open_medically_necessary_prompt is not None and shared_context_stages(
                prompt_mode
            ):
                shared_letter = open_prompt_for(PROMPT_V6)
                if isinstance(shared_letter, AppealPrompt):
                    med_prompt = AppealPrompt(
                        shared_letter.context_sections,
                        open_medically_necessary_prompt,
                    )
                    med_patient_context = shared_patient_context
            # Add medically_necessary calls for all selected model names
            calls.extend(
                [
                    {
                        "model_name": model_name,
                        "prompt": med_prompt,
                        "patient_context": med_patient_context,
                        "infer_type": "medically_necessary",
                        "plan_context": plan_context,
                        "pubmed_context": pubmed_context,
                        "ml_citations_context": ml_citations_context,
                        "prof_pov": prof_pov,
                    }
                    for model_name in helper_model_names
                ]
            )
            logger.debug(f"Processing {len(medical_reasons)} medical necessity reasons")
            for reason in medical_reasons:
                appeal = template_generator.generate(reason)
                initial_appeals.append(appeal)
        else:
            # Otherwise just put in as is.
            initial_appeals.append(static_appeal)

        logger.debug(f"Initial appeals: {len(initial_appeals)}")
        # Executor map wants a list for each parameter.

        # Context shedding re-renders the sectioned prompt too when any call
        # was written with it.
        other_open_prompts: list = (
            [(sectioned_open_prompt, self.make_sectioned_open_prompt)]
            if sectioned_open_prompt is not None
            else []
        )
        if shared_open_prompt is not None:
            other_open_prompts.append(
                (shared_open_prompt, self.make_shared_context_prompt)
            )

        # Every model call built above uses full context; stamp the level so
        # each produced appeal records it. The proactive shed variants (added by
        # _add_proactive_shed_variants) and the reactive tier-shed ladder get
        # their level from _shed_context instead.
        for _c in calls:
            _c["context_level"] = CONTEXT_LEVEL_FULL
        for _c in backup_calls:
            _c["context_level"] = CONTEXT_LEVEL_FULL

        def make_async_model_calls(
            calls,
            stage: str = "",
        ) -> Iterator[GeneratedAppeal]:
            logger.debug(f"Calling models: {[c.get('model_name') for c in calls]}")
            # Bind model_name AND context_level to each future so we can recover
            # them after the per-call iterator collapses results to (kind, text)
            # pairs. The submit timestamps and prompt size ride along so the
            # persisted attempt row can report how long the call took and how
            # big its prompt was -- the two numbers a context-overflow or
            # slow-backend diagnosis needs.
            model_futures: List[Tuple[dict, Future]] = []
            for call in calls:
                # context_level and prompt_version are provenance metadata,
                # stripped before spreading the call into get_model_result and
                # passed to it by name (v4 and v5 also pick the system
                # prompt).
                context_level = call.get("context_level")
                call_kwargs = {
                    k: v
                    for k, v in call.items()
                    if k not in ("context_level", "prompt_version")
                }
                prompt = call.get("prompt")
                # Everything that doesn't depend on the future is computed once
                # per call, not once per future: this loop is what gets the
                # inference requests onto the wire, so nothing avoidable belongs
                # between one call's submission and the next's.
                prompt_tokens_est = estimate_tokens(prompt) if prompt else None
                submitted_at = time.monotonic()
                submitted_wall = timezone.now()
                futures, backend = get_model_result(
                    **call_kwargs,
                    stage=stage,
                    context_level=context_level,
                    prompt_version=call.get("prompt_version"),
                )
                for fut in futures:
                    model_futures.append(
                        (
                            {
                                "model_name": call.get("model_name"),
                                "context_level": context_level,
                                "prompt_version": call.get("prompt_version"),
                                "stage": stage,
                                "infer_type": call.get("infer_type") or "",
                                "backend": backend,
                                "prompt_tokens_est": prompt_tokens_est,
                                "submitted_at": submitted_at,
                                "submitted_wall": submitted_wall,
                            },
                            fut,
                        )
                    )

            # Thread the call metadata and the shared attempt recorder into
            # the module-level mapper so each emitted appeal carries its shed
            # level and each model's outcome (plus its response text and
            # timing) is recorded. The mappers are constructed lazily (a
            # generator function call runs no body code) and paired with their
            # REAL model future so the fan-in can stream whichever model
            # answers first -- see _appeals_as_futures_complete for why they
            # must not be pool-submitted.
            # Full-letter calls drain (completion-ordered) BEFORE templated
            # medically_necessary ones: the peek takes the first real appeal,
            # and a fast one-liner-into-template must not beat a complete
            # letter purely by racing. Within each group it's still whichever
            # model answers first; the med-necessary group remains as
            # fallback if every full call comes back empty/unusable.
            full_pairs: List[Tuple[Future, Iterator[GeneratedAppeal]]] = []
            other_pairs: List[Tuple[Future, Iterator[GeneratedAppeal]]] = []
            for meta, f in model_futures:
                mapper = _generated_to_appeals_text(
                    meta["model_name"],
                    f,
                    template_generator,
                    meta["context_level"],
                    recorder,
                    meta["stage"],
                    meta["infer_type"],
                    meta["backend"],
                    meta["prompt_tokens_est"],
                    meta["submitted_at"],
                    meta["submitted_wall"],
                    deadline,
                    prompt_version=meta["prompt_version"],
                )
                if meta["infer_type"] == "full":
                    full_pairs.append((f, mapper))
                else:
                    other_pairs.append((f, mapper))
            if full_pairs and other_pairs:
                return itertools.chain(
                    _appeals_as_futures_complete(full_pairs, deadline),
                    _appeals_as_futures_complete(other_pairs, deadline),
                )
            return _appeals_as_futures_complete(full_pairs or other_pairs, deadline)

        # Proactive dual-call: when a call is estimated to exceed its model's
        # (fuzzy) context window, fan out a tier-1 context-shed variant
        # alongside the full call on the FIRST iteration instead of waiting
        # for the primary+backup cycle to fail before shedding. max_len is
        # approximate, so we keep BOTH: the full call may still fit (and tends
        # to be higher quality), while the shed call is insurance against an
        # overflow. Whichever returns a real appeal first wins via the
        # completion-ordered fan-in. ``calls`` is left untouched so the
        # reactive ladder below still escalates to tier 2 if every call comes
        # back empty.
        first_iteration_calls = _add_proactive_shed_variants(
            calls,
            open_prompt_kwargs=open_prompt_kwargs,
            rebuild_prompt=self.make_open_prompt,
            original_open_prompt=open_prompt,
            other_open_prompts=other_open_prompts,
            denial_id=denial.denial_id,
        )

        # Tiered fallback: primary -> backup -> retry primary with shed
        # context. The privacy invariant (external models only when
        # use_external=True) is enforced at call-list construction; the
        # retry path reuses `calls` (internal-only), so it's opt-out-safe.
        denial_id = denial.denial_id
        # Correlation prefix so this ML cascade lines up with the generating
        # phase trace (init/done frames + ReportClientError) sharing this id.
        gen_prefix = f"[gen_id={generation_id}] " if generation_id else ""
        appeals = make_async_model_calls(first_iteration_calls, stage="primary")
        first, appeals = _peek_real_or_none(appeals, denial_id, "primary", recorder)
        # Which stage produced the first deliverable appeal, surfaced via
        # diagnostics_sink so the generating-phase logging/done-frame can
        # report whether the primary won or a shed-tier retry rescued it.
        winning_stage: Optional[str] = "primary" if first is not None else None
        shed_tier_used: Optional[int] = None
        if first is not None and first.context_level == CONTEXT_LEVEL_TIER1_SHED:
            # A proactive shed sibling, submitted under the primary stage,
            # won: that is a context-overflow rescue, and the diagnostic that
            # counts rescues used to miss exactly this case.
            shed_tier_used = 1

        if first is None and backup_calls:
            logger.warning(
                f"{gen_prefix}Primary empty for denial {denial_id}; trying "
                f"backup_calls (n={len(backup_calls)}, use_external={use_ext}, "
                f"models={backup_model_names})"
            )
            appeals = make_async_model_calls(backup_calls, stage="backup")
            first, appeals = _peek_real_or_none(appeals, denial_id, "backup", recorder)
            if first is not None:
                winning_stage = "backup"

        if first is None:
            # Named from the list that actually ran, not from the consent
            # flag: with consent given but every external unconfigured or
            # marked down, the old note claimed an external fallback that
            # never happened.
            if not use_ext:
                ext_note = (
                    "use_external=False — NO EXTERNAL FALLBACK PERMITTED "
                    "(user opt-out respected)"
                )
            elif backup_model_names:
                ext_note = f"external backup tried: {backup_model_names}"
            else:
                ext_note = (
                    "use_external=True but no external backend was selectable "
                    "for the backup"
                )
            ladder_calls = [
                call
                for call in _calls_worth_shedding(calls)
                if side_by_side_outside is None
                or call.get("model_name") != side_by_side_outside
            ]
            if not ladder_calls:
                # No primary call, or no instance of any primary model can be
                # asked (parked, refused, cooling down, out of budget): one
                # line, and no sleep or retry rows per appeal while that
                # lasts.
                logger.error(
                    f"{gen_prefix}make_appeals: primary+backup both produced 0 "
                    f"for denial {denial_id} ({ext_note}); no primary model "
                    f"left that shedding context could help, so no shed retry"
                )
                winning_stage = "none"
                appeals = iter([])
            else:
                logger.error(
                    f"{gen_prefix}make_appeals: primary+backup both produced 0 "
                    f"for denial {denial_id} ({ext_note}); retrying primary "
                    f"internal-only"
                )
                time.sleep(1.0)
                for tier in (1, 2):
                    shed_calls, changed = _shed_context(
                        ladder_calls,
                        tier=tier,
                        open_prompt_kwargs=open_prompt_kwargs,
                        rebuild_prompt=self.make_open_prompt,
                        original_open_prompt=open_prompt,
                        other_open_prompts=other_open_prompts,
                    )
                    logger.warning(
                        f"{gen_prefix}make_appeals: retrying primary for denial "
                        f"{denial_id} with context shed (tier={tier}, "
                        f"changed={changed})"
                    )
                    appeals = make_async_model_calls(
                        shed_calls, stage=f"retry_tier_{tier}"
                    )
                    first, appeals = _peek_real_or_none(
                        appeals, denial_id, f"retry_tier_{tier}", recorder
                    )
                    if first is not None:
                        logger.warning(
                            f"{gen_prefix}make_appeals: tier {tier} retry "
                            f"succeeded for denial {denial_id}"
                        )
                        winning_stage = f"retry_tier_{tier}"
                        shed_tier_used = tier
                        break
                if first is None:
                    logger.error(
                        f"{gen_prefix}make_appeals: all context-shed retries "
                        f"(tiers 1-2) produced 0 for denial {denial_id}; giving "
                        f"up. ({ext_note})"
                    )
                    winning_stage = "none"
                    appeals = iter([])

        if diagnostics_sink is not None:
            diagnostics_sink["winning_stage"] = winning_stage
            diagnostics_sink["shed_tier"] = shed_tier_used
            # NOTE: this is a ZERO-APPEAL diagnostic, not a complete attempt
            # list. It's built here, right after the peek phase, while the
            # per-model generators are still lazily chained and mostly
            # unconsumed -- their outcomes are only recorded once exhausted. The
            # zero-appeal ladder does drain every stage, so the case this exists
            # for ("we produced nothing; which models did we try and why did
            # each fail") is complete. On a successful run it will under-report,
            # by design: the winning stage short-circuits the rest.
            diagnostics_sink["models_tried"] = recorder.models_tried_summary()
            # Hand the recorder to the caller so the streaming flow can flush
            # the late records (the generators still lazily chained above) once
            # drainage finishes. The sync flush below is the one that is
            # guaranteed to happen.
            diagnostics_sink["attempt_recorder"] = recorder
        # Persist what we know NOW, on this thread. This runs inside
        # database_sync_to_async, which cannot be cancelled -- so unlike the
        # async flush in the streaming flow it still happens when the client
        # hangs up mid-stream and the async generator above is closed. That is
        # exactly the case these rows exist for, so it must not depend on the
        # stream surviving. Anything recorded after this point is picked up by
        # the caller's aflush().
        recorder.flush()
        # Wrap template-based / non-AI appeals (plain strings) as
        # GeneratedAppeal so the downstream pipeline has a uniform type.
        # Template rows carry a reserved pseudo-model name, as synthesized
        # rows do: stored with model_name NULL they were dropped from the
        # dashboard's presented counts, a pick of one landed in
        # "(unattributed)" as if attribution had failed, and the NULL made
        # sole-draft inference give up for every denial that matched a
        # template.
        initial_appeals_wrapped: Iterator[GeneratedAppeal] = (
            GeneratedAppeal(
                text=t,
                model_name=TEMPLATE_MODEL_NAME,
                context_level=CONTEXT_LEVEL_TEMPLATE,
            )
            for t in initial_appeals
            if t is not None
        )
        appeals = itertools.chain(appeals, initial_appeals_wrapped)
        return appeals

    async def synthesize_appeals(
        self,
        appeal_texts: List[str],
        denial_text: Optional[str] = None,
        procedure: Optional[str] = None,
        diagnosis: Optional[str] = None,
        provenance: Optional[dict] = None,
        purpose: str = "appeal",
        use_external: bool = False,
        backends: Optional[List[RemoteModelLike]] = None,
    ) -> Optional[str]:
        """
        Synthesize multiple appeal drafts into one best appeal: every
        instruction-following internal model, and with ``use_external`` the
        best hosted models too (see ``MLRouter.synthesis_backends``), is
        asked in parallel and the best letter within the window wins. So a
        user who allowed hosted models gets the best merge any of them can
        write, and a deployment whose own models are down, not served or
        appeal-only still gets a merged letter instead of nothing.

        Args:
            appeal_texts: List of appeal letter texts to synthesize from.
            denial_text: Original denial letter text for context.
            procedure: The denied procedure, if known.
            diagnosis: The diagnosis, if known.
            provenance: Optional dict that receives ``{"model": <backend>}``
                for the backend whose synthesis won, so the caller can record
                which model actually wrote the letter. The stored row keeps
                the reserved ``synthesized`` name (the dashboard's bucket);
                without this the author's identity was simply dropped.
            use_external: The user's external-model consent. Without it no
                hosted model is asked.
            backends: Ask exactly these instead of the router's choice. The
                Appeal Arena passes the one combiner it drew, so the merge
                is that model's and no other's. The caller answers for
                consent: ``use_external`` does not filter this list.

        Returns:
            The synthesized appeal text, or None if synthesis fails.
        """
        if not appeal_texts:
            return None

        # Select the best drafts if we have too many to fit in the prompt
        if len(appeal_texts) > self.MAX_SYNTHESIS_DRAFTS:
            appeal_texts = sorted(
                appeal_texts,
                key=lambda t: self._score_appeal_text(t, diagnosis),
                reverse=True,
            )[: self.MAX_SYNTHESIS_DRAFTS]
            logger.info(
                f"Selected top {self.MAX_SYNTHESIS_DRAFTS} drafts for synthesis"
            )

        if backends is not None:
            hosted = [m for m in backends if getattr(m, "external", False)]
            ours = [m for m in backends if m not in hosted]
        else:
            ours, hosted = ml_router.synthesis_backends(use_external=use_external)
        if not ours and not hosted:
            logger.warning(
                "No model available for appeal synthesis: no instruction-"
                "following internal model"
                + (
                    " and no hosted model"
                    if use_external
                    else ", and hosted models are not allowed for this denial"
                )
            )
            return None

        # Build the user prompt with all drafts
        numbered_drafts = "\n\n".join(
            f"--- DRAFT {i + 1} ---\n{text}" for i, text in enumerate(appeal_texts)
        )
        context_parts = []
        if denial_text:
            # Truncate very long denial text to leave room for drafts;
            # prefer a paragraph/sentence boundary so the model gets a
            # coherent excerpt rather than a half-finished sentence.
            context_parts.append(
                f"ORIGINAL DENIAL LETTER:\n{truncate_at_boundary(denial_text, 3000)}"
            )
        if procedure:
            context_parts.append(f"PROCEDURE: {procedure}")
        if diagnosis:
            context_parts.append(f"DIAGNOSIS: {diagnosis}")
        context_section = "\n".join(context_parts)

        prompt = (
            f"{context_section}\n\n"
            f"Below are {len(appeal_texts)} draft appeal letters for this denial. "
            "Synthesize them into the single best appeal letter.\n\n"
            f"{numbered_drafts}"
        )

        async def try_model(
            model: RemoteModelLike,
        ) -> Optional[Tuple[str, RemoteModelLike]]:
            try:
                # The appeals page's synthesis pass is appeal generation and
                # belongs in the appeal series; the chooser refill reuses this
                # method for synthetic candidates and passes "other", so its
                # traffic stays out of the series real appeals are judged by.
                with ml_call_purpose(purpose), llm_usage.llm_task("synthesis"):
                    result = await model._infer_no_context(
                        system_prompts=[self.SYNTHESIS_SYSTEM_PROMPT],
                        prompt=prompt,
                        temperature=0.3,
                    )
                # The race includes chat-tuned hosted models, which open with
                # "Here is the synthesized letter:"; _infer_no_context skips
                # the draft path's strip, so it is done here (letter_openings).
                if result:
                    result = strip_letter_preamble(result)
                got = len(result.strip()) if result else 0
                if got >= self.MIN_SYNTHESIS_CHARS:
                    logger.debug(f"Synthesis candidate from {model}: {got} chars")
                    return str(result), model
                # Nothing, or not a letter: a backend that was skipped (not
                # served here, refused), one that answered with a stray
                # number, or one that gave up. Said here, so the race's "no
                # usable result" line has a cause beside it.
                logger.debug(
                    f"Synthesis via {model} returned nothing usable ({got} chars)"
                )
            except Exception as e:
                if isinstance(e, MODEL_TRANSPORT_ERRORS):
                    logger.debug(
                        f"Synthesis via {model} failed -- {describe_model_error(e)}"
                    )
                else:
                    # Unexpected exception = likely code bug; keep the
                    # traceback so it stays diagnosable.
                    logger.opt(exception=True).debug(
                        f"Synthesis via {model} failed: {error_kind_for_log(e)}"
                    )
            return None

        # Build tasks and map each coroutine to its model's quality score.
        # Ours first, so an exact score tie goes to our own model.
        task_quality: dict[int, float] = {}
        tasks: List[Coroutine[Any, Any, Optional[Tuple[str, RemoteModelLike]]]] = []
        for m in ours + hosted:
            coro = try_model(m)
            task_quality[id(coro)] = float(m.quality())
            tasks.append(coro)

        def score_fn(
            result: Optional[Tuple[str, RemoteModelLike]], awaitable: Any
        ) -> float:
            if result is None:
                return -1.0
            text_score = self._score_appeal_text(result[0], diagnosis)
            model_score = task_quality.get(id(awaitable), 100.0)
            return text_score + model_score * 0.3

        asked = f"{len(ours)} internal + {len(hosted)} hosted"
        synthesis_started = time.monotonic()
        try:
            best = await best_within_timelimit(
                tasks, score_fn=score_fn, timeout=self.SYNTHESIS_TIMEOUT_SECONDS
            )
            if best:
                text, winner = best
                if provenance is not None:
                    provenance["model"] = winner
                logger.info(
                    f"Synthesized {len(appeal_texts)} appeals into one "
                    f"({len(text)} chars) via {winner} "
                    f"({'hosted' if winner in hosted else 'internal'}); "
                    f"{asked} asked, in {time.monotonic() - synthesis_started:.0f}s"
                )
                return str(text)
            logger.warning(
                f"Appeal synthesis produced nothing from {asked} models in "
                f"{time.monotonic() - synthesis_started:.0f}s "
                f"(use_external={use_external}); the drafts stand as they are"
            )
        except Exception as e:
            logger.warning(f"All synthesis models failed within time limit: {e}")
        return None
