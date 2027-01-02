"""What a letter can cite for the kinds of care we have built-in text for.

The denial-type forms (``forms/questions.py``) and the specialized templates
(``generate_appeal.py``) know a fixed list of cases: imaging, therapy, weight
loss drugs and so on. Who pays decides which law covers each one, so every case
here has three separate sets of rules:

* private plans: the ACA, parity and employer-plan rules, and the patient's
  state's own laws for insured plans (``state_service_laws``);
* Medicare: its own statute, regulations and national coverage determinations,
  with what Medicare Advantage adds;
* Medicaid: the federal rules, then the patient's own state's definition of
  medical necessity and, where the state publishes one, its policy on the
  service (``medicaid_state_policies``).

The appeal prompt carries only the sets that reach the patient's coverage
(``AppealGenerator._collect_service_coverage_context``). Like the
surprise-billing rules, each rule has a ``summary`` a letter can use and a
``cite_when`` line for the model alone. Each regulation was read in eCFR, and
each statute, NCD and agency FAQ at its own source, in January 2027.
``sources`` is for checking and is never rendered;
docs/updating-coverage-policies.md says how to recheck and change them.

Emergency department care and air ambulances have their own block
(``regulatory_citations.SURPRISE_BILLING_RULES``), so only ground ambulances
are here.
"""

import datetime
import re
from dataclasses import dataclass
from typing import Any, Iterable, Optional

from fighthealthinsurance.medicaid_api import _ABBR_TO_NAME, _EXPANSION_STATES
from fighthealthinsurance.medicaid_state_policies import (
    GENDER_AFFIRMING_CARE,
    GENETIC_TESTING,
    NECESSITY,
    STATE_MEDICAID_POLICIES,
    THERAPY,
    WEIGHT_LOSS_DRUGS,
)
from fighthealthinsurance.medical_code_extractor import collect_denial_text
from fighthealthinsurance.regulatory_citations import (
    FEHB,
    MEDICAID,
    MEDICARE,
    MEDICARE_ADVANTAGE,
    PRIVATE_COVERAGE,
    PUBLIC_PROGRAMS,
    _in_claim_context,
    _mentions,
    _normalize,
    self_insured_from,
)
from fighthealthinsurance.state_policies import StatePolicy, in_force
from fighthealthinsurance.state_service_laws import (
    BIOMARKER_TESTING,
    FERTILITY,
    GROUND_AMBULANCE,
    MID_YEAR_DRUG_CHANGE,
    STATE_SERVICE_LAWS,
    STEP_THERAPY,
)

# When a person last read every rule here against its sources. Move it forward
# only after doing that again: check_coverage_sources reports what changed since.
RULES_CHECKED = datetime.date(2027, 1, 2)

SERVICE_COVERAGE_HEADER = "COVERAGE RULES FOR THIS KIND OF CARE"

# A denial can touch several cases (a GLP-1 is also a drug). Three keeps the
# block to a few thousand characters.
MAX_CASES = 3

_ECFR = "https://www.ecfr.gov/current"
_USC = "https://www.law.cornell.edu/uscode/text"
_NCD = "https://www.cms.gov/medicare-coverage-database/view/ncd.aspx?ncdid="


@dataclass(frozen=True)
class CoverageRule:
    name: str
    summary: str  # a letter can use this
    cite_when: str  # for the model only
    sources: tuple[str, ...]  # for checking; never rendered
    # The coverage the rule reaches, when narrower than its section's.
    programs: frozenset[str] = frozenset()
    # The first and last day it applies, for a rule that has one.
    starts: Optional[datetime.date] = None
    ends: Optional[datetime.date] = None


@dataclass(frozen=True)
class ServiceCase:
    """One kind of care, with separate rules for each kind of coverage. Each
    ``*_note`` is for the model: what not to claim, and what to argue when no
    rule settles the denial."""

    key: str
    title: str
    pattern: re.Pattern[str]
    private: tuple[CoverageRule, ...]
    private_note: str
    medicare: tuple[CoverageRule, ...]
    medicare_note: str
    medicaid: tuple[CoverageRule, ...]
    medicaid_note: str
    # The medicaid_state_policies topic for the service, if states publish one.
    state_topic: Optional[str] = None
    # The state_service_laws topics for it: what insured private plans must do.
    private_topics: tuple[str, ...] = ()


def _re(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, re.IGNORECASE)


def _cfr(title: int, section: str) -> str:
    return f"{_ECFR}/title-{title}/section-{section}"


# ---------------------------------------------------------------------------
# Rules more than one case uses
# ---------------------------------------------------------------------------

_MA_CRITERIA = CoverageRule(
    name="Medicare Advantage basic benefit rule (42 C.F.R. § 422.101(b) and (c)(1))",
    summary=(
        "A Medicare Advantage plan must follow national and local coverage "
        "determinations and Traditional Medicare's coverage conditions, and may "
        "not deny a basic benefit using criteria found in neither those nor its "
        "own published criteria. Its own criteria are allowed only where "
        "Medicare's are not fully established."
    ),
    cite_when="the denial is from a Medicare Advantage plan, for a Part A or B benefit.",
    sources=(_cfr(42, "422.101"),),
    programs=frozenset({MEDICARE_ADVANTAGE}),
)

_MA_APPROVED = CoverageRule(
    name="Medicare Advantage prior approval rule (42 C.F.R. § 422.138(c))",
    summary=(
        "If a Medicare Advantage plan approved a covered service in advance or "
        "during treatment, it may not later deny it for lack of medical necessity, "
        "and may reopen the approval only for good cause or reliable evidence of "
        "fraud."
    ),
    cite_when="the record shows the plan approved this service first.",
    sources=(_cfr(42, "422.138"),),
    programs=frozenset({MEDICARE_ADVANTAGE}),
)

_MA_PREVENTIVE = CoverageRule(
    name="Medicare Advantage preventive cost-sharing rule (42 C.F.R. § 422.100(k))",
    summary=(
        "A Medicare Advantage plan may not charge a deductible, copayment or "
        "coinsurance for in-network Medicare-covered preventive services."
    ),
    cite_when=(
        "the denial is from a Medicare Advantage plan and the service is on "
        "Medicare's preventive list in 42 C.F.R. § 410.152(l)."
    ),
    sources=(_cfr(42, "422.100"), _cfr(42, "410.152")),
    programs=frozenset({MEDICARE_ADVANTAGE}),
)

_MEDICARE_TESTS = CoverageRule(
    name="Medicare diagnostic test rule (42 C.F.R. § 410.32(a))",
    summary=(
        "Medicare covers a diagnostic test ordered by the practitioner who is "
        "treating the patient for a specific medical problem and who uses the "
        "result in managing that problem."
    ),
    cite_when=(
        "the record shows the treating practitioner ordered the test and how the "
        "result will be used. The test must also be reasonable and necessary."
    ),
    sources=(_cfr(42, "410.32"),),
)

_MEDICAID_LAB_XRAY = CoverageRule(
    name="Medicaid laboratory and X-ray benefit (42 C.F.R. §§ 440.30 and 440.210(a)(1))",
    summary=(
        "Laboratory and radiology services ordered by a physician or other "
        "licensed practitioner are a required Medicaid benefit."
    ),
    cite_when=(
        "the denial treats the test as outside the benefit. The state may still "
        "require prior authorization and medical necessity."
    ),
    sources=(_cfr(42, "440.30"), _cfr(42, "440.210")),
)

_EHB_REHAB = CoverageRule(
    name=(
        "ACA rehabilitative and habilitative benefit (42 U.S.C. § 18022(b)(1)(G); "
        "45 C.F.R. § 156.115(a)(6))"
    ),
    summary=(
        "Individual and small-group plans must cover rehabilitative and "
        "habilitative services and devices. Limits on habilitative care may not be "
        "less favorable than limits on rehabilitative care, and one combined limit "
        "for both is not allowed."
    ),
    cite_when=(
        "the plan is a non-grandfathered individual, Marketplace or small-group "
        "insured plan. It does not reach self-funded or large employer plans, and "
        "it allows visit limits that match the state's benchmark plan, so do not "
        "say every limit is unlawful."
    ),
    sources=(f"{_USC}/42/18022", _cfr(45, "156.115")),
)

_PREVENTIVE_PRIVATE = CoverageRule(
    name=(
        "ACA preventive services rule (Public Health Service Act § 2713; 45 C.F.R. "
        "§ 147.130(a)(1); for an employer plan also 29 C.F.R. § 2590.715-2713)"
    ),
    summary=(
        "A plan must cover, with no copayment, coinsurance or deductible, services "
        "the U.S. Preventive Services Task Force rates A or B for the patient, "
        "vaccines on the CDC's routine schedules, and the women's and children's "
        "preventive care in federal (HRSA) guidelines."
    ),
    cite_when=(
        "a current recommendation fits this patient's age, sex and risk; name the "
        "recommendation only if the record shows it fits. It does not reach "
        "grandfathered plans, short-term plans or excepted benefits, and a plan may "
        "charge for an out-of-network provider unless it has no in-network one who "
        "can give the service (147.130(a)(3)). Vaccine schedules have changed "
        "recently, so do not state what the schedule says."
    ),
    sources=(_cfr(45, "147.130"), _cfr(29, "2590.715-2713")),
)

_EXPANSION_PREVENTIVE = CoverageRule(
    name=(
        "Medicaid expansion adults' preventive benefit (42 U.S.C. § 1396u-7(b)(5); "
        "42 C.F.R. § 440.347(a)(9); 45 C.F.R. § 156.115(a)(5))"
    ),
    summary=(
        "Adults covered through the ACA Medicaid expansion get a benefit package "
        "that must include the essential health benefits, and those include the "
        "preventive services in 45 C.F.R. § 147.130, such as services the U.S. "
        "Preventive Services Task Force rates A or B."
    ),
    cite_when=(
        "the record shows the patient is covered through the expansion (adults 19 "
        "to 64 who qualify by income alone). For other adults, covering Task Force "
        "A and B services is the state's choice (42 U.S.C. § 1396d(a)(13)(A))."
    ),
    sources=(f"{_USC}/42/1396u-7", _cfr(42, "440.347"), _cfr(45, "156.115")),
)

