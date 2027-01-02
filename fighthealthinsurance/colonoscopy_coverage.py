"""What a letter about a denied colonoscopy can cite, by kind of coverage.

Three separate sets of rules, because the same colonoscopy is covered by
different law depending on who pays:

* private plans: the ACA preventive-services rule and the federal FAQs on what
  counts as part of a screening colonoscopy;
* Medicare: its own screening rule, with no age floor and its own intervals,
  plus what Medicare Advantage must add;
* Medicaid: the federal rules, which differ between the ACA expansion group
  and everyone else, then what the patient's own state publishes
  (``medicaid_colonoscopy``).

The appeal prompt carries only the sets that reach the patient's coverage
(``AppealGenerator._collect_regulatory_context``). Like the surprise-billing
rules, each has a ``summary`` a letter can use and a ``cite_when`` line for the
model alone. Every section was read in eCFR, the U.S. Code or the agencies' own
FAQ in January 2027; ``sources`` is for checking and is never rendered.
"""

import re
from dataclasses import dataclass
from typing import Any, Iterable, Optional

from fighthealthinsurance.cms_coverage_api import _STATE_BY_NAME as ABBR_BY_STATE_NAME
from fighthealthinsurance.cms_coverage_api import resolve_state
from fighthealthinsurance.medicaid_api import _EXPANSION_STATES, _TERRITORY_CODES
from fighthealthinsurance.medicaid_colonoscopy import (
    STATE_MEDICAID_COLONOSCOPY,
    StateMedicaidColonoscopy,
)
from fighthealthinsurance.medical_code_extractor import (
    COLONOSCOPY_RE,
    collect_denial_text,
)
from fighthealthinsurance.regulatory_citations import (
    FEHB,
    MEDICAID,
    MEDICARE,
    MEDICARE_ADVANTAGE,
    PRIVATE_COVERAGE,
    PUBLIC_PROGRAMS,
    _in_claim_context,
    _normalize,
)

COLONOSCOPY_HEADER = "COLONOSCOPY COVERAGE RULES"

# A CT colonography is a different test, with its own rules.
_VIRTUAL_RE = re.compile(r"\bvirtual\s+colonoscop\w*", re.IGNORECASE)


@dataclass(frozen=True)
class CoverageRule:
    name: str
    summary: str  # a letter can use this
    cite_when: str  # for the model only
    sources: tuple[str, ...]  # for checking; never rendered
    # The coverage the rule reaches, when narrower than its section's.
    programs: frozenset[str] = frozenset()


PRIVATE_RULES: tuple[CoverageRule, ...] = (
    CoverageRule(
        name=(
            "ACA preventive services rule (Public Health Service Act § 2713; "
            "45 C.F.R. § 147.130(a)(1)(i); for an employer plan also 29 C.F.R. "
            "§ 2590.715-2713)"
        ),
        summary=(
            "A plan must cover services the U.S. Preventive Services Task Force "
            "rates A or B with no copayment, coinsurance or deductible. The Task "
            "Force rates colorectal cancer screening A for ages 50 to 75 and B "
            "for ages 45 to 49 (May 18, 2021), and colonoscopy is one of its "
            "screening methods."
        ),
        cite_when=(
            "the colonoscopy was planned as a screening and the patient is 45 to "
            "75. It does not reach grandfathered plans, short-term plans or "
            "excepted benefits. A plan may charge for an out-of-network provider "
            "unless it has no in-network provider who can do the screening "
            "(147.130(a)(3)), and may use reasonable medical management on "
            "frequency where the recommendation is silent (147.130(a)(4)); the "
            "Task Force gives every 10 years for colonoscopy."
        ),
        sources=(
            "https://www.ecfr.gov/current/title-45/section-147.130",
            "https://www.ecfr.gov/current/title-29/section-2590.715-2713",
            "https://www.uspreventiveservicestaskforce.org/uspstf/recommendation/colorectal-cancer-screening",
        ),
    ),
    CoverageRule(
        name=(
            "Federal FAQs on what is part of a screening colonoscopy (FAQs About "
            "Affordable Care Act Implementation, Departments of Labor, HHS and "
            "the Treasury: Part XII Q5, Part XXVI Q7, Part XXIX Q7 and Q8, and "
            "Part 31 Q1)"
        ),
        summary=(
            "A plan may not charge cost sharing for the integral parts of a "
            "screening colonoscopy: removing a polyp (Part XII Q5), medically "
            "appropriate anesthesia (Part XXVI Q7), a required consultation "
            "beforehand (Part XXIX Q7), the pathology exam of a polyp (Part XXIX "
            "Q8), and prescribed bowel preparation (Part 31 Q1). Finding or "
            "removing a polyp does not turn a screening into something else."
        ),
        cite_when=(
            "the preventive services rule above applies and the plan charged for, "
            "or reclassified the visit because of, one of these. They do not "
            "cover later treatment of what the screening found."
        ),
        sources=(
            "https://www.cms.gov/cciio/resources/fact-sheets-and-faqs/aca_implementation_faqs12",
            "https://www.cms.gov/CCIIO/Resources/Fact-Sheets-and-FAQs/Downloads/aca_implementation_faqs26.pdf",
            "https://www.cms.gov/CCIIO/Resources/Fact-Sheets-and-FAQs/Downloads/FAQs-Part-XXIX.pdf",
            "https://www.cms.gov/cciio/resources/fact-sheets-and-faqs/downloads/faqs-31_final-4-20-16.pdf",
        ),
    ),
    CoverageRule(
        name=(
            "Federal FAQ on a colonoscopy after a positive screening test (FAQs "
            "About Affordable Care Act Implementation Part 51, January 10, 2022, "
            "Q7 and Q8)"
        ),
        summary=(
            "A colonoscopy done after a positive non-invasive stool-based "
            "screening test, or a positive sigmoidoscopy or CT colonography "
            "screening, is part of the preventive screening and must be covered "
            "without cost sharing, for plan years beginning on or after May 31, "
            "2022."
        ),
        cite_when=(
            "the record shows such a positive test came first and the patient is "
            "someone the Task Force recommends screening for. The FAQ does not "
            "mention blood tests."
        ),
        sources=(
            "https://www.cms.gov/cciio/resources/fact-sheets-and-faqs/downloads/faqs-part-51.pdf",
        ),
    ),
)

