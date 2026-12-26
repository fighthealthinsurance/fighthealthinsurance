"""Curated state/federal prior-authorization & utilization-review reforms.

These are surfaced into the appeal prompt (see
``AppealGenerator._collect_regulatory_context``) keyed off the patient's state,
with deliberately conservative framing so the model cites a law only where it
actually applies. Every entry is a real, sourced statute or rule; we cite by
name and effective date and never invent section numbers, quotations, or dates.

Scope is intentionally bounded: we only inject this block for states where we
have a verified hook, which is now most of them. The ``source_url`` field is
for our own documentation/tests and is *not* rendered into the prompt (to avoid
the model parroting URLs it cannot verify).
"""

import datetime
import re
from dataclasses import dataclass
from typing import Iterable, Optional

from fighthealthinsurance.state_prior_auth_laws import STATE_PRIOR_AUTH_LAWS

# Plan programs, as far as intake and the denial tell us: the plan source
# ("How do you get your insurance?"), the carrier's TPA flag, and whether the
# denial letter matched the ERISA regulator. One classification shared by
# both prompt blocks below, so they cannot contradict each other (review).
ERISA = "erisa"  # private employer or union plan
TPA = "tpa"  # carrier administers self-funded employer plans
ERISA_LETTER = "erisa_letter"  # the denial letter itself named ERISA rights
OTHER_GROUP = "other_group"
MARKETPLACE = "marketplace"
GOVERNMENT = "government"  # state or local government employer
FEHB = "fehb"  # federal employee
MEDICARE_ADVANTAGE = "medicare_advantage"
MEDICARE = "medicare"
MEDICAID = "medicaid"
VA = "va"

PUBLIC_PROGRAMS = frozenset({MEDICARE_ADVANTAGE, MEDICARE, MEDICAID, VA, FEHB})
# Coverage ERISA cannot govern. A denial letter that mentions ERISA rights
# does not override these; the block names the conflict instead.
EXCLUSIVE_OF_ERISA = PUBLIC_PROGRAMS | {GOVERNMENT}
# Sources that describe private or government-employer coverage, which state
# insurance law and the ACA appeal rules can reach. The TPA flag is not one:
# it says who administers the plan, not that a second plan exists (review).
PRIVATE_COVERAGE = frozenset({ERISA, OTHER_GROUP, MARKETPLACE, GOVERNMENT})


def self_insured_from(programs: Iterable[str]) -> Optional[bool]:
    """True when the TPA flag stands for a self-funded ERISA employer plan:
    the flag is set and no source says otherwise (a government plan is
    exempt from ERISA whoever administers it, and marketplace coverage is
    insured). None when we cannot tell, which selects neutral wording."""
    keys = set(programs)
    # "Other Group" is group coverage that may not be an employer plan at
    # all, so a TPA beside it is inconclusive too (review).
    if TPA in keys and not keys & (EXCLUSIVE_OF_ERISA | {MARKETPLACE, OTHER_GROUP}):
        return True
    return None


@dataclass(frozen=True)
class RegulatoryHook:
    """A single law/rule a patient may be able to cite in an appeal."""

    name: str
    summary: str
    jurisdiction: str  # "US" for federal, or a 2-letter state code
    effective: str  # human-readable effective date / status
    source_url: str  # documentation only; not rendered into the prompt
    # Whether the hook reaches self-funded ERISA employer plans. State
    # insurance mandates do not; neither do payer-type-specific federal rules
    # (e.g. CMS-0057-F, which covers MA/Medicaid/CHIP/FFE issuers only).
    applies_to_self_insured: bool
    # Machine-readable effective date used to gate not-yet-in-force laws. When
    # set, the hook is only surfaced on/after this date so we never cite a law
    # before it applies (the ``effective`` string above is the human-readable
    # companion). ``None`` means "already in force / no gate".
    effective_date: Optional[datetime.date] = None
    # The public programs (PUBLIC_PROGRAMS keys) this hook still reaches. Empty
    # means commercial and government-employer coverage only: state insurance
    # law and the ACA appeal rules do not bind Medicare, Medicaid, VA or FEHB
    # coverage, so for those only hooks written for the program are listed.
    public_programs: frozenset[str] = frozenset()
    # Public programs this hook reaches as well as private coverage: a state
    # law whose own text covers Medicaid managed care. Federal rules keep
    # state law off Medicare Advantage (42 C.F.R. 422.402), so never list it.
    also_public_programs: frozenset[str] = frozenset()
    # Whether the hook also reaches plans sold on the federal marketplace
    # (HealthCare.gov). Not a public program, so kept apart from
    # public_programs; a state's own marketplace is not covered.
    federal_marketplace: bool = False
    # Whether the law covers a government employer's own plan and nothing
    # else, so it is left out once the plan is known to be another kind.
    government_employer_only: bool = False
    # The summary in plain words for the person themselves, as the public MCP
    # server shows it: what the law says and what an appeal can ask for,
    # never instructions for drafting a letter. ``summary`` stays the
    # prompt's wording.
    plain_summary: str = ""


# Federal hooks apply broadly (subject to plan type); included alongside any
# matched state hook so the model has both layers to draw on.
# What independent external review covers under 45 C.F.R. § 147.136(d)(1):
# a denial involving medical judgment (the rule's list is "including, but not
# limited to"), a rescission, and, since the No Surprises Act, whether the
# plan followed its surprise-billing and cost-sharing protections. A denial
# for failing eligibility requirements is not covered. Grandfathered plans
# owe external review only for the surprise-billing disputes (147.136(a)(1)(ii)).
_EXTERNAL_REVIEW_SCOPE = (
    "a denial that involves medical judgment (including medical necessity, "
    "appropriateness, level of care, or an experimental label), a rescission, "
    "or a dispute over whether the plan followed the No Surprises Act's "
    "surprise-billing and cost-sharing protections"
)
_GRANDFATHERED_REVIEW = (
    "a grandfathered plan owes it only for the surprise-billing disputes"
)

FEDERAL_HOOKS: tuple[RegulatoryHook, ...] = (
    RegulatoryHook(
        name="CMS Interoperability and Prior Authorization Final Rule (CMS-0057-F)",
        summary=(
            "Medicare Advantage, Medicaid, CHIP and HealthCare.gov plans only. They "
            "must send a specific reason for every prior-authorization denial of an "
            "item or service (prescription drugs are outside this rule) and "
            "publicly report PA approval, denial, and appeal metrics. Use it to "
            "demand the specific denial rationale and the exact criteria applied."
        ),
        jurisdiction="US",
        effective="finalized 2024; compliance phasing in through 2026-2027",
        source_url=(
            "https://www.federalregister.gov/documents/2024/02/08/2024-00895/"
            "medicare-and-medicaid-programs-advancing-interoperability-and-"
            "improving-prior-authorization-processes"
        ),
        # CMS limits impacted payers to MA orgs, Medicaid/CHIP, and FFE QHP
        # issuers — not self-funded employer (ERISA) plans.
        applies_to_self_insured=False,
        public_programs=frozenset({MEDICARE_ADVANTAGE, MEDICAID}),
        federal_marketplace=True,
        plain_summary=(
            "Medicare Advantage plans, Medicaid and CHIP plans, and plans "
            "sold on HealthCare.gov must give a specific reason for every "
            "prior authorization denial of an item or service (prescription "
            "drugs are outside this rule), and publicly report their prior "
            "authorization approval, denial and appeal numbers. An appeal can "
            "ask for that specific reason and the exact criteria the plan "
            "applied."
        ),
    ),
    RegulatoryHook(
        name=(
            "Medicare Advantage coverage criteria rule (CMS-4201-F, 42 C.F.R. "
            "§ 422.101(b)(6) and (c)(1)(i)) and CMS's February 6, 2024 FAQ memo"
        ),
        summary=(
            "Medicare Advantage plans only, for Part A and Part B benefits "
            "(a Part D drug denial follows 42 C.F.R. Part 423, Subpart M). A "
            "medical necessity decision must rest on the enrollee's own "
            "medical history, physician recommendations, and clinical notes, "
            "and the plan may use internal coverage criteria only where "
            "Medicare's are not fully established and only if they are public "
            "with their evidence. CMS's memo says an algorithm or AI tool may "
            "assist with, but cannot replace, that individual assessment. "
            "Demand disclosure of any tool used and the reviewer's clinical "
            "rationale."
        ),
        jurisdiction="US",
        effective="applies to coverage from January 1, 2024",
        source_url="https://www.ecfr.gov/current/title-42/section-422.101",
        # Binds Medicare Advantage plans only, and only for basic benefits.
        applies_to_self_insured=False,
        public_programs=frozenset({MEDICARE_ADVANTAGE}),
        plain_summary=(
            "For Medicare Advantage plans only, and only for Part A and Part B "
            "benefits, not Part D drugs: the plan has to base a medical "
            "necessity decision on the person's own medical history, their "
            "doctor's recommendations and their clinical notes. CMS has told "
            "these plans that an algorithm or AI tool can help with that "
            "review but cannot replace it. An appeal can ask whether any such "
            "tool was used and for the reviewer's clinical reasoning."
        ),
    ),
    RegulatoryHook(
        name="Medicaid managed care authorization rule (42 C.F.R. § 438.210)",
        summary=(
            "Medicaid managed care plans only, not fee-for-service Medicaid. "
            "A denial or reduction must be decided by someone with "
            "appropriate expertise in the enrollee's needs. The plan's "
            "definition of medically necessary services may be no more "
            "restrictive than the state Medicaid program's, and it may not "
            "arbitrarily deny or reduce a required service solely because of "
            "the diagnosis, type of illness, or condition. An expedited "
            "request must be decided within 72 hours, and a standard one "
            "within the state's limit, at most 7 calendar days (14 for a "
            "rating period that started before 2026); either may be extended "
            "by up to 14 days in some cases. A request for a covered "
            "outpatient drug must get a response within 24 hours. Ask for the "
            "reviewer's expertise and how the plan's criteria compare with "
            "the state's. Claim a missed deadline only where the dates show "
            "it and no extension applies. Some plans that combine Medicare "
            "and Medicaid follow Medicare timelines instead."
        ),
        jurisdiction="US",
        effective="in force",
        # 438.210(a)(3)(ii), (a)(5)(i), (b)(3) and (d); (d)(3) takes the drug
        # deadline from 42 U.S.C. 1396r-8(d)(5)(A), and (d)(4) sends integrated
        # dual-eligible plans to 422.629-422.634.
        source_url="https://www.ecfr.gov/current/title-42/section-438.210",
        applies_to_self_insured=False,
        public_programs=frozenset({MEDICAID}),
        plain_summary=(
            "For Medicaid managed care plans, not fee-for-service Medicaid: "
            "someone with the right expertise must make any decision to deny "
            "or reduce care. The plan may not define medically necessary care "
            "more narrowly than the state's Medicaid program does, or "
            "arbitrarily deny a required service solely because of a "
            "diagnosis or condition. An urgent request must be decided within "
            "72 hours, and a standard one within the state's limit, at most 7 "
            "calendar days (14 in some older plan years); either can "
            "sometimes be extended by up to 14 days. A request for most "
            "covered prescription drugs must get a response within 24 hours. "
            "Some plans "
            "that combine Medicare and Medicaid follow Medicare timelines "
            "instead."
        ),
    ),
    RegulatoryHook(
        name="ACA internal appeal and external review rights (45 C.F.R. § 147.136)",
        summary=(
            "Non-grandfathered group health plans and health insurers must "
            "provide a full and fair internal appeal and the documents and "
            "clinical criteria relied upon. Independent external review "
            "covers "
            + _EXTERNAL_REVIEW_SCOPE
            + "; "
            + _GRANDFATHERED_REVIEW
            + ". For a denial in one of these categories, claim the right to "
            "external review; if the plan gave a different reason, argue that "
            "the denial is really one of these only where the record supports "
            "it. A denial for failing eligibility requirements is not eligible."
        ),
        jurisdiction="US",
        effective="in force",
        source_url=(
            "https://www.ecfr.gov/current/title-45/subtitle-A/subchapter-B/"
            "part-147/section-147.136"
        ),
        # Internal claims/appeals and external review reach non-grandfathered
        # self-insured group health plans (enforced via 29 C.F.R. 2590.715-2719).
        applies_to_self_insured=True,
        plain_summary=(
            "Plans that are not grandfathered must offer a full and fair "
            "internal appeal, and a person can ask for the documents and "
            "clinical criteria the plan relied on. An independent external "
            "review is available for "
            + _EXTERNAL_REVIEW_SCOPE
            + "; "
            + _GRANDFATHERED_REVIEW
            + ". A denial for failing eligibility "
            "requirements is not covered."
        ),
    ),
)