_MEDICAID_DRUGS = CoverageRule(
    name=(
        "Medicaid outpatient drug rule (42 U.S.C. § 1396r-8(d)(1), (d)(5) and "
        "(k)(6); for managed care 42 C.F.R. § 438.3(s)(1))"
    ),
    summary=(
        "Medicaid may restrict a covered outpatient drug used for an FDA-approved "
        "or compendium-supported purpose only in the ways the statute lists. It "
        "must answer a prior authorization request within 24 hours and provide at "
        "least a 72-hour supply in an emergency. A managed care plan must meet the "
        "same standards."
    ),
    cite_when=(
        "the use is FDA-approved or supported by a compendium. Prior "
        "authorization, preferred drug lists and the excludable drug classes in "
        "(d)(2), which include drugs used for weight loss, remain allowed."
    ),
    sources=(f"{_USC}/42/1396r-8", _cfr(42, "438.3")),
)

_WHCRA = CoverageRule(
    name=(
        "Women's Health and Cancer Rights Act (29 U.S.C. § 1185b; 42 U.S.C. "
        "§ 300gg-27)"
    ),
    summary=(
        "A plan that covers mastectomy must also cover, as the doctor and patient "
        "decide, all stages of breast reconstruction, surgery on the other breast "
        "for symmetry, prostheses, and treatment of complications, including "
        "lymphedema."
    ),
    cite_when="the care follows a mastectomy.",
    sources=(f"{_USC}/29/1185b",),
)

_NEWBORNS_STAY = CoverageRule(
    name=(
        "Newborns' and Mothers' Health Protection Act (29 U.S.C. § 1185; "
        "45 C.F.R. § 146.130)"
    ),
    summary=(
        "A group plan that covers a hospital stay for childbirth may not "
        "limit it to less than 48 hours after a vaginal delivery or 96 "
        "hours after a cesarean."
    ),
    cite_when="the stay was for childbirth.",
    sources=(f"{_USC}/29/1185", _cfr(45, "146.130")),
)

_MEDICAID_EQUIPMENT = CoverageRule(
    name="Medicaid equipment rule (42 C.F.R. § 440.70(b)(3))",
    summary=(
        "Medicaid must cover medical equipment and appliances suitable for "
        "any setting where normal life takes place. Coverage is not limited "
        "to what Medicare covers, a state may not have absolute exclusions, "
        "and it must have a process with reasonable and specific criteria "
        "to request an item that is not on its list."
    ),
    cite_when=(
        "the item was refused because it is not on a list, Medicare does "
        "not cover it, or the patient is not homebound. It covers medical "
        "equipment; prosthetics are a separate benefit that is optional for "
        "adults (440.120(c))."
    ),
    sources=(_cfr(42, "440.70"), _cfr(42, "440.120")),
)

_NO_FEDERAL_PRIVATE_MANDATE = (
    "No federal rule guarantees that a private plan covers this service. Argue "
    "from the plan's own terms and written criteria, the patient's record and the "
    "specialty's guidelines, and use the appeal rules given elsewhere to ask for "
    "the criteria applied. Medicare policies do not bind a private plan; one may be "
    "mentioned only as evidence of accepted practice."
)

# Shown with every Medicaid denial, whatever the service.
_MEDICAID_GENERAL: tuple[CoverageRule, ...] = (
    CoverageRule(
        name="Medicaid amount, duration and scope rule (42 C.F.R. § 440.230(b)-(d))",
        summary=(
            "Each covered service must be sufficient in amount, duration and scope "
            "to reasonably achieve its purpose, and a required service may not be "
            "arbitrarily denied or reduced solely because of the diagnosis, type of "
            "illness or condition."
        ),
        cite_when=(
            "the state covers the service and the denial limits it or turns on the "
            "diagnosis. Limits based on medical necessity or utilization control are "
            "allowed."
        ),
        sources=(_cfr(42, "440.230"),),
    ),
    CoverageRule(
        name="Medicaid rule for patients under 21, EPSDT (42 U.S.C. § 1396d(r)(5))",
        summary=(
            "For a patient under 21, Medicaid must provide the necessary care listed "
            "in 42 U.S.C. § 1396d(a) to correct or ameliorate a condition, whether or "
            "not the state plan covers it for adults."
        ),
        cite_when="the record shows the patient is under 21.",
        sources=(f"{_USC}/42/1396d",),
    ),
    CoverageRule(
        name=(
            "Medicaid rules on keeping care during an appeal (42 C.F.R. § 438.420 for "
            "managed care; § 431.230 for the state agency)"
        ),
        summary=(
            "When Medicaid ends, suspends or reduces care it had already approved, the "
            "patient can keep that care while the appeal is decided by asking in time."
        ),
        cite_when=(
            "the denial cuts care already approved. The request to a managed care plan "
            "must come within 10 days of its notice or before the change takes effect, "
            "whichever is later, and the approved period must not have ended; to the "
            "state agency, before the change takes effect. The patient may have to repay "
            "the cost if the appeal fails, so let the letter ask for it only if the "
            "patient wants that. It does not help with a first-time request."
        ),
        sources=(_cfr(42, "438.420"), _cfr(42, "431.230")),
    ),
)

# ---------------------------------------------------------------------------
# The cases, in the order a denial is matched: the narrower one first.
# ---------------------------------------------------------------------------