_PRIVATE_NOT_SCREENING = (
    "If the colonoscopy was for symptoms, or for surveillance after earlier polyps "
    "or cancer, the rules above do not settle it. Argue medical necessity from the "
    "patient's symptoms, history and prior findings and the plan's own criteria, "
    "and do not call it a screening."
)

MEDICARE_RULES: tuple[CoverageRule, ...] = (
    CoverageRule(
        name="Medicare screening colonoscopy rule (42 C.F.R. § 410.37(a)(3) and (g))",
        summary=(
            "Medicare Part B covers a screening colonoscopy once at least 23 "
            "months have passed after the month of the last one for someone at "
            "high risk, and otherwise once 119 months have passed (47 months "
            "after a screening flexible sigmoidoscopy). High risk means a parent, "
            "sibling or child with colorectal cancer or an adenomatous polyp; a "
            "family history of familial adenomatous polyposis or hereditary "
            "nonpolyposis colorectal cancer; a personal history of adenomatous "
            "polyps or colorectal cancer; or inflammatory bowel disease. The rule "
            "sets no minimum age for a screening colonoscopy."
        ),
        cite_when=(
            "the denial is about age, frequency or risk. Count the months from "
            "the record, and say the patient is at high risk only if the record "
            "shows one of the listed reasons."
        ),
        sources=("https://www.ecfr.gov/current/title-42/section-410.37",),
    ),
    CoverageRule(
        name=(
            "Medicare follow-on colonoscopy rule (42 C.F.R. § 410.37(k), from "
            "January 1, 2025)"
        ),
        summary=(
            "A colonoscopy after a positive Medicare-covered stool-based or "
            "blood-based colorectal cancer screening test is itself a screening "
            "test, and the frequency limits do not apply to it."
        ),
        cite_when="the record shows such a positive test came first.",
        sources=("https://www.ecfr.gov/current/title-42/section-410.37",),
    ),
    CoverageRule(
        name=(
            "Medicare cost sharing for a screening colonoscopy (42 U.S.C. "
            "§ 1395l(a), (b) and (dd); 42 C.F.R. §§ 410.37(j) and 410.152(l)(5))"
        ),
        summary=(
            "The Part B deductible does not apply to a screening colonoscopy, and "
            "Medicare pays in full when nothing is removed. When tissue is "
            "removed in the same visit it is still a screening test, whatever "
            "code is billed, and Medicare pays 85 percent for 2023 through 2026, "
            "90 percent for 2027 through 2029, and 100 percent from 2030."
        ),
        cite_when=(
            "the dispute is about the bill. Use the percentage for the year of "
            "the service, and do not claim the patient owes nothing when tissue "
            "was removed before 2030. The full payment assumes the provider "
            "accepts Medicare assignment."
        ),
        sources=(
            "https://www.law.cornell.edu/uscode/text/42/1395l",
            "https://www.ecfr.gov/current/title-42/section-410.152",
        ),
    ),
    CoverageRule(
        name=(
            "Medicare Advantage basic benefit rules (42 C.F.R. §§ 422.101(a), "
            "(b) and 422.100(k))"
        ),
        summary=(
            "A Medicare Advantage plan must cover what Part B covers and follow "
            "Traditional Medicare's coverage conditions, so it may not apply a "
            "stricter age or frequency limit than § 410.37. It may not charge a "
            "deductible, copayment or coinsurance for in-network "
            "Medicare-covered preventive services."
        ),
        cite_when=(
            "the denial is from a Medicare Advantage plan. Network and prior "
            "authorization rules can still apply."
        ),
        sources=(
            "https://www.ecfr.gov/current/title-42/section-422.101",
            "https://www.ecfr.gov/current/title-42/section-422.100",
        ),
        programs=frozenset({MEDICARE_ADVANTAGE}),
    ),
)

