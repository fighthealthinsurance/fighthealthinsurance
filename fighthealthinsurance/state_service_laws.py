"""State laws that tell insured private plans what to cover or how to decide.

Entries per state and topic, each read at the state's own source (or a mirror of
its code). They reach plans the state regulates, not self-funded employer plans,
Medicare or Medicaid. ``service_coverage`` puts the patient's own state's entries
in the appeal prompt. A state missing from a topic may have no such law, or one
we could not verify, so nothing is said about it. Prior authorization and
utilization review laws are in ``state_laws``.

docs/updating-coverage-policies.md says how to recheck and change them.
"""

import datetime

from fighthealthinsurance.state_policies import StatePolicy

BIOMARKER_TESTING = "biomarker_testing"
STEP_THERAPY = "step_therapy"
MID_YEAR_DRUG_CHANGE = "mid_year_drug_change"
FERTILITY = "fertility"
GROUND_AMBULANCE = "ground_ambulance"


STATE_SERVICE_LAWS: dict[str, dict[str, tuple[StatePolicy, ...]]] = {
    "AK": {
        STEP_THERAPY: (
            StatePolicy(
                source="Alaska Stat. § 21.07.160",
                url="https://www.akleg.gov/PDF/34/Bills/SB0133Z.PDF",
                dated="Effective January 1, 2027 (ch. 21, SLA 2025)",
                text=(
                    "A health care insurer that uses a step therapy protocol "
                    "must provide a clear, convenient and readily accessible "
                    "exception process. It must grant an exception if the "
                    "patient tried the required drugs under a current or "
                    "previous policy or plan, including one from a different "
                    "insurer, and stopped them because of lack of "
                    "effectiveness, diminished effect or an adverse event, or "
                    "if the provider attests that the prescribed drug is "
                    "necessary to save the patient's life. The law applies to "
                    "health care insurers in Alaska, and an insurer may still "
                    "require a generic equivalent or other brand name drug "
                    "first."
                ),
                quote=(
                    "shall grant a step therapy exception under this section if "
                    "the covered person has tried the prescription drugs "
                    "required under the step therapy protocol while under a "
                    "current or previous health care insurance policy or health "
                    "benefit plan, including a health care insurance policy or "
                    "health benefit plan offered by a different insurer or "
                    "payor"
                ),
                checked=datetime.date(2027, 1, 2),
                starts=datetime.date(2027, 1, 1),
            ),
        ),
    },
    "AL": {
        GROUND_AMBULANCE: (
            StatePolicy(
                source="Ala. Act No. 2026-349 (S.B. 269), §§ 2-3",
                url="https://alison.legislature.state.al.us/files/pdf/SearchableInstruments/2026RS/SB269-enr.pdf",
                dated="Act 2026-349; out-of-network rate begins January 1, 2027",
                text=(
                    "Beginning January 1, 2027, a health care insurer must pay "
                    "an out-of-network ground ambulance provider at least 180 "
                    "percent of the Medicare ambulance rate for covered "
                    "services, and that payment is payment in full. The "
                    "ambulance provider, public or private, may not bill or "
                    "seek to collect anything from the patient except the "
                    "in-network cost-sharing amount. The law covers individual "
                    "and group plans issued or renewed in Alabama, including "
                    "HMO plans, for covered transport or medical services by "
                    "ground ambulance; it does not cover Medicaid or limited "
                    "policies such as accident-only plans."
                ),
                quote=(
                    "An emergency medical service provider, whether in-network "
                    "or out-of-network, including the provider's agent, "
                    "contractor, or assignee, may not bill or seek collection "
                    "of any amount from an enrollee except for the enrollee's "
                    "in-network cost-sharing amount."
                ),
                checked=datetime.date(2027, 1, 2),
                starts=datetime.date(2027, 1, 1),
                ends=datetime.date(2029, 5, 31),
            ),
        ),
    },
    "AR": {
        BIOMARKER_TESTING: (
            StatePolicy(
                source="Ark. Code § 23-79-2602",
                url="https://arkleg.state.ar.us/Acts/FTPDocument?path=%2FACTS%2F2023R%2FPublic%2F&file=429.pdf&ddBienniumSession=2023%2F2023R",
                dated="Act 429 of 2023, approved April 4, 2023",
                text=(
                    "Arkansas requires health benefit plans offered, issued or "
                    "renewed in the state to cover biomarker testing to "
                    "diagnose, treat, appropriately manage or monitor a disease "
                    "or condition, to guide treatment decisions, when medical "
                    "and scientific evidence supports the test. That evidence "
                    "includes FDA labeling, Medicare national or local coverage "
                    "determinations, and nationally recognized clinical "
                    "practice guidelines and consensus statements. The law "
                    "reaches individual, blanket and group plans and "
                    "self-insured governmental and church plans, but not "
                    "Medicaid."
                ),
                quote=(
                    "A health benefit plan that is offered, issued, or renewed "
                    "in this state shall provide coverage for biomarker "
                    "testing."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
            StatePolicy(
                source="Ark. Code § 23-79-2902",
                url="https://arkleg.state.ar.us/Acts/FTPDocument?path=%2FACTS%2F2025R%2FPublic%2F&file=860.pdf&ddBienniumSession=2025%2F2025R",
                dated="Act 860 of 2025; plans offered, issued or renewed on and after January 1, 2026",
                text=(
                    "Arkansas requires health benefit plans to cover genetic "
                    "testing for an inherited gene mutation linked to cancer "
                    "risk for a person with a personal or family history of "
                    "cancer, when a healthcare provider orders or recommends "
                    "it, it has clinical utility, and evidence such as NCCN "
                    "recommendations of level 2A or higher, Medicare coverage "
                    "determinations or nationally recognized guidelines "
                    "supports it. The coverage is generally not subject to a "
                    "deductible, copayment or coinsurance, except in state and "
                    "public school employee plans, self-funded governmental "
                    "plans, and some high-deductible plans before the minimum "
                    "deductible is met. The law reaches individual, blanket and "
                    "group plans."
                ),
                quote=(
                    "Genetic testing for an inherited gene mutation in a "
                    "clinical setting for an individual with a personal or "
                    "family history of cancer if the genetic testing for an "
                    "inherited gene mutation"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        STEP_THERAPY: (
            StatePolicy(
                source="Ark. Code § 23-79-2104",
                url="https://www.arkleg.state.ar.us/Home/FTPDocument?path=%2FACTS%2F2021R%2FPublic%2FACT97.pdf",
                dated="Act 97 of 2021",
                text=(
                    "A step therapy exception must be expeditiously granted if "
                    "the required drug is contraindicated or will likely cause "
                    "an adverse reaction or harm, it is expected to be "
                    "ineffective based on the patient's known clinical "
                    "characteristics, the patient already tried it, or a drug "
                    "in the same class or with the same mechanism of action, "
                    "under the current or a previous plan and stopped because "
                    "it did not work or caused an adverse event, it is not in "
                    "the patient's best interest based on medical necessity, or "
                    "the patient is stable on the prescribed drug under a "
                    "current or previous plan. The plan must decide within 72 "
                    "hours, or 24 hours in exigent circumstances, or the "
                    "request is deemed granted. The law applies to group health "
                    "benefit plans and does not cover Medicaid programs."
                ),
                quote=(
                    "A step therapy protocol exception shall be expeditiously "
                    "granted if: (1) A required prescription drug is "
                    "contraindicated or will likely cause an adverse reaction "
                    "or physical or mental harm to the patient;"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        MID_YEAR_DRUG_CHANGE: (
            StatePolicy(
                source="Ark. Code Ann. § 23-79-159",
                url="https://www.legalfix.com/statutes/state-codes/arkansas/title-23/subtitle-3/chapter-79/subchapter-1/section-23-79-159",
                dated="eff. 2014-01-01",
                text=(
                    "This is a notice requirement only; it does not bar the "
                    "change. A health benefit plan with tiered drug copayments "
                    "must notify a patient who is taking a drug at least 60 "
                    "days before a formulary change raises what the patient "
                    "pays for it. It does not apply to generic substitution or "
                    "to a drug found to be subject to new safety warnings."
                ),
                quote=(
                    "shall notify an enrollee presently taking a prescription "
                    "drug, in writing or electronically at the request of the "
                    "enrollee, at least sixty (60) days before an increase in "
                    "the enrollee's financial responsibility as a result of a "
                    "modification by the health benefit plan to the health "
                    "benefit plan's drug formulary."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        FERTILITY: (
            StatePolicy(
                source="Ark. Code §§ 23-85-137 and 23-86-118, as amended by Act 859 of 2025",
                url="https://arkleg.state.ar.us/Home/FTPDocument?path=%2FACTS%2F2025R%2FPublic%2FACT859.pdf",
                dated="2025",
                text=(
                    "Arkansas law says an accident and health insurance company "
                    "doing business in the state must include in vitro "
                    "fertilization (IVF), and since 2025 restorative "
                    "reproductive medicine, as a covered expense. The Insurance "
                    "Commissioner sets minimum and maximum levels of coverage, "
                    "so dollar limits and eligibility conditions can apply, and "
                    "care must be at a facility that meets the standards named "
                    "in the law. The law speaks of accident and health "
                    "insurance companies and does not mention HMOs."
                ),
                quote=(
                    "shall include, as a covered expense, in vitro "
                    "fertilization and restorative reproductive medicine."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GROUND_AMBULANCE: (
            StatePolicy(
                source="Ark. Code Ann. § 23-99-1802 (Act 597 of 2023, as amended by Act 867 of 2025)",
                url="https://arkleg.state.ar.us/Acts/FTPDocument?path=%2FACTS%2F2023R%2FPublic%2F&file=597.pdf&ddBienniumSession=2023%2F2023R",
                dated="Act 597 approved April 11, 2023; Act 867 approved April 17, 2025",
                text=(
                    "A healthcare insurer must pay an out-of-network ground "
                    "ambulance provider at least the rate set with the local "
                    "government or, if there is none, the lesser of 325 percent "
                    "of the Medicare Arkansas rural rate or the provider's "
                    "billed charges. That payment is payment in full for the "
                    "covered services, except for the copayment, coinsurance, "
                    "deductible, and other cost sharing the patient's plan "
                    "requires. The law is not limited to emergencies and "
                    "applies to health benefit plans issued in Arkansas by "
                    "state-regulated insurers and HMOs; it does not cover "
                    "Medicaid, state or local government employee plans, or "
                    "limited policies such as accident-only plans."
                ),
                quote=(
                    "A payment made under this section shall be considered "
                    "payment in full for the covered services provided, except "
                    "for any copayment, coinsurance, deductible, and other "
                    "cost-sharing feature amounts required to be paid by the "
                    "enrollee."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "AZ": {
        BIOMARKER_TESTING: (
            StatePolicy(
                source="Ariz. Rev. Stat. §§ 20-841.13, 20-1057.19, 20-1376.10 and 20-1406.10",
                url="https://www.azleg.gov/ars/20/01057-19.htm",
                dated="Plans issued or renewed on or after January 1, 2023",
                text=(
                    "Arizona requires health plans to cover biomarker testing "
                    "to diagnose, treat, appropriately manage or monitor a "
                    "disease or condition when the test guides treatment "
                    "decisions and has clinical utility shown by medical and "
                    "scientific evidence. FDA labeling, Medicare national or "
                    "local coverage determinations, and nationally recognized "
                    "clinical practice guidelines and consensus statements each "
                    "count as that evidence. The rule reaches HMOs, hospital "
                    "and medical service corporations, and individual and group "
                    "disability (health) insurers, but not limited benefit "
                    "coverage, and the plan must offer a clear process to ask "
                    "for an exception."
                ),
                quote=(
                    "An evidence of coverage shall cover biomarker testing for "
                    "the purposes of diagnosis, treatment, appropriate "
                    "management or ongoing monitoring of an enrollee's disease "
                    "or condition to guide treatment decisions when the test "
                    "provides clinical utility as demonstrated by medical and "
                    "scientific evidence, including any of the following"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        STEP_THERAPY: (
            StatePolicy(
                source="Ariz. Rev. Stat. § 20-3654",
                url="https://www.azleg.gov/ars/20/03654.htm",
                dated="",
                text=(
                    "A health care insurer must grant a step therapy exception "
                    "when the request and any necessary clinical documentation "
                    "establish that the required drug is contraindicated or "
                    "will likely cause an adverse reaction or harm, that it is "
                    "expected to be ineffective, that an adequate trial of it "
                    "or a similar drug under the current or a previous plan "
                    "failed, that it is not in the patient's best interest for "
                    "reasons the statute lists, or that the patient has had a "
                    "positive outcome on the prescribed drug under the current "
                    "or a previous plan. The insurer must decide within 72 "
                    "hours, or 24 hours in exigent circumstances, or the "
                    "exception is deemed granted. The law applies to health "
                    "care plans subject to Arizona insurance law that cover "
                    "prescription drugs, and a plan may still require an "
                    "AB-rated generic first."
                ),
                quote=(
                    "shall grant or deny a step therapy exception request "
                    "within seventy-two hours after receiving the request. In a "
                    "case in which an exigent circumstance exists, the health "
                    "care insurer, pharmacy benefit manager or utilization "
                    "review agent shall grant or deny the step therapy "
                    "exception request within twenty-four hours after receiving "
                    "the request."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        MID_YEAR_DRUG_CHANGE: (
            StatePolicy(
                source="Ariz. Rev. Stat. § 20-3335",
                url="https://www.azleg.gov/ars/20/03335.htm",
                dated="policies entered into or renewed on or after 2025-12-31",
                text=(
                    "A pharmacy benefit manager working for a health care "
                    "insurer may not limit or exclude coverage of a drug it or "
                    "the insurer already approved for a covered person, and "
                    "that coverage must continue through the last day of the "
                    "plan year. This bars removing the drug, raising its cost "
                    "sharing, or requiring a new prior authorization because of "
                    "a tier change, and the patient may not be switched if the "
                    "prescriber gives notice that the patient will stay on the "
                    "drug. Any formulary change that limits coverage needs at "
                    "least 60 days' notice to affected patients and "
                    "prescribers; there are exceptions when the FDA pulls the "
                    "drug or the manufacturer discontinues it. It applies to "
                    "policies entered into, amended, extended or renewed on or "
                    "after December 31, 2025."
                ),
                quote=(
                    "If subsection A of this section applies, the drug coverage "
                    "shall continue for a covered individual's specific "
                    "prescription drug through the last day of the covered "
                    "individual's health care plan year."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "CA": {
        BIOMARKER_TESTING: (
            StatePolicy(
                source="Cal. Health & Safety Code § 1367.667 and Cal. Ins. Code § 10123.209",
                url="https://california.public.law/codes/health_and_safety_code_section_1367.667",
                dated="Contracts and policies issued, amended or renewed on or after July 1, 2024",
                text=(
                    "California requires health care service plans and health "
                    "insurers to cover medically necessary biomarker testing to "
                    "diagnose, treat, appropriately manage or monitor a disease "
                    "or condition to guide treatment decisions, subject to "
                    "utilization review. Coverage must include tests that meet "
                    "any one listed standard, such as an FDA-labeled "
                    "indication, a Medicare national coverage determination, a "
                    "local determination by California's Medicare contractor, "
                    "or evidence-based clinical practice guidelines supported "
                    "by peer-reviewed literature. Specialized plans are "
                    "excluded, screening tests are not required by this law, "
                    "and Medi-Cal managed care is covered by a separate "
                    "statute."
                ),
                quote=(
                    "Biomarker testing shall be covered for the purposes of "
                    "diagnosis, treatment, appropriate management, or ongoing "
                    "monitoring of an enrollee’s disease or condition to guide "
                    "treatment decisions. Coverage shall include biomarker "
                    "tests that meet any of the following"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        STEP_THERAPY: (
            StatePolicy(
                source="California Health and Safety Code §§ 1367.206 and 1367.241 (health care service plans) and California Insurance Code §§ 10123.201 and 10123.191 (health insurers)",
                url="https://california.public.law/codes/health_and_safety_code_section_1367.206",
                dated="Updated January 1, 2024",
                text=(
                    "A health care service plan or health insurer must "
                    "expeditiously grant a step therapy exception when the "
                    "prescriber submits the necessary justification and "
                    "clinical documentation that the required drug is "
                    "inconsistent with good professional practice for the "
                    "patient. Grounds include that the required drug is "
                    "contraindicated or likely to cause harm, is expected to be "
                    "ineffective, was already tried and discontinued under "
                    "current or previous coverage, or is not clinically "
                    "appropriate, or that the patient is stable on the "
                    "prescribed drug. If the plan does not respond to a "
                    "completed request within 72 hours, or 24 hours in exigent "
                    "circumstances, the request is deemed approved; a plan may "
                    "still require an AB-rated generic, biosimilar or "
                    "interchangeable biologic first."
                ),
                quote=(
                    "A health care service plan shall expeditiously grant a "
                    "request for a step therapy exception within the applicable "
                    "time limit required by Section 1367.241 if a prescribing "
                    "provider submits necessary justification and supporting "
                    "clinical documentation"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        MID_YEAR_DRUG_CHANGE: (
            StatePolicy(
                source="Cal. Health & Safety Code § 1367.22",
                url="https://california.public.law/codes/health_and_safety_code_section_1367.22",
                dated="updated 2003-01-01",
                text=(
                    "A health care service plan that covers prescription drugs "
                    "may not limit or exclude coverage of a drug it previously "
                    "approved for an enrollee's medical condition if the plan's "
                    "prescribing provider continues to prescribe it and it is "
                    "appropriately prescribed and considered safe and effective "
                    "for that condition. The rule does not bar generic "
                    "substitution, copayments or deductibles, and it does not "
                    "cover off-label uses. It reaches health care service plans "
                    "(the plans regulated under the Health and Safety Code, "
                    "such as HMOs), and is not written as a limit on tier "
                    "changes."
                ),
                quote=(
                    "shall not limit or exclude coverage for a drug for an "
                    "enrollee if the drug previously had been approved for "
                    "coverage by the plan for a medical condition of the "
                    "enrollee and the plan’s prescribing provider continues to "
                    "prescribe the drug for the medical condition, provided "
                    "that the drug is appropriately prescribed and is "
                    "considered safe and effective"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        FERTILITY: (
            StatePolicy(
                source="Cal. Health & Safety Code § 1374.55; Cal. Ins. Code § 10119.6",
                url="https://california.public.law/codes/health_and_safety_code_section_1374.55",
                dated="January 1, 2026",
                text=(
                    "California requires large group health plans and policies "
                    "issued, amended, or renewed on or after January 1, 2026 to "
                    "cover the diagnosis and treatment of infertility and "
                    "fertility services, including up to three completed egg "
                    "retrievals with unlimited embryo transfers under American "
                    "Society for Reproductive Medicine guidelines. Small group "
                    "plans must only offer this coverage to the employer, which "
                    "does not have to buy it, and the section does not set a "
                    "requirement for individual plans. It does not apply to "
                    "religious employers or Medi-Cal managed care, and it does "
                    "not reach CalPERS coverage until July 1, 2027."
                ),
                quote=(
                    "shall provide coverage for the diagnosis and treatment of "
                    "infertility and fertility services, including a maximum of "
                    "three completed oocyte retrievals with unlimited embryo "
                    "transfers in accordance with the guidelines of the "
                    "American Society for Reproductive Medicine (ASRM)"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
            StatePolicy(
                source="Cal. Health & Safety Code § 1374.551",
                url="https://california.public.law/codes/health_and_safety_code_section_1374.551",
                dated="January 1, 2020",
                text=(
                    "For California health care service plans, standard "
                    "fertility preservation services are a basic health care "
                    "service when a covered treatment, such as surgery, "
                    "chemotherapy, or radiation, may directly or indirectly "
                    "cause infertility. They are not treated as part of the "
                    "separate infertility treatment benefit. The section does "
                    "not apply to Medi-Cal managed care contracts."
                ),
                quote=(
                    "When a covered treatment may directly or indirectly cause "
                    "iatrogenic infertility, standard fertility preservation "
                    "services are a basic health care service"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GROUND_AMBULANCE: (
            StatePolicy(
                source="Cal. Health & Safety Code § 1371.56 and Cal. Ins. Code § 10126.66",
                url="https://california.public.law/codes/health_and_safety_code_section_1371.56",
                dated="For contracts and policies issued, amended, or renewed on or after January 1, 2024",
                text=(
                    "When a patient receives covered services from a "
                    "noncontracting ground ambulance provider, the plan must "
                    "require the patient to pay no more than the in-network "
                    "cost-sharing amount, and the patient does not owe the "
                    "ambulance provider more than that. The plan must pay the "
                    "provider directly, at the local government's established "
                    "or approved rate if there is one, and the patient's "
                    "payment counts toward the deductible and the annual "
                    "out-of-pocket limit. The law is not limited to emergencies "
                    "and applies to state-regulated health care service plans "
                    "and health insurance policies; it does not apply to "
                    "Medi-Cal managed care plans."
                ),
                quote=(
                    "An enrollee shall not owe the noncontracting ground "
                    "ambulance provider more than the in-network cost-sharing "
                    "amount for services subject to this section."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "CO": {
        BIOMARKER_TESTING: (
            StatePolicy(
                source="Colo. Rev. Stat. § 10-16-104(28)",
                url="https://leg.colorado.gov/sites/default/files/2024a_124_signed.pdf",
                dated="Senate Bill 24-124 (2024); large employer plans issued or renewed on or after January 1, 2025",
                text=(
                    "Colorado requires large group health benefit plans to "
                    "cover biomarker testing to diagnose, treat, appropriately "
                    "manage or monitor a disease or condition when medical and "
                    "scientific evidence supports the test, including FDA "
                    "labeling, Medicare coverage determinations, nationally "
                    "recognized guidelines, consensus statements and "
                    "peer-reviewed studies. The statute reaches individual and "
                    "small group plans to the extent the coverage does not add "
                    "to the state's benchmark plan, and the Colorado Division "
                    "of Insurance said in Bulletin B-4.155 (November 19, 2025) "
                    "that it does not, so those plans must cover it too. The "
                    "law does not require screening tests, and a carrier may "
                    "require prior authorization."
                ),
                quote=(
                    "COVERAGE MUST INCLUDE BIOMARKER TESTING FOR DIAGNOSIS, "
                    "TREATMENT, APPROPRIATE MANAGEMENT, AND ONGOING MONITORING "
                    "OF A COVERED PERSON'S DISEASE OR CONDITION TO GUIDE "
                    "TREATMENT DECISIONS WHEN THE TEST IS SUPPORTED BY MEDICAL "
                    "AND SCIENTIFIC EVIDENCE"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        STEP_THERAPY: (
            StatePolicy(
                source="Colo. Rev. Stat. § 10-16-145",
                url="https://colorado.public.law/statutes/crs_10-16-145",
                dated="C.R.S. through Fall 2025",
                text=(
                    "A health insurance carrier or its pharmacy benefit manager "
                    "must grant a step therapy exception when the prescriber "
                    "submits justification, with clinical documentation if "
                    "needed, that the required drug is contraindicated or will "
                    "likely cause an adverse reaction or harm, that it is "
                    "ineffective based on the patient's clinical "
                    "characteristics, that the patient already tried it, or a "
                    "drug in the same class or with the same mechanism of "
                    "action, under the current or a previous plan and stopped "
                    "because it did not work or caused an adverse event, or "
                    "that the patient is stable on the prescribed drug after "
                    "going through step therapy or receiving an exception. The "
                    "carrier must decide within three business days, or 24 "
                    "hours in exigent circumstances, or the exception is deemed "
                    "granted. For serious mental illness, step therapy under a "
                    "health benefit plan may require trying only one other "
                    "drug."
                ),
                quote=(
                    "shall grant or deny a step-therapy exception request or an "
                    "appeal of a denial of a request within: (A) Three business "
                    "days after receipt of the request; or (B) In cases where "
                    "exigent circumstances exist, within twenty-four hours "
                    "after receipt of the request."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        MID_YEAR_DRUG_CHANGE: (
            StatePolicy(
                source="Colo. Rev. Stat. § 10-16-122.4",
                url="https://colorado.public.law/statutes/crs_10-16-122.4",
                dated="starting in 2024; C.R.S. 2024",
                text=(
                    "For individual market health benefit plans only, a carrier "
                    "or its pharmacy benefit manager may not remove a drug from "
                    "the formulary or move it to a higher cost-sharing tier "
                    "during the current plan year. With notice, exceptions "
                    "apply when the FDA questions the drug's safety or approves "
                    "it for sale without a prescription. A tier increase is "
                    "also allowed when a cheaper generic or biosimilar is "
                    "added, and a drug whose list price was over $500 and whose "
                    "net cost to the carrier rose 15 percent or more that year "
                    "may be replaced with a lower-cost equivalent. It does not "
                    "cover small or large group plans."
                ),
                quote=(
                    "shall not modify or apply a modification to the current "
                    "prescription drug formulary during the current plan year."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        FERTILITY: (
            StatePolicy(
                source="Colo. Rev. Stat. § 10-16-104(23)",
                url="https://colorado.public.law/statutes/crs_10-16-104",
                dated="2024 statutes",
                text=(
                    "Colorado requires large employer health benefit plans "
                    "issued or renewed on or after January 1, 2023 to cover the "
                    "diagnosis and treatment of infertility and standard "
                    "fertility preservation services, including three completed "
                    "egg retrievals with unlimited embryo transfers under "
                    "American Society for Reproductive Medicine guidelines. "
                    "Limits and cost sharing may not differ from those for "
                    "services unrelated to infertility, except as the law "
                    "specifies. The requirement reaches individual and small "
                    "group plans only twelve months after a federal finding "
                    "that the state need not pay the cost, and a religious "
                    "employer may request an exclusion."
                ),
                quote=(
                    "The coverage required by this subsection (23) includes "
                    "three completed oocyte retrievals with unlimited embryo "
                    "transfers in accordance with the guidelines of the ASRM, "
                    "using single embryo transfer when recommended and "
                    "medically appropriate."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GROUND_AMBULANCE: (
            StatePolicy(
                source="Colo. Ins. Reg. 4-2-66, 3 CCR 702-4, under C.R.S. § 10-16-704(5.5)(d)",
                url="https://doi.colorado.gov/sites/doi/files/documents/Regulation-4-2-66-Concerning-Payment-Methodology-For-Non-Contracted-Service-Agencies.pdf",
                dated="Effective April 15, 2020",
                text=(
                    "For emergency ambulance services from a non-contracted "
                    "private ambulance agency, the carrier must pay 325 percent "
                    "of the Medicare rate, including mileage, or the rate in "
                    "the agency's contract with a local government. The patient "
                    "is responsible only for the in-network deductible, "
                    "coinsurance, or copayment. The rule applies to individual, "
                    "small group, and large group health benefit plans; it does "
                    "not apply to publicly funded ambulance providers, such as "
                    "those run by a fire district or municipality, or to "
                    "non-emergency trips."
                ),
                quote=(
                    "Covered persons shall only be responsible for the "
                    "applicable in-network deductible, coinsurance, and/or "
                    "copayment they would be required to pay for in-network "
                    "emergency ambulance services."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "CT": {
        BIOMARKER_TESTING: (
            StatePolicy(
                source="Conn. Gen. Stat. §§ 38a-492y and 38a-518y",
                url="https://www.cga.ct.gov/2026/sup/chap_700c.htm",
                dated="Policies issued, renewed, amended or continued on or after January 1, 2026",
                text=(
                    "Connecticut requires individual and group health insurance "
                    "policies to cover biomarker testing to diagnose, treat, "
                    "appropriately manage or monitor a disease or condition "
                    "when the test has clinical utility shown by medical and "
                    "scientific evidence, such as FDA approval or labeling, "
                    "Medicare coverage determinations, or nationally recognized "
                    "clinical practice guidelines. If prior authorization is "
                    "required, the plan must decide within seven days, or "
                    "within seventy-two hours when the provider says the "
                    "request is urgent. A policy may require an in-network "
                    "clinical laboratory."
                ),
                quote=(
                    "shall provide coverage for biomarker testing for the "
                    "purpose of diagnosis, treatment, appropriate management or "
                    "ongoing monitoring of an insured's disease or condition, "
                    "provided such biomarker testing provides clinical utility "
                    "as demonstrated by medical and scientific evidence"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        STEP_THERAPY: (
            StatePolicy(
                source="Conn. Gen. Stat. §§ 38a-510 (individual policies) and 38a-544 (group policies)",
                url="https://prdext2.cga.ct.gov/2025/act/pa/pdf/2025PA-00094-R00SB-00010-PA.pdf",
                dated="Amended effective January 1, 2026 (Public Act 25-94)",
                text=(
                    "An insurer must expeditiously grant an override of step "
                    "therapy when the treating provider demonstrates that the "
                    "required drug regimen was ineffective for the patient in "
                    "the past, is expected to be ineffective, will or will "
                    "likely cause an adverse reaction or physical harm, or is "
                    "not in the patient's best interest based on medical "
                    "necessity. Step therapy may not be required for more than "
                    "30 days for any drug, and may not be required at all for "
                    "schizophrenia, major depressive disorder or bipolar "
                    "disorder, or for FDA-indicated drugs for stage IV "
                    "metastatic cancer, multiple sclerosis or rheumatoid "
                    "arthritis. The law covers individual and group health "
                    "insurance policies issued or renewed in Connecticut that "
                    "cover prescription drugs; it sets no fixed number of hours "
                    "for the decision."
                ),
                quote=(
                    "an override request shall be expeditiously granted when an "
                    "insured's treating health care provider demonstrates that "
                    "the drug regimen required under step therapy (A) has been "
                    "ineffective in the past for treatment of the insured's "
                    "medical condition"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        MID_YEAR_DRUG_CHANGE: (
            StatePolicy(
                source="Conn. Gen. Stat. § 38a-477jj",
                url="https://www.cga.ct.gov/current/pub/chap_700c.htm#sec_38a-477jj",
                dated="eff. 2022-01-01",
                text=(
                    "A health carrier may not remove a drug from its formulary "
                    "during a plan year, or move it to a tier with higher cost "
                    "sharing during a plan year unless the in-network cost is "
                    "$40 or less per prescription per month. A drug may be "
                    "removed on at least 90 days' notice to the patient and "
                    "treating physician if the FDA questions its safety or "
                    "approves it for sale without a prescription, and a "
                    "brand-name drug may move to a higher tier when a generic "
                    "alternative is added at lower cost sharing. In the FDA "
                    "safety case the drug stays covered if the treating "
                    "physician states in writing that it remains medically "
                    "necessary. Grandfathered plans are excluded."
                ),
                quote=(
                    "Remove a prescription drug from the drug formulary or list "
                    "of covered drugs during a plan year; or"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
            StatePolicy(
                source="Conn. Gen. Stat. §§ 38a-492f (individual) and 38a-518f (group)",
                url="https://www.cga.ct.gov/current/pub/chap_700c.htm#sec_38a-492f",
                dated="eff. 2013-01-01",
                text=(
                    "An individual or group health insurance policy that covers "
                    "outpatient drugs may not deny coverage of a drug the "
                    "insurer has dropped from its list of covered drugs if the "
                    "patient was using it for a chronic illness and it was "
                    "covered under the policy before it was dropped. The "
                    "attending health care provider must state in writing, "
                    "after the removal, that the drug is medically necessary "
                    "and why it is more medically beneficial than the drugs on "
                    "the list. The policy's usual terms and conditions still "
                    "apply."
                ),
                quote=(
                    "shall not deny coverage for an insured for any drug that "
                    "the insurer removes from its list of covered drugs, or "
                    "otherwise ceases to provide coverage for, if (1) the "
                    "insured was using the drug for the treatment of a chronic "
                    "illness prior to the removal or cessation of coverage"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        FERTILITY: (
            StatePolicy(
                source="Conn. Gen. Stat. §§ 38a-509 and 38a-536, as amended by Public Act 26-33",
                url="https://www.cga.ct.gov/current/pub/chap_700c.htm",
                dated="amended effective January 1, 2027",
                text=(
                    "Connecticut requires individual and group health insurance "
                    "policies to cover medically necessary expenses for the "
                    "diagnosis and treatment of infertility, including "
                    "ovulation induction, intrauterine insemination, and in "
                    "vitro fertilization (IVF). A policy may limit lifetime "
                    "coverage to four cycles of ovulation induction, three of "
                    "intrauterine insemination, and two of IVF or similar "
                    "transfers, and may require less expensive covered "
                    "treatment first unless the doctor finds it is likely to "
                    "fail. A broader definition of infertility took effect "
                    "January 1, 2027, and religious employers may be issued a "
                    "policy without this coverage."
                ),
                quote=(
                    "shall provide coverage for the medically necessary "
                    "expenses for the diagnosis and treatment of infertility, "
                    "including, but not limited to, ovulation induction, "
                    "intrauterine insemination, in-vitro fertilization, uterine "
                    "embryo lavage, embryo transfer"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "DC": {
        FERTILITY: (
            StatePolicy(
                source="D.C. Code § 31-3834.06",
                url="https://code.dccouncil.gov/us/dc/council/code/sections/31-3834.06",
                dated="amended October 2, 2026",
                text=(
                    "Since January 1, 2025, health insurers in the District of "
                    "Columbia offering large group, small group, or individual "
                    "health benefit plans must cover the diagnosis and "
                    "treatment of infertility, including in vitro fertilization "
                    "and standard fertility preservation services. Plans must "
                    "cover at least three complete egg retrievals with "
                    "unlimited embryo transfers under American Society for "
                    "Reproductive Medicine guidelines, and may not set limits "
                    "based solely on arbitrary factors such as number of "
                    "attempts, dollar amounts, or age. The individual and small "
                    "group requirement would not apply if the District is "
                    "required to pay its cost for plan years starting in 2028 "
                    "or later."
                ),
                quote=(
                    "shall provide coverage for the diagnosis and treatment of "
                    "infertility, including in vitro fertilization and standard "
                    "fertility preservation services"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "DE": {
        BIOMARKER_TESTING: (
            StatePolicy(
                source="Senate Substitute 1 for Senate Bill 120 (85 Del. Laws c. 484)",
                url="https://legis.delaware.gov/BillDetail/143060",
                dated="policies issued or renewed after December 31, 2027",
                text=(
                    "Delaware requires individual and group plans issued or "
                    "renewed after December 31, 2027 to cover biomarker testing "
                    "when medical and scientific evidence supports the test. A "
                    "plan that has not renewed since then is not yet bound. The "
                    "law does not require screening tests or investigational "
                    "tests, and a plan may still use utilization management."
                ),
                quote=(
                    "This Act requires that individual, group, State employee, "
                    "and public assistance insurance plans provide coverage for "
                    "biomarker testing, when the test is supported by medical "
                    "and scientific evidence."
                ),
                checked=datetime.date(2027, 1, 2),
                starts=datetime.date(2028, 1, 1),
            ),
        ),
        STEP_THERAPY: (
            StatePolicy(
                source="Del. Code tit. 18, §§ 3381 (individual) and 3591 (group)",
                url="https://delcode.delaware.gov/title18/c033/sc02/index.html",
                dated="",
                text=(
                    "An insurer or health plan must expeditiously grant a step "
                    "therapy exception if the required drug is contraindicated "
                    "or will likely cause an adverse reaction or harm, it is "
                    "expected to be ineffective based on the patient's known "
                    "clinical characteristics, the patient already tried it, or "
                    "a drug in the same class or with the same mechanism of "
                    "action, under the current or a previous plan and stopped "
                    "because it did not work or caused an adverse event, it is "
                    "not in the patient's best interest based on medical "
                    "necessity, or the patient is stable on the prescribed "
                    "drug. The plan must decide within 2 business days of the "
                    "provider's request, or 24 hours in an emergency, or the "
                    "exception is deemed granted. The same rules appear in "
                    "Delaware's individual and its group health insurance "
                    "chapters, and a plan may still require a generic, "
                    "interchangeable or biosimilar product first."
                ),
                quote=(
                    "A step therapy exception determination shall be "
                    "expeditiously granted in any one of the following "
                    "circumstances: (1) The required prescription drug is "
                    "contraindicated or will likely cause an adverse reaction "
                    "by or physical or mental harm to the patient."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        FERTILITY: (
            StatePolicy(
                source="Del. Code tit. 18, §§ 3342 and 3556",
                url="https://delcode.delaware.gov/title18/c035/sc03/index.html",
                dated="",
                text=(
                    "Delaware requires individual and group health insurance "
                    "policies to cover fertility care services, including in "
                    "vitro fertilization (IVF) for people with infertility and "
                    "standard fertility preservation for people whose medically "
                    "necessary treatment may cause infertility. Coverage "
                    "includes six completed egg retrievals per lifetime with "
                    "unlimited embryo transfers, with IVF retrievals completed "
                    "before age 45 and transfers before age 50, and no more "
                    "than three cycles of ovulation induction or insemination "
                    "may be required before IVF. For group coverage, employers "
                    "with fewer than 50 employees are exempt and a religious "
                    "employer may request an exclusion."
                ),
                quote=(
                    "shall include coverage for fertility care services, "
                    "including in vitro fertilization services for individuals "
                    "who suffer from a disease or condition that results in the "
                    "inability to procreate or to carry a pregnancy to live "
                    "birth and standard fertility preservation services for "
                    "individuals who must undergo medically necessary treatment "
                    "that may cause iatrogenic infertility."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GROUND_AMBULANCE: (
            StatePolicy(
                source="18 Del. C. §§ 3349 and 3565; 18 Del. Admin. Code 1316",
                url="https://delcode.delaware.gov/title18/c033/sc01/index.html",
                dated="",
                text=(
                    "Individual and group health policies must cover emergency "
                    "care services from non-network providers at an agreed-upon "
                    "or negotiated rate, and if the insurer and provider cannot "
                    "agree, the rate is set by arbitration and the provider may "
                    "not balance bill the patient. The Insurance Department's "
                    "regulation defines emergency care services to include "
                    "covered transportation of a patient to a hospital "
                    "emergency facility for an emergency medical condition, "
                    "when medical necessity criteria are met. The law applies "
                    "to policies that use provider networks and does not apply "
                    "to services from a volunteer fire department; ordinary "
                    "deductibles and copayments still apply."
                ),
                quote=(
                    "In the event that the provider of emergency services and "
                    "the insurer cannot agree upon the appropriate rate, the "
                    "provider shall be entitled to those charges and rates "
                    "allowed by the Insurance Commissioner or the "
                    "Commissioner’s designee following an arbitration of the "
                    "dispute."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "FL": {
        STEP_THERAPY: (
            StatePolicy(
                source="Fla. Stat. § 627.42393",
                url="https://www.leg.state.fl.us/statutes/index.cfm?App_mode=Display_Statute&URL=0600-0699/0627/Sections/0627.42393.html",
                dated="Last amended 2023 (ch. 2023-29)",
                text=(
                    "A health insurer may not require step therapy for a "
                    "covered drug if the patient was already approved for that "
                    "drug by completing another health plan's step therapy "
                    "protocol and provides documentation from that plan showing "
                    "it paid for the drug during the 90 days before the "
                    "request. The insurer must also publish a procedure for "
                    "requesting an exemption and appealing a denial, must "
                    "decide within a reasonable time, and must explain any "
                    "denial in writing with the clinical rationale. The law "
                    "applies to major medical individual and group policies; it "
                    "does not list medical grounds on which an exemption must "
                    "be granted."
                ),
                quote=(
                    "The insured has previously been approved to receive the "
                    "prescription drug through the completion of a step-therapy "
                    "protocol required by a separate health coverage plan"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        MID_YEAR_DRUG_CHANGE: (
            StatePolicy(
                source="Fla. Stat. § 626.8825(2)(h)",
                url="https://www.leg.state.fl.us/statutes/index.cfm?App_mode=Display_Statute&URL=0600-0699/0626/Sections/0626.8825.html",
                dated="benefits covered on or after 2024-01-01",
                text=(
                    "Contracts between a pharmacy benefit manager and a health "
                    "insurer or HMO must require that, when the formulary is "
                    "revised during a plan year, the affected drug continues to "
                    "be provided to the patient at the same cost for 60 days "
                    "after the patient is notified. This is a 60-day continuity "
                    "period, not a ban on the change. It does not apply if the "
                    "drug is now sold over the counter, was withdrawn by the "
                    "manufacturer, or was recalled and is no longer sold."
                ),
                quote=(
                    "upon revising its formulary of covered prescription drugs "
                    "during a plan year, provide a 60-day continuity-of-care "
                    "period in which the covered prescription drug that is "
                    "being revised from the formulary continues to be provided "
                    "at the same cost for the patient for a period of 60 days."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GROUND_AMBULANCE: (
            StatePolicy(
                source="Fla. Stat. §§ 641.513 and 641.3154",
                url="https://www.leg.state.fl.us/statutes/index.cfm?App_mode=Display_Statute&URL=0600-0699/0641/Sections/0641.513.html",
                dated="2026 Florida Statutes",
                text=(
                    "A health maintenance organization may not require prior "
                    "authorization for prehospital transport or treatment or "
                    "for emergency services, and it must pay a provider with no "
                    "HMO contract the lesser of the provider's charges, the "
                    "usual and customary charges in the community, or a "
                    "mutually agreed charge. When the HMO is liable for "
                    "services, the subscriber is not liable to the provider for "
                    "those fees, whether or not the provider has a contract "
                    "with the HMO. These sections apply to HMO coverage only, "
                    "not to PPO or other insurance policies, and do not reach "
                    "non-emergency trips."
                ),
                quote=(
                    "In providing for emergency services and care as a covered "
                    "service, a health maintenance organization may not:(a) "
                    "Require prior authorization for the receipt of prehospital "
                    "transport or treatment or for emergency services and care."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "GA": {
        BIOMARKER_TESTING: (
            StatePolicy(
                source="O.C.G.A. § 33-24-59.33",
                url="https://codes.findlaw.com/ga/title-33-insurance/ga-code-sect-33-24-59-33/",
                dated="Policies renewed or issued on or after July 1, 2023",
                text=(
                    "Georgia requires individual and group health benefit "
                    "policies that provide major medical benefits to cover "
                    "biomarker testing to diagnose, treat, appropriately manage "
                    "or monitor a disease or condition when medical and "
                    "scientific evidence supports the test. That evidence "
                    "includes FDA labeling, Medicare national or local coverage "
                    "determinations, and nationally recognized clinical "
                    "practice guidelines and consensus statements. The plan "
                    "must limit disruptions in care, such as repeat biopsies, "
                    "and must offer a clear process to ask for an exception or "
                    "appeal."
                ),
                quote=(
                    "All health benefit policies renewed or issued on or after "
                    "July 1, 2023, shall include coverage for biomarker testing "
                    "as provided in this Code section."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        STEP_THERAPY: (
            StatePolicy(
                source="O.C.G.A. § 33-24-59.25",
                url="https://www.legis.ga.gov/api/legislation/document/20192020/184769",
                dated="Applies to plans issued or renewed on or after January 1, 2020 (HB 63, 2019)",
                text=(
                    "A health benefit plan must grant a step therapy exception "
                    "when the prescriber's justification and any needed "
                    "documentation support that the required drug is "
                    "contraindicated or will cause an adverse reaction or harm, "
                    "is expected to be ineffective, or was tried (or a drug in "
                    "the same class or with the same mechanism of action was "
                    "tried) under the current or immediately preceding plan and "
                    "stopped because it did not work or caused an adverse "
                    "event, or that the patient is doing well on a drug covered "
                    "by the current or immediately preceding plan and the "
                    "change is expected to be ineffective or harmful. The plan "
                    "must decide within two business days, or 24 hours in an "
                    "urgent situation, or the exception is deemed approved. The "
                    "law does not apply to Medicaid or PeachCare for Kids "
                    "coverage, and a plan may still require an AB-rated generic "
                    "or interchangeable biologic first."
                ),
                quote=(
                    "A step therapy exception shall be granted by a health "
                    "benefit plan if the prescribing provider's submitted "
                    "justification and supporting clinical documentation, if "
                    "needed, is completed and determined to support such "
                    "provider's statement"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        FERTILITY: (
            StatePolicy(
                source="O.C.G.A. § 33-24-59.34 (House Bill 94 of 2025)",
                url="https://www.legis.ga.gov/api/legislation/document/20252026/239067",
                dated="2025",
                text=(
                    "Georgia requires individual and group health benefit "
                    "policies issued or renewed after January 1, 2026 to cover "
                    "standard fertility preservation services when medically "
                    "necessary treatment for cancer, sickle cell disease, or "
                    "lupus may directly or indirectly cause infertility. "
                    "Coverage includes evaluation, laboratory assessments, "
                    "medications, and storage of eggs or sperm for up to one "
                    "year; plans may set age restrictions and a lifetime limit "
                    "per procedure. The law does not require coverage of "
                    "infertility treatment such as in vitro fertilization, and "
                    "it excludes policies executed by the state."
                ),
                quote=(
                    "Every health benefit policy renewed or issued after "
                    "January 1, 2026, shall include coverage for expenses for "
                    "standard fertility preservation services when a medically "
                    "necessary treatment may directly or indirectly cause "
                    "iatrogenic infertility in any covered person."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GROUND_AMBULANCE: (
            StatePolicy(
                source="O.C.G.A. § 33-20E-23, as amended by 2026 Ga. H.B. 506",
                url="https://www.legis.ga.gov/api/legislation/document/20252026/249063",
                dated="Effective January 1, 2027",
                text=(
                    "A healthcare plan must treat emergency ground ambulance "
                    "transport as a covered service when a first responder "
                    "requests it, and the patient's copayment, coinsurance, or "
                    "deductible for an out-of-network ambulance may not exceed "
                    "the in-network amount. Payment under the law releases the "
                    "patient from any further payment other than that cost "
                    "sharing. The plan must pay at least the locally set rate "
                    "or, if there is none, the lesser of 325 percent of "
                    "Medicare or billed charges. The law includes ambulance "
                    "agencies run by local governments, covers emergency "
                    "transport only, and excludes air ambulances; the minimum "
                    "payment rate does not apply to state healthcare plans."
                ),
                quote=(
                    "Any copayment, coinsurance, or deductible paid for covered "
                    "service provided by an out-of-network ambulance provider "
                    "shall not exceed the amount of a copayment, coinsurance, "
                    "or deductible amount owed for similar service provided by "
                    "an ambulance provider that belongs to the provider network "
                    "in a healthcare plan."
                ),
                checked=datetime.date(2027, 1, 2),
                starts=datetime.date(2027, 1, 1),
            ),
        ),
    },
    "HI": {
        FERTILITY: (
            StatePolicy(
                source="Haw. Rev. Stat. § 431:10A-116.5",
                url="https://data.capitol.hawaii.gov/hrscurrent/Vol09_Ch0431-0435H/HRS0431/HRS_0431-0010A-0116_0005.htm",
                dated="",
                text=(
                    "Hawaii requires individual and group health insurance "
                    "policies that provide pregnancy-related benefits to "
                    "include a one-time benefit for outpatient expenses of in "
                    "vitro fertilization, to the same extent as other "
                    "pregnancy-related benefits. The patient must have a "
                    "five-year history of infertility with a spouse or "
                    "infertility tied to a listed condition such as "
                    "endometriosis or blocked fallopian tubes, must use the "
                    "spouse's sperm, and must first have been unsuccessful with "
                    "other covered infertility treatments. The same benefit is "
                    "required of health maintenance organizations."
                ),
                quote=(
                    "shall include in addition to any other benefits for "
                    "treating infertility, a one-time only benefit for all "
                    "outpatient expenses arising from in vitro fertilization "
                    "procedures performed on the insured or the insured's "
                    "dependent spouse"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
            StatePolicy(
                source="Hawaii Act 218 of 2026 (House Bill 1864), adding sections to Haw. Rev. Stat. chs. 431 and 432",
                url="https://data.capitol.hawaii.gov/sessions/session2026/bills/GM1320_.PDF",
                dated="July 9, 2026",
                text=(
                    "Hawaii requires individual and group health insurance "
                    "policies, hospital and medical service plan contracts, and "
                    "health maintenance organization plans issued or renewed "
                    "after December 31, 2026 to cover standard fertility "
                    "preservation services when medically necessary treatment "
                    "may directly or indirectly cause infertility. The law "
                    "defines that treatment as cancer-related treatment with a "
                    "likely side effect of infertility. It does not require "
                    "coverage of cryopreservation storage, donor eggs, or "
                    "surrogacy, and it does not itself require in vitro "
                    "fertilization coverage."
                ),
                quote=(
                    "Each individual or group policy of accident and health or "
                    "sickness insurance issued or renewed in the State after "
                    "December 31, 2026, shall provide to the policyholder, or "
                    "any dependent of the policyholder who is covered under the "
                    "policy, coverage for standard fertility preservation "
                    "services"
                ),
                checked=datetime.date(2027, 1, 2),
                starts=datetime.date(2027, 1, 1),
            ),
        ),
    },
    "IA": {
        BIOMARKER_TESTING: (
            StatePolicy(
                source="Iowa Code § 514C.36",
                url="https://www.legis.iowa.gov/docs/code/514C.pdf",
                dated="Plans issued, continued or renewed on or after January 1, 2025; Iowa Code 2027",
                text=(
                    "Iowa requires health plans to cover biomarker testing to "
                    "diagnose, treat, appropriately manage or monitor a disease "
                    "or condition when the test has demonstrated clinical "
                    "utility, which FDA labeling, Medicare national or local "
                    "coverage determinations, or nationally recognized clinical "
                    "practice guidelines and consensus statements can show. The "
                    "law reaches individual and group health insurance, "
                    "hospital and medical service contracts, HMO contracts and "
                    "public employee plans, and also Medicaid and its managed "
                    "care organizations. Limited coverage such as accident-only "
                    "and short-term policies is excluded."
                ),
                quote=(
                    "provide coverage for biomarker testing for the purposes of "
                    "diagnosing, treating, appropriately managing, or "
                    "monitoring a disease or condition in a covered person when "
                    "the biomarker testing has demonstrated clinical utility"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        STEP_THERAPY: (
            StatePolicy(
                source="Iowa Code § 514F.7",
                url="https://www.legis.iowa.gov/docs/code/514F.7.pdf",
                dated="Iowa Code 2027",
                text=(
                    "A health carrier must approve a step therapy override if "
                    "the required drug is contraindicated under its prescribing "
                    "information or is likely to cause harm because of a "
                    "documented adverse event or medical condition, is expected "
                    "to be ineffective, was already tried at an equivalent dose "
                    "under the current or a previous plan and stopped for lack "
                    "of effectiveness, or if the patient is having a positive "
                    "outcome on the prescribed drug under the current or a "
                    "previous plan. The carrier must decide within the time "
                    "limits that apply to drug prior authorization, which state "
                    "law caps at 72 hours for urgent claims and five calendar "
                    "days for nonurgent claims. The law applies to carriers "
                    "subject to Iowa insurance regulation and not to Medicaid "
                    "managed care organizations."
                ),
                quote=(
                    "A step therapy override exception shall be approved by a "
                    "health carrier, health benefit plan, or utilization review "
                    "organization if any of the following circumstances apply:"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        MID_YEAR_DRUG_CHANGE: (
            StatePolicy(
                source="Iowa Code § 514F.9",
                url="https://www.legis.iowa.gov/docs/code/2026/514F.9.pdf",
                dated="plans issued or renewed on or after 2025-01-01; Iowa Code 2026",
                text=(
                    "A health carrier may not limit or exclude coverage of a "
                    "drug for a covered person who is medically stable on it, "
                    "as determined by the prescriber, if the carrier previously "
                    "approved the drug and it was prescribed for the condition "
                    "within the previous six months. Coverage must continue "
                    "through the end of the plan year or of the person's "
                    "eligibility, whichever is earlier, and removing the drug, "
                    "moving it to a more restrictive tier, or raising its cost "
                    "sharing is barred. Exceptions cover FDA safety statements, "
                    "manufacturer discontinuance, generic equivalents and "
                    "interchangeable biological products. Medicaid and Hawki "
                    "managed care are excluded."
                ),
                quote=(
                    "shall not limit or exclude coverage of a prescription drug "
                    "for any covered person who is medically stable on such "
                    "drug as determined by the prescribing health care "
                    "professional, if all of the following apply"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "ID": {
        MID_YEAR_DRUG_CHANGE: (
            StatePolicy(
                source="Idaho Code § 41-349(11)(h)",
                url="https://legislature.idaho.gov/statutesrules/idstat/Title41/T41CH3/SECT41-349/",
                dated="am. 2024, ch. 247",
                text=(
                    "Contracts between a pharmacy benefit manager and a "
                    "pharmacy benefits plan must require, to the extent the law "
                    "allows, that when the formulary is revised during a plan "
                    "year the affected drug continues to be provided to the "
                    "patient at the same cost for 90 days after the patient is "
                    "notified. This is a 90-day continuity period, not a ban on "
                    "the change. It does not apply to specialty drugs as the "
                    "law defines them, or if the drug is sold over the counter, "
                    "was withdrawn or recalled, or has an FDA-approved generic, "
                    "biosimilar or interchangeable biologic."
                ),
                quote=(
                    "provide a ninety (90) day continuity-of-care period in "
                    "which the covered prescription drug that is being revised "
                    "from the formulary continues to be provided at the same "
                    "cost for the patient for a period of ninety (90) days."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "IL": {
        BIOMARKER_TESTING: (
            StatePolicy(
                source="215 ILCS 5/356z.46",
                url="https://www.ilga.gov/Documents/legislation/ilcs/documents/021500050K356z.46.htm",
                dated="policies issued or renewed on or after January 1, 2022",
                text=(
                    "Illinois requires group and individual health policies and "
                    "managed care plans to cover biomarker testing to diagnose, "
                    "treat, appropriately manage or monitor a disease or "
                    "condition when medical and scientific evidence supports "
                    "the test. That evidence includes FDA labeling, Medicare "
                    "national coverage determinations, nationally recognized "
                    "clinical practice guidelines and consensus statements. The "
                    "test should be done without needless repeat biopsies or "
                    "delays."
                ),
                quote=(
                    "Biomarker testing must be covered for the purposes of "
                    "diagnosis, treatment, appropriate management, or ongoing "
                    "monitoring of an enrollee's disease or condition when the "
                    "test is supported by medical and scientific evidence"
                ),
                checked=datetime.date(2027, 1, 2),
                ends=datetime.date(2027, 12, 31),
            ),
            StatePolicy(
                source="215 ILCS 5/356z.46",
                url="https://www.ilga.gov/Documents/legislation/ilcs/documents/021500050K356z.46.htm",
                dated="as amended by P.A. 104-731 for policies issued or renewed on or after January 1, 2028",
                text=(
                    "Illinois requires group and individual health policies and "
                    "managed care plans to cover biomarker testing to diagnose, "
                    "treat, appropriately manage or monitor a disease or "
                    "condition when medical and scientific evidence supports "
                    "the test. For policies issued or renewed on or after "
                    "January 1, 2028, any one of these is enough: FDA labeling, "
                    "warnings on an FDA-approved drug label, a Medicare "
                    "national or local coverage determination, nationally "
                    "recognized clinical practice guidelines, or a consensus "
                    "statement."
                ),
                quote=(
                    "The changes made to this Section by this amendatory Act of "
                    "the 104th General Assembly apply to policies, contracts, "
                    "and certificates of insurance amended, delivered, issued, "
                    "or renewed on or after January 1, 2028."
                ),
                checked=datetime.date(2027, 1, 2),
                starts=datetime.date(2028, 1, 1),
            ),
            StatePolicy(
                source="215 ILCS 5/356u.10",
                url="https://www.ilga.gov/Documents/legislation/ilcs/documents/021500050K356u.10.htm",
                dated="group policies issued or renewed after January 1, 2026",
                text=(
                    "Illinois requires group health policies and managed care "
                    "plans to cover genetic testing for an inherited gene "
                    "mutation for a person with a personal or family history of "
                    "cancer, when a health care professional recommends it "
                    "under current guidelines such as those of the National "
                    "Comprehensive Cancer Network. The patient may not be "
                    "charged more than $50 for the test, except where that "
                    "would disqualify a high-deductible plan from a health "
                    "savings account. The section does not reach individual "
                    "policies."
                ),
                quote=(
                    "shall provide coverage for clinical genetic testing for an "
                    "inherited gene mutation for individuals with a personal or "
                    "family history of cancer, as recommended by a health care "
                    "professional"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        STEP_THERAPY: (
            StatePolicy(
                source="215 ILCS 134/87(f)",
                url="https://www.ilga.gov/Documents/legislation/ilcs/documents/021501340K87.htm",
                dated="beginning January 1, 2026",
                text=(
                    "Since January 1, 2026, Illinois does not allow step "
                    "therapy: no utilization review program, policy, contract "
                    "or formulary may impose it. A plan may still have a "
                    "pharmacist substitute an equivalent generic or an "
                    "interchangeable biologic."
                ),
                quote=(
                    "Beginning January 1, 2026, no utilization review program "
                    "or any policy, contract, certificate, evidence of "
                    "coverage, or formulary shall impose step therapy "
                    "requirements."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        MID_YEAR_DRUG_CHANGE: (
            StatePolicy(
                source="215 ILCS 134/25(a)(3)",
                url="https://www.ilga.gov/Documents/legislation/ilcs/documents/021501340K25.htm",
                dated="as amended effective January 1, 2025",
                text=(
                    "During the plan year, an Illinois health care plan may not "
                    "remove a drug from its formulary or worsen its cost tier "
                    "without at least 60 days' notice to the patients taking it "
                    "and their prescribers. If the prescriber then certifies "
                    "that the drug is medically necessary for the patient, the "
                    "plan must keep covering it on that statement alone, and "
                    "may not raise the patient's cost or move it to a more "
                    "restrictive tier. Exceptions cover FDA safety statements, "
                    "discontinued or withdrawn drugs, and generic or "
                    "interchangeable biologic substitution."
                ),
                quote=(
                    "a health care plan shall authorize coverage for the drug "
                    "prescribed based solely on the prescribing provider's "
                    "assertion that coverage is medically necessary"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        FERTILITY: (
            StatePolicy(
                source="215 ILCS 5/356m",
                url="https://www.ilga.gov/Documents/legislation/ilcs/documents/021500050K356m.htm",
                dated="applies to policies from January 1, 2026",
                text=(
                    "Illinois requires group health insurance policies and "
                    "health maintenance organization plans that provide "
                    "pregnancy-related benefits, issued or renewed on or after "
                    "January 1, 2026, to cover the diagnosis and treatment of "
                    "infertility, including in vitro fertilization and genetic "
                    "testing of embryos before implantation. The care must be "
                    "medically appropriate under recognized professional "
                    "guidelines and performed at a facility that is a member in "
                    "good standing of the Society for Assisted Reproductive "
                    "Technology. The section does not require this coverage in "
                    "individual policies, and religious institutions and "
                    "organizations that object may be excluded."
                ),
                quote=(
                    "unless the policy contains coverage for the diagnosis and "
                    "treatment of infertility, including, but not limited to, "
                    "in vitro fertilization, uterine embryo lavage, embryo "
                    "transfer, artificial insemination, gamete intrafallopian "
                    "tube transfer, zygote intrafallopian tube transfer, "
                    "surgical sperm extraction procedures, and low tubal ovum "
                    "transfer."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
            StatePolicy(
                source="215 ILCS 5/356z.32",
                url="https://www.ilga.gov/Documents/legislation/ilcs/documents/021500050K356z.32.htm",
                dated="July 12, 2019",
                text=(
                    "Illinois requires individual and group health insurance "
                    "policies, and health maintenance organizations, to cover "
                    "medically necessary expenses for standard fertility "
                    "preservation services when a necessary medical treatment "
                    "may directly or indirectly cause infertility. An insurer "
                    "may not decide coverage based on factors such as age, sex, "
                    "sexual orientation, marital status, or expected length of "
                    "life. The requirement would stop applying to private plans "
                    "if the federal government required the state to pay its "
                    "cost."
                ),
                quote=(
                    "must provide coverage for medically necessary expenses for "
                    "standard fertility preservation services when a necessary "
                    "medical treatment may directly or indirectly cause "
                    "iatrogenic infertility to an enrollee."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GROUND_AMBULANCE: (
            StatePolicy(
                source="215 ILCS 5/356z.3a(b-10)",
                url="https://www.ilga.gov/Documents/legislation/ilcs/documents/021500050K356z.3a.htm",
                dated="policies issued or renewed on or after January 1, 2027",
                text=(
                    "Illinois requires group and individual health policies "
                    "issued or renewed on or after January 1, 2027 to cover "
                    "emergency and urgent ground ambulance service. When the "
                    "ambulance is out of network, the insurer must make sure "
                    "the patient pays no more than they would for one in the "
                    "network. The insurer pays the provider directly, at the "
                    "local government's rate where there is one. It covers "
                    "emergency and urgent trips."
                ),
                quote=(
                    "Any group or individual policy of accident and health "
                    "insurance amended, delivered, issued, or renewed on or "
                    "after January 1, 2027 shall provide coverage for both "
                    "emergency ground ambulance service and urgent ground "
                    "ambulance service."
                ),
                checked=datetime.date(2027, 1, 2),
                starts=datetime.date(2027, 1, 1),
            ),
        ),
    },
    "IN": {
        BIOMARKER_TESTING: (
            StatePolicy(
                source="Ind. Code § 27-8-14.3-10",
                url="https://iga.in.gov/ic/2025/Title_27.pdf",
                dated="Added by P.L. 37-2024; Indiana Code 2025",
                text=(
                    "Indiana requires health plans to cover biomarker testing "
                    "to diagnose, treat, appropriately manage or monitor a "
                    "disease or condition when medical and scientific evidence "
                    "supports the test, including FDA labeling, Medicare "
                    "national or local coverage determinations, and nationally "
                    "recognized clinical practice guidelines or consensus "
                    "statements. The law reaches accident and sickness "
                    "insurance policies, HMO contracts, state employee plans "
                    "and Medicaid risk-based managed care, and it does not "
                    "require screening tests. If prior authorization applies, "
                    "the plan must decide within five business days, or "
                    "forty-eight hours if urgent."
                ),
                quote=(
                    "A health plan shall provide coverage for biomarker testing "
                    "for the purposes of diagnosis, treatment, appropriate "
                    "management, or ongoing monitoring of an enrollee's disease "
                    "or condition when biomarker testing is supported by "
                    "medical and scientific evidence"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        STEP_THERAPY: (
            StatePolicy(
                source="Ind. Code §§ 27-8-5-30 (accident and sickness policies) and 27-13-7-23 (HMO contracts)",
                url="https://iga.in.gov/ic/2025/Title_27/Article_8/Chapter_5.pdf",
                dated="Indiana Code 2025",
                text=(
                    "An insurer's step therapy procedure must provide that an "
                    "exception will be granted if the required drug is "
                    "contraindicated or will likely cause an adverse reaction "
                    "or harm, is expected to be ineffective, was already tried "
                    "(or a drug in the same class or with the same mechanism of "
                    "action was tried) and stopped because it did not work or "
                    "caused an adverse event, or is not in the patient's best "
                    "interest for reasons the statute lists. The insurer must "
                    "decide within three business days, or one business day in "
                    "an urgent care situation. These rules apply to accident "
                    "and sickness insurance policies and to individual and "
                    "group HMO contracts that cover prescription drugs."
                ),
                quote=(
                    "(A) in an urgent care situation, one (1) business day "
                    "after receiving the request or appeal; or (B) in a "
                    "nonurgent care situation, three (3) business days after "
                    "receiving the request or appeal. (3) That a protocol "
                    "exception will be granted if any of the following apply:"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        MID_YEAR_DRUG_CHANGE: (
            StatePolicy(
                source="Ind. Code § 27-8-5-31.5",
                url="https://getpocketlaw.com/law/state_indiana/section-27-8-5-31-5-insurer-removing-prescription-drug-from-formulary-or-changing-cost-sharing-written-notice-and-appeal-process_f847be1f917a",
                dated="policies issued or renewed after 2020-06-30",
                text=(
                    "Under a policy of accident and sickness insurance, an "
                    "insurer may not remove a drug from its formulary or change "
                    "its cost sharing unless it sends written notice at least "
                    "60 days ahead to each insured prescribed the drug during "
                    "the plan year and offers a timely appeal to extend "
                    "coverage through the end of the plan year. If the "
                    "prescriber's documentation supports the request, the "
                    "insurer must decide within one business day in an urgent "
                    "situation and three business days otherwise. The extension "
                    "is available once, and the insurer may still remove a drug "
                    "over an FDA safety statement or a manufacturer's "
                    "discontinuance or withdrawal. HMO contracts are covered by "
                    "a separate Indiana section."
                ),
                quote=(
                    "Provides a timely appeal process through which an insured "
                    "may request an extension of coverage for the prescription "
                    "drug through the end of the plan year."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
            StatePolicy(
                source="Ind. Code § 27-13-38-7",
                url="https://www.legalfix.com/statutes/state-codes/indiana/title-27/article-13/chapter-38/section-27-13-38-7",
                dated="added 2016",
                text=(
                    "A health maintenance organization may not remove a drug "
                    "from its formulary, change its cost sharing, or change its "
                    "utilization review requirements unless it does one of two "
                    "things for enrollees prescribed the drug in the preceding "
                    "12 months. It must either send written notice at least 60 "
                    "days before the change, or, when the enrollee asks for a "
                    "refill, give written notice and a 60-day supply on the "
                    "earlier terms. This is a notice or transition-supply rule "
                    "for HMOs, not a ban on the change."
                ),
                quote=(
                    "At least sixty (60) days before the removal or change is "
                    "effective, send written notice of the removal or change to "
                    "each enrollee for whom the prescription drug has been "
                    "prescribed during the preceding twelve (12) month period."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GROUND_AMBULANCE: (
            StatePolicy(
                source="Ind. Code §§ 27-1-2.3-8.1 and 27-1-2.3-8.2",
                url="https://iga.in.gov/pdf-documents/123/2024/house/bills/HB1385/HB1385.05.ENRS.pdf",
                dated="Effective January 1, 2025",
                text=(
                    "A health plan must pay a nonparticipating ambulance "
                    "provider the least of the locally set rate, 400 percent of "
                    "the Medicare rate, or the provider's billed charges. That "
                    "payment is payment in full, the provider may not bill the "
                    "patient any additional amount, and the patient's cost "
                    "sharing may not exceed what it would be for a "
                    "participating ambulance provider. The law is not limited "
                    "to emergencies and applies to accident and sickness "
                    "insurance policies and HMO contracts; it does not apply to "
                    "Medicaid, the state employee health plan, or ambulance "
                    "services owned or operated by a health system."
                ),
                quote=(
                    "the nonparticipating ambulance service provider is "
                    "prohibited from billing the covered individual for any "
                    "additional amount for the ambulance service provided."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "KY": {
        BIOMARKER_TESTING: (
            StatePolicy(
                source="KRS 304.17A-263",
                url="https://apps.legislature.ky.gov/law/statutes/statute.aspx?id=54217",
                dated="Plans issued or renewed on or after January 1, 2024",
                text=(
                    "Kentucky requires health benefit plans to cover biomarker "
                    "testing ordered by a qualified health care provider to "
                    "diagnose, treat, appropriately manage or monitor a disease "
                    "or condition when medical and scientific evidence supports "
                    "the test. FDA labeling, Medicare national or local "
                    "coverage determinations, nationally recognized clinical "
                    "practice guidelines and consensus statements each count as "
                    "that evidence. The Kentucky Department of Insurance stated "
                    "in Bulletin 2026-03 that insurers do not have discretion "
                    "to require additional or different coverage criteria; the "
                    "law does not require screening tests."
                ),
                quote=(
                    "A health benefit plan shall provide coverage for biomarker "
                    "testing when ordered by a qualified health care provider "
                    "operating within the provider's scope of practice for the "
                    "purpose of diagnosis, treatment, appropriate management, "
                    "or ongoing monitoring of an insured's disease or condition "
                    "when the test is supported by medical and scientific "
                    "evidence"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
            StatePolicy(
                source="KRS 304.17A-259",
                url="https://apps.legislature.ky.gov/law/acts/19RS/documents/0029.pdf",
                dated="2019 Ky. Acts ch. 29; plans issued or renewed on or after January 1, 2020",
                text=(
                    "Kentucky requires all health benefit plans to cover any "
                    "genetic test for inherited cancer risk that a physician, "
                    "physician assistant, genetic counselor or advanced "
                    "practice registered nurse recommends, if the "
                    "recommendation is consistent with the most recent NCCN "
                    "genetic testing guidelines. The plan may not charge a "
                    "deductible, coinsurance or other cost sharing for it. If "
                    "no in-network provider or laboratory can provide the test, "
                    "the plan must cover an out-of-network one at its average "
                    "in-network rate."
                ),
                quote=(
                    "shall cover any genetic test for cancer risk that is "
                    "recommended by any of the following, if the recommendation "
                    "is consistent with the most recent version of genetic "
                    "testing guidelines published by the National Comprehensive "
                    "Cancer Network (NCCN)"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        STEP_THERAPY: (
            StatePolicy(
                source="Ky. Rev. Stat. § 304.17A-163",
                url="https://apps.legislature.ky.gov/law/statutes/statute.aspx?id=54758",
                dated="Effective July 15, 2024",
                text=(
                    "An insurer must grant a step therapy exception within 48 "
                    "hours once it has all necessary information if the "
                    "required drug is contraindicated or will likely cause an "
                    "adverse reaction or harm, it is expected to be ineffective "
                    "based on the patient's known clinical characteristics, it "
                    "is not in the patient's best interest for reasons the "
                    "statute lists, the patient already tried it, or a drug in "
                    "the same class or with the same mechanism of action, under "
                    "the current or a previous plan and stopped because it did "
                    "not work or caused an adverse event, or the patient is "
                    "stable on the prescribed drug under a current or previous "
                    "plan. If the insurer does not respond in time, the request "
                    "is deemed granted. The law applies to state-regulated "
                    "health plans that cover prescription drugs, and a plan may "
                    "still require a generic, interchangeable or biosimilar "
                    "product first unless an exception ground is met."
                ),
                quote=(
                    "shall be granted by the insurer, health plan, private "
                    "review agent, or the pharmacy benefit manager within "
                    "forty-eight (48) hours if: 1. All necessary information to "
                    "perform the step therapy exception review, or make the "
                    "appeal determination, has been provided"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        MID_YEAR_DRUG_CHANGE: (
            StatePolicy(
                source="806 Ky. Admin. Regs. 17:250",
                url="https://apps.legislature.ky.gov/law/kar/titles/806/017/250/",
                dated="eff. 2007-12-07; technical amendment 2020-03-10",
                text=(
                    "This is a notice requirement only; it does not bar the "
                    "change. A managed care plan must mail an enrollee advance "
                    "written notice before it removes a maintenance drug from "
                    "its formulary, reduces the quantity or dosage supplied, or "
                    "adds a prior authorization requirement. For an enrollee "
                    "who filled the drug within the prior six months, the "
                    "notice must go out at least 30 and no more than 60 days "
                    "before the change, and it must describe the plan's "
                    "formulary exceptions policy."
                ),
                quote=(
                    "A managed care plan shall provide advance written notice "
                    "to an enrollee of the following changes:(a) The removal of "
                    "a maintenance prescription medication from its drug "
                    "formulary;"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        FERTILITY: (
            StatePolicy(
                source="KRS 304.17A-261",
                url="https://apps.legislature.ky.gov/law/statutes/statute.aspx?id=54272",
                dated="",
                text=(
                    "Kentucky requires health benefit plans to cover egg and "
                    "sperm preservation services when a medically necessary "
                    "treatment may directly or indirectly cause infertility. "
                    "Coverage includes evaluation, laboratory assessments, "
                    "medications, and obtaining, freezing, and storing eggs or "
                    "sperm for up to one year; plans may limit coverage to one "
                    "procedure per lifetime and follow professional age "
                    "guidelines. It does not apply to an employer-sponsored "
                    "plan if the employer is a religious organization, and it "
                    "does not require coverage of in vitro fertilization."
                ),
                quote=(
                    "all health benefit plans shall provide coverage for oocyte "
                    "and sperm preservation services when a medically necessary "
                    "treatment may directly or indirectly cause iatrogenic "
                    "infertility to an insured."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "LA": {
        BIOMARKER_TESTING: (
            StatePolicy(
                source="La. R.S. 22:1028.5",
                url="https://www.legis.la.gov/Legis/LawPrint.aspx?d=1337004",
                dated="Amended by Acts 2026, No. 469, effective May 29, 2026",
                text=(
                    "Louisiana requires health coverage plans to cover "
                    "biomarker testing to diagnose, treat, appropriately manage "
                    "or monitor a disease or condition when the test has "
                    "clinical utility, which any one of these can show: FDA "
                    "labeling, warnings on an FDA-approved drug label, Medicare "
                    "national or local coverage determinations, or nationally "
                    "recognized clinical practice guidelines. The plan may not "
                    "condition coverage on laboratory classifications or "
                    "credentialing standards unrelated to performing the test. "
                    "The law reaches individual and group insurance and HMO "
                    "contracts, but not limited benefit plans, excepted "
                    "benefits or policies shorter than twelve months, and it "
                    "does not require screening tests."
                ),
                quote=(
                    "Biomarker testing shall be covered for the purposes of "
                    "diagnosis, treatment, appropriate management, or ongoing "
                    "monitoring of an individual's disease or condition when "
                    "the test provides clinical utility as demonstrated by "
                    "medical and scientific evidence, including any one of the "
                    "following items"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
            StatePolicy(
                source="La. R.S. 22:1028.3",
                url="https://www.legis.la.gov/Legis/LawPrint.aspx?d=1240069",
                dated="Amended by Acts 2022, No. 412, effective January 1, 2023",
                text=(
                    "Louisiana requires health coverage plans to include "
                    "coverage for genetic or molecular testing for cancer, "
                    "including hereditary germline mutation testing, tumor "
                    "mutation testing and next generation sequencing. "
                    "Deductibles, coinsurance and copayments may apply. The law "
                    "reaches individual and group insurance and HMO contracts, "
                    "but not limited benefit plans, excepted benefits, policies "
                    "shorter than twelve months or Office of Group Benefits "
                    "plans, and the state's separate biomarker testing law "
                    "controls if the two conflict."
                ),
                quote=(
                    "shall include coverage for genetic or molecular testing "
                    "for cancer including but not limited to tumor mutation "
                    "testing, next generation sequencing, hereditary germline "
                    "mutation testing, pharmacogenomic testing, whole exome and "
                    "genome sequencing, and biomarker testing"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        STEP_THERAPY: (
            StatePolicy(
                source="La. R.S. 22:1053",
                url="https://www.legis.la.gov/Legis/Law.aspx?d=727112",
                dated="Last amended 2024",
                text=(
                    "A health coverage plan must expeditiously grant an "
                    "override of step therapy if the prescriber demonstrates, "
                    "using sound clinical evidence, that the patient already "
                    "tried it, or a drug in the same class or with the same "
                    "mechanism of action, under the current or a previous plan "
                    "and stopped because it did not work or caused an adverse "
                    "event, that the required treatment is reasonably expected "
                    "to be ineffective, that it is contraindicated or will "
                    "likely cause an adverse reaction or harm, that the patient "
                    "is having a positive outcome on a drug covered by the "
                    "current or immediately preceding plan, or that the "
                    "required drug is not in the patient's best interest based "
                    "on medical necessity. The plan must decide within 72 "
                    "hours, or 24 hours in exigent circumstances, or the "
                    "request is considered approved. The law covers individual "
                    "and group health plans issued or renewed in Louisiana with "
                    "prescription benefits, and generic, biosimilar or "
                    "interchangeable substitution is still allowed."
                ),
                quote=(
                    "A health coverage plan shall approve or deny a step "
                    "therapy or fail first protocol override request within "
                    "seventy-two hours of receipt. In cases where exigent "
                    "circumstances exist, a health coverage plan shall approve "
                    "or deny a step therapy or fail first protocol override "
                    "request within twenty-four hours of receipt."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        MID_YEAR_DRUG_CHANGE: (
            StatePolicy(
                source="La. Rev. Stat. § 22:1060.3",
                url="https://legis.la.gov/Legis/Law.aspx?d=762832",
                dated="Acts 2016, No. 573, eff. 2017-01-01",
                text=(
                    "A health insurance issuer that covers prescription drugs "
                    "must keep offering each enrollee, at the contracted "
                    "benefit level and until the plan renewal date, any drug "
                    "that was approved or covered under the plan for a medical "
                    "condition, even if the drug has been removed from the "
                    "formulary. If the issuer proposes a coverage change based "
                    "on medical necessity for a drug it has covered for the "
                    "patient for at least 60 days, it must give 60 days' "
                    "notice, and the patient may appeal during that period. The "
                    "prescriber may still choose a covered, medically "
                    "appropriate alternative."
                ),
                quote=(
                    "until the enrollee's plan renewal date any prescription "
                    "drug that was approved or covered under the plan for a "
                    "medical condition or medical illness, regardless of "
                    "whether the drug has been removed from the health benefit "
                    "plan's drug formulary before the plan renewal date."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
            StatePolicy(
                source="La. Admin. Code tit. 37, pt. XIII, § 14111",
                url="https://www.law.cornell.edu/regulations/louisiana/La-Admin-Code-tit-37-SS-XIII-14111",
                dated="amended 2022-09-01",
                text=(
                    "A health insurance issuer may make a change affecting drug "
                    "coverage only when the policy is renewed. That covers "
                    "removing a drug from the formulary, adding prior "
                    "authorization or step therapy, changing a quantity limit, "
                    "and moving a drug to a higher cost-sharing tier unless a "
                    "generic alternative is available. A mid-year change is "
                    "allowed on 30 days' notice for a drug that rose by more "
                    "than $300 per prescription and at least 25 percent in "
                    "wholesale cost in the prior 365 days, and that notice must "
                    "explain how the patient's physician can request an "
                    "exception for continuity of care."
                ),
                quote=(
                    "shall only modify the policy or contract of insurance at "
                    "the renewal of the policy or contract of insurance."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        FERTILITY: (
            StatePolicy(
                source="La. R.S. 22:1036.1",
                url="https://www.legis.la.gov/legis/Law.aspx?d=1337005",
                dated="January 1, 2024",
                text=(
                    "Louisiana requires health coverage plans to cover standard "
                    "fertility preservation services for a covered person "
                    "diagnosed with cancer when necessary cancer treatment may "
                    "directly or indirectly cause infertility. Plans may not "
                    "require preauthorization for these services, and coverage "
                    "includes storage of eggs and sperm, which a plan may stop "
                    "paying for after three years. Plans may apply cost "
                    "sharing, maximum benefits, and reasonable limitations, and "
                    "a religious employer may request an exemption."
                ),
                quote=(
                    "A health coverage plan shall provide coverage for standard "
                    "fertility preservation services for a covered individual "
                    "who has been diagnosed with cancer for which necessary "
                    "cancer treatment may directly or indirectly cause "
                    "iatrogenic infertility."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
            StatePolicy(
                source="La. R.S. 22:1036",
                url="https://www.legis.la.gov/legis/law.aspx?d=507876",
                dated="January 1, 2009",
                text=(
                    "A Louisiana health insurance policy may not exclude "
                    "diagnosis and treatment of a correctable medical condition "
                    "that it otherwise covers solely because the condition "
                    "results in infertility. This protects treatment of the "
                    "underlying condition; the law does not require coverage of "
                    "fertility drugs, in vitro fertilization, other assisted "
                    "reproductive techniques, or reversal of sterilization. It "
                    "applies to individual and group policies and to health "
                    "maintenance organization and preferred provider contracts."
                ),
                quote=(
                    "shall not exclude coverage for diagnosis and treatment of "
                    "a correctable medical condition otherwise covered by the "
                    "policy, contract, or plan solely because the condition "
                    "results in infertility."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GROUND_AMBULANCE: (
            StatePolicy(
                source="La. R.S. 22:1880.2",
                url="https://www.legis.la.gov/legis/Law.aspx?d=1337472",
                dated="Acts 2023, No. 453",
                text=(
                    "For covered emergency ambulance services from an "
                    "out-of-network provider, a healthcare insurer must pay at "
                    "least the locally set rate or, if there is none, the "
                    "lesser of 325 percent of Medicare or the provider's billed "
                    "charges. That payment is payment in full, the patient's "
                    "cost sharing may not exceed the in-network amount, and the "
                    "ambulance provider may not bill the patient anything more. "
                    "The law applies to health plans issued in Louisiana by "
                    "state-regulated insurers, including HMOs, and to "
                    "self-funded governmental plans; it does not cover air "
                    "ambulances or non-emergency trips."
                ),
                quote=(
                    "An ambulance provider is prohibited from billing the "
                    "enrollee for any additional amounts for paid covered "
                    "services."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "MA": {
        STEP_THERAPY: (
            StatePolicy(
                source="Mass. Gen. Laws ch. 176O, § 12A",
                url="https://malegislature.gov/Laws/GeneralLaws/PartI/TitleXXII/Chapter176O/Section12A",
                dated="Plans issued or renewed after October 1, 2023",
                text=(
                    "A carrier must grant a step therapy exception if the "
                    "required drug is contraindicated or will likely cause an "
                    "adverse reaction or harm, is expected to be ineffective, "
                    "or documentation shows that the patient already tried it "
                    "(or a drug in the same class or with the same mechanism of "
                    "action) and stopped because it did not work or caused an "
                    "adverse event, or that the patient is stable on the "
                    "prescribed drug and switching will likely cause harm. The "
                    "carrier must decide within 3 business days after receiving "
                    "all necessary information, or 24 hours if delay would put "
                    "the patient's health at significant risk, or the exception "
                    "is deemed granted. The law applies to carriers' health "
                    "benefit plans in Massachusetts."
                ),
                quote=(
                    "A carrier or a utilization review organization shall grant "
                    "or deny a request for an exception to the step therapy "
                    "protocol or a request to appeal a denial of an exception "
                    "not more than 3 business days following the receipt of all "
                    "necessary information to establish the medical necessity "
                    "of the prescribed treatment."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        FERTILITY: (
            StatePolicy(
                source="Mass. Gen. Laws ch. 175, § 47H; 211 CMR 37.05",
                url="https://malegislature.gov/Laws/GeneralLaws/PartI/TitleXXII/Chapter175/Section47H",
                dated="",
                text=(
                    "Massachusetts requires health insurance policies that "
                    "include pregnancy-related benefits to cover medically "
                    "necessary diagnosis and treatment of infertility for state "
                    "residents, to the same extent as other pregnancy-related "
                    "procedures. The state's insurance rule lists in vitro "
                    "fertilization and embryo transfer among the required "
                    "benefits and says limits must be based on clinical "
                    "guidelines and the patient's medical history. A matching "
                    "requirement applies to health maintenance organizations."
                ),
                quote=(
                    "shall provide, to the same extent that benefits are "
                    "provided for other pregnancy-related procedures, coverage "
                    "for medically necessary expenses of diagnosis and "
                    "treatment of infertility to persons residing within the "
                    "commonwealth."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
            StatePolicy(
                source="Mass. Gen. Laws ch. 175, § 47VV",
                url="https://malegislature.gov/Laws/GeneralLaws/PartI/TitleXXII/Chapter175/Section47VV",
                dated="",
                text=(
                    "Massachusetts requires individual and group health "
                    "insurance policies that provide hospital and surgical "
                    "expense coverage to cover standard fertility preservation "
                    "services, including obtaining, freezing, and storing eggs, "
                    "sperm, embryos, or other reproductive tissue. It applies "
                    "when the patient has a diagnosed medical or genetic "
                    "condition that may directly or indirectly impair "
                    "fertility, including through the treatment the condition "
                    "requires. Coverage must be to the same extent as for other "
                    "pregnancy-related procedures, and matching requirements "
                    "apply to health maintenance organizations."
                ),
                quote=(
                    "shall provide coverage for standard fertility preservation "
                    "services, including, but not limited to, coverage for "
                    "procurement, cryopreservation and storage of gametes, "
                    "embryos or other reproductive tissue, when the enrollee "
                    "has a diagnosed medical or genetic condition that may "
                    "directly or indirectly cause impairment of fertility"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "MD": {
        BIOMARKER_TESTING: (
            StatePolicy(
                source="Md. Code, Ins. § 15-859",
                url="https://mgaleg.maryland.gov/mgawebsite/Laws/StatuteText?article=gin&section=15-859&enactments=false",
                dated="Maryland Insurance Administration Bulletin 26-15, June 16, 2026",
                text=(
                    "Maryland requires covered insurers, nonprofit health "
                    "service plans and HMOs to cover biomarker testing to "
                    "diagnose, treat, appropriately manage or monitor a disease "
                    "or condition when medical and scientific evidence supports "
                    "it, including FDA clearance or approval, Medicare national "
                    "or local coverage determinations, and nationally "
                    "recognized clinical practice guidelines. The Maryland "
                    "Insurance Administration states in Bulletin 26-15 that "
                    "carriers may not apply additional or different coverage "
                    "criteria. According to that bulletin the law applies to "
                    "large group plans and to grandfathered individual plans, "
                    "and it does not reach non-grandfathered individual or "
                    "small employer plans."
                ),
                quote=(
                    "An entity subject to this section shall provide coverage "
                    "for biomarker testing for the purpose of diagnosis, "
                    "treatment, appropriate management, or ongoing monitoring "
                    "of a disease or condition that is supported by medical and "
                    "scientific evidence"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        STEP_THERAPY: (
            StatePolicy(
                source="Md. Code, Insurance § 15-142",
                url="https://mgaleg.maryland.gov/mgawebsite/Laws/StatuteText?article=gin&section=15-142&enactments=false",
                dated="",
                text=(
                    "An insurer, nonprofit health service plan or HMO must "
                    "grant a step therapy exception if, based on the "
                    "prescriber's professional judgment and any required "
                    "documentation, the required drug is contraindicated or "
                    "will likely cause an adverse reaction, is expected to be "
                    "ineffective, or the patient is stable on the prescribed "
                    "drug or already tried and stopped a drug in the same class "
                    "or with the same mechanism of action under current or "
                    "previous coverage. Step therapy may not be imposed at all "
                    "if the required drug is not FDA-approved for the "
                    "condition, or if the prescriber provides supporting "
                    "medical information that a covered drug was ordered for "
                    "the patient within the past 180 days and was effective. "
                    "The law applies to individual and group policies and HMO "
                    "contracts issued in Maryland."
                ),
                quote=(
                    "A step therapy exception request shall be granted if, "
                    "based on the professional judgment of the prescriber and "
                    "any information and documentation required under paragraph "
                    "(1)(i) of this subsection: (i) the step therapy drug is "
                    "contraindicated or will likely cause an adverse reaction "
                    "to the insured or enrollee;"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        MID_YEAR_DRUG_CHANGE: (
            StatePolicy(
                source="Md. Code, Ins. § 15-831",
                url="https://mgaleg.maryland.gov/mgawebsite/Laws/StatuteText?article=gin&section=15-831",
                dated="",
                text=(
                    "An insurer, nonprofit health service plan or HMO that "
                    "removes a drug from its formulary or moves it to a tier "
                    "with higher cost sharing must give the member taking it "
                    "and the member's provider at least 30 days' notice, "
                    "including how to ask for an exemption. It must have a "
                    "procedure to keep covering the removed drug, or to keep "
                    "the earlier cost sharing, when the prescriber judges that "
                    "there is no equivalent drug in a lower tier, or that the "
                    "equivalent has been ineffective or has caused or is likely "
                    "to cause harm. This is a notice and exception rule for "
                    "individual and group coverage, not a ban on the change, "
                    "and it excludes Medicaid managed care organizations."
                ),
                quote=(
                    "continue the same cost sharing requirements if the entity "
                    "has moved the prescription drug or device to a higher "
                    "deductible, copayment, or coinsurance tier."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        FERTILITY: (
            StatePolicy(
                source="Md. Code, Ins. § 15-810",
                url="https://mgaleg.maryland.gov/mgawebsite/Laws/StatuteText?article=gin&section=15-810",
                dated="",
                text=(
                    "Maryland individual and group health policies and HMO "
                    "contracts that provide pregnancy-related benefits may not "
                    "exclude outpatient expenses of in vitro fertilization "
                    "(IVF) when the law's conditions on infertility history, "
                    "earlier less costly treatment, and facility standards are "
                    "met. A plan may limit IVF to three attempts per live birth "
                    "and a lifetime maximum of $100,000. Small employer plans "
                    "are excluded where IVF is not an essential health benefit, "
                    "and a religious organization may request that the coverage "
                    "be left out."
                ),
                quote=(
                    "An entity subject to this section that provides "
                    "pregnancy–related benefits may not exclude benefits for "
                    "all outpatient expenses arising from in vitro "
                    "fertilization procedures performed on a policyholder or "
                    "subscriber or on the dependent spouse of a policyholder or "
                    "subscriber."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
            StatePolicy(
                source="Md. Code, Ins. § 15-810.1",
                url="https://mgaleg.maryland.gov/mgawebsite/Laws/StatuteText?article=gin&section=15-810.1",
                dated="",
                text=(
                    "Maryland requires insurers, nonprofit health service "
                    "plans, and HMOs that issue individual or group health "
                    "coverage in the state to cover standard fertility "
                    "preservation procedures that are medically necessary "
                    "because a needed medical treatment may directly or "
                    "indirectly cause infertility. This includes egg and sperm "
                    "freezing and the related evaluations, laboratory work, and "
                    "medications, but not storage. A religious organization "
                    "that has received an exclusion from in vitro fertilization "
                    "coverage may be exempt."
                ),
                quote=(
                    "that are medically necessary to preserve fertility for a "
                    "policyholder or subscriber or for the covered dependent of "
                    "a policyholder or subscriber due to a need for medical "
                    "treatment that may directly or indirectly cause iatrogenic "
                    "infertility."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GROUND_AMBULANCE: (
            StatePolicy(
                source="Md. Code, Ins. § 15-138",
                url="https://mgaleg.maryland.gov/mgawebsite/Laws/StatuteText?article=gin&section=15-138",
                dated="",
                text=(
                    "When a carrier pays an ambulance service provider "
                    "directly, the patient is not liable to that provider for "
                    "covered services beyond the plan's copayment, deductible, "
                    "or coinsurance. HMOs must always pay directly; other "
                    "carriers must do so when the provider has an assignment of "
                    "benefits from the patient. For this law an ambulance "
                    "service provider is one run by a local government, a "
                    "volunteer fire company, or a volunteer rescue squad, or "
                    "one under contract with a local government. The law "
                    "applies to individual and group policies issued in "
                    "Maryland and is not limited to emergencies."
                ),
                quote=(
                    "Except as provided in paragraph (4) of this subsection, an "
                    "insured, a subscriber, or an enrollee may not be liable to "
                    "an ambulance service provider for covered services."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "ME": {
        STEP_THERAPY: (
            StatePolicy(
                source="Me. Rev. Stat. tit. 24-A, § 4320-N",
                url="https://legislature.maine.gov/statutes/24-a/title24-Asec4320-N.html",
                dated="Last amended by PL 2025, c. 448",
                text=(
                    "A carrier must expeditiously grant a step therapy override "
                    "if the required drug is contraindicated or will likely "
                    "cause an adverse reaction or harm, it is expected to be "
                    "ineffective based on the patient's known clinical "
                    "characteristics, the patient already tried it, or a drug "
                    "in the same class or with the same mechanism of action, "
                    "under the current or a previous plan and stopped because "
                    "it did not work or caused an adverse event, it is not in "
                    "the patient's best interest based on medical necessity, "
                    "the patient is stable on the prescribed drug under a "
                    "current or previous plan, or the prescribed drug is "
                    "intended to assess or treat a serious mental illness. The "
                    "carrier must decide within 72 hours or 2 business days, "
                    "whichever is less, or 24 hours in exigent circumstances, "
                    "must cover the prescribed drug while the request or appeal "
                    "is pending, and is deemed to have granted the request if "
                    "it misses the deadline. The law applies to carriers "
                    "regulated under Maine's insurance code; step therapy is "
                    "also prohibited for FDA-approved formulary drugs for "
                    "metastatic cancer and associated conditions."
                ),
                quote=(
                    "The carrier shall provide coverage for the prescription "
                    "drug prescribed by the prescriber during the pendency of "
                    "the request for a step therapy override exception "
                    "determination or an appeal of a determination."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        MID_YEAR_DRUG_CHANGE: (
            StatePolicy(
                source="Me. Rev. Stat. tit. 24-A, § 4311(1)",
                url="https://legislature.maine.gov/statutes/24-A/title24-Asec4311.html",
                dated="",
                text=(
                    "A carrier must give an enrollee at least 60 days' written "
                    "notice before it removes a drug currently prescribed for "
                    "that enrollee from the formulary or moves it to a tier "
                    "with higher cost sharing. If the drug is removed, the "
                    "carrier must offer an exception request form, must honor "
                    "an existing prior authorization until it expires while the "
                    "enrollee stays in the same plan, and must keep covering "
                    "the drug until it decides an exception request received "
                    "before the change takes effect. These protections do not "
                    "apply in the same way when a drug is removed because of "
                    "safety concerns. The law requires notice and an exception "
                    "process and does not ban the change."
                ),
                quote=(
                    "If an enrollee has already received prior authorization "
                    "for that drug, the carrier shall continue to honor the "
                    "existing authorization until it expires, as long as the "
                    "enrollee continues to be covered under the same health "
                    "plan and the drug has not been removed from the formulary "
                    "because of concerns about safety"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        FERTILITY: (
            StatePolicy(
                source="24-A M.R.S. § 4320-U; 02-031 C.M.R. ch. 865",
                url="https://legislature.maine.gov/statutes/24-A/title24-Asec4320-U.html",
                dated="rule effective May 11, 2024",
                text=(
                    "Maine requires carriers offering health plans in the state "
                    "to cover fertility diagnostic care, fertility treatment, "
                    "and fertility preservation services. The state's insurance "
                    "rule lists in vitro fertilization among the required "
                    "benefits and allows lifetime limits of four completed egg "
                    "retrievals and two embryo transfer cycles, and a plan may "
                    "require reasonable, less expensive treatment first. A "
                    "carrier may not impose a waiting period or use a prior "
                    "fertility diagnosis or treatment to restrict coverage, and "
                    "experimental procedures are not required."
                ),
                quote=(
                    "A carrier offering a health plan in this State shall "
                    "provide coverage as provided in this subsection and as set "
                    "forth in rules adopted by the bureau to an enrollee"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GROUND_AMBULANCE: (
            StatePolicy(
                source="24-A M.R.S. §§ 4303-C(2) and 4303-F",
                url="https://legislature.maine.gov/statutes/24-A/title24-Asec4303-C.html",
                dated="Current through October 5, 2026 extract; last amended PL 2023, c. 591",
                text=(
                    "For covered emergency services from an out-of-network "
                    "provider, including ambulance services, the carrier must "
                    "charge the patient only the in-network cost sharing and "
                    "hold the patient harmless from any additional amount owed "
                    "to the provider. The carrier must pay an out-of-network "
                    "ground ambulance provider the lesser of the provider's "
                    "rate or 180 percent of the Medicare rate, plus a rural "
                    "adjustment where it applies. That payment rule covers any "
                    "covered ambulance service, but the hold-harmless rule is "
                    "for emergency services. A carrier may not require prior "
                    "authorization for a ground ambulance to take a patient to "
                    "a hospital, between hospitals, or from a hospital to "
                    "another care facility."
                ),
                quote=(
                    "if the enrollee has paid the enrollee's share of the "
                    "charge as specified in the plan for in-network services, "
                    "the carrier shall hold the enrollee harmless from any "
                    "additional amount owed to an out-of-network provider for "
                    "covered emergency services"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "MN": {
        BIOMARKER_TESTING: (
            StatePolicy(
                source="Minn. Stat. § 62Q.473",
                url="https://www.revisor.mn.gov/statutes/cite/62Q.473",
                dated="2026 Minnesota Statutes",
                text=(
                    "Minnesota requires health plans to cover biomarker testing "
                    "to diagnose, treat, manage and monitor illness or disease "
                    "if the test provides clinical utility. Nationally "
                    "recognized clinical practice guidelines, consensus "
                    "statements, FDA labeling, or Medicare national or local "
                    "coverage determinations can show clinical utility. The "
                    "plan must limit disruptions in care such as repeat "
                    "biopsies, and it may use prior authorization."
                ),
                quote=(
                    "A health plan must provide coverage for biomarker testing "
                    "to diagnose, treat, manage, and monitor illness or disease "
                    "if the test provides clinical utility."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        STEP_THERAPY: (
            StatePolicy(
                source="Minn. Stat. § 62Q.184",
                url="https://www.revisor.mn.gov/statutes/cite/62Q.184",
                dated="Last amended 2022",
                text=(
                    "A health plan company must grant a step therapy override "
                    "if the required drug is contraindicated or is likely to "
                    "cause harm because of a documented adverse event or "
                    "medical condition, if the patient had an adequate trial of "
                    "it (or a drug in the same class or with the same mechanism "
                    "of action) under the current or a previous plan and the "
                    "provider stopped it because it did not work or caused an "
                    "adverse event, or if the patient is doing well on a drug "
                    "covered by the current or immediately preceding plan and "
                    "the provider documents that the change is expected to be "
                    "ineffective or harmful. The plan must respond within five "
                    "days of a complete request, or 72 hours in exigent "
                    "circumstances, or the override is granted. The law covers "
                    "Minnesota health plan companies, and also Medicaid and "
                    "MinnesotaCare managed care plans with somewhat different "
                    "rules on prior trials."
                ),
                quote=(
                    "A health plan company shall respond to a step therapy "
                    "override request or an appeal within five days of receipt "
                    "of a complete request. In cases where exigent "
                    "circumstances exist, a health plan company shall respond "
                    "within 72 hours of receipt of a complete request."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        MID_YEAR_DRUG_CHANGE: (
            StatePolicy(
                source="Minn. Stat. § 62Q.83",
                url="https://www.revisor.mn.gov/statutes/cite/62Q.83",
                dated="1Sp2025 c 3 art 4 s 1; 2026 Minnesota Statutes",
                text=(
                    "For an enrollee who was previously prescribed the drug "
                    "during the plan year, a health plan may not remove the "
                    "drug from its formulary or move it to a category that "
                    "raises the enrollee's cost for the rest of that plan year. "
                    "Exceptions apply when the FDA finds the drug unsafe, when "
                    "the drug is withdrawn, or when independent research or "
                    "guidelines warn of previously unknown and imminent patient "
                    "harm. A brand-name drug may also be changed on at least 60 "
                    "days' notice if an equivalent generic, interchangeable "
                    "biologic or biosimilar is added at the same or lower cost "
                    "to the enrollee."
                ),
                quote=(
                    "a health plan must not, with respect to an enrollee who "
                    "was previously prescribed the drug during the plan year, "
                    "remove a drug from the health plan's formulary or place a "
                    "drug in a benefit category that increases the enrollee's "
                    "cost for the duration of the enrollee's plan year."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "MO": {
        STEP_THERAPY: (
            StatePolicy(
                source="Mo. Rev. Stat. § 376.2034",
                url="https://revisor.mo.gov/main/OneSection.aspx?section=376.2034",
                dated="Effective August 28, 2021",
                text=(
                    "A health carrier must grant a step therapy override if the "
                    "patient tried the required drugs under the current or a "
                    "previous health plan and they were discontinued for lack "
                    "of effectiveness, diminished effect or an adverse event, "
                    "or if the treating provider attests that the prescribed "
                    "drug is necessary to save the patient's life. The carrier "
                    "must then cover the prescribed drug if it is a covered "
                    "drug under the policy. The law applies to health carriers "
                    "and health benefit plans in Missouri, does not set a "
                    "decision deadline, and lets a plan require a generic "
                    "equivalent or other brand name drug first."
                ),
                quote=(
                    "A step therapy override exception determination shall be "
                    "granted if the patient has tried the step therapy required "
                    "prescription drugs while under his or her current or "
                    "previous health insurance or health benefit plan"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        MID_YEAR_DRUG_CHANGE: (
            StatePolicy(
                source="Mo. Rev. Stat. § 376.392",
                url="https://revisor.mo.gov/main/OneSection.aspx?section=376.392",
                dated="eff. 2008-01-01",
                text=(
                    "This is a notice requirement only; it does not bar the "
                    "change. A health carrier or health benefit plan that "
                    "covers prescription drugs must notify enrollees who are "
                    "taking a drug at least 30 days before it is deleted from "
                    "the formulary. Generic substitutions are excepted, and the "
                    "section speaks only of deletions, not tier changes."
                ),
                quote=(
                    "shall notify enrollees presently taking a prescription "
                    "drug electronically, or in writing, upon request of the "
                    "enrollee, at least thirty days prior to any deletions, "
                    "other than generic substitutions, in the health carrier's "
                    "or health benefit plan's prescription drug formulary that "
                    "affect such enrollees."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "MS": {
        BIOMARKER_TESTING: (
            StatePolicy(
                source='Mississippi House Bill 565 (2026 Regular Session), § 3 ("Jill\'s Law")',
                url="https://billstatus.ls.state.ms.us/documents/2026/pdf/HB/0500-0599/HB0565SG.pdf",
                dated="Approved by the Governor March 2026; effective July 1, 2026",
                text=(
                    "Mississippi requires health benefit plans entered into or "
                    "renewed on or after July 1, 2026 to cover biomarker "
                    "testing to diagnose, treat, appropriately manage or "
                    "monitor a disease or condition when medical and scientific "
                    "evidence supports the test, including FDA labeling, any "
                    "Medicare national or local coverage determination, "
                    "nationally recognized clinical practice guidelines, or a "
                    "consensus statement. If a plan denies a claim for testing "
                    "supported by that evidence, it must give a specific "
                    "written justification explaining in detail why it was "
                    "denied for that person. The act also covers Medicaid and "
                    "the State and School Employees plan."
                ),
                quote=(
                    "shall provide to the requesting entity, whether it is the "
                    "provider, individual or laboratory, specific written "
                    "justification explaining in detail why the claim for "
                    "coverage was denied as it pertains to the individual for "
                    "whom the test was ordered"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        STEP_THERAPY: (
            StatePolicy(
                source="Miss. Code § 83-9-36",
                url="https://billstatus.ls.state.ms.us/documents/2026/html/HB/0800-0899/HB0856SG.htm",
                dated="Repeal date removed effective June 30, 2026 (HB 856, 2026)",
                text=(
                    "An insurer must expeditiously grant an override of step "
                    "therapy when the prescriber demonstrates, based on sound "
                    "clinical evidence, that the required treatment has been "
                    "ineffective for the patient, is expected or likely to be "
                    "ineffective, or will or will likely cause an adverse "
                    "reaction or other physical harm. Step therapy may not last "
                    "longer than 30 days when the prescriber deems the "
                    "treatment clinically ineffective, with up to seven more "
                    "days if the prescriber shows the originally prescribed "
                    "drug needs longer to work. The law applies to health "
                    "insurance policies, HMO contracts and group insurance "
                    "plans; it sets no fixed number of hours for the decision."
                ),
                quote=(
                    "An override of that restriction shall be expeditiously "
                    "granted by the insurer under the following circumstances: "
                    "(a) The prescribing practitioner can demonstrate, based on "
                    "sound clinical evidence, that the preferred treatment "
                    "required under step therapy or fail-first protocol has "
                    "been ineffective in the treatment of the insured's disease "
                    "or medical condition;"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GROUND_AMBULANCE: (
            StatePolicy(
                source="Miss. Code Ann. § 83-9-373",
                url="https://codes.findlaw.com/ms/title-83-insurance/ms-code-sect-83-9-373/",
                dated="Code current as of January 1, 2025",
                text=(
                    "A policy of accident and sickness insurance must pay an "
                    "out-of-network ambulance provider for covered services at "
                    "least the locally set rate or, if there is none, the "
                    "greater of 325 percent of the Medicare allowance or the "
                    "provider's billed charges. That payment is payment in full "
                    "for the covered services, except for the copayment, "
                    "coinsurance, deductible, and other cost sharing the plan "
                    "requires. The law is not limited to emergencies."
                ),
                quote=(
                    "A payment made under this section shall be considered "
                    "payment in full for the covered services provided, except "
                    "for any copayment, coinsurance, deductible and other "
                    "cost-sharing feature amounts required to be paid by the "
                    "enrollee."
                ),
                checked=datetime.date(2027, 1, 2),
                ends=datetime.date(2028, 6, 30),
            ),
        ),
    },
    "MT": {
        FERTILITY: (
            StatePolicy(
                source="Mont. Code Ann. § 33-22-2103",
                url="https://archive.legmt.gov/bills/MCA/title_0330/chapter_0220/part_0210/section_0030/0330-0220-0210-0030.html",
                dated="2025 code",
                text=(
                    "Montana requires individual and group health insurance "
                    "policies and membership contracts to cover medically "
                    "necessary costs of standard fertility preservation "
                    "services when a member is diagnosed with cancer and the "
                    "standard of care involves treatment that may directly or "
                    "indirectly cause infertility. Cost sharing and limits may "
                    "not be stricter than those that generally apply to other "
                    "hospital, medical, or surgical services under the plan. "
                    "The law does not require coverage of in vitro "
                    "fertilization or other infertility treatment."
                ),
                quote=(
                    "must cover medically necessary costs for standard "
                    "fertility preservation services when an insured member is "
                    "diagnosed with cancer and the standard of care involves "
                    "medical treatment that may directly or indirectly cause "
                    "iatrogenic infertility."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
            StatePolicy(
                source="Mont. Code Ann. § 33-31-102(3)",
                url="https://archive.legmt.gov/bills/mca/title_0330/chapter_0310/part_0010/section_0020/0330-0310-0010-0020.html",
                dated="2025 code",
                text=(
                    "Montana law lists infertility services among the "
                    "preventive services that are part of the basic health care "
                    "services health maintenance organizations (HMOs) provide. "
                    "It applies to HMOs only, not to other insurers. It does "
                    "not define infertility services or say that in vitro "
                    "fertilization is included."
                ),
                quote=(
                    "preventive health services, including: (i) immunizations; "
                    "(ii) well-child care from birth; (iii) periodic health "
                    "evaluations for adults; (iv) voluntary family planning "
                    "services; (v) infertility services"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "NC": {
        STEP_THERAPY: (
            StatePolicy(
                source="N.C. Gen. Stat. § 58-3-221",
                url="https://www.ncleg.gov/EnactedLegislation/Statutes/HTML/BySection/Chapter_58/GS_58-3-221.html",
                dated="Last amended 2025 (S.L. 2025-25)",
                text=(
                    "An insurer must grant an exception to a required drug "
                    "sequence when the prescriber's justification and "
                    "documentation demonstrate, for example, that the patient "
                    "tried the alternate drug under the current or the previous "
                    "health benefit plan, that the alternate drug has been "
                    "ineffective for the patient, or that it causes or is "
                    "reasonably expected to cause a harmful or adverse "
                    "reaction. The insurer must communicate its decision within "
                    "72 hours of receiving all relevant information, or 24 "
                    "hours for an urgent review. The law applies to North "
                    "Carolina health benefit plans and not to the State Health "
                    "Plan or plans run by the state or federal health "
                    "department, and a plan may still require an A-rated "
                    "generic or a biosimilar first."
                ),
                quote=(
                    "An insurer shall grant an exception request if the "
                    "prescribing provider's submitted justification and "
                    "supporting clinical documentation are sufficient to "
                    "demonstrate any of the following: a. The enrollee has "
                    "tried the alternate drug or drugs while covered by the "
                    "current or the previous health benefit plan."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "ND": {
        GROUND_AMBULANCE: (
            StatePolicy(
                source="N.D. Cent. Code §§ 23-27-08 and 26.1-47-12",
                url="https://ndlegis.gov/assembly/69-2025/regular/documents/25-0744-06000.pdf",
                dated="2025 H.B. 1322, signed April 28, 2025",
                text=(
                    "An ambulance service provider may not collect or bill more "
                    "than the deductible, coinsurance, copayment, or other cost "
                    "sharing the patient would owe if a participating ambulance "
                    "provider had given the service. A health care insurer must "
                    "pay an out-of-network ambulance provider directly, at the "
                    "lesser of 250 percent of the Medicare rate or the "
                    "provider's billed charges. The law covers medically "
                    "necessary ambulance care or transportation, not only "
                    "emergencies, and reaches state-regulated insurers, "
                    "including HMOs; it does not cover air ambulances."
                ),
                quote=(
                    "An ambulance service provider may not collect or bill more "
                    "than the covered individual's deductible, coinsurance, "
                    "copayment, or other cost-sharing amount the covered "
                    "individual would be responsible for if services were "
                    "provided by a participating ambulance service provider."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "NE": {
        BIOMARKER_TESTING: (
            StatePolicy(
                source="Neb. Rev. Stat. § 44-7,123",
                url="https://nebraskalegislature.gov/laws/statutes.php?statute=44-7,123",
                dated="on and after January 1, 2028",
                text=(
                    "Nebraska requires individual and group sickness and "
                    "accident policies to cover biomarker testing used to "
                    "diagnose, treat, manage or monitor cancer, autoimmune or "
                    "autoinflammatory disease, Parkinson's disease, ALS, "
                    "Alzheimer's disease and related dementias, rheumatoid "
                    "arthritis, preeclampsia, sickle cell anemia or a "
                    "cardiovascular condition, or for an organ or tissue "
                    "transplant or pharmacogenomic testing. The test must have "
                    "clinical utility, which FDA labeling, Medicare coverage "
                    "determinations or nationally recognized guidelines and "
                    "consensus statements can show. Patients and prescribers "
                    "must have a clear process to ask for an exception."
                ),
                quote=(
                    "The patient and prescribing practitioner shall have access "
                    "to a clear, readily accessible, and convenient process to "
                    "request an exception to a coverage policy."
                ),
                checked=datetime.date(2027, 1, 2),
                starts=datetime.date(2028, 1, 1),
            ),
        ),
        STEP_THERAPY: (
            StatePolicy(
                source="Neb. Rev. Stat. § 44-7,115",
                url="https://nebraskalegislature.gov/laws/statutes.php?statute=44-7,115",
                dated="",
                text=(
                    "A health carrier must approve a step therapy override if "
                    "the required drug is contraindicated under its prescribing "
                    "information or is likely to cause harm because of a "
                    "documented adverse event or medical condition, is expected "
                    "to be ineffective, was already tried at an equivalent dose "
                    "under the current or a previous plan and stopped for lack "
                    "of effectiveness, or if the patient is having a positive "
                    "outcome on the prescribed drug under the current or a "
                    "previous plan. The carrier must decide within five "
                    "calendar days of complete documentation, or 72 hours for "
                    "urgent care, or the exception is deemed granted. The law "
                    "applies to carriers subject to Nebraska insurance law and "
                    "excludes managed care organizations."
                ),
                quote=(
                    "A step-therapy override exception shall be approved by a "
                    "health carrier or utilization review organization if any "
                    "of the following circumstances apply:"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "NH": {
        MID_YEAR_DRUG_CHANGE: (
            StatePolicy(
                source="N.H. Rev. Stat. Ann. § 420-J:7-b, III",
                url="https://bills.nhliberty.org/bills/2026/SB544/changes",
                dated="2026, 263:1, eff. 2027-01-01",
                text=(
                    "A health plan that covers prescription drugs must give "
                    "written notice to patients who had the drug covered in the "
                    "prior 12 months, and must wait at least 60 days after that "
                    "notice before deleting the drug from its formulary. If the "
                    "patient uses the plan's exception process, the plan must "
                    "keep covering the drug until that request is resolved, and "
                    "a denial of the request counts as an adverse "
                    "determination. Advance notice is not required when the FDA "
                    "has found the drug unsafe. The law delays deletions and "
                    "protects patients who seek an exception; it does not ban "
                    "deletions."
                ),
                quote=(
                    "Upon notification to covered persons, the health benefit "
                    "plan shall allow at least 60 days before implementation of "
                    "any formulary deletions; provided, however, that advance "
                    "notice shall not be required if the federal Food and Drug "
                    "Administration has determined that a prescription drug on "
                    "the health benefit plan's formulary is unsafe."
                ),
                checked=datetime.date(2027, 1, 2),
                starts=datetime.date(2027, 1, 1),
            ),
        ),
        FERTILITY: (
            StatePolicy(
                source="N.H. Rev. Stat. §§ 417-G:2 and 417-G:3",
                url="https://gc.nh.gov/rsa/html/XXXVII/417-G/417-G-2.htm",
                dated="",
                text=(
                    "New Hampshire requires health carriers that issue or renew "
                    "group health insurance to cover diagnosis of the cause of "
                    "infertility, medically necessary fertility treatment, and "
                    "fertility preservation when surgery, radiation, "
                    "chemotherapy, or other medical treatment is recognized to "
                    "put fertility at risk. A carrier may not set limits based "
                    "on arbitrary factors such as number of attempts, dollar "
                    "amounts, or age. The law does not apply to plans available "
                    "through the Small Business Health Options Program (SHOP) "
                    "or to certain older transitional policies, and it does not "
                    "reach individual policies."
                ),
                quote=(
                    "shall provide to certificate holders of such insurance "
                    "coverage for medically necessary fertility treatment"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GROUND_AMBULANCE: (
            StatePolicy(
                source="N.H. RSA 358-T:5",
                url="https://gc.nh.gov/rsa/html/XXXI/358-T/358-T-5.htm",
                dated="2025, ch. 262, effective January 1, 2026",
                text=(
                    "When a patient's health benefit plan covers ground "
                    "ambulance services, the ambulance provider may not bill "
                    "the patient, or hold the patient liable, for more than the "
                    "plan's cost-sharing requirement, whether or not the "
                    "provider participates in the plan's network. The law "
                    "covers public and private licensed ground ambulance "
                    "providers and is not limited to emergencies, except that "
                    "an out-of-network provider may bill more for a scheduled "
                    "transfer between facilities if it meets federal notice and "
                    "consent requirements."
                ),
                quote=(
                    "the ground ambulance provider shall not bill, and shall "
                    "not hold liable, the covered person for a payment amount "
                    "for such services that is more than the cost-sharing "
                    "requirement for such services"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "NJ": {
        BIOMARKER_TESTING: (
            StatePolicy(
                source="P.L. 2025, c. 49 (N.J.S.A. 17:48-6zz, 17:48A-7ww, 17:48E-35.50, 17B:26-2.1ss, 17B:27-46.1yy, 17B:27A-7.34, 17B:27A-19.38 and 26:2J-4.51)",
                url="https://pub.njleg.state.nj.us/Bills/2024/PL25/49_.PDF",
                dated="Approved April 23, 2025; effective on the 90th day after enactment for policies issued or renewed from then",
                text=(
                    "New Jersey requires health insurers and HMOs to cover "
                    "biomarker precision medical testing to diagnose, treat, "
                    "appropriately manage or monitor a disease or condition and "
                    "guide treatment when the test is recognized by FDA "
                    "labeling, a Medicare national or local coverage "
                    "determination, or nationally recognized clinical practice "
                    "guidelines. The Department of Banking and Insurance said "
                    "in Bulletin 26-08 that any one of the listed criteria is "
                    "enough and that carriers do not have discretion to apply "
                    "additional or different criteria. The law reaches "
                    "individual, small employer and group coverage, the state "
                    "and school employee plans and Medicaid, and it excludes "
                    "screening of people without symptoms."
                ),
                quote=(
                    "Biomarker precision medical testing shall be covered for "
                    "the purposes of diagnosis, treatment, appropriate "
                    "management, or ongoing monitoring of a disease or "
                    "condition, excluding asymptomatic screening, to guide "
                    "treatment decisions"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        FERTILITY: (
            StatePolicy(
                source="N.J. Stat. §§ 17:48-6x, 17:48A-7w, 17:48E-35.22, 17B:27-46.1x and 26:2J-4.23, as amended by P.L. 2023, c. 258",
                url="https://pub.njleg.state.nj.us/Bills/2022/PL23/258_.PDF",
                dated="P.L. 2023, c. 258",
                text=(
                    "New Jersey requires group health insurance and HMO "
                    "contracts covering groups of more than 50 persons that "
                    "include pregnancy-related benefits to cover medically "
                    "necessary diagnosis and treatment of infertility. This "
                    "includes in vitro fertilization (IVF), four completed egg "
                    "retrievals, and unlimited embryo transfers under American "
                    "Society for Reproductive Medicine guidelines; a plan may "
                    "require reasonable, less expensive treatment before IVF, "
                    "but may not restrict coverage by age. A religious employer "
                    "may request an exclusion for IVF and related procedures, "
                    "and state Medicaid and NJ FamilyCare contracts are not "
                    "covered."
                ),
                quote=(
                    "four completed egg retrievals; unlimited embryo transfers, "
                    "in accordance with guidelines from the American Society "
                    "for Reproductive Medicine, using single embryo transfer "
                    "when recommended and deemed medically appropriate by a "
                    "physician"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
            StatePolicy(
                source="N.J. Stat. §§ 17:48-6rr, 17:48A-7oo, 17:48E-35.42, 17B:27-46.1rr and 26:2J-4.43 (P.L. 2019, c. 306)",
                url="https://pub.njleg.gov/bills/2018/PL19/306_.PDF",
                dated="P.L. 2019, c. 306",
                text=(
                    "New Jersey requires group health insurance and HMO "
                    "contracts covering groups of more than 50 persons to cover "
                    "standard fertility preservation services when a medically "
                    "necessary treatment may directly or indirectly cause "
                    "infertility. Coverage must be to the same extent as for "
                    "other medical conditions, and a plan may not decide it "
                    "based on factors such as age, sex, sexual orientation, "
                    "marital status, or expected length of life. Storage of "
                    "sperm or eggs is not included."
                ),
                quote=(
                    "shall provide coverage for standard fertility preservation "
                    "services when a medically necessary treatment may directly "
                    "or indirectly cause iatrogenic infertility."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "NM": {
        BIOMARKER_TESTING: (
            StatePolicy(
                source="N.M. Stat. §§ 59A-22-61, 59A-23-7.18, 59A-46-71 and 59A-47-45.9",
                url="https://www.nmlegis.gov/Sessions/23%20Regular/final/HB0073.pdf",
                dated="House Bill 73 (2023 Regular Session); plans issued or renewed on or after January 1, 2024",
                text=(
                    "New Mexico requires individual and group health insurance "
                    "policies and plans issued or renewed in the state to cover "
                    "biomarker testing to diagnose, treat, appropriately manage "
                    "or monitor a disease or condition when medical and "
                    "scientific evidence supports the test, including FDA "
                    "labeling, Medicare national or local coverage "
                    "determinations, and nationally recognized clinical "
                    "practice guidelines. Deductibles and coinsurance may apply "
                    "on the same terms as other benefits. Short-term travel, "
                    "accident-only and limited or specified disease policies "
                    "are excluded."
                ),
                quote=(
                    "provide coverage for insureds to receive biomarker testing "
                    "for the purposes of diagnosis, treatment, appropriate "
                    "management or ongoing monitoring of an insured's disease "
                    "or condition when the test is supported by medical and"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        STEP_THERAPY: (
            StatePolicy(
                source="NMSA 1978 §§ 59A-22-53.1 (individual policies), 59A-46-52.1 (HMO contracts) and 59A-47-47.1 (nonprofit health care plans)",
                url="https://www.nmlegis.gov/Sessions/24%20Regular/final/SB0135.pdf",
                dated="Amended by Laws 2024, ch. 42",
                text=(
                    "An insurer must expeditiously grant a step therapy "
                    "exception, based on medical necessity and a clinically "
                    "valid explanation from the prescriber, if the drug at "
                    "issue is contraindicated or will likely cause an adverse "
                    "reaction or harm, is expected to be ineffective, was "
                    "already tried (or a drug in the same class or with the "
                    "same mechanism of action was tried) under current or "
                    "previous coverage and stopped because it did not work or "
                    "caused an adverse event, or is not in the patient's best "
                    "interest for reasons the statute lists. The insurer must "
                    "decide within 72 hours, or 24 hours in exigent "
                    "circumstances, or the request is granted. The law covers "
                    "individual policies and individual and group HMO and "
                    "nonprofit plan contracts, and not short-term plans; the "
                    "insurer may still require a generic, biosimilar or "
                    "interchangeable biologic first."
                ),
                quote=(
                    "An insurer shall expeditiously grant an exception to the "
                    "health insurance policy's, health care plan's or "
                    "certificate of insurance's step therapy protocol"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        MID_YEAR_DRUG_CHANGE: (
            StatePolicy(
                source="N.M. Stat. Ann. § 59A-22-49.4",
                url="https://www.legalfix.com/statutes/state-codes/new-mexico/chapter-59a/article-22/section-59a-22-49-4",
                dated="policies from 2014-01-01",
                text=(
                    "An individual or group health insurance policy with tiered "
                    "drug benefits may not remove a drug, move it to a higher "
                    "tier, raise its cost sharing, or add prior authorization, "
                    "a quantity limit or step therapy within 120 days of an "
                    "earlier change to coverage of that drug, unless a generic "
                    "version is available. The insurer must also give the "
                    "affected insured at least 60 days' advance written notice "
                    "of any such change. It may remove a drug at once if the "
                    "FDA deems it unsafe or it has left the market. The law "
                    "limits how often coverage changes and requires notice; it "
                    "does not freeze coverage for the whole plan year."
                ),
                quote=(
                    "The insurer shall give the affected insured at least sixty "
                    "days' advance written notice of the impending change when "
                    "it is determined that one of the following modifications "
                    "will be made to a formulary"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "NV": {
        BIOMARKER_TESTING: (
            StatePolicy(
                source="Nev. Rev. Stat. §§ 689A.0446, 689B.0361, 689C.1688, 695B.19087, 695C.16932 and 695G.1703",
                url="https://www.leg.state.nv.us/nrs/NRS-689A.html",
                dated="Policies issued or renewed on or after October 1, 2023",
                text=(
                    "Nevada requires health insurers to cover medically "
                    "necessary biomarker testing for the diagnosis, treatment, "
                    "appropriate management and ongoing monitoring of cancer "
                    "when medical and scientific evidence supports it, "
                    "including FDA labeling, Medicare national or local "
                    "coverage determinations, or nationally recognized clinical "
                    "practice guidelines or consensus statements. The law "
                    "reaches individual, group and small employer coverage, "
                    "HMOs and managed care organizations. It is limited to "
                    "cancer, and it does not require screening tests or "
                    "out-of-network testing; prior authorization requests must "
                    "be answered within 72 hours, or 24 hours if urgent."
                ),
                quote=(
                    "include in the policy coverage for medically necessary "
                    "biomarker testing for the diagnosis, treatment, "
                    "appropriate management and ongoing monitoring of cancer "
                    "when such biomarker testing is supported by medical and "
                    "scientific evidence"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
            StatePolicy(
                source="Nev. Rev. Stat. §§ 689A.04049, 689B.0314, 689C.1673, 695B.1911, 695C.17347 and 695G.1712",
                url="https://www.leg.state.nv.us/nrs/NRS-689A.html",
                dated="Policies issued or renewed on or after January 1, 2022",
                text=(
                    "Nevada requires health insurers to cover screening, "
                    "genetic counseling and testing for harmful mutations in "
                    "the BRCA gene for women in the circumstances where state "
                    "law directs primary care providers to screen, counsel or "
                    "test. Those circumstances include a personal or family "
                    "history of breast, ovarian, tubal or peritoneal cancer, or "
                    "an ancestry associated with a harmful BRCA mutation, with "
                    "testing when it is clinically indicated after counseling. "
                    "The law reaches individual, group and small employer "
                    "coverage, HMOs and managed care organizations, through "
                    "in-network providers."
                ),
                quote=(
                    "An insurer that issues a policy of health insurance shall "
                    "provide coverage for screening, genetic counseling and "
                    "testing for harmful mutations in the BRCA gene for women "
                    "under circumstances where such screening, genetic "
                    "counseling or testing, as applicable, is required by NRS "
                    "457.301."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        STEP_THERAPY: (
            StatePolicy(
                source="Nev. Rev. Stat. §§ 689A.04043 (individual), 689B.0307 (group), 689C.1681 (small employer) and 695G.1639 (managed care organizations)",
                url="https://www.leg.state.nv.us/nrs/NRS-695G.html",
                dated="Plans issued or renewed on or after January 1, 2024",
                text=(
                    "A plan must grant an exemption from step therapy when the "
                    "attending practitioner submits a statement and any "
                    "necessary documentation showing that each drug required "
                    "earlier in the sequence is contraindicated or will likely "
                    "cause harm, is expected to be ineffective, was already "
                    "tried under any plan and stopped because it did not work "
                    "or caused an adverse event, or is not in the patient's "
                    "best interest based on medical necessity, or that the "
                    "patient is stable on the prescribed drug. The plan must "
                    "respond within 2 business days, or 24 hours in exigent "
                    "circumstances, or the request is deemed granted. The law "
                    "covers individual, group, small employer and managed care "
                    "plans; a separate statute governs certain cancer drugs."
                ),
                quote=(
                    "Has been tried by the insured, regardless of whether the "
                    "insured was covered by the current health care plan at the "
                    "time, and was discontinued due to lack of efficacy or "
                    "effectiveness, diminished effect or an adverse event "
                    "relating to the prescription drug;"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        MID_YEAR_DRUG_CHANGE: (
            StatePolicy(
                source="Nev. Admin. Code §§ 689A.425 and 695C.175",
                url="https://www.leg.state.nv.us/nac/NAC-689A.html",
                dated="eff. 2016-01-01",
                text=(
                    "For individual market plans, a carrier or HMO using an "
                    "approved formulary may not remove a drug from it, or move "
                    "the drug to a tier with higher cost sharing, during the "
                    "plan year for which the formulary was approved. Exceptions "
                    "apply if the drug lacks FDA approval, the FDA questions "
                    "its safety, or it is approved for sale without a "
                    "prescription, and a brand-name drug may move up a tier "
                    "when a generic alternative is added at the same or a lower "
                    "tier. The individual carrier rule excludes grandfathered "
                    "plans, and neither rule covers group plans."
                ),
                quote=(
                    "Remove a prescription drug from the formulary; or (b) If "
                    "the formulary includes two or more tiers of benefits "
                    "providing for different deductibles, copayments or "
                    "coinsurance applicable to the prescription drugs in each "
                    "tier, move a drug to a tier with a larger deductible, "
                    "copayment or coinsurance, during the plan year for which "
                    "the formulary was approved by the Commissioner."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
            StatePolicy(
                source="Nev. Rev. Stat. § 687B.4095",
                url="https://www.leg.state.nv.us/nrs/NRS-687B.html",
                dated="",
                text=(
                    "An insurer may move a drug to a higher cost tier only on "
                    "January 1 for individual policies, only on January 1 or "
                    "July 1 for small employer policies, or on a date when it "
                    "adds a generic alternative at the same or a lower cost "
                    "tier. This section limits tier changes only; it says it "
                    "does not stop an insurer from removing a drug from the "
                    "formulary. It does not apply to grandfathered plans or "
                    "large group policies."
                ),
                quote=(
                    "the insurer may move the prescription drug from a lower "
                    "cost tier to a higher cost tier only: (a) On January 1;"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        FERTILITY: (
            StatePolicy(
                source="NRS 689A.04195, 689B.03145 and 695C.1721",
                url="https://www.leg.state.nv.us/NRS/NRS-689B.html",
                dated="January 1, 2027",
                text=(
                    "Beginning January 1, 2027, Nevada requires individual "
                    "policies, group policies, and health maintenance "
                    "organization plans to cover medically necessary fertility "
                    "preservation when the patient has breast or ovarian cancer "
                    "and the cancer or its treatment may directly or indirectly "
                    "cause infertility. The procedure must be consistent with "
                    "established medical practice or guidelines of the American "
                    "Society for Reproductive Medicine or the American Society "
                    "of Clinical Oncology. An insurer affiliated with a "
                    "religious organization may decline on religious grounds "
                    "with written notice, and the law does not require in vitro "
                    "fertilization coverage."
                ),
                quote=(
                    "is medically necessary to preserve fertility because the "
                    "insured has been diagnosed with breast or ovarian cancer "
                    "and: (a) The cancer may, in the judgment of a provider of "
                    "health care, directly or indirectly cause infertility"
                ),
                checked=datetime.date(2027, 1, 2),
                starts=datetime.date(2027, 1, 1),
            ),
        ),
    },
    "NY": {
        BIOMARKER_TESTING: (
            StatePolicy(
                source="N.Y. Ins. Law §§ 3216(i)(11-c), 3221(l)(11-c) and 4303(p-1)",
                url="https://newyork.public.law/laws/n.y._insurance_law_section_3221",
                dated="Section 3221 as updated June 5, 2026",
                text=(
                    "New York requires individual and group policies that "
                    "provide medical, major medical or similar comprehensive "
                    "coverage to cover biomarker precision medical testing to "
                    "diagnose, treat, appropriately manage or monitor a disease "
                    "or condition, to guide treatment decisions, when one or "
                    "more listed sources recognizes the test as effective and "
                    "appropriate. Those sources are FDA labeling, Medicare "
                    "national or local coverage determinations, nationally "
                    "recognized clinical practice guidelines, and peer-reviewed "
                    "literature. The law defines covered testing as performed "
                    "at a participating in-network laboratory."
                ),
                quote=(
                    "shall provide coverage for biomarker precision medical "
                    "testing for the purposes of diagnosis, treatment, or "
                    "appropriate management of, or ongoing monitoring to guide "
                    "treatment decisions for, an insured’s disease or condition "
                    "when one or more of the following recognizes the efficacy "
                    "and appropriateness of biomarker precision medical testing"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        STEP_THERAPY: (
            StatePolicy(
                source="N.Y. Insurance Law § 4903(c-1) and (c-2)",
                url="https://newyork.public.law/laws/n.y._insurance_law_section_4903",
                dated="Updated June 5, 2026",
                text=(
                    "A plan's utilization review agent must grant a step "
                    "therapy override within 72 hours of receiving a health "
                    "care professional's supporting rationale and documentation "
                    "showing that the required drug is contraindicated or will "
                    "likely cause an adverse reaction or harm, it is expected "
                    "to be ineffective based on the patient's known clinical "
                    "characteristics, the patient already tried it, or a drug "
                    "in the same class or with the same mechanism of action, "
                    "under the current or a previous plan and stopped because "
                    "it did not work or caused an adverse event, the patient is "
                    "stable on the prescribed drug, or the required drug is not "
                    "in the patient's best interest for reasons the statute "
                    "lists. The time is 24 hours when the patient's health is "
                    "in serious jeopardy without the drug, and a missed "
                    "deadline counts as an override. The law applies to health "
                    "insurers and nonprofit health plans regulated under New "
                    "York's Insurance Law, and a plan may still require an "
                    "AB-rated generic first."
                ),
                quote=(
                    "A utilization review agent shall grant a step therapy "
                    "protocol override determination within seventy-two hours "
                    "of the receipt of information that includes supporting "
                    "rationale and documentation from a health care "
                    "professional"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        MID_YEAR_DRUG_CHANGE: (
            StatePolicy(
                source="N.Y. Ins. Law §§ 3242(c) and 4329(c)",
                url="https://newyork.public.law/laws/n.y._insurance_law_section_3242",
                dated="",
                text=(
                    "From the start to the end of the plan year, an insurer may "
                    "not remove a drug from the formulary, move it to a tier "
                    "with higher cost sharing, or add utilization management "
                    "restrictions to it, unless the change occurs at "
                    "enrollment, issuance or renewal. Exceptions allow a tier "
                    "increase when an AB-rated generic or interchangeable "
                    "biological product is added at the same time, and removal "
                    "or new restrictions based on FDA market or safety action. "
                    "A higher tier copayment is otherwise allowed only if it "
                    "does not apply to a patient already taking the drug or "
                    "already diagnosed with a condition it treats. Changes for "
                    "the next plan year need 90 days' notice, and collective "
                    "bargaining agreements are not overridden."
                ),
                quote=(
                    "an insurer shall not: (A) remove a prescription drug from "
                    "a formulary; (B) move a prescription drug to a tier with a "
                    "larger deductible, copayment, or coinsurance if the "
                    "formulary includes two or more tiers of benefits"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        FERTILITY: (
            StatePolicy(
                source="N.Y. Ins. Law §§ 3221(k)(6) and 4303(s)",
                url="https://newyork.public.law/laws/n.y._insurance_law_section_3221",
                dated="updated June 5, 2026",
                text=(
                    "New York requires every large group policy that provides "
                    "medical or similar comprehensive coverage to cover three "
                    "cycles of in vitro fertilization (IVF) used to treat "
                    "infertility. Group policies of any size may not exclude "
                    "diagnosis and treatment of an otherwise covered "
                    "correctable medical condition solely because it results in "
                    "infertility, and a group policy with drug coverage must "
                    "cover FDA-approved infertility drugs. Insurers may not "
                    "discriminate based on age, sex, sexual orientation, "
                    "marital status, or gender identity; small group and "
                    "individual policies are not required to cover IVF."
                ),
                quote=(
                    "Every large group policy delivered or issued for delivery "
                    "in this state that provides medical, major medical or "
                    "similar comprehensive-type coverage shall provide coverage "
                    "for three cycles of in-vitro fertilization used in the "
                    "treatment of infertility."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
            StatePolicy(
                source="N.Y. Ins. Law §§ 3216(i)(13), 3221(k)(6) and 4303(s)",
                url="https://newyork.public.law/laws/n.y._insurance_law_section_3216",
                dated="updated October 2, 2026",
                text=(
                    "New York requires individual and group policies, both "
                    "small and large, that provide medical or similar "
                    "comprehensive coverage to cover standard fertility "
                    "preservation services when a medical treatment, such as "
                    "surgery, radiation, or chemotherapy, may directly or "
                    "indirectly cause infertility. Ordinary deductibles, "
                    "coinsurance, and copayments may apply. Insurers may not "
                    "discriminate based on expected length of life, disability, "
                    "age, sex, sexual orientation, marital status, or gender "
                    "identity."
                ),
                quote=(
                    "shall provide coverage for standard fertility preservation "
                    "services when a medical treatment may directly or "
                    "indirectly cause iatrogenic infertility to an insured."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GROUND_AMBULANCE: (
            StatePolicy(
                source="N.Y. Ins. Law §§ 3216(i)(24), 3221(l)(15), and 4303(aa)",
                url="https://newyork.public.law/laws/n.y._insurance_law_section_3221",
                dated="Section 3221 updated June 5, 2026",
                text=(
                    "Policies with major medical or similar comprehensive "
                    "coverage must cover prehospital emergency medical "
                    "services, including ground transport to a hospital, for an "
                    "emergency condition when provided by a certified ambulance "
                    "service. The insurer must pay a negotiated rate or, "
                    "without one, the usual and customary charge, and that "
                    "payment is payment in full. The ambulance service may not "
                    "seek anything more from the patient than the policy's "
                    "copayment, coinsurance, or deductible. The law applies to "
                    "individual and group policies and to nonprofit health "
                    "service corporation contracts; it does not apply to "
                    "transfers between facilities unless the policy covers "
                    "them."
                ),
                quote=(
                    "An ambulance service reimbursed pursuant to this section "
                    "shall not charge or seek any reimbursement from, or have "
                    "any recourse against an insured for the services provided "
                    "pursuant to this paragraph, except for the collection of "
                    "copayments, coinsurance or deductibles for which the "
                    "insured is responsible for under the terms of the policy."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "OH": {
        STEP_THERAPY: (
            StatePolicy(
                source="Ohio Rev. Code § 3901.832",
                url="https://codes.ohio.gov/ohio-revised-code/section-3901.832",
                dated="Effective April 5, 2019",
                text=(
                    "A health plan issuer must grant a step therapy exemption "
                    "if the required drug is contraindicated for the patient "
                    "under its FDA prescribing information, if the patient "
                    "tried it (or an AB-rated version) under the current or a "
                    "previous plan and stopped because it did not work or "
                    "caused an adverse event, or if the patient is stable on "
                    "the prescribed drug, although the plan may require a "
                    "stable patient to try a pharmaceutical alternative. The "
                    "issuer must decide within 10 calendar days, or 48 hours "
                    "for urgent care services, or the request is deemed "
                    "granted. The law applies to individual and group health "
                    "benefit plans regulated by Ohio, and this section does not "
                    "cover Medicaid or Medicare."
                ),
                quote=(
                    "The patient has tried the required prescription drug while "
                    "under their current, or a previous, health benefit plan, "
                    "or another United States food and drug administration "
                    "approved AB-rated prescription drug, and such prescription "
                    "drug was discontinued due to lack of efficacy or "
                    "effectiveness, diminished effect, or an adverse event."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        FERTILITY: (
            StatePolicy(
                source="Ohio Rev. Code § 1751.01(A)",
                url="https://codes.ohio.gov/ohio-revised-code/section-1751.01",
                dated="",
                text=(
                    "Ohio law lists infertility services, when medically "
                    "necessary, among the basic health care services of health "
                    "insuring corporations (the state's term for HMOs). A "
                    "health insuring corporation generally may not offer "
                    "coverage for one listed basic health care service unless "
                    "it offers coverage for all of them. The law does not "
                    "define infertility services or mention in vitro "
                    "fertilization, it excludes experimental procedures, and "
                    "this rule does not apply to other insurers or to Medicaid "
                    "coverage."
                ),
                quote=(
                    "Preventive health care services, including, but not "
                    "limited to, voluntary family planning services, "
                    "infertility services, periodic physical examinations, "
                    "prenatal obstetrical care, and well-child care"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GROUND_AMBULANCE: (
            StatePolicy(
                source="Ohio Rev. Code § 3902.51",
                url="https://codes.ohio.gov/ohio-revised-code/section-3902.51",
                dated="Effective April 12, 2021",
                text=(
                    "A health plan issuer must reimburse an out-of-network "
                    "ambulance for emergency services provided to a covered "
                    "person, and it may not charge the patient cost sharing at "
                    "a higher rate than if the services were in network. For "
                    "emergency services provided in Ohio, the ambulance may not "
                    "bill the patient for the difference between the plan's "
                    "payment and its charge. The law covers emergency services "
                    "only and applies to health benefit plans from "
                    "state-regulated health plan issuers."
                ),
                quote=(
                    "For emergency services provided by an out-of-network "
                    "ambulance in this state, neither the ambulance nor an "
                    "out-of-network provider shall bill a covered person for "
                    "the difference between the health plan issuer's "
                    "reimbursement and the ambulance's or provider's charge for "
                    "the services."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "OK": {
        BIOMARKER_TESTING: (
            StatePolicy(
                source="Okla. Stat. tit. 36, § 6060.5a",
                url="https://www.oklegislature.gov/OK_Statutes/CompleteTitles/os36.pdf",
                dated="Effective January 1, 2024; Oklahoma Insurance Department Bulletin 2025-06, October 17, 2025",
                text=(
                    "Oklahoma requires health benefit plans offered, issued or "
                    "renewed in the state to cover biomarker testing to "
                    "diagnose, treat, appropriately manage or monitor a disease "
                    "or condition, to guide treatment decisions, when the test "
                    "has clinical utility shown by medical and scientific "
                    "evidence. That evidence includes FDA labeling, Medicare "
                    "national or local coverage determinations, and nationally "
                    "recognized clinical practice guidelines and consensus "
                    "statements. The plan must limit disruptions in care and "
                    "keep an accessible process for patients and prescribers to "
                    "ask for an exception."
                ),
                quote=(
                    "A contract provided with a health benefit plan under this "
                    "section shall include biomarker testing for the purpose of "
                    "diagnosis, treatment, appropriate management, or ongoing "
                    "monitoring of an insured’s disease or condition to guide "
                    "treatment decisions when the biomarker test provides "
                    "clinical utility"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
            StatePolicy(
                source="Okla. Stat. tit. 36, § 6060.5b",
                url="https://www.oklegislature.gov/cf_pdf/2025-26%20ENR/SB/SB109%20ENR.PDF",
                dated="Senate Bill 109 (2025), effective November 1, 2025",
                text=(
                    "Oklahoma requires health benefit plans offered, issued or "
                    "renewed in the state to cover clinical genetic testing for "
                    "an inherited gene mutation for people with a personal or "
                    "family history of cancer, when the test has clinical "
                    "utility and a health care provider orders or recommends it "
                    "in line with evidence such as NCCN recommendations of "
                    "Category 2A or higher, Medicare coverage determinations, "
                    "or nationally recognized guidelines. Deductibles, "
                    "copayments and coinsurance do not apply, except that some "
                    "high-deductible plans tied to health savings accounts may "
                    "apply the minimum deductible first."
                ),
                quote=(
                    "Clinical genetic testing for an inherited gene mutation "
                    "for individuals with a personal or family history of "
                    "cancer when such test provides clinical utility and when "
                    "ordered or recommended by a health care provider in "
                    "accordance with medical and scientific evidence"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        STEP_THERAPY: (
            StatePolicy(
                source="Okla. Stat. tit. 63, § 7310",
                url="https://www.oklegislature.gov/OK_Statutes/CompleteTitles/os63.pdf",
                dated="Effective November 1, 2019",
                text=(
                    "A health insurance plan must grant a step therapy "
                    "exception when the prescriber's completed justification, "
                    "with clinical documentation if needed, supports that the "
                    "required drug is contraindicated or will likely cause an "
                    "adverse reaction or harm, that it is expected to be "
                    "ineffective based on the patient's known clinical "
                    "characteristics, that the patient already tried it under "
                    "the current or a previous plan and stopped because it did "
                    "not work or caused an adverse event, that it is not in the "
                    "patient's best interest based on medical necessity, or "
                    "that the patient is stable on the prescribed drug under "
                    "the current or a previous plan. The plan must respond "
                    "within 72 hours, or 24 hours in exigent circumstances, or "
                    "the exception is deemed granted. The law covers individual "
                    "and group health insurance policies and HMOs, and also the "
                    "Oklahoma Medicaid Program and the state employee plan."
                ),
                quote=(
                    "A health insurance plan provider shall respond to a "
                    "request for a step therapy exception, or any appeal "
                    "therefor, within seventy-two (72) hours of receipt of the "
                    "request or appeal."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        MID_YEAR_DRUG_CHANGE: (
            StatePolicy(
                source="Okla. Stat. tit. 36, § 6850.1",
                url="https://oksenate.gov/sites/default/files/2019-12/os36.pdf",
                dated="eff. 2013-11-01",
                text=(
                    "This is a notice requirement only; it does not bar the "
                    "change. A health benefit plan that covers prescription "
                    "drugs must notify an enrollee who is taking a drug at "
                    "least 60 days before deleting it from the formulary. "
                    "Generic substitutions are excepted, as are drugs the "
                    "plan's therapeutics committee finds subject to new safety "
                    "warnings or a safety recall."
                ),
                quote=(
                    "notify an enrollee presently taking a prescription drug of "
                    "any deletions, other than generic substitutions, in the "
                    "health benefit plan's prescription drug formulary. Such "
                    "notification shall be made in writing, or electronically "
                    "upon request of the enrollee, at least sixty (60) days "
                    "prior."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        FERTILITY: (
            StatePolicy(
                source="Okla. Stat. tit. 36, § 6060.8b",
                url="https://www.oklegislature.gov/OK_Statutes/CompleteTitles/os36.pdf",
                dated="January 1, 2025",
                text=(
                    "Oklahoma requires health benefit plans offered, issued, or "
                    "renewed since January 1, 2025 to cover standard fertility "
                    "preservation services for people of reproductive age "
                    "diagnosed with cancer when a medically necessary treatment "
                    "may directly or indirectly cause infertility. Plans may "
                    "not require preauthorization for these services, but may "
                    "apply cost sharing, maximum benefits, and reasonable "
                    "limitations. Storage is not included, a religious employer "
                    "may request an exemption, and the law does not require in "
                    "vitro fertilization coverage."
                ),
                quote=(
                    "shall provide coverage for standard fertility preservation "
                    "services, only for individuals diagnosed with cancer and "
                    "who are within reproductive age, when a medically "
                    "necessary treatment may directly or indirectly cause "
                    "iatrogenic infertility."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GROUND_AMBULANCE: (
            StatePolicy(
                source="Okla. Stat. tit. 36, §§ 6050.1-6050.3 (Out-of-Network Ambulance Service Provider Act)",
                url="https://www.oklegislature.gov/cf_pdf/2025-26%20ENR/SB/SB1067%20ENR.PDF",
                dated="As amended effective January 1, 2026",
                text=(
                    "A health care insurer must pay an out-of-network ground "
                    "ambulance provider the local government rate submitted to "
                    "the Insurance Department or, if there is none, the lesser "
                    "of 325 percent of Medicare or billed charges. That payment "
                    "is payment in full, and the ambulance provider may not "
                    "bill the patient for anything beyond the plan's copayment, "
                    "coinsurance, deductible, and other cost sharing. Where a "
                    "submitted local rate applies, that cost sharing may not "
                    "exceed the in-network amount. The law is not limited to "
                    "emergencies and covers plans issued by state-regulated "
                    "insurers and HMOs; it does not cover Medicaid managed "
                    "care, and its payment rates lapse unless the Legislature "
                    "acts before December 31, 2027."
                ),
                quote=(
                    "An ambulance service provider is prohibited from billing "
                    "the enrollee for any additional amounts for the paid "
                    "covered ambulance services in excess of what the health "
                    "care insurer pays."
                ),
                checked=datetime.date(2027, 1, 2),
                ends=datetime.date(2027, 12, 31),
            ),
        ),
    },
    "OR": {
        STEP_THERAPY: (
            StatePolicy(
                source="Or. Rev. Stat. § 743B.602",
                url="https://oregon.public.law/statutes/ors_743b.602",
                dated="Last amended 2021",
                text=(
                    "An insurer must approve a step therapy exception when the "
                    "prescriber's evidence is sufficient to establish that the "
                    "required drug is contraindicated or will cause a "
                    "clinically predictable adverse reaction, is expected to be "
                    "ineffective, was already tried (or a drug in the same "
                    "class or with the same mechanism of action was tried) and "
                    "stopped because it did not work or caused an adverse "
                    "reaction, or is not in the patient's best interest based "
                    "on medical necessity, or that the patient has done well on "
                    "the prescribed drug for at least 90 days under the current "
                    "or immediately preceding coverage and changing may cause "
                    "harm. The insurer must decide within 72 hours or two "
                    "business days, whichever is later, or one business day in "
                    "exigent circumstances, or the request is deemed granted. "
                    "The law applies to health benefit plans and other "
                    "insurance policies that reimburse prescription drugs, and "
                    "a plan may still require an AB-rated generic or a "
                    "biosimilar first."
                ),
                quote=(
                    "Grant or deny a request for an exception to step therapy "
                    "or an appeal of a denial of coverage no later than 72 "
                    "hours or two business days, whichever is later, after "
                    "receipt of the request unless exigent circumstances exist."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GROUND_AMBULANCE: (
            StatePolicy(
                source="ORS 743B.292",
                url="https://www.oregonlegislature.gov/bills_laws/ors/ors743B.html",
                dated="2025 Or. Laws ch. 614, effective January 1, 2026",
                text=(
                    "A ground ambulance service may not bill a patient for "
                    "covered ground ambulance services once the patient has "
                    "paid the in-network cost-sharing amount in the health "
                    "benefit plan. The plan must pay the established local rate "
                    "or, if there is none, at least 325 percent of the Medicare "
                    "rate. The law covers public and private ambulance "
                    "organizations, both emergency care and medically necessary "
                    "transport between health care facilities, and health "
                    "benefit plans issued, renewed, or extended on or after "
                    "January 1, 2026. Self-funded group plans and the public "
                    "employee and educator benefit boards are covered only if "
                    "they elect to participate."
                ),
                quote=(
                    "A ground ambulance service may not bill an enrollee for "
                    "covered ground ambulance services if the enrollee has paid "
                    "the in-network cost-sharing amount specified in the "
                    "enrollee’s health benefit plan."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "PA": {
        BIOMARKER_TESTING: (
            StatePolicy(
                source="Section 635.9 of the Insurance Company Law of 1921 (Act 39 of 2024), 40 P.S. § 764o",
                url="https://www.palegis.us/statutes/unconsolidated/law-information/view-statute?txtType=PDF&SessYr=2024&SessInd=0&ActNum=0039.",
                dated="Approved July 1, 2024; effective in 180 days",
                text=(
                    "Pennsylvania requires insurers that offer, issue or renew "
                    "health insurance policies in the state to include "
                    "biomarker testing as a covered benefit for the diagnosis, "
                    "treatment, appropriate management or ongoing monitoring of "
                    "a disease or condition to guide treatment decisions. "
                    "Coverage remains subject to the policy's medical "
                    "necessity, utilization review and cost-sharing terms, and "
                    "must be administered in a similar manner to other health "
                    "care services. Covered testing must be done at a "
                    "participating in-network laboratory, screening is not "
                    "required, and Medicaid and CHIP managed care plans have a "
                    "parallel duty."
                ),
                quote=(
                    "An insurer that offers, issues or renews a health "
                    "insurance policy in this Commonwealth shall include "
                    "biomarker testing as a covered benefit."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
            StatePolicy(
                source="Section 633.1 of the Insurance Company Law of 1921 (Act 1 of 2023)",
                url="https://www.palegis.us/statutes/unconsolidated/law-information/view-statute?txtType=PDF&SessYr=2023&SessInd=0&ActNum=0001.",
                dated="Approved May 1, 2023; effective in 60 days",
                text=(
                    "Pennsylvania requires individual and group health "
                    "insurance policies to cover BRCA-related genetic "
                    "counseling and genetic testing. The minimum coverage is "
                    "all costs of genetic counseling and, if indicated after "
                    "counseling, a laboratory test of the BRCA1 and BRCA2 genes "
                    "for people assessed with a clinical risk tool to be at "
                    "increased risk because of a personal or family history of "
                    "breast or ovarian cancer. Limited policies such as "
                    "accident-only, specified disease and Medicare supplement "
                    "policies are excluded."
                ),
                quote=(
                    "The minimum coverage required shall include all costs "
                    "associated with genetic counseling and, if indicated after "
                    "genetic counseling, a genetic laboratory test of the BRCA1 "
                    "and BRCA2 genes for individuals assessed to be at an "
                    "increased risk"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        STEP_THERAPY: (
            StatePolicy(
                source="40 P.S. § 991.2156 (Insurance Company Law of 1921, § 2156)",
                url="https://www.palegis.us/statutes/unconsolidated/law-information/view-statute?txtType=PDF&SessYr=1921&SessInd=0&ActNum=0284.&chpt=021.&subchpt=000.&sctn=056.&subsctn=000.",
                dated="Added November 3, 2022 (Act 146 of 2022)",
                text=(
                    "An insurer with step therapy criteria for a drug must "
                    "consider a request for an exception, based on the "
                    "patient's individualized clinical condition, as part of "
                    "its prior authorization process. It must consider at least "
                    "contraindications and adverse reactions, the effectiveness "
                    "and past outcome of each required drug, the expected "
                    "outcome of the requested drug, and whether the patient "
                    "already satisfied a previous insurer's step therapy "
                    "protocol. Decisions are due within 24 hours if urgent, and "
                    "otherwise within two business days but not more than 72 "
                    "hours; the law applies to insurers and also to Medicaid "
                    "and CHIP managed care plans, and it requires these factors "
                    "to be considered rather than guaranteeing an exception."
                ),
                quote=(
                    "A request for an exception to an insurer's or MA or CHIP "
                    "managed care plan's step therapy criteria shall be based "
                    "on the covered person's or enrollee's individualized "
                    "clinical condition and consider at least all of the "
                    "following: (i) Contraindications, including adverse "
                    "reactions."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        MID_YEAR_DRUG_CHANGE: (
            StatePolicy(
                source="28 Pa. Code § 9.673(e)",
                url="https://www.pacodeandbulletin.gov/Display/pacode?file=/secure/pacode/data/028/chapter9/s9.673.html&d=reduce",
                dated="",
                text=(
                    "This is a notice requirement only, and the notice goes to "
                    "health care providers rather than patients. A managed care "
                    "plan that uses a drug formulary must give providers at "
                    "least 30 days' notice of formulary changes, except when "
                    "the change results from FDA approval or withdrawal of "
                    "approval of a drug. The same section requires a written "
                    "exception process for a non-formulary drug when the "
                    "formulary equivalent has been ineffective or is reasonably "
                    "expected to cause harm."
                ),
                quote=(
                    "A plan shall provide at least 30 days notice of formulary "
                    "changes to health care providers, except when the change "
                    "is due to approval or withdrawal of approval of the Food "
                    "and Drug Administration of a drug."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "RI": {
        BIOMARKER_TESTING: (
            StatePolicy(
                source="R.I. Gen. Laws §§ 27-18-89 and 27-41-94",
                url="https://webserver.rilegislature.gov/Statutes/TITLE27/27-18/27-18-89.htm",
                dated="Plans issued or renewed on or after January 1, 2024",
                text=(
                    "Rhode Island requires individual and group health "
                    "insurance contracts and HMO plans to cover biomarker "
                    "testing to diagnose, treat, appropriately manage or "
                    "monitor a disease or condition, to guide treatment "
                    "decisions, when the test has clinical utility shown by "
                    "medical and scientific evidence. That evidence includes "
                    "FDA labeling, Medicare national or local coverage "
                    "determinations, and nationally recognized clinical "
                    "practice guidelines and consensus statements. The plan "
                    "must offer a clear and accessible process for patients and "
                    "prescribers to ask for an exception."
                ),
                quote=(
                    "Biomarker testing must be covered for the purposes of "
                    "diagnosis, treatment, appropriate management, or ongoing "
                    "monitoring of an enrollee’s disease or condition to guide "
                    "treatment decisions, when the test provides clinical "
                    "utility as demonstrated by medical and scientific evidence"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        MID_YEAR_DRUG_CHANGE: (
            StatePolicy(
                source="R.I. Gen. Laws §§ 27-18-50(d) (insurers) and 27-41-51(d) (HMOs)",
                url="https://webserver.rilegislature.gov/Statutes/TITLE27/27-18/27-18-50.htm",
                dated="P.L. 2017, ch. 274 and 361",
                text=(
                    "This is a notice requirement only; it does not bar the "
                    "change. Before it removes a drug from its formulary or "
                    "changes the drug's preferred or tiered cost-sharing "
                    "status, a health insurer or HMO must give all adversely "
                    "affected members at least 30 days' direct notice, and must "
                    "also notify prescribers. The notice must name the drug, "
                    "say what is changing, and explain how to get a coverage "
                    "determination or medical exception. Drugs deemed unsafe or "
                    "removed from the market may be dropped at once."
                ),
                quote=(
                    "All adversely affected members must be provided at least "
                    "thirty (30) days’ notice prior to the date such change "
                    "becomes effective by a direct notification"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        FERTILITY: (
            StatePolicy(
                source="R.I. Gen. Laws §§ 27-18-30 and 27-41-33",
                url="https://webserver.rilegislature.gov/Statutes/TITLE27/27-18/27-18-30.htm",
                dated="",
                text=(
                    "Rhode Island requires health insurance policies and HMO "
                    "contracts that include pregnancy-related benefits to cover "
                    "medically necessary diagnosis and treatment of infertility "
                    "for women between the ages of 25 and 42. They must also "
                    "cover standard fertility preservation services when a "
                    "medically necessary treatment may directly or indirectly "
                    "cause infertility. A copayment of up to 20 percent may be "
                    "charged for services whose sole purpose is treating "
                    "infertility, and the law does not specifically mention in "
                    "vitro fertilization."
                ),
                quote=(
                    "shall provide coverage for medically necessary expenses of "
                    "diagnosis and treatment of infertility for women between "
                    "the ages of twenty-five (25) and forty-two (42) years and "
                    "for standard fertility-preservation services when a "
                    "medically necessary medical treatment may directly or "
                    "indirectly cause iatrogenic infertility to a covered "
                    "person."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "SD": {
        STEP_THERAPY: (
            StatePolicy(
                source="S.D. Codified Laws § 58-17H-55",
                url="https://sdlegislature.gov/api/Statutes/58-17H-55.html",
                dated="Enacted 2020 (SL 2020, ch. 209)",
                text=(
                    "A health carrier must approve a step therapy override if "
                    "the required drug is contraindicated under its prescribing "
                    "information or is likely to cause harm because of a "
                    "documented adverse event or medical condition, is expected "
                    "to be ineffective, was already tried at an equivalent dose "
                    "under the current or a previous plan and stopped for lack "
                    "of effectiveness, or if the patient is having a positive "
                    "outcome on the prescribed drug under the current or a "
                    "previous plan. The carrier must decide within five "
                    "calendar days of complete documentation, or 72 hours for "
                    "urgent care, or the exception is deemed granted. The law "
                    "applies to health carriers and health benefit plans in "
                    "South Dakota."
                ),
                quote=(
                    "A step therapy override exception shall be approved by a "
                    "health carrier, health benefit plan, or utilization review "
                    "organization if any of the following circumstances apply:"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "TN": {
        STEP_THERAPY: (
            StatePolicy(
                source="Tenn. Code § 56-7-3502",
                url="https://publications.tnsosfiles.com/acts/112/pub/pc1020.pdf",
                dated="Effective January 1, 2023 (Public Chapter 1020 of 2022)",
                text=(
                    "A health carrier must grant a step therapy exception if "
                    "the required drug is contraindicated or will likely cause "
                    "harm because of a documented adverse event or medical "
                    "condition, is expected to be ineffective, or is not in the "
                    "patient's best interest for reasons the statute lists, or "
                    "if the patient is doing well on the prescribed drug under "
                    "a current or previous plan and the provider documents that "
                    "the change is expected to be ineffective or harmful. The "
                    "carrier must decide within the turnaround times set by "
                    "Tennessee's utilization review law, or the exception is "
                    "granted. The law applies to group health coverage and not "
                    "to TennCare or CoverKids, and a plan may still require an "
                    "AB-rated generic or interchangeable biologic first."
                ),
                quote=(
                    "The required prescription drug is expected to be "
                    "ineffective based on the known clinical characteristics of "
                    "the patient and the known characteristics of the "
                    "prescription drug regimen;"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        MID_YEAR_DRUG_CHANGE: (
            StatePolicy(
                source="Tenn. Code Ann. § 56-7-2359(c)",
                url="https://www.legalfix.com/statutes/state-codes/tennessee/title-56/chapter-7/part-23/section-56-7-2359",
                dated="",
                text=(
                    "If a health insurance issuer removes a drug from a "
                    "previously approved formulary, it must let the enrollee "
                    "file a grievance about that decision within 60 days after "
                    "the provider is notified. An enrollee who files within 10 "
                    "days after learning, or after they should have known, of "
                    "the removal may continue to receive the drug until the "
                    "grievance process is complete. This does not apply when "
                    "the drug is removed because of patient care concerns or "
                    "harmful effects, and it does not apply to TennCare. The "
                    "law does not ban the removal."
                ),
                quote=(
                    "the subscriber or enrollee may continue to receive the "
                    "drug that is being removed from the formulary until the "
                    "managed health insurance issuer or health insurance issuer "
                    "completes the grievance process."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "TX": {
        BIOMARKER_TESTING: (
            StatePolicy(
                source="Tex. Ins. Code § 1372.003",
                url="https://texas.public.law/statutes/tex._ins._code_section_1372.003",
                dated="Effective September 1, 2023",
                text=(
                    "Texas requires health benefit plans to cover biomarker "
                    "testing to diagnose, treat, appropriately manage or "
                    "monitor a disease or condition, to guide treatment, when "
                    "the test is supported by FDA labeling, a Medicare national "
                    "or local coverage determination, nationally recognized "
                    "clinical practice guidelines, or consensus statements. "
                    "Coverage is required only when the test has clinical "
                    "utility, meaning it is evidence-based, scientifically "
                    "valid, informs the patient's outcome and the provider's "
                    "decision, and mainly addresses the issue for which it was "
                    "ordered. The law reaches individual, group and small "
                    "employer insurance and HMO coverage, and also Medicaid, "
                    "including Medicaid managed care, and CHIP."
                ),
                quote=(
                    "a health benefit plan must provide coverage for biomarker "
                    "testing for the purpose of diagnosis, treatment, "
                    "appropriate management, or ongoing monitoring of an "
                    "enrollee’s disease or condition to guide treatment when "
                    "the test is supported by the following kinds of medical "
                    "and scientific evidence"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        STEP_THERAPY: (
            StatePolicy(
                source="Tex. Ins. Code § 1369.0546",
                url="https://texas.public.law/statutes/tex._ins._code_section_1369.0546",
                dated="Effective September 1, 2017",
                text=(
                    "A health benefit plan issuer must grant a written step "
                    "therapy exception request if it includes the prescriber's "
                    "written statement, with supporting documentation, that the "
                    "required drug is contraindicated, will likely cause harm "
                    "or is expected to be ineffective; that the patient already "
                    "stopped it or a drug in the same class or with the same "
                    "mechanism of action, under this or another plan, because "
                    "it did not work or caused an adverse event; that it is not "
                    "in the patient's best interest for reasons the statute "
                    "lists; or that the patient is stable on a drug covered by "
                    "the current or a previous plan and the change is expected "
                    "to be ineffective or harmful. The request is considered "
                    "granted if not denied within 72 hours, or within 24 hours "
                    "when the prescriber states that denial makes death or "
                    "serious harm probable. The law covers individual, small "
                    "employer and large employer plans, including HMOs, and not "
                    "CHIP or Medicaid."
                ),
                quote=(
                    "if a health benefit plan issuer does not deny an exception "
                    "request described by Subsection (c) before 72 hours after "
                    "the health benefit plan issuer receives the request, the "
                    "request is considered granted."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        MID_YEAR_DRUG_CHANGE: (
            StatePolicy(
                source="Tex. Ins. Code § 1369.055",
                url="https://texas.public.law/statutes/tex._ins._code_section_1369.055",
                dated="eff. 2011-09-01",
                text=(
                    "A health benefit plan issuer that covers prescription "
                    "drugs must offer each enrollee, at the contracted benefit "
                    "level and until the plan renewal date, any drug that was "
                    "approved or covered under the plan for a medical condition "
                    "or mental illness, even if the drug has been removed from "
                    "the formulary. It reaches individual, small group and "
                    "large group coverage offered by insurers and HMOs. It does "
                    "not apply to Medicaid managed care or the children's "
                    "health insurance program."
                ),
                quote=(
                    "until the enrollee’s plan renewal date any prescription "
                    "drug that was approved or covered under the plan for a "
                    "medical condition or mental illness, regardless of whether "
                    "the drug has been removed from the health benefit plan’s "
                    "drug formulary before the plan renewal date."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
            StatePolicy(
                source="Tex. Ins. Code § 1369.0541",
                url="https://texas.public.law/statutes/tex._ins._code_section_1369.0541",
                dated="eff. 2011-09-01",
                text=(
                    "A health benefit plan issuer may modify drug coverage if "
                    "the change occurs at renewal, applies uniformly to "
                    "identical or substantially identical plans, and is "
                    "announced in writing at least 60 days ahead to affected "
                    "enrollees. Covered changes include removing a drug from "
                    "the formulary, adding prior authorization or step therapy, "
                    "changing a quantity limit, and moving a drug to a higher "
                    "cost-sharing tier unless a generic alternative is "
                    "available. It reaches individual, small group and large "
                    "group coverage, and not Medicaid managed care."
                ),
                quote=(
                    "A health benefit plan issuer may modify drug coverage "
                    "provided under a health benefit plan if: (1) the "
                    "modification occurs at the time of coverage renewal;"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        FERTILITY: (
            StatePolicy(
                source="Tex. Ins. Code § 1366.104",
                url="https://tcss.legis.texas.gov/resources/IN/htm/IN.1366.htm",
                dated="September 1, 2023",
                text=(
                    "Texas requires health benefit plans, including individual, "
                    "small employer, and large group plans and HMOs, to cover "
                    "fertility preservation services for a person who will "
                    "receive medically necessary cancer treatment, such as "
                    "surgery, chemotherapy, or radiation, that may directly or "
                    "indirectly impair fertility. This covers collecting and "
                    "preserving sperm, unfertilized eggs, and ovarian tissue, "
                    "but not storing them. It does not apply to Medicaid "
                    "managed care or the state child health plan, and it does "
                    "not require in vitro fertilization coverage."
                ),
                quote=(
                    "a health benefit plan must provide coverage for fertility "
                    "preservation services to a covered person who will receive "
                    "a medically necessary treatment for cancer, including "
                    "surgery, chemotherapy, or radiation"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
            StatePolicy(
                source="Tex. Ins. Code §§ 1366.003 to 1366.006",
                url="https://tcss.legis.texas.gov/resources/IN/htm/IN.1366.htm",
                dated="April 1, 2005",
                text=(
                    "Texas requires issuers of group health benefit plans that "
                    "provide pregnancy-related benefits only to offer coverage "
                    "of outpatient in vitro fertilization (IVF) to the plan's "
                    "holder or sponsor, who may reject the offer in writing. It "
                    "is not a requirement that the plan cover IVF. Where the "
                    "offered coverage is accepted, it must be provided to the "
                    "same extent as other pregnancy-related procedures, subject "
                    "to conditions such as use of the spouse's sperm and a "
                    "five-year infertility history or a listed condition, and "
                    "issuers affiliated with an objecting religious "
                    "denomination need not offer it."
                ),
                quote=(
                    "shall offer and make available to each holder or sponsor "
                    "of the plan coverage for services and benefits on an "
                    "expense incurred, service, or prepaid basis for outpatient "
                    "expenses that arise from in vitro fertilization "
                    "procedures."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GROUND_AMBULANCE: (
            StatePolicy(
                source="Tex. Ins. Code §§ 1271.159 and 1301.166, as extended by 2025 Tex. S.B. 916",
                url="https://texas.public.law/statutes/tex._ins._code_section_1301.166",
                dated="S.B. 916 effective September 1, 2025",
                text=(
                    "An HMO or preferred provider insurer must pay an "
                    "out-of-network ground emergency medical services provider "
                    "for covered care and transport at the local government's "
                    "submitted rate or, if there is none, the lesser of billed "
                    "charges or 325 percent of the Medicare rate. The provider "
                    "may not bill the patient, and the patient is not "
                    "financially responsible, for more than the plan's "
                    "copayment, coinsurance, and deductible. These sections "
                    "apply to HMO coverage and preferred provider benefit "
                    "plans, do not cover air ambulances, and expire September "
                    "1, 2027."
                ),
                quote=(
                    "may not bill an insured receiving a medical care or health "
                    "care service or supply or transport described by "
                    "Subsection (b) in, and the insured does not have financial "
                    "responsibility for, an amount greater than an applicable "
                    "copayment, coinsurance, and deductible under the insured’s "
                    "preferred provider benefit plan"
                ),
                checked=datetime.date(2027, 1, 2),
                ends=datetime.date(2027, 8, 31),
            ),
        ),
    },
    "UT": {
        MID_YEAR_DRUG_CHANGE: (
            StatePolicy(
                source="Utah Code § 31A-22-650(4)",
                url="https://codes.findlaw.com/ut/title-31a-insurance-code/ut-code-sect-31a-22-650/",
                dated="page current to 2025-01-01",
                text=(
                    "If an insurer changes its formulary for a drug in the "
                    "middle of a plan year, it may not apply the change to an "
                    "enrollee on an active course of treatment with that drug "
                    "unless it gives the enrollee notice at least 30 days "
                    "before. An insurer that removes a drug must also let the "
                    "enrollee or a network provider request an exemption for "
                    "continuity of care, and must have a process to decide that "
                    "request. This is a notice and exception rule, not a ban on "
                    "the change."
                ),
                quote=(
                    "the insurer may not implement the changes for an enrollee "
                    "that is on an active course of treatment for the drug "
                    "unless the insurer provides the enrollee with notice at "
                    "least 30 days before the day on which the change is "
                    "implemented."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GROUND_AMBULANCE: (
            StatePolicy(
                source="Utah Code §§ 31A-22-627.1 and 53-2d-503",
                url="https://le.utah.gov/xcode/Title31A/Chapter22/C31A-22-S627.1_2026050620260701.html",
                dated="Effective July 1, 2026",
                text=(
                    "A health benefit plan must accept a correctly charged "
                    "state-set base rate and mileage rate as an allowable "
                    "expense for a ground ambulance claim, and must pay the "
                    "provider directly even if it is out of network. A ground "
                    "ambulance provider may not charge more than those "
                    "state-set rates and may not balance bill the patient. If "
                    "the plan does not allow the full base rate and mileage "
                    "rate, however, the provider may bill the patient for the "
                    "unpaid part of those rates, so the plan's compliance "
                    "matters. The law is not limited to emergencies."
                ),
                quote=(
                    "For claims made under Section 53-2d-503, a health benefit "
                    "plan shall accept a correctly charged amount that is equal "
                    "to the base rate as an allowable expense."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "VA": {
        STEP_THERAPY: (
            StatePolicy(
                source="Va. Code § 38.2-3407.9:05",
                url="https://law.lis.virginia.gov/vacode/title38.2/chapter34/section38.2-3407.9:05/",
                dated="Plans issued or renewed on or after January 1, 2020",
                text=(
                    "A carrier must grant a step therapy exception when the "
                    "prescriber's justification and any needed documentation "
                    "support that the required drug is contraindicated, would "
                    "be ineffective, or was already tried under the current or "
                    "a previous plan and stopped because it did not work or "
                    "caused an adverse event, or that the patient is having a "
                    "positive outcome on the prescribed drug under the current "
                    "or immediately preceding plan. The carrier must respond "
                    "within 72 hours, or 24 hours in exigent circumstances, "
                    "including weekend hours, that the request is approved, "
                    "denied or needs more information. The law applies to "
                    "individual and group policies, HMOs and the state employee "
                    "plan, and not to Medicare, Medicaid or CHIP; a plan may "
                    "still require an AB-rated generic or interchangeable "
                    "biologic first."
                ),
                quote=(
                    "The carrier or utilization review organization shall "
                    "respond to a step therapy exception request within 72 "
                    "hours of receipt, including hours on weekends, that the "
                    "request is approved, denied, or requires supplementation."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        MID_YEAR_DRUG_CHANGE: (
            StatePolicy(
                source="Va. Code § 38.2-3407.9:01",
                url="https://law.lis.virginia.gov/vacode/title38.2/chapter34/section38.2-3407.9:01/",
                dated="2014, cc. 272, 297; page dated 2027-01-01",
                text=(
                    "An insurer or HMO must give affected individual or group "
                    "policyholders at least 30 days' written notice of a "
                    "formulary change, other than at renewal, that moves a drug "
                    "to a tier with higher cost sharing. A plan with a closed "
                    "formulary must also have a process for a patient who had "
                    "been receiving a non-formulary drug for at least six "
                    "months before the formulary was revised to get it without "
                    "added cost sharing. For that, the prescriber must find the "
                    "formulary drug inappropriate or a change a significant "
                    "health risk, and the plan must act on the request within "
                    "one business day. A generic equivalent is not treated as a "
                    "change in therapy, and the law does not ban the formulary "
                    "change."
                ),
                quote=(
                    "not less than 30 days' prior written notice of a "
                    "modification to a formulary that results in the movement "
                    "of a prescription drug to a tier with higher cost-sharing "
                    "requirements."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "VT": {
        STEP_THERAPY: (
            StatePolicy(
                source="Vt. Stat. tit. 8, § 4089i(e)",
                url="https://legislature.vermont.gov/Documents/2024/Docs/ACTS/ACT111/ACT111%20As%20Enacted.pdf",
                dated="Plans issued on or after January 1, 2025 (Act 111 of 2024)",
                text=(
                    "A health insurer must grant a step therapy exception on "
                    "request if the required drug is contraindicated or will "
                    "likely cause an adverse reaction or harm, is expected to "
                    "be ineffective, was already tried (or a drug in the same "
                    "class or with the same mechanism of action was tried) "
                    "under any insurer's plan and stopped because it did not "
                    "work or caused an adverse event, or is not in the "
                    "patient's best interests for reasons the statute lists, or "
                    "if the patient is stable on the prescribed drug. The prior "
                    "authorization time limits apply: 24 hours for urgent "
                    "requests and two business days for completed nonurgent "
                    "requests. The law applies to health insurance plans "
                    "offered by health insurers in Vermont, which also may not "
                    "require a continuously enrolled patient to fail the same "
                    "drug more than once."
                ),
                quote=(
                    "grant an exception to its step-therapy protocols upon "
                    "request of an insured or the insured’s treating health "
                    "care professional under the same time parameters as set "
                    "forth for prior authorization requests in 18 V.S.A. § "
                    "9418b(g)(4) if any one or more of the following conditions "
                    "apply:"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GROUND_AMBULANCE: (
            StatePolicy(
                source="24 V.S.A. § 2689; Vt. Dep't of Fin. Regulation Ins. Bulletin No. 213 and Rule H-2009-03 § 2.4(B)",
                url="https://dfr.vermont.gov/doc/sites/finreg/files/regbul/dfr-insurance-bulletin-213-emergency-ambulance-services-correction.pdf",
                dated="Bulletin issued April 22, 2020, corrected May 6, 2021",
                text=(
                    "When an ambulance service gives emergency treatment to a "
                    "person whose health policy covers it, the insurer must pay "
                    "the ambulance service directly, and the state regulator "
                    "reads this to include out-of-network ambulances. The "
                    "regulator also states that its rule requires a managed "
                    "care organization to cover out-of-network emergency "
                    "services with no additional liability to the member, and "
                    "to defend the member against a payment request above what "
                    "the plan paid. This applies to emergency treatment only "
                    "and does not require coverage of services the policy "
                    "excludes."
                ),
                quote=(
                    "the managed care organization shall cover those services "
                    "with “no additional liability to the member” and shall be "
                    "responsible for defending the member against any payment "
                    "request that exceeds the amount the managed care "
                    "organization paid to the emergency services provider."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "WA": {
        STEP_THERAPY: (
            StatePolicy(
                source="Wash. Rev. Code § 48.43.420",
                url="https://app.leg.wa.gov/RCW/default.aspx?cite=48.43.420",
                dated="Plans issued or renewed on or after January 1, 2021",
                text=(
                    "A health carrier must grant an exception to its drug "
                    "utilization management rules, including step therapy, when "
                    "the evidence is sufficient to establish that the required "
                    "drug is contraindicated or will likely cause an adverse "
                    "reaction, is expected to be ineffective, was already tried "
                    "(or a drug in the same class or with the same mechanism of "
                    "action was tried) under the current or a previous plan and "
                    "stopped because it did not work or caused an adverse "
                    "event, or is not in the patient's best interest for "
                    "reasons the statute lists, or that the patient is doing "
                    "well on the prescribed drug and changing may cause harm. "
                    "The carrier must decide within three business days of "
                    "sufficient information, or one business day if urgent, or "
                    "the exception is deemed granted. A stabilized patient must "
                    "be allowed to stay on the drug during the process; the law "
                    "applies to health plans issued or renewed by Washington "
                    "health carriers."
                ),
                quote=(
                    "An exception request must be granted if the health carrier "
                    "or prescription drug utilization management entity "
                    "determines that the evidence submitted by the provider or "
                    "patient is sufficient to establish that: (a) The required "
                    "prescription drug is contraindicated or will likely cause "
                    "a clinically predictable adverse reaction by the patient;"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        MID_YEAR_DRUG_CHANGE: (
            StatePolicy(
                source="Wash. Rev. Code § 48.43.0961",
                url="https://app.leg.wa.gov/RCW/default.aspx?cite=48.43.0961",
                dated="plans issued or renewed on or after 2025-01-01",
                text=(
                    "This law covers only drugs for serious mental illness. For "
                    "a refill of an antipsychotic, antidepressant, "
                    "antiepileptic or other drug prescribed to treat a serious "
                    "mental illness, a health carrier may not require a switch "
                    "to a preferred drug in the class, or raise the enrollee's "
                    "cost sharing for the drug mid-plan year, if the enrollee "
                    "is medically stable on it and a participating provider "
                    "continues to prescribe it. The carrier may still require "
                    "generic substitution, and may remove a drug for patient "
                    "safety, a recall, market withdrawal, or evidence that it "
                    "has no therapeutic effect."
                ),
                quote=(
                    "may not require the substitution of a nonpreferred drug "
                    "with a preferred drug in a given therapeutic class, or "
                    "increase an enrollee's cost-sharing obligation mid-plan "
                    "year for the drug"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GROUND_AMBULANCE: (
            StatePolicy(
                source="RCW 48.49.200",
                url="https://app.leg.wa.gov/rcw/default.aspx?cite=48.49.200",
                dated="2024 c 218 s 8; for health plans issued or renewed on or after January 1, 2025",
                text=(
                    "A nonparticipating ground ambulance organization may not "
                    "balance bill a patient for covered ground ambulance "
                    "services, and the patient satisfies the obligation to pay "
                    "by paying the in-network cost-sharing amount. The carrier "
                    "must pay the organization directly and count the patient's "
                    "payment toward the out-of-pocket maximum. The law covers "
                    "emergency and non-emergency trips by public and private "
                    "ambulance organizations, for state-regulated health plans "
                    "issued or renewed on or after January 1, 2025. Self-funded "
                    "group plans are covered only if they elect to participate."
                ),
                quote=(
                    "For health plans issued or renewed on or after January 1, "
                    "2025, a nonparticipating ground ambulance services "
                    "organization may not balance bill an enrollee for covered "
                    "ground ambulance services."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "WI": {
        MID_YEAR_DRUG_CHANGE: (
            StatePolicy(
                source="Wis. Stat. § 632.861(4)",
                url="https://www.legalfix.com/statutes/state-codes/wisconsin/chapter-632/section-632-861",
                dated="2021 a. 9",
                text=(
                    "This is a notice requirement only; it does not bar the "
                    "change. A health insurance policy or its pharmacy benefit "
                    "manager must give an enrollee who is using a drug at least "
                    "30 days' written notice before removing it from the "
                    "formulary or moving it to a tier with higher cost sharing, "
                    "and must explain how to request an exception. Notice is "
                    "not required for FDA safety concerns, loss of FDA approval "
                    "or a move to non-prescription sale, or when a generic or a "
                    "drug in the same class or with the same mechanism of "
                    "action is added at the same or a lower tier."
                ),
                quote=(
                    "shall be provided no fewer than 30 days before the "
                    "expected date of the removal or reassignment and shall "
                    "include information on the procedure for the enrollee to "
                    "request an exception to the formulary change."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "WV": {
        STEP_THERAPY: (
            StatePolicy(
                source="W. Va. Code §§ 33-15-4o (individual), 33-16-3aa (group) and 33-25A-8o (HMO)",
                url="https://code.wvlegislature.gov/33-16-3AA/",
                dated="Plans issued or renewed on or after January 1, 2018",
                text=(
                    "A health plan issuer must expeditiously grant a step "
                    "therapy override if the required drug is contraindicated "
                    "or will likely cause an adverse reaction or harm, it is "
                    "expected to be ineffective based on the patient's known "
                    "clinical characteristics, the patient already tried it, or "
                    "a drug in the same class or with the same mechanism of "
                    "action, under the current or a previous plan and stopped "
                    "because it did not work or caused an adverse event, it is "
                    "not in the patient's best interest based on medical "
                    "appropriateness, or the patient is stable on the "
                    "prescribed drug. The issuer must provide a drug for the "
                    "condition at least until it makes the exception decision. "
                    "The law covers accident and sickness policies, group "
                    "policies and HMO contracts with prescription benefits; "
                    "these sections set no fixed number of hours for the "
                    "decision, and a plan may still require an AB-rated generic "
                    "first."
                ),
                quote=(
                    "A step therapy override determination request shall be "
                    "expeditiously granted if: (A) The required prescription "
                    "drug is contraindicated or will likely cause an adverse "
                    "reaction by or physical or mental harm to the patient."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        FERTILITY: (
            StatePolicy(
                source="W. Va. Code § 33-25A-2",
                url="https://code.wvlegislature.gov/33-25A-2/",
                dated="",
                text=(
                    "West Virginia law lists infertility services among the "
                    "preventive services that are part of the basic health care "
                    "services health maintenance organizations (HMOs) must make "
                    "available at a minimum. It applies to HMOs only. It also "
                    "says these services need not include every procedure a "
                    "provider offers, and it does not mention in vitro "
                    "fertilization."
                ),
                quote=(
                    "cost-effective preventive services including "
                    "immunizations, well-child care, periodic health "
                    "evaluations for adults, voluntary family planning "
                    "services, infertility services"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GROUND_AMBULANCE: (
            StatePolicy(
                source="W. Va. Code § 33-15-24 and related sections enacted by 2026 W. Va. S.B. 645",
                url="https://code.wvlegislature.gov/33-15-24/",
                dated="S.B. 645 approved April 1, 2026; effective June 11, 2026",
                text=(
                    "For health insurance policies issued on or after January "
                    "1, 2027, the insurer must pay a non-participating ground "
                    "ambulance agency directly for covered services, at the "
                    "lesser of 200 percent of the Medicare rate or the agency's "
                    "billed charges. That payment is payment in full except for "
                    "the patient's cost sharing, which may not exceed what the "
                    "patient would owe for a participating agency. The law "
                    "applies to individual, group, nonprofit service "
                    "corporation, and HMO coverage and is not limited to "
                    "emergencies; it does not cover air ambulances, and the HMO "
                    "section does not apply to Medicaid or CHIP contractors."
                ),
                quote=(
                    "The non-participating emergency medical services agency is "
                    "prohibited from billing the covered individual for any "
                    "additional amount for the ambulance services provided, "
                    "except for any copayment, coinsurance, deductible, and "
                    "other cost-sharing amounts that the insurer requires the "
                    "covered enrollee to pay."
                ),
                checked=datetime.date(2027, 1, 2),
                starts=datetime.date(2027, 1, 1),
            ),
        ),
    },
    "WY": {
        STEP_THERAPY: (
            StatePolicy(
                source="Wyo. Stat. § 26-55-111(d)",
                url="https://wyoleg.gov/statutes/compress/title26.pdf",
                dated="",
                text=(
                    "A health insurer may not make a patient repeat a step "
                    "therapy protocol if the patient, under the current or a "
                    "previous health benefit plan, already used the required "
                    "drug, or a similar drug in the same class or with the same "
                    "mechanism of action, and stopped because of lack of "
                    "effectiveness, an adverse event or a contraindication. The "
                    "prescriber must submit justification and, if requested, "
                    "clinical information and documentation that earlier step "
                    "therapy was completed. The law applies to health insurers "
                    "and their utilization review entities in Wyoming; it sets "
                    "no other grounds for an exception."
                ),
                quote=(
                    "No enrollee shall be required to repeat a step therapy "
                    "protocol if that enrollee, while under their current or a "
                    "previous health benefit plan, used the prescription drug "
                    "required by the step therapy protocol"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
}
