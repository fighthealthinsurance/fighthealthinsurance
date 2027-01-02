"""What each state's Medicaid program publishes about colonoscopy.

One entry per state whose own manual, rule, notice or statute was read, and its
wording checked, in January 2027. ``text`` says only what that source says;
``note`` tells the model what it does not say. ``url`` is for checking and is
never rendered.

A state is left out when nothing usable could be read: no source found, a site
that refuses automated access (NH, NM, NY and RI among them), or a source too
weak to put in a letter, such as a fee schedule. The prompt then says so, rather
than guessing. Add a state only from its own Medicaid program's documents:
private-insurance mandates do not bind Medicaid unless they say they do.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class StateMedicaidColonoscopy:
    source: str
    dated: str  # the version read; "" when the source gives no date
    text: str  # a letter can use this
    url: str  # for checking; never rendered
    note: str = ""  # for the model only


# The policy covers A and B services without naming this one.
_NAMES_NO_COLONOSCOPY = (
    "The policy does not name colonoscopy or give an age or interval. Pair it with "
    "the U.S. Preventive Services Task Force rating: A for ages 50 to 75, B for 45 "
    "to 49, colonoscopy every 10 years."
)

STATE_MEDICAID_COLONOSCOPY: dict[str, StateMedicaidColonoscopy] = {
    "AK": StateMedicaidColonoscopy(
        source="7 AAC 110.800, Preventive services for adults",
        dated="",
        text=(
            "The department pays for services the U.S. Preventive Services Task "
            "Force rates A or B for recipients 21 or older."
        ),
        note=_NAMES_NO_COLONOSCOPY,
        url="https://www.akleg.gov/basis/aac.asp?media=print&secStart=7.110.800&secEnd=7.110.899",
    ),
    "AZ": StateMedicaidColonoscopy(
        source="AHCCCS Fee-For-Service Provider Billing Manual, Chapter 10",
        dated="December 2026",
        text=(
            "Colonoscopies are covered for adults 21 and older, screening more "
            "often than the guidelines is covered when medically necessary, and "
            "medically necessary screening needs no prior authorization."
        ),
        note=(
            "The manual still describes a baseline colonoscopy after age 50. For "
            "someone 45 to 49, do not say it covers a routine screening at that age."
        ),
        url="https://www.azahcccs.gov/PlansProviders/Downloads/FFSProviderManual/FFS_Chap10.pdf",
    ),
    "AR": StateMedicaidColonoscopy(
        source="Arkansas Medicaid Official Notice ON-005-22",
        dated="February 2022",
        text="Colorectal cancer screening is covered for clients 45 and older.",
        note=(
            "The notice does not name colonoscopy; the one code it lists is a "
            "stool DNA test."
        ),
        url="https://humanservices.arkansas.gov/wp-content/uploads/ON-005-22.doc",
    ),
    "CA": StateMedicaidColonoscopy(
        source="Medi-Cal Provider Manual, Part 2, Preventive Services",
        dated="October 2026",
        text=(
            "Medi-Cal covers services the U.S. Preventive Services Task Force "
            "rates A or B without cost sharing, and lists colorectal cancer "
            "screening with colonoscopy code 45378."
        ),
        url="https://mcweb.apps.prd.cammis.medi-cal.ca.gov/file/manual?fn=prev.pdf",
    ),
    "CO": StateMedicaidColonoscopy(
        source="10 CCR 2505-10, section 8.754.5",
        dated="November 2026",
        text=(
            "Preventive services the U.S. Preventive Services Task Force rates A "
            "or B are exempt from co-payments."
        ),
        note="This is about cost only. It does not say what is covered.",
        url="https://www.sos.state.co.us/CCR/GenerateRulePdf.do?ruleVersionId=12769&fileName=10%20CCR%202505-10%208.700",
    ),
    "DC": StateMedicaidColonoscopy(
        source="D.C. Code § 31-2931",
        dated="",
        text=(
            "Health coverage in the District, including Medicaid, must cover "
            "colorectal cancer screening in compliance with the current American "
            "Cancer Society guidelines."
        ),
        note="The statute does not name colonoscopy or give an age or interval.",
        url="https://code.dccouncil.gov/us/dc/council/code/sections/31-2931",
    ),
    "DE": StateMedicaidColonoscopy(
        source="Delaware Medical Assistance Program Provider Bulletin, Volume 87",
        dated="Third Quarter 2022",
        text=(
            "Delaware Medicaid extended colorectal cancer screening to adults 45 "
            "and older at average risk and without symptoms, to match the U.S. "
            "Preventive Services Task Force."
        ),
        note="The bulletin does not name colonoscopy.",
        url="https://medicaidpublications.dhss.delaware.gov/docs/DesktopModules/Bring2mind/DMX/API/Entries/Download?Command=Core_Download&EntryId=1398&language=en-US&PortalId=0&TabId=94",
    ),
    "GA": StateMedicaidColonoscopy(
        source=(
            "Georgia Medicaid Policies and Procedures for Advanced Nurse "
            "Practitioner Services, section 931.4"
        ),
        dated="October 2026",
        text=(
            "Screening colonoscopy (G0105) is covered every 24 months for members "
            "at high risk of colorectal cancer, including those with a personal "
            "history of adenomatous polyps or a parent, sibling or child who had "
            "colorectal cancer or adenomatous polyposis."
        ),
        note=(
            "It requires pre-certification and says nothing about screening "
            "colonoscopy at average risk."
        ),
        url="https://www.mmis.georgia.gov/portal/Portals/0/StaticContent/Public/ALL/Handbooks/Advanced%20Nurse%20Practitioners%20Q4-October%202026%2020260916170436.pdf",
    ),
    "ID": StateMedicaidColonoscopy(
        source=(
            "Idaho Medicaid Provider Handbook, General Information and "
            "Requirements for Providers"
        ),
        dated="December 2025",
        text=(
            "Idaho Medicaid covers screening services the U.S. Preventive "
            "Services Task Force recommends with an A or B rating."
        ),
        note=_NAMES_NO_COLONOSCOPY,
        url="https://www.idmedicaid.com/General%20Information/General%20Information%20and%20Requirements%20for%20Providers.pdf",
    ),
    "IL": StateMedicaidColonoscopy(
        source=(
            "Illinois HFS provider notice on coverage for colonoscopies under "
            "Public Act 103-0800"
        ),
        dated="November 2024",
        text=(
            "Medically necessary colonoscopies are covered in fee-for-service and "
            "by the Medicaid managed care organizations."
        ),
        note="The notice gives no screening age or interval.",
        url="https://hfs.illinois.gov/medicalproviders/notices/notice.prn241104c.html",
    ),
    "KS": StateMedicaidColonoscopy(
        source="KMAP Professional Fee-for-Service Provider Manual",
        dated="January 2026",
        text=(
            "KanCare covers the colorectal cancer screening the American Cancer "
            "Society recommends, including colonoscopy every 10 years for adults "
            "45 to 75."
        ),
        url="https://portal.kmap-state-ks.us/Documents/Provider/Provider%20Manuals/Professional_25267_25291.pdf",
    ),
    "KY": StateMedicaidColonoscopy(
        source="KRS 304.17A-257, applied to Medicaid by KRS 205.522",
        dated="as amended in 2025 and 2026",
        text=(
            "Coverage for colorectal cancer exams and tests reaches people 45 and "
            "older, and younger people at high risk, without prior authorization "
            "and without cost sharing from participating providers."
        ),
        note=(
            "The statute does not name colonoscopy, and some parts may await "
            "federal approval."
        ),
        url="https://apps.legislature.ky.gov/law/acts/26RS/documents/0099.pdf",
    ),
    "LA": StateMedicaidColonoscopy(
        source=(
            "Louisiana Medicaid Professional Services Provider Manual, section "
            "5.1, Preventive Services (Adult)"
        ),
        dated="August 2025",
        text=(
            "Louisiana Medicaid covers all services the U.S. Preventive Services "
            "Task Force rates A or B for adults 21 and older, without "
            "restrictions or prior authorization."
        ),
        note=_NAMES_NO_COLONOSCOPY,
        url="https://www.lamedicaid.com/provweb1/Providermanuals/manuals/PS/PS.pdf",
    ),
    "MA": StateMedicaidColonoscopy(
        source="MassHealth Transmittal Letter ALL-246 (130 CMR 450.130)",
        dated="effective April 1, 2024",
        text="MassHealth does not require its members to make any copayments.",
        note="This is about cost only. It does not say what is covered.",
        url="https://www.mass.gov/doc/all-246-emergency-updates-to-administrative-and-billing-regulations-elimination-of-copayments-for-masshealth-members-0/download",
    ),
    "MI": StateMedicaidColonoscopy(
        source="Michigan Medicaid Provider Manual, Practitioner chapter",
        dated="January 2027",
        text=(
            "Michigan Medicaid covers medically necessary preventive services, "
            "including those the U.S. Preventive Services Task Force rates A or B."
        ),
        note=_NAMES_NO_COLONOSCOPY,
        url="https://www.mdch.state.mi.us/dch-medicaid/manuals/MedicaidProviderManual.pdf",
    ),
    "MN": StateMedicaidColonoscopy(
        source=(
            "Minnesota Health Care Programs Provider Manual, Physician and "
            "Professional Services"
        ),
        dated="July 2026",
        text=(
            "Minnesota Health Care Programs cover the preventive services the "
            "U.S. Preventive Services Task Force rates A or B."
        ),
        note=_NAMES_NO_COLONOSCOPY,
        url="https://www.dhs.state.mn.us/id_008926/",
    ),
    "MS": StateMedicaidColonoscopy(
        source="23 Miss. Admin. Code Part 200, Rule 5.3, Wellness Program",
        dated="revised March 1, 2026",
        text=(
            "The Medicaid wellness program covers a screening colonoscopy every 10 "
            "years."
        ),
        note=(
            "The only colorectal screening age in the rule is 50 (or younger at "
            "high risk), given for the stool blood test. Do not say the rule "
            "covers a routine screening at 45."
        ),
        url="https://www.sos.ms.gov/adminsearch/ACCode/00000227c.pdf",
    ),
    "NC": StateMedicaidColonoscopy(
        source="NC Medicaid Quality Fact Sheet, Cancer Screening",
        dated="February 2026",
        text="Full NC Medicaid coverage includes screening for colorectal cancer.",
        note=(
            "It does not name colonoscopy as a covered service or give a coverage "
            "age or interval. Family planning Medicaid does not include it."
        ),
        url="https://medicaid.ncdhhs.gov/cancer-screening-fact-sheet/download",
    ),
    "ND": StateMedicaidColonoscopy(
        source=(
            "North Dakota Medicaid Preventive Services and Chronic Disease "
            "Management Policy"
        ),
        dated="April 2026",
        text=(
            "Screening colonoscopy is covered once every 10 years at average risk "
            "from 45 to 85, and once every 24 months at high risk with no minimum "
            "age. A colonoscopy after a positive or abnormal stool test is part "
            "of the screening, not a diagnostic procedure. Diagnostic and "
            "therapeutic colonoscopies are also covered."
        ),
        url="https://www.hhs.nd.gov/sites/www/files/documents/Medicaid%20Policies/preventive-services-and-chronic-disease-management.pdf",
    ),
    "NJ": StateMedicaidColonoscopy(
        source="N.J.S.A. 30:4D-6, as amended by P.L. 2022, c. 8, section 11",
        dated="2023",
        text=(
            "The Medicaid statute lists colorectal cancer screening in accordance "
            "with the U.S. Preventive Services Task Force's recommendations, with "
            "no cost sharing for a colonoscopy after a positive result on another "
            "recommended colorectal screening test."
        ),
        note=(
            "The statute says the program may be expanded to include this, if "
            "federal matching funds are available, so do not call it an "
            "unconditional mandate."
        ),
        url="https://pub.njleg.gov/bills/2022/PL23/8_.HTM",
    ),
    "NV": StateMedicaidColonoscopy(
        source="Nevada Medicaid Services Manual, Chapter 600, section 607",
        dated="May 2026",
        text=(
            "Nevada Medicaid pays for the preventive services the U.S. Preventive "
            "Services Task Force rates A or B, without prior authorization."
        ),
        note=_NAMES_NO_COLONOSCOPY,
        url="https://www.nevadamedicaid.nv.gov/siteassets/content/resources/adminsupport/manuals/msm/c600/msm_600_26_05_27.pdf",
    ),
    "OK": StateMedicaidColonoscopy(
        source=(
            "Oklahoma Health Care Authority responses in its Member Advisory Task "
            "Force notes"
        ),
        dated="June 2025",
        text=(
            "The agency said it covers screening colonoscopies, both at high risk "
            "(G0105) and not at high risk (G0121)."
        ),
        note=(
            "These are meeting notes, not a rule or manual, and give no age or "
            "interval. Ask the plan for the written policy too."
        ),
        url="https://oklahoma.gov/content/dam/ok/en/okhca/docs/about/boards-and-committees/matf/2025/June%202025%20MATF%20Minutes.pdf",
    ),
    "OR": StateMedicaidColonoscopy(
        source=(
            "Oregon Health Plan Prioritized List of Health Services, Guideline "
            "Note 106"
        ),
        dated="January 1, 2027",
        text=(
            "Colorectal cancer screening, including colonoscopy every 10 years, is "
            "covered for average-risk adults 45 to 75, and for those 76 to 85 "
            "after informed decision making with their clinician."
        ),
        note="The guideline addresses average risk only.",
        url="https://www.oregon.gov/oha/HPA/DSI-HERC/PrioritizedList/1-1-2027%20Prioritized%20List%20of%20Health%20Services.pdf",
    ),
    "SC": StateMedicaidColonoscopy(
        source="South Carolina Healthy Connections Physicians Services Manual",
        dated="October 2026",
        text=(
            "The manual says colorectal cancer screening is covered from 45 to "
            "75, requires providers to follow the U.S. Preventive Services Task "
            "Force's A and B recommendations for full-benefit members, and covers "
            "screening at younger ages when medically indicated and documented."
        ),
        note=(
            "A table in the same manual lists screening colonoscopy every 10 years "
            "from 50, or from 40 at high risk, and calls those recommended ages. "
            "If the denial relies on the table, point to the other passages."
        ),
        url="https://provider.scdhhs.gov/internet/pdf/manuals/Physicians/Manual.pdf",
    ),
    "SD": StateMedicaidColonoscopy(
        source=(
            "South Dakota Medicaid Billing and Policy Manual, Well-Child, "
            "Well-Adult, and Other Preventative Services"
        ),
        dated="December 2025",
        text=(
            "Colonoscopy is listed as a covered preventive service under the U.S. "
            "Preventive Services Task Force's colorectal cancer screening "
            "recommendations, including for ages 45 to 49."
        ),
        note="The manual gives no interval.",
        url="https://dss.sd.gov/docs/medicaid/providers/billingmanuals/Professional/Well-Child_Services.pdf",
    ),
    "TX": StateMedicaidColonoscopy(
        source=(
            "Texas Medicaid Provider Procedures Manual, Medical and Nursing "
            "Specialists, Physicians, and Physician Assistants Handbook, section "
            "9.2.15.1"
        ),
        dated="January 2027",
        text=(
            "Screening colonoscopy is covered once every ten rolling years from "
            "age 45 (G0121) and once every two years at high risk (G0105). "
            "Colorectal screening needs no prior authorization."
        ),
        note=(
            "G0121 must be billed with a listed screening diagnosis code (Z00.00, "
            "Z00.01, Z12.10, Z12.11 or Z12.13), so check the claim's code."
        ),
        url="https://www.tmhp.com/sites/default/files/file-library/resources/provider-manuals/tmppm/pdf-chapters/2027/2027-01-january/2_13_med_specs_and_phys_srvs.pdf",
    ),
    "VA": StateMedicaidColonoscopy(
        source=(
            "12VAC30-50-220 and the Virginia DMAS Practitioner Provider Manual, "
            "Chapter IV"
        ),
        dated="August 2024",
        text=(
            "Adults with full Medicaid are covered for all services the U.S. "
            "Preventive Services Task Force rates A or B."
        ),
        note=_NAMES_NO_COLONOSCOPY,
        url="https://law.lis.virginia.gov/admincode/title12/agency30/chapter50/section220/",
    ),
    "WA": StateMedicaidColonoscopy(
        source=(
            "Washington Apple Health Physician-Related Services/Health Care "
            "Professional Services Billing Guide"
        ),
        dated="January 1, 2027",
        text=(
            "Screening colonoscopy is covered once every 10 years from age 45, and "
            "once every 24 months at high risk."
        ),
        url="https://www.hca.wa.gov/assets/billers-and-providers/physician-related-services-bg-20270101.pdf",
    ),
    "WI": StateMedicaidColonoscopy(
        source="ForwardHealth Online Handbook, Physician, Topic 508, Screenings",
        dated="November 2026",
        text=(
            "Wisconsin Medicaid pays for both screening and diagnostic tests, "
            "names colonoscopy among them, and does not limit the frequency, age "
            "or reasons for screening, leaving that to medical judgment."
        ),
        url="https://www.forwardhealth.wi.gov/kw/archive/Physician120126.pdf",
    ),
    "WV": StateMedicaidColonoscopy(
        source="West Virginia BMS Provider Manual, Policy 519.5, Cancer Screenings",
        dated="May 2021",
        text=(
            "Colorectal cancer screening, including colonoscopy, is covered for "
            "members 45 and older and for members at high risk."
        ),
        note="The policy gives no interval, and prior authorization may apply.",
        url="https://bms.wv.gov/media/22151/download?inline=",
    ),
}