SERVICE_CASES: tuple[ServiceCase, ...] = (
    ServiceCase(
        key="prep",
        title="HIV pre-exposure prophylaxis (PrEP)",
        # "prep" alone is also bowel prep or meal prep, so case matters there.
        pattern=re.compile(
            r"\bPrEP\b|(?i:\bpre[- ]?exposure prophylaxis\b|\b(?:truvada|descovy|"
            r"apretude|cabotegravir|yeztugo|lenacapavir)\b)"
        ),
        private=(
            CoverageRule(
                name=(
                    "Federal FAQs on PrEP (FAQs About Affordable Care Act "
                    "Implementation Part 68, October 21, 2024, and Part 47, July 19, "
                    "2021; 45 C.F.R. § 147.130(a)(1)(i))"
                ),
                summary=(
                    "The U.S. Preventive Services Task Force rates PrEP A for people "
                    "at increased risk of HIV (August 22, 2023). For plan years "
                    "beginning on or after August 31, 2024, a plan must cover the "
                    "three formulations it names (Truvada or its generic, Descovy, "
                    "and the injection Apretude) and the recommended baseline and "
                    "monitoring services without cost sharing, and may not use "
                    "medical management to steer a patient from one formulation to "
                    "another."
                ),
                cite_when=(
                    "the patient takes or was prescribed PrEP. It does not reach "
                    "grandfathered plans. The FAQ predates lenacapavir (Yeztugo), so "
                    "do not say it names that drug. A plan may still prefer a generic "
                    "of the same formulation if it has an exception process."
                ),
                sources=(
                    "https://www.cms.gov/files/document/faqs-implementation-part-68.pdf",
                    "https://www.cms.gov/cciio/resources/fact-sheets-and-faqs/downloads/faqs-part-47.pdf",
                ),
            ),
        ),
        private_note="",
        medicare=(
            CoverageRule(
                name="Medicare National Coverage Determination 210.15, PrEP for HIV",
                summary=(
                    "Since September 30, 2024, Medicare Part B covers FDA-approved "
                    "antiretroviral PrEP drugs for people at increased risk of HIV, "
                    "up to eight counseling visits and eight HIV screening tests "
                    "every 12 months, and one hepatitis B screening. The patient's "
                    "own practitioner decides whether they are at increased risk. "
                    "Part B pays in full for it as an additional preventive service "
                    "(42 C.F.R. § 410.152(l)(11))."
                ),
                cite_when="the drug is used for prevention, not to treat HIV.",
                sources=(f"{_NCD}377", _cfr(42, "410.152")),
            ),
            _MA_PREVENTIVE,
        ),
        medicare_note="The ACA FAQs on PrEP bind private plans, not Medicare.",
        medicaid=(_EXPANSION_PREVENTIVE, _MEDICAID_DRUGS),
        medicaid_note="The ACA FAQs on PrEP are written for private plans.",
    ),
    ServiceCase(
        key="weight_loss_drugs",
        title="weight-management medication",
        pattern=_re(
            r"\b(?:wegovy|zepbound|saxenda|contrave|qsymia|foundayo)\b|"
            r"\banti[- ]?obesity\b|\bweight[- ]?(?:loss|management)\s+(?:drugs?|"
            r"medications?|agents?|injections?|pills?)\b|"
            r"\b(?:GLP[- ]?1|semaglutide|tirzepatide|liraglutide|ozempic|mounjaro)"
            r"\b[^.]{0,80}\b(?:weight|obes\w*)"
        ),
        private=(
            CoverageRule(
                name=(
                    "ACA drug exceptions process (45 C.F.R. § 156.122(c)) for a drug "
                    "left off the formulary"
                ),
                summary=(
                    "The plan must have a process to request a clinically appropriate "
                    "drug that is not on its formulary, decide within 72 hours (24 in "
                    "exigent circumstances), and offer review by an independent "
                    "organization if it refuses."
                ),
                cite_when=(
                    "the plan is a non-grandfathered individual, Marketplace or "
                    "small-group insured plan and the drug is missing from the "
                    "formulary. Do not rely on it where the plan excludes weight-loss "
                    "drugs as a category."
                ),
                sources=(_cfr(45, "156.122"),),
            ),
        ),
        private_note=(
            "No federal law requires a private plan to cover obesity drugs, and "
            "parity law does not cover obesity, so do not say either. Quote the "
            "exact exclusion the plan relied on and test it against this "
            "prescription: an exclusion for weight loss may not reach a drug "
            "prescribed for another FDA-approved use (Wegovy for cardiovascular risk "
            "reduction, Zepbound for obstructive sleep apnea), if the record shows "
            "that use."
        ),
        medicare=(
            CoverageRule(
                name=(
                    "Medicare Part D limit on weight-loss drugs (42 U.S.C. "
                    "§ 1395w-102(e)(2)(A) and § 1396r-8(d)(2)(A))"
                ),
                summary=(
                    "Part D leaves out drugs when used for weight loss. The limit "
                    "turns on the use, so the same drug prescribed for another "
                    "medically accepted indication, such as an FDA-approved "
                    "cardiovascular or sleep apnea indication, is not excluded by it."
                ),
                cite_when=(
                    "the record shows the drug was prescribed for such another use. "
                    "Never argue that Part D must cover a drug for weight loss alone."
                ),
                sources=(f"{_USC}/42/1395w-102", f"{_USC}/42/1396r-8"),
            ),
            CoverageRule(
                name="Medicare GLP-1 Bridge (CMS demonstration, July 1, 2026 to December 31, 2027)",
                summary=(
                    "The Bridge gives people with Part D access to certain GLP-1 drugs "
                    "for weight management, outside the Part D plan. A patient may "
                    "qualify with a BMI of 35 or more, of 30 or more with diastolic "
                    "heart failure, uncontrolled high blood pressure or stage 3a or "
                    "higher kidney disease, or of 27 or more with conditions such as "
                    "prediabetes or an earlier heart attack or stroke."
                ),
                cite_when=(
                    "the drug is for weight loss. CMS's central processor decides "
                    "Bridge requests, not the Part D plan, so present it as another "
                    "route the prescriber can use, not as a reason the plan must pay."
                ),
                starts=datetime.date(2026, 7, 1),
                ends=datetime.date(2027, 12, 31),
                sources=(
                    "https://www.cms.gov/medicare/coverage/prescription-drug-coverage/medicare-glp-1-bridge",
                    "https://www.medicare.gov/coverage/weight-loss-drugs",
                ),
            ),
        ),
        medicare_note="",
        medicaid=(
            CoverageRule(
                name=(
                    "Medicaid limit on weight-loss drugs (42 U.S.C. § 1396r-8(d)(2)(A))"
                ),
                summary=(
                    "A state may exclude drugs when used for weight loss. The option "
                    "turns on the use, so it does not by itself allow excluding the "
                    "same drug for another FDA-approved use."
                ),
                cite_when=(
                    "the record shows another FDA-approved use, such as cardiovascular "
                    "risk reduction, sleep apnea or type 2 diabetes."
                ),
                sources=(f"{_USC}/42/1396r-8",),
            ),
            _MEDICAID_DRUGS,
        ),
        medicaid_note=(
            "Covering these drugs for obesity is the state's choice and has changed "
            "often, so do not say federal law requires it for adults."
        ),
        state_topic=WEIGHT_LOSS_DRUGS,
    ),
    ServiceCase(
        key="gender_affirming_care",
        title="gender-affirming care",
        pattern=_re(
            r"\bgender[- ](?:affirm\w*|dysphoria|reassign\w*|confirm\w*|transition\w*)|"
            r"\btransgender\b|\bsex reassignment\b|\b(?:vaginoplasty|phalloplasty|"
            r"metoidioplasty)\b"
        ),
        private=(),
        private_note=(
            "No single federal rule settles coverage, and the courts and agencies are "
            "divided on Section 1557 and Title VII, so do not present either as "
            "settling it. Federal rules bar Marketplace, individual and small-group "
            "plans from counting this care as an essential health benefit for plan "
            "years from 2027 (45 C.F.R. § 156.115(d)), and the 2026 version was struck "
            "down in court, so do not argue it is one; a plan may still cover it. "
            "Argue from the plan's own terms, medical necessity for this patient and "
            "the standards of care the plan names, and for an insured plan any state "
            "law listed elsewhere in this prompt. If other patients get the same "
            "procedure covered for other diagnoses, ask the plan to explain the "
            "difference."
        ),
        medicare=(
            CoverageRule(
                name=(
                    "Medicare National Coverage Determination 140.9, Gender Dysphoria "
                    "and Gender Reassignment Surgery"
                ),
                summary=(
                    "Medicare has no national exclusion of this surgery. Coverage is "
                    "decided case by case by the local Medicare contractor on whether "
                    "it is reasonable and necessary for the patient."
                ),
                cite_when="the denial treats the surgery as never covered by Medicare.",
                sources=(f"{_NCD}368",),
            ),
            _MA_CRITERIA,
        ),
        medicare_note="The NCD does not promise coverage, so show necessity from the record.",
        medicaid=(
            CoverageRule(
                name=(
                    "Federal Medicaid limit for patients under 18 (42 C.F.R. "
                    "§§ 441.800 to 441.802, effective October 13, 2026)"
                ),
                summary=(
                    "For patients under 18, federal Medicaid funds may not pay for "
                    "the drugs and surgery the rule defines. It does not cover "
                    "patients 18 or older, mental health care, treatment of a "
                    "disorder of sexual development, or treatment of complications, "
                    "and it allows up to six months of tapering for patients already "
                    "on hormones on that date."
                ),
                cite_when=(
                    "the plan applied it to someone or something it does not cover, or "
                    "the tapering period applies. The rule is being challenged in "
                    "court; do not predict the outcome."
                ),
                sources=(
                    _cfr(42, "441.801"),
                    _cfr(42, "441.802"),
                ),
            ),
        ),
        medicaid_note="",
        state_topic=GENDER_AFFIRMING_CARE,
    ),
    ServiceCase(
        key="genetic_testing",
        title="genetic or biomarker testing",
        pattern=_re(
            r"\b(?:genetic|genomic|biomarker|molecular|pharmacogen\w*)\s+(?:test\w*|"
            r"panel|profil\w*|sequencing|screening|diagnostic\w*)|\bBRCA\d?\b|"
            r"\bnext[- ]generation sequencing\b|\bwhole (?:exome|genome)\b|"
            r"\bclonoSEQ\b|\bminimal residual disease\b|"
            r"\b(?:812\d\d|813\d\d|814\d\d|0037U|0022U)\b"
        ),
        private=(
            CoverageRule(
                name=(
                    "ACA preventive rule for BRCA (45 C.F.R. § 147.130(a)(1)(i); FAQs "
                    "About Affordable Care Act Implementation Part XII, Q6)"
                ),
                summary=(
                    "The Task Force rates BRCA risk assessment, genetic counseling "
                    "and, if indicated, testing B for women with a personal or family "
                    "history of breast, ovarian, tubal or peritoneal cancer or an "
                    "ancestry linked to BRCA1/2 mutations, and the federal FAQ says "
                    "this includes the test itself, without cost sharing."
                ),
                cite_when=(
                    "the test is BRCA1/2 and the record shows such a history and a "
                    "risk assessment or counseling. It does not cover tumor testing, "
                    "other gene panels, or grandfathered plans."
                ),
                sources=(
                    "https://www.uspreventiveservicestaskforce.org/uspstf/recommendation/brca-related-cancer-risk-assessment-genetic-counseling-and-genetic-testing",
                    "https://www.cms.gov/cciio/resources/fact-sheets-and-faqs/aca_implementation_faqs12",
                ),
            ),
        ),
        private_note=(
            "For other tests no federal law requires coverage. Many states require "
            "insured plans to cover biomarker testing backed by FDA labeling, "
            "guidelines or Medicare policy; ask the plan whether such a law applies "
            "and do not name one that is not listed here. Argue how the result will "
            "change this patient's treatment."
        ),
        medicare=(
            CoverageRule(
                name=(
                    "Medicare National Coverage Determination 90.2, Next Generation "
                    "Sequencing"
                ),
                summary=(
                    "Medicare covers next generation sequencing nationally for "
                    "recurrent, relapsed, refractory, metastatic, or advanced stage III "
                    "or IV cancer when the patient seeks further treatment, was not "
                    "already tested with the same test for the same cancer genetic "
                    "content, and the test is an FDA-approved or cleared companion "
                    "diagnostic ordered by the treating physician."
                ),
                cite_when=(
                    "the record meets each condition. For inherited-cancer or other "
                    "tests, the NCD has separate criteria or leaves it to the local "
                    "contractor."
                ),
                sources=(f"{_NCD}372",),
            ),
            _MEDICARE_TESTS,
            _MA_CRITERIA,
        ),
        medicare_note=(
            "Most genetic tests are decided by local coverage determinations; use one "
            "if it is provided."
        ),
        medicaid=(_MEDICAID_LAB_XRAY,),
        medicaid_note="",
        state_topic=GENETIC_TESTING,
        private_topics=(BIOMARKER_TESTING,),
    ),
    ServiceCase(
        key="clinical_trial",
        title="care in a clinical trial",
        pattern=_re(
            # Not a bare "clinical trial": denials often say a treatment is
            # unproven "outside a clinical trial".
            r"\bclinical trial (?:particip\w*|enrol\w*|routine|costs?|care|for)\b|"
            r"\b(?:enrol\w*|participa\w*|care|treatment) in (?:a|an|the|this) "
            r"(?:\w+ ){0,3}(?:trial|study)\b|"
            r"\broutine (?:patient |care )?costs?\b[^.]{0,40}\btrial"
        ),
        private=(
            CoverageRule(
                name="ACA clinical trial rule (42 U.S.C. § 300gg-8)",
                summary=(
                    "A plan may not deny a qualified patient the chance to join an "
                    "approved trial for cancer or another life-threatening condition, "
                    "and may not deny, limit or add conditions to coverage of the "
                    "routine care given with it. Routine care is what the plan covers "
                    "for a patient who is not in a trial."
                ),
                cite_when=(
                    "the record shows the trial, the condition and that the patient is "
                    "eligible. It does not cover the investigational item itself, care "
                    "given only to collect data, out-of-network care where the plan has "
                    "no such benefit, or grandfathered plans."
                ),
                sources=(f"{_USC}/42/300gg-8",),
            ),
        ),
        private_note=(
            "If the plan called routine care (scans, labs, visits, standard drugs) "
            "experimental because of the trial, separate it from the item under study."
        ),
        medicare=(
            CoverageRule(
                name=(
                    "Medicare National Coverage Determination 310.1, Routine Costs in "
                    "Clinical Trials"
                ),
                summary=(
                    "Medicare covers the routine costs of qualifying clinical trials, "
                    "and reasonable and necessary care for complications of any trial. "
                    "Trials funded by NIH, CDC, AHRQ, CMS, DOD or VA, and trials under "
                    "an FDA-reviewed investigational new drug application, qualify "
                    "automatically."
                ),
                cite_when=(
                    "the record shows the trial qualifies. It does not cover the "
                    "investigational item unless Medicare covers it outside the trial."
                ),
                sources=(f"{_NCD}1",),
            ),
        ),
        medicare_note="",
        medicaid=(
            CoverageRule(
                name=(
                    "Medicaid clinical trial benefit (42 U.S.C. § 1396d(a)(30) and (gg))"
                ),
                summary=(
                    "Medicaid must cover the routine patient costs of a qualifying trial "
                    "for a serious or life-threatening condition, including care needed "
                    "to give the item under study. It must decide within 72 hours, "
                    "wherever the trial's provider is and whether or not that provider "
                    "is in the network."
                ),
                cite_when=(
                    "the record shows the trial and the condition. It does not cover the "
                    "investigational item itself."
                ),
                sources=(f"{_USC}/42/1396d", f"{_USC}/42/1396a"),
            ),
        ),
        medicaid_note="",
    ),
    ServiceCase(
        key="fertility",
        title="fertility care",
        pattern=_re(
            r"\b(?:in)?fertility\b|\bIVF\b|\bin vitro fertili[sz]ation\b|"
            r"\bintrauterine insemination\b|\b(?:egg|sperm|embryo|oocyte) "
            r"(?:freezing|retrieval|cryopreservation|banking|storage)\b|"
            r"\b(?:58970|58974|58976|89250|89258)\b"
        ),
        private=(),
        private_note=(
            "No federal law requires a private plan to cover fertility care, and it is "
            "not a named essential health benefit. Without a state law listed here, "
            "argue from the plan's own terms. Keep diagnosis of a condition, its "
            "treatment and assisted reproduction apart, since plans often exclude only "
            "the last. Fertility preservation before a treatment that harms fertility "
            "is not treatment of infertility."
        ),
        medicare=(
            CoverageRule(
                name=(
                    "Medicare Benefit Policy Manual, chapter 15, section 20.1 "
                    "(treatment for infertility)"
                ),
                summary=(
                    "Medicare's manual says that reasonable and necessary services "
                    "associated with treatment for infertility are covered."
                ),
                cite_when=(
                    "the denial treats all infertility care as excluded. The manual does "
                    "not name IVF, so do not say it does."
                ),
                sources=(
                    "https://www.cms.gov/regulations-and-guidance/guidance/manuals/downloads/bp102c15.pdf",
                ),
            ),
            _MA_CRITERIA,
        ),
        medicare_note="",
        medicaid=(),
        medicaid_note=(
            "Fertility treatment is not a required Medicaid benefit for adults, and a "
            "state may leave out fertility drugs (42 U.S.C. § 1396r-8(d)(2)(B)). Do not "
            "say federal law requires it; ask for the state's written policy."
        ),
        private_topics=(FERTILITY,),
    ),
    ServiceCase(
        key="bariatric_surgery",
        title="bariatric surgery",
        pattern=_re(
            r"\b(?:bariatric|metabolic) surgery\b|\bgastric (?:bypass|sleeve|band\w*)|"
            r"\bsleeve gastrectomy\b|\bRoux[- ]en[- ]Y\b|\bduodenal switch\b|"
            r"\b(?:43644|43645|4377[0-5]|4384[2-8])\b"
        ),
        private=(),
        private_note=(
            "No federal rule requires a private plan to cover bariatric surgery. Quote "
            "the exclusion or the criterion the plan relied on. If it was a missing "
            "step, such as a supervised diet, show from the record that it was done or "
            "ask for the evidence behind it. Medicare's criteria do not bind the plan."
        ),
        medicare=(
            CoverageRule(
                name="Medicare National Coverage Determination 100.1, Bariatric Surgery",
                summary=(
                    "Medicare covers gastric bypass, duodenal switch and laparoscopic "
                    "banding for a patient with a BMI of 35 or more, at least one "
                    "related condition (type 2 diabetes counts) and earlier medical "
                    "treatment of obesity that failed."
                ),
                cite_when=(
                    "the record shows all three. For a laparoscopic sleeve the local "
                    "Medicare contractor decides, and surgery for obesity alone is not "
                    "covered."
                ),
                sources=(f"{_NCD}57",),
            ),
            _MA_CRITERIA,
        ),
        medicare_note="",
        medicaid=(),
        medicaid_note="Ask for the state's written criteria for bariatric surgery.",
    ),
    ServiceCase(
        key="breast_reconstruction",
        title="breast reconstruction",
        pattern=_re(
            r"\bbreast reconstruct\w*|\breconstruct\w*[^.]{0,40}\bmastectomy\b|"
            r"\bmastectomy\b[^.]{0,40}\breconstruct\w*|\bDIEP flap\b|"
            r"\b(?:19340|19342|19357|1936[1-9])\b"
        ),
        private=(_WHCRA,),
        private_note=(
            "Reconstruction after mastectomy is not cosmetic under this law. For breast "
            "surgery that does not follow a mastectomy, argue medical necessity "
            "instead."
        ),
        medicare=(
            CoverageRule(
                name=(
                    "Medicare National Coverage Determination 140.2, Breast "
                    "Reconstruction Following Mastectomy"
                ),
                summary=(
                    "Medicare treats reconstruction of the affected and the other breast "
                    "after a medically necessary mastectomy as safe, effective and not "
                    "cosmetic, and pays for it after removal of a breast for any medical "
                    "reason."
                ),
                cite_when="the surgery follows a mastectomy.",
                sources=(f"{_NCD}64",),
            ),
            _MA_CRITERIA,
        ),
        medicare_note="",
        medicaid=(),
        medicaid_note=(
            "The Women's Health and Cancer Rights Act binds private plans, not Medicaid. "
            "Argue that the surgery treats the effects of disease and is not cosmetic."
        ),
    ),
    ServiceCase(
        key="home_health",
        title="home health or home nursing care",
        pattern=_re(
            r"\bhome (?:health|nursing|care (?:visits?|services|agency))\b|"
            r"\bprivate duty nursing\b|\bvisiting nurse\b|\bskilled nursing visits?\b|"
            r"\bnursing (?:care|visits?|services) (?:at|in the) home\b"
        ),
        private=(),
        private_note=(
            "Medicare's home health rules do not bind a private plan. Use the plan's own "
            "home health benefit and its definitions of skilled and custodial care, and "
            "show what in the record needs a nurse or therapist."
        ),
        medicare=(
            CoverageRule(
                name=(
                    "Medicare home health rules (42 C.F.R. §§ 409.42 and 409.44) and the "
                    "Jimmo v. Sebelius settlement"
                ),
                summary=(
                    "Medicare covers home health care for a patient who is confined to "
                    "the home, under a practitioner's plan of care, and in need of "
                    "intermittent skilled nursing or of therapy. The decision must rest "
                    "on the patient's own condition and needs, whether the illness is "
                    "acute, chronic, terminal or expected to last a long time, and not on "
                    "general inferences about similar patients."
                ),
                cite_when=(
                    "the record shows the patient is homebound and needs skilled care. "
                    "Lack of improvement alone is not a reason to deny it."
                ),
                sources=(
                    _cfr(42, "409.42"),
                    _cfr(42, "409.44"),
                    "https://www.cms.gov/medicare/settlements/jimmo",
                ),
            ),
            _MA_CRITERIA,
            _MA_APPROVED,
        ),
        medicare_note="Medicare does not cover full-time nursing at home.",
        medicaid=(
            CoverageRule(
                name="Medicaid home health rule (42 C.F.R. § 440.70(b) and (c)(1))",
                summary=(
                    "Part-time nursing, home health aides, and medical supplies and "
                    "equipment are required parts of the Medicaid home health benefit. "
                    "They may not be limited to patients who are homebound, and may not "
                    "depend on needing nursing or therapy."
                ),
                cite_when=(
                    "the patient was refused for not being homebound or not needing "
                    "nursing. Private duty nursing is a separate benefit (440.80) that is "
                    "optional for adults and covered for a patient under 21 when "
                    "necessary."
                ),
                sources=(_cfr(42, "440.70"), _cfr(42, "440.80")),
            ),
        ),
        medicaid_note="",
    ),
    ServiceCase(
        key="diabetes_devices",
        title="a glucose monitor or insulin pump",
        pattern=_re(
            r"\b(?:continuous )?glucose monitor\w*|\bCGM\b|\binsulin pumps?\b|"
            r"\b(?:dexcom|freestyle libre|omnipod|tandem t:slim|minimed|eversense)\b|"
            r"\b(?:E0784|E2102|E2103|A4238|A4239)\b"
        ),
        private=(),
        private_note=_NO_FEDERAL_PRIVATE_MANDATE
        + " Many states require insured plans to cover diabetes supplies; ask whether "
        "such a law applies and do not name one that is not listed.",
        medicare=(
            CoverageRule(
                name=(
                    "Medicare coverage of continuous glucose monitors (Local Coverage "
                    "Determination L33822, Glucose Monitors)"
                ),
                summary=(
                    "Medicare covers a continuous glucose monitor for a patient with "
                    "diabetes who takes insulin or has a history of problems with low "
                    "blood sugar, when the practitioner has evaluated and ordered it and "
                    "the patient or a caregiver is trained to use it."
                ),
                cite_when=(
                    "the record shows each point. No number of daily injections or finger "
                    "sticks is on this list."
                ),
                sources=(
                    "https://www.medicare.gov/coverage/continuous-glucose-monitors",
                    "https://www.cms.gov/medicare-coverage-database/view/lcd.aspx?lcdid=33822",
                ),
            ),
            CoverageRule(
                name=(
                    "Medicare National Coverage Determination 280.14, Infusion Pumps "
                    "(insulin pumps)"
                ),
                summary=(
                    "Medicare covers an insulin pump for a patient with diabetes who "
                    "meets its C-peptide or beta cell autoantibody test and its history "
                    "of diabetes education, several daily injections and glucose "
                    "testing, or who used a pump before joining Medicare and tested often."
                ),
                cite_when=(
                    "the item is an insulin pump and the record meets the criteria; ask "
                    "which one the plan found missing."
                ),
                sources=(f"{_NCD}223",),
            ),
            _MA_CRITERIA,
        ),
        medicare_note="",
        medicaid=(_MEDICAID_EQUIPMENT,),
        medicaid_note="",
    ),
    ServiceCase(
        key="oxygen",
        title="home oxygen",
        pattern=_re(
            r"\b(?:home|portable|supplemental) oxygen\b|"
            r"(?<!hyperbaric )(?<!topical )\boxygen (?:therapy|concentrator|equipment|tanks?)\b|\b(?:E0424|E0431|E0434|E1390|E1392|K0738)\b"
        ),
        private=(),
        private_note=_NO_FEDERAL_PRIVATE_MANDATE,
        medicare=(
            CoverageRule(
                name="Medicare National Coverage Determination 240.2, Home Use of Oxygen",
                summary=(
                    "Medicare covers home oxygen for acute or chronic conditions when a "
                    "qualifying test shows hypoxemia, such as an oxygen saturation of 88 "
                    "percent or less, or an arterial PO2 of 55 mm Hg or less, at rest, "
                    "asleep or during exercise. Reviewers must take into account things "
                    "that affect the reading, such as skin pigmentation, age and altitude."
                ),
                cite_when=(
                    "the record has the test result. A saturation of 89 percent needs one "
                    "of the listed heart or blood conditions as well."
                ),
                sources=(f"{_NCD}169",),
            ),
            _MA_CRITERIA,
        ),
        medicare_note="",
        medicaid=(_MEDICAID_EQUIPMENT,),
        medicaid_note="",
    ),
    ServiceCase(
        key="cardiac_rehab",
        title="cardiac rehabilitation",
        pattern=_re(r"\bcardiac rehab\w*|\b(?:93797|93798|G0422|G0423)\b"),
        private=(_EHB_REHAB,),
        private_note="",
        medicare=(
            CoverageRule(
                name="Medicare cardiac rehabilitation rule (42 C.F.R. § 410.49(b) and (f))",
                summary=(
                    "Medicare covers cardiac rehabilitation after a heart attack in the "
                    "last 12 months, bypass surgery, valve repair or replacement, "
                    "angioplasty or a stent, or a heart transplant, and for stable angina "
                    "and stable chronic heart failure that meets its criteria. It covers "
                    "up to 36 sessions, and 36 more if the Medicare contractor approves."
                ),
                cite_when="the record shows one of these conditions.",
                sources=(_cfr(42, "410.49"),),
            ),
            _MA_CRITERIA,
        ),
        medicare_note="",
        medicaid=(),
        medicaid_note="",
    ),
    ServiceCase(
        key="maternity",
        title="pregnancy or childbirth care",
        pattern=_re(
            r"\bprenatal\b|\bmaternity\b|\bobstetric\w*|\bpostpartum\b|\bchildbirth\b|"
            r"\b(?:cesarean|c-section)\b|\bpregnancy\b|\b(?:59400|59510|76801|76805|76811)\b"
        ),
        private=(
            CoverageRule(
                name="ACA maternity benefit (42 U.S.C. § 18022(b)(1)(D))",
                summary=(
                    "Maternity and newborn care is an essential health benefit that "
                    "individual, Marketplace and small-group plans must cover."
                ),
                cite_when=(
                    "the plan is a non-grandfathered individual, Marketplace or "
                    "small-group insured plan."
                ),
                sources=(f"{_USC}/42/18022",),
            ),
            _NEWBORNS_STAY,
            _PREVENTIVE_PRIVATE,
        ),
        private_note="",
        medicare=(_MEDICARE_TESTS, _MA_CRITERIA),
        medicare_note="",
        medicaid=(
            CoverageRule(
                name=(
                    "Medicaid pregnancy rules (42 C.F.R. §§ 440.210(a)(2) and "
                    "447.56(a)(1)(vii) and (a)(2)(iv))"
                ),
                summary=(
                    "Medicaid must cover pregnancy-related services, and may not charge "
                    "cost sharing for them. Services to a pregnant patient count as "
                    "pregnancy-related unless the state plan names them as not."
                ),
                cite_when="the care was given during pregnancy or the postpartum period.",
                sources=(_cfr(42, "440.210"), _cfr(42, "447.56")),
            ),
        ),
        medicaid_note="",
    ),
    ServiceCase(
        key="sleep_study",
        title="sleep testing or sleep apnea treatment",
        pattern=_re(
            r"\bsleep\s+(?:stud\w*|test\w*|lab\w*)|\bpolysomnogra\w*|\bhome sleep\b|"
            r"\b[CB]i?PAP\b|\b(?:95800|95801|9580[5-8]|95810|95811|95782|95783)\b"
        ),
        private=(),
        private_note=_NO_FEDERAL_PRIVATE_MANDATE
        + " If the plan wants a home test first, say why one will not do for this "
        "patient, if the record shows it.",
        medicare=(
            CoverageRule(
                name=(
                    "Medicare National Coverage Determination 240.4.1, Sleep Testing "
                    "for Obstructive Sleep Apnea"
                ),
                summary=(
                    "Medicare covers an attended sleep study in a sleep lab, and "
                    "listed types of home sleep tests, to aid the diagnosis of "
                    "obstructive sleep apnea in a patient with clinical signs and "
                    "symptoms of it."
                ),
                cite_when="the record shows those signs and symptoms.",
                sources=(f"{_NCD}330",),
            ),
            CoverageRule(
                name="Medicare National Coverage Determination 240.4, CPAP Therapy",
                summary=(
                    "Medicare covers CPAP for an adult with diagnosed obstructive "
                    "sleep apnea for a first 12-week period, and after that for a "
                    "patient who benefits from it."
                ),
                cite_when=(
                    "the denial is about CPAP. The diagnosis must come from a clinical "
                    "evaluation and a qualifying positive test."
                ),
                sources=(f"{_NCD}226",),
            ),
            _MA_CRITERIA,
        ),
        medicare_note="",
        medicaid=(),
        medicaid_note="",
    ),
    ServiceCase(
        key="imaging",
        title="imaging (MRI, CT, PET)",
        pattern=_re(
            r"\b(?:MRI|MRA|MRCP|CTA?|PET|SPECT|LDCT)\b(?:\s+(?:scan|of)\b)?|"
            r"\bmagnetic resonance\b|\bcomputed tomograph\w*|\bpositron emission\b|"
            r"\bmammogra\w*|\b(?:7055[1-3]|7214[1-9]|7215[0-8]|7322[1-3]|7372[1-3]|"
            r"7417[6-8]|712[5-7]\d|7706[5-7])\b"
        ),
        private=(
            CoverageRule(
                name=(
                    "ACA preventive services rule for screening scans (45 C.F.R. "
                    "§ 147.130(a)(1)(i))"
                ),
                summary=(
                    "A plan must cover without cost sharing the screening scans the "
                    "Task Force rates A or B: a mammogram every two years for women "
                    "aged 40 to 74 (April 2024), and yearly low-dose CT for lung "
                    "cancer at ages 50 to 80 with a 20 pack-year history in someone "
                    "who smokes or quit within 15 years."
                ),
                cite_when=(
                    "the scan was one of these screenings and the patient fits. It "
                    "does not cover a scan ordered to investigate symptoms, or "
                    "grandfathered plans."
                ),
                sources=(
                    _cfr(45, "147.130"),
                    "https://www.uspreventiveservicestaskforce.org/uspstf/recommendation-topics/uspstf-a-and-b-recommendations",
                ),
            ),
        ),
        private_note="For a diagnostic scan: "
        + _NO_FEDERAL_PRIVATE_MANDATE
        + " Say a published imaging criterion is met only if the record shows it.",
        medicare=(
            _MEDICARE_TESTS,
            CoverageRule(
                name=(
                    "Medicare National Coverage Determinations 220.2 (MRI) and "
                    "220.6.17 (FDG PET for cancer)"
                ),
                summary=(
                    "Medicare covers MRI for many uses, and NCD 220.2 says its list of "
                    "examples is not a restrictive list of covered indications. NCD "
                    "220.6.17 sets national coverage of FDG PET for cancer."
                ),
                cite_when=(
                    "the scan is an MRI or a cancer PET. For PET, some uses are "
                    "nationally non-covered, so ask which part of the NCD was applied "
                    "rather than claim coverage."
                ),
                sources=(f"{_NCD}177", f"{_NCD}331"),
            ),
            _MA_CRITERIA,
        ),
        medicare_note="",
        medicaid=(_MEDICAID_LAB_XRAY,),
        medicaid_note="",
    ),
    ServiceCase(
        key="mental_health",
        title="mental health or substance use care",
        pattern=_re(
            r"\bmental health\b|\bbehaviou?ral health\b|\bpsychotherap\w*|"
            r"\bpsychiatric\b|\bsubstance (?:use|abuse)\b|\b(?:opioid|alcohol) use "
            r"disorder\b|\beating disorder\b|\bresidential treatment\b|\bpartial "
            r"hospitalization\b|\bintensive outpatient\b|\bapplied behaviou?r "
            r"analysis\b|\bABA therapy\b|\b908(?:3[2-9]|4[0-9]|5[0-3])\b"
        ),
        private=(
            CoverageRule(
                name=(
                    "Mental Health Parity and Addiction Equity Act (29 U.S.C. § 1185a "
                    "for private employer plans; 42 U.S.C. § 300gg-26 for insured and "
                    "non-federal government plans; 29 C.F.R. § 2590.712 and 45 C.F.R. "
                    "§ 146.136)"
                ),
                summary=(
                    "Where a plan covers mental health or substance use care, its "
                    "limits on that care may be no more restrictive than those on "
                    "medical and surgical care, and its medical necessity criteria, "
                    "prior authorization and similar limits must be comparable and "
                    "applied no more stringently. The plan must give its criteria on "
                    "request."
                ),
                cite_when=(
                    "the plan is an employer, individual, Marketplace or state or "
                    "local government plan. Claim a violation only where the record "
                    "shows different treatment; otherwise ask for the criteria and "
                    "the comparative analysis. Do not rely on the 2024 parity rule's "
                    "new provisions, which are not being enforced."
                ),
                sources=(
                    f"{_USC}/29/1185a",
                    f"{_USC}/42/300gg-26",
                    _cfr(45, "146.136"),
                ),
            ),
        ),
        private_note="",
        medicare=(
            CoverageRule(
                name=(
                    "Medicare partial hospitalization and intensive outpatient rules "
                    "(42 C.F.R. §§ 410.43 and 410.44)"
                ),
                summary=(
                    "Medicare covers these programs when they are reasonable and "
                    "necessary for active treatment and reasonably expected to improve "
                    "or maintain the patient's condition and functional level and to "
                    "prevent relapse or hospitalization."
                ),
                cite_when=(
                    "the denial is about one of these programs. Maintaining function "
                    "is enough, so use it against a denial for lack of improvement."
                ),
                sources=(_cfr(42, "410.43"), _cfr(42, "410.44")),
            ),
            _MA_CRITERIA,
        ),
        medicare_note="Federal parity law (MHPAEA) does not apply to Medicare.",
        medicaid=(
            CoverageRule(
                name="Medicaid managed care parity rule (42 C.F.R. § 438.910(b) to (d))",
                summary=(
                    "A Medicaid managed care plan's limits on mental health and "
                    "substance use care may be no more restrictive than those on "
                    "medical and surgical care, and its medical necessity criteria and "
                    "similar limits must be comparable and applied no more stringently."
                ),
                cite_when=(
                    "the denial is from a Medicaid managed care plan, and the record "
                    "shows different treatment or you are asking for the criteria."
                ),
                sources=(_cfr(42, "438.910"),),
            ),
        ),
        medicaid_note=(
            "For a patient under 21, including one who needs autism treatment, the "
            "EPSDT rule above is the strongest argument."
        ),
    ),
    ServiceCase(
        key="rehab_facility",
        title="inpatient rehabilitation or skilled nursing facility care",
        pattern=_re(
            r"\bskilled nursing\b|\bSNF\b|\b(?:inpatient|acute) rehab\w*|\bIRF\b|"
            r"\bpost[- ]acute\b"
        ),
        private=(_EHB_REHAB,),
        private_note=(
            "Medicare's facility rules and the Jimmo settlement bind Medicare, not a "
            "private plan. Argue from the plan's own criteria for this level of care "
            "and the daily skilled care the record shows, and ask where else that care "
            "could safely be given."
        ),
        medicare=(
            CoverageRule(
                name="Medicare inpatient rehabilitation rule (42 C.F.R. § 412.622(a)(3))",
                summary=(
                    "Medicare covers inpatient rehabilitation when, at admission, it is "
                    "reasonable to expect that the patient needs several therapies "
                    "including physical or occupational therapy, can take part in and "
                    "benefit from intensive therapy (generally 3 hours a day, 5 days a "
                    "week, or 15 hours a week in documented cases), is stable enough to "
                    "do so, and needs supervision by a rehabilitation physician."
                ),
                cite_when=(
                    "the denial is about an inpatient rehabilitation facility and the "
                    "record supports each point."
                ),
                sources=(_cfr(42, "412.622"),),
            ),
            CoverageRule(
                name=(
                    "Medicare skilled nursing facility rules (42 C.F.R. §§ 409.31 and "
                    "409.32(c)) and the Jimmo v. Sebelius settlement (D. Vt., approved "
                    "January 24, 2013)"
                ),
                summary=(
                    "Coverage turns on a daily need for skilled nursing or "
                    "rehabilitation that, as a practical matter, can only be given in a "
                    "skilled nursing facility. The patient's potential to improve is "
                    "not the deciding factor: skilled care to prevent decline or keep "
                    "current abilities counts."
                ),
                cite_when=(
                    "the record shows daily skilled care. Original Medicare also "
                    "requires a qualifying hospital stay (409.30) and limits the days."
                ),
                sources=(
                    _cfr(42, "409.31"),
                    _cfr(42, "409.32"),
                    "https://www.cms.gov/medicare/settlements/jimmo",
                ),
            ),
            _MA_CRITERIA,
            _MA_APPROVED,
        ),
        medicare_note="",
        medicaid=(
            CoverageRule(
                name=(
                    "Medicaid nursing facility benefit (42 C.F.R. §§ 440.40(a) and "
                    "440.210(a)(1))"
                ),
                summary=(
                    "Nursing facility care is a required Medicaid benefit for patients "
                    "21 or older who need it every day."
                ),
                cite_when=(
                    "the denial is about a nursing facility, not a rehabilitation "
                    "hospital. The state sets the level-of-care test, so ask for it."
                ),
                sources=(_cfr(42, "440.40"), _cfr(42, "440.210")),
            ),
        ),
        medicaid_note="",
    ),
    ServiceCase(
        key="therapy",
        title="physical, occupational or speech therapy",
        pattern=_re(
            r"\b(?:physical|occupational|speech|aphasia|language)\s+therap\w*|"
            r"\bspeech[- ]language\b|\baphasia\b|\b(?:PT|OT|ST) (?:visits?|sessions?|"
            r"services)\b|\b(?:97110|97112|97116|97140|97530|97535|9716[1-8]|9250[78]|"
            r"9252[1-6])\b"
        ),
        private=(_EHB_REHAB,),
        private_note=(
            "The Jimmo settlement binds Medicare, not a private plan. If the plan says "
            "the patient has stopped improving, ask which plan term requires "
            "improvement and show what the record says about function and the risk of "
            "decline. If a visit limit was reached, ask whether the plan allows more "
            "visits when medically necessary."
        ),
        medicare=(
            CoverageRule(
                name=(
                    "Medicare maintenance therapy standard (Jimmo v. Sebelius "
                    "settlement, D. Vt., approved January 24, 2013; Medicare Benefit "
                    "Policy Manual, chapter 15, section 220.2)"
                ),
                summary=(
                    "Coverage of outpatient therapy turns on the need for a "
                    "therapist's skills, not on the potential to improve. Skilled "
                    "therapy to maintain the patient's condition or to prevent or slow "
                    "decline is covered."
                ),
                cite_when=(
                    "the denial cites a plateau, lack of progress or maintenance care, "
                    "and the record shows why a therapist's skills are needed."
                ),
                sources=(
                    "https://www.cms.gov/medicare/settlements/jimmo",
                    "https://www.cms.gov/regulations-and-guidance/guidance/manuals/downloads/bp102c15.pdf",
                ),
            ),
            CoverageRule(
                name="Medicare therapy threshold (42 C.F.R. § 410.60(e)(1)(v))",
                summary=(
                    "Medicare has had no dollar cap on outpatient therapy since 2018. "
                    "Above a yearly amount, claims need the KX modifier, which confirms "
                    "that the therapy is medically necessary and documented."
                ),
                cite_when=(
                    "the denial says a yearly therapy limit was reached. If the "
                    "modifier was left off, ask the therapist to correct the claim."
                ),
                sources=(_cfr(42, "410.60"),),
            ),
            _MA_CRITERIA,
        ),
        medicare_note="",
        medicaid=(),
        medicaid_note=(
            "Outpatient therapy for adults is optional under federal Medicaid law, so "
            "rely on what the state covers. For a patient under 21 the EPSDT rule "
            "above applies, and a fixed visit limit may not stop necessary care."
        ),
        state_topic=THERAPY,
    ),
    ServiceCase(
        key="inpatient_stay",
        title="inpatient hospital care",
        pattern=_re(
            r"\binpatient (?:stay|admission|hospital\w*|level|care|status)\b|"
            r"\bhospital (?:stay|admission)\b|\bhospitalization\b|\bobservation "
            r"(?:status|care|stay|level)\b|\b992(?:2[1-3]|3[1-3]|3[89])\b"
        ),
        private=(_NEWBORNS_STAY,),
        private_note=(
            "Medicare's two-midnight rule does not bind a private plan. Argue from the "
            "criteria the plan names, the patient's condition when the admission was "
            "decided and not how it turned out, and why a lower level of care was "
            "unsafe."
        ),
        medicare=(
            CoverageRule(
                name="Medicare two-midnight rule (42 C.F.R. § 412.3(d))",
                summary=(
                    "An inpatient admission is generally appropriate when the admitting "
                    "physician expects hospital care that crosses two midnights, based "
                    "on documented factors such as history, severity of symptoms, "
                    "current needs and the risk of an adverse event. A shorter expected "
                    "stay can also qualify on the physician's documented judgment."
                ),
                cite_when=(
                    "the record shows an inpatient order and the reasons for it. A "
                    "Medicare Advantage plan must apply these admission criteria too "
                    "(42 C.F.R. § 422.101(b)(2))."
                ),
                sources=(_cfr(42, "412.3"), _cfr(42, "422.101")),
            ),
            CoverageRule(
                name=(
                    "Medicare appeal of a change to observation status (42 C.F.R. "
                    "§§ 405.1210 to 405.1212)"
                ),
                summary=(
                    "A patient in Original Medicare who was admitted as an inpatient "
                    "and then reclassified by the hospital to observation may have a "
                    "right to appeal that change."
                ),
                cite_when=(
                    "the hospital changed the status, and the patient had no Part B "
                    "or stayed 3 or more days in a row without 3 inpatient days."
                ),
                sources=(_cfr(42, "405.1210"),),
                programs=frozenset({MEDICARE}),
            ),
            _MA_APPROVED,
        ),
        medicare_note="",
        medicaid=(
            CoverageRule(
                name=(
                    "Medicaid inpatient hospital benefit (42 C.F.R. §§ 440.10 and "
                    "440.210(a)(1))"
                ),
                summary="Inpatient hospital care is a required Medicaid benefit.",
                cite_when=(
                    "the denial treats the stay as outside the benefit. The state may "
                    "review medical necessity and length of stay. It does not cover "
                    "psychiatric institutions."
                ),
                sources=(_cfr(42, "440.10"), _cfr(42, "440.210")),
            ),
        ),
        medicaid_note="Medicare's two-midnight rule does not bind Medicaid.",
    ),
    ServiceCase(
        key="devices",
        title="medical equipment, prosthetics, communication or hearing devices",
        pattern=_re(
            r"\bdurable medical equipment\b|\bDME\b|\b(?:power |manual )?wheelchairs?\b|"
            r"\bpower chair\b|\bscooter\b|\bwalker\b|\bprosthe\w+|\borthoti?c\w*|"
            r"\bspeech[- ]generating\b|\baugmentative\b|\bAAC\b|\bcommunication device|"
            r"\bhearing aids?\b|\bcochlear\b|\b(?:E25(?:0\d|1\d)|K0\d{3}|V5\d{3}|L\d{4})\b"
        ),
        private=(
            _EHB_REHAB,
            _WHCRA,
        ),
        private_note=(
            "Otherwise rely on the plan's equipment or prosthetics benefit, its "
            "definition of medical necessity, and the professional's evaluation. Do "
            "not say every plan must cover devices."
        ),
        medicare=(
            CoverageRule(
                name=(
                    "Medicare equipment and prosthetics benefit (42 U.S.C. § 1395x(n); "
                    "42 C.F.R. §§ 410.36(a) and 410.38(a))"
                ),
                summary=(
                    "Medicare Part B covers durable medical equipment used in the home, "
                    "including wheelchairs and, by statute, eye tracking accessories "
                    "for speech generating devices, and covers artificial limbs, eyes "
                    "and braces."
                ),
                cite_when="the item is one of these and the treating practitioner ordered it.",
                sources=(
                    f"{_USC}/42/1395x",
                    _cfr(42, "410.36"),
                    _cfr(42, "410.38"),
                ),
            ),
            CoverageRule(
                name="Medicare National Coverage Determination 280.3, Mobility Assistive Equipment",
                summary=(
                    "A mobility device is reasonable and necessary for a patient whose "
                    "mobility limit impairs daily activities such as toileting, "
                    "feeding, dressing, grooming and bathing in the home, with the type "
                    "chosen by stepwise clinical criteria."
                ),
                cite_when=(
                    "the item is a cane, walker, wheelchair or scooter. Show why a "
                    "simpler device will not do, if the record does."
                ),
                sources=(f"{_NCD}219",),
            ),
            CoverageRule(
                name=(
                    "Medicare National Coverage Determinations 50.1 (Speech Generating "
                    "Devices) and 50.3 (Cochlear Implantation)"
                ),
                summary=(
                    "Medicare treats speech generating devices as durable medical "
                    "equipment for patients with a severe speech impairment, and covers "
                    "cochlear implants for bilateral moderate-to-profound sensorineural "
                    "hearing loss with limited benefit from hearing aids (60 percent or "
                    "less on sentence recognition tests)."
                ),
                cite_when="the device is one of these and the record meets the criteria.",
                sources=(f"{_NCD}274", f"{_NCD}245"),
            ),
            _MA_CRITERIA,
        ),
        medicare_note=(
            "Original Medicare excludes ordinary hearing aids (42 C.F.R. § 411.15(d)); "
            "a Medicare Advantage plan may cover them as an extra benefit under its "
            "own terms."
        ),
        medicaid=(_MEDICAID_EQUIPMENT,),
        medicaid_note=(
            "For a patient under 21, EPSDT names hearing aids (42 U.S.C. "
            "§ 1396d(r)(4)). For adults, hearing aids are up to the state."
        ),
    ),
    ServiceCase(
        key="ground_ambulance",
        title="ground ambulance transport",
        pattern=_re(
            r"(?<!\bair )\bambulance\b|\b(?:A0425|A0426|A0427|A0428|A0429|A0433|A0434)\b"
        ),
        private=(),
        private_note=(
            "The No Surprises Act does not cover ground ambulances. Argue from the "
            "plan's own ambulance benefit and why other transport was unsafe. Some "
            "states limit ground ambulance bills for insured plans; do not name such a "
            "law unless it is listed."
        ),
        medicare=(
            CoverageRule(
                name="Medicare ambulance rule (42 C.F.R. § 410.40(e)(1))",
                summary=(
                    "Medicare covers an ambulance when the patient's condition is such "
                    "that other transport is contraindicated. For a non-emergency trip, "
                    "being confined to bed is one factor and not the only test."
                ),
                cite_when="the record shows why other transport was unsafe.",
                sources=(_cfr(42, "410.40"),),
            ),
            _MA_CRITERIA,
        ),
        medicare_note="",
        medicaid=(
            CoverageRule(
                name="Medicaid transportation rule (42 C.F.R. § 431.53)",
                summary=(
                    "A state Medicaid program must ensure necessary transportation to "
                    "and from providers."
                ),
                cite_when="the trip was to or from covered care.",
                sources=(_cfr(42, "431.53"),),
            ),
        ),
        medicaid_note="",
        private_topics=(GROUND_AMBULANCE,),
    ),
    ServiceCase(
        key="prescription_drugs",
        title="a prescription drug (formulary, step therapy or specialty drug)",
        pattern=_re(
            r"\b(?:non[- ]?formulary|formulary|drug list|preferred (?:drug|medication|"
            r"alternative)|step[- ]therapy|fail[- ]first|specialty (?:drug|medication|"
            r"pharmac\w*)|biologics?|prescription drugs?|GLP[- ]?1|semaglutide|"
            r"tirzepatide|liraglutide|ozempic|mounjaro|wegovy|zepbound|saxenda|"
            r"humira|adalimumab|enbrel|etanercept|stelara|ustekinumab|remicade|"
            r"infliximab|cosentyx|secukinumab|entyvio|vedolizumab|dupixent|dupilumab|"
            r"rituximab|tocilizumab|omalizumab)\b"
        ),
        private=(
            CoverageRule(
                name="ACA drug exceptions process (45 C.F.R. § 156.122(c))",
                summary=(
                    "The plan must have a process to request a clinically appropriate "
                    "drug that is not on its formulary, decide within 72 hours, or "
                    "within 24 hours in exigent circumstances, which include being in "
                    "the middle of treatment with the drug. If it refuses, the patient "
                    "can have an independent organization review the request."
                ),
                cite_when=(
                    "the plan is a non-grandfathered individual, Marketplace or "
                    "small-group insured plan and the drug is off the formulary. It "
                    "does not reach self-funded or large employer plans."
                ),
                sources=(_cfr(45, "156.122"),),
            ),
        ),
        private_note=(
            "Most states have step therapy exception laws for insured plans; they do "
            "not bind self-funded employer plans. Say only what is listed in this "
            "prompt, and otherwise ask the plan for its own exception process."
        ),
        medicare=(
            CoverageRule(
                name="Medicare Part D exceptions rule (42 C.F.R. § 423.578(b))",
                summary=(
                    "A Part D plan must have an exceptions process for off-formulary "
                    "drugs, step therapy and dose limits. The prescriber's statement "
                    "supports it by showing that the plan's alternatives have been or "
                    "would likely be less effective for the patient or would cause "
                    "adverse effects."
                ),
                cite_when=(
                    "it is a Part D drug. Ask the prescriber for that statement if the "
                    "record has none."
                ),
                sources=(_cfr(42, "423.578"),),
            ),
            CoverageRule(
                name="Medicare Part D transition rule (42 C.F.R. § 423.120(b)(3))",
                summary=(
                    "A Part D plan must provide a transition process, including a "
                    "temporary supply, for enrollees taking a drug that is not on its "
                    "formulary or that it newly restricts."
                ),
                cite_when=(
                    "the patient is new to the plan, or the plan changed its formulary "
                    "at the new year."
                ),
                sources=(_cfr(42, "423.120"),),
            ),
            CoverageRule(
                name=(
                    "Medicare Part D rule on formulary changes during the year (42 "
                    "C.F.R. § 423.120(e) and (f))"
                ),
                summary=(
                    "After the plan year starts, a Part D plan needs Medicare's approval "
                    "to remove a drug or tighten its limits, and a patient already "
                    "affected is exempt from a non-maintenance change for the rest of "
                    "the year. The plan must also give at least 30 days' written "
                    "notice, or a month's supply on the old terms at the next refill."
                ),
                cite_when=(
                    "the plan dropped or restricted the drug during the plan year. A "
                    "maintenance change, such as adding a generic or biosimilar version "
                    "on the same or a lower tier, or a safety withdrawal, can reach "
                    "current patients."
                ),
                sources=(_cfr(42, "423.120"), _cfr(42, "423.100")),
            ),
            CoverageRule(
                name=(
                    "Medicare Advantage step therapy rule for Part B drugs (42 C.F.R. "
                    "§ 422.136(a)(1))"
                ),
                summary=(
                    "A Medicare Advantage plan may apply step therapy to a Part B drug "
                    "only for new starts, looking back at least 365 days."
                ),
                cite_when=(
                    "it is a Part B drug, such as an infusion, and the patient had it "
                    "within the last 365 days."
                ),
                sources=(_cfr(42, "422.136"),),
                programs=frozenset({MEDICARE_ADVANTAGE}),
            ),
        ),
        medicare_note="",
        medicaid=(_MEDICAID_DRUGS,),
        medicaid_note="",
        private_topics=(STEP_THERAPY, MID_YEAR_DRUG_CHANGE),
    ),
    ServiceCase(
        key="preventive",
        title="preventive care",
        pattern=_re(
            r"\bpreventive\b|\bpreventative\b|\b(?:cancer|diabetes|cholesterol|"
            r"hepatitis|HIV|STI|STD|cervical|lung|breast|depression) screening\b|"
            r"\bscreening (?:test|lab|mammogra\w*)|\bvaccin\w*|\bimmuniz\w*|"
            r"\bcontracepti\w*|\bbirth control\b|\bIUD\b|\bpap (?:test|smear)\b|"
            r"\bwell[- ](?:child|baby|woman|visit)\b|\bbreast pump\b"
        ),
        private=(_PREVENTIVE_PRIVATE,),
        private_note=(
            "If the service was ordered for symptoms or to follow a known condition it "
            "is not preventive: argue medical necessity instead."
        ),
        medicare=(
            CoverageRule(
                name="Medicare preventive payment rule (42 C.F.R. § 410.152(l))",
                summary=(
                    "Medicare Part B pays in full for its listed preventive services, "
                    "including flu, pneumococcal, hepatitis B and COVID-19 vaccines, "
                    "screening mammography and pap tests, bone density, diabetes and "
                    "cardiovascular screening tests, and the annual wellness visit."
                ),
                cite_when=(
                    "the service is one of these and within its own age, risk and "
                    "frequency limits. Full payment assumes the provider accepts "
                    "assignment."
                ),
                sources=(_cfr(42, "410.152"),),
            ),
            _MA_PREVENTIVE,
        ),
        medicare_note=(
            "The ACA preventive services rule binds private plans, not Medicare, and a "
            "Task Force rating alone does not make Medicare cover a service."
        ),
        medicaid=(
            _EXPANSION_PREVENTIVE,
            CoverageRule(
                name=(
                    "Medicaid adult vaccine benefit (42 U.S.C. §§ 1396a(a)(10)(A), "
                    "1396d(a)(13)(B) and 1396o(a)(2)(J))"
                ),
                summary=(
                    "Medicaid must cover approved vaccines recommended by the CDC's "
                    "advisory committee for adults, and giving them, without cost "
                    "sharing."
                ),
                cite_when=(
                    "the service is a vaccine recommended for this adult; do not state "
                    "what the current schedule says."
                ),
                sources=(f"{_USC}/42/1396a", f"{_USC}/42/1396d", f"{_USC}/42/1396o"),
            ),
            CoverageRule(
                name=(
                    "Medicaid family planning rules (42 C.F.R. §§ 440.210(a)(1) and "
                    "447.56(a)(2)(ii))"
                ),
                summary=(
                    "Family planning services and supplies, including contraceptives, "
                    "are a required Medicaid benefit and carry no cost sharing."
                ),
                cite_when="the service is contraception or other family planning.",
                sources=(_cfr(42, "440.210"), _cfr(42, "447.56")),
            ),
        ),
        medicaid_note="",
    ),
    ServiceCase(
        key="lab_work",
        title="laboratory testing",
        pattern=_re(
            r"\blab(?:oratory)? (?:work|tests?|testing|services)\b|\bblood (?:tests?|"
            r"work)\b|\blipid panel\b|\b(?:A1C|urinalysis)\b|"
            r"\b(?:80048|80050|80053|80061|82947|83036|84443|85025)\b"
        ),
        private=(
            CoverageRule(
                name=(
                    "ACA preventive services rule for screening labs (45 C.F.R. "
                    "§ 147.130(a)(1)(i))"
                ),
                summary=(
                    "A plan must cover without cost sharing the screening labs the Task "
                    "Force rates A or B for the patient, such as prediabetes and "
                    "diabetes screening at ages 35 to 70 with overweight or obesity "
                    "(August 2021)."
                ),
                cite_when=(
                    "the test was a screening and the record shows a current A or B "
                    "recommendation fits. Most routine panels are not covered by one."
                ),
                sources=(
                    _cfr(45, "147.130"),
                    "https://www.uspreventiveservicestaskforce.org/uspstf/recommendation-topics/uspstf-a-and-b-recommendations",
                ),
            ),
        ),
        private_note=(
            "For a test that checks symptoms, a condition or a drug's safety, argue "
            "medical necessity: which result was needed and what it changes. Check "
            "whether a coding error caused the denial."
        ),
        medicare=(_MEDICARE_TESTS, _MA_CRITERIA),
        medicare_note=(
            "Medicare pays for a screening lab only where it has a specific benefit for "
            "it, such as diabetes and cardiovascular screening."
        ),
        medicaid=(_MEDICAID_LAB_XRAY,),
        medicaid_note="",
    ),
)