# AI-oversight states known only from the KFF federal/state tracker (April
# 2026). Every other state here has a hook written from the law's own text;
# Illinois's official site refused to serve 215 ILCS 134/85 (P.A. 103-0656),
# so its entry stays general.
_AI_OVERSIGHT_STATES: tuple[tuple[str, str], ...] = (("IL", "Illinois"),)

_KFF_AI_TRACKER_URL = (
    "https://www.kff.org/patient-consumer-protections/"
    "regulation-of-ai-in-prior-authorization-and-claims-review-a-look-at-"
    "federal-and-state-consumer-protections/"
)


# Explicit, individually-sourced state reforms.
_EXPLICIT_STATE_HOOKS: tuple[RegulatoryHook, ...] = (
    RegulatoryHook(
        name="Massachusetts prior-authorization regulation (211 CMR 52.07)",
        summary=(
            "For a fully insured Massachusetts plan. In network, no prior "
            "authorization may be required for primary, urgent, preventive, "
            "maternity, or inpatient acute care (the state reads that as leaving "
            "out scheduled or elective procedures); vaccinations; physical, "
            "occupational, or speech therapy; outpatient substance use treatment; "
            "drugs for serious persistent mental illness; the chronic-condition "
            "drugs the state's statutes identify; or imaging to stage or monitor an "
            "already confirmed cancer. Emergency care needs none in or out of "
            "network. The state may approve a time-limited exception for some of "
            "these. Where prior authorization is allowed, a decision is due within "
            "2 working days of all necessary information, or 24 hours when the "
            "provider requests it electronically and documents serious jeopardy, "
            "and a request made on the state's designated form that misses the "
            "deadline is deemed granted. A denial must be made by someone licensed "
            "in the appropriate specialty. An approval lasts at least 90 days or to "
            "the end of the benefit year, whichever is earlier, or for the whole "
            "course of treatment for a chronic condition stable on an evidence-"
            "based treatment plan, and a new plan must honor the prior plan's "
            "approval of a covered benefit for 90 days. The state is letting "
            "carriers phase these rules in under approved plans, so ask whether the "
            "plan has put the rule in place rather than asserting a violation. Cite "
            "only the part the record supports."
        ),
        jurisdiction="MA",
        effective="effective June 5, 2026",
        # 211 CMR 52.07(3)(d), (4)(b), (c), (e), (f) and (5), read in the
        # Secretary of the Commonwealth's copy.
        source_url="https://www.sec.state.ma.us/reg_pub/pdf/200/211052.pdf",
        applies_to_self_insured=False,
        plain_summary=(
            "For a fully insured Massachusetts plan. In network, a plan may not "
            "require prior authorization for primary, urgent, preventive, maternity "
            "or unscheduled inpatient acute care, physical, occupational or speech "
            "therapy, certain chronic-condition drugs, or imaging to stage or "
            "monitor a confirmed cancer, among others, though the state can approve "
            "a temporary exception for some. Where prior authorization is allowed, "
            "the plan has 2 working days after it has the information it needs (24 "
            "hours when the provider asks electronically and documents that delay "
            "would be dangerous). A request made on the state's form counts as "
            "approved if the plan misses the deadline. A new plan must honor an "
            "earlier approval of a covered benefit for 90 days. Insurers are "
            "phasing these rules in under plans the state approves, so some may not "
            "have started."
        ),
    ),
    RegulatoryHook(
        name="West Virginia public employee plan treatment-flexibility law",
        summary=(
            "Only for coverage through the West Virginia Public Employees "
            "Insurance Agency (PEIA); do not cite it for any other plan. A "
            "member with an approved treatment may receive a different "
            "covered treatment for the same condition without a new prior "
            "authorization if it is medically appropriate and its allowed "
            "cost is no higher. The provider must document that, and the two "
            "treatments may not run at the same time."
        ),
        jurisdiction="WV",
        effective="effective June 10, 2026",
        effective_date=datetime.date(2026, 6, 10),
        # W. Va. Code 5-16-7h (HB 4965), read in the enrolled act.
        source_url=(
            "https://www.wvlegislature.gov/Bill_Text_HTML/2026_SESSIONS/RS/"
            "bills/hb4965%20sub1%20enr.pdf"
        ),
        applies_to_self_insured=False,
        government_employer_only=True,
        plain_summary=(
            "Only for coverage through West Virginia's Public Employees Insurance "
            "Agency (PEIA). Someone with an approved treatment may switch to a "
            "different covered treatment for the same condition without a new prior "
            "authorization, if it is medically appropriate, their provider "
            "documents that, and it costs the plan no more than the approved one. "
            "The two treatments may not run at the same time."
        ),
    ),
    RegulatoryHook(
        name="Washington prior-authorization AI-oversight and transparency law",
        summary=(
            "For prior authorization decisions. AI may not be the sole means used "
            "to deny, delay, or modify care, and only a licensed physician or "
            "licensed health professional may deny a request for medical necessity. "
            "The tool must account for the patient's individual clinical "
            "circumstances, not solely group data. A prior authorization denial "
            "notice must disclose the credentials, board certifications, and "
            "specialty of the provider who had clinical oversight. Ask for that "
            "reviewer's clinical rationale and credentials, and whether AI was "
            "used."
        ),
        jurisdiction="WA",
        effective="effective June 11, 2026",
        effective_date=datetime.date(2026, 6, 11),
        # E2SSB 5395 (Laws of 2026, ch. 157), section 2. Section 3 repeats the
        # same rules from January 1, 2027.
        source_url=(
            "https://lawfilesext.leg.wa.gov/biennium/2025-26/Pdf/Bills/"
            "Session%20Laws/Senate/5395-S2.SL.pdf"
        ),
        applies_to_self_insured=False,
        plain_summary=(
            "For prior authorization decisions: an AI tool may not be the only "
            "means of denying, delaying or changing care, and only a licensed "
            "physician or licensed health professional may deny a request for "
            "medical necessity. The tool must account for the person's own clinical "
            "circumstances (not just group data), and the denial notice must give "
            "the credentials, board certifications and specialty of the provider "
            "who oversaw the decision. An appeal can ask for that reviewer's "
            "clinical reasoning and credentials, and whether AI was used."
        ),
    ),
    RegulatoryHook(
        name="Maryland law on AI in utilization review",
        summary=(
            "An AI, algorithm, or other software tool may not deny, delay, or "
            "modify health care services or replace the health care provider's "
            "role in the determination. It must base its determinations on "
            "the enrollee's own clinical history, circumstances, or record, "
            "not solely on a group dataset. The law reaches carriers and the "
            "pharmacy benefit managers and review agents working for them. "
            "Ask whether such a tool was used, and for the clinician who made "
            "the decision and their rationale."
        ),
        jurisdiction="MD",
        effective="effective October 1, 2025",
        effective_date=datetime.date(2025, 10, 1),
        # Md. Code, Insurance 15-10B-05.1 (HB 820 of 2025), subsections (b),
        # (c)(1), (2), (4) and (d), read in chapter 747.
        source_url="https://mgaleg.maryland.gov/2025RS/chapters_noln/Ch_747_hb0820T.pdf",
        applies_to_self_insured=False,
        plain_summary=(
            "An AI tool, algorithm or other software may not deny, delay or "
            "change health care services, or replace the health care provider "
            "who makes the decision. Such a tool must look at the person's "
            "own clinical history, circumstances or record, not only at group "
            "data. An appeal can ask whether a tool was used, which clinician "
            "made the decision, and why."
        ),
    ),
    RegulatoryHook(
        name="Indiana law restricting AI as the sole basis for claim downcoding",
        summary=(
            "An insurer may not use an automated tool, including AI, as the sole "
            "basis to downcode a claim based on medical necessity without review of "
            "the medical record by an employee or contractor of the insurer. If a "
            "claim is downcoded, the insurer must give the provider the specific "
            "reason, the clinical criteria used, and the original and revised "
            "codes, and it must disclose when AI was used to downcode a claim or "
            "deny prior authorization. Cite it only where a claim was downcoded or "
            "AI was used in such a denial. Ask whether a person reviewed the "
            "medical record and whether AI was used."
        ),
        jurisdiction="IN",
        effective="effective July 1, 2026",
        effective_date=datetime.date(2026, 7, 1),
        # IC 27-1-52-9 and -11 (HB 1271 of 2026, P.L. 88-2026); section 0.3
        # leaves Medicaid out. The date is from the Holland & Knight state-law
        # roundup (May 2026).
        source_url="https://iga.in.gov/ic/2026/Title_27/Article_1/Chapter_52.pdf",
        applies_to_self_insured=False,
        plain_summary=(
            "An insurer may not use an automated tool, including AI, as the only "
            "basis for downcoding a claim over medical necessity (paying it at a "
            "lower level) unless one of its employees or contractors reviewed the "
            "medical record. It must also disclose when AI was used to downcode a "
            "claim or deny prior authorization. An appeal can ask whether that "
            "review happened and whether AI was used."
        ),
    ),
    RegulatoryHook(
        name="Georgia AI utilization-review oversight law",
        summary=(
            "An AI or other software tool may not issue an adverse "
            "determination until a qualified person has conducted a "
            "utilization review in which a clinical peer participates, and it "
            "may not override the clinical peer's judgment. Ask who the "
            "clinical peer was and for their rationale. It applies to reviews "
            "from its effective date, so do not cite it for an earlier denial."
        ),
        jurisdiction="GA",
        effective="effective January 1, 2027",
        effective_date=datetime.date(2027, 1, 1),
        # O.C.G.A. 33-46-7.1 (SB 444 of 2026), read in the signed act.
        source_url=(
            "https://gov.georgia.gov/document/2026-signed-legislation/sb-444/"
            "download"
        ),
        applies_to_self_insured=False,
        plain_summary=(
            "An AI or other software tool may not issue a denial until a "
            "qualified person has done a utilization review with a clinical "
            "peer taking part, and it may not override the clinical peer's "
            "judgment. It starts January 1, 2027, so it does not help with an "
            "earlier denial."
        ),
    ),
    RegulatoryHook(
        name="Indiana prior-authorization deadlines and continuity law",
        summary=(
            "A prior-authorization request must be answered within 24 hours if "
            "urgent and 48 hours otherwise or for a prescription drug (weekends and "
            "legal holidays excluded), and a service is deemed authorized when the "
            "reviewer misses the deadline. A medical-necessity denial must be made "
            "by a clinical peer, and give specific reasons and suggested "
            "alternatives. An authorization is valid for at least one year if care "
            "starts within 45 business days, and one from a previous plan must be "
            "honored for at least the first 90 days under a new plan that covers "
            "the service, once documented. No prior authorization may be required "
            "for the first 12 physical therapy or chiropractic visits of a new "
            "episode of care. Cite only the part the record supports; claim a "
            "missed deadline only where the dates show it. It does not cover "
            "dental, vision, cosmetic surgery, or step-therapy exception requests. "
            "Local government employer plans may be exempt. In Medicaid it reaches "
            "risk-based managed care plans, not fee-for-service or the Pathways for "
            "Aging and Health and Wellness waivers. The visit rule does not reach "
            "Medicaid or state employee plans."
        ),
        jurisdiction="IN",
        effective="effective July 1, 2025",
        effective_date=datetime.date(2025, 7, 1),
        # Indiana SEA 480 (2025), P.L. 144-2025: IC 27-1-37.5 sections 1, 13.7,
        # 20, 23 and 25-28, read in the 2026 Indiana Code. Section 5(a)(3)
        # makes Medicaid risk based managed care a "health plan"; section 1
        # exempts two waivers and yields to federal Medicaid law.
        source_url="https://iga.in.gov/ic/2026/Title_27/Article_1/Chapter_37.5.pdf",
        applies_to_self_insured=False,
        also_public_programs=frozenset({MEDICAID}),
        plain_summary=(
            "A plan must answer a prior authorization request within 24 hours if it "
            "is urgent and 48 hours if not (or for a prescription drug), leaving "
            "out weekends and legal holidays. If it misses the deadline, the care "
            "counts as authorized. A clinician must make any medical-necessity "
            "denial, with specific reasons and suggested alternatives. An approval "
            "lasts at least one year if care starts within 45 business days, and a "
            "new plan that covers the service must honor an approval from the old "
            "plan for at least the first 90 days, once it has the paperwork. The "
            "first 12 physical therapy or chiropractic visits for a new problem "
            "need no prior authorization, except in Medicaid and state employee "
            "plans. It does not cover dental, vision, cosmetic surgery or step-"
            "therapy exception requests, and local government employer plans may be "
            "exempt from this law. In Medicaid it reaches managed care plans, not "
            "fee-for-service or the Pathways for Aging and Health and Wellness "
            "waivers."
        ),
    ),
    RegulatoryHook(
        name="North Dakota prior-authorization reform law",
        summary=(
            "Once it has the information it needs, the reviewer must decide a "
            "prior-authorization request within seven calendar days, or 72 hours if "
            "urgent; services are deemed authorized when it misses the law's "
            "deadlines or other requirements. A denial must be made by a licensed "
            "physician or pharmacist with experience treating the condition, and an "
            "appeal reviewed by a physician (or a pharmacist for a drug) who was "
            "not involved in the denial. An authorization is valid for at least six "
            "months (12 months for a chronic or long-term condition), and one from "
            "a previous plan must be honored for at least the first 60 days under a "
            "new policy that covers the service, once documented. Cite only the "
            "part the record supports; claim a missed deadline only where the dates "
            "show it. It does not reach Medicaid or the state public employees "
            "retirement system plans."
        ),
        jurisdiction="ND",
        effective="effective January 1, 2026",
        effective_date=datetime.date(2026, 1, 1),
        # North Dakota SB 2280 (2025), section 4 for the date; N.D.C.C. chapter
        # 26.1-36.12, sections 01, 03-06 and 10-13. An appeal about a drug may
        # be reviewed by a pharmacist (section 04(2)).
        source_url="https://ndlegis.gov/cencode/t26-1c36-12.pdf",
        applies_to_self_insured=False,
        plain_summary=(
            "Once a plan has the information it needs, it must decide a prior "
            "authorization request within seven calendar days, or 72 hours if it is "
            "urgent. If it misses the deadline, the care counts as authorized. A "
            "licensed physician or pharmacist with experience treating the "
            "condition must make any denial, and someone not involved in the denial "
            "must review the appeal. An approval lasts at least six months, or 12 "
            "months for a chronic or long-term condition, and a new plan that "
            "covers the service must honor an approval from the old plan for at "
            "least the first 60 days, once it has the paperwork. Medicaid and the "
            "state public employees retirement system plans are exempt."
        ),
    ),
    RegulatoryHook(
        name="Alaska prior-authorization reform law",
        summary=(
            "An insurer must decide a complete prior-authorization request within "
            "72 hours (not counting weekends if it was faxed), or 24 hours if "
            "expedited, and a request is considered approved if the insurer neither "
            "decides nor asks for more information in time. A denial must give the "
            "specific evidence-based reasons and criteria and any missing "
            "information. An authorization for a chronic condition is valid for at "
            "least 12 months and renews for another 12 when the provider certifies "
            "an unchanged treatment plan; any other is valid for at least 90 days. "
            "An insurer must grant a step-therapy exception when the required drugs "
            "were already tried, under this or an earlier plan, and stopped because "
            "they did not work or caused an adverse event. It applies to health "
            "plans issued or renewed on or after January 1, 2027, so confirm the "
            "plan and the request fall under it. Cite only the part the record "
            "supports; claim a missed deadline only where the dates show it."
        ),
        jurisdiction="AK",
        effective="effective January 1, 2027",
        effective_date=datetime.date(2027, 1, 1),
        # Alaska SB 133 (2025), ch. 21 SLA 25: AS 21.07.100, .130, .140 and
        # .160; section 6 for the date. News lists of 2026 reforms wrongly
        # give 2026.
        source_url="https://www.akleg.gov/PDF/34/Bills/SB0133Z.PDF",
        applies_to_self_insured=False,
        plain_summary=(
            "An insurer must decide a complete prior authorization request within "
            "72 hours (not counting weekends if it was faxed), or 24 hours if "
            "expedited, and a request counts as approved if the insurer neither "
            "decides nor asks for more information in time. A denial must give the "
            "specific reasons and criteria. An approval for a chronic condition "
            "lasts at least 12 months and renews for another 12 when the provider "
            "certifies that the treatment plan has not changed; any other approval "
            "lasts at least 90 days. Someone who already tried the required drugs, "
            "and stopped because they did not work or caused an adverse event, must "
            "be given a step-therapy exception. It applies to plans issued or "
            "renewed on or after January 1, 2027, so check when the plan renewed."
        ),
    ),
    RegulatoryHook(
        name="Virginia prescription-drug prior-authorization duration law",
        summary=(
            "For prescription drugs only: once a drug is approved and has been "
            "scheduled, provided or delivered, the carrier may not revoke or "
            "restrict the authorization, apart from listed exceptions such as "
            "fraud, a safety issue, a drug interaction, or a generic or biosimilar "
            "joining the formulary. From January 1, 2027, an authorization must "
            "also last at least six months (initial) or 12 months (continued); do "
            "not cite those minimums for anything earlier. A new carrier must honor "
            "a previous carrier's approval for at least the first 90 days, once "
            "documented and subject to the new plan's coverage terms. A licensed "
            "physician, or a pharmacist if none is available, must review and "
            "approve a denial. Use it where an approved drug was cut off early or a "
            "new plan refused to continue it, never for a procedure or other "
            "service. Some integrated HMOs are exempt."
        ),
        jurisdiction="VA",
        effective=(
            "in force, with the 6- and 12-month minimums effective January 1, 2027"
        ),
        # Virginia HB 736 (2026), ch. 213: Va. Code 38.2-3407.15:2(B)(5), (B)(7),
        # (E) and (F). The version before January 1, 2027 has all of it but the
        # 6- and 12-month minimums.
        source_url=(
            "https://law.lis.virginia.gov/vacodeupdates/title38.2/"
            "section38.2-3407.15:2/"
        ),
        applies_to_self_insured=False,
        plain_summary=(
            "This law covers prescription drugs only. Once a drug is approved and "
            "has been scheduled, provided or delivered, the insurer may not take "
            "back or restrict the approval, apart from listed exceptions such as "
            "fraud, a safety issue, a drug interaction or a new generic. From "
            "January 1, 2027, an approval must also last at least six months, or 12 "
            "months for a continued approval. A new insurer must honor the old "
            "insurer's approval for at least the first 90 days, once it has proof "
            "and within the new plan's coverage terms. A licensed physician, or a "
            "pharmacist if none is available, must approve any denial. Some "
            "integrated HMOs are exempt."
        ),
    ),
    RegulatoryHook(
        name="Texas law barring automated adverse determinations",
        summary=(
            "A utilization review agent may not use an automated decision "
            "system, including an algorithm or AI, to make an adverse "
            "determination, wholly or partly; administrative support and "
            "fraud detection are allowed. It covers plans issued or renewed "
            "on or after January 1, 2026. In Medicaid it reaches health "
            "maintenance organizations in the state's managed care program, "
            "not fee-for-service. Ask whether such a system played any part "
            "in the denial, and which clinician made it."
        ),
        jurisdiction="TX",
        effective="plans issued or renewed on or after January 1, 2026",
        effective_date=datetime.date(2026, 1, 1),
        # Tex. Ins. Code 4201.156 (SB 815 of 2025); 4201.057(a) and (b) bring
        # in HMOs contracting with the Medicaid managed care program.
        source_url="https://statutes.capitol.texas.gov/Docs/IN/htm/IN.4201.htm",
        applies_to_self_insured=False,
        also_public_programs=frozenset({MEDICAID}),
        plain_summary=(
            "A company reviewing care for a plan may not use an automated system, "
            "including an algorithm or AI, to make any part of a medical-necessity "
            "denial. Using one for administrative support or fraud detection is "
            "allowed. It covers plans issued or renewed on or after January 1, "
            "2026, and Medicaid managed care through a health maintenance "
            "organization, not fee-for-service Medicaid. An appeal can ask whether "
            "such a system was used and which clinician made the decision."
        ),
    ),
    RegulatoryHook(
        name="Utah prior-authorization reform law",
        summary=(
            "After receiving all necessary information, an insurer must decide "
            "within 7 calendar days, or 72 hours for urgent care. A medical-"
            "necessity denial must be made by someone who knows the condition or "
            "consults a specialist who does, and who does not rely solely on "
            "another source's recommendation. An authorization lasts at least 12 "
            "months for a chronic or long-term condition, except that some drugs "
            "can be shorter and an outpatient service need only get 6 months. Cite "
            "only the part the record supports; claim a missed deadline only where "
            "the dates show it, and do not cite this law for an earlier denial."
        ),
        jurisdiction="UT",
        effective="effective January 1, 2027",
        effective_date=datetime.date(2027, 1, 1),
        # Utah SB 319 (2026), subsections (5), (6)(e) and (7) of the amended
        # section, and section 3 (effective date), read in the enrolled act.
        source_url="https://le.utah.gov/~2026/bills/sbillenr/SB0319.pdf",
        applies_to_self_insured=False,
        plain_summary=(
            "Once it has the information it needs, an insurer must decide within 7 "
            "calendar days, or 72 hours for urgent care. A medical-necessity denial "
            "must come from someone who knows the condition or consults a "
            "specialist who does, not solely from another source's recommendation. "
            "An approval lasts at least 12 months for a chronic or long-term "
            "condition, except that some drugs can be shorter and an outpatient "
            "service need only get 6 months. It starts January 1, 2027, so it does "
            "not help with an earlier denial."
        ),
    ),
    RegulatoryHook(
        name="Nebraska prior-authorization transparency law",
        summary=(
            "After receiving all necessary information, the reviewer must decide "
            "within 7 days, or 72 hours for urgent services; a service is deemed "
            "authorized if it misses the deadline. No prior authorization may be "
            "required for emergency care. AI may not be the sole basis to deny, "
            "delay, or modify care for medical necessity. An approval lasts at "
            "least one year, with exceptions for inpatient stays and some drugs, "
            "and may not be revoked for care given within 60 days of the approval "
            "while the enrollee is eligible. A new plan must honor a documented "
            "prior approval for the first 60 days. Cite only the part the record "
            "supports; claim a missed deadline only where the dates show it."
        ),
        jurisdiction="NE",
        effective="effective January 1, 2026",
        effective_date=datetime.date(2026, 1, 1),
        # LB 77 (2025), sections 7-12 and 17, read in the slip law. Urgent
        # requests drop to 48 hours on January 1, 2028.
        source_url=("https://nebraskalegislature.gov/FloorDocs/109/PDF/Slip/LB77.pdf"),
        applies_to_self_insured=False,
        plain_summary=(
            "Once it has the information it needs, a plan must decide within "
            "7 days, or 72 hours for urgent care, and a service counts as "
            "authorized if the plan misses that deadline. AI may not be the "
            "only basis for a medical-necessity denial. An approval lasts at "
            "least a year, with exceptions for hospital stays and some drugs. "
            "A new plan must honor a documented earlier approval for the "
            "first 60 days."
        ),
    ),
    RegulatoryHook(
        name="Iowa prior-authorization law",
        summary=(
            "Health care services only, not prescription drugs or dental "
            "care. A decision is due within 48 hours of an urgent request and "
            "10 calendar days of a nonurgent one (15 for complex cases or "
            "unusually high volume). Since July 1, 2026, AI may not be the "
            "sole basis to deny, delay, or downgrade a request based on "
            "medical necessity. An approval lasts at least 90 days in the "
            "same plan and generally may not be revoked or restricted after "
            "the service is provided. Cite only the part the record supports; "
            "claim a missed deadline only where the dates show it."
        ),
        jurisdiction="IA",
        effective="in force, with the AI limit effective July 1, 2026",
        # Iowa Code 514F.8(1)(g), (1)(h) (leaves Medicaid managed care out),
        # (2)(a), (3), (4) and (6), read in the 2027 Code.
        source_url="https://www.legis.iowa.gov/docs/code/514F.8.pdf",
        applies_to_self_insured=False,
        plain_summary=(
            "For health care services, not prescription drugs or dental care: a "
            "plan must decide within 48 hours of an urgent request and 10 calendar "
            "days of a nonurgent one (15 for complex cases or unusually high "
            "volume). Since July 1, 2026, AI may not be the only basis for denying, "
            "delaying or downgrading a request based on medical necessity. An "
            "approval lasts at least 90 days in the same plan and generally cannot "
            "be taken back after the care is given."
        ),
    ),
    RegulatoryHook(
        name="California law barring AI medical-necessity denials",
        summary=(
            "An AI, algorithm, or other software tool may not deny, delay, or "
            "modify care based, in whole or in part, on medical necessity. Only a "
            "licensed physician or a licensed health care professional competent in "
            "the clinical issues may make that decision, after considering the "
            "requesting provider's recommendation and the patient's clinical "
            "history and individual circumstances. Ask whether such a tool was "
            "used, and for the clinician who made the decision and their rationale."
        ),
        jurisdiction="CA",
        effective="effective January 1, 2025",
        effective_date=datetime.date(2025, 1, 1),
        # Health & Safety Code 1367.01(k) and Insurance Code 10123.135 (SB 1120
        # of 2024). Its reach into Medi-Cal managed care depends on federal
        # approvals, so Medicaid is left out.
        source_url=(
            "https://leginfo.legislature.ca.gov/faces/billNavClient.xhtml?"
            "bill_id=202320240SB1120"
        ),
        applies_to_self_insured=False,
        plain_summary=(
            "An AI, algorithm, or other software tool may not deny, delay, or "
            "modify care based, in whole or in part, on medical necessity. Only a "
            "licensed physician or a licensed health care professional competent in "
            "the clinical issues may make that decision, after considering the "
            "requesting provider's recommendation and the person's clinical history "
            "and individual circumstances. An appeal can ask whether such a tool "
            "was used, which clinician made the decision, and why."
        ),
    ),
    RegulatoryHook(
        name="Alabama law on AI in prior authorization",
        summary=(
            "A decision to deny, delay, or modify a prior authorization request for "
            "medical necessity must be made by a licensed physician or another "
            "health care professional competent to evaluate the AI's conclusion in "
            "light of the clinical issues. It covers prior authorization only, and "
            "started October 1, 2026, so it does not help with an earlier denial. "
            "Ask which clinician made the decision and for their rationale."
        ),
        jurisdiction="AL",
        effective="effective October 1, 2026",
        effective_date=datetime.date(2026, 10, 1),
        # SB 63 of 2026, sections 1(b)(3) and 2, read in the enrolled act.
        source_url=(
            "https://alison.legislature.state.al.us/files/pdf/"
            "SearchableInstruments/2026RS/SB63-enr.pdf"
        ),
        applies_to_self_insured=False,
        plain_summary=(
            "A decision to deny, delay, or modify a prior authorization request for "
            "medical necessity must be made by a licensed physician or another "
            "health care professional competent to evaluate the AI's conclusion in "
            "light of the clinical issues. It covers prior authorization only, and "
            "started October 1, 2026, so it does not help with an earlier denial. "
            "An appeal can ask which clinician made the decision, and why."
        ),
    ),
)