_MEDICARE_NOT_ACA = (
    "The ACA preventive services rule and its FAQs bind private plans, not "
    "Medicare, so do not cite them. A colonoscopy for symptoms is a diagnostic "
    "service: argue that it is reasonable and necessary, and use the local "
    "coverage determination for the state if one is provided."
)

_EXPANSION_RULE = CoverageRule(
    name=(
        "Medicaid expansion adults' preventive benefit (42 U.S.C. § 1396u-7(b)(5); "
        "42 C.F.R. §§ 440.305(b) and 440.347(a)(9); 45 C.F.R. § 156.115(a)(5))"
    ),
    summary=(
        "Adults covered through the ACA Medicaid expansion get an Alternative "
        "Benefit Plan, which must include the essential health benefits, and "
        "those include the preventive services in 45 C.F.R. § 147.130. That "
        "takes in colorectal cancer screening for ages 45 to 75, which the U.S. "
        "Preventive Services Task Force rates A (50 to 75) or B (45 to 49)."
    ),
    cite_when=(
        "the record shows the patient is covered through the expansion (adults "
        "19 to 64 who qualify by income alone) and the colonoscopy was a "
        "screening. People covered by age, disability, or as a parent or "
        "caretaker may have the traditional benefit instead. If the group is not "
        "known, ask the plan to say which benefit package applies."
    ),
    sources=(
        "https://www.law.cornell.edu/uscode/text/42/1396u-7",
        "https://www.ecfr.gov/current/title-42/section-440.305",
        "https://www.ecfr.gov/current/title-42/section-440.347",
        "https://www.ecfr.gov/current/title-45/section-156.115",
    ),
)

_SUFFICIENCY_RULE = CoverageRule(
    name="Medicaid amount, duration and scope rule (42 C.F.R. § 440.230(b)-(d))",
    summary=(
        "Each Medicaid service must be sufficient in amount, duration and scope to "
        "reasonably achieve its purpose, and a required service, such as "
        "physician and outpatient hospital care, may not be arbitrarily denied or "
        "reduced solely because of the diagnosis, type of illness or condition."
    ),
    cite_when=(
        "the colonoscopy was medically necessary for symptoms, surveillance or "
        "high risk, or the program cut it short by an arbitrary limit. The state "
        "may still set limits based on medical necessity or utilization control."
    ),
    sources=(
        "https://www.ecfr.gov/current/title-42/section-440.230",
        "https://www.ecfr.gov/current/title-42/section-440.210",
    ),
)

_TRADITIONAL_MEDICAID = (
    "For adults with traditional Medicaid, covering Task Force A and B services is "
    "the state's choice (42 U.S.C. § 1396d(a)(13)(A)), so do not say federal law "
    "requires a free screening for them: rely on what the state itself covers. The "
    "ACA preventive services FAQs are written for private plans."
)

_FEHB_NOTE = (
    "This is federal employee (FEHB) coverage. Argue from the preventive care "
    "section of the plan's own brochure, which is its contract, together with the "
    "Task Force's A and B ratings. Do not cite the ACA preventive services rule as "
    "binding the plan."
)


def names_colonoscopy(text: Optional[str]) -> bool:
    """Whether the text names a colonoscopy by word or billing code. A CT
    colonography ("virtual colonoscopy") does not count."""
    return bool(COLONOSCOPY_RE.search(_VIRTUAL_RE.sub(" ", text or "")))