_FEHB_NOTE = (
    "This is federal employee (FEHB) coverage. Argue from the plan's own brochure, "
    "which is its contract, and the patient's record. Do not cite the ACA or "
    "employer-plan rules for this kind of care as binding the plan."
)


def service_cases_for(denial: Any) -> list[ServiceCase]:
    """The cases the denial is about, at most MAX_CASES.

    The procedure decides when it names one. Otherwise the letter does, where it
    names the care near a claim word, so a list of covered benefits in a letter
    about something else does not count."""
    procedure = _normalize(
        collect_denial_text(
            denial, "procedure", "verified_procedure", "candidate_procedure"
        )
    )
    letter = _normalize(getattr(denial, "denial_text", None) or "")
    named = [c for c in SERVICE_CASES if _mentions(c.pattern, procedure)]
    if not named:
        named = [c for c in SERVICE_CASES if _in_claim_context(c.pattern, letter)]
    return named[:MAX_CASES]


def state_code(state: Optional[str]) -> Optional[str]:
    """The 2-letter code for a state's code or name, or None."""
    text = (state or "").strip()
    if text.lower() in _ABBR_TO_NAME:
        return text.upper()
    for abbr, name in _ABBR_TO_NAME.items():
        if name.lower() == text.lower():
            return abbr.upper()
    return None