# Per-state AI-oversight hooks, generated from the KFF tracker list.
_AI_OVERSIGHT_HOOKS: tuple[RegulatoryHook, ...] = tuple(
    RegulatoryHook(
        name=(
            f"{state_name} law restricting AI as the sole basis for a "
            "medical-necessity denial"
        ),
        summary=(
            "State law requires that AI or an algorithm not be the sole basis "
            "for a medical-necessity or utilization-review denial and that a "
            "qualified human clinician make the determination. Demand "
            "confirmation that a human reviewer applied the patient's full "
            "clinical picture."
        ),
        jurisdiction=abbr,
        effective="effective January 1, 2025",
        source_url=_KFF_AI_TRACKER_URL,
        applies_to_self_insured=False,
        plain_summary=(
            f"{state_name} law says AI or an algorithm may not be the only "
            "basis for a medical-necessity or utilization-review denial, and a "
            "qualified human clinician must make the decision. An appeal can "
            "ask for confirmation that a human reviewer looked at the person's "
            "full clinical picture."
        ),
    )
    for abbr, state_name in _AI_OVERSIGHT_STATES
)

# Said to the model after every law in the table, never shown to people.
_ONLY_WHERE_SUPPORTED = (
    "Cite only the part the record supports, and claim a missed deadline only "
    "where the dates show it."
)

