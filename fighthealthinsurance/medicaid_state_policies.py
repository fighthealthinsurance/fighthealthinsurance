"""What each state's Medicaid program says about its own coverage.

Entries per state and topic, each read at the state's own source (or a mirror of
its code) in January 2027. ``service_coverage`` puts the patient's own state's
entries in the appeal prompt. A state or topic missing here could not be
verified: leave it out rather than guess, and the prompt then tells the model to
ask for the policy instead of describing it.

These policies change, weight-loss drug coverage above all. Recheck ``url``
before relying on an old entry.
"""

from dataclasses import dataclass

NECESSITY = "necessity"
WEIGHT_LOSS_DRUGS = "weight_loss_drugs"
GENETIC_TESTING = "genetic_testing"
THERAPY = "therapy"
GENDER_AFFIRMING_CARE = "gender_affirming_care"


@dataclass(frozen=True)
class StateMedicaidPolicy:
    source: str  # as a letter should name it
    url: str  # for checking; never rendered
    dated: str  # the effective or revision date the source shows, or ""
    text: str  # a letter can use this unless it is an exclusion
    # True when the state says it does not cover the service. The model then
    # knows, and the letter does not volunteer it.
    excludes: bool = False


STATE_MEDICAID_POLICIES: dict[str, dict[str, tuple[StateMedicaidPolicy, ...]]] = {
    "AK": {
        NECESSITY: (
            StateMedicaidPolicy(
                source="7 AAC 105.100(5)",
                url="https://www.law.cornell.edu/regulations/alaska/7-AAC-105.100",
                dated="",
                text=(
                    "Alaska Medicaid pays for a service that is medically "
                    "necessary under the criteria in its Medicaid regulations "
                    "or under the standards of practice that apply to the "
                    "provider."
                ),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StateMedicaidPolicy(
                source="7 AAC 120.112(1)",
                url="https://www.law.cornell.edu/regulations/alaska/7-AAC-120.112",
                dated="",
                text=(
                    "Alaska Medicaid's regulation says the department will not "
                    "pay for a drug used to treat obesity."
                ),
                excludes=True,
            ),
        ),
        THERAPY: (
            StateMedicaidPolicy(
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
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StateMedicaidPolicy(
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
            ),
        ),
    },
    "AL": {
        NECESSITY: (
            StateMedicaidPolicy(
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
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StateMedicaidPolicy(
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
                excludes=True,
            ),
        ),
        THERAPY: (
            StateMedicaidPolicy(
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
            ),
        ),
    },
    "AR": {
        NECESSITY: (
            StateMedicaidPolicy(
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
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StateMedicaidPolicy(
                source="Arkansas Medicaid Pharmacy Program Provider Memorandum (May 13, 2026)",
                url="https://humanservices.arkansas.gov/wp-content/uploads/PharmMemo-5-13-26.pdf",
                dated="May 13, 2026",
                text=(
                    "Arkansas Medicaid does not cover medications for weight "
                    "loss. It has prior authorization criteria for Wegovy for "
                    "reducing the risk of major cardiovascular events."
                ),
                excludes=True,
            ),
        ),
        THERAPY: (
            StateMedicaidPolicy(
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
            ),
        ),
    },
    "AZ": {
        NECESSITY: (
            StateMedicaidPolicy(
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
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StateMedicaidPolicy(
                source="AHCCCS Medical Policy Manual, Policy 310-V",
                url="https://www.azahcccs.gov/shared/Downloads/MedicalPolicyManual/300/310-V.pdf",
                dated="",
                text=(
                    "Arizona's Medicaid program (AHCCCS) lists medications used "
                    "for weight loss treatment among the drugs it does not "
                    "cover."
                ),
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StateMedicaidPolicy(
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
            ),
        ),
        THERAPY: (
            StateMedicaidPolicy(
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
            ),
        ),
    },
    "CA": {
        NECESSITY: (
            StateMedicaidPolicy(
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
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StateMedicaidPolicy(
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
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StateMedicaidPolicy(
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
            ),
        ),
        THERAPY: (
            StateMedicaidPolicy(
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
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StateMedicaidPolicy(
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
            ),
        ),
    },
    "CO": {
        NECESSITY: (
            StateMedicaidPolicy(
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
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StateMedicaidPolicy(
                source="Health First Colorado Appendix P, Prior Authorization Procedures and Criteria (October 1, 2026)",
                url="https://hcpf.colorado.gov/sites/g/files/lrnvjt4251/files/Appendix%20P%2010.01.26%20V2.pdf",
                dated="October 1, 2026",
                text=(
                    "Health First Colorado (Medicaid) does not cover "
                    "medications prescribed for weight loss."
                ),
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StateMedicaidPolicy(
                source="Health First Colorado Laboratory Services Billing Manual (citing 10 CCR 2505-10, § 8.731)",
                url="https://hcpf.colorado.gov/laboratory-billing",
                dated="",
                text=(
                    "Health First Colorado covers BRCA1 and BRCA2 genetic "
                    "testing for members over 18 who have a positive BRCA "
                    "screening. The screening must be done before the genetic "
                    "test. This policy addresses BRCA testing only."
                ),
            ),
        ),
        THERAPY: (
            StateMedicaidPolicy(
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
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StateMedicaidPolicy(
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
            ),
        ),
    },
    "CT": {
        NECESSITY: (
            StateMedicaidPolicy(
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
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StateMedicaidPolicy(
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
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StateMedicaidPolicy(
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
            ),
        ),
        THERAPY: (
            StateMedicaidPolicy(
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
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StateMedicaidPolicy(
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
            ),
        ),
    },
    "DC": {
        WEIGHT_LOSS_DRUGS: (
            StateMedicaidPolicy(
                source="District of Columbia DHCF Preferred Drug List (effective December 17, 2026)",
                url="https://dc.fhsc.com/downloads/providers/dcrx_pdl_listing.pdf",
                dated="December 17, 2026",
                text=(
                    "The District of Columbia's Medicaid fee-for-service "
                    "pharmacy program lists anti-obesity drugs as an excluded "
                    "drug class."
                ),
                excludes=True,
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StateMedicaidPolicy(
                source='DHCF policy statement, "Non-Discrimination in the District’s State Medicaid Program Based on Gender Identity or Expression"',
                url="https://dhcf.dc.gov/sites/default/files/dc/sites/dhcf/publication/attachments/NON-DISCRIMINATION%20IN%20THE%20DISTRICT%E2%80%99S%20STATE%20MEDICAID%20PROGRAM%20BASED%20ON%20GENDER%20IDENTITY%20OR%20EXPRESSION.pdf",
                dated="",
                text=(
                    "The District of Columbia's Medicaid agency has stated that "
                    "treatments and services related to gender dysphoria are "
                    "covered by Medicaid when they are determined to be "
                    "medically necessary."
                ),
            ),
        ),
    },
    "DE": {
        NECESSITY: (
            StateMedicaidPolicy(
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
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StateMedicaidPolicy(
                source="2027 Delaware Medicaid Preferred Drug List, Obesity Treatment Agents (effective January 4, 2027)",
                url="https://medicaidpublications.dhss.delaware.gov/docs/DesktopModules/Bring2mind/DMX/API/Entries/Download?Command=Core_Download&language=en-US&PortalId=0&TabId=94&EntryId=940",
                dated="January 4, 2027",
                text=(
                    "Delaware Medicaid covers obesity treatment drugs with "
                    "prior authorization. Its 2027 preferred drug list names "
                    "Wegovy, Zepbound, Foundayo, and Contrave as preferred, and "
                    "clinical criteria apply to the whole class."
                ),
            ),
        ),
        THERAPY: (
            StateMedicaidPolicy(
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
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StateMedicaidPolicy(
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
            ),
        ),
    },
    "FL": {
        NECESSITY: (
            StateMedicaidPolicy(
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
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StateMedicaidPolicy(
                source="Florida Medicaid Prescribed Drugs Services Coverage Policy § 5.2 (incorporated by Fla. Admin. Code R. 59G-4.250)",
                url="https://ahca.myflorida.com/content/download/5957/file/59G-4.250_Prescribed_Drug_Coverage_Policy.pdf",
                dated="December 2017",
                text=(
                    "Florida Medicaid's prescribed drugs policy lists weight "
                    "control medications among the items it does not cover."
                ),
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StateMedicaidPolicy(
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
            ),
        ),
        THERAPY: (
            StateMedicaidPolicy(
                source="Florida Medicaid Physical Therapy Services Coverage Policy § 4.2 (incorporated by Fla. Admin. Code R. 59G-4.320)",
                url="https://ahca.myflorida.com/content/download/7043/file/59G_4-320_Physical_Therapy_Services.pdf",
                dated="October 2016",
                text=(
                    "Florida Medicaid's physical therapy policy lists "
                    "wheelchair evaluations for all recipients, but lists "
                    "ongoing therapy treatment units only for recipients under "
                    "21."
                ),
            ),
        ),
    },
    "GA": {
        NECESSITY: (
            StateMedicaidPolicy(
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
            ),
        ),
        THERAPY: (
            StateMedicaidPolicy(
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
            ),
        ),
    },
    "HI": {
        NECESSITY: (
            StateMedicaidPolicy(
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
            ),
        ),
    },
    "IA": {
        NECESSITY: (
            StateMedicaidPolicy(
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
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StateMedicaidPolicy(
                source="Iowa Admin. Code r. 441-78.2",
                url="https://www.legis.iowa.gov/docs/iac/rule/05-27-2026.441.78.2.pdf",
                dated="IAC 5/27/2026",
                text=(
                    "Iowa Medicaid's prescription drug rule excludes drugs used "
                    "for anorexia, weight gain, or weight loss."
                ),
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StateMedicaidPolicy(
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
            ),
        ),
        THERAPY: (
            StateMedicaidPolicy(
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
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StateMedicaidPolicy(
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
                excludes=True,
            ),
        ),
    },
    "ID": {
        NECESSITY: (
            StateMedicaidPolicy(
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
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StateMedicaidPolicy(
                source="IDAPA 16.03.26.212.05(b)",
                url="https://adminrules.idaho.gov/rules/current/16/160326.pdf",
                dated="July 1, 2026",
                text=(
                    "Idaho Medicaid's rule excludes drugs when they are used "
                    "for the treatment of obesity."
                ),
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StateMedicaidPolicy(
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
            ),
        ),
        THERAPY: (
            StateMedicaidPolicy(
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
            ),
        ),
    },
    "IL": {
        NECESSITY: (
            StateMedicaidPolicy(
                source="89 Ill. Adm. Code 140.2(b)",
                url="https://www.law.cornell.edu/regulations/illinois/IL-Admin-Code-89-140-2",
                dated="amended eff. 5/30/2014",
                text=(
                    "Illinois Medicaid pays for necessary medical care, which "
                    "the state defines as care that is generally recognized as "
                    "standard medical care required because of disease, "
                    "disability, infirmity or impairment."
                ),
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StateMedicaidPolicy(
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
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StateMedicaidPolicy(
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
            ),
            StateMedicaidPolicy(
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
            ),
        ),
        THERAPY: (
            StateMedicaidPolicy(
                source="89 Ill. Adm. Code 140.457(c)",
                url="https://www.law.cornell.edu/regulations/illinois/IL-Admin-Code-89-140-457",
                dated="amended eff. 12/27/2023",
                text=(
                    "Illinois Medicaid pays for medically necessary physical, "
                    "occupational, and speech/language therapy for adults with "
                    "prior authorization. The rule states no fixed visit limit."
                ),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StateMedicaidPolicy(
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
            ),
            StateMedicaidPolicy(
                source="89 Ill. Adm. Code 140.440(h)",
                url="https://www.law.cornell.edu/regulations/illinois/IL-Admin-Code-89-140-440",
                dated="eff. 12/23/2019",
                text=(
                    "Illinois Medicaid covers hormone therapy, whether or not "
                    "it is in preparation for gender-affirming surgery, subject "
                    "to the pharmacy prior approval rule at Section 140.442."
                ),
            ),
        ),
    },
    "IN": {
        NECESSITY: (
            StateMedicaidPolicy(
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
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StateMedicaidPolicy(
                source="405 IAC 5-24-3(b)(1)",
                url="https://www.law.cornell.edu/regulations/indiana/405-IAC-5-24-3",
                dated="",
                text=(
                    "Indiana's Medicaid rule excludes any agent used to promote "
                    "weight loss. The state's preferred drug list effective "
                    "October 1, 2026 repeats that exclusion. Indiana announced "
                    "in July 2026 that it would join the federal BALANCE model "
                    "to cover GLP-1 drugs for obesity, so the current start "
                    "date and criteria should be confirmed with Indiana "
                    "Medicaid."
                ),
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StateMedicaidPolicy(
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
            ),
        ),
        THERAPY: (
            StateMedicaidPolicy(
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
            ),
        ),
    },
    "KS": {
        NECESSITY: (
            StateMedicaidPolicy(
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
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StateMedicaidPolicy(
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
            ),
        ),
        GENETIC_TESTING: (
            StateMedicaidPolicy(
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
            ),
        ),
        THERAPY: (
            StateMedicaidPolicy(
                source="KMAP Rehabilitative Therapy Services Fee-for-Service Provider Manual, Benefits and Limitations",
                url="https://portal.kmap-state-ks.us/Documents/Provider/Provider%20Manuals/REHAB_25276_25165.pdf",
                dated="Mar 2026",
                text=(
                    "Kansas Medicaid covers therapy for adults 21 and over only "
                    "when it is rehabilitative and follows physical "
                    "debilitation from an acute physical trauma or illness."
                ),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StateMedicaidPolicy(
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
                excludes=True,
            ),
        ),
    },
    "KY": {
        NECESSITY: (
            StateMedicaidPolicy(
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
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StateMedicaidPolicy(
                source="KRS 205.5366",
                url="https://apps.legislature.ky.gov/law/Statutes/statute.aspx?id=57043",
                dated="April 14, 2026",
                text=(
                    "Since April 14, 2026, Kentucky law has barred Kentucky "
                    "Medicaid and its managed care organizations from covering "
                    "prescription drugs when prescribed primarily for weight "
                    "loss."
                ),
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StateMedicaidPolicy(
                source="KRS 205.522(1)(i)",
                url="https://apps.legislature.ky.gov/law/Statutes/statute.aspx?id=58254",
                dated="effective January 1, 2027",
                text=(
                    "Kentucky law requires the Department for Medicaid Services "
                    "and its Medicaid managed care organizations to comply, as "
                    "applicable, with KRS 304.17A-263, the state's biomarker "
                    "testing coverage law."
                ),
            ),
            StateMedicaidPolicy(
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
            ),
        ),
        THERAPY: (
            StateMedicaidPolicy(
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
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StateMedicaidPolicy(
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
                excludes=True,
            ),
        ),
    },
    "LA": {
        NECESSITY: (
            StateMedicaidPolicy(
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
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StateMedicaidPolicy(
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
                excludes=True,
            ),
        ),
        THERAPY: (
            StateMedicaidPolicy(
                source="La. Admin. Code tit. 50, § V-5117",
                url="https://www.law.cornell.edu/regulations/louisiana/La-Admin-Code-tit-50-SS-V-5117",
                dated="amended 12/1/2015",
                text=(
                    "Louisiana Medicaid covers outpatient hospital "
                    "rehabilitation services for the number of visits in a "
                    "rehabilitation plan that the department or its designee "
                    "has prior authorized. The rule states no fixed visit cap."
                ),
            ),
        ),
    },
    "MA": {
        NECESSITY: (
            StateMedicaidPolicy(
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
            ),
        ),
        THERAPY: (
            StateMedicaidPolicy(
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
            ),
        ),
    },
    "MD": {
        NECESSITY: (
            StateMedicaidPolicy(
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
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StateMedicaidPolicy(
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
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StateMedicaidPolicy(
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
            ),
        ),
        THERAPY: (
            StateMedicaidPolicy(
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
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StateMedicaidPolicy(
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
            ),
        ),
    },
    "ME": {
        NECESSITY: (
            StateMedicaidPolicy(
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
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StateMedicaidPolicy(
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
                excludes=True,
            ),
        ),
        THERAPY: (
            StateMedicaidPolicy(
                source="MaineCare Benefits Manual, ch. II, § 85.07-3",
                url="https://www.maine.gov/sos/sites/maine.gov.sos/files/inline-files/c2s085%2001.01.2014%20%28ACK%29.docx",
                dated="section eff. 1/1/2014",
                text=(
                    "MaineCare limits physical therapy for adults 21 and over "
                    "with rehabilitation potential to six visits per condition, "
                    "and it must be medically necessary as certified by a "
                    "physician or primary care provider."
                ),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StateMedicaidPolicy(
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
            ),
        ),
    },
    "MI": {
        WEIGHT_LOSS_DRUGS: (
            StateMedicaidPolicy(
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
            ),
        ),
        GENETIC_TESTING: (
            StateMedicaidPolicy(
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
            ),
        ),
        THERAPY: (
            StateMedicaidPolicy(
                source="Michigan Medicaid Provider Manual, Therapy Services chapter, §§ 5-7",
                url="https://www.mdch.state.mi.us/dch-medicaid/manuals/MedicaidProviderManual.pdf",
                dated="Jan 1, 2027",
                text=(
                    "In outpatient settings, Michigan Medicaid allows up to 144 "
                    "units each of physical and occupational therapy and up to "
                    "36 speech therapy visits per calendar year. Treatment "
                    "beyond those limits requires prior authorization."
                ),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StateMedicaidPolicy(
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
            ),
        ),
    },
    "MN": {
        NECESSITY: (
            StateMedicaidPolicy(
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
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StateMedicaidPolicy(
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
            ),
        ),
        THERAPY: (
            StateMedicaidPolicy(
                source="Minn. Stat. § 256B.0625, subds. 8 and 8a",
                url="https://www.revisor.mn.gov/statutes/cite/256B.0625",
                dated="",
                text=(
                    "Minnesota Medical Assistance pays for up to 14 physical "
                    "therapy visits and 24 occupational therapy visits a year "
                    "for adults, and more when prior authorization is obtained."
                ),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StateMedicaidPolicy(
                source="Minn. Stat. § 256B.0625, subd. 3a",
                url="https://www.revisor.mn.gov/statutes/cite/256B.0625",
                dated="",
                text=(
                    "Minnesota's Medical Assistance program covers "
                    "gender-affirming care, as defined in Minn. Stat. § "
                    "62Q.585."
                ),
            ),
        ),
    },
    "MO": {
        NECESSITY: (
            StateMedicaidPolicy(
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
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StateMedicaidPolicy(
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
            ),
        ),
        THERAPY: (
            StateMedicaidPolicy(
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
                excludes=True,
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StateMedicaidPolicy(
                source="RSMo § 208.152.15",
                url="https://revisor.mo.gov/main/OneSection.aspx?section=208.152",
                dated="",
                text=(
                    "Missouri law bars MO HealthNet payment for gender "
                    "transition surgeries, cross-sex hormones, or "
                    "puberty-blocking drugs for the purpose of a gender "
                    "transition. The bar is not limited by age."
                ),
                excludes=True,
            ),
        ),
    },
    "MS": {
        NECESSITY: (
            StateMedicaidPolicy(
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
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StateMedicaidPolicy(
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
            ),
        ),
        GENETIC_TESTING: (
            StateMedicaidPolicy(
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
            ),
        ),
        THERAPY: (
            StateMedicaidPolicy(
                source="23 Miss. Admin. Code Pt. 213, R. 1.3",
                url="https://www.law.cornell.edu/regulations/mississippi/23-Miss-Code-R-SS-213-1-3",
                dated="amended 1/1/2016",
                text=(
                    "Mississippi Medicaid covers outpatient physical therapy "
                    "when it is medically necessary, ordered by a physician, "
                    "physician assistant or nurse practitioner, and prior "
                    "authorized."
                ),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StateMedicaidPolicy(
                source="Miss. Code Ann. § 43-13-117.7 (2023 H.B. 1125)",
                url="https://billstatus.ls.state.ms.us/documents/2023/pdf/HB/1100-1199/HB1125SG.pdf",
                dated="approved Feb 28, 2023",
                text=(
                    "Mississippi law bars Medicaid from paying for or covering "
                    "gender transition procedures for a person under 18. That "
                    "statute does not address adults."
                ),
                excludes=True,
            ),
        ),
    },
    "MT": {
        NECESSITY: (
            StateMedicaidPolicy(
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
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StateMedicaidPolicy(
                source='Montana Healthcare Programs Prescription Drug Program Manual, "What Drugs and Pharmaceutical Supplies Are Not Covered?"',
                url="https://medicaidprovider.mt.gov/manuals/prescriptiondrugprogrammanual",
                dated="July 9, 2026",
                text=(
                    "Montana Healthcare Programs (Medicaid) does not reimburse "
                    "for drugs prescribed for weight reduction."
                ),
                excludes=True,
            ),
        ),
        THERAPY: (
            StateMedicaidPolicy(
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
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StateMedicaidPolicy(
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
            ),
        ),
    },
    "NC": {
        NECESSITY: (
            StateMedicaidPolicy(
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
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StateMedicaidPolicy(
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
            ),
        ),
        GENETIC_TESTING: (
            StateMedicaidPolicy(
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
            ),
        ),
        THERAPY: (
            StateMedicaidPolicy(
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
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StateMedicaidPolicy(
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
                excludes=True,
            ),
        ),
    },
    "ND": {
        NECESSITY: (
            StateMedicaidPolicy(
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
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StateMedicaidPolicy(
                source='North Dakota Medicaid Pharmacy Provider Manual, "Anorexia, weight loss, and weight gain"',
                url="https://www.hhs.nd.gov/sites/default/files/documents/pharmacy-provider-manual-exclusion.pdf",
                dated="June 1, 2026",
                text=(
                    "North Dakota Medicaid's pharmacy manual lists phentermine, "
                    "bupropion, naltrexone, and topiramate as the agents "
                    "covered for weight loss. GLP-1 medications are not on that "
                    "list."
                ),
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StateMedicaidPolicy(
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
            ),
        ),
        THERAPY: (
            StateMedicaidPolicy(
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
            ),
            StateMedicaidPolicy(
                source='North Dakota Medicaid Policy Manual, "Speech Language Services"',
                url="https://www.hhs.nd.gov/healthcare/medicaid/provider/manuals-and-guidelines/speech-language-services",
                dated="",
                text=(
                    "North Dakota Medicaid limits speech therapy to 30 units "
                    "per calendar year for members age 21 and over. If "
                    "additional units are medically necessary, the provider "
                    "must submit a service authorization."
                ),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StateMedicaidPolicy(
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
            ),
        ),
    },
    "NE": {
        NECESSITY: (
            StateMedicaidPolicy(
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
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StateMedicaidPolicy(
                source="471 Neb. Admin. Code ch. 16, § 008(D)",
                url="https://www.law.cornell.edu/regulations/nebraska/471-Neb-Admin-Code-ch-16-SS-008",
                dated="December 26, 2021",
                text=(
                    "Nebraska Medicaid does not pay for drugs or other items "
                    "prescribed or recommended for weight control or appetite "
                    "suppression."
                ),
                excludes=True,
            ),
        ),
        THERAPY: (
            StateMedicaidPolicy(
                source="471 Neb. Admin. Code ch. 23, § 004.02(B)",
                url="https://www.law.cornell.edu/regulations/nebraska/471-Neb-Admin-Code-ch-23-SS-004",
                dated="Amended effective December 26, 2021",
                text=(
                    "For members age 21 and older, Nebraska Medicaid limits "
                    "coverage to a combined total of 60 therapy sessions per "
                    "fiscal year, counting occupational therapy, physical "
                    "therapy, speech pathology, and audiology together."
                ),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StateMedicaidPolicy(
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
                excludes=True,
            ),
        ),
    },
    "NH": {
        NECESSITY: (
            StateMedicaidPolicy(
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
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StateMedicaidPolicy(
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
                excludes=True,
            ),
        ),
        THERAPY: (
            StateMedicaidPolicy(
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
            ),
        ),
    },
    "NJ": {
        NECESSITY: (
            StateMedicaidPolicy(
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
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StateMedicaidPolicy(
                source="N.J. Admin. Code § 10:51-1.13(a)(2)",
                url="https://www.law.cornell.edu/regulations/new-jersey/N-J-A-C-10-51-1-13",
                dated="",
                text=(
                    "New Jersey's Medicaid and NJ FamilyCare fee-for-service "
                    "pharmacy rules list antiobesics and anorexiants, with the "
                    "exception of lipase inhibitors, as not covered when used "
                    "in treatment of obesity."
                ),
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StateMedicaidPolicy(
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
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StateMedicaidPolicy(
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
            ),
        ),
    },
    "NM": {
        NECESSITY: (
            StateMedicaidPolicy(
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
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StateMedicaidPolicy(
                source="N.M. Admin. Code § 8.324.4.14(A)(8)",
                url="https://www.law.cornell.edu/regulations/new-mexico/N-M-Admin-Code-SS-8.324.4.14",
                dated="",
                text=(
                    "New Mexico's Medicaid pharmacy rule lists weight loss and "
                    "weight control drugs among the items it does not cover."
                ),
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StateMedicaidPolicy(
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
            ),
        ),
        THERAPY: (
            StateMedicaidPolicy(
                source="N.M. Admin. Code § 8.325.8.14",
                url="https://www.law.cornell.edu/regulations/new-mexico/N-M-Admin-Code-SS-8.325.8.14",
                dated="March 1, 2012",
                text=(
                    "New Mexico Medicaid's rehabilitation services rule "
                    "requires prior approval for medical necessity for all "
                    "therapy services other than the initial physical or "
                    "occupational therapy evaluation."
                ),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StateMedicaidPolicy(
                source='New Mexico Medical Assistance Program Manual Supplement 24-15, "Coverage of Gender Affirming Healthcare Medications and Procedures"',
                url="https://www.hca.nm.gov/sites/default/files/wp/Supplement-24-15-Coverage-for-Gender-Affirming-Care-attachment-FINAL.pdf",
                dated="October 11, 2024 (effective October 1, 2024)",
                text=(
                    "For members age 18 and older with a gender dysphoria "
                    "diagnosis, New Mexico Medicaid's supplement covers hormone "
                    "therapy and procedural and surgical interventions, and "
                    "says no prior authorization is required."
                ),
            ),
        ),
    },
    "NV": {
        NECESSITY: (
            StateMedicaidPolicy(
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
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StateMedicaidPolicy(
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
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StateMedicaidPolicy(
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
            ),
        ),
        THERAPY: (
            StateMedicaidPolicy(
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
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StateMedicaidPolicy(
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
            ),
        ),
    },
    "NY": {
        NECESSITY: (
            StateMedicaidPolicy(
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
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StateMedicaidPolicy(
                source="N.Y. Comp. Codes R. & Regs. tit. 18, § 505.3(g)(3)",
                url="https://www.law.cornell.edu/regulations/new-york/18-NYCRR-505.3",
                dated="",
                text=(
                    "New York Medicaid makes no payment for any drug which has "
                    "weight reduction as its sole clinical use. The state's "
                    "December 2026 pharmacy policy guidelines also list drugs "
                    "used for weight loss as not reimbursable."
                ),
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StateMedicaidPolicy(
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
            ),
        ),
        THERAPY: (
            StateMedicaidPolicy(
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
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StateMedicaidPolicy(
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
            ),
        ),
    },
    "OH": {
        NECESSITY: (
            StateMedicaidPolicy(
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
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StateMedicaidPolicy(
                source="Ohio Admin. Code 5160-9-03(B)(1)",
                url="https://codes.ohio.gov/ohio-administrative-code/rule-5160-9-03",
                dated="",
                text=(
                    "Ohio's Medicaid pharmacy program lists drugs for the "
                    "treatment of obesity as non-covered."
                ),
                excludes=True,
            ),
        ),
        THERAPY: (
            StateMedicaidPolicy(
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
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StateMedicaidPolicy(
                source="Ohio Rev. Code § 3129.06(A)",
                url="https://codes.ohio.gov/ohio-revised-code/section-3129.06",
                dated="Effective April 24, 2024",
                text=(
                    "For minors, Ohio law excludes gender transition services "
                    "from Medicaid coverage. This section does not address "
                    "adults."
                ),
                excludes=True,
            ),
        ),
    },
    "OK": {
        NECESSITY: (
            StateMedicaidPolicy(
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
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StateMedicaidPolicy(
                source="Okla. Admin. Code § 317:30-5-72.1",
                url="https://www.law.cornell.edu/regulations/oklahoma/OAC-317-30-5-72.1",
                dated="",
                text=(
                    "SoonerCare does not cover drugs used primarily for the "
                    "treatment of obesity, such as appetite suppressants."
                ),
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StateMedicaidPolicy(
                source="Okla. Stat. tit. 56, § 4003",
                url="https://www.oklegislature.gov/OK_Statutes/CompleteTitles/os56.pdf",
                dated="Effective January 1, 2024",
                text=(
                    "Oklahoma law requires the state Medicaid program to cover "
                    "biomarker testing in accordance with the requirements of "
                    "the statute. The statute also provides for a process to "
                    "request an exception to a coverage policy."
                ),
            ),
        ),
        THERAPY: (
            StateMedicaidPolicy(
                source="Okla. Admin. Code § 317:30-5-42.1(f)",
                url="https://www.law.cornell.edu/regulations/oklahoma/OAC-317-30-5-42.1",
                dated="",
                text=(
                    "Oklahoma Medicaid covers physical, occupational, and "
                    "speech therapy in an outpatient hospital-based setting, "
                    "and limits coverage to one evaluation or re-evaluation and "
                    "fifteen visits per discipline per calendar year."
                ),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StateMedicaidPolicy(
                source="Okla. Stat. tit. 63, § 1-800(C)",
                url="https://www.oklegislature.gov/OK_Statutes/CompleteTitles/os63.pdf",
                dated="Effective May 12, 2026",
                text=(
                    "Oklahoma law bars the state Medicaid program from covering "
                    "gender transition procedures for both minors and adults. "
                    "The statute's definition does not include behavioral "
                    "health care or treatment of complications."
                ),
                excludes=True,
            ),
        ),
    },
    "OR": {
        NECESSITY: (
            StateMedicaidPolicy(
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
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StateMedicaidPolicy(
                source="Or. Admin. R. 410-121-0147(1)(n)",
                url="https://oregon.public.law/rules/oar_410-121-0147",
                dated="",
                text=(
                    "Oregon Medicaid's pharmaceutical services rule does not "
                    "cover drug products when prescribed for weight loss. The "
                    "rule separately requires coverage of certain drugs for "
                    "members under 21 when required by EPSDT."
                ),
                excludes=True,
            ),
        ),
        THERAPY: (
            StateMedicaidPolicy(
                source="Or. Admin. R. 410-131-0120(5)",
                url="https://oregon.public.law/rules/oar_410-131-0120",
                dated="",
                text=(
                    "Under the Oregon Health Authority's rule, occupational and "
                    "physical therapy treatments require prior authorization "
                    "after 30 visits in a calendar year."
                ),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StateMedicaidPolicy(
                source="Or. Rev. Stat. § 414.769",
                url="https://oregon.public.law/statutes/ors_414.769",
                dated="",
                text=(
                    "For adults, Oregon law requires medical assistance, in and "
                    "out of coordinated care organizations, to include "
                    "gender-affirming treatment."
                ),
            ),
        ),
    },
    "PA": {
        NECESSITY: (
            StateMedicaidPolicy(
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
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StateMedicaidPolicy(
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
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StateMedicaidPolicy(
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
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StateMedicaidPolicy(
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
            ),
        ),
    },
    "RI": {
        NECESSITY: (
            StateMedicaidPolicy(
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
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StateMedicaidPolicy(
                source="Rhode Island EOHHS, FY27 Budget Initiatives: GLP-1 Benefit Change",
                url="https://eohhs.ri.gov/initiatives/medicaid-initiatives/fy27-budget-initiatives",
                dated="coverage change effective October 1, 2026",
                text=(
                    "As of October 1, 2026, Rhode Island Medicaid does not "
                    "cover certain GLP-1 drugs when they are prescribed solely "
                    "for weight loss."
                ),
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StateMedicaidPolicy(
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
            ),
        ),
        THERAPY: (
            StateMedicaidPolicy(
                source="210-RICR-30-05-2.9 (RIte Care in-plan benefits)",
                url="https://rules.sos.ri.gov/Regulations/part/210-30-05-2",
                dated="effective 08/17/2025",
                text=(
                    "Rhode Island's RIte Care managed care rule covers "
                    "physical, occupational, and speech therapy as medically "
                    "necessary. The rule does not set a visit limit for these "
                    "therapies, though a plan may require prior authorization."
                ),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StateMedicaidPolicy(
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
            ),
        ),
    },
    "SC": {
        NECESSITY: (
            StateMedicaidPolicy(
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
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StateMedicaidPolicy(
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
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StateMedicaidPolicy(
                source="SCDHHS Medicaid Bulletin MB# 24-064 (Nov. 7, 2024), Genetic Testing Policy, Codes and Fee Updates",
                url="https://scdhhs.gov/sites/dhhs/files/documents/(2024-11-7)%20Genetic%20Testing.pdf",
                dated="effective December 1, 2024",
                text=(
                    "South Carolina Healthy Connections Medicaid covers genetic "
                    "tests for full-benefit members who meet the clinical "
                    "criteria that make the test medically necessary. Each test "
                    "has its own criteria and coverage limits."
                ),
            ),
        ),
        THERAPY: (
            StateMedicaidPolicy(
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
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StateMedicaidPolicy(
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
                excludes=True,
            ),
        ),
    },
    "SD": {
        NECESSITY: (
            StateMedicaidPolicy(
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
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StateMedicaidPolicy(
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
                excludes=True,
            ),
        ),
        THERAPY: (
            StateMedicaidPolicy(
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
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StateMedicaidPolicy(
                source="South Dakota Medicaid Billing and Policy Manual, Physician Services, Non-Covered Services (June 2026)",
                url="https://dss.sd.gov/docs/medicaid/providers/billingmanuals/Professional/Physician_Services.pdf",
                dated="updated June 2026",
                text=(
                    "South Dakota Medicaid's physician services manual lists "
                    "elective gender transition procedures among the services "
                    "it does not cover. The list does not separate adults from "
                    "minors."
                ),
                excludes=True,
            ),
        ),
    },
    "TN": {
        NECESSITY: (
            StateMedicaidPolicy(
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
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StateMedicaidPolicy(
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
            ),
        ),
        GENETIC_TESTING: (
            StateMedicaidPolicy(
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
            ),
        ),
        THERAPY: (
            StateMedicaidPolicy(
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
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StateMedicaidPolicy(
                source="Tenn. Comp. R. & Regs. 1200-13-13-.10(3)(b)(71), (85)",
                url="https://publications.tnsosfiles.com/rules/1200/1200-13/1200-13-13.20260126.pdf",
                dated="January 2026 (Revised)",
                text=(
                    "TennCare's rules list \"sex change or transformation "
                    'surgery" and "transsexual surgery" among the services '
                    "specifically excluded from coverage. These two items name "
                    "surgery only."
                ),
                excludes=True,
            ),
        ),
    },
    "TX": {
        NECESSITY: (
            StateMedicaidPolicy(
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
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StateMedicaidPolicy(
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
            ),
        ),
        GENETIC_TESTING: (
            StateMedicaidPolicy(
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
            ),
            StateMedicaidPolicy(
                source="Texas Medicaid Provider Procedures Manual, Radiology and Laboratory Services Handbook § 3.5 (January 2027)",
                url="https://www.tmhp.com/sites/default/files/file-library/resources/provider-manuals/tmppm/pdf-chapters/2027/2027-01-january/2_17_radiology_and_lab_srvs.pdf",
                dated="January 2027 edition",
                text=(
                    "Texas Medicaid covers BRCA mutation testing based on "
                    "National Comprehensive Cancer Network guidelines. Genetic "
                    "counseling is required before and after the test, and "
                    "testing is limited to once per lifetime."
                ),
            ),
        ),
        THERAPY: (
            StateMedicaidPolicy(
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
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StateMedicaidPolicy(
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
                excludes=True,
            ),
        ),
    },
    "UT": {
        NECESSITY: (
            StateMedicaidPolicy(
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
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StateMedicaidPolicy(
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
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StateMedicaidPolicy(
                source="Utah Medicaid Provider Manual, Physician Services § 8-11.9.2 (July 2026)",
                url="https://medicaid-documents.dhhs.utah.gov/Documents/manuals/pdfs/Medicaid%20Provider%20Manuals/Physician%20Services/Physician%20Services%20Manual/PhysicianServices.pdf",
                dated="updated July 2026",
                text=(
                    "Utah Medicaid decides coverage of genetic testing using "
                    "evidence-based criteria. The test must be medically "
                    "necessary and ordered by an enrolled provider, and some "
                    "tests need prior authorization."
                ),
            ),
        ),
        THERAPY: (
            StateMedicaidPolicy(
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
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StateMedicaidPolicy(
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
            ),
        ),
    },
    "VA": {
        NECESSITY: (
            StateMedicaidPolicy(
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
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StateMedicaidPolicy(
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
            ),
        ),
        THERAPY: (
            StateMedicaidPolicy(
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
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StateMedicaidPolicy(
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
            ),
        ),
    },
    "VT": {
        NECESSITY: (
            StateMedicaidPolicy(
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
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StateMedicaidPolicy(
                source="Vermont Preferred Drug List and Drugs Requiring Prior Authorization (updated 1/1/2027)",
                url="https://dvha.vermont.gov/sites/dvha/files/documents/Vermont-PDL-20270101.pdf",
                dated="1/1/2027",
                text=(
                    "Vermont Medicaid excludes drugs used for weight loss from "
                    "its pharmacy coverage."
                ),
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StateMedicaidPolicy(
                source="DVHA Clinical Criteria, Genetic Testing for Hereditary Breast and Ovarian Cancer",
                url="https://dvha.vermont.gov/sites/dvha/files/documents/Hereditary%20Breast%20and%20Ovarian%20Cancer%20criteria%20for%20web.pdf",
                dated="last reviewed February 22, 2024",
                text=(
                    "Vermont Medicaid covers testing for breast and ovarian "
                    "cancer susceptibility genes in line with NCCN testing "
                    "criteria. This policy is limited to hereditary breast and "
                    "ovarian cancer testing."
                ),
            ),
        ),
        THERAPY: (
            StateMedicaidPolicy(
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
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StateMedicaidPolicy(
                source="Vermont Health Care Administrative Rule 4.238",
                url="https://humanservices.vermont.gov/sites/ahsnew/files/documents/HCAR-Combined-Rules-Web-Version-8.15.24.pdf",
                dated="effective November 1, 2019",
                text=(
                    "Vermont Medicaid covers listed gender affirmation "
                    "surgeries for the treatment of gender dysphoria when the "
                    "rule's conditions are met. Prior authorization is required "
                    "for all of them."
                ),
            ),
        ),
    },
    "WA": {
        NECESSITY: (
            StateMedicaidPolicy(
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
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StateMedicaidPolicy(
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
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StateMedicaidPolicy(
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
            ),
        ),
        THERAPY: (
            StateMedicaidPolicy(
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
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StateMedicaidPolicy(
                source="WAC 182-531-1675",
                url="https://app.leg.wa.gov/wac/default.aspx?cite=182-531-1675",
                dated="amended effective November 21, 2025",
                text=(
                    "Washington Apple Health covers listed services to treat "
                    "gender dysphoria, also called gender incongruence. Surgery "
                    "needs prior authorization, or expedited prior "
                    "authorization for some procedures."
                ),
            ),
            StateMedicaidPolicy(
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
            ),
        ),
    },
    "WI": {
        NECESSITY: (
            StateMedicaidPolicy(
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
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StateMedicaidPolicy(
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
            ),
        ),
        THERAPY: (
            StateMedicaidPolicy(
                source="Wis. Admin. Code §§ DHS 107.16(2), 107.17(2), 107.18(2)",
                url="https://www.law.cornell.edu/regulations/wisconsin/Wis-Admin-Code-SS-DHS-107-16",
                dated="",
                text=(
                    "Wisconsin Medicaid requires prior authorization for "
                    "physical, occupational, or speech therapy beyond 35 "
                    "treatment days per spell of illness. This is a threshold "
                    "for prior authorization and not a cap on coverage."
                ),
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StateMedicaidPolicy(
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
            ),
        ),
    },
    "WV": {
        NECESSITY: (
            StateMedicaidPolicy(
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
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StateMedicaidPolicy(
                source="West Virginia BMS Office of Pharmacy Services, Prior Authorization Criteria, Wegovy (semaglutide)",
                url="https://bms.wv.gov/media/40897/download",
                dated="effective 1/01/2026",
                text=(
                    "West Virginia Medicaid treats agents used for weight loss "
                    "as typically a benefit exclusion. It considers Wegovy only "
                    "for secondary prevention of a cardiovascular event or a "
                    "diagnosis of MASH."
                ),
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StateMedicaidPolicy(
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
            ),
        ),
        THERAPY: (
            StateMedicaidPolicy(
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
            ),
            StateMedicaidPolicy(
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
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StateMedicaidPolicy(
                source="West Virginia BMS Provider Manual, Policy 519.16 Surgical Services, § 519.16.3",
                url="https://bms.wv.gov/media/41549/download?inline",
                dated="effective September 24, 2026",
                text=(
                    "West Virginia Medicaid's surgical services policy lists "
                    "gender affirmation or reassignment among the procedures it "
                    "does not cover. That item is in the surgery policy, which "
                    "does not address hormone therapy or mental health care."
                ),
                excludes=True,
            ),
        ),
    },
    "WY": {
        NECESSITY: (
            StateMedicaidPolicy(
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
            ),
        ),
        WEIGHT_LOSS_DRUGS: (
            StateMedicaidPolicy(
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
                excludes=True,
            ),
        ),
        GENETIC_TESTING: (
            StateMedicaidPolicy(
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
            ),
        ),
        THERAPY: (
            StateMedicaidPolicy(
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
            ),
        ),
        GENDER_AFFIRMING_CARE: (
            StateMedicaidPolicy(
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
                excludes=True,
            ),
        ),
    },
}