def _render(rule: CoverageRule) -> str:
    return f"- {rule.name}: {rule.summary}\n  Cite only if {rule.cite_when}"


def _section(
    title: str,
    cases: list[ServiceCase],
    side: str,
    keys: set[str],
    today: datetime.date,
    lead: Iterable[str] = (),
    state_lines: Optional[dict[str, str]] = None,
) -> Optional[str]:
    """One kind of coverage: ``lead``, then each case's rules and note. A rule
    two cases share is listed once. None when there is nothing to say."""
    lines = list(lead)
    seen: set[str] = set()
    for case in cases:
        if state_lines and case.key in state_lines:
            lines.append(state_lines[case.key])
        for rule in getattr(case, side):
            if rule.name in seen or (rule.programs and not rule.programs & keys):
                continue
            if not in_force(rule, today):
                continue
            seen.add(rule.name)
            lines.append(_render(rule))
        note = getattr(case, f"{side}_note")
        if note and note not in seen:
            seen.add(note)
            lines.append(f"- Note on {case.title}: {note}")
    return "\n".join([f"{title}:", *lines]) if lines else None


def _private_state_lines(
    cases: list[ServiceCase], state: Optional[str], keys: set[str], today: datetime.date
) -> dict[str, str]:
    """Each case's own-state laws for insured plans. None for a plan known to
    be self-funded, which state insurance law does not reach."""
    abbr = state_code(state)
    if not abbr or self_insured_from(keys):
        return {}
    name = _ABBR_TO_NAME[abbr.lower()]
    laws = STATE_SERVICE_LAWS.get(abbr, {})
    lines: dict[str, str] = {}
    for case in cases:
        own = [
            law
            for topic in case.private_topics
            for law in laws.get(topic, ())
            if in_force(law, today)
        ]
        if own:
            lines[case.key] = "\n".join(
                f"- {name} law for insured plans ({_named(law)}): {law.text}\n  Cite "
                f"only if the plan is insured and regulated by {name}. It does not "
                "bind a self-funded employer plan. If the kind of plan is not known, "
                "ask it to apply the law if it is insured."
                for law in own
            )
    return lines