_PRIOR_AUTH_LAW_HOOKS: tuple[RegulatoryHook, ...] = tuple(
    RegulatoryHook(
        name=law.name,
        summary=f"{law.text} {_ONLY_WHERE_SUPPORTED}",
        jurisdiction=law.abbr,
        effective=law.effective,
        effective_date=law.effective_date,
        source_url=law.source_url,
        applies_to_self_insured=False,
        also_public_programs=(
            frozenset({MEDICAID}) if law.medicaid_managed_care else frozenset()
        ),
        plain_summary=law.text,
    )
    for law in STATE_PRIOR_AUTH_LAWS
)

STATE_HOOKS: tuple[RegulatoryHook, ...] = (
    *_EXPLICIT_STATE_HOOKS,
    *_PRIOR_AUTH_LAW_HOOKS,
    *_AI_OVERSIGHT_HOOKS,
)


_STATE_NAME_TO_ABBR: dict[str, str] = {
    "massachusetts": "MA",
    "west virginia": "WV",
    "california": "CA",
    "texas": "TX",
    "illinois": "IL",
    "alabama": "AL",
    "utah": "UT",
    "washington": "WA",
    "maryland": "MD",
    "indiana": "IN",
    "georgia": "GA",
    "north dakota": "ND",
    "alaska": "AK",
    "virginia": "VA",
    "nebraska": "NE",
    "iowa": "IA",
    **{law.state.lower(): law.abbr for law in STATE_PRIOR_AUTH_LAWS},
}


# Laws listed for a plan invited letters to restate a denial so a right would
# apply: a plan exclusion or an eligibility denial argued as medical necessity
# to claim an independent external review, with no support in the record. A
# supported challenge to the plan's reason is often the appeal itself (a
# service labelled cosmetic that the records show is reconstructive), so it
# stays open. The appeal prompt's regulatory and plan-law blocks both carry
# this.
_KEEP_DENIAL_BASIS = (
    "State the plan's reason for the denial exactly as the plan gave it, and "
    "never misstate what the plan said. You may argue that the plan's reason "
    "or its category is wrong when the record supports it, for example that a "
    "service labelled cosmetic is reconstructive; do not recast the denial "
    "only so that a right or a law would apply."
)


def _normalize_state(state: Optional[str]) -> Optional[str]:
    """Return a 2-letter state code from a 2-letter code or a full name."""
    if not state:
        return None
    s = state.strip()
    if len(s) == 2 and s.isalpha():
        return s.upper()
    return _STATE_NAME_TO_ABBR.get(s.lower())


def _hook_in_effect(hook: RegulatoryHook, today: datetime.date) -> bool:
    """A hook is citable only once it is in force.

    Hooks with no ``effective_date`` are already in force and always pass;
    future-dated laws (e.g. IN HB 1271, GA SB 444) are withheld until their
    effective date so we never cite a law before it applies.
    """
    return hook.effective_date is None or today >= hook.effective_date


def _leaves_out_known_plan(hook: RegulatoryHook, keys: set[str]) -> bool:
    """Whether the plan is known to be a kind the hook's own scope excludes."""
    return (
        hook.government_employer_only
        and bool(keys & PRIVATE_COVERAGE)
        and GOVERNMENT not in keys
    )


def applicable_hooks(
    state: Optional[str],
    programs: Iterable[str] = (),
    self_insured: Optional[bool] = None,
    as_of: Optional[datetime.date] = None,
) -> list[RegulatoryHook]:
    """The federal hooks in force, then the state's own hooks in force,
    narrowed to what reaches the plan.

    ``programs`` is classify_plan()'s result and ``self_insured`` is
    self_insured_from()'s. Shared by the appeal prompt's regulatory block
    and the public MCP server, so the two cannot disagree about which laws
    reach a plan. With no state (or one we cannot read), only the federal
    hooks are considered.
    """
    abbr = _normalize_state(state)
    today = as_of or datetime.date.today()
    hooks = [h for h in FEDERAL_HOOKS if _hook_in_effect(h, today)]
    if abbr:
        hooks += [
            h
            for h in STATE_HOOKS
            if h.jurisdiction == abbr and _hook_in_effect(h, today)
        ]
    keys = set(programs)
    public = keys & PUBLIC_PROGRAMS
    # Only public coverage: keep the rules written for the program. Public
    # AND private coverage (a Medicare Advantage member with an employer
    # plan too): we do not know which plan denied, so the private plan's
    # rules stay, with a sentence saying whom they reach, the same
    # tie-break the plan-law block uses (review).
    public_only = bool(public) and not keys & PRIVATE_COVERAGE
    if public_only:
        hooks = [
            h for h in hooks if (h.public_programs | h.also_public_programs) & public
        ]
    else:
        # Drop rules written only for a public program the patient doesn't
        # have (none known, or Original Medicare beside an employer plan). One
        # that also reaches HealthCare.gov plans stays for marketplace
        # coverage, and while the kind of plan is unknown.
        hooks = [
            h
            for h in hooks
            if not h.public_programs
            or (h.federal_marketplace and (not keys or MARKETPLACE in keys))
            or h.public_programs & public
        ]
    hooks = [h for h in hooks if not _leaves_out_known_plan(h, keys)]
    if self_insured is True:
        hooks = [h for h in hooks if h.applies_to_self_insured]
    return hooks


