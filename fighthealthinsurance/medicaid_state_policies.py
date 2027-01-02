"""What each state's Medicaid program says about its own coverage.

Entries per state and topic, each read at the state's own source (or a mirror of
its code). ``service_coverage`` puts the patient's own state's entries in the
appeal prompt. A state or topic missing here could not be verified: leave it out
rather than guess, and the prompt then tells the model to ask for the policy
instead of describing it.

These policies change, weight-loss drug coverage above all.
docs/updating-coverage-policies.md says how to recheck and change them.
"""

import datetime

from fighthealthinsurance.state_policies import StatePolicy

NECESSITY = "necessity"
WEIGHT_LOSS_DRUGS = "weight_loss_drugs"
GENETIC_TESTING = "genetic_testing"
THERAPY = "therapy"
GENDER_AFFIRMING_CARE = "gender_affirming_care"


STATE_MEDICAID_POLICIES: dict[str, dict[str, tuple[StatePolicy, ...]]] = {
    "AK": {
        NECESSITY: (
            StatePolicy(
                source="7 AAC 105.100(5)",
                url="https://www.law.cornell.edu/regulations/alaska/7-AAC-105.100",
                dated="",
                text=(
                    "Alaska Medicaid pays for a service that is medically "
                    "necessary under the criteria in its Medicaid regulations "
                    "or under the standards of practice that apply to the "
                    "provider."
                ),
                quote=(
                    "is medically necessary as determined by criteria "
                    "established under 7 AAC 105 - 7 AAC 160 or by the "
                    "standards of practice applicable to the provider"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source="7 AAC 120.112(1)",
                url="https://www.law.cornell.edu/regulations/alaska/7-AAC-120.112",
                dated="",
                text=(
                    "Alaska Medicaid's regulation says the department will not "
                    "pay for a drug used to treat obesity."
                ),
                quote=(
                    "the department will not pay for (1) a drug used to treat "
                    "infertility, obesity, or baldness"
                ),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
        THERAPY: (
            StatePolicy(
                source="7 AAC 115.210(d)",
                url="https://www.law.cornell.edu/regulations/alaska/7-AAC-115.210",
                dated="",
                text=(
                    "At outpatient therapy centers, Alaska Medicaid pays for 30 "
                    "combined units of physical and occupational therapy and 15 "
                    "units of speech-language therapy each state fiscal year "
                    "for adults 21 and older, with separate limits on "
                    "evaluations. Additional units can be approved through "
                    "prior authorization based on medical justification from "
                    "the provider."
                ),
                quote=(
                    "additional units of physical and occupational therapy "
                    "services if the department gives prior authorization based "
                    "on medical justification submitted by the provider"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StatePolicy(
                source="7 AAC 105.130(a)(21)",
                url="https://www.law.cornell.edu/regulations/alaska/7-AAC-105.130",
                dated="",
                text=(
                    "Alaska Medicaid's regulation lists surgical procedures to "
                    "alter a recipient's body to conform to the recipient's "
                    "gender identity among the services it pays for only with "
                    "prior authorization. In deciding, the department considers "
                    "factors including medical necessity and clinical "
                    "effectiveness."
                ),
                quote=(
                    "surgical procedures to alter a recipient's body to conform "
                    "to the recipient's gender identity"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "AL": {
        NECESSITY: (
            StatePolicy(
                source="Alabama Medicaid Provider Manual, Chapter 7, § 7.1.1 (October 2026)",
                url="https://medicaid.alabama.gov/content/Gated/7.6.1G_Provider_Manuals/7.6.1.4G_Oct_2026/Oct26_07.pdf",
                dated="October 2026",
                text=(
                    "Alabama Medicaid defines medically necessary care as a "
                    "service a physician, exercising prudent clinical judgment, "
                    "would provide to prevent, evaluate, diagnose, or treat an "
                    "illness, injury, condition, or its symptoms. Among other "
                    "things, the service must follow generally accepted "
                    "standards of medical practice, be clinically appropriate, "
                    "and cost no more than an alternative at least as likely to "
                    "produce equivalent results."
                ),
                quote=(
                    "physician (or psychologist, when applicable), exercising "
                    "prudent clinical judgment, would provide to a patient for "
                    "the purpose of preventing, evaluating, diagnosing, or "
                    "treating an illness, [including mental illnesses and "
                    "substance use disorders], injury, disease, condition, or "
                    "its symptoms, in a manner that is"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source="Alabama Medicaid PDL Reference Tool (effective October 1, 2026)",
                url="https://medicaid.alabama.gov/documents/4.0_Programs/4.3_Pharmacy-DME/4.3.7_Preferred_Drug_List/4.3.7_PDL_Reference_Tool_9-16-26.pdf",
                dated="October 1, 2026",
                text=(
                    "Alabama Medicaid does not cover Wegovy for weight "
                    "reduction, or Zepbound for weight reduction without "
                    "obstructive sleep apnea. It lists Wegovy as available with "
                    "prior authorization for its cardiovascular and MASH (liver "
                    "disease) indications, and Zepbound with clinical criteria "
                    "for obstructive sleep apnea with obesity."
                ),
                quote=("Wegovy is non-covered for weight reduction."),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
        THERAPY: (
            StatePolicy(
                source="Alabama Medicaid Provider Manual, Chapter 19 (Hospital), Outpatient Physical Therapy (October 2026)",
                url="https://medicaid.alabama.gov/content/Gated/7.6.1G_Provider_Manuals/7.6.1.4G_Oct_2026/Oct26_19.pdf",
                dated="October 2026",
                text=(
                    "Alabama Medicaid covers hospital outpatient physical "
                    "therapy for acute conditions only, meaning a new diagnosis "
                    "made within three months of starting therapy. Chronic "
                    "conditions are not covered except for acute exacerbations "
                    "or as a result of an EPSDT screening. Daily and annual "
                    "unit limits apply to each covered service."
                ),
                quote=(
                    "Physical therapy is covered for acute conditions only. An "
                    "acute condition is a new diagnosis that was made within "
                    "three months of the beginning date of the physical therapy "
                    "treatments."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "AR": {
        NECESSITY: (
            StatePolicy(
                source='Arkansas Medicaid Provider Manual, Section IV (Glossary), "Medical Necessity"',
                url="https://humanservices.arkansas.gov/wp-content/uploads/Section_IV.docx",
                dated="",
                text=(
                    "Arkansas Medicaid treats a service as medically necessary "
                    "if it is reasonably calculated to prevent, diagnose, "
                    "correct, cure, alleviate, or prevent the worsening of "
                    "conditions that endanger life, cause suffering or pain, "
                    "result in illness or injury, or cause physical deformity "
                    "or malfunction. There must also be no other equally "
                    "effective, more conservative or less costly treatment "
                    "available or suitable."
                ),
                quote=(
                    "reasonably calculated to prevent, diagnose, correct, cure, "
                    "alleviate, or prevent the worsening of conditions that "
                    "endanger life, cause suffering or pain, result in illness "
                    "or injury, threaten to cause or aggravate a handicap, or "
                    "cause physical deformity or malfunction"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source="Arkansas Medicaid Pharmacy Program Provider Memorandum (May 13, 2026)",
                url="https://humanservices.arkansas.gov/wp-content/uploads/PharmMemo-5-13-26.pdf",
                dated="May 13, 2026",
                text=(
                    "Arkansas Medicaid does not cover medications for weight "
                    "loss. It has prior authorization criteria for Wegovy for "
                    "reducing the risk of major cardiovascular events."
                ),
                quote=(
                    "The Arkansas Medicaid Pharmacy Program does not cover "
                    "medications for weight loss."
                ),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
        THERAPY: (
            StatePolicy(
                source="Arkansas Medicaid Provider Manual, Rehabilitative Occupational Therapy and Physical Therapy Services, §§ 220.100–220.400",
                url="https://humanservices.arkansas.gov/wp-content/uploads/REHABOTPT_II.docx",
                dated="July 1, 2026",
                text=(
                    "Arkansas Medicaid covers up to 12 rehabilitative "
                    "occupational and physical therapy visits per state fiscal "
                    "year. More visits can be requested as an extension of "
                    "benefits with documentation of medical necessity. The "
                    "extension is automatic when the primary diagnosis is on a "
                    "short list that includes cancer, HIV/AIDS, renal failure, "
                    "and pregnancy."
                ),
                quote=(
                    "Rehabilitative therapy services are subject to a benefit "
                    "limit of twelve (12) visits per state fiscal year (SFY)."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StatePolicy(
                source="Ark. Code Ann. § 20-9-1503(d) (Act 626 of 2021)",
                url="https://www.arkleg.state.ar.us/Home/FTPDocument?path=%2FACTS%2F2021R%2FPublic%2FACT626.pdf",
                dated="2021",
                text=(
                    "Arkansas law bars Arkansas Medicaid from covering gender "
                    "transition procedures for anyone under 18; this provision "
                    "does not address adults. On August 12, 2025, the Eighth "
                    "Circuit reversed the judgment that had permanently "
                    "enjoined the Act and sent the case back to the district "
                    "court (Brandt v. Griffin, No. 23-2681)."
                ),
                quote=(
                    "The Arkansas Medicaid Program shall not reimburse or "
                    "provide coverage for gender transition procedures to an "
                    "individual under eighteen (18) years of age."
                ),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
    },
    "AZ": {
        NECESSITY: (
            StatePolicy(
                source="Ariz. Admin. Code R9-22-101",
                url="https://www.law.cornell.edu/regulations/arizona/Ariz-Admin-Code-SS-R9-22-101",
                dated="",
                text=(
                    "In Arizona's Medicaid program (AHCCCS), a covered service "
                    "is medically necessary when a physician or other licensed "
                    "practitioner provides it to prevent disease, disability, "
                    "or other adverse health conditions or their progression, "
                    "or to prolong life."
                ),
                quote=(
                    '"Medically necessary" means a covered service is provided '
                    "by a physician or other licensed practitioner of the "
                    "healing arts within the scope of practice under state law "
                    "to prevent disease, disability, or other adverse health "
                    "conditions or their progression, or to prolong life."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source="AHCCCS Medical Policy Manual, Policy 310-V",
                url="https://www.azahcccs.gov/shared/Downloads/MedicalPolicyManual/300/310-V.pdf",
                dated="",
                text=(
                    "Arizona's Medicaid program (AHCCCS) lists medications used "
                    "for weight loss treatment among the drugs it does not "
                    "cover."
                ),
                quote=("Medications used for weight loss treatment."),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StatePolicy(
                source="A.R.S. § 36-2907.03",
                url="https://www.azleg.gov/ars/36/02907-03.htm",
                dated="",
                text=(
                    "Arizona law requires AHCCCS and its contractors to provide "
                    "biomarker testing for diagnosis, treatment, management, or "
                    "ongoing monitoring of a member's disease or condition when "
                    "the test has clinical utility shown by medical and "
                    "scientific evidence, such as FDA labeling, Medicare "
                    "coverage determinations, or nationally recognized "
                    "guidelines."
                ),
                quote=(
                    "The administration and its contractors shall provide "
                    "biomarker testing for the purposes of diagnosis, "
                    "treatment, appropriate management or ongoing monitoring of "
                    "a member's disease or condition to guide treatment "
                    "decisions when the test provides clinical utility as "
                    "demonstrated by medical and scientific evidence"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        THERAPY: (
            StatePolicy(
                source="AHCCCS Medical Policy Manual, Policy 310-X; Ariz. Admin. Code R9-22-215",
                url="https://www.azahcccs.gov/shared/Downloads/MedicalPolicyManual/300/310-X.pdf",
                dated="October 1, 2025",
                text=(
                    "For adults 21 and older, AHCCCS covers outpatient physical "
                    "therapy up to 15 visits per benefit year to restore or "
                    "maintain a skill and another 15 to acquire a new one. The "
                    "same two limits apply to occupational therapy for adults "
                    "in acute care (non-long-term care) coverage. Outpatient "
                    "speech therapy is covered for all members based on medical "
                    "necessity."
                ),
                quote=(
                    "15 OT visits per benefit year for the purpose of restoring "
                    "a skill or level of function and maintaining that skill or "
                    "level of function once restored"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StatePolicy(
                source="Ariz. Admin. Code R9-22-205(B)(4)(a)",
                url="https://www.law.cornell.edu/regulations/arizona/Ariz-Admin-Code-SS-R9-22-205",
                dated="last amendment shown effective September 6, 2014",
                text=(
                    "Arizona's Medicaid rule excludes gender reassignment "
                    "surgeries from AHCCCS coverage. In 2022 the Ninth Circuit "
                    "affirmed the denial of a preliminary injunction against "
                    "the exclusion (Doe v. Snyder, No. 21-15668) without "
                    "finally deciding whether it is lawful. The exclusion names "
                    "surgery; it does not mention hormone therapy or "
                    "counseling."
                ),
                quote=(
                    "The following services are excluded from AHCCCS "
                    "coverage:a. Infertility services, reversal of surgically "
                    "induced infertility (sterilization), and gender "
                    "reassignment surgeries"
                ),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
    },
    "CA": {
        NECESSITY: (
            StatePolicy(
                source="Cal. Welf. & Inst. Code § 14059.5",
                url="https://california.public.law/codes/welfare_and_institutions_code_section_14059.5",
                dated="",
                text=(
                    "For Medi-Cal members 21 and older, a service is medically "
                    "necessary when it is reasonable and necessary to protect "
                    "life, to prevent significant illness or significant "
                    "disability, or to alleviate severe pain. For members under "
                    "21, the broader federal EPSDT standard applies."
                ),
                quote=(
                    "For individuals 21 years of age or older, a service is "
                    "“medically necessary” or a “medical necessity” when it is "
                    "reasonable and necessary to protect life, to prevent "
                    "significant illness or significant disability, or to "
                    "alleviate severe pain."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source="Medi-Cal Rx State Budget Policy Updates – Frequently Asked Questions, Version 3.0 (April 6, 2026)",
                url="https://medi-calrx.dhcs.ca.gov/cms/medicalrx/static-assets/documents/faq/State_Budget_Policy_Updates_FAQ.pdf",
                dated="April 6, 2026",
                text=(
                    "Since January 1, 2026, Medi-Cal does not cover GLP-1 drugs "
                    "for weight loss for members 21 and older. For members "
                    "under 21, it reviews prior authorization requests for "
                    "medical necessity case by case under the federal EPSDT "
                    "benefit."
                ),
                quote=(
                    "GLP-1 drugs for weight loss are excluded for members 21 "
                    "years of age and older."
                ),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StatePolicy(
                source="Cal. Welf. & Inst. Code § 14132.09",
                url="https://california.public.law/codes/welfare_and_institutions_code_section_14132.09",
                dated="",
                text=(
                    "California law makes biomarker testing a covered Medi-Cal "
                    "benefit, subject to medical necessity and utilization "
                    "controls, to diagnose, treat, manage, or monitor a "
                    "member's disease or condition. It does not require "
                    "coverage of biomarker testing for screening."
                ),
                quote=(
                    "Biomarker testing shall be covered for the purposes of "
                    "diagnosis, treatment, appropriate management, or ongoing "
                    "monitoring of a Medi-Cal beneficiary’s disease or "
                    "condition to guide treatment decisions."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        THERAPY: (
            StatePolicy(
                source="Medi-Cal Provider Manual, Occupational Therapy (June 2026)",
                url="https://mcweb.apps.prd.cammis.medi-cal.ca.gov/file/manual?fn=occu.pdf",
                dated="June 2026",
                text=(
                    "Medi-Cal generally limits outpatient occupational therapy "
                    "to two services per month. Its physical therapy manual "
                    "section sets the same monthly limit and requires a "
                    "Treatment Authorization Request (TAR) for physical "
                    "therapy."
                ),
                quote=(
                    "OT services rendered in an outpatient setting are limited "
                    "to a maximum of two services per month subject to the "
                    "availability of Medi-Service reservations."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StatePolicy(
                source="Medi-Cal Provider Manual, Gender Affirming Care Services (October 2026)",
                url="https://mcweb.apps.prd.cammis.medi-cal.ca.gov/file/manual?fn=gender.pdf",
                dated="October 2026",
                text=(
                    "Medi-Cal covers gender affirming care for members 18 and "
                    "older when medically necessary. Since October 13, 2026, it "
                    "no longer reimburses specified puberty blockers, hormones, "
                    "and surgeries used to treat gender dysphoria for Medi-Cal "
                    "members under 18 (or CHIP members under 19), because of a "
                    "federal rule."
                ),
                quote=(
                    "Gender affirming care services are a Medi-Cal benefit when "
                    "medically necessary, except as otherwise described in the "
                    "“Federal Reimbursement Limitation” section below."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "CO": {
        NECESSITY: (
            StatePolicy(
                source="10 CCR 2505-10, § 8.076.1.8",
                url="https://www.law.cornell.edu/regulations/colorado/10-CCR-2505-10-8.076",
                dated="",
                text=(
                    "Colorado Medicaid defines medical necessity to include a "
                    "service that will, or is reasonably expected to, prevent, "
                    "diagnose, cure, correct, reduce, or ameliorate the pain "
                    "and suffering, or the physical, mental, cognitive, or "
                    "developmental effects, of an illness, condition, injury, "
                    "or disability. The rule also lists further criteria the "
                    "service must meet."
                ),
                quote=(
                    "reasonably expected to prevent, diagnose, cure, correct, "
                    "reduce, or ameliorate the pain and suffering, or the "
                    "physical, mental, cognitive, or developmental effects of "
                    "an illness"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source="Health First Colorado Appendix P, Prior Authorization Procedures and Criteria (October 1, 2026)",
                url="https://hcpf.colorado.gov/sites/g/files/lrnvjt4251/files/Appendix%20P%2010.01.26%20V2.pdf",
                dated="October 1, 2026",
                text=(
                    "Health First Colorado (Medicaid) does not cover "
                    "medications prescribed for weight loss."
                ),
                quote=(
                    "Medications prescribed for use for weight loss are not a "
                    "covered benefit."
                ),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StatePolicy(
                source="Health First Colorado Laboratory Services Billing Manual (citing 10 CCR 2505-10, § 8.731)",
                url="https://hcpf.colorado.gov/laboratory-billing",
                dated="",
                text=(
                    "Health First Colorado covers BRCA1 and BRCA2 genetic "
                    "testing for members over 18 who have a positive BRCA "
                    "screening. The screening must be done before the genetic "
                    "test. This policy addresses BRCA testing only."
                ),
                quote=(
                    "Genetic testing for breast cancer susceptibility genes "
                    "BRCA1 and BRCA2 is covered for clients with a positive "
                    "screening."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        THERAPY: (
            StatePolicy(
                source="Health First Colorado Physical and Occupational Therapy Billing Manual",
                url="https://hcpf.colorado.gov/ptot-manual",
                dated="",
                text=(
                    "Health First Colorado covers up to 48 units (about 12 "
                    "hours) of physical and occupational therapy combined in a "
                    "rolling 12-month period before prior authorization is "
                    "needed; evaluations do not count. More units can be "
                    "approved through a Prior Authorization Request. Reaching "
                    "the first 48 units does not by itself make further therapy "
                    "non-covered."
                ),
                quote=(
                    "Members may receive up to 48 units of any combination of "
                    "PT/OT services per rolling 12-month period before a Prior "
                    "Authorization Request (PAR) is required."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StatePolicy(
                source="10 CCR 2505-10, § 8.735.4",
                url="https://www.law.cornell.edu/regulations/colorado/10-CCR-2505-10-8.735",
                dated="",
                text=(
                    "Colorado Medicaid's rule covers gender-affirming care, "
                    "including hormone therapy and surgery, for members with a "
                    "clinical diagnosis of gender dysphoria when it is "
                    "medically necessary and the rule's criteria are met. The "
                    "surgery criteria include being 18 or older. Since October "
                    "13, 2026, a federal rule separately restricts federal "
                    "Medicaid funding for this care for people under 18."
                ),
                quote=(
                    "Gender-Affirming Surgery is a covered service for a client "
                    "who: a. Meets the criteria at Section 8.735.4.A.1.-4; b. "
                    "Is 18 years of age or older"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "CT": {
        NECESSITY: (
            StatePolicy(
                source="Conn. Gen. Stat. § 17b-259b",
                url="https://www.cga.ct.gov/current/pub/chap_319v.htm",
                dated="",
                text=(
                    "Connecticut law defines medically necessary services as "
                    "those required to prevent, identify, diagnose, treat, "
                    "rehabilitate or ameliorate a person's medical condition or "
                    "its effects, to attain or maintain achievable health and "
                    "independent functioning, when the listed conditions are "
                    "met. The same law says clinical policies and criteria are "
                    "only guidelines and cannot be the basis for a final "
                    "determination, and it requires that a copy of the criteria "
                    "considered be provided on request after a denial."
                ),
                quote=(
                    "shall be used solely as guidelines and shall not be the "
                    "basis for a final determination of medical necessity"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source="Connecticut Department of Social Services, Fair Hearing Decision, Request No. 282222 (2026)",
                url="https://portal.ct.gov/dss/-/media/departments-and-agencies/dss/fair-hearings/medical-services/medical-services-2026/msrv_2026_282222.pdf?rev=3a8ebda89b0d4f3aa43284ea535ec921",
                dated="2026",
                text=(
                    "Connecticut's HUSKY Health (Medicaid) does not cover GLP-1 "
                    "drugs such as Zepbound for obesity alone; the only weight "
                    "loss medications it covers are orlistat and phentermine. "
                    "In this decision, Zepbound was denied because the person "
                    "had obesity but no diagnosis of obstructive sleep apnea."
                ),
                quote=(
                    "With respect to FDA approved weight loss medications, the "
                    "only medications for which coverage is afforded are "
                    "orlistat and phentermine."
                ),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StatePolicy(
                source="Conn. Gen. Stat. § 17b-278m",
                url="https://www.cga.ct.gov/current/pub/chap_319v.htm",
                dated="",
                text=(
                    "Connecticut law requires Medicaid, to the extent federal "
                    "law permits, to cover medically necessary biomarker "
                    "testing to diagnose, treat, manage, or monitor an "
                    "enrollee's disease or condition. Prior authorization may "
                    "be required, and an enrollee can request a hearing on an "
                    "adverse decision."
                ),
                quote=(
                    "shall provide coverage for biomarker testing for the "
                    "purpose of diagnosis, treatment, appropriate management or "
                    "ongoing monitoring of a Medicaid enrollee's disease or "
                    "condition"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        THERAPY: (
            StatePolicy(
                source="Regs., Conn. State Agencies § 17-134d-56",
                url="https://www.law.cornell.edu/regulations/connecticut/Regs-Conn-State-Agencies-SS-17-134d-56",
                dated="",
                text=(
                    "For services at free-standing clinics, Connecticut's "
                    "Medicaid regulation requires prior authorization for "
                    "occupational, physical, and speech therapy from the date "
                    "of first treatment. It also limits payment to one visit "
                    "per day at the same clinic for the same type of treatment "
                    "or condition."
                ),
                quote=(
                    "Occupational therapy, physical therapy, speech, language, "
                    "or hearing therapy, and respiratory therapy, from the date "
                    "of first treatment, regardless of the location"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StatePolicy(
                source="HUSKY Health Provider Policies & Procedures: Gender Affirmation Surgery",
                url="https://www.huskyhealthct.org/providers/provider_postings/policies_procedures/Gender_Affirmation_Surgery.pdf",
                dated="updated August 2026",
                text=(
                    "Connecticut's HUSKY Health (Medicaid) policy considers "
                    "gender affirming pelvic/gonadal, genital, and chest "
                    "surgery medically necessary for people 18 and older with a "
                    "treating provider's referral letter attesting to listed "
                    "criteria. The policy says its criteria are guidelines only "
                    "and the state's definition of medical necessity prevails."
                ),
                quote=(
                    "Gender affirming pelvic/gonadal, genital, and chest "
                    "surgery (mastectomy/augmentation) is considered medically "
                    "necessary, when the individual is 18 years of age or older "
                    "and there is a referral letter from a treating provider* "
                    "attesting that"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "DC": {
        NECESSITY: (
            StatePolicy(
                source='District of Columbia Medicaid Managed Care Contract No. CW99929, § C.3.158 ("Medically Necessary")',
                url="https://dhcf.dc.gov/sites/default/files/dc/sites/dhcf/page_content/attachments/MCP%20Contract%20PUBLIC.pdf",
                dated="contract term February 1, 2023 to January 31, 2028",
                text=(
                    "The District's Medicaid managed care contract defines "
                    "medically necessary services as those that prevent, "
                    "diagnose, detect, treat, or ameliorate the effects of a "
                    "physical, mental, behavioral, genetic, or congenital "
                    "condition, injury, or disability, in accordance with "
                    "generally accepted standards of medical practice. This "
                    "definition applies to members of the District's Medicaid "
                    "managed care plans."
                ),
                quote=(
                    "Services for individuals that promote normal growth and "
                    "development and prevent, diagnose, detect, treat, "
                    "ameliorate the effects or a physical, mental, behavioral, "
                    "genetic, or congenital condition, injury, or disability "
                    "and in accordance with generally accepted standards of "
                    "medical practice, including clinically appropriate, in "
                    "terms of type, frequency, extent, site and duration"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source="District of Columbia DHCF Preferred Drug List (effective December 17, 2026)",
                url="https://dc.fhsc.com/downloads/providers/dcrx_pdl_listing.pdf",
                dated="December 17, 2026",
                text=(
                    "The District of Columbia's Medicaid fee-for-service "
                    "pharmacy program lists anti-obesity drugs as an excluded "
                    "drug class."
                ),
                quote=(
                    "Excluded classes and drugs include: Drug Efficacy Study "
                    "Implementation (DESI) drugs Anti-obesity drugs"
                ),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
        THERAPY: (
            StatePolicy(
                source='D.C. Medicaid Fee-for-Service Beneficiary Handbook, covered benefits table ("Rehabilitation Services")',
                url="https://dhcf.dc.gov/sites/default/files/dc/sites/dhcf/page_content/attachments/FFS%20Handbook%20vs%202025%20%282%29.pdf",
                dated="",
                text=(
                    "The District's fee-for-service Medicaid handbook lists "
                    "rehabilitation services, including physical, speech, and "
                    "occupational therapy, as a benefit for all beneficiaries. "
                    "That entry does not state a visit limit."
                ),
                quote=("Including physical, speech and occupational therapy"),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StatePolicy(
                source='DHCF policy statement, "Non-Discrimination in the District’s State Medicaid Program Based on Gender Identity or Expression"',
                url="https://dhcf.dc.gov/sites/default/files/dc/sites/dhcf/publication/attachments/NON-DISCRIMINATION%20IN%20THE%20DISTRICT%E2%80%99S%20STATE%20MEDICAID%20PROGRAM%20BASED%20ON%20GENDER%20IDENTITY%20OR%20EXPRESSION.pdf",
                dated="",
                text=(
                    "The District of Columbia's Medicaid agency has stated that "
                    "treatments and services related to gender dysphoria are "
                    "covered by Medicaid when they are determined to be "
                    "medically necessary."
                ),
                quote=(
                    "DHCF confirms and clarifies that treatments and services "
                    "related to the treatment of gender dysphoria are covered "
                    "by Medicaid when they are determined to be medically "
                    "necessary."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "DE": {
        NECESSITY: (
            StatePolicy(
                source="Delaware Medical Assistance Program General Policy Manual, § 13.0, Appendix H (Medical Necessity Definition)",
                url="https://medicaidpublications.dhss.delaware.gov/docs/DesktopModules/Bring2mind/DMX/API/Entries/Download?Command=Core_Download&language=en-US&PortalId=0&TabId=94&EntryId=897",
                dated="",
                text=(
                    "Delaware Medicaid defines medical necessity as the "
                    "essential need for care that, among other things, is "
                    "directly related to the prevention, diagnosis, and "
                    "treatment of a member's condition, is appropriate and "
                    "effective for that member, and is the least costly, "
                    "appropriate, available alternative. The care should help "
                    "the member attain or retain independence, self-care, and "
                    "personal safety."
                ),
                quote=(
                    "Be directly related to the prevention, diagnosis, and "
                    "treatment of a member’s disease, condition, and/or "
                    "disorder that results in health impairments and/or "
                    "disability"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source="2027 Delaware Medicaid Preferred Drug List, Obesity Treatment Agents (effective January 4, 2027)",
                url="https://medicaidpublications.dhss.delaware.gov/docs/DesktopModules/Bring2mind/DMX/API/Entries/Download?Command=Core_Download&language=en-US&PortalId=0&TabId=94&EntryId=940",
                dated="January 4, 2027",
                text=(
                    "Delaware Medicaid covers obesity treatment drugs with "
                    "prior authorization. Its 2027 preferred drug list names "
                    "Wegovy, Zepbound, Foundayo, and Contrave as preferred, and "
                    "clinical criteria apply to the whole class."
                ),
                quote=(
                    "Clinical criteria applies to class. All agents require a "
                    "prior authorization."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        THERAPY: (
            StatePolicy(
                source="Delaware Medical Assistance Program Independent Therapist Provider Specific Policy Manual §§ 1.1.3, 2.4",
                url="https://medicaidpublications.dhss.delaware.gov/docs/DesktopModules/Bring2mind/DMX/API/Entries/Download?Command=Core_Download&language=en-US&PortalId=0&TabId=94&EntryId=905",
                dated="",
                text=(
                    "Delaware Medicaid's independent therapist manual sets no "
                    "fixed visit number for physical therapy; it requires that "
                    "the amount, frequency, and duration be reasonable and "
                    "necessary. All therapy must be medically necessary and "
                    "ordered by a physician or other licensed practitioner. "
                    "Managed care plans may require prior authorization."
                ),
                quote=(
                    "The amount, frequency, and duration of the PT services "
                    "must be reasonable and necessary."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StatePolicy(
                source="Delaware Medical Assistance Program Practitioner Provider Specific Policy Manual § 18.0 (Treatment of Gender Dysphoria Disorder)",
                url="https://medicaidpublications.dhss.delaware.gov/docs/DesktopModules/Bring2mind/DMX/API/Entries/Download?Command=Core_Download&language=en-US&PortalId=0&TabId=94&EntryId=1361",
                dated="",
                text=(
                    "Delaware Medicaid's practitioner manual covers treatment "
                    "of gender dysphoria based on medical necessity. The listed "
                    "covered services include psychotherapy, continuous hormone "
                    "therapy, related laboratory monitoring, and gender "
                    "reassignment surgery. Since October 13, 2026, a federal "
                    "rule separately restricts federal Medicaid funding for "
                    "this care for people under 18."
                ),
                quote=(
                    "Services are covered as needed based upon medical " "necessity."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "FL": {
        NECESSITY: (
            StatePolicy(
                source="Florida Medicaid Definitions Policy § 2.83 (incorporated by Fla. Admin. Code R. 59G-1.010)",
                url="https://ahca.myflorida.com/content/download/24713/file/59G-1.010%20Definitions%20Policy.pdf",
                dated="May 2024",
                text=(
                    "Florida Medicaid requires that care be individualized, "
                    "specific, and consistent with the symptoms or confirmed "
                    "diagnosis, consistent with generally accepted professional "
                    "medical standards, and not experimental. For people 21 and "
                    "older it must also be necessary to protect life, to "
                    "prevent significant illness or significant disability, or "
                    "to alleviate severe pain, and there must be no equally "
                    "effective, more conservative or less costly treatment "
                    "available statewide."
                ),
                quote=(
                    "Be necessary to protect life, to prevent significant "
                    "illness or significant disability, or to alleviate severe "
                    "pain"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source="Florida Medicaid Prescribed Drugs Services Coverage Policy § 5.2 (incorporated by Fla. Admin. Code R. 59G-4.250)",
                url="https://ahca.myflorida.com/content/download/5957/file/59G-4.250_Prescribed_Drug_Coverage_Policy.pdf",
                dated="December 2017",
                text=(
                    "Florida Medicaid's prescribed drugs policy lists weight "
                    "control medications among the items it does not cover."
                ),
                quote=("Weight control medications"),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StatePolicy(
                source="Fla. Stat. § 409.9745",
                url="https://www.leg.state.fl.us/statutes/index.cfm?App_mode=Display_Statute&URL=0400-0499/0409/Sections/0409.9745.html",
                dated="2026",
                text=(
                    "Florida law requires Medicaid managed care plans to cover "
                    "authorized biomarker testing at the same scope, duration, "
                    "and frequency as Medicaid provides for other medically "
                    "necessary treatments. Except for certain blood-based "
                    "colorectal cancer screening tests, it does not require "
                    "coverage for screening."
                ),
                quote=(
                    "A managed care plan must provide coverage for biomarker "
                    "testing for recipients, as authorized under s. 409.906, at "
                    "the same scope, duration, and frequency as the Medicaid "
                    "program provides for other medically necessary treatments."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        THERAPY: (
            StatePolicy(
                source="Florida Medicaid Physical Therapy Services Coverage Policy § 4.2 (incorporated by Fla. Admin. Code R. 59G-4.320)",
                url="https://ahca.myflorida.com/content/download/7043/file/59G_4-320_Physical_Therapy_Services.pdf",
                dated="October 2016",
                text=(
                    "Florida Medicaid's physical therapy policy lists "
                    "wheelchair evaluations for all recipients, but lists "
                    "ongoing therapy treatment units only for recipients under "
                    "21."
                ),
                quote=("Services for recipients under the age of 21 years:"),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "GA": {
        NECESSITY: (
            StatePolicy(
                source="Georgia Department of Community Health, Part I Policies and Procedures for Medicaid/PeachCare for Kids, Definitions (October 1, 2026)",
                url="https://www.mmis.georgia.gov/portal/Portals/0/StaticContent/Public/ALL/Handbooks/Part%201%20Policies%20and%20Procedures%20for%20Medicaid%20PeachCare%20for%20Kids%20Q4%20October%202026%2020261102152813.pdf",
                dated="October 1, 2026",
                text=(
                    "Georgia Medicaid defines medically necessary services as "
                    "those based on generally accepted medical practices that "
                    "are appropriate and consistent with the treating "
                    "physician's diagnosis and whose omission could adversely "
                    "affect the member's medical condition. The other "
                    "conditions include that no other effective and more "
                    "conservative or substantially less costly treatment is "
                    "available."
                ),
                quote=(
                    "appropriate and consistent with the diagnosis of the "
                    "treating physician and the omission of which could "
                    "adversely affect the eligible member’s medical condition"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source="Georgia Medicaid State Plan, Attachment 3.1-A, Page 5a (TN 24-0001)",
                url="https://www.medicaid.gov/medicaid/spa/downloads/GA-24-0001.pdf",
                dated="effective January 1, 2024 (approved June 6, 2024)",
                text=(
                    "Georgia's Medicaid State Plan lists agents used for "
                    "anorexia, weight loss, or weight gain among the outpatient "
                    "drugs excluded from coverage."
                ),
                quote=(
                    "certain outpatient drugs may be excluded from coverage. "
                    "Those excluded are: x x x x x Agents used for anorexia, "
                    "weight loss or weight gain."
                ),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
        THERAPY: (
            StatePolicy(
                source="Georgia Department of Community Health, Part II Policies and Procedures for Hospital Services §§ 909–910 (October 1, 2026)",
                url="https://www.mmis.georgia.gov/portal/Portals/0/StaticContent/Public/ALL/Handbooks/Hospital%20Services%20Q4%20-October%202026%2020260917213633.pdf",
                dated="October 1, 2026",
                text=(
                    "In its hospital program, Georgia Medicaid covers "
                    "short-term physical, occupational, and speech therapy "
                    "immediately following and in treatment of an acute "
                    "illness, injury, or impairment. Prior authorization is "
                    "required and covers up to 3 calendar months at a time. "
                    "Longer treatment needs an updated, recertified plan of "
                    "care and a new request."
                ),
                quote=(
                    "rehabilitation services, i.e., Physical therapy, "
                    "Occupational therapy and Speech therapy are covered "
                    "immediately following and in treatment of acute illness, "
                    "injury or impairment when the conditions listed below are "
                    "met."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "HI": {
        NECESSITY: (
            StatePolicy(
                source='Haw. Admin. Rules § 17-1700.1-2 ("Medical necessity")',
                url="https://www.law.cornell.edu/regulations/hawaii/Haw-Code-R-SS-17-1700-1-2",
                dated="",
                text=(
                    "Hawaii Medicaid requires that a medically necessary "
                    "intervention be used for a medical condition, with "
                    "sufficient evidence that it can be expected to produce its "
                    "intended effects on health outcomes. Its beneficial "
                    "effects must outweigh its expected harms, and it must be "
                    "the most cost-effective method available to address the "
                    "condition."
                ),
                quote=(
                    "The intervention's beneficial effects on health outcomes "
                    "shall outweigh its expected harmful effects. The "
                    "intervention shall be the most cost-effective method "
                    "available to address the medical condition."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        THERAPY: (
            StatePolicy(
                source="Haw. Admin. Rules § 17-1739.1-4(g)(5)-(6)",
                url="https://www.law.cornell.edu/regulations/hawaii/Haw-Code-R-SS-17-1739-1-4",
                dated="",
                text=(
                    "Hawaii's fee-for-service Medicaid rule requires medical "
                    "authorization before outpatient physical therapy, "
                    "occupational therapy, or speech therapy is provided, "
                    "except ultrasound therapy for musculoskeletal problems. A "
                    "request may be submitted up to 60 days before the service. "
                    "This section does not state a visit limit."
                ),
                quote=(
                    "The following services require medical authorization prior "
                    "to the service being rendered. A request for authorization "
                    "may be submitted up to sixty days prior to the services "
                    "being rendered."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "IA": {
        NECESSITY: (
            StatePolicy(
                source="Iowa Admin. Code r. 441-79.10(2)",
                url="https://www.legis.iowa.gov/docs/iac/rule/05-27-2026.441.79.10.pdf",
                dated="effective 7/1/2026",
                text=(
                    "Iowa Medicaid covers services that are consistent with the "
                    "diagnosis and treatment of the patient's condition, in "
                    "accordance with standards of good medical practice, "
                    "required to meet the medical need of the patient and not "
                    "for convenience, and the least costly type of service that "
                    "would reasonably meet that need."
                ),
                quote=(
                    "a. Be consistent with the diagnosis and treatment of the "
                    "patient’s condition. b. Be in accordance with standards of "
                    "good medical practice. c. Be required to meet the medical "
                    "need of the patient and be for reasons other than the "
                    "convenience of the patient or the patient’s practitioner "
                    "or caregiver."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source="Iowa Admin. Code r. 441-78.2",
                url="https://www.legis.iowa.gov/docs/iac/rule/05-27-2026.441.78.2.pdf",
                dated="IAC 5/27/2026",
                text=(
                    "Iowa Medicaid's prescription drug rule excludes drugs used "
                    "for anorexia, weight gain, or weight loss."
                ),
                quote=("Drugs used for anorexia, weight gain, or weight loss."),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StatePolicy(
                source="Iowa Code § 514C.36",
                url="https://www.legis.iowa.gov/docs/code/2026/514C.36.pdf",
                dated="Iowa Code 2026",
                text=(
                    "Iowa law requires coverage of biomarker testing that has "
                    "demonstrated clinical utility for diagnosing, treating, "
                    "managing or monitoring a disease or condition. The "
                    "requirement applies to the state's Medicaid program, "
                    "including its managed care organizations."
                ),
                quote=(
                    "shall provide coverage for biomarker testing for the "
                    "purposes of diagnosing, treating, appropriately managing, "
                    "or monitoring a disease or condition in a covered person "
                    "when the biomarker testing has demonstrated clinical "
                    "utility"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        THERAPY: (
            StatePolicy(
                source="Iowa Admin. Code r. 441-78.19(1)",
                url="https://www.legis.iowa.gov/docs/iac/rule/05-27-2026.441.78.19.pdf",
                dated="May 27, 2026",
                text=(
                    "For therapy from rehabilitation agencies, Iowa Medicaid "
                    "sets no specific limit on the number of visits, as long as "
                    "the amount is medically necessary in the individual case, "
                    "is related to a diagnosed impairment or disabling "
                    "condition, and meets current standards of practice."
                ),
                quote=(
                    "There is no specific limitation on the number of visits "
                    "for which payment through the program will be made so long "
                    "as that amount of service is medically necessary in the "
                    "individual case"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StatePolicy(
                source="Iowa Code § 249A.14",
                url="https://www.legis.iowa.gov/docs/code/2026/249A.14.pdf",
                dated="Iowa Code 2026",
                text=(
                    "Iowa law bars the use of state Medicaid appropriations to "
                    "pay for sex reassignment surgery or associated procedures, "
                    "including hormone therapy, related to a gender dysphoria "
                    "diagnosis. The statute does not bar payment for other "
                    "services Medicaid otherwise covers."
                ),
                quote=(
                    "shall not be used for reimbursement for sex reassignment "
                    "surgery or associated procedures, including hormone "
                    "therapy or other medical interventions intended to alter "
                    "primary or secondary sex characteristics related to an "
                    "individual’s gender dysphoria diagnosis."
                ),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
    },
    "ID": {
        NECESSITY: (
            StatePolicy(
                source="IDAPA 16.03.26.006.15",
                url="https://adminrules.idaho.gov/rules/current/16/160326.pdf",
                dated="July 1, 2026",
                text=(
                    "Idaho Medicaid treats a service as medically necessary if "
                    "it is reasonably calculated to prevent, diagnose, or treat "
                    "conditions that endanger life, cause pain, or cause "
                    "functionally significant deformity or malfunction, and no "
                    "equally effective, more conservative or substantially less "
                    "costly treatment is available or suitable. Services that "
                    "do not meet Department criteria require prior "
                    "authorization."
                ),
                quote=(
                    "It is reasonably calculated to prevent, diagnose, or treat "
                    "conditions in the participant that endanger life, cause "
                    "pain, or cause functionally significant deformity or "
                    "malfunction"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source="IDAPA 16.03.26.212.05(b)",
                url="https://adminrules.idaho.gov/rules/current/16/160326.pdf",
                dated="July 1, 2026",
                text=(
                    "Idaho Medicaid's rule excludes drugs when they are used "
                    "for the treatment of obesity."
                ),
                quote=("Agents, when used for the treatment of obesity."),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StatePolicy(
                source="Idaho Medicaid Provider Handbook, Laboratory Services § 4.7 (July 1, 2026)",
                url="https://www.idmedicaid.com/Provider%20Guidelines/Laboratory%20Services.pdf",
                dated="July 1, 2026",
                text=(
                    "Idaho Medicaid covers genetic testing that meets its "
                    "criteria, including that the test is used to diagnose a "
                    "symptom or provide a differential diagnosis, is "
                    "scientifically valid, and will affect monitoring or "
                    "treatment. It does not cover tests done only for screening "
                    "or only for information."
                ),
                quote=(
                    "Genetic testing is a covered benefit under Idaho Medicaid "
                    "when it meets criteria established by the department or "
                    "Telligen, Inc."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        THERAPY: (
            StatePolicy(
                source="IDAPA 16.03.26.252–.253",
                url="https://adminrules.idaho.gov/rules/current/16/160326.pdf",
                dated="July 1, 2026",
                text=(
                    "Idaho Medicaid's therapy rule sets no fixed visit number. "
                    "It does not cover continuing therapy for people who cannot "
                    "achieve measurable improvement and do not meet the "
                    "criteria for a maintenance program, but it covers "
                    "maintenance therapy when an individualized assessment "
                    "shows skilled care is required. Orders must be renewed at "
                    "least every 90 days, or every 365 days for long-term "
                    "conditions."
                ),
                quote=(
                    "Maintenance therapy is covered when an individualized "
                    "assessment demonstrates that skilled care is required to "
                    "carry out a safe and effective maintenance program."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StatePolicy(
                source="Idaho Code § 18-8901(4)",
                url="https://legislature.idaho.gov/statutesrules/idstat/Title18/T18CH89/SECT18-8901/",
                dated="added 2024",
                text=(
                    "Idaho law bars Idaho Medicaid from covering the listed "
                    "surgeries and medical interventions when they are used to "
                    "affirm a gender identity that differs from the person's "
                    "biological sex, for both minors and adults, with limited "
                    "exceptions. On December 31, 2024, a federal court denied a "
                    "preliminary injunction in a Medicaid challenge to the law "
                    "(M.H. v. Jeppesen, D. Idaho No. 1:22-cv-00409) without "
                    "deciding whether the law is valid."
                ),
                quote=(
                    "The Idaho medicaid program shall not reimburse or provide "
                    "coverage for the use of the surgical operations or medical "
                    "interventions described in section 18-1506C(3), Idaho Code"
                ),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
    },
    "IL": {
        NECESSITY: (
            StatePolicy(
                source="89 Ill. Adm. Code 140.2(b)",
                url="https://www.law.cornell.edu/regulations/illinois/IL-Admin-Code-89-140-2",
                dated="amended eff. 5/30/2014",
                text=(
                    "Illinois Medicaid pays for necessary medical care, which "
                    "the state defines as care that is generally recognized as "
                    "standard medical care required because of disease, "
                    "disability, infirmity or impairment."
                ),
                quote=(
                    '"Necessary medical care" is that which is generally '
                    "recognized as standard medical care required because of "
                    "disease, disability, infirmity or impairment."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source="Illinois Department of Healthcare and Family Services, Preferred Drug List (October 20, 2026)",
                url="https://hfs.illinois.gov/content/dam/soi/en/web/hfs/medicalproviders/pharmacy/documents/pdl10202026.pdf",
                dated="October 20, 2026",
                text=(
                    "Illinois Medicaid's preferred drug list states that Wegovy "
                    "and Zepbound are not covered for weight loss alone. It "
                    "covers Wegovy for reducing major cardiovascular events and "
                    "for the liver disease MASH, and Zepbound for obstructive "
                    "sleep apnea."
                ),
                quote=(
                    "*Wegovy and Zepbound will not be covered for weight loss " "alone."
                ),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StatePolicy(
                source="Illinois HFS Provider Notice, Confirmation of Coverage for Biomarker Testing (Aug. 20, 2021), citing Public Act 102-0203",
                url="https://hfs.illinois.gov/medicalproviders/notices/notice.prn210820a.html",
                dated="Aug 20, 2021",
                text=(
                    "Illinois Medicaid, in both fee-for-service and managed "
                    "care, covers biomarker testing for diagnosis, treatment, "
                    "appropriate management, or ongoing monitoring of a disease "
                    "or condition when the test is supported by medical and "
                    "scientific evidence."
                ),
                quote=(
                    "This notice confirms the Department's coverage for "
                    "biomarker testing, as required by Public Act 102-0203. "
                    "Coverage is provided under both Medicaid fee-for-service "
                    "and the managed care plans."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
            StatePolicy(
                source="Illinois HFS Provider Notice, Confirmation of Genetic Testing Coverage per Public Act 103-0914 (Dec. 31, 2024)",
                url="https://hfs.illinois.gov/medicalproviders/notices/notice.prn241231a.html",
                dated="Dec 31, 2024",
                text=(
                    "For services since January 1, 2025, Illinois Medicaid "
                    "(fee-for-service and managed care) covers clinical genetic "
                    "testing for an inherited gene mutation for people with a "
                    "personal or family history of cancer, when a health care "
                    "professional recommends it under current evidence-based "
                    "clinical practice guidelines."
                ),
                quote=(
                    "HFS will ensure coverage for clinical genetic testing for "
                    "an inherited gene mutation for individuals with a personal "
                    "or family history of cancer, as recommended by a health "
                    "care professional in accordance with current "
                    "evidence-based clinical practice guidelines."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        THERAPY: (
            StatePolicy(
                source="89 Ill. Adm. Code 140.457(c)",
                url="https://www.law.cornell.edu/regulations/illinois/IL-Admin-Code-89-140-457",
                dated="amended eff. 12/27/2023",
                text=(
                    "Illinois Medicaid pays for medically necessary physical, "
                    "occupational, and speech/language therapy for adults with "
                    "prior authorization. The rule states no fixed visit limit."
                ),
                quote=(
                    "Provided to children and adults with prior authorization, "
                    "except prior authorization is not required for "
                    "speech/language therapy services for children under age "
                    "21."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StatePolicy(
                source="89 Ill. Adm. Code 140.413(a)(16)",
                url="https://www.law.cornell.edu/regulations/illinois/IL-Admin-Code-89-140-413",
                dated="eff. 12/23/2019",
                text=(
                    "Illinois Medicaid covers gender-affirming surgeries, "
                    "services and procedures with prior approval for people 21 "
                    "or older. Approval requires letters from qualified medical "
                    "providers that establish the rule's criteria, including a "
                    "gender dysphoria diagnosis and medical necessity."
                ),
                quote=(
                    "Gender-affirming surgeries, services and procedures are "
                    "covered only with prior approval by the Department for "
                    "individuals who are 21 years of age or older."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
            StatePolicy(
                source="89 Ill. Adm. Code 140.440(h)",
                url="https://www.law.cornell.edu/regulations/illinois/IL-Admin-Code-89-140-440",
                dated="eff. 12/23/2019",
                text=(
                    "Illinois Medicaid covers hormone therapy, whether or not "
                    "it is in preparation for gender-affirming surgery, subject "
                    "to the pharmacy prior approval rule at Section 140.442."
                ),
                quote=(
                    "The Department will cover hormone therapy, whether or not "
                    "in preparation for gender-affirming surgery, in accordance "
                    "with Section 140.442."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "IN": {
        NECESSITY: (
            StatePolicy(
                source="405 IAC 5-2-17",
                url="https://www.law.cornell.edu/regulations/indiana/405-IAC-5-2-17",
                dated="",
                text=(
                    "Indiana Medicaid defines a medically necessary service as "
                    "a covered service that is required for the care or "
                    "well-being of the patient and is provided in accordance "
                    "with generally accepted standards of medical or "
                    "professional practice. The state must use those generally "
                    "accepted standards when it decides whether a service is "
                    "medically necessary."
                ),
                quote=(
                    '"Medically necessary service" as used in this title means '
                    "a covered service (as defined in section 6 of this rule) "
                    "that is required for the care or well-being of the patient "
                    "and is provided in accordance with generally accepted "
                    "standards of medical or professional practice."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source="405 IAC 5-24-3(b)(1)",
                url="https://www.law.cornell.edu/regulations/indiana/405-IAC-5-24-3",
                dated="",
                text=(
                    "Indiana's Medicaid rule excludes any agent used to promote "
                    "weight loss. The state's preferred drug list effective "
                    "October 1, 2026 repeats that exclusion."
                ),
                quote=(
                    "The following are not covered by Medicaid: (1) Anorectics "
                    "or any agent used to promote weight loss."
                ),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
            StatePolicy(
                source="IHCP Bulletin BT2026200 (December 1, 2026)",
                url="https://www.in.gov/medicaid/providers/files/bulletins/BT2026200.pdf",
                dated="December 1, 2026",
                text=(
                    "As of December 1, 2026, Indiana Medicaid had not started "
                    "covering GLP-1 drugs for weight management. The state said "
                    "it is targeting the first quarter of 2027 to begin that "
                    "coverage, for preferred drugs and for members who meet its "
                    "criteria, with dates to be announced in later bulletins."
                ),
                quote=(
                    "The OMPP is targeting weight management coverage to begin "
                    "in the first quarter of calendar year 2027 for GLP-1 drugs "
                    "with which the state has entered into a supplemental "
                    "rebate agreement with the drug manufacturer"
                ),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StatePolicy(
                source="IHCP Bulletin BT2026137",
                url="https://www.in.gov/medicaid/providers/files/bulletins/BT2026137.pdf",
                dated="Aug 18, 2026",
                text=(
                    "Indiana Medicaid says that biomarker testing supported by "
                    "medical evidence may be medically necessary and a covered "
                    "benefit for diagnosis, treatment, management or ongoing "
                    "monitoring of a member's disease or condition. The policy "
                    "applies in both fee-for-service and managed care."
                ),
                quote=(
                    "When supported by medical evidence, biomarker testing may "
                    "be medically necessary and a covered benefit for the "
                    "purposes of diagnosis, testing, treatment, appropriate "
                    "management or ongoing monitoring of a member’s disease or "
                    "condition."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        THERAPY: (
            StatePolicy(
                source="405 IAC 5-22-6",
                url="https://www.law.cornell.edu/regulations/indiana/405-IAC-5-22-6",
                dated="",
                text=(
                    "Indiana Medicaid requires prior authorization for most "
                    "therapy. For members 21 and older it covers rehabilitative "
                    "therapy for up to two years from the start of therapy, and "
                    "longer if there is a significant change in the member's "
                    "medical condition. It does not cover habilitative therapy "
                    "for members 21 and older."
                ),
                quote=(
                    "for no longer than two (2) years from the initiation of "
                    "the therapy unless there is a significant change in the "
                    "member's medical condition requiring longer therapy."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "KS": {
        NECESSITY: (
            StatePolicy(
                source="K.A.R. 30-5-58(ooo)",
                url="https://www.law.cornell.edu/regulations/kansas/K-A-R-30-5-58",
                dated="amended July 6, 2001",
                text=(
                    "Kansas Medicaid treats a covered health intervention as "
                    "medically necessary when the treating physician recommends "
                    "it and the agency finds it necessary, its purpose is to "
                    "treat a medical condition, it is the most appropriate "
                    "supply or level of service considering benefits and harms "
                    "to the patient, it is known to be effective in improving "
                    "health outcomes, and it is cost-effective compared with "
                    "alternatives. Cost-effective does not necessarily mean "
                    "lowest price, and the characteristics of the individual "
                    "patient are determinative."
                ),
                quote=(
                    '"Cost-effective" shall not necessarily be construed to '
                    "mean lowest price."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source="Kansas Medical Assistance Program, General Benefits Fee-for-Service Provider Manual (updated April 2026)",
                url="https://portal.kmap-state-ks.us/Documents/Provider/Provider%20Manuals/GenBenefits_26063_26037.pdf",
                dated="April 2026",
                text=(
                    "Kansas Medicaid lists treatment for obesity as noncovered, "
                    "but makes an exception: certain medications used for "
                    "weight loss may be considered for coverage with prior "
                    "authorization under the state's published clinical "
                    "criteria."
                ),
                quote=(
                    "Exception: Certain medications used for weight loss may be "
                    "considered for coverage with prior authorization."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GENETIC_TESTING: (
            StatePolicy(
                source="KMAP Professional Fee-for-Service Provider Manual, § 8400",
                url="https://portal.kmap-state-ks.us/Documents/Provider/Provider%20Manuals/Professional_25267_25291.pdf",
                dated="Jan 2026",
                text=(
                    "Kansas Medicaid covers genetic testing only when the "
                    "affected person has signs or symptoms of an inherited "
                    "disease, has had a physical examination, pretest "
                    "counseling and other diagnostic studies, and still has an "
                    "uncertain diagnosis that the test would help resolve in a "
                    "way that affects care."
                ),
                quote=(
                    "There are signs and/or symptoms of an inherited disease in "
                    "the affected individual."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        THERAPY: (
            StatePolicy(
                source="KMAP Rehabilitative Therapy Services Fee-for-Service Provider Manual, Benefits and Limitations",
                url="https://portal.kmap-state-ks.us/Documents/Provider/Provider%20Manuals/REHAB_25276_25165.pdf",
                dated="Mar 2026",
                text=(
                    "Kansas Medicaid covers therapy for adults 21 and over only "
                    "when it is rehabilitative and follows physical "
                    "debilitation from an acute physical trauma or illness."
                ),
                quote=(
                    "Therapies are covered for adults 21 years of age and over "
                    "only when rehabilitative in nature and provided following "
                    "physical debilitation due to an acute physical trauma or "
                    "illness."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StatePolicy(
                source="KMAP Professional Fee-for-Service Provider Manual, § 8400 (Gender Transition Care)",
                url="https://portal.kmap-state-ks.us/Documents/Provider/Provider%20Manuals/Professional_25267_25291.pdf",
                dated="Jan 2026",
                text=(
                    "As of its January 2026 manual, Kansas Medicaid does not "
                    "cover gender-affirming treatment for people under 18, "
                    "surgery for people aged 18 through 20, or new surgical or "
                    "hormonal treatment for adults 21 and older; adults who had "
                    "already started are reviewed case by case, and medically "
                    "necessary behavioral health services remain covered. In "
                    "May 2026 a Kansas district court temporarily enjoined the "
                    "ban on puberty blockers and hormones for minors in the "
                    "underlying law (S.B. 63); the order does not mention "
                    "Medicaid coverage."
                ),
                quote=(
                    "Effective retroactive to September 1, 2025, Kansas "
                    "Medicaid will not provide de novo (new) coverage for "
                    "surgical or pharmacologic (hormonal) gender-affirming "
                    "treatment for adults aged 21 and older when:"
                ),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
    },
    "KY": {
        NECESSITY: (
            StatePolicy(
                source="907 KAR 3:130, Section 2",
                url="https://apps.legislature.ky.gov/law/kar/titles/907/003/130/",
                dated="certified effective 9-24-2026",
                text=(
                    "Kentucky Medicaid must base medical necessity on an "
                    "individualized assessment of the recipient's medical "
                    "needs. A covered benefit must be reasonable and required "
                    "to identify, diagnose, treat, correct, cure, palliate, or "
                    "prevent a disease, illness, injury, disability, or other "
                    "medical condition, and appropriate in service, amount, "
                    "scope, and duration based on generally accepted standards "
                    "of good medical practice."
                ),
                quote=(
                    "Reasonable and required to identify, diagnose, treat, "
                    "correct, cure, palliate, or prevent a disease, illness, "
                    "injury, disability, or other medical condition, including "
                    "pregnancy;2. Appropriate in terms of the service, amount, "
                    "scope, and duration based on generally-accepted standards "
                    "of good medical practice"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source="KRS 205.5366",
                url="https://apps.legislature.ky.gov/law/Statutes/statute.aspx?id=57043",
                dated="April 14, 2026",
                text=(
                    "Since April 14, 2026, Kentucky law has barred Kentucky "
                    "Medicaid and its managed care organizations from covering "
                    "prescription drugs when prescribed primarily for weight "
                    "loss."
                ),
                quote=(
                    "shall not provide coverage for prescription drugs when "
                    "prescribed primarily for weight loss."
                ),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StatePolicy(
                source="KRS 205.522(1)(i)",
                url="https://apps.legislature.ky.gov/law/Statutes/statute.aspx?id=58254",
                dated="effective January 1, 2027",
                text=(
                    "Kentucky law requires the Department for Medicaid Services "
                    "and its Medicaid managed care organizations to comply, as "
                    "applicable, with KRS 304.17A-263, the state's biomarker "
                    "testing coverage law."
                ),
                quote=(
                    "the Department for Medicaid Services, any managed care "
                    "organization contracted to provide Medicaid benefits "
                    "pursuant to this chapter, and the state's medical "
                    "assistance program shall be subject to, and comply with, "
                    "the following, as applicable:"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
            StatePolicy(
                source="KRS 304.17A-263(2)",
                url="https://apps.legislature.ky.gov/law/statutes/statute.aspx?id=54217",
                dated="",
                text=(
                    "Kentucky's biomarker testing law, which KRS 205.522 "
                    "applies to Medicaid, requires coverage when a qualified "
                    "provider orders the test for diagnosis, treatment, "
                    "appropriate management, or ongoing monitoring of a disease "
                    "or condition and the test is supported by medical and "
                    "scientific evidence."
                ),
                quote=(
                    "for the purpose of diagnosis, treatment, appropriate "
                    "management, or ongoing monitoring of an insured's disease "
                    "or condition when the test is supported by medical and "
                    "scientific evidence"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        THERAPY: (
            StatePolicy(
                source="907 KAR 8:040",
                url="https://apps.legislature.ky.gov/law/kar/titles/907/008/040/",
                dated="eff. Jan 22, 2026",
                text=(
                    "Kentucky Medicaid allows 20 rehabilitative and 20 "
                    "habilitative visits a year for each of physical, "
                    "occupational, and speech therapy. More visits are allowed "
                    "with prior authorization if the department or the managed "
                    "care plan finds them medically necessary for that "
                    "individual."
                ),
                quote=(
                    "The limit established in paragraph (a) of this subsection "
                    "may be exceeded if services in excess of the limits are "
                    "determined to be medically necessary by the"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StatePolicy(
                source="KRS 205.5365",
                url="https://apps.legislature.ky.gov/LAW/STATUTES/statute.aspx?id=56368",
                dated="effective June 27, 2025",
                text=(
                    "Unless federal law requires it, Kentucky law bars Medicaid "
                    "and its managed care organizations from paying for "
                    "cross-sex hormones prescribed primarily or solely to treat "
                    "gender dysphoria, or for gender reassignment surgery. The "
                    "bar is not limited by age."
                ),
                quote=(
                    "Cross-sex hormones when prescribed or administered "
                    "primarily or solely for the treatment of gender dysphoria"
                ),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
    },
    "LA": {
        NECESSITY: (
            StatePolicy(
                source="La. Admin. Code tit. 50, pt. I, § 1101",
                url="https://www.law.cornell.edu/regulations/louisiana/La-Admin-Code-tit-50-SS-I-1101",
                dated="January 2011",
                text=(
                    "Louisiana Medicaid defines medically necessary services as "
                    "those in accordance with generally accepted evidence-based "
                    "medical standards, or considered by most physicians within "
                    "the community of their professional organizations to be "
                    "the standard of care. They must be reasonably necessary to "
                    "diagnose, correct, cure, alleviate or prevent the "
                    "worsening of a condition that endangers life, causes "
                    "suffering or pain, or results in handicap, deformity or "
                    "malfunction, with no equally effective, more conservative "
                    "and less costly treatment available or suitable."
                ),
                quote=(
                    "Medically necessary services are defined as those health "
                    "care services that are in accordance with generally "
                    "accepted evidence-based medical standards or that are "
                    "considered by most physicians (or other independent "
                    "licensed practitioners) within the community of their "
                    "respective professional organizations to be the standard "
                    "of care."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source="La. Admin. Code tit. 50, pt. XXIX, § 107(D)(1)",
                url="https://www.law.cornell.edu/regulations/louisiana/La-Admin-Code-tit-50-SS-XXIX-107",
                dated="amended 7/1/2024",
                text=(
                    "Louisiana's Medicaid pharmacy rule excludes select covered "
                    "outpatient drugs when used for anorexia, weight loss, or "
                    "weight gain, as determined by the department. A 2026 "
                    "statute directing coverage of weight loss medications "
                    "takes effect only once money is appropriated."
                ),
                quote=(
                    "select covered outpatient drugs when used for anorexia, "
                    "weight loss, or weight gain as determined by the "
                    "department;"
                ),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
        THERAPY: (
            StatePolicy(
                source="La. Admin. Code tit. 50, § V-5117",
                url="https://www.law.cornell.edu/regulations/louisiana/La-Admin-Code-tit-50-SS-V-5117",
                dated="amended 12/1/2015",
                text=(
                    "Louisiana Medicaid covers outpatient hospital "
                    "rehabilitation services for the number of visits in a "
                    "rehabilitation plan that the department or its designee "
                    "has prior authorized. The rule states no fixed visit cap."
                ),
                quote=(
                    "rehabilitation services-number of visits in accordance "
                    "with a rehabilitation plan prior authorized by the "
                    "department or its designee;"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "MA": {
        NECESSITY: (
            StatePolicy(
                source="130 CMR 450.204(A)",
                url="https://www.law.cornell.edu/regulations/massachusetts/130-CMR-450-204",
                dated="",
                text=(
                    "MassHealth treats a service as medically necessary if it "
                    "is reasonably calculated to prevent, diagnose, prevent the "
                    "worsening of, alleviate, correct, or cure conditions that "
                    "endanger life, cause suffering or pain, cause physical "
                    "deformity or malfunction, threaten to cause or aggravate a "
                    "handicap, or result in illness or infirmity, and there is "
                    "no other service that is comparable in effect, available, "
                    "and suitable for the member that is more conservative or "
                    "less costly."
                ),
                quote=(
                    "it is reasonably calculated to prevent, diagnose, prevent "
                    "the worsening of, alleviate, correct, or cure conditions "
                    "in the member that endanger life, cause suffering or pain, "
                    "cause physical deformity or malfunction, threaten to cause "
                    "or to aggravate a handicap, or result in illness or "
                    "infirmity"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source="MassHealth Pharmacy Facts No. 276 (May 13, 2026, corrected)",
                url="https://www.mass.gov/doc/pharmacy-facts-276-may-13-2026-corrected-0/download",
                dated="May 13, 2026 (effective July 3, 2026)",
                text=(
                    "Since July 3, 2026, MassHealth does not cover Wegovy, "
                    "Zepbound, Saxenda, and other listed drugs when they are "
                    "used only to treat obesity or overweight. MassHealth lists "
                    "other medically accepted uses that remain eligible, "
                    "including reducing cardiovascular risk, moderate-to-severe "
                    "obstructive sleep apnea, MASH, and medically necessary "
                    "treatment for members under 21."
                ),
                quote=(
                    "Effective July 3, 2026, the drugs listed below in Table 1 "
                    "will no longer be covered for MassHealth members when used "
                    "only for the treatment of obesity or overweight."
                ),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StatePolicy(
                source="MassHealth Guidelines for Medical Necessity Determination for Genetic Testing for BRCA-related Breast and/or Ovarian Cancer (MNG-GT-BRCA, June 2025)",
                url="https://www.mass.gov/doc/genetic-testing-for-hereditary-breast-andor-ovarian-cancer/download",
                dated="2025-06",
                text=(
                    "MassHealth considers genetic testing for BRCA-related "
                    "breast or ovarian cancer medically necessary once per "
                    "lifetime for adults who meet its criteria. Prior "
                    "authorization is required. This guideline covers BRCA1, "
                    "BRCA2, and PALB2 testing, not biomarker testing generally, "
                    "and MassHealth managed care plans may use their own "
                    "medical policies."
                ),
                quote=(
                    "MassHealth considers genetic testing for BRCA-related "
                    "cancer medically necessary once per lifetime."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        THERAPY: (
            StatePolicy(
                source="130 CMR 432.417(B)",
                url="https://www.law.cornell.edu/regulations/massachusetts/130-CMR-432-417",
                dated="amended eff. 11/26/2021",
                text=(
                    "MassHealth requires prior authorization for more than 20 "
                    "physical therapy or 20 occupational therapy visits, or "
                    "more than 35 speech/language therapy visits, in a 12-month "
                    "period. Visits above those numbers can be paid for when "
                    "prior authorization is obtained."
                ),
                quote=(
                    "more than 20 occupational-therapy visits or 20 "
                    "physical-therapy visits, including group-therapy visits "
                    "but not including evaluations, for a member in a 12-month "
                    "period;"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StatePolicy(
                source="MassHealth All Provider Bulletin 420 (September 2026)",
                url="https://www.mass.gov/doc/all-provider-bulletin-420-continued-coverage-of-gender-affirming-care-services-for-masshealth-members/download",
                dated="September 2026",
                text=(
                    "MassHealth covers gender-affirming care under its rules "
                    "and medical necessity guidelines. In September 2026 it "
                    "said it was not changing that coverage because of the "
                    "federal rule on care for youth that took effect October "
                    "13, 2026."
                ),
                quote=(
                    "MassHealth will continue to cover gender-affirming care in "
                    "accordance with current MassHealth rules and regulations, "
                    "including but not limited to MassHealth medical necessity "
                    "guidelines."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "MD": {
        NECESSITY: (
            StatePolicy(
                source="COMAR 10.67.01.01B(117)",
                url="https://dsd.maryland.gov/regulations/Pages/10.67.01.01.aspx",
                dated="",
                text=(
                    "For Maryland Medicaid managed care (HealthChoice), a "
                    "medically necessary service is one directly related to "
                    "diagnostic, preventive, curative, palliative, "
                    "rehabilitative, or ameliorative treatment of an illness, "
                    "injury, disability, or health condition, consistent with "
                    "current accepted standards of good medical practice, the "
                    "most cost efficient service that can be provided without "
                    "sacrificing effectiveness or access to care, and not "
                    "primarily for convenience."
                ),
                quote=(
                    '"Medically necessary" means that the service or benefit '
                    "is: (a) Directly related to diagnostic, preventive, "
                    "curative, palliative, rehabilitative, or ameliorative "
                    "treatment of an illness, injury, disability, or health "
                    "condition; (b) Consistent with current accepted standards "
                    "of good medical practice;"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source="COMAR 10.09.03.05(A)(14)",
                url="https://dsd.maryland.gov/regulations/Pages/10.09.03.05.aspx",
                dated="",
                text=(
                    "Maryland Medicaid's pharmacy rule lists agents used for "
                    "weight control among the drugs that are not covered. A "
                    "2026 state law (Chapter 866) allows, but does not require, "
                    "the program to cover obesity treatment, including "
                    "medications approved for chronic weight management, "
                    "beginning January 1, 2027."
                ),
                quote=(
                    "Oral drugs or injections for central nervous system "
                    "stimulants, anorexigenics, and any other agents when used "
                    "for weight control;"
                ),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StatePolicy(
                source="Md. Code, Health-Gen. § 15-103(a)(2)(xxiii)",
                url="https://mgaleg.maryland.gov/mgawebsite/Laws/StatuteText?article=ghg&section=15-103",
                dated="",
                text=(
                    "Since July 1, 2025, Maryland law has required the Maryland "
                    "Medical Assistance Program to cover biomarker testing in "
                    "accordance with § 15-859 of the Insurance Article, subject "
                    "to the limits of the state budget and as federal law "
                    "permits."
                ),
                quote=(
                    "Beginning on July 1, 2025, shall provide, subject to the "
                    "limitations of the State budget, and as permitted by "
                    "federal law, coverage for biomarker testing in accordance "
                    "with § 15–859 of the Insurance Article;"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        THERAPY: (
            StatePolicy(
                source="COMAR 10.09.17.04",
                url="https://dsd.maryland.gov/regulations/Pages/10.09.17.04.aspx",
                dated="",
                text=(
                    "Maryland Medicaid covers medically necessary physical "
                    "therapy ordered in writing by a qualifying practitioner, "
                    "when the service is complex enough, or the patient's "
                    "condition is such, that a physical therapist is required. "
                    "If the order runs past 30 days, the therapist must request "
                    "a new order to continue."
                ),
                quote=(
                    "The Physical Therapy Program covers medically necessary "
                    "physical therapy services ordered in writing by a "
                    "physician"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StatePolicy(
                source="Md. Code, Health-Gen. § 15-151",
                url="https://mgaleg.maryland.gov/mgawebsite/Laws/StatuteText?article=ghg&section=15-151",
                dated="",
                text=(
                    "Maryland law requires the Maryland Medical Assistance "
                    "Program to cover medically necessary gender-affirming "
                    "treatment in a nondiscriminatory manner. The Program may "
                    "not exclude it as cosmetic or set a categorical exclusion "
                    "for a particular treatment."
                ),
                quote=(
                    "The Program shall provide coverage for medically necessary "
                    "gender–affirming treatment in a nondiscriminatory manner."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "ME": {
        NECESSITY: (
            StatePolicy(
                source="MaineCare Benefits Manual, 10-144 C.M.R. ch. 101, ch. I, § 1.02-4(E)",
                url="https://www.maine.gov/sos/sites/maine.gov.sos/files/inline-files/c1s001.docx",
                dated="",
                text=(
                    "MaineCare defines medically necessary services as "
                    "reasonably necessary medical and remedial services that "
                    "are provided in an appropriate setting, recognized as "
                    "standard medical care based on national standards for best "
                    "practices, and required for the diagnosis, prevention or "
                    "treatment of illness, disability, infirmity or impairment "
                    "and necessary to improve, restore or maintain health and "
                    "well-being. They must also be MaineCare covered services."
                ),
                quote=(
                    "Required for the diagnosis, prevention and/or treatment of "
                    "illness, disability, infirmity or impairment and which are "
                    "necessary to improve, restore or maintain health and "
                    "well-being;"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source="MaineCare Preferred Drug List (October 9, 2026)",
                url="https://mainecarepdl.org/content/dam/ffs-medicare/me/pdl/pdl-100926.pdf",
                dated="October 9, 2026 (file date)",
                text=(
                    "MaineCare's preferred drug list states that weight loss "
                    "drugs are not covered. The list does allow Wegovy for "
                    "certain other conditions when it is not used for weight "
                    "loss only, and Zepbound for moderate to severe obstructive "
                    "sleep apnea in adults with obesity who meet its criteria."
                ),
                quote=(
                    "Weight loss drugs are not covered as permitted by Federal "
                    "Medicaid regulations and Maine Medicaid (MaineCare) "
                    "Policy."
                ),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
        THERAPY: (
            StatePolicy(
                source="MaineCare Benefits Manual, ch. II, § 85.07-3",
                url="https://www.maine.gov/sos/sites/maine.gov.sos/files/inline-files/c2s085%2001.01.2014%20%28ACK%29.docx",
                dated="section eff. 1/1/2014",
                text=(
                    "MaineCare limits physical therapy for adults 21 and over "
                    "with rehabilitation potential to six visits per condition, "
                    "and it must be medically necessary as certified by a "
                    "physician or primary care provider."
                ),
                quote=(
                    "Such treatment is limited to no more than six (6) visits "
                    "per condition by qualified staff."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StatePolicy(
                source="22 M.R.S. § 3174-MMM",
                url="https://legislature.maine.gov/statutes/22/title22sec3174-MMM.html",
                dated="",
                text=(
                    "Maine law requires MaineCare to reimburse medically "
                    "necessary treatment for or related to gender dysphoria. It "
                    "also bars MaineCare from discriminating in that "
                    "reimbursement based on gender identity or gender "
                    "expression."
                ),
                quote=(
                    "The department shall provide reimbursement for medically "
                    "necessary treatment for or related to gender dysphoria"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "MI": {
        NECESSITY: (
            StatePolicy(
                source="Michigan Medicaid Provider Manual, Behavioral Health and Intellectual and Developmental Disability Supports and Services Chapter, Section 2.5.A",
                url="https://www.mdch.state.mi.us/dch-medicaid/manuals/MedicaidProviderManual.pdf",
                dated="January 1, 2027",
                text=(
                    "For mental health, developmental disability, and substance "
                    "abuse services only, Michigan Medicaid's medical necessity "
                    "criteria include services intended to treat, ameliorate, "
                    "diminish, or stabilize symptoms, and services designed to "
                    "help the person attain or maintain a sufficient level of "
                    "functioning."
                ),
                quote=(
                    "Intended to treat, ameliorate, diminish or stabilize the "
                    "symptoms of mental illness, developmental disability or "
                    "substance use disorder; and/or Expected to arrest or delay "
                    "the progression of a mental illness, developmental "
                    "disability, or substance use disorder; and/or Designed to "
                    "assist the beneficiary to attain or maintain a sufficient "
                    "level of functioning"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source="Michigan Department of Health and Human Services, Numbered Letter L 25-73 (December 8, 2025)",
                url="https://content.govdelivery.com/attachments/MIDHHS/2025/12/08/file_attachments/3486243/Numbered%20Letter%20L%2025-73-Pharmacy-Final.pdf",
                dated="effective January 1, 2026",
                text=(
                    "Since January 1, 2026, Michigan Medicaid has covered GLP-1 "
                    "drugs for obesity alone only with prior authorization for "
                    "patients classified as morbidly obese, after documented "
                    "failure of all other clinically appropriate weight-loss "
                    "interventions, and only as a measure to avert the need for "
                    "higher-cost bariatric surgery."
                ),
                quote=(
                    "Patient must be classified as morbidly obese; and o "
                    "Coverage is contingent on documented failure of all other "
                    "clinically appropriate weight-loss interventions "
                    "(including a trial and failure of Preferred Drug List "
                    "[PDL] preferred anti-obesity agents)"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GENETIC_TESTING: (
            StatePolicy(
                source="Michigan Medicaid Provider Manual, Laboratory chapter, § 5",
                url="https://www.mdch.state.mi.us/dch-medicaid/manuals/MedicaidProviderManual.pdf",
                dated="Jan 1, 2027",
                text=(
                    "Michigan Medicaid covers genetic and molecular tests when "
                    "they are clinically indicated under the manual's criteria, "
                    "such as confirming a suspected genetic condition when the "
                    "diagnosis is uncertain and the result will directly affect "
                    "treatment or management. Most of these tests require "
                    "authorization."
                ),
                quote=(
                    "Medicaid covers genetic and molecular tests when "
                    "clinically indicated by one or more of the following:"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        THERAPY: (
            StatePolicy(
                source="Michigan Medicaid Provider Manual, Therapy Services chapter, §§ 5-7",
                url="https://www.mdch.state.mi.us/dch-medicaid/manuals/MedicaidProviderManual.pdf",
                dated="Jan 1, 2027",
                text=(
                    "In outpatient settings, Michigan Medicaid allows up to 144 "
                    "units each of physical and occupational therapy and up to "
                    "36 speech therapy visits per calendar year. Treatment "
                    "beyond those limits requires prior authorization."
                ),
                quote=("Up to 144 units of PT per calendar year period."),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StatePolicy(
                source="Michigan Medicaid Provider Manual, Practitioner chapter, § 3.13",
                url="https://www.mdch.state.mi.us/dch-medicaid/manuals/MedicaidProviderManual.pdf",
                dated="Jan 1, 2027",
                text=(
                    "Michigan Medicaid covers medically necessary medical, "
                    "surgical and drug treatment for people clinically "
                    "diagnosed with gender dysphoria. The manual says this care "
                    "is not considered elective or cosmetic when it is "
                    "medically necessary."
                ),
                quote=(
                    "The Medicaid program covers medically necessary gender "
                    "affirmation/ confirming medical, surgical, and "
                    "pharmacologic treatments and procedures for beneficiaries "
                    "clinically diagnosed with gender dysphoria."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "MN": {
        NECESSITY: (
            StatePolicy(
                source="Minn. R. 9505.0175, subp. 25",
                url="https://www.revisor.mn.gov/rules/9505.0175/",
                dated="",
                text=(
                    "Minnesota Medical Assistance defines a medically necessary "
                    "service as one that is consistent with the recipient's "
                    "diagnosis or condition and is recognized as the prevailing "
                    "standard or current practice by the provider's peer group, "
                    "and that, among other things, treats an injury, illness, "
                    "or infection, treats a condition that could result in "
                    "physical or mental disability, or achieves a level of "
                    "physical or mental function consistent with prevailing "
                    "community standards. Certain preventive health services "
                    "also qualify."
                ),
                quote=(
                    '"Medically necessary" or "medical necessity" means a '
                    "health service that is consistent with the recipient's "
                    "diagnosis or condition and:"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source="Minnesota Department of Human Services, Anti-Obesity Medications prior authorization criteria (November 2026)",
                url="https://mn.gov/dhs/partners-and-providers/policies-procedures/minnesota-health-care-programs/provider/types/rx/pa-criteria/anti-obesity-medications.jsp",
                dated="November 2026",
                text=(
                    "Minnesota Medical Assistance lists Wegovy, Zepbound, "
                    "Saxenda and Foundayo among the anti-obesity drugs it "
                    "covers with prior authorization. An adult needs a baseline "
                    "BMI of at least 30, or at least 27 with at least one "
                    "weight-related comorbid condition such as hypertension, "
                    "type 2 diabetes or dyslipidemia, along with diet and "
                    "physical activity documentation."
                ),
                quote=(
                    "Greater than or equal to 27 kg/m2 with at least one "
                    "weight-related comorbid condition"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        THERAPY: (
            StatePolicy(
                source="Minn. Stat. § 256B.0625, subds. 8 and 8a",
                url="https://www.revisor.mn.gov/statutes/cite/256B.0625",
                dated="",
                text=(
                    "Minnesota Medical Assistance pays for up to 14 physical "
                    "therapy visits and 24 occupational therapy visits a year "
                    "for adults, and more when prior authorization is obtained."
                ),
                quote=(
                    "Payment for occupational therapy and related services is "
                    "limited to 24 visits per year unless prior authorization "
                    "of a greater number of visits is obtained."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StatePolicy(
                source="Minn. Stat. § 256B.0625, subd. 3a",
                url="https://www.revisor.mn.gov/statutes/cite/256B.0625",
                dated="",
                text=(
                    "Minnesota's Medical Assistance program covers "
                    "gender-affirming care, as defined in Minn. Stat. § "
                    "62Q.585."
                ),
                quote=(
                    "Medical assistance covers gender-affirming care, as "
                    "defined in section 62Q.585."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "MO": {
        NECESSITY: (
            StatePolicy(
                source="MO HealthNet General Sections Provider Manual, Section 7",
                url="https://dss.mo.gov/sites/mydss/files/media/file/2026/03/General-Sections-Provider-Manual.docx",
                dated="2026-03",
                text=(
                    "MO HealthNet defines medically necessary services as those "
                    "that are reasonable and medically necessary for the "
                    "prevention, diagnosis or treatment of a physical or mental "
                    "illness or injury, to minimize the progression of a "
                    "disability, or to attain, maintain or regain functional "
                    "capacity, in accordance with accepted standards of "
                    "practice. The service must be one that could not have been "
                    "omitted without adversely affecting the participant's "
                    "condition or the quality of care, and be furnished in the "
                    "most appropriate setting."
                ),
                quote=(
                    "Medically necessary means services furnished or proposed "
                    "to be furnished that are reasonable and medically "
                    "necessary for the prevention, diagnosis or treatment of a "
                    "physical or mental illness or injury; to achieve age "
                    "appropriate growth and development; to minimize the "
                    "progression of a disability; or to attain, maintain or "
                    "regain functional capacity"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source="MO HealthNet, Glucagon-Like Peptide-1 (GLP-1) Receptor Agonists Indicated for Obesity PDL Edit (revised April 23, 2026)",
                url="https://oembed-dss.mo.gov/sites/mydss/files/media/file/2026/05/GLP-1%20for%20Obesity%20PDL%204-23-26_1.docx",
                dated="April 23, 2026",
                text=(
                    "MO HealthNet has covered GLP-1 drugs for obesity, subject "
                    "to criteria, since January 2025. Under the criteria "
                    "revised April 23, 2026, Zepbound and Foundayo are the "
                    "preferred drugs, and adults can qualify with a baseline "
                    "BMI of at least 30, or at least 27 with a listed "
                    "weight-related condition. Wegovy is non-preferred and has "
                    "separate criteria limited to cardiovascular risk reduction "
                    "and the liver disease MASH."
                ),
                quote=(
                    "Documented participant baseline BMI ≥ 30 kg/m2; Documented "
                    "participant baseline BMI ≥ 27 kg/m2 with documentation of "
                    "at least one of the following weight-related comorbid "
                    "conditions:"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        THERAPY: (
            StatePolicy(
                source="MO HealthNet Therapy Provider Manual, § 2.15",
                url="https://dss.mo.gov/sites/mydss/files/media/file/2026/12/Therapy_Provider_Manual_12-09-2026.docx",
                dated="Dec 9, 2026",
                text=(
                    "MO HealthNet does not cover physical, occupational, or "
                    "speech-language therapy for participants 21 and over, "
                    "except physical therapy in a hospital or physician's "
                    "office and adaptive training tied to an orthotic or "
                    "prosthetic device or an artificial larynx."
                ),
                quote=(
                    "PT, OT, and SLT services are not covered for MO HealthNet "
                    "participants ages 21 and over, except for PT in a hospital "
                    "or physician's office and to adaptive training in "
                    "connection with the receipt of an orthotic or prosthetic "
                    "device or an artificial larynx."
                ),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StatePolicy(
                source="RSMo § 208.152.15",
                url="https://revisor.mo.gov/main/OneSection.aspx?section=208.152",
                dated="",
                text=(
                    "Missouri law bars MO HealthNet payment for gender "
                    "transition surgeries, cross-sex hormones, or "
                    "puberty-blocking drugs for the purpose of a gender "
                    "transition. The bar is not limited by age."
                ),
                quote=(
                    "There shall be no payments made under this section for "
                    "gender transition surgeries, cross-sex hormones, or "
                    "puberty-blocking drugs, as such terms are defined in "
                    "section 191.1720, for the purpose of a gender transition."
                ),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
    },
    "MS": {
        NECESSITY: (
            StatePolicy(
                source="23 Miss. Admin. Code Pt. 200, R. 5.1",
                url="https://www.law.cornell.edu/regulations/mississippi/23-Miss-Code-R-SS-200-5-1",
                dated="",
                text=(
                    "Mississippi Medicaid defines medically necessary services "
                    "as those a provider, exercising prudent clinical judgment, "
                    "would provide to evaluate, diagnose or treat an illness, "
                    "injury, disease or its symptoms. Among other requirements, "
                    "they must be appropriate and consistent with the treating "
                    "provider's diagnosis, such that omitting them could "
                    "adversely affect the patient's medical condition, and "
                    "compatible with the standards of acceptable medical "
                    "practice in the United States."
                ),
                quote=(
                    "health care services that a provider, exercising prudent "
                    "clinical judgment, would provide to a patient for the "
                    "purpose of evaluating, diagnosing or treating an illness, "
                    "injury, disease or its symptoms"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source="23 Miss. Admin. Code Pt. 214, R. 1.3(B)(1)",
                url="https://www.sos.ms.gov/adminsearch/ACCode/00000241c.pdf",
                dated="",
                text=(
                    "Mississippi Medicaid's pharmacy rule restricts drugs used "
                    "for weight loss but makes an exception for selected drugs "
                    "used to treat obesity. Which drugs are covered, and the "
                    "prior authorization criteria, are set by the Division of "
                    "Medicaid."
                ),
                quote=(
                    "Drugs when used for anorexia, weight loss, or weight gain, "
                    "except selected drugs used to treat obesity."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GENETIC_TESTING: (
            StatePolicy(
                source="2026 Miss. H.B. 565 (amending Miss. Code Ann. § 43-13-117)",
                url="https://billstatus.ls.state.ms.us/2026/pdf/history/HB/HB0565.xml",
                dated="approved Mar 16, 2026; effective July 1, 2026",
                text=(
                    "Since July 1, 2026, Mississippi law has required Medicaid "
                    "to cover biomarker testing for diagnosis, treatment, "
                    "appropriate management, or ongoing monitoring of a disease "
                    "or condition when the test is supported by medical and "
                    "scientific evidence."
                ),
                quote=(
                    "OFFER COVERAGE FOR BIOMARKER TESTING FOR THE PURPOSES OF "
                    "DIAGNOSIS, TREATMENT, APPROPRIATE MANAGEMENT, OR ONGOING "
                    "MONITORING OF AN ENROLLEE'S DISEASE OR CONDITION WHEN USE "
                    "OF THE TEST IS SUPPORTED BY MEDICAL AND SCIENTIFIC "
                    "EVIDENCE"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        THERAPY: (
            StatePolicy(
                source="23 Miss. Admin. Code Pt. 213, R. 1.3",
                url="https://www.law.cornell.edu/regulations/mississippi/23-Miss-Code-R-SS-213-1-3",
                dated="amended 1/1/2016",
                text=(
                    "Mississippi Medicaid covers outpatient physical therapy "
                    "when it is medically necessary, ordered by a physician, "
                    "physician assistant or nurse practitioner, and prior "
                    "authorized."
                ),
                quote=(
                    "when medically necessary, ordered by a physician, "
                    "physician assistant or nurse practitioner, and prior "
                    "authorized by a Utilization Management/Quality Improvement "
                    "Organization (UM/QIO), the Division of Medicaid or a "
                    "designated entity"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StatePolicy(
                source="Miss. Code Ann. § 43-13-117.7 (2023 H.B. 1125)",
                url="https://billstatus.ls.state.ms.us/documents/2023/pdf/HB/1100-1199/HB1125SG.pdf",
                dated="approved Feb 28, 2023",
                text=(
                    "Mississippi law bars Medicaid from paying for or covering "
                    "gender transition procedures for a person under 18. That "
                    "statute does not address adults."
                ),
                quote=(
                    "TO PROHIBIT THE DIVISION OF MEDICAID FROM REIMBURSING OR "
                    "PROVIDING COVERAGE FOR GENDER TRANSITION PROCEDURES FOR A "
                    "PERSON UNDER EIGHTEEN YEARS OF AGE"
                ),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
    },
    "MT": {
        NECESSITY: (
            StatePolicy(
                source="Mont. Admin. R. 37.82.102(18)",
                url="https://www.law.cornell.edu/regulations/montana/Mont-Admin-R-37-82-102",
                dated="",
                text=(
                    "Montana Medicaid defines a medically necessary service as "
                    "one reasonably calculated to prevent, diagnose, correct, "
                    "cure, alleviate, or prevent the worsening of conditions "
                    "that endanger life, cause suffering or pain, result in "
                    "illness or infirmity, threaten to cause or aggravate a "
                    "handicap, or cause physical deformity or malfunction. A "
                    "service is not medically necessary if another service is "
                    "equally safe and effective and substantially less costly."
                ),
                quote=(
                    "Which is reasonably calculated to prevent, diagnose, "
                    "correct, cure, alleviate, or prevent the worsening of "
                    "conditions in a patient which:"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source='Montana Healthcare Programs Prescription Drug Program Manual, "What Drugs and Pharmaceutical Supplies Are Not Covered?"',
                url="https://medicaidprovider.mt.gov/manuals/prescriptiondrugprogrammanual",
                dated="July 9, 2026",
                text=(
                    "Montana Healthcare Programs (Medicaid) does not reimburse "
                    "for drugs prescribed for weight reduction."
                ),
                quote=(
                    "Drugs prescribed: To promote fertility For erectile "
                    "dysfunction For weight reduction"
                ),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StatePolicy(
                source='Montana Healthcare Programs, Prior Authorization Information, "Genetic Testing for BRCA-Related Cancer" criteria',
                url="https://medicaidprovider.mt.gov/priorauthorization",
                dated="",
                text=(
                    "Montana Medicaid allows BRCA genetic testing for members "
                    "over age 18 who meet at least one of its listed personal "
                    "or family history criteria. The criteria appear on the "
                    "state's prior authorization page and cover BRCA testing "
                    "only."
                ),
                quote=(
                    "BRCA screening is allowed in the following instances: • "
                    "Members is over the age of 18; and • Have at least one of "
                    "the following criteria:"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        THERAPY: (
            StatePolicy(
                source="Montana Healthcare Programs, Therapy Services Manual",
                url="https://medicaidprovider.mt.gov/manuals/therapyservicesmanual",
                dated="Updated March 26, 2020",
                text=(
                    "Montana Medicaid covers restorative therapy services when "
                    "they are reasonable and necessary to the treatment of the "
                    "member's condition and result in improved function. An "
                    "order or referral from a physician or mid-level "
                    "practitioner is required."
                ),
                quote=(
                    "Montana Healthcare Programs covers restorative therapy "
                    "services when they are reasonable and necessary to the "
                    "treatment of the member’s condition and result in improved "
                    "function."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StatePolicy(
                source='Montana DPHHS, Healthcare Programs Provider Notice, "Changes to Gender Dysphoria Coverage in Accordance with New Federal Final Rules"',
                url="https://medicaidprovider.mt.gov/docs/providernotices/2026/ChangestoGenderDysphoriaCoverageinAccordancewithNewFederalFinalRulesProviderNotice.pdf",
                dated="October 7, 2026",
                text=(
                    "For members age 18 and older, Montana Medicaid says gender "
                    "transition claims remain payable on ordinary terms, "
                    "including hormone therapy, subject to medical necessity "
                    "and other requirements. For Medicaid members under 18, it "
                    "stopped covering puberty blockers, hormone therapy, and "
                    "surgery for gender transition on October 13, 2026, with a "
                    "limited transition period for existing hormone therapy "
                    "until April 13, 2027."
                ),
                quote=(
                    "A member who has reached that age on the date of service "
                    "is outside the prohibition, and claims for that member are "
                    "payable on ordinary terms, including claims for hormone "
                    "therapy after April 13, 2027."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "NC": {
        NECESSITY: (
            StatePolicy(
                source="10A N.C. Admin. Code 25A .0201",
                url="https://www.law.cornell.edu/regulations/north-carolina/10A-N-C-Admin-Code-25A-0201",
                dated="",
                text=(
                    "North Carolina's Medicaid rule requires that medical "
                    "necessity be determined by generally accepted North "
                    "Carolina community practice standards as verified by "
                    "independent Medicaid consultants. Covered services must be "
                    "medically necessary and may not be experimental in nature."
                ),
                quote=(
                    "Medical necessity shall be determined by generally "
                    "accepted North Carolina community practice standards as "
                    "verified by independent Medicaid consultants."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source='NC Medicaid bulletin, "NC Medicaid to Reinstitute Coverage of GLP-1s for Weight Management" (Dec. 19, 2025)',
                url="https://medicaid.ncdhhs.gov/blog/2025/12/19/nc-medicaid-reinstitute-coverage-glp-1s-weight-management",
                dated="December 19, 2025 (effective December 12, 2025)",
                text=(
                    "North Carolina Medicaid covers GLP-1 medications for the "
                    "treatment of obesity, with prior approval. Coverage was "
                    "reinstated effective December 12, 2025, and the state's "
                    "Preferred Drug List effective October 1, 2026 still "
                    "includes GLP-1 receptor agonists indicated for the "
                    "treatment of obesity."
                ),
                quote=(
                    "In accordance with the Governor’s directive, NC Medicaid "
                    "coverage for GLP-1s for the treatment of obesity is being "
                    "reinstated effective Dec. 12, 2025."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GENETIC_TESTING: (
            StatePolicy(
                source="NC Medicaid Clinical Coverage Policy 1S-12, Genetic Testing - Next Generation Sequencing, § 3.2.1(g)",
                url="https://medicaid.ncdhhs.gov/media/14682/download?attachment=",
                dated="Amended February 1, 2025",
                text=(
                    "NC Medicaid covers molecular profiling of a cancer when "
                    "all of its criteria are met: the solid tumor is inoperable "
                    "or metastatic, the test evaluates tumor mutation burden, "
                    "the test is used to identify eligibility for checkpoint "
                    "inhibitor immunotherapy or targeted therapy, and no viable "
                    "alternative treatment options are available."
                ),
                quote=(
                    "Medicaid shall cover molecular profiling for the "
                    "evaluation of malignancies when ALL of the following "
                    "criteria are met:"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        THERAPY: (
            StatePolicy(
                source="NC Medicaid Clinical Coverage Policy 10A, Outpatient Specialized Therapies, § 5.3",
                url="https://medicaid.ncdhhs.gov/10a-outpatient-specialized-therapies/download?attachment=",
                dated="Amended October 1, 2026",
                text=(
                    "For members age 21 and older, NC Medicaid allows up to 30 "
                    "rehabilitative visits per calendar year for occupational "
                    "and physical therapy combined, and a separate 30 for "
                    "speech therapy. Habilitative services have the same "
                    "limits, counted separately. Visits must be medically "
                    "necessary, and up to 12 visits can be approved in a single "
                    "prior approval request."
                ),
                quote=(
                    "A total maximum of 30 treatment visits per calendar year "
                    "combined across occupational and physical therapy "
                    "rehabilitative services."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StatePolicy(
                source="N.C. Gen. Stat. § 143C-6-5.6(b)",
                url="https://www.ncleg.gov/EnactedLegislation/Statutes/HTML/BySection/Chapter_143C/GS_143C-6-5.6.html",
                dated="",
                text=(
                    "For minors, North Carolina law bars the use of State funds "
                    "to provide surgical gender transition procedures, puberty "
                    "blockers, or cross-sex hormones, or to support a "
                    "governmental health plan that offers them to a minor. This "
                    "subsection does not set a rule for adult Medicaid members."
                ),
                quote=(
                    "or to support the administration of any governmental "
                    "health plan or government-offered insurance policy "
                    "offering surgical gender transition procedures, "
                    "puberty-blocking drugs, or cross-sex hormones to a minor."
                ),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
    },
    "ND": {
        NECESSITY: (
            StatePolicy(
                source="N.D. Admin. Code § 75-02-02-03.2(10)",
                url="https://ndlegis.gov/api/acdata/pdf/75-02-02.pdf",
                dated="",
                text=(
                    "North Dakota Medicaid defines medically necessary services "
                    "as those required for treatment of illness, injury, "
                    "diseased condition, or impairment, consistent with the "
                    "recipient's diagnosis or symptoms, appropriate according "
                    "to generally accepted standards of medical practice, not "
                    "merely for convenience, not investigational or unproven, "
                    "and provided at the most appropriate level of service that "
                    "is safe and effective."
                ),
                quote=(
                    '"Medically necessary" includes only medical or remedial '
                    "services or supplies required for treatment of illness, "
                    "injury, diseased condition, or impairment; consistent with "
                    "the recipient's diagnosis or symptoms; appropriate "
                    "according to generally accepted standards of medical "
                    "practice;"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source='North Dakota Medicaid Pharmacy Provider Manual, "Anorexia, weight loss, and weight gain"',
                url="https://www.hhs.nd.gov/sites/default/files/documents/pharmacy-provider-manual-exclusion.pdf",
                dated="June 1, 2026",
                text=(
                    "North Dakota Medicaid's pharmacy manual lists phentermine, "
                    "bupropion, naltrexone, and topiramate as the agents "
                    "covered for weight loss. GLP-1 medications are not on that "
                    "list."
                ),
                quote=(
                    "Agents covered for weight loss are phentermine, bupropion, "
                    "naltrexone, and topiramate."
                ),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StatePolicy(
                source='North Dakota Medicaid Policy Manual, "Laboratory and Pathology Services"',
                url="https://www.hhs.nd.gov/healthcare/medicaid/provider/manuals-and-guidelines/laboratory-and-pathology-services",
                dated="",
                text=(
                    "When requesting a genetic test, North Dakota Medicaid "
                    "requires the provider to document at least one specific "
                    "disease that, if diagnosed, will result in an "
                    "evidence-based change in the active treatment plan, and "
                    "the exact changes. Most molecular pathology and genomic "
                    "sequencing tests need an approved service authorization "
                    "first, and pharmacogenetic testing is not covered."
                ),
                quote=(
                    "the provider must document at least one specific disease "
                    "that, if diagnosed, will result in an evidence-based "
                    "change in the active treatment plan."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        THERAPY: (
            StatePolicy(
                source='North Dakota Medicaid Policy Manual, "Physical Therapy" and "Occupational Therapy"',
                url="https://www.hhs.nd.gov/healthcare/medicaid/provider/manuals-and-guidelines/physical-therapy",
                dated="April 2026",
                text=(
                    "North Dakota Medicaid limits physical therapy to 60 units "
                    "per calendar year for members age 21 and over, and applies "
                    "the same separate limit to occupational therapy. If more "
                    "units are medically necessary, the provider must submit a "
                    "service authorization before performing them."
                ),
                quote=(
                    "If additional units over the limits are medically "
                    "necessary for a member, the provider must submit a service "
                    "authorization prior to performing additional services."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
            StatePolicy(
                source='North Dakota Medicaid Policy Manual, "Speech Language Services"',
                url="https://www.hhs.nd.gov/healthcare/medicaid/provider/manuals-and-guidelines/speech-language-services",
                dated="",
                text=(
                    "North Dakota Medicaid limits speech therapy to 30 units "
                    "per calendar year for members age 21 and over. If "
                    "additional units are medically necessary, the provider "
                    "must submit a service authorization."
                ),
                quote=("30 units per calendar year for members age 21 and over."),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StatePolicy(
                source='North Dakota Medicaid Policy Manual, "Gender-Affirming Care"',
                url="https://www.hhs.nd.gov/healthcare/medicaid/provider/manuals-and-guidelines/gender-affirming-care",
                dated="October 2026",
                text=(
                    "North Dakota Medicaid covers medically necessary gender "
                    "affirming care for members age 18 and older with a "
                    "qualifying diagnosis. Surgical services require prior "
                    "authorization. For members under 18, the policy provides "
                    "only a temporary continuation of hormone therapy, until "
                    "April 13, 2027, if it was started on or before October 13, "
                    "2026."
                ),
                quote=(
                    "ND Medicaid covers medically necessary gender affirming "
                    "care and services provided to members age 18 and older "
                    "with a qualifying diagnosis."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "NE": {
        NECESSITY: (
            StatePolicy(
                source="471 Neb. Admin. Code ch. 1, § 002.02(A)",
                url="https://www.law.cornell.edu/regulations/nebraska/471-Neb-Admin-Code-ch-1-SS-002",
                dated="",
                text=(
                    "For both fee-for-service and managed care, Nebraska "
                    "Medicaid defines medical necessity as health care services "
                    "and supplies that are medically appropriate and, among "
                    "other criteria, necessary to meet the basic health needs "
                    "of the client, consistent with the diagnosis of the "
                    "condition, and consistent in type, frequency, and duration "
                    "of treatment with scientifically based guidelines."
                ),
                quote=(
                    "For purposes of Medicaid fee-for-service and Managed Care, "
                    "medical necessity is health care services and supplies "
                    "which are medically appropriate and: (i) Necessary to meet "
                    "the basic health needs of the client;"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source="471 Neb. Admin. Code ch. 16, § 008(D)",
                url="https://www.law.cornell.edu/regulations/nebraska/471-Neb-Admin-Code-ch-16-SS-008",
                dated="December 26, 2021",
                text=(
                    "Nebraska Medicaid does not pay for drugs or other items "
                    "prescribed or recommended for weight control or appetite "
                    "suppression."
                ),
                quote=(
                    "(D) Drugs or other items prescribed or recommended for "
                    "weight control or appetite suppression:"
                ),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
        THERAPY: (
            StatePolicy(
                source="471 Neb. Admin. Code ch. 23, § 004.02(B)",
                url="https://www.law.cornell.edu/regulations/nebraska/471-Neb-Admin-Code-ch-23-SS-004",
                dated="Amended effective December 26, 2021",
                text=(
                    "For members age 21 and older, Nebraska Medicaid limits "
                    "coverage to a combined total of 60 therapy sessions per "
                    "fiscal year, counting occupational therapy, physical "
                    "therapy, speech pathology, and audiology together."
                ),
                quote=(
                    "Nebraska Medicaid limits coverage to a combined total of "
                    "60 therapy sessions per fiscal year."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StatePolicy(
                source="471 Neb. Admin. Code ch. 18, § 006.01(DD)",
                url="https://www.law.cornell.edu/regulations/nebraska/471-Neb-Admin-Code-ch-18-SS-006",
                dated="Amended effective September 17, 2024",
                text=(
                    "Nebraska's Medicaid physician services regulation lists "
                    '"sex change procedures" among the surgical procedures '
                    "Nebraska Medicaid does not cover. The listing is under "
                    "surgical procedures; it does not by itself address hormone "
                    "therapy or counseling."
                ),
                quote=("Sex change procedures;"),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
    },
    "NH": {
        NECESSITY: (
            StatePolicy(
                source="N.H. Code Admin. R. He-W 530.01(e)",
                url="https://www.law.cornell.edu/regulations/new-hampshire/N-H-Admin-Code-SS-He-W-530.01",
                dated="",
                text=(
                    "New Hampshire Medicaid defines medically necessary "
                    "services as those a licensed health care provider, "
                    "exercising prudent clinical judgment, would provide in "
                    "accordance with generally accepted standards of medical "
                    "practice to evaluate, diagnose, prevent, or treat an acute "
                    "or chronic illness, injury, disease, or its symptoms. They "
                    "must also be clinically appropriate, not primarily for "
                    "convenience, no more costly than equivalent alternatives, "
                    "and not experimental, investigative, cosmetic, or "
                    "duplicative."
                ),
                quote=(
                    '"Medically necessary" means health care services that a '
                    "licensed health care provider, exercising prudent clinical "
                    "judgment, would provide, in accordance with generally "
                    "accepted standards of medical practice, to a recipient for "
                    "the purpose of evaluating, diagnosing, preventing, or "
                    "treating an acute or chronic illness, injury, disease, or "
                    "its symptoms, and that are:"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source='New Hampshire DHHS, Division of Medicaid Services, provider notice "Change in Medicaid Coverage for GLP-1 Medications" (Oct. 9, 2025)',
                url="https://nh.primetherapeutics.com/documents/51139/51630/Notification%2010.09.2025%20-%20GLP-1%20Coverage%20Change/218c7285-7968-9484-a244-859e0741eeba",
                dated="October 9, 2025 (effective January 1, 2026)",
                text=(
                    "Since January 1, 2026, New Hampshire Medicaid does not "
                    "cover GLP-1 medications such as Wegovy, Zepbound, and "
                    "Saxenda when prescribed solely for weight loss. They "
                    "remain covered when prescribed for other chronic "
                    "conditions such as type 2 diabetes, major adverse "
                    "cardiovascular events, severe obstructive sleep apnea, and "
                    "MASH."
                ),
                quote=(
                    "Effective January 1, 2026, New Hampshire Medicaid will no "
                    "longer cover GLP-1 medications when prescribed solely for "
                    "weight loss. These medications will continue to be covered "
                    "when prescribed for other chronic health conditions."
                ),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
        THERAPY: (
            StatePolicy(
                source="N.H. Admin. Code He-W 568.04 and 568.06",
                url="https://www.law.cornell.edu/regulations/new-hampshire/N-H-Admin-Code-SS-He-W-568.04",
                dated="Effective March 19, 2022",
                text=(
                    "New Hampshire Medicaid limits physical, occupational, and "
                    "speech therapy to 20 visits per state fiscal year, used "
                    "for any combination of the three. A provider can request "
                    "prior authorization for therapy prescribed in excess of "
                    "that limit."
                ),
                quote=(
                    "shall be limited to 20 visits per recipient per state "
                    "fiscal year."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "NJ": {
        NECESSITY: (
            StatePolicy(
                source="N.J. Admin. Code § 10:74-1.4",
                url="https://www.law.cornell.edu/regulations/new-jersey/N-J-A-C-10-74-1-4",
                dated="",
                text=(
                    "New Jersey's Medicaid/NJ FamilyCare managed care rules "
                    "define medically necessary services as services or "
                    "supplies necessary to prevent, diagnose, correct, prevent "
                    "the worsening of, alleviate, ameliorate, or cure a "
                    "physical or mental illness or condition, to maintain "
                    "health, or to prevent or treat a condition that endangers "
                    "life, causes suffering or pain, or results in illness or "
                    "infirmity."
                ),
                quote=(
                    '"Medically necessary services" means services or supplies '
                    "necessary to prevent, diagnose, correct, prevent the "
                    "worsening of, alleviate, ameliorate, or cure a physical or "
                    "mental illness or condition; to maintain health;"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source="N.J. Admin. Code § 10:51-1.13(a)(2)",
                url="https://www.law.cornell.edu/regulations/new-jersey/N-J-A-C-10-51-1-13",
                dated="",
                text=(
                    "New Jersey's Medicaid and NJ FamilyCare fee-for-service "
                    "pharmacy rules list antiobesics and anorexiants, with the "
                    "exception of lipase inhibitors, as not covered when used "
                    "in treatment of obesity."
                ),
                quote=(
                    "Antiobesics and anorexiants, with the exception of lipase "
                    "inhibitors, when used in treatment of obesity"
                ),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StatePolicy(
                source="N.J. Stat. Ann. § 30:4D-6y (P.L. 2025, c. 49, § 11)",
                url="https://pub.njleg.state.nj.us/Bills/2024/PL25/49_.PDF",
                dated="Approved April 23, 2025",
                text=(
                    "New Jersey law requires Medicaid coverage of biomarker "
                    "precision medical testing for diagnosis, treatment, "
                    "appropriate management, or ongoing monitoring of a disease "
                    "or condition to guide treatment decisions, when the test's "
                    "efficacy and appropriateness is recognized as the statute "
                    "specifies. Screening of people without symptoms is not "
                    "included."
                ),
                quote=(
                    "Biomarker precision medical testing shall be covered for "
                    "the purposes of diagnosis, treatment, appropriate "
                    "management, or ongoing monitoring of a disease or "
                    "condition, excluding asymptomatic screening, to guide "
                    "treatment decisions of an individual"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StatePolicy(
                source="N.J. Stat. Ann. § 30:4D-9.1 (P.L. 2017, c. 176, § 12)",
                url="https://pub.njleg.gov/bills/2016/PL17/176_.HTM",
                dated="2017",
                text=(
                    "New Jersey law bars carriers that contract with the state "
                    "to provide Medicaid benefits from denying or limiting "
                    "coverage for services related to gender transition because "
                    "of gender identity, if the contract covers those services "
                    "when they are not related to gender transition. The "
                    "statute's examples include hormone therapy, hysterectomy, "
                    "mastectomy, and vocal training."
                ),
                quote=(
                    "if coverage is available for those services under the "
                    "contract when the services are not related to gender "
                    "transition, including but not limited to hormone therapy, "
                    "hysterectomy, mastectomy, and vocal training"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "NM": {
        NECESSITY: (
            StatePolicy(
                source="N.M. Admin. Code § 8.302.1.7(A)",
                url="https://www.law.cornell.edu/regulations/new-mexico/N-M-Admin-Code-SS-8.302.1.7",
                dated="July 1, 2024",
                text=(
                    "New Mexico Medicaid defines medically necessary services "
                    "as clinical and rehabilitative physical or behavioral "
                    "health services that are essential to prevent, diagnose or "
                    "treat medical conditions or to enable the recipient to "
                    "attain, maintain or regain functional capacity, are "
                    "delivered in a clinically appropriate amount, duration, "
                    "scope and setting, meet professionally accepted standards, "
                    "and are not primarily for convenience. The definition "
                    "applies to all medical assistance program rules."
                ),
                quote=(
                    "Medically necessary services are clinical and "
                    "rehabilitative physical or behavioral health services "
                    "that: (1) are essential to prevent, diagnose or treat "
                    "medical conditions or are essential to enable an eligible "
                    "recipient to attain, maintain or regain functional "
                    "capacity;"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source="N.M. Admin. Code § 8.324.4.14(A)(8)",
                url="https://www.law.cornell.edu/regulations/new-mexico/N-M-Admin-Code-SS-8.324.4.14",
                dated="",
                text=(
                    "New Mexico's Medicaid pharmacy rule lists weight loss and "
                    "weight control drugs among the items it does not cover."
                ),
                quote=("weight loss/weight control drugs;"),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StatePolicy(
                source="N.M. Stat. Ann. § 27-2-12.32 (Laws 2023, ch. 138, § 2; House Bill 73)",
                url="https://www.nmlegis.gov/Sessions/23%20Regular/final/HB0073.pdf",
                dated="2023",
                text=(
                    "New Mexico law directs the state to adopt rules that "
                    "provide Medicaid coverage of biomarker testing for the "
                    "diagnosis, treatment, appropriate management, or ongoing "
                    "monitoring of an enrollee's disease or condition when the "
                    "test is supported by medical and scientific evidence."
                ),
                quote=(
                    "shall adopt and promulgate rules that provide medical "
                    "assistance coverage for enrollees to receive biomarker "
                    "testing."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        THERAPY: (
            StatePolicy(
                source="N.M. Admin. Code § 8.325.8.14",
                url="https://www.law.cornell.edu/regulations/new-mexico/N-M-Admin-Code-SS-8.325.8.14",
                dated="March 1, 2012",
                text=(
                    "New Mexico Medicaid's rehabilitation services rule "
                    "requires prior approval for medical necessity for all "
                    "therapy services other than the initial physical or "
                    "occupational therapy evaluation."
                ),
                quote=(
                    "All therapy services with the exception of the initial "
                    "evaluation for physical or occupational therapy require "
                    "prior approval for medical necessity from MAD or its "
                    "designee."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StatePolicy(
                source='New Mexico Medical Assistance Program Manual Supplement 24-15, "Coverage of Gender Affirming Healthcare Medications and Procedures"',
                url="https://www.hca.nm.gov/sites/default/files/wp/Supplement-24-15-Coverage-for-Gender-Affirming-Care-attachment-FINAL.pdf",
                dated="October 11, 2024 (effective October 1, 2024)",
                text=(
                    "For members age 18 and older with a gender dysphoria "
                    "diagnosis, New Mexico Medicaid's supplement covers hormone "
                    "therapy and procedural and surgical interventions, and "
                    "says no prior authorization is required."
                ),
                quote=(
                    "Recipients eighteen years of age and older are eligible "
                    "for hormone therapy, procedural and surgical "
                    "interventions."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "NV": {
        NECESSITY: (
            StatePolicy(
                source="Nevada Medicaid Services Manual, Chapter 100, § 103.1",
                url="https://www.nevadamedicaid.nv.gov/siteassets/content/resources/adminsupport/manuals/msm/c100/msm_100_26_07_29.2.pdf",
                dated="April 26, 2023 (section date; chapter version July 29, 2026)",
                text=(
                    "Nevada Medicaid defines medical necessity as a service or "
                    "product provided for under the Medicaid State Plan that is "
                    "necessary and consistent with generally accepted "
                    "professional standards to diagnose, treat or prevent "
                    "illness or disease, regain functional capacity, or reduce "
                    "or ameliorate effects of an illness, injury, or "
                    "disability. The determination is made on the basis of the "
                    "individual case."
                ),
                quote=(
                    "Medical Necessity is a health care service or product "
                    "provided for under the Medicaid State Plan and is "
                    "necessary and consistent with generally accepted "
                    "professional standards to: 1. diagnose, treat or prevent "
                    "illness or disease;"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source="Nevada Medicaid Services Manual, Chapter 1200, § 1203 (Excluded pharmaceuticals)",
                url="https://www.nevadamedicaid.nv.gov/siteassets/content/resources/adminsupport/manuals/msm/c1200/msm_1200_26-11-30.pdf",
                dated="January 5, 2026 (section date; chapter version November 30, 2026)",
                text=(
                    "Nevada Medicaid does not reimburse for agents used for "
                    "weight management. The same manual allows Wegovy, with "
                    "prior authorization, to reduce cardiovascular risk in "
                    "adults with established cardiovascular disease and for "
                    "MASH, and Zepbound for moderate to severe obstructive "
                    "sleep apnea in adults with obesity, when its criteria are "
                    "met."
                ),
                quote=(
                    "1. Agents used for weight management. 2. Agents used to "
                    "promote fertility. 3. Agents used for cosmetic purposes or "
                    "hair growth."
                ),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StatePolicy(
                source="Nevada Medicaid Services Manual, Chapter 800 (biomarker testing specific to cancer)",
                url="https://www.nevadamedicaid.nv.gov/uploadedFiles/dhcfpnvgov/content/Resources/AdminSupport/Manuals/MSM/C800/MSM_800_25_10_29.pdf",
                dated="October 29, 2025",
                text=(
                    "Nevada Medicaid reimburses medically necessary biomarker "
                    "testing for the diagnosis, treatment, appropriate "
                    "management, and monitoring of cancer when supported by "
                    "medical and scientific evidence, except when the testing "
                    "is for screening purposes."
                ),
                quote=(
                    "DNM reimburses for medically necessary biomarker testing "
                    "for the diagnosis, treatment, appropriate management, and "
                    "monitoring of cancer when supported by medical and "
                    "scientific evidence as defined below."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        THERAPY: (
            StatePolicy(
                source="Nevada Medicaid Services Manual, Chapter 1700, § 1703.1B",
                url="https://www.nevadamedicaid.nv.gov/siteassets/content/resources/adminsupport/manuals/msm/c1700/msm_1700_26-08-26.pdf",
                dated="August 26, 2026",
                text=(
                    "Nevada Medicaid requires prior authorization for all "
                    "therapy services, other than evaluations and limited "
                    "exceptions for young children and stuttering treatment "
                    "under age 26. The manual section states no fixed annual "
                    "visit limit for outpatient physical, occupational, or "
                    "speech therapy; coverage turns on medical necessity."
                ),
                quote=(
                    "All therapy services must be prior authorized by the "
                    "Quality Improvement Organization (QIO)-like vendor with "
                    "the following exceptions:"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StatePolicy(
                source="Nevada Medicaid Services Manual, Chapter 600, § 608",
                url="https://www.nevadamedicaid.nv.gov/siteassets/content/resources/adminsupport/manuals/msm/c600/msm_600_26_05_27.pdf",
                dated="November 1, 2023 (section date; chapter version May 27, 2026)",
                text=(
                    "Nevada Medicaid's policy is that treatment of gender "
                    "dysphoria and gender incongruence is a covered benefit, "
                    "including hormonal and surgical modalities and "
                    "psychotherapy, based on medical necessity. Genital "
                    "reconstruction surgery requires prior authorization and "
                    "the recipient must be at least 18."
                ),
                quote=(
                    "Treatment of gender dysphoria and gender incongruence is a "
                    "Nevada Medicaid covered benefit, including both hormonal "
                    "and surgical modalities, and psychotherapy, based on "
                    "medical necessity."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "NY": {
        NECESSITY: (
            StatePolicy(
                source="N.Y. Soc. Serv. Law § 365-a(2)",
                url="https://newyork.public.law/laws/n.y._social_services_law_section_365-a",
                dated="",
                text=(
                    "New York law describes standard Medicaid coverage as "
                    "medically necessary care, services and supplies that are "
                    "necessary to prevent, diagnose, correct or cure conditions "
                    "that cause acute suffering, endanger life, result in "
                    "illness or infirmity, interfere with the person's capacity "
                    "for normal activity, or threaten some significant "
                    "handicap."
                ),
                quote=(
                    "which are necessary to prevent, diagnose, correct or cure "
                    "conditions in the person that cause acute suffering, "
                    "endanger life, result in illness or infirmity, interfere "
                    "with such person’s capacity for normal activity, or "
                    "threaten some significant handicap"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source="N.Y. Comp. Codes R. & Regs. tit. 18, § 505.3(g)(3)",
                url="https://www.law.cornell.edu/regulations/new-york/18-NYCRR-505.3",
                dated="",
                text=(
                    "New York Medicaid makes no payment for any drug which has "
                    "weight reduction as its sole clinical use. The state's "
                    "December 2026 pharmacy policy guidelines also list drugs "
                    "used for weight loss as not reimbursable."
                ),
                quote=(
                    "No payment will be made for any drug which has weight "
                    "reduction as its sole clinical use."
                ),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StatePolicy(
                source="N.Y. Soc. Serv. Law § 365-a(2)(mm)",
                url="https://newyork.public.law/laws/n.y._social_services_law_section_365-a",
                dated="",
                text=(
                    "New York law includes in Medicaid coverage biomarker "
                    "precision medical testing for diagnosis, treatment, "
                    "appropriate management, or ongoing monitoring of a "
                    "recipient's disease or condition when its efficacy and "
                    "appropriateness is recognized by FDA labeling, a Medicare "
                    "national or local coverage determination, or nationally "
                    "recognized clinical practice guidelines."
                ),
                quote=(
                    "biomarker precision medical testing for the purposes of "
                    "diagnosis, treatment, or appropriate management of, or "
                    "ongoing monitoring to guide treatment decisions for, a "
                    "recipient’s disease or condition when one or more of the "
                    "following recognizes the efficacy and appropriateness of "
                    "biomarker precision medical testing"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        THERAPY: (
            StatePolicy(
                source="New York State Medicaid, Rehabilitation Services Procedure Codes & Fee Schedule (version 2027-1)",
                url="https://www.emedny.org/ProviderManuals/RehabilitationSrvcs/PDFS/Rehabilitation_Fee_Schedule.pdf",
                dated="January 2027",
                text=(
                    "New York's Medicaid fee schedule states that medically "
                    "necessary occupational, physical, and speech therapy "
                    "visits in private offices, hospital outpatient "
                    "departments, and free-standing clinics are covered. "
                    "Services must be ordered in writing by an authorized "
                    "practitioner. The schedule states no annual visit limit."
                ),
                quote=(
                    "Medically necessary occupational therapy, physical "
                    "therapy, and speech therapy visits in private "
                    "practitioners’ offices, certified hospital out-patient "
                    "departments, and diagnostic and treatment centers "
                    "(free-standing clinics) are covered."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StatePolicy(
                source="N.Y. Comp. Codes R. & Regs. tit. 18, § 505.2(l)",
                url="https://www.law.cornell.edu/regulations/new-york/18-NYCRR-505.2",
                dated="",
                text=(
                    "For adults, New York's Medicaid regulation provides that "
                    "payment is available for medically necessary hormone "
                    "therapy and/or gender reassignment surgery to treat gender "
                    "dysphoria, subject to the regulation's conditions, such as "
                    "letters from qualified professionals for surgery."
                ),
                quote=(
                    "payment is available for medically necessary hormone "
                    "therapy and/or gender reassignment surgery for the "
                    "treatment of gender dysphoria."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "OH": {
        NECESSITY: (
            StatePolicy(
                source="Ohio Admin. Code 5160-1-01(B)",
                url="https://codes.ohio.gov/ohio-administrative-code/rule-5160-1-01",
                dated="",
                text=(
                    "For adults, Ohio Medicaid defines medical necessity as "
                    "criteria of coverage for procedures, items, or services "
                    "that prevent, diagnose, evaluate, or treat an adverse "
                    "health condition and without which the person can be "
                    "expected to suffer prolonged, increased or new morbidity, "
                    "impairment of function, or dysfunction of a body organ or "
                    "part, or significant pain and discomfort. The definition "
                    "applies throughout the entire Medicaid program."
                ),
                quote=(
                    "criteria of coverage for procedures, items, or services "
                    "that prevent, diagnose, evaluate, or treat an adverse "
                    "health condition such as an illness, injury, disease or "
                    "its symptoms, emotional or behavioral dysfunction, "
                    "intellectual deficit, cognitive impairment, or "
                    "developmental disability and without which the person can "
                    "be expected to suffer prolonged, increased or new "
                    "morbidity;"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source="Ohio Admin. Code 5160-9-03(B)(1)",
                url="https://codes.ohio.gov/ohio-administrative-code/rule-5160-9-03",
                dated="",
                text=(
                    "Ohio's Medicaid pharmacy program lists drugs for the "
                    "treatment of obesity as non-covered."
                ),
                quote=(
                    "Drugs that fall into one of the following categories are "
                    "non-covered by the Ohio medicaid pharmacy program: (1) "
                    "Drugs for the treatment of obesity."
                ),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
        THERAPY: (
            StatePolicy(
                source="Ohio Admin. Code 5160-8-35",
                url="https://codes.ohio.gov/ohio-administrative-code/rule-5160-8-35",
                dated="Effective January 1, 2024",
                text=(
                    "Without prior authorization, Ohio Medicaid pays for up to "
                    "30 physical therapy visits, 30 occupational therapy "
                    "visits, and 30 speech-language pathology and audiology "
                    "visits per benefit year in a non-institutional setting. "
                    "Additional visits can be requested through prior "
                    "authorization."
                ),
                quote=(
                    "Payment for additional skilled therapy visits in a "
                    "non-institutional setting can be requested through the "
                    "prior authorization process, which is described in rule "
                    "5160-1-31 of the Administrative Code."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StatePolicy(
                source="Ohio Rev. Code § 3129.06(A)",
                url="https://codes.ohio.gov/ohio-revised-code/section-3129.06",
                dated="Effective April 24, 2024",
                text=(
                    "For minors, Ohio law excludes gender transition services "
                    "from Medicaid coverage. This section does not address "
                    "adults."
                ),
                quote=(
                    "Medical assistance provided under the medicaid program "
                    "shall not include coverage for gender transition services "
                    "for minor individuals."
                ),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
    },
    "OK": {
        NECESSITY: (
            StatePolicy(
                source="Okla. Admin. Code § 317:30-3-1(f)",
                url="https://www.law.cornell.edu/regulations/oklahoma/OAC-317-30-3-1",
                dated="",
                text=(
                    "SoonerCare services must meet medical necessity criteria, "
                    "including that they are consistent with accepted health "
                    "care practice standards for the prevention, diagnosis or "
                    "treatment of symptoms of illness, disease or disability, "
                    "are needed for reasons other than convenience, are "
                    "supported by adequate medical records, and are delivered "
                    "in the most cost-effective manner and most appropriate "
                    "setting."
                ),
                quote=(
                    "Services must be medical in nature and must be consistent "
                    "with accepted health care practice standards and "
                    "guidelines for the prevention, diagnosis or treatment of "
                    "symptoms of illness, disease or disability;"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source="Okla. Admin. Code § 317:30-5-72.1",
                url="https://www.law.cornell.edu/regulations/oklahoma/OAC-317-30-5-72.1",
                dated="",
                text=(
                    "SoonerCare does not cover drugs used primarily for the "
                    "treatment of obesity, such as appetite suppressants."
                ),
                quote=(
                    "Drugs used primarily for the treatment of obesity, such as "
                    "appetite suppressants are not covered."
                ),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StatePolicy(
                source="Okla. Stat. tit. 56, § 4003",
                url="https://www.oklegislature.gov/OK_Statutes/CompleteTitles/os56.pdf",
                dated="Effective January 1, 2024",
                text=(
                    "Oklahoma law requires the state Medicaid program to cover "
                    "biomarker testing in accordance with the requirements of "
                    "the statute. The statute also provides for a process to "
                    "request an exception to a coverage policy."
                ),
                quote=(
                    "The state Medicaid program shall cover biomarker testing "
                    "in accordance with the requirements provided by this "
                    "section."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        THERAPY: (
            StatePolicy(
                source="Okla. Admin. Code § 317:30-5-42.1(f)",
                url="https://www.law.cornell.edu/regulations/oklahoma/OAC-317-30-5-42.1",
                dated="",
                text=(
                    "Oklahoma Medicaid covers physical, occupational, and "
                    "speech therapy in an outpatient hospital-based setting, "
                    "and limits coverage to one evaluation or re-evaluation and "
                    "fifteen visits per discipline per calendar year."
                ),
                quote=(
                    "Physical, occupational, and speech therapy services are "
                    "covered when performed in an outpatient hospital-based "
                    "setting."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StatePolicy(
                source="Okla. Stat. tit. 63, § 1-800(C)",
                url="https://www.oklegislature.gov/OK_Statutes/CompleteTitles/os63.pdf",
                dated="Effective May 12, 2026",
                text=(
                    "Oklahoma law bars the state Medicaid program from covering "
                    "gender transition procedures for both minors and adults. "
                    "The statute's definition does not include behavioral "
                    "health care or treatment of complications."
                ),
                quote=(
                    "The state Medicaid program shall not reimburse or provide "
                    "coverage for any gender transition procedures, regardless "
                    "of whether the procedures are provided to a minor or an "
                    "adult."
                ),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
    },
    "OR": {
        NECESSITY: (
            StatePolicy(
                source='Or. Admin. R. 410-120-0000 (definition of "Medically Necessary")',
                url="https://oregon.public.law/rules/oar_410-120-0000",
                dated="",
                text=(
                    "Oregon Medicaid defines medically necessary as health "
                    "services and items required to address the prevention, "
                    "diagnosis, or treatment of a disease, condition, or "
                    "disorder that could result in health impairments or a "
                    "disability, or the person's ability to attain, maintain, "
                    "or regain independence in self-care, perform activities of "
                    "daily living, or improve health status. The service must "
                    "also be medically appropriate."
                ),
                quote=(
                    "Health services and items that are required to address one "
                    "or more of the following: (A) The prevention, diagnosis, "
                    "or treatment of a client or member’s disease, condition, "
                    "or disorder that could result in health impairments or a "
                    "disability; or"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source="Or. Admin. R. 410-121-0147(1)(n)",
                url="https://oregon.public.law/rules/oar_410-121-0147",
                dated="",
                text=(
                    "Oregon Medicaid's pharmaceutical services rule does not "
                    "cover drug products when prescribed for weight loss. The "
                    "rule separately requires coverage of certain drugs for "
                    "members under 21 when required by EPSDT."
                ),
                quote=("Drug products when prescribed for weight loss; and"),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
        THERAPY: (
            StatePolicy(
                source="Or. Admin. R. 410-131-0120(5)",
                url="https://oregon.public.law/rules/oar_410-131-0120",
                dated="",
                text=(
                    "Under the Oregon Health Authority's rule, occupational and "
                    "physical therapy treatments require prior authorization "
                    "after 30 visits in a calendar year."
                ),
                quote=(
                    "All other occupational and physical therapy treatments are "
                    "subject to PPR and require PA following 30 visits in a "
                    "calendar year."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StatePolicy(
                source="Or. Rev. Stat. § 414.769",
                url="https://oregon.public.law/statutes/ors_414.769",
                dated="",
                text=(
                    "For adults, Oregon law requires medical assistance, in and "
                    "out of coordinated care organizations, to include "
                    "gender-affirming treatment."
                ),
                quote=(
                    "medical assistance provided to a member of a coordinated "
                    "care organization or a medical assistance recipient who is "
                    "not enrolled in a coordinated care organization shall "
                    "include gender-affirming treatment."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "PA": {
        NECESSITY: (
            StatePolicy(
                source="55 Pa. Code § 1101.21a",
                url="https://www.pacodeandbulletin.gov/Display/pacode?file=/secure/pacode/data/055/chapter1101/s1101.21a.html&d=reduce",
                dated="April 21, 2007",
                text=(
                    "Pennsylvania's Medical Assistance statement of policy "
                    "describes a medically necessary service, item, procedure "
                    "or level of care as one that will, or is reasonably "
                    "expected to, prevent the onset of an illness, condition, "
                    "injury or disability, or reduce or ameliorate its "
                    "physical, mental or developmental effects, or that will "
                    "assist the recipient to achieve or maintain maximum "
                    "functional capacity in performing daily activities."
                ),
                quote=(
                    "Will, or is reasonably expected to, reduce or ameliorate "
                    "the physical, mental or developmental effects of an "
                    "illness, condition, injury or disability."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source='Pennsylvania DHS Medical Assistance Bulletin 01-26-37, "Coverage Change and Prior Authorization of GLP-1 Receptor Agonists" (Nov. 24, 2025)',
                url="https://www.pa.gov/content/dam/copapwp-pagov/en/dhs/documents/docs/publications/documents/forms-and-pubs-omap/mab2025112403.pdf",
                dated="November 24, 2025 (effective January 1, 2026)",
                text=(
                    "Since January 1, 2026, Pennsylvania Medical Assistance "
                    "does not cover drugs containing a GLP-1 receptor agonist "
                    "for the treatment of overweight and obesity. They remain "
                    "covered, with prior authorization, for other medically "
                    "accepted indications, except that Saxenda is no longer "
                    "covered for any indication. Obesity drugs that do not "
                    "contain a GLP-1 are still covered."
                ),
                quote=(
                    "Effective January 1, 2026, drugs containing a GLP-1 "
                    "receptor agonist will not be covered for the treatment of "
                    "overweight and obesity. Drugs containing a GLP-1 receptor "
                    "agonist will continue to be covered for all other "
                    "medically accepted indications with a prior authorization."
                ),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StatePolicy(
                source="40 P.S. § 764o(b) (Act 39 of 2024)",
                url="https://www.legis.state.pa.us/WU01/LI/LI/US/HTM/2024/0/0039..HTM",
                dated="2024 (applies beginning January 1, 2026)",
                text=(
                    "Pennsylvania law requires Medical Assistance and CHIP "
                    "managed care plans to provide coverage of biomarker "
                    "testing, subject to federal approval as necessary. The "
                    "requirement does not extend to screening, and medical "
                    "necessity still applies."
                ),
                quote=(
                    "Subject to Federal approval, as necessary, a medical "
                    "assistance or Children's Health Insurance Program managed "
                    "care plan shall provide coverage of biomarker testing."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        THERAPY: (
            StatePolicy(
                source="Pennsylvania Medicaid State Plan, Attachment 3.1A/3.1B, Page 3g, item 7d (TN 20-0017)",
                url="https://www.medicaid.gov/medicaid/spa/downloads/PA-20-0017.pdf",
                dated="effective May 12, 2023",
                text=(
                    "For therapy provided at home by a home health agency, "
                    "Pennsylvania Medicaid sets no limit during the first 28 "
                    "days for adults 21 and older. After that, adults are "
                    "limited to 15 days of home health visits, a limit that "
                    "therapy shares with nursing and aide visits, and prior "
                    "authorization is required. This page does not address "
                    "therapy in an outpatient clinic or hospital."
                ),
                quote=(
                    "For beneficiaries 21 years of age or older, there are no "
                    "limits for physical therapy, occupational therapy, or "
                    "speech pathology and audiology services for the first "
                    "twenty-eight (28) days"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StatePolicy(
                source='Pennsylvania DHS notice, "Medical Assistance Coverage of Services Related to Gender Transition," 46 Pa.B. (No. 32)',
                url="https://www.pacodeandbulletin.gov/Display/pabull?file=/secure/pabulletin/data/vol46/46-32/1364.html",
                dated="August 2016",
                text=(
                    "In 2016 the Pennsylvania Department of Human Services "
                    "announced that medically necessary services related to "
                    "gender transition that are within the scope of covered "
                    "benefits would be compensable under Medical Assistance, "
                    "and that the categorical exclusions in its regulations "
                    "would no longer be applied."
                ),
                quote=(
                    "medically necessary services related to gender transition "
                    "that are within the scope of covered benefits will be "
                    "compensable under the MA Program."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "RI": {
        NECESSITY: (
            StatePolicy(
                source="210-RICR-30-05-2, § 2.8 (Medicaid Managed Care Delivery Options)",
                url="https://rules.sos.ri.gov/Regulations/part/210-30-05-2",
                dated="effective 08/17/2025",
                text=(
                    "Rhode Island Medicaid's managed care rule defines a "
                    "medically necessary service as one required for the "
                    "prevention, diagnosis, cure, or treatment of a "
                    "health-related condition. That includes services necessary "
                    "to prevent a detrimental change in medical or mental "
                    "health status, or to attain, maintain, or regain "
                    "functional capacity. Services must be provided in the most "
                    "cost-efficient and appropriate setting and not solely for "
                    "the convenience of the member or provider."
                ),
                quote=(
                    'A "medically necessary service" means medical, surgical or '
                    "other services required for the prevention, diagnosis, "
                    "cure, or treatment of a health-related condition including "
                    "any such services that are necessary to prevent a "
                    "detrimental change in either medical or mental health "
                    "status or substance use disorder"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source="Rhode Island EOHHS, FY27 Budget Initiatives: GLP-1 Benefit Change",
                url="https://eohhs.ri.gov/initiatives/medicaid-initiatives/fy27-budget-initiatives",
                dated="coverage change effective October 1, 2026",
                text=(
                    "As of October 1, 2026, Rhode Island Medicaid does not "
                    "cover certain GLP-1 drugs when they are prescribed solely "
                    "for weight loss."
                ),
                quote=(
                    "beginning October 1, 2026, Rhode Island Medicaid will no "
                    "longer cover certain GLP-1 receptor agonists when they are "
                    "prescribed solely for weight loss."
                ),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StatePolicy(
                source='Rhode Island EOHHS Medicaid Provider Manual, Physician Coverage Guidelines, "Biomarker Testing"',
                url="https://eohhs.ri.gov/providers-partners/provider-manuals-guidelines/medicaid-provider-manual/physician/physician",
                dated="",
                text=(
                    "Rhode Island Medicaid covers biomarker testing when the "
                    "result will inform treatment or monitoring and the test is "
                    "supported by medical and scientific evidence. The request "
                    "must show a visit with the ordering physician in the last "
                    "30 days or a recommendation from a tumor board or "
                    "consulting specialist. Tests that are themselves the "
                    "subject of a clinical trial are not covered."
                ),
                quote=(
                    "Biomarker testing will be covered when the test result "
                    "will provide information that will be used formulation of "
                    "a treatment or monitoring strategy that informs a "
                    "patient's outcome and impacts the clinical decision-making "
                    "process and the efficacy test is supported by medical and "
                    "scientific evidence."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        THERAPY: (
            StatePolicy(
                source="210-RICR-30-05-2.9 (RIte Care in-plan benefits)",
                url="https://rules.sos.ri.gov/Regulations/part/210-30-05-2",
                dated="effective 08/17/2025",
                text=(
                    "Rhode Island's RIte Care managed care rule covers "
                    "physical, occupational, and speech therapy as medically "
                    "necessary. The rule does not set a visit limit for these "
                    "therapies, though a plan may require prior authorization."
                ),
                quote=(
                    "Covered as medically necessary, includes physical therapy, "
                    "occupational therapy, speech therapy, hearing therapy, "
                    "respiratory therapy and other related therapies."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StatePolicy(
                source="Rhode Island EOHHS Medicaid Provider Manual, Gender Dysphoria/Gender Nonconformity Coverage Guidelines",
                url="https://eohhs.ri.gov/providers-partners/provider-manuals-guidelines/medicaid-provider-manual/physician/prior-approval-pa",
                dated="updated effective October 13, 2026",
                text=(
                    "Rhode Island Medicaid's guidelines cover behavioral health "
                    "care, hormone therapy, related lab tests, and listed "
                    "surgical procedures for adults over 19 with gender "
                    "dysphoria. Surgery needs prior authorization. The "
                    "guidelines say that since October 13, 2026 the federal "
                    "rule at 42 C.F.R. § 441.801 governs treatment for younger "
                    "members, and it does not affect mental health services."
                ),
                quote=(
                    "Surgical procedures included in list below. "
                    "PRIOR-AUTHORIZATION IS REQUIRED FOR THESE PROCEDURES."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "SC": {
        NECESSITY: (
            StatePolicy(
                source="S.C. Code Regs. 126-425(A)(9)",
                url="https://www.scstatehouse.gov/coderegs/Chapter%20126.pdf",
                dated="amended eff. May 25, 2018",
                text=(
                    'South Carolina Medicaid defines "medically necessary" as '
                    "procedures, treatments, medications or supplies ordered by "
                    "a physician or other approved, licensed practitioner to "
                    "identify or treat an illness or injury. They must be "
                    "administered in accordance with recognized and acceptable "
                    "medical practice, in the least costly setting the "
                    "patient's condition requires, and not for the patient's "
                    "convenience. A physician's prescription alone does not "
                    "establish medical necessity."
                ),
                quote=(
                    "means procedures, treatments, medications or supplies "
                    "ordered by a physician, dentist, chiropractor, mental "
                    "health care provider, or other approved, licensed health "
                    "care practitioner to identify or treat an illness or "
                    "injury."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source="SCDHHS Pharmacy Services Provider Manual (December 1, 2026), Non-Covered Services and Definitions",
                url="https://provider.scdhhs.gov/internet/pdf/manuals/pharm/Manual.pdf",
                dated="December 1, 2026",
                text=(
                    "South Carolina Medicaid does not cover weight control "
                    "products. Its manual change log shows that GLP-1 weight "
                    "loss coverage language was removed effective January 1, "
                    "2026. SCDHHS has said Wegovy remains covered for "
                    "indications other than obesity."
                ),
                quote=(
                    "These items are considered non-covered, regardless of "
                    "circumstance: • Weight control products"
                ),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StatePolicy(
                source="SCDHHS Medicaid Bulletin MB# 24-064 (Nov. 7, 2024), Genetic Testing Policy, Codes and Fee Updates",
                url="https://scdhhs.gov/sites/dhhs/files/documents/(2024-11-7)%20Genetic%20Testing.pdf",
                dated="effective December 1, 2024",
                text=(
                    "South Carolina Healthy Connections Medicaid covers genetic "
                    "tests for full-benefit members who meet the clinical "
                    "criteria that make the test medically necessary. Each test "
                    "has its own criteria and coverage limits."
                ),
                quote=(
                    "Genetic tests are covered for full-benefit Healthy "
                    "Connections Medicaid members who meet the clinical "
                    "criteria that renders these tests medically necessary."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        THERAPY: (
            StatePolicy(
                source="SCDHHS Rehabilitative Therapy and Audiological Services Provider Manual (January 1, 2027)",
                url="https://www.scdhhs.gov/sites/dhhs/files/Rehabilitative%20Therapy%20and%20Audiological%20Services%20Provider%20Manual%2001-01-27.pdf",
                dated="January 1, 2027 edition",
                text=(
                    "South Carolina Medicaid requires prior authorization for "
                    "rehabilitative therapy treatment for members 21 and older. "
                    "Its quality improvement organization reviews requests for "
                    "medical necessity using InterQual outpatient "
                    "rehabilitation criteria. Speech, physical, and "
                    "occupational therapy count toward a combined 420 units of "
                    "15 minutes each state fiscal year."
                ),
                quote=(
                    "SCDHHS requires prior authorization for rehabilitative "
                    "therapy treatment services delivered to members 21 years "
                    "and older."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StatePolicy(
                source="S.C. Code § 44-42-350 (see also §§ 44-42-320, 44-42-340)",
                url="https://www.scstatehouse.gov/code/t44c042.php",
                dated="effective May 21, 2024",
                text=(
                    "South Carolina law bars its Medicaid program from covering "
                    "practices prohibited by the state's gender transition law, "
                    "which prohibits gender transition procedures for people "
                    "under 18. A separate section, 44-42-340, says public funds "
                    "may not be used directly or indirectly for gender "
                    "transition procedures and does not limit that to minors."
                ),
                quote=(
                    "The South Carolina Medicaid Program shall not reimburse or "
                    "provide coverage for practices prohibited under the "
                    "provisions of this chapter."
                ),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
    },
    "SD": {
        NECESSITY: (
            StatePolicy(
                source="ARSD 67:16:01:06.02",
                url="https://sdlegislature.gov/api/Rules/67:16:01:06.02.html",
                dated="effective June 6, 1991",
                text=(
                    "Under South Dakota Medicaid's rule, a covered service is "
                    "medically necessary when it is consistent with the "
                    "recipient's symptoms, diagnosis, condition, or injury; "
                    "meets generally accepted professional medical standards; "
                    "treats or responds to a qualifying condition or achieves "
                    "function consistent with community standards; is not "
                    "furnished primarily for convenience; and no other equally "
                    "effective treatment available or suitable for the "
                    "recipient is more conservative or substantially less "
                    "costly."
                ),
                quote=(
                    "There is no other equally effective course of treatment "
                    "available or suitable for the recipient requesting the "
                    "service which is more conservative or substantially less "
                    "costly."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source="South Dakota Medicaid Billing and Policy Manual, Pharmacy Services (non-covered services)",
                url="https://dss.sd.gov/docs/medicaid/providers/billingmanuals/Pharmacy/Pharmacy_Services.pdf",
                dated="updated November 2026",
                text=(
                    "South Dakota Medicaid's pharmacy manual lists agents used "
                    "for weight loss among the items it does not cover. Its "
                    "Wegovy prior authorization form covers cardiovascular risk "
                    "reduction and MASH and states that the drug is not covered "
                    "for obesity or weight management."
                ),
                quote=(
                    "Agents used for anorexia, weight loss, weight gain, hair "
                    "growth or cosmetic purposes;"
                ),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
        THERAPY: (
            StatePolicy(
                source="South Dakota Medicaid Billing and Policy Manual, Therapy Services (December 2025)",
                url="https://dss.sd.gov/docs/medicaid/providers/billingmanuals/Professional/Therapy_Services.pdf",
                dated="updated December 2025",
                text=(
                    "South Dakota Medicaid covers medically necessary "
                    "outpatient physical, occupational, and speech therapy that "
                    "is ordered by a provider and follows a written care plan. "
                    "Its therapy manual does not state a yearly visit limit. "
                    "Maintenance therapy is generally not covered, but therapy "
                    "needed to sustain function or prevent decline may be."
                ),
                quote=(
                    "Outpatient therapy services must be ordered by a "
                    "physician, physician assistant, or nurse practitioner "
                    "through a written prescription and provided by a provider "
                    "referenced in the Eligible Providers section."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StatePolicy(
                source="South Dakota Medicaid Billing and Policy Manual, Physician Services, Non-Covered Services (June 2026)",
                url="https://dss.sd.gov/docs/medicaid/providers/billingmanuals/Professional/Physician_Services.pdf",
                dated="updated June 2026",
                text=(
                    "South Dakota Medicaid's physician services manual lists "
                    "elective gender transition procedures among the services "
                    "it does not cover. The list does not separate adults from "
                    "minors."
                ),
                quote=("Elective gender transition procedures."),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
    },
    "TN": {
        NECESSITY: (
            StatePolicy(
                source="Tenn. Comp. R. & Regs. 1200-13-16-.05(1)",
                url="https://www.law.cornell.edu/regulations/tennessee/Tenn-Comp-R-Regs-1200-13-16-.05",
                dated="",
                text=(
                    "TennCare's rule, which implements Tenn. Code Ann. § "
                    "71-5-144, treats a service as medically necessary when it "
                    "is recommended by the treating licensed provider, is "
                    "required to diagnose or treat the enrollee's medical "
                    "condition, is safe and effective, is not experimental or "
                    "investigational, and is the least costly alternative that "
                    "is adequate for the enrollee's medical condition."
                ),
                quote=(
                    "(e) It must be the least costly alternative course of "
                    "diagnosis or treatment that is adequate for the enrollee's "
                    "medical condition."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source="TennCare Pharmacy Program Provider Notice, Coverage of Obesity Management Agents (08/01/25)",
                url="https://contenthub-aem.optumrx.com/content/dam/contenthub/onboarding/assets/Tenncare/Provider-Notice-Obesity-Management-Agents-08-01-25.pdf",
                dated="August 1, 2025",
                text=(
                    "Since August 1, 2025, TennCare has covered medications for "
                    "obesity management for adults age 21 and over, as well as "
                    "children per the medication label, subject to prior "
                    "authorization criteria and quantity limits. The notice "
                    "lists Wegovy and Zepbound as preferred with prior "
                    "authorization."
                ),
                quote=(
                    "Effective August 1, 2025, medications for obesity "
                    "management will be covered for both adults (ages 21 and "
                    "over) and children per medication label subject to interim "
                    "prior authorization (PA) criteria and quantity limits."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GENETIC_TESTING: (
            StatePolicy(
                source="2026 Tenn. Pub. Acts ch. 929 (HB 484), § 2 (Tenn. Code Ann. Title 71, ch. 5, pt. 1)",
                url="https://publications.tnsosfiles.com/acts/114/pub/pc0929.pdf",
                dated="plans issued, amended, or renewed on or after January 1, 2027",
                text=(
                    "Tennessee law requires TennCare health benefit plans "
                    "issued, amended, or renewed on or after January 1, 2027 to "
                    "cover medically necessary biomarker testing. Testing must "
                    "be covered for diagnosis, treatment, management, or "
                    "monitoring of a disease or condition when medical and "
                    "scientific evidence supports it, such as FDA labeling or "
                    "nationally recognized clinical practice guidelines. Prior "
                    "authorization may still be required."
                ),
                quote=(
                    "Biomarker testing must be covered for the purposes of "
                    "diagnosis, treatment, appropriate management, or ongoing "
                    "monitoring of an enrollee's disease or condition when the "
                    "test is supported by medical and scientific evidence"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        THERAPY: (
            StatePolicy(
                source="Tenn. Comp. R. & Regs. 1200-13-13-.04(1)(b)",
                url="https://publications.tnsosfiles.com/rules/1200/1200-13/1200-13-13.20260126.pdf",
                dated="January 2026 (Revised)",
                text=(
                    "For adults 21 and older, TennCare's rules cover medically "
                    "necessary physical and occupational therapy to restore, "
                    "improve, or stabilize impaired functions. Speech therapy "
                    "is covered to restore speech after a loss or impairment as "
                    "long as there is continued medical progress. The rule's "
                    "entries for these therapies do not state a visit limit."
                ),
                quote=("Covered as medically necessary, as long"),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StatePolicy(
                source="Tenn. Comp. R. & Regs. 1200-13-13-.10(3)(b)(71), (85)",
                url="https://publications.tnsosfiles.com/rules/1200/1200-13/1200-13-13.20260126.pdf",
                dated="January 2026 (Revised)",
                text=(
                    "TennCare's rules list \"sex change or transformation "
                    'surgery" and "transsexual surgery" among the services '
                    "specifically excluded from coverage. These two items name "
                    "surgery only."
                ),
                quote=("Sex change or transformation surgery"),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
    },
    "TX": {
        NECESSITY: (
            StatePolicy(
                source='1 Tex. Admin. Code § 353.2 (definition of "Medically necessary")',
                url="https://www.law.cornell.edu/regulations/texas/1-Tex-Admin-Code-SS-353-2",
                dated="",
                text=(
                    "For Texas Medicaid managed care members over age 20, "
                    "non-behavioral health services are medically necessary "
                    "when they are reasonable and necessary to prevent illness "
                    "or to treat conditions that cause suffering or pain, limit "
                    "function, threaten to cause or worsen a disability, or "
                    "endanger life, and when they also meet the rule's other "
                    "listed criteria, including consistency with recognized "
                    "practice guidelines and the member's medical need. For "
                    "members through age 20, other health care services are "
                    "medically necessary when needed to correct or ameliorate a "
                    "defect or physical or mental illness or condition."
                ),
                quote=(
                    "reasonable and necessary to prevent illnesses or medical "
                    "conditions, or provide early screening, interventions, or "
                    "treatments for conditions that cause suffering or pain, "
                    "cause physical deformity or limitations in function, "
                    "threaten to cause or worsen a disability, cause illness or "
                    "infirmity of a member, or endanger life;"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source="Texas Prior Authorization Program Clinical Criteria, Wegovy (Semaglutide)",
                url="https://paxpress-txpa.acentra.com/wegovypdg.pdf",
                dated="October 24, 2025",
                text=(
                    "Texas Medicaid's published prior authorization criteria "
                    "for Wegovy lead to approval only for adults with a "
                    "diagnosis of cardiovascular disease (age 45 or older, with "
                    "obesity or overweight) or of noncirrhotic MASH with "
                    "moderate to advanced liver fibrosis. The criteria contain "
                    "no approval path for obesity alone."
                ),
                quote=(
                    "Does the client have a diagnosis of non-cirrhotic "
                    "Metabolic Dysfunction-associated Steatohepatitis (MASH), "
                    "formerly known as nonalcoholic steatohepatitis (NASH), in "
                    "the last 730 days? [ ] Yes – Go to #6 [ ] No – Deny"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GENETIC_TESTING: (
            StatePolicy(
                source="Tex. Ins. Code §§ 1372.002-1372.003 (added by SB 989, 2023)",
                url="https://capitol.texas.gov/tlodocs/88R/billtext/html/SB00989F.htm",
                dated="effective September 1, 2023; plans delivered or renewed on or after January 1, 2024",
                text=(
                    "Texas law requires coverage of biomarker testing to guide "
                    "treatment of a disease or condition when listed medical "
                    "and scientific evidence supports the test, and it applies "
                    "to the state Medicaid program, including Medicaid managed "
                    "care. Coverage is required only when use of the test "
                    "provides clinical utility."
                ),
                quote=(
                    "a health benefit plan must provide coverage for biomarker "
                    "testing for the purpose of diagnosis, treatment, "
                    "appropriate management, or ongoing monitoring of an "
                    "enrollee's disease or condition to guide treatment when "
                    "the test is supported by the following kinds of medical "
                    "and scientific evidence:"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
            StatePolicy(
                source="Texas Medicaid Provider Procedures Manual, Radiology and Laboratory Services Handbook § 3.5 (January 2027)",
                url="https://www.tmhp.com/sites/default/files/file-library/resources/provider-manuals/tmppm/pdf-chapters/2027/2027-01-january/2_17_radiology_and_lab_srvs.pdf",
                dated="January 2027 edition",
                text=(
                    "Texas Medicaid covers BRCA mutation testing based on "
                    "National Comprehensive Cancer Network guidelines. Genetic "
                    "counseling is required before and after the test, and "
                    "testing is limited to once per lifetime."
                ),
                quote=(
                    "Coverage of BRCA mutation analysis testing, including "
                    "large rearrangement gene mutation analysis testing, are "
                    "based on the National Comprehensive Cancer Network (NCCN) "
                    "guidelines."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        THERAPY: (
            StatePolicy(
                source="Texas Medicaid Provider Procedures Manual, Physical, Occupational, and Speech Therapy Services Handbook § 6 (January 2027)",
                url="https://www.tmhp.com/sites/default/files/file-library/resources/provider-manuals/tmppm/pdf-chapters/2027/2027-01-january/2_16_pt_ot_st_srvs.pdf",
                dated="January 2027 edition",
                text=(
                    "For adults 21 and older, Texas Medicaid covers medically "
                    "necessary short-term physical, occupational, and speech "
                    "therapy for an acute condition or an acute flare of a "
                    "chronic condition. Coverage runs up to 120 days for each "
                    "such condition, or until the maximum benefit is reached if "
                    "that comes first."
                ),
                quote=(
                    "Adult therapy services are limited to a maximum of 120 "
                    "days per identified acute medical condition or acute "
                    "exacerbation of a chronic medical condition requiring "
                    "therapy or whenever the maximum benefit from therapy has "
                    "been achieved, whichever comes first."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StatePolicy(
                source="SB 14 (2023), § 3, adding Tex. Hum. Res. Code § 32.024(pp)",
                url="https://capitol.texas.gov/tlodocs/88R/billtext/html/SB00014F.htm",
                dated="effective September 1, 2023",
                text=(
                    "Texas law bars Medicaid from covering the procedures and "
                    "drugs listed in Health and Safety Code § 161.702 when they "
                    "are intended to transition a child's biological sex. The "
                    "provision is about children and does not address care for "
                    "adults."
                ),
                quote=(
                    "The medical assistance program may not provide coverage "
                    "for services prohibited by Section 161.702, Health and "
                    "Safety Code, that are intended to transition a child's "
                    "biological sex"
                ),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
    },
    "UT": {
        NECESSITY: (
            StatePolicy(
                source="Utah Admin. Code R414-1-2(18)",
                url="https://www.law.cornell.edu/regulations/utah/Utah-Admin-Code-R414-1-2",
                dated="effective 7/1/2022",
                text=(
                    "Utah Medicaid defines a medically necessary service as one "
                    "that is reasonably calculated to prevent, diagnose, or "
                    "cure conditions that endanger life, cause suffering or "
                    "pain, cause physical deformity or malfunction, or threaten "
                    "to cause a handicap, where no other equally effective "
                    "treatment available or suitable for the recipient is more "
                    "conservative or substantially less costly."
                ),
                quote=(
                    "it is reasonably calculated to prevent, diagnose, or cure "
                    "conditions in the recipient that endanger life, cause "
                    "suffering or pain, cause physical deformity or "
                    "malfunction, or threaten to cause a handicap; and"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source="Utah Admin. Code R414-60-5(11)",
                url="https://www.law.cornell.edu/regulations/utah/Utah-Admin-Code-R414-60-5",
                dated="effective 10/11/2023",
                text=(
                    "Utah Medicaid's rule states that Medicaid does not cover "
                    "drugs for weight loss. Utah Medicaid's current prior "
                    "authorization form for Wegovy and Zepbound offers only "
                    "cardiovascular risk reduction, MASH, and obstructive sleep "
                    "apnea pathways."
                ),
                quote=(
                    "Medicaid does not cover the following drugs: (a) drugs for "
                    "weight loss;"
                ),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StatePolicy(
                source="Utah Medicaid Provider Manual, Physician Services § 8-11.9.2 (July 2026)",
                url="https://medicaid-documents.dhhs.utah.gov/Documents/manuals/pdfs/Medicaid%20Provider%20Manuals/Physician%20Services/Physician%20Services%20Manual/PhysicianServices.pdf",
                dated="updated July 2026",
                text=(
                    "Utah Medicaid decides coverage of genetic testing using "
                    "evidence-based criteria. The test must be medically "
                    "necessary and ordered by an enrolled provider, and some "
                    "tests need prior authorization."
                ),
                quote=(
                    "Coverage of genetic testing by Medicaid is determined by "
                    "using evidence-based criteria and may require review by a "
                    "Medicaid consultant."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        THERAPY: (
            StatePolicy(
                source="Utah Medicaid Member Guide 2026",
                url="https://medicaid-documents.dhhs.utah.gov/Documents/pdfs/MemberGuide2025.pdf",
                dated="2026",
                text=(
                    "Utah's Medicaid member guide says health plans cover "
                    "physical and occupational therapy, and that there may be "
                    "limits on the number of visits. It says speech and hearing "
                    "services are for pregnant members and members eligible for "
                    "EPSDT benefits."
                ),
                quote=(
                    "Your health plan and integrated health plan cover physical "
                    "therapy (PT) and occupational therapy (OT). There may be "
                    "limits on the number of PT or OT visits you can have."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StatePolicy(
                source="Utah Medicaid Provider Manual, Physician Services § 8-20 (July 2026)",
                url="https://medicaid-documents.dhhs.utah.gov/Documents/manuals/pdfs/Medicaid%20Provider%20Manuals/Physician%20Services/Physician%20Services%20Manual/PhysicianServices.pdf",
                dated="updated July 2026",
                text=(
                    "Utah Medicaid covers gender dysphoria treatment that is "
                    "medically necessary and meets its criteria. Members 18 or "
                    "older may receive surgery when they meet conditions such "
                    "as 12 months of hormone therapy, unless contraindicated. "
                    "Members under 18 may not receive surgery."
                ),
                quote=(
                    "Gender dysphoria treatment is a covered service when it "
                    "meets the medically necessary service criteria defined in "
                    "Utah Administrative Rule "
                    "R414-1-2(18).Definitions.Medically Necessary Service and "
                    "when it meets the criteria below."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "VA": {
        NECESSITY: (
            StatePolicy(
                source="12VAC30-130-600",
                url="https://law.lis.virginia.gov/admincode/title12/agency30/chapter130/section600/",
                dated="amended eff. February 11, 2026",
                text=(
                    "Virginia's Medicaid regulations define medical necessity "
                    "as an item or service provided for the diagnosis or "
                    "treatment of a patient's condition consistent with "
                    "community standards of medical practice and in accordance "
                    "with Medicaid policy."
                ),
                quote=(
                    '"Medical necessity" means an item or service provided for '
                    "the diagnosis or treatment of a patient's condition "
                    "consistent with community standards of medical practice "
                    "and in accordance with Medicaid policy."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source="Virginia DMAS Service Authorization Form, Weight-Loss Management (revised 12/01/2026)",
                url="https://www.virginiamedicaidpharmacyservices.com/provider/external/medicaid/vamps/doc/en-us/VAMPS_SAform_Weight_Loss_Management.pdf",
                dated="Revised 12/01/2026",
                text=(
                    "Virginia Medicaid covers GLP-1 drugs for weight loss with "
                    "service authorization. The current form requires a BMI "
                    "over 40, or over 37 with dyslipidemia, hypertension, or "
                    "type 2 diabetes, and a failed trial of (or intolerance to) "
                    "non-GLP-1 weight-loss medication, along with its other "
                    "listed criteria."
                ),
                quote=(
                    "BMI > 40 kg/m2 if no applicable risk factors; OR BMI > 37 "
                    "kg/m2 with one or more of the following risk factors: "
                    "dyslipidemia, hypertension, or type 2 diabetes; AND Member "
                    "has tried and failed one of the non-GLP1 weight-loss "
                    "medications*;"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        THERAPY: (
            StatePolicy(
                source="12VAC30-50-200(C)",
                url="https://law.lis.virginia.gov/admincode/title12/agency30/chapter50/section200/",
                dated="",
                text=(
                    "Virginia Medicaid allows up to five visits a year for each "
                    "of physical, occupational, and speech therapy without "
                    "service authorization. When a person needs more, the "
                    "provider must request authorization and show medical "
                    "necessity, and the decision is based on individual need."
                ),
                quote=(
                    "In situations when individuals require more than the "
                    "initial five visits, providers shall submit to either DMAS "
                    "or the service authorization contractor requests for "
                    "service authorization and the required demonstration of "
                    "medical necessity for such individuals."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StatePolicy(
                source="DMAS Practitioner Manual, Gender Dysphoria Supplement",
                url="https://vamedicaid.dmas.virginia.gov/sites/default/files/2023-07/Gender%20Dysphoria%20Supplement_12.8.21_Final.pdf",
                dated="December 8, 2021",
                text=(
                    "Virginia Medicaid's Gender Dysphoria Supplement says "
                    "surgical treatment for gender dysphoria, including "
                    "transmasculine and transfeminine procedures, is covered "
                    "for members 18 or older who meet its criteria. It also "
                    "covers hormone therapy for adults when its criteria are "
                    "met."
                ),
                quote=(
                    "Surgical treatment for gender dysphoria, including "
                    "transmasculine and transfeminine procedures, will be "
                    "covered as specified below."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "VT": {
        NECESSITY: (
            StatePolicy(
                source="Vermont Health Care Administrative Rule (HCAR) 4.101.1(c)",
                url="https://humanservices.vermont.gov/sites/ahsnew/files/documents/HCAR-Combined-Rules-Web-Version-8.15.24.pdf",
                dated="rule effective 07/01/20",
                text=(
                    'Vermont Medicaid defines "medically necessary" as health '
                    "care services that are appropriate in type, amount, "
                    "frequency, level, setting, and duration to the "
                    "beneficiary's diagnosis or health condition and that help "
                    "restore or maintain health, or prevent deterioration or "
                    "palliate the condition. The service must also be the least "
                    "costly appropriate service available, not solely for the "
                    "convenience of a caregiver or provider, and supported by "
                    "the medical records."
                ),
                quote=(
                    "health care services, including diagnostic testing, "
                    "preventive services, and aftercare, that are appropriate, "
                    "in terms of type, amount, frequency, level, setting, and "
                    "duration, to the beneficiary's diagnosis or health "
                    "condition, and that:"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source="Vermont Preferred Drug List and Drugs Requiring Prior Authorization (updated 1/1/2027)",
                url="https://dvha.vermont.gov/sites/dvha/files/documents/Vermont-PDL-20270101.pdf",
                dated="1/1/2027",
                text=(
                    "Vermont Medicaid excludes drugs used for weight loss from "
                    "its pharmacy coverage."
                ),
                quote=(
                    "Drugs used for weight loss, drugs used to promote "
                    "fertility, and drugs used for cosmetic purposes or hair "
                    "growth are excluded from coverage under the Vermont "
                    "Medicaid Pharmacy program."
                ),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StatePolicy(
                source="DVHA Clinical Criteria, Genetic Testing for Hereditary Breast and Ovarian Cancer",
                url="https://dvha.vermont.gov/sites/dvha/files/documents/Hereditary%20Breast%20and%20Ovarian%20Cancer%20criteria%20for%20web.pdf",
                dated="last reviewed February 22, 2024",
                text=(
                    "Vermont Medicaid covers testing for breast and ovarian "
                    "cancer susceptibility genes in line with NCCN testing "
                    "criteria. This policy is limited to hereditary breast and "
                    "ovarian cancer testing."
                ),
                quote=(
                    "DVHA covers testing for breast and/or ovarian cancer "
                    "susceptibility genes in alignment with NCCN testing "
                    "criteria for high-penetrance breast and ovarian cancer "
                    "susceptibility genes."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        THERAPY: (
            StatePolicy(
                source="DVHA Request for Prior Authorization for Rehabilitation Therapy Services",
                url="https://dvha.vermont.gov/sites/dvha/files/documents/RequestForPAForRehabTherapyServices.pdf",
                dated="effective January 1, 2025",
                text=(
                    "Since January 1, 2025, Vermont Medicaid has allowed adults "
                    "60 combined outpatient physical, occupational, and speech "
                    "therapy visits per calendar year before prior "
                    "authorization is required. Visits beyond 60 need prior "
                    "authorization."
                ),
                quote=(
                    "For adult members, the threshold for combined outpatient "
                    "PT/OT/ST services per calender year will increase from 30 "
                    "to 60 visits per calendar year before prior authorization "
                    "is required."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StatePolicy(
                source="Vermont Health Care Administrative Rule 4.238",
                url="https://humanservices.vermont.gov/sites/ahsnew/files/documents/HCAR-Combined-Rules-Web-Version-8.15.24.pdf",
                dated="effective November 1, 2019",
                text=(
                    "Vermont Medicaid covers listed gender affirmation "
                    "surgeries for the treatment of gender dysphoria when the "
                    "rule's conditions are met. Prior authorization is required "
                    "for all of them."
                ),
                quote=(
                    "Coverage is available, as specified below, for gender "
                    "affirmation surgeries for the treatment of gender "
                    "dysphoria."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "WA": {
        NECESSITY: (
            StatePolicy(
                source="WAC 182-500-0070",
                url="https://app.leg.wa.gov/wac/default.aspx?cite=182-500-0070",
                dated="effective 7/1/2019",
                text=(
                    'Washington Apple Health defines "medically necessary" as a '
                    "requested service reasonably calculated to prevent, "
                    "diagnose, correct, cure, alleviate or prevent worsening of "
                    "conditions that endanger life, cause suffering or pain, "
                    "result in illness or infirmity, threaten to cause or "
                    "aggravate a handicap, or cause physical deformity or "
                    "malfunction. There must be no other equally effective, "
                    "more conservative or substantially less costly treatment "
                    "available or suitable for the client."
                ),
                quote=(
                    "There is no other equally effective, more conservative or "
                    "substantially less costly course of treatment available or "
                    "suitable for the client requesting the service."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source="WAC 182-530-2100(1)(b)(i)",
                url="https://app.leg.wa.gov/wac/default.aspx?cite=182-530-2100",
                dated="",
                text=(
                    "Washington Apple Health does not cover a drug prescribed "
                    "for weight loss. Under the Health Care Authority's Wegovy "
                    "policy, effective February 1, 2026, Wegovy is not covered "
                    "for weight loss but may be authorized for other listed "
                    "indications."
                ),
                quote=("(b) A drug prescribed: (i) For weight loss or gain;"),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StatePolicy(
                source='Washington HCA Physician-Related Services Billing Guide, "BRCA genetic testing" (July 1, 2026)',
                url="https://www.hca.wa.gov/assets/billers-and-providers/physician-related-services-bg-20260701.pdf",
                dated="July 1, 2026 edition",
                text=(
                    "Washington Apple Health treats breast and ovarian (BRCA) "
                    "genetic testing as medically necessary when the client "
                    "meets listed personal or family history criteria. In "
                    "fee-for-service, a client who does not meet those criteria "
                    "can still be considered through prior authorization."
                ),
                quote=(
                    "HCA considers breast and ovarian genetic testing to be "
                    "medically necessary when the client meets one of the "
                    "following:"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        THERAPY: (
            StatePolicy(
                source="WAC 182-545-200",
                url="https://app.leg.wa.gov/wac/default.aspx?cite=182-545-200",
                dated="amended effective September 5, 2026",
                text=(
                    "For adults 21 and older, Washington Apple Health covers, "
                    "without authorization, 24 units each of physical and "
                    "occupational therapy (about six hours each) and six units "
                    "of speech therapy (about six hours) per year. Listed "
                    "diagnoses can qualify for the same amount again through "
                    "expedited prior authorization. For more, a provider may "
                    "submit a limitation extension request under WAC "
                    "182-501-0169."
                ),
                quote=(
                    "For clients age 21 and older, the agency covers a limited "
                    "outpatient rehabilitation benefit."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StatePolicy(
                source="WAC 182-531-1675",
                url="https://app.leg.wa.gov/wac/default.aspx?cite=182-531-1675",
                dated="amended effective November 21, 2025",
                text=(
                    "Washington Apple Health covers listed services to treat "
                    "gender dysphoria, also called gender incongruence. Surgery "
                    "needs prior authorization, or expedited prior "
                    "authorization for some procedures."
                ),
                quote=(
                    "The medicaid agency covers the services listed in (b) of "
                    "this subsection to treat gender dysphoria (also referred "
                    "to as gender incongruence) under WAC 182-501-0050 and "
                    "182-531-0100."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
            StatePolicy(
                source="Washington HCA provider bulletin, Billing and prior authorization changes for gender-affirming care for minors",
                url="https://content.govdelivery.com/accounts/WAHCA/bulletins/42f480d",
                dated="effective October 13, 2026",
                text=(
                    "For clients 18 and younger, Washington's Health Care "
                    "Authority says it covers gender-affirming procedures and "
                    "drugs through fee-for-service, after a federal change "
                    "barred federal Medicaid funding for certain of this care "
                    "from October 13, 2026."
                ),
                quote=(
                    "The Health Care Authority (HCA) will cover "
                    "gender-affirming procedures and drugs for Apple Health "
                    "(Medicaid) clients age 18 and younger through "
                    "fee-for-service."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "WI": {
        NECESSITY: (
            StatePolicy(
                source="Wis. Admin. Code § DHS 101.03(96m)",
                url="https://www.law.cornell.edu/regulations/wisconsin/Wis-Admin-Code-SS-DHS-101-03",
                dated="",
                text=(
                    'Wisconsin Medicaid defines "medically necessary" as a '
                    "covered service that is required to prevent, identify or "
                    "treat a recipient's illness, injury or disability and that "
                    "meets nine listed standards. Those standards include "
                    "consistency with the recipient's symptoms or treatment, "
                    "proven medical value, cost-effectiveness compared with a "
                    "reasonably accessible medically necessary alternative, and "
                    "being the most appropriate level of service that can "
                    "safely and effectively be provided."
                ),
                quote=(
                    "(a) Required to prevent, identify or treat a recipient's "
                    "illness, injury or disability; and (b) Meets the following "
                    "standards:"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source="ForwardHealth Update No. 2026-15 (June 2026)",
                url="https://www.forwardhealth.wi.gov/kw/pdf/2026-15.pdf",
                dated="effective July 1, 2026",
                text=(
                    "Since July 1, 2026, Wisconsin Medicaid and BadgerCare Plus "
                    "have covered weight management agents with prior "
                    "authorization, with Zepbound and Foundayo as the preferred "
                    "drugs. Saxenda and several older anti-obesity drugs are no "
                    "longer covered. For reducing excess body weight, Wegovy is "
                    "covered only for pediatric patients age 12 and older with "
                    "obesity."
                ),
                quote=(
                    "Effective July 1, 2026, ForwardHealth will add weight "
                    "management agents as a new drug class to the PDL."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        THERAPY: (
            StatePolicy(
                source="Wis. Admin. Code §§ DHS 107.16(2), 107.17(2), 107.18(2)",
                url="https://www.law.cornell.edu/regulations/wisconsin/Wis-Admin-Code-SS-DHS-107-16",
                dated="",
                text=(
                    "Wisconsin Medicaid requires prior authorization for "
                    "physical, occupational, or speech therapy beyond 35 "
                    "treatment days per spell of illness. This is a threshold "
                    "for prior authorization and not a cap on coverage."
                ),
                quote=(
                    "Prior authorization is required under this subsection for "
                    "physical therapy services provided to an MA recipient in "
                    "excess of 35 treatment days per spell of illness"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StatePolicy(
                source="ForwardHealth Updates No. 2019-20 and No. 2020-17 (Flack v. Wis. Dep't of Health Servs., No. 18-cv-309-wmc (W.D. Wis. Oct. 31, 2019))",
                url="https://www.forwardhealth.wi.gov/kw/pdf/2019-20.pdf",
                dated="injunction signed October 31, 2019",
                text=(
                    "A federal court permanently blocked Wisconsin Medicaid's "
                    'rule excluding "transsexual surgery" and related hormone '
                    "therapy. ForwardHealth then told providers that services "
                    "once excluded under that rule are allowable with approved "
                    "prior authorization, reviewed case by case. The old "
                    "exclusion still appears in Wis. Admin. Code § DHS "
                    "107.03(23)-(24)."
                ),
                quote=(
                    "Services previously considered noncovered under these "
                    "exclusions are currently allowable under ForwardHealth "
                    "with an approved prior authorization (PA) request."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
    },
    "WV": {
        NECESSITY: (
            StatePolicy(
                source='West Virginia BMS Provider Manual, Chapter 200 (Definitions and Acronyms), "Medically Necessary Services"',
                url="https://bms.wv.gov/media/32616/download?inline",
                dated="effective 11/1/2016",
                text=(
                    "West Virginia Medicaid defines medically necessary "
                    "services as services and supplies that are appropriate and "
                    "necessary for the symptoms, diagnosis, or treatment of an "
                    "illness. They must be within the standards of good "
                    "practice, not for the convenience of the plan, member, "
                    "caregiver, or provider, and the most efficient and cost "
                    "effective way to meet the member's need."
                ),
                quote=(
                    "Services and supplies that are appropriate and necessary "
                    "for the symptoms, diagnosis, or treatment of an illness. "
                    "They are provided for the diagnosis or direct care of an "
                    "illness within the standards of good practice and not for "
                    "the convenience of the plan, member, caregiver, or "
                    "provider."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source="West Virginia BMS Office of Pharmacy Services, Prior Authorization Criteria, Wegovy (semaglutide)",
                url="https://bms.wv.gov/media/40897/download",
                dated="effective 1/01/2026",
                text=(
                    "West Virginia Medicaid treats agents used for weight loss "
                    "as typically a benefit exclusion. It considers Wegovy only "
                    "for secondary prevention of a cardiovascular event or a "
                    "diagnosis of MASH."
                ),
                quote=(
                    "Agents used for the purpose of weight loss are typically a "
                    "benefit exclusion. Coverage of Wegovy will only be "
                    "considered for the secondary prevention of a "
                    "cardiovascular event and/or a diagnosis of MASH."
                ),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StatePolicy(
                source="West Virginia BMS Provider Manual, Policy 529.1, § 529.1.4 Genetic Testing",
                url="https://bms.wv.gov/media/40947/download?inline",
                dated="effective April 1, 2023",
                text=(
                    "West Virginia Medicaid considers genetic testing when all "
                    "of its listed criteria are met. They include clinical "
                    "features or a high risk of inheriting the mutation, strong "
                    "published evidence that the result will directly affect "
                    "medical management, and prior authorization where it "
                    "applies."
                ),
                quote=(
                    "West Virginia Medicaid considers providing genetic testing "
                    "when all of the following criteria are met:"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        THERAPY: (
            StatePolicy(
                source="West Virginia BMS Provider Manual, Chapter 515 Occupational Therapy and Physical Therapy",
                url="https://bms.wv.gov/media/40030/download?inline",
                dated="effective September 1, 2024",
                text=(
                    "West Virginia Medicaid allows a combined 20 visits per "
                    "event for physical therapy, occupational therapy, and "
                    "certain other treatments, and requires prior authorization "
                    "beyond that. The therapist must send added clinical "
                    "documentation to show that more visits are medically "
                    "necessary. Members in the Alternative Benefits Plan have a "
                    "maximum of 30 combined PT and OT visits per calendar year."
                ),
                quote=(
                    "All services beyond the initial 20 treatments require "
                    "prior authorization."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
            StatePolicy(
                source="West Virginia BMS Provider Manual, Chapter 530, § 530.1.3 Speech-Language Therapy",
                url="https://bms.wv.gov/media/40949/download?inline",
                dated="revised May 1, 2025",
                text=(
                    "For members 21 and older, West Virginia Medicaid limits "
                    "speech-language therapy to one evaluation for medical or "
                    "surgical conditions such as stroke, traumatic brain "
                    "injury, or ALS. Speech therapy beyond the first evaluation "
                    "needs prior authorization."
                ),
                quote=(
                    "Speech language therapy requires prior authorization "
                    "beyond the initial evaluation."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StatePolicy(
                source="West Virginia BMS Provider Manual, Policy 519.16 Surgical Services, § 519.16.3",
                url="https://bms.wv.gov/media/41549/download?inline",
                dated="effective September 24, 2026",
                text=(
                    "West Virginia Medicaid's surgical services policy lists "
                    "gender affirmation or reassignment among the procedures it "
                    "does not cover. That item is in the surgery policy, which "
                    "does not address hormone therapy or mental health care."
                ),
                quote=("Gender affirmation or reassignment"),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
    },
    "WY": {
        NECESSITY: (
            StatePolicy(
                source='Wyoming Medicaid Rules, ch. 1 (048-1 Wyo. Code R. §§ 1-3), definition of "Medical necessity"',
                url="https://www.law.cornell.edu/regulations/wyoming/agency-048/subagency-0037/chapter-1/048-1-Wyo-Code-R-SSSS-1-3",
                dated="",
                text=(
                    "Wyoming Medicaid's rule defines medical necessity as a "
                    "determination that a health service is required to "
                    "diagnose, treat, cure or prevent an illness, injury or "
                    "disease, to relieve pain or to improve and preserve health "
                    "and be essential to life. The service must be consistent "
                    "with the diagnosis and treatment of the condition, accord "
                    "with good medical practice, not be for convenience, and be "
                    "performed in the most cost effective and appropriate "
                    "setting the condition requires."
                ),
                quote=(
                    "A determination that a health service is required to "
                    "diagnose, treat, cure or prevent an illness, injury or "
                    "disease which has been diagnosed or is reasonably "
                    "suspected to relieve pain or to improve and preserve "
                    "health and be essential to life."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StatePolicy(
                source="Wyoming Medicaid Pharmacy Services Manual, Revision 28 (October 19, 2026), Legend Drug Exclusions",
                url="https://www.wymedicaid.org/content/dam/ffs-medicare/wy/wy-provider-manual-100126.pdf",
                dated="October 19, 2026",
                text=(
                    "Wyoming Medicaid's pharmacy manual excludes anorexiant "
                    "products under all Medicaid plans. Its criteria effective "
                    "January 1, 2027 provide for Wegovy for clients with "
                    "cardiovascular disease and Zepbound for obstructive sleep "
                    "apnea."
                ),
                quote=(
                    "LEGEND DRUG EXCLUSIONS (ALL MEDICAID PLANS) ● Anorexiant "
                    "products"
                ),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StatePolicy(
                source="Wyoming Medicaid CMS-1500 Provider Manual § 22.3.1 (October 1, 2026)",
                url="https://wyomingmedicaid.com/portal/References/latestproviderfiles/BMS_Acentra%20Health_CMS-1500%20Provider%20Manual_N_2026.10.01_v20.0.pdf",
                dated="October 1, 2026 edition",
                text=(
                    "Wyoming Medicaid covers BRCA testing for members 18 or "
                    "older who meet its history criteria, such as a personal or "
                    "family history of breast cancer or a history of ovarian "
                    "cancer. A genetic counseling visit before or after the "
                    "test must be documented, and prior authorization is "
                    "required."
                ),
                quote=(
                    "Medicaid covers BRCA testing when the following criteria "
                    "are met:"
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        THERAPY: (
            StatePolicy(
                source="048-26 Wyo. Code R. §§ 26-21, 26-22, 26-25",
                url="https://www.law.cornell.edu/regulations/wyoming/048-26-Wyo-Code-R-SS-26-22",
                dated="",
                text=(
                    "Wyoming Medicaid limits physical therapy to 20 visits, "
                    "occupational therapy to 20 visits, and speech therapy to "
                    "30 visits per calendar year unless more are pre-approved. "
                    "Habilitative therapy is not covered for clients 21 or "
                    "older."
                ),
                quote=(
                    "Unless pre-approved, Medicaid reimbursement for client "
                    "physical therapy visits shall be limited to a total of "
                    "twenty (20) visits per calendar year."
                ),
                checked=datetime.date(2027, 1, 2),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StatePolicy(
                source="048-26 Wyo. Code R. § 26-5(a)(xix)-(xx); Wyoming Medicaid CMS-1500 Provider Manual § 24.9 (October 1, 2026)",
                url="https://wyomingmedicaid.com/portal/References/latestproviderfiles/BMS_Acentra%20Health_CMS-1500%20Provider%20Manual_N_2026.10.01_v20.0.pdf",
                dated="rule amended effective January 18, 2025; manual October 1, 2026",
                text=(
                    "Wyoming Medicaid does not cover gender transition or "
                    "reassignment procedures at any age. It also does not cover "
                    "puberty blockers or hormone therapy for gender dysphoria "
                    "for minors. The rule's hormone exclusion applies to people "
                    "under 18."
                ),
                quote=(
                    "Wyoming Medicaid does not cover gender transition or "
                    "reassignment procedures for clients regardless of age or "
                    "diagnosis."
                ),
                checked=datetime.date(2027, 1, 2),
                excludes=True,
            ),
        ),
    },
}