def _named(policy: StatePolicy) -> str:
    return f"{policy.source}, {policy.dated}" if policy.dated else policy.source


def _state_line(policy: StatePolicy, label: str) -> str:
    use = (
        "This is an exclusion, for you and not for the letter: do not say the "
        "state covers the service for that purpose. If the record shows a use or a "
        "patient the exclusion does not reach, argue that; otherwise ask for the "
        "written policy and for any exception process."
        if policy.excludes
        else "Cite only if it fits the patient; use a limit only to ask for the care "
        "or the exception it allows. Programs change their policies, so ask the "
        "plan to apply the version in force on the date of service."
    )
    return f"- {label} ({_named(policy)}): {policy.text}\n  {use}"


def _medicaid_section(
    cases: list[ServiceCase], state: Optional[str], keys: set[str], today: datetime.date
) -> Optional[str]:
    abbr = state_code(state)
    name = _ABBR_TO_NAME.get((abbr or "").lower())
    policies = {
        topic: [p for p in entries if in_force(p, today)]
        for topic, entries in STATE_MEDICAID_POLICIES.get(abbr or "", {}).items()
    }
    lead: list[str] = []
    necessity = policies.get(NECESSITY)
    if name and necessity:
        lead += [
            _state_line(p, f"{name} Medicaid's definition of medical necessity")
            for p in necessity
        ]
    elif name:
        lead.append(
            f"- We have no checked {name} Medicaid definition of medical necessity. "
            "Ask the plan for the state's definition and how it was applied; do not "
            "quote one."
        )
    lead += [_render(r) for r in _MEDICAID_GENERAL]
    state_lines: dict[str, str] = {}
    for case in cases:
        if case.state_topic is None or not name:
            continue
        own = policies.get(case.state_topic)
        state_lines[case.key] = (
            "\n".join(
                _state_line(p, f"{name} Medicaid's own policy on {case.title}")
                for p in own
            )
            if own
            else f"- We have no checked {name} Medicaid policy on {case.title}. Do not "
            "say what the state covers; ask for the program's written policy."
        )
    section = _section(
        f"Medicaid ({name})" if name else "Medicaid (state not known)",
        cases,
        "medicaid",
        keys,
        today,
        lead,
        state_lines,
    )
    if (
        section
        and name
        and (abbr or "").lower() not in _EXPANSION_STATES
        and any(_EXPANSION_PREVENTIVE in c.medicaid for c in cases)
    ):
        section = section.replace(
            _render(_EXPANSION_PREVENTIVE),
            f"- {name} has not adopted the ACA Medicaid expansion, so covering Task "
            "Force A and B services for adults is the state's choice. Do not cite the "
            "expansion group's preventive benefit.",
        )
    return section