def get_regulatory_citation_context(
    state: Optional[str],
    denial_text: Optional[str] = None,
    procedure: Optional[str] = None,
    diagnosis: Optional[str] = None,
    self_insured: Optional[bool] = None,
    as_of: Optional[datetime.date] = None,
    programs: Iterable[str] = (),
) -> Optional[str]:
    """Return a conservatively-framed regulatory block for the denial's state.

    ``programs`` is classify_plan()'s result. For a public program (Medicare
    Advantage, Original Medicare, Medicaid, VA, FEHB) only hooks that declare
    they reach it are kept, because most state insurance law and the ACA appeal
    rules do not bind such coverage and the plan-law block says so; listing
    them here too would put two contradicting instructions in one prompt
    (review). With nothing left, no block.

    Returns ``None`` unless the state has at least one verified hook, which
    most states now have. Medicaid is the exception: the federal Medicaid
    rules are listed whatever the state, even an unknown one, and where the state has no hook they are all that is. ``denial_text`` /
    ``procedure`` / ``diagnosis`` are accepted for future service-specific
    refinement and are intentionally unused today.

    When ``self_insured`` is ``True`` (a self-funded ERISA employer plan), hooks
    that do not reach such plans are dropped — state insurance mandates and
    payer-type-specific federal rules (e.g. CMS-0057-F, which covers Medicare
    Advantage, Medicaid/CHIP, and federally-facilitated Marketplace issuers, not
    self-funded employer plans) — so we never tell a self-insured appellant to
    rely on a protection that does not apply to them.
    """
    abbr = _normalize_state(state)
    today = as_of or datetime.date.today()
    # A set first: programs may be a one-shot iterable, and it is read twice.
    keys = set(programs)
    has_state_hook = any(
        h.jurisdiction == abbr
        and _hook_in_effect(h, today)
        and not _leaves_out_known_plan(h, keys)
        for h in STATE_HOOKS
    )
    if not has_state_hook and MEDICAID not in keys:
        return None

    hooks = applicable_hooks(
        abbr, programs=keys, self_insured=self_insured, as_of=today
    )
    if not has_state_hook:
        hooks = [h for h in hooks if MEDICAID in h.public_programs]
    if not hooks:
        return None
    public = keys & PUBLIC_PROGRAMS
    public_only = bool(public) and not keys & PRIVATE_COVERAGE

    bullet_lines = "\n".join(f"- {h.name} ({h.effective}): {h.summary}" for h in hooks)

    label = (
        next(PROGRAM_LABELS[k] for k in _PROGRAM_ORDER if k in public)
        if public
        else None
    )
    if MEDICAID in public and (public_only or not has_state_hook):
        # A state law reaches Medicaid managed care only when it says so
        # (Indiana's does; North Dakota's and Virginia's leave Medicaid out).
        medicaid_terms = (
            "The ACA appeal rules do not bind it, and a state insurance law "
            "reaches Medicaid only where that law says so. Rely only on the "
            "Medicaid rules listed and on the program's own appeal process, "
            "and use any state law listed only if the denial is from a "
            "Medicaid managed care plan."
        )
        if keys & (PUBLIC_PROGRAMS | PRIVATE_COVERAGE) - {MEDICAID}:
            caveat = (
                "Note: Medicaid is one of the coverages given. Apply the "
                "Medicaid rules only if the denial is from the Medicaid plan. "
                f"{medicaid_terms} For a denial from the other "
                "coverage, none of this limits the rules written for it."
            )
        else:
            caveat = f"Note: this is Medicaid coverage. {medicaid_terms}"
    elif public_only:
        caveat = (
            f"Note: this is {label} coverage. State insurance mandates and the "
            "ACA appeal rules do not bind it; only the federal rules written "
            "for the program are listed, so rely on those and on the program's "
            "own appeal process."
        )
    elif public:
        caveat = (
            "Note: the state laws listed above generally apply to fully-insured "
            "plans; self-insured (ERISA) employer plans are typically exempt, so "
            "confirm the plan type before relying on a state mandate. More than "
            f"one coverage source was given: the state and ACA items above reach "
            f"the private plan, not the {label} coverage, so apply them only if "
            "the denial concerns the private plan."
        )
        if any(h.also_public_programs & public for h in hooks):
            caveat += (
                " The exception is a state law whose summary says it reaches "
                "Medicaid managed care."
            )
    elif self_insured is True:
        caveat = (
            "Note: this appears to be a self-insured (ERISA) employer plan. "
            "State insurance mandates and Medicare/Medicaid/Marketplace-specific "
            "federal prior-authorization rules generally do not bind it, so only "
            "the broadly applicable federal protections above are listed; rely on "
            "those and on the plan's own terms, and confirm the plan's specific "
            "obligations."
        )
    else:
        caveat = (
            "Note: the state laws listed above generally apply to fully-insured "
            "plans; self-insured (ERISA) employer plans are typically exempt, so "
            "confirm the plan type before relying on a state mandate."
        )
        if not keys and self_insured is None:
            # No plan-type evidence at all: 147.136 binds group health plans
            # (non-federal governmental plans included; self-insured ones use
            # the federal process under (d)(4)) and health insurers, not
            # Medicare, Medicaid or VA, so the external review claim waits on
            # the letter.
            caveat += (
                " The plan type is not known: the ACA appeal and external "
                "review rules apply to private health plans and insurers and "
                "to state or local government employer plans, not Medicare, "
                "Medicaid or VA coverage, which have their own appeal rights, "
                "so claim them only if the denial letter shows a private plan "
                "or a state or local government employer plan."
            )

    header = (
        "REGULATORY CONTEXT: The following federal and state laws MAY support "
        "this appeal depending on the plan type and the specific service. Cite "
        "them BY NAME only where they actually apply to this denial. Do not "
        "assert applicability you cannot support, and do not invent statute "
        "section numbers, dates, or quotations beyond what is provided here. "
        + _KEEP_DENIAL_BASIS
    )
    return f"{header}\n{bullet_lines}\n{caveat}"


# ---------------------------------------------------------------------------
# Which appeal law governs the plan, from what intake collected.
#
# Intake asks "How do you get your insurance?" (PlanSource) and knows when the
# carrier is a TPA for self-funded employer plans, and the denial text can
# match the ERISA regulator. None of that used to reach the prompt, so a letter
# cited ERISA or the ACA only when a clinical template or a state hook happened
# to fire. This block names the governing law, says which law does NOT apply,
# and invites the model to cite the applicable one where it helps (Melanie,
# 2026-09-07: encourage, not order). Every citation here is a real statute or
# rule cited by name and section; nothing is quoted.
# ---------------------------------------------------------------------------

PLAN_LAW_HEADER = "APPLICABLE APPEAL LAW"

_ERISA_TEXT = (
    "This looks like a private employer or union plan, so ERISA governs the "
    "appeal (ERISA section 503, 29 U.S.C. § 1133, and the claims-procedure "
    "rule at 29 C.F.R. § 2560.503-1). The plan must give the specific reasons "
    "for the denial and the plan provisions it relied on, must provide on "
    "request the internal rule or clinical criteria it applied and identify "
    "any medical expert it consulted, and must give a full and fair review by "
    "someone who did not make the original decision. For "
    + _EXTERNAL_REVIEW_SCOPE
    + ", {who} is also owed an independent external review (45 C.F.R. § "
    "147.136, applied to group plans by 29 C.F.R. § 2590.715-2719); "
    + _GRANDFATHERED_REVIEW
    + ", and a denial for ineligibility is not covered. ERISA does not apply "
    "to government or church employer plans (29 U.S.C. § 1003(b))."
)
_TPA_ONLY_FACTS = (
    "The carrier administers self-funded employer plans as a third-party "
    "administrator, so this is most likely a self-funded plan. If the "
    "employer is a private company or a union, ERISA governs the appeal "
    "(ERISA section 503, 29 U.S.C. § 1133, and 29 C.F.R. § 2560.503-1: the "
    "specific reasons, the criteria relied on, and a full and fair review). "
    "If the employer is a government or a church, ERISA does not apply "
    "(29 U.S.C. § 1003(b)); the plan's own appeal terms apply, and for a "
    "non-grandfathered plan the ACA internal appeal and external review rules "
    "(45 C.F.R. § 147.136) as well."
)
_OTHER_GROUP_FACTS = (
    "This is group coverage that is not clearly an employer or union plan. If "
    "a private employer or union sponsors it, ERISA governs (29 C.F.R. § "
    "2560.503-1); a government or church employer's plan is exempt "
    "(29 U.S.C. § 1003(b)); and if it is an association or membership plan, "
    "ERISA may not apply, and for non-grandfathered coverage the ACA internal "
    "appeal and external review rules (45 C.F.R. § 147.136) apply along with "
    "state insurance law."
)
_ACA_MARKETPLACE_TEXT = (
    "This is marketplace (Affordable Care Act) coverage. If it is an "
    "individual plan bought on the marketplace, ERISA does not apply; the "
    "plan owes an internal appeal and, for "
    + _EXTERNAL_REVIEW_SCOPE
    + ", an independent external review under the "
    "ACA (45 C.F.R. § 147.136), and it must cover the ten essential health "
    "benefit categories (42 U.S.C. § 18022){say_so}. If it is small employer "
    "(SHOP) coverage, it is an "
    "employer plan: ERISA governs it when a private employer sponsors it "
    "(29 C.F.R. § 2560.503-1), and a government or church employer's plan "
    "is exempt (29 U.S.C. § 1003(b))."
)
_GOVERNMENT_EMPLOYER = (
    "This is a state or local government employer plan, so ERISA does not "
    "apply (29 U.S.C. § 1003(b)(1)). A non-grandfathered plan still owes the "
    "ACA internal appeal and, for "
    + _EXTERNAL_REVIEW_SCOPE
    + ", an independent external review (45 C.F.R. § 147.136; "
    + _GRANDFATHERED_REVIEW
    + "), and state insurance law may apply if the plan is fully insured."
)
_FEDERAL_EMPLOYER = (
    "This is a federal employee (FEHB) plan under 5 U.S.C. chapter 89, so "
    "ERISA does not apply. A disputed claim goes first to the carrier for "
    "reconsideration and then to the Office of Personnel Management "
    "(5 C.F.R. § 890.105)."
)
_MEDICARE_ADVANTAGE_TEXT = (
    "This is a Medicare Advantage plan. Neither ERISA nor the ACA appeal rules "
    "apply. A denial of a medical service or item follows the Medicare "
    "Advantage organization determination and reconsideration process "
    "(42 C.F.R. Part 422, Subpart M), and the plan must itself forward an "
    "upheld denial to the independent review entity. A denial of a "
    "prescription drug under the plan's Part D benefit follows the Part D "
    "process instead (42 C.F.R. Part 423, Subpart M), where after the plan's "
    "redetermination {who} must ask the independent review entity for "
    "reconsideration themselves."
)
_MEDICARE = (
    "This is Original Medicare. Neither ERISA nor the ACA appeal rules apply. "
    "A claim denial follows the Medicare redetermination and reconsideration "
    "process (42 C.F.R. Part 405, Subpart I); a prescription drug denial "
    "under a Part D plan follows the Part D process (42 C.F.R. Part 423, "
    "Subpart M)."
)
_MEDICAID_TEXT = (
    "This is a Medicaid plan. Neither ERISA nor the ACA appeal rules apply; a "
    "managed care plan owes an internal appeal (42 C.F.R. Part 438, Subpart "
    "F) and {who} has the right to a state fair hearing (42 C.F.R. "
    "Part 431, Subpart E)."
)
_VA_FACTS = (
    "This is Veterans Affairs coverage. Neither ERISA nor the ACA appeal "
    "rules apply. VA has its own processes: a clinical appeal for a decision "
    "about treatment, and a benefits decision review for a claim such as "
    "reimbursement of care outside VA."
)
_UNKNOWN_TEXT = (
    "We do not know how {who} gets this coverage. If the denial letter "
    "or the plan documents show it is a private employer or union plan, "
    "ERISA's claims-procedure rule (29 C.F.R. § 2560.503-1) most likely "
    "applies; if they show it is a marketplace plan or other non-grandfathered "
    "individual coverage, the ACA internal appeal and external review rules "
    "(45 C.F.R. § 147.136) apply, with external review for "
    + _EXTERNAL_REVIEW_SCOPE
    + "."
)
_TWO_SOURCES_FACT = "More than one coverage source was given."
_INVITATION = (
    "If citing the applicable law strengthens this appeal (for example to "
    "demand the clinical criteria the plan relied on, or, only where the "
    "paragraph above says the plan owes one, to insist on an independent "
    "external review), cite it by name and section exactly as given here; a "
    "reviewer takes a "
    "letter more seriously when it names the rule the plan must follow. Cite "
    "it only where it applies and where it helps the argument. Never cite a "
    "law that does not govern this plan, and do not invent section numbers, "
    "deadlines, quotations, or case names beyond what is listed here. "
    + _KEEP_DENIAL_BASIS
)