def is_colonoscopy_denial(denial: Any) -> bool:
    """Whether the denial is about a colonoscopy: its procedure says so, or the
    letter names one near a claim word (so a list of covered benefits in a
    letter about something else does not count)."""
    if names_colonoscopy(
        collect_denial_text(
            denial, "procedure", "verified_procedure", "candidate_procedure"
        )
    ):
        return True
    letter = _VIRTUAL_RE.sub(" ", _normalize(getattr(denial, "denial_text", "") or ""))
    return _in_claim_context(COLONOSCOPY_RE, letter)


def _render(rule: CoverageRule) -> str:
    return f"- {rule.name}: {rule.summary}\n  Cite only if {rule.cite_when}"


def _private_section() -> str:
    lines = [_render(r) for r in PRIVATE_RULES]
    return "\n".join(["Private plans:", *lines, _PRIVATE_NOT_SCREENING])


def _medicare_section(keys: set[str]) -> str:
    lines = [_render(r) for r in MEDICARE_RULES if not r.programs or r.programs & keys]
    return "\n".join(["Medicare:", *lines, _MEDICARE_NOT_ACA])


def _state_line(entry: StateMedicaidColonoscopy, state_name: str) -> str:
    dated = f", {entry.dated}" if entry.dated else ""
    note = f" {entry.note}" if entry.note else ""
    return (
        f"- {state_name} Medicaid's own policy ({entry.source}{dated}): "
        f"{entry.text}\n  Cite only if it fits the patient.{note} Programs change "
        "their manuals, so ask the plan to apply the version in force on the date "
        "of service."
    )


def _medicaid_section(state: Optional[str]) -> str:
    resolved = resolve_state(state)
    name = resolved[1] if resolved else None
    abbr = ABBR_BY_STATE_NAME[name.lower()].lower() if name else ""
    lines: list[str] = []
    entry = STATE_MEDICAID_COLONOSCOPY.get(abbr.upper())
    if entry is not None and name:
        lines.append(_state_line(entry, name))
    elif name:
        lines.append(
            f"- We have no checked {name} Medicaid policy on colonoscopy. Do not "
            "say what the state covers; ask for the program's written coverage "
            "policy and the criteria applied."
        )
    if name and abbr not in _EXPANSION_STATES | _TERRITORY_CODES:
        lines.append(
            f"- {name} has not adopted the ACA Medicaid expansion, so do not cite "
            "the expansion group's preventive benefit."
        )
    else:
        lines.append(_render(_EXPANSION_RULE))
    lines.append(_render(_SUFFICIENCY_RULE))
    title = f"Medicaid ({name}):" if name else "Medicaid (state not known):"
    return "\n".join([title, *lines, _TRADITIONAL_MEDICAID])


def get_colonoscopy_coverage_context(
    programs: Iterable[str], state: Optional[str] = None
) -> Optional[str]:
    """The block for the appeal prompt, for ``classify_plan()``'s programs, or
    None when none of these rules reaches the coverage (VA care alone).

    A plan of unknown kind gets the private rules with a caveat, since most
    people who bring us a denial have a private plan. An employer signal beside
    a public program (a TPA flag, or a letter naming ERISA) is not a second
    plan, as in the surprise-billing rules.
    """
    keys = set(programs)
    public = keys & PUBLIC_PROGRAMS
    sections: list[str] = []
    if keys & PRIVATE_COVERAGE or not public:
        sections.append(_private_section())
    if keys & {MEDICARE, MEDICARE_ADVANTAGE}:
        sections.append(_medicare_section(keys))
    if MEDICAID in keys:
        sections.append(_medicaid_section(state))
    if FEHB in keys:
        sections.append(_FEHB_NOTE)
    if not sections:
        return None
    caveat = ""
    if len(sections) > 1:
        caveat = (
            "\nMore than one kind of coverage was given. Use only the section for "
            "the plan that sent this denial."
        )
    elif not keys:
        caveat = (
            "\nThe kind of plan is not known. These rules bind private plans, not "
            "Medicare, Medicaid or VA care, so cite them only if the denial letter "
            "shows a private plan."
        )
    body = "\n".join(sections)
    return (
        f"{COLONOSCOPY_HEADER}: The denial appears to be about a colonoscopy. "
        'These rules MAY apply. The "Cite only if" lines and the notes are for '
        "you, not for the letter. Cite a rule by name only when the facts and the "
        "plan fit it, and add no section numbers, dates or quotations of your "
        f"own.\n{body}{caveat}"
    )