def get_service_coverage_context(
    cases: list[ServiceCase],
    programs: Iterable[str],
    state: Optional[str] = None,
    as_of: Optional[datetime.date] = None,
) -> Optional[str]:
    """The block for the appeal prompt, for ``classify_plan()``'s programs, or
    None when nothing here reaches the denial.

    Medicaid denials get the state's definition of medical necessity and the
    general rules even when the service is none of ours. A plan of unknown kind
    gets the private rules with a caveat, since most people who bring us a
    denial have a private plan. An employer signal beside a public program (a
    TPA flag, or a letter naming ERISA) is not a second plan, as in the
    surprise-billing rules. Rules and state entries with dates are shown only
    while in force on ``as_of`` (today when not given).
    """
    keys = set(programs)
    today = as_of or datetime.date.today()
    if not cases and MEDICAID not in keys:
        return None
    sections: list[Optional[str]] = []
    if keys & PRIVATE_COVERAGE or not keys & PUBLIC_PROGRAMS:
        sections.append(
            _section(
                "Private plans",
                cases,
                "private",
                keys,
                today,
                state_lines=_private_state_lines(cases, state, keys, today),
            )
        )
    if keys & {MEDICARE, MEDICARE_ADVANTAGE}:
        sections.append(_section("Medicare", cases, "medicare", keys, today))
    if MEDICAID in keys:
        sections.append(_medicaid_section(cases, state, keys, today))
    if FEHB in keys and cases:
        sections.append(_FEHB_NOTE)
    shown = [s for s in sections if s]
    if not shown:
        return None
    caveat = ""
    if len(shown) > 1:
        caveat = (
            "\nMore than one kind of coverage was given. Use only the section for the "
            "plan that sent this denial."
        )
    elif not keys:
        caveat = (
            "\nThe kind of plan is not known. These rules bind private plans, not "
            "Medicare, Medicaid or VA care, so cite them only if the denial letter "
            "shows a private plan."
        )
    about = (
        "The denial appears to be about " + "; ".join(c.title for c in cases) + ". "
        if cases
        else ""
    )
    body = "\n".join(shown)
    return (
        f'{SERVICE_COVERAGE_HEADER}: {about}These rules MAY apply. The "Cite only '
        'if" lines and the notes are for you, not for the letter. Cite a rule by name '
        "only when the facts and the plan fit it, and add no section numbers, dates "
        f"or quotations of your own.\n{body}{caveat}"
    )