_LETTER_CONFLICT_FACT = (
    "The denial letter mentions ERISA appeal rights, but the coverage source "
    "given is one that ERISA does not govern."
)

# (marker in the lower-cased plan source name, program). First match wins, so
# the more specific markers come first ("medicare advantage" before
# "medicare", "federal government" before "government").
_PLAN_SOURCE_PROGRAM: tuple[tuple[str, str], ...] = (
    ("medicare advantage", MEDICARE_ADVANTAGE),
    ("medicare", MEDICARE),
    ("medicaid", MEDICAID),
    ("veterans", VA),
    ("marketplace", MARKETPLACE),
    ("affordable care", MARKETPLACE),
    ("federal government", FEHB),
    ("government", GOVERNMENT),
    ("employer", ERISA),
    ("union", ERISA),
    ("other group", OTHER_GROUP),
)


@dataclass(frozen=True)
class _PlanLawWording:
    """One audience's words for the APPLICABLE APPEAL LAW paragraphs. The
    facts and citations are shared; only who is named and whether the
    letter-drafting instructions are added differ."""

    paragraphs: dict[str, str]
    tpa_only: str
    unknown: str
    two_sources: str
    letter_conflict: str


# The appeal prompt: a model drafting a letter for the patient.
_FOR_PROMPT = _PlanLawWording(
    paragraphs={
        ERISA: _ERISA_TEXT.format(who="the patient"),
        OTHER_GROUP: _OTHER_GROUP_FACTS
        + " Name ERISA only if the denial letter or the plan documents show a "
        "private employer or union sponsor.",
        MARKETPLACE: _ACA_MARKETPLACE_TEXT.format(
            say_so=", so if the service falls in one of them, say so"
        ),
        GOVERNMENT: _GOVERNMENT_EMPLOYER,
        FEHB: _FEDERAL_EMPLOYER,
        MEDICARE_ADVANTAGE: _MEDICARE_ADVANTAGE_TEXT.format(who="the patient"),
        MEDICARE: _MEDICARE,
        MEDICAID: _MEDICAID_TEXT.format(who="the patient"),
        VA: _VA_FACTS + " Argue the medical case and do not cite either law.",
    },
    tpa_only=_TPA_ONLY_FACTS
    + " Use whichever the denial letter or the plan documents support.",
    unknown=_UNKNOWN_TEXT.format(who="the patient")
    + " Name one of them only when the letter itself supports it; otherwise "
    "ask for the plan's internal appeal and, where the denial is one an "
    "independent external review covers (medical judgment, a rescission, or "
    "a surprise-billing dispute), an independent external review in plain "
    "words rather than naming a statute.",
    two_sources=_TWO_SOURCES_FACT + " Use the one the denial letter itself supports.",
    letter_conflict=_LETTER_CONFLICT_FACT
    + " Follow the letter only if the plan documents confirm a private "
    "employer or union plan; otherwise rely on the process described above "
    "and do not cite ERISA.",
)

# The public MCP server: an assistant explaining a plan's appeal law to the
# person themselves, so no drafting instructions and no "the patient".
_FOR_PERSON = _PlanLawWording(
    paragraphs={
        ERISA: _ERISA_TEXT.format(who="the person"),
        OTHER_GROUP: _OTHER_GROUP_FACTS,
        MARKETPLACE: _ACA_MARKETPLACE_TEXT.format(say_so=""),
        GOVERNMENT: _GOVERNMENT_EMPLOYER,
        FEHB: _FEDERAL_EMPLOYER,
        MEDICARE_ADVANTAGE: _MEDICARE_ADVANTAGE_TEXT.format(who="the person"),
        MEDICARE: _MEDICARE,
        MEDICAID: _MEDICAID_TEXT.format(who="the person"),
        VA: _VA_FACTS,
    },
    tpa_only=_TPA_ONLY_FACTS
    + " The denial letter or the plan documents show which applies.",
    unknown=_UNKNOWN_TEXT.format(who="the person")
    + " The denial letter or the plan documents show which one applies.",
    two_sources=_TWO_SOURCES_FACT
    + " The denial letter shows which plan made the decision, and that plan's "
    "rules apply.",
    letter_conflict=_LETTER_CONFLICT_FACT
    + " ERISA applies only if the plan documents confirm a private employer "
    "or union plan; otherwise the process described above applies.",
)

_PROGRAM_ORDER: tuple[str, ...] = (MEDICARE_ADVANTAGE, MEDICARE, MEDICAID, VA, FEHB)
PROGRAM_LABELS: dict[str, str] = {
    MEDICARE_ADVANTAGE: "Medicare Advantage",
    MEDICARE: "Original Medicare",
    MEDICAID: "Medicaid",
    VA: "Veterans Affairs",
    FEHB: "federal employee (FEHB)",
}


def _program_for_plan_source(name: str) -> Optional[str]:
    label = re.sub(r"\s+", " ", (name or "").strip().lower())
    if not label:
        return None
    for marker, program in _PLAN_SOURCE_PROGRAM:
        if marker in label:
            return program
    return None  # "Other", "Don't know": nothing to say


def classify_plan(
    plan_sources: Iterable[str],
    is_tpa: bool = False,
    regulator_alt_name: Optional[str] = None,
) -> tuple[str, ...]:
    """Program keys for this denial, in the order the signals were given:
    the plan sources' programs first, then TPA, then ERISA_LETTER. Empty when
    nothing is known."""
    programs: list[str] = []
    for name in plan_sources:
        program = _program_for_plan_source(name)
        if program is not None and program not in programs:
            programs.append(program)
    if is_tpa:
        programs.append(TPA)
    if (regulator_alt_name or "").strip().upper() == "ERISA":
        programs.append(ERISA_LETTER)
    return tuple(programs)


def get_plan_law_context(
    plan_sources: Iterable[str],
    is_tpa: bool = False,
    regulator_alt_name: Optional[str] = None,
) -> str:
    """Return the APPLICABLE APPEAL LAW block for the appeal prompt.

    ``plan_sources`` are the PlanSource names the person picked at intake;
    ``is_tpa`` says the carrier administers self-funded employer plans; and
    ``regulator_alt_name`` is "ERISA" when the denial text matched the ERISA
    regulator. Always returns a block: an unknown plan gets the hedged
    paragraph, so the model is never left to guess in silence.
    """
    body = "\n".join(
        plan_law_paragraphs(
            plan_sources, is_tpa=is_tpa, regulator_alt_name=regulator_alt_name
        )
    )
    return f"{PLAN_LAW_HEADER}: {body}\n{_INVITATION}"


def plan_law_paragraphs(
    plan_sources: Iterable[str],
    is_tpa: bool = False,
    regulator_alt_name: Optional[str] = None,
    for_person: bool = False,
) -> list[str]:
    """The paragraphs of the APPLICABLE APPEAL LAW block, without its header
    or the closing invitation to cite. Never empty. ``for_person`` gives the
    public MCP server's version: the same facts and citations, worded for the
    person rather than as instructions for drafting a letter."""
    wording = _FOR_PERSON if for_person else _FOR_PROMPT
    programs = classify_plan(
        plan_sources, is_tpa=is_tpa, regulator_alt_name=regulator_alt_name
    )
    sources = [k for k in programs if k in wording.paragraphs]
    paragraphs: list[str] = []
    conflict: Optional[str] = None
    # The denial letter naming ERISA rights is the strongest signal we have,
    # except against coverage ERISA cannot govern: there the source wins and
    # the conflict is named (review).
    if ERISA_LETTER in programs:
        if any(k in EXCLUSIVE_OF_ERISA for k in sources):
            conflict = wording.letter_conflict
        elif ERISA not in sources:
            paragraphs.append(wording.paragraphs[ERISA])
    for k in sources:
        if wording.paragraphs[k] not in paragraphs:
            paragraphs.append(wording.paragraphs[k])
    # A TPA administers self-funded plans, and a self-funded plan can belong
    # to a city as easily as to a company, so the flag alone does not make it
    # ERISA (review). With a plan source, the source decides; without one,
    # the hedged self-funded paragraph.
    if TPA in programs and not paragraphs:
        paragraphs.append(wording.tpa_only)
    if not paragraphs:
        paragraphs.append(wording.unknown)
    elif len(paragraphs) > 1:
        paragraphs.append(wording.two_sources)
    if conflict is not None:
        paragraphs.append(conflict)
    return paragraphs


# ---------------------------------------------------------------------------
# Emergency care and surprise billing, chosen by what the denial is about.
#
# The hooks above are keyed off the state. These are federal rules keyed off
# the facts of the denial instead: emergency care, an air ambulance, or an
# out-of-network clinician at an in-network facility. Like the plan-law
# block, the selection is by category (the rule applies to this kind of care
# under this kind of plan), never by matching words against document titles.
# Every entry cites the current section by number, checked against eCFR; the
# pre-2022 emergency rule in 45 C.F.R. 147.138(b) only governs plan years that
# began before January 1, 2022, so it is not used.
# ---------------------------------------------------------------------------

EMERGENCY_CARE = "emergency_care"
AIR_AMBULANCE = "air_ambulance"
OUT_OF_NETWORK_AT_IN_NETWORK_FACILITY = "out_of_network_at_in_network_facility"

# HCPCS Level II air ambulance codes: rotary-wing and fixed-wing base rates
# and their mileage. CMS-owned codes, not CPT.
AIR_AMBULANCE_CODES = frozenset({"A0430", "A0431", "A0435", "A0436"})
# CPT emergency department visit codes.
EMERGENCY_DEPARTMENT_CODES = frozenset({"99281", "99282", "99283", "99284", "99285"})

_EMERGENCY_RE = re.compile(
    r"\bemergency (?:room|department|services?|care|treatment|visit|admission|"
    r"surgery|claim)\b|\b(?:ER|ED) (?:visit|services?|admission|claim|bill)\b",
    re.I,
)
_AIR_AMBULANCE_RE = re.compile(
    r"\bair ambulance\b|\bair medical (?:transport|services?)\b|"
    r"\b(?:helicopter|rotary[- ]wing|fixed[- ]wing) (?:ambulance|transport)\b|"
    r"\bmedevac\b|\blife ?flight\b",
    re.I,
)
_OUT_OF_NETWORK_RE = re.compile(
    r"\bout[- ]of[- ]network\b|\bnon[- ]?participating\b|\bnon[- ]?network\b|"
    r"\bnon[- ]?contracted\b",
    re.I,
)
# Never matches inside "non-participating" or "non-contracted"; "in-network"
# cannot occur inside "out-of-network".
_IN_NETWORK_FACILITY_RE = re.compile(
    r"\b(?:in[- ]network|(?<![-\w])(?<!non )participating|"
    r"(?<![-\w])(?<!non )contracted) "
    r"(?:hospital|facility|surgery center|surgical center|"
    r"ambulatory surgical center)\b",
    re.I,
)

# The term itself negated, and only then. Before it: "no", "not", "never" or
# "without" right in front, an article allowed ("no ER visit", "not an air
# ambulance"); "did not involve" or "did not receive" in front ("the claim
# did not involve an air ambulance"); or "non-" fixed to it ("non-emergency
# services"). After it: the care said not to have happened, directly after the
# term with no other words between ("an ER visit did not occur", "air
# ambulance was not used", "in-network hospital was not involved"). A
# negation that belongs to another phrase does not count, so "no prior
# authorization for emergency services" and "emergency services: prior
# authorization was not provided" still name emergency services, and a
# non-emergency air ambulance is still an air ambulance.
_NEGATED_BEFORE_RE = re.compile(
    r"(?:\b(?:no|not|never|without)\s+(?:(?:an?|the|any)\s+)?|"
    r"\b(?:did not|didn't|does not|doesn't|never) (?:involve|involved|receive|"
    r"received)\s+(?:(?:an?|the|any)\s+)?|\bnon[- ]?)$",
    re.I,
)
_NEGATED_AFTER_RE = re.compile(
    r"^\s+(?:was|were|is|are|did|does|has|had)\s+(?:not|never)\s+"
    r"(?:be(?:en)?\s+)?(?:occur|occurred|happen|happened|used|involved|provided|"
    r"furnished|performed|take place|taken place|given)\b|"
    r"^\s+(?:wasn't|weren't|didn't|never)\s+"
    r"(?:occur|occurred|happen|happened|used|involved|provided|furnished|"
    r"performed|take place|given)\b",
    re.I,
)
# Words that tie a mention to this person's claim when they appear within
# CLAIM_WINDOW_WORDS words of it in the same sentence.
_CLAIM_WORD_RE = re.compile(
    r"\b(?:denied|deny|denies|denial|claims?|billed|bill|bills|charged|charges?)\b",
    re.I,
)
CLAIM_WINDOW_WORDS = 12
# How close the out-of-network phrase and the participating facility phrase
# must be, in words between them, for the facility case.
FACILITY_PAIR_WINDOW_WORDS = 8
# A sentence ends at ".", "!" or "?" followed by a space and a capital letter,
# or at the end of the text, except after these abbreviations, so "Dr. Smith"
# or "the U.S. Code" never ends one.
_SENTENCE_END_RE = re.compile(r"[.!?](?=\s+[A-Z])")
_ABBREVIATIONS = frozenset(
    {"dr.", "u.s.", "st.", "inc.", "e.g.", "i.e.", "no.", "mr.", "ms.", "mrs."}
)


def _normalize(text: str) -> str:
    """Collapse runs of whitespace, newlines included, so a term broken
    across a line still matches."""
    return re.sub(r"\s+", " ", text).strip()


def _sentence_spans(text: str) -> list[tuple[int, int]]:
    """Start and end offsets of each sentence in ``text``."""
    spans: list[tuple[int, int]] = []
    start = 0
    for m in _SENTENCE_END_RE.finditer(text):
        words = text[start : m.end()].split()
        if words and words[-1].lower() in _ABBREVIATIONS:
            continue
        spans.append((start, m.end()))
        start = m.end()
    spans.append((start, len(text)))
    return spans


def _sentence_of(spans: list[tuple[int, int]], pos: int) -> tuple[int, int]:
    return next(((a, b) for a, b in spans if a <= pos < b), (0, 0))


def _negated(text: str, m: re.Match[str]) -> bool:
    before = text[max(0, m.start() - 40) : m.start()]
    after = text[m.end() : m.end() + 80]
    return bool(_NEGATED_BEFORE_RE.search(before) or _NEGATED_AFTER_RE.search(after))


def _mentions(pattern: re.Pattern[str], text: str) -> list[re.Match[str]]:
    """The mentions of ``pattern`` in ``text`` whose term is not negated."""
    return [m for m in pattern.finditer(text) if not _negated(text, m)]


def _words_between(text: str, a: re.Match[str], b: re.Match[str]) -> int:
    first, second = (a, b) if a.start() <= b.start() else (b, a)
    return len(text[first.end() : second.start()].split())


def _claim_word_near(
    text: str, spans: list[tuple[int, int]], start: int, end: int
) -> bool:
    """Whether a claim word sits within CLAIM_WINDOW_WORDS words of the span
    [start, end), without crossing the sentence it is in."""
    s_start, s_end = _sentence_of(spans, start)
    left = text[s_start:start].split()[-CLAIM_WINDOW_WORDS:]
    right = text[end:s_end].split()[:CLAIM_WINDOW_WORDS]
    return bool(_CLAIM_WORD_RE.search(" ".join(left + [text[start:end]] + right)))


def _in_claim_context(pattern: re.Pattern[str], text: str) -> bool:
    """Whether the denial text mentions the care, not negated, within
    CLAIM_WINDOW_WORDS words of a claim word (denied, denial, claim, billed,
    charged) in the same sentence. A line with no claim word, such as "your
    plan covers air ambulance services", or a policy sentence after the
    sentence that names the claim, does not count; the model's "Cite only
    if" gate covers the cases this simple rule misjudges.
    """
    spans = _sentence_spans(text)
    return any(
        _claim_word_near(text, spans, m.start(), m.end())
        for m in _mentions(pattern, text)
    )


def _facility_case(text: str, need_claim_word: bool) -> bool:
    """An out-of-network phrase and a participating facility phrase within
    FACILITY_PAIR_WINDOW_WORDS words of each other, both affirmed, and, in
    the denial text, a claim word near them in the same sentence."""
    spans = _sentence_spans(text)
    for o in _mentions(_OUT_OF_NETWORK_RE, text):
        for f in _mentions(_IN_NETWORK_FACILITY_RE, text):
            if _words_between(text, o, f) > FACILITY_PAIR_WINDOW_WORDS:
                continue
            if _sentence_of(spans, o.start()) != _sentence_of(spans, f.start()):
                continue
            start, end = min(o.start(), f.start()), max(o.end(), f.end())
            if not need_claim_word or _claim_word_near(text, spans, start, end):
                return True
    return False


def surprise_billing_facts(
    denial_text: Optional[str] = None,
    procedure: Optional[str] = None,
    diagnosis: Optional[str] = None,
    codes: Iterable[str] = (),
) -> frozenset[str]:
    """Which of the emergency and surprise-billing situations the denial is
    about: EMERGENCY_CARE, AIR_AMBULANCE, OUT_OF_NETWORK_AT_IN_NETWORK_FACILITY.

    In order: a billing code, or the procedure (the service denied) naming
    the care; otherwise the denial text naming it near a claim word in the
    same sentence. The facility case needs an out-of-network phrase and a
    participating facility phrase within FACILITY_PAIR_WINDOW_WORDS words of
    each other, in the procedure, or in the denial text with a claim word
    near them in the same sentence. A mention whose term is negated
    never counts. This only decides whether the block is offered: it says
    the rules MAY apply, and each rule's "Cite only if" line tells the model
    when not to cite it. The diagnosis is not read, since it does not say
    where care was given.
    """
    del diagnosis  # accepted for a uniform call shape; see the docstring
    service = _normalize(procedure or "")
    letter = _normalize(denial_text or "")
    code_set = {c.strip().upper() for c in codes if c}
    facts: set[str] = set()
    if (
        code_set & AIR_AMBULANCE_CODES
        or _mentions(_AIR_AMBULANCE_RE, service)
        or _in_claim_context(_AIR_AMBULANCE_RE, letter)
    ):
        facts.add(AIR_AMBULANCE)
    if (
        code_set & EMERGENCY_DEPARTMENT_CODES
        or _mentions(_EMERGENCY_RE, service)
        or _in_claim_context(_EMERGENCY_RE, letter)
    ):
        facts.add(EMERGENCY_CARE)
    if _facility_case(service, need_claim_word=False) or _facility_case(
        letter, need_claim_word=True
    ):
        facts.add(OUT_OF_NETWORK_AT_IN_NETWORK_FACILITY)
    return frozenset(facts)


@dataclass(frozen=True)
class SurpriseBillingRule:
    """One federal rule for a kind of care, with the plans it reaches.

    ``summary`` is what the rule requires, worded so a letter can use it: it
    never offers the plan a way out. ``cite_when`` is for the model only:
    when the rule fits and when it does not, so its limits are applied
    rather than written into the letter.
    """

    fact: str  # the surprise_billing_facts() value that triggers it
    name: str
    summary: str
    cite_when: str
    effective: str
    # Which coverage the rule reaches, in words, rendered with the rule so
    # the letter (and the person) can see whether it fits their plan.
    reaches: str
    source_url: str  # documentation only; not rendered into the prompt
    # Whether the rule reaches the plans the No Surprises Act covers: group
    # health plans (employer plans, self-funded ones included, and state and
    # local government plans, which the PHS Act counts as non-federal
    # governmental plans) and individual coverage. FEHB plans are reached
    # through 5 U.S.C. 8902(p), which applies PHS Act 2799A-1, 2799A-2 and
    # 2799A-7 and the provider rules in 2799B to FEHB enrollees; those are
    # listed in public_programs. It does not reach Medicare, Medicaid or VA
    # care, which have their own emergency rules below where they exist.
    nsa_plans: bool
    public_programs: frozenset[str] = frozenset()
    # The Labor regulation and the tax code section for the rule, which are
    # what an employer plan answers to under ERISA and the tax code. The tax
    # code is cited by statute: Treasury's version is a 2021 temporary
    # regulation whose current status is unsettled. Rendered for an employer,
    # TPA or unknown plan, since the model may not add sections of its own.
    employer_plan_sections: str = ""


_NSA_REACHES = (
    "employer plans (including self-funded ones), individual plans including "
    "marketplace plans, state and local government plans, and FEHB plans; not "
    "short-term limited-duration insurance, excepted benefits, or account-based "
    "plans such as HRAs, and not Original Medicare, Medicare Advantage, "
    "Medicaid or VA care"
)

_NO_OUT_OF_NETWORK_BENEFITS = (
    "A plan's lack of out-of-network benefits is not an exclusion of these " "services."
)

SURPRISE_BILLING_RULES: tuple[SurpriseBillingRule, ...] = (
    SurpriseBillingRule(
        fact=EMERGENCY_CARE,
        name=(
            "No Surprises Act emergency services rule (Public Health Service "
            "Act § 2799A-1(a); 45 C.F.R. § 149.110)"
        ),
        summary=(
            "Emergency services must be covered without prior authorization, "
            "whether or not the hospital or clinician is in network, with cost "
            "sharing no higher than in network and no administrative "
            "requirement stricter than for in-network emergency care. "
            f"{_NO_OUT_OF_NETWORK_BENEFITS} An emergency medical condition, "
            "including a mental health condition or substance use disorder, is "
            "one with acute symptoms severe enough (including severe pain) that "
            "a prudent layperson with an average knowledge of health and "
            "medicine could reasonably expect the absence of immediate medical "
            "attention to place the person's health (or a pregnant woman's or "
            "her unborn child's) in serious jeopardy, seriously impair bodily "
            "functions, or cause serious dysfunction of a bodily organ or part. "
            "The plan may not decide that solely from diagnosis codes."
        ),
        cite_when=(
            "the plan covers any emergency department services, as nearly all "
            "plans do, and the care was given in or through a hospital "
            "emergency department or an independent freestanding emergency "
            "department. Emergency services is a defined term: the screening "
            "exam in that emergency department and the treatment there needed "
            "to stabilize the person, and also covered care from out-of-network "
            "providers after stabilization during the same visit, unless the "
            "provider met the notice-and-consent conditions of 45 C.F.R. "
            "149.410(b). Care given only during ground ambulance transport is "
            "not emergency services under this rule. The rule leaves "
            "only these other plan terms in place: an exclusion or coordination "
            "of benefits that is not inconsistent with emergency coverage, an "
            "affiliation or waiting period, and normal cost sharing. A missing "
            "prior authorization or a lack of out-of-network benefits is never a "
            "reason not to cite it."
        ),
        effective="plan years beginning on or after January 1, 2022",
        reaches=_NSA_REACHES,
        source_url="https://www.ecfr.gov/current/title-45/section-149.110",
        nsa_plans=True,
        public_programs=frozenset({FEHB}),
        employer_plan_sections="29 C.F.R. § 2590.716-4 and 26 U.S.C. § 9816(a)",
    ),
    SurpriseBillingRule(
        fact=EMERGENCY_CARE,
        name="Medicare Advantage emergency services rule (42 C.F.R. § 422.113(b))",
        summary=(
            "A Medicare Advantage plan is financially responsible for "
            "emergency services whether they were obtained inside or outside "
            "the plan's network and whether or not there was prior "
            "authorization, judged by the prudent layperson definition of an "
            "emergency medical condition regardless of the final diagnosis."
        ),
        cite_when="the denial is from a Medicare Advantage plan.",
        effective="in force",
        reaches="Medicare Advantage plans only",
        source_url="https://www.ecfr.gov/current/title-42/section-422.113",
        nsa_plans=False,
        public_programs=frozenset({MEDICARE_ADVANTAGE}),
    ),
    SurpriseBillingRule(
        fact=EMERGENCY_CARE,
        name="Medicaid managed care emergency services rule (42 C.F.R. § 438.114)",
        summary=(
            "A Medicaid managed care plan must cover and pay for emergency "
            "services whether or not the provider has a contract with the plan, "
            "may not deny payment when the enrollee had an emergency medical "
            "condition under the prudent layperson definition, and may not limit "
            "what counts as an emergency by lists of diagnoses or symptoms."
        ),
        cite_when="the denial is from a Medicaid managed care plan.",
        effective="in force",
        reaches="Medicaid managed care plans only",
        source_url="https://www.ecfr.gov/current/title-42/section-438.114",
        nsa_plans=False,
        public_programs=frozenset({MEDICAID}),
    ),
    SurpriseBillingRule(
        fact=AIR_AMBULANCE,
        name=(
            "No Surprises Act air ambulance rule (Public Health Service Act "
            "§ 2799A-2; 45 C.F.R. § 149.130)"
        ),
        summary=(
            "Cost sharing for an out-of-network air ambulance must be the same "
            "as for an in-network one, and counts toward the in-network "
            f"deductible and out-of-pocket maximum. {_NO_OUT_OF_NETWORK_BENEFITS}"
        ),
        cite_when=(
            "the plan covers air ambulance services at all, in network or out. "
            "It sets cost sharing for covered transport; it does not override "
            "the plan's own decision on whether the transport was medically "
            "necessary, so if that is the reason for the denial, argue necessity "
            "and use this rule only for the cost sharing. It does not apply to "
            "ground ambulances."
        ),
        effective="plan years beginning on or after January 1, 2022",
        reaches=_NSA_REACHES,
        source_url="https://www.ecfr.gov/current/title-45/section-149.130",
        nsa_plans=True,
        public_programs=frozenset({FEHB}),
        employer_plan_sections="29 C.F.R. § 2590.717-1 and 26 U.S.C. § 9817",
    ),
    SurpriseBillingRule(
        fact=OUT_OF_NETWORK_AT_IN_NETWORK_FACILITY,
        name=(
            "No Surprises Act rule for out-of-network clinicians at participating "
            "facilities (Public Health Service Act § 2799A-1(b); 45 C.F.R. "
            "§ 149.120)"
        ),
        summary=(
            "Non-emergency care from an out-of-network clinician at a "
            "participating health care facility (a hospital, hospital outpatient "
            "department, critical access hospital or ambulatory surgical center) "
            "must be covered with cost sharing no higher than in network, unless "
            "the clinician satisfied the federal notice-and-consent criteria in "
            "45 C.F.R. § 149.420(c) through (i). Those criteria can never apply "
            "to ancillary services (emergency medicine, anesthesiology, "
            "pathology, radiology and neonatology; assistant surgeons, "
            "hospitalists and intensivists; and diagnostic services including "
            "radiology and laboratory services), to care no participating "
            "provider at the facility could furnish, or to unforeseen, urgent "
            "needs that arise during the visit (45 C.F.R. § 149.420(b)). "
            f"{_NO_OUT_OF_NETWORK_BENEFITS}"
        ),
        cite_when=(
            "the plan covers the service itself. Section 149.420 binds the "
            "clinician, not the plan: use it only for what makes consent valid, "
            "never as a rule the plan broke."
        ),
        effective="plan years beginning on or after January 1, 2022",
        reaches=_NSA_REACHES,
        source_url="https://www.ecfr.gov/current/title-45/section-149.120",
        nsa_plans=True,
        public_programs=frozenset({FEHB}),
        employer_plan_sections="29 C.F.R. § 2590.716-5 and 26 U.S.C. § 9816(b)",
    ),
)

SURPRISE_BILLING_HEADER = "EMERGENCY AND SURPRISE BILLING RULES"

# Plan sources the No Surprises Act reaches: employer, other group,
# marketplace and individual plans, and state or local government plans
# (non-federal governmental plans). Not all of them are private, so the
# caveats below say "private or state or local government plan". A TPA carrier
# or an ERISA mention in the letter also points to an employer plan, but next
# to a known public program neither is enough to say the denial came from one.
_NSA_PLAN_SOURCES = PRIVATE_COVERAGE
_EMPLOYER_SIGNALS = frozenset({ERISA, TPA, ERISA_LETTER})

_UNKNOWN_PLAN_CAVEAT = (
    "Note: the plan type is not known. The No Surprises Act rules above reach "
    "most employer, individual, and state and local government plans and FEHB "
    "plans, not short-term limited-duration plans, Original Medicare, Medicare "
    "Advantage, Medicaid or VA care, so cite one only if the plan is one it "
    "reaches."
)
_MORE_THAN_ONE_SOURCE_CAVEAT = (
    "Note: coverage from more than one source was given. The No Surprises Act "
    "rules apply only if the plan that denied this is a private or state or "
    "local government plan, or an FEHB plan; the program's own rule applies to "
    "the other coverage."
)


def applicable_surprise_billing_rules(
    facts: Iterable[str], programs: Iterable[str] = ()
) -> list[SurpriseBillingRule]:
    """The rules for the denial's facts that reach the plan.

    ``programs`` is classify_plan()'s result. With known public coverage and
    no plan source the No Surprises Act reaches, only the rules written for
    that program (FEHB's include the act's), so Original Medicare and VA get
    none and a TPA flag beside Medicaid does not bring in the act's rules.
    With no plan information, the act's rules, which the context block
    renders with an unknown-plan caveat.
    """
    fact_set = set(facts)
    keys = set(programs)
    public = keys & PUBLIC_PROGRAMS
    public_only = bool(public) and not keys & _NSA_PLAN_SOURCES
    rules: list[SurpriseBillingRule] = []
    for rule in SURPRISE_BILLING_RULES:
        if rule.fact not in fact_set:
            continue
        if public_only:
            if rule.public_programs & public:
                rules.append(rule)
        elif rule.nsa_plans or rule.public_programs & public:
            rules.append(rule)
    return rules


def _render_rule(rule: SurpriseBillingRule, employer_note: Optional[str]) -> str:
    line = f"- {rule.name} ({rule.effective}; reaches {rule.reaches}): {rule.summary}"
    if employer_note and rule.employer_plan_sections:
        line += (
            f" {employer_note}, the same rule is also at "
            f"{rule.employer_plan_sections}."
        )
    return f"{line}\n  Cite only if {rule.cite_when}"


def get_surprise_billing_citation_context(
    denial_text: Optional[str] = None,
    procedure: Optional[str] = None,
    diagnosis: Optional[str] = None,
    codes: Iterable[str] = (),
    programs: Iterable[str] = (),
) -> Optional[str]:
    """The emergency and surprise-billing block for the appeal prompt, or
    None when the denial is about none of those situations or no rule
    reaches the plan. Each rule names the coverage it reaches and when to
    cite it; with no plan information, or public and private coverage
    together, a caveat says so."""
    facts = surprise_billing_facts(denial_text, procedure, diagnosis, codes)
    if not facts:
        return None
    keys = set(programs)
    rules = applicable_surprise_billing_rules(facts, keys)
    if not rules:
        return None
    # FEHB is a public program the No Surprises Act does reach, so it counts
    # with the act's plans, not with the programs that have their own rules.
    public = keys & PUBLIC_PROGRAMS - {FEHB}
    nsa_sources = keys & (_NSA_PLAN_SOURCES | {FEHB})
    unknown = not keys & (_NSA_PLAN_SOURCES | _EMPLOYER_SIGNALS | PUBLIC_PROGRAMS)
    # The Labor regulation and the tax code section bind private employer
    # plans only: ERISA and the tax code leave out governmental plans and
    # FEHB. Beside a government or FEHB source the sections are offered only
    # conditionally.
    if unknown:
        employer_note: Optional[str] = "For an employer plan"
    elif keys & _EMPLOYER_SIGNALS and not keys & {GOVERNMENT, FEHB}:
        employer_note = "For an employer plan"
    elif keys & _EMPLOYER_SIGNALS:
        employer_note = "If your plan is a private employer plan"
    else:
        employer_note = None
    lines = "\n".join(_render_rule(r, employer_note) for r in rules)
    block = (
        f"{SURPRISE_BILLING_HEADER}: The denial appears to involve emergency "
        "care, an air ambulance, or an out-of-network clinician at a "
        "participating facility. These federal rules MAY apply. Each rule's "
        '"Cite only if" line is for you, not for the letter: cite a rule by '
        "name only when the facts of this denial and the plan fit it, and do "
        "not invent section numbers, dates, or quotations beyond what is "
        f"provided here.\n{lines}"
    )
    if unknown:
        block = f"{block}\n{_UNKNOWN_PLAN_CAVEAT}"
    elif public and nsa_sources and any(r.nsa_plans for r in rules):
        block = f"{block}\n{_MORE_THAN_ONE_SOURCE_CAVEAT}"
    return block
