"""State prior-authorization and utilization-review laws, as plain data.

``regulatory_citations`` turns each row into a hook for the appeal prompt and
the public MCP server. ``text`` is shown to people as well as to the model, so
it says what the law says and gives no drafting instructions. ``sources``
links every section the text rests on, for checking.

Each row was read in the state's own published text in December 2026, except
where a comment says otherwise. Left out: Florida, Hawaii, Kansas and South
Carolina have no general rule that helps an individual appeal much, and New
Hampshire's and Wisconsin's official text could not be opened.
"""

import datetime
from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class StateLaw:
    abbr: str
    state: str
    topic: str
    text: str
    # Citation to link, the main one first.
    sources: dict[str, str]
    effective: str = "in force"
    # Not listed before this date. Set only where the start is recent.
    effective_date: Optional[datetime.date] = None
    # The law itself covers Medicaid managed care, and ``text`` says so.
    medicaid_managed_care: bool = False
    # Covers a government employer's own plan and nothing else.
    government_employer_only: bool = False

    @property
    def name(self) -> str:
        return f"{self.state} {self.topic}"


STATE_LAWS: tuple[StateLaw, ...] = (
    StateLaw(
        abbr="AL",
        state="Alabama",
        topic="law on AI in prior authorization",
        text=(
            "A decision to deny, delay, or modify a prior authorization request for "
            "medical necessity must be made by a licensed physician or another health "
            "care professional competent to evaluate the AI's conclusion in light of "
            "the clinical issues. It covers prior authorization only, and started "
            "October 1, 2026, so it does not help with an earlier denial. An appeal "
            "can ask which clinician made the decision, and why."
        ),
        sources={
            "Ala. SB 63 of 2026, sections 1(b)(3) and 2": "https://alison.legislature.state.al.us/files/pdf/SearchableInstruments/2026RS/SB63-enr.pdf",
        },
        effective="effective October 1, 2026",
        effective_date=datetime.date(2026, 10, 1),
    ),
    StateLaw(
        abbr="AK",
        state="Alaska",
        topic="prior-authorization reform law",
        text=(
            "An insurer must decide a complete prior authorization request within 72 "
            "hours (not counting weekends if it was faxed), or 24 hours if expedited, "
            "and a request counts as approved if the insurer neither decides nor asks "
            "for more information in time. A denial must give the specific reasons "
            "and criteria. An approval for a chronic condition lasts at least 12 "
            "months and renews for another 12 when the provider certifies that the "
            "treatment plan has not changed; any other approval lasts at least 90 "
            "days. Someone who already tried the required drugs, under this or an "
            "earlier plan, and stopped because they did not work or caused an adverse "
            "event, must be given a step-therapy exception. It applies to plans "
            "issued or renewed on or after January 1, 2027, so check when the plan "
            "renewed."
        ),
        sources={
            "Alaska Stat. 21.07.100, .130, .140, .160 (SB 133 of 2025; section 6 for the date)": "https://www.akleg.gov/PDF/34/Bills/SB0133Z.PDF",
        },
        effective="effective January 1, 2027",
        effective_date=datetime.date(2027, 1, 1),
    ),
    StateLaw(
        abbr="AZ",
        state="Arizona",
        topic="prior-authorization law",
        text=(
            "For insured plans, not experimental, investigational or off-label "
            "treatment, and not step therapy. Once it has all necessary information, "
            "the plan must decide within 14 days, or 5 days if urgent, and a request "
            "is deemed granted if the plan misses the deadline. After care is given "
            "in good faith, an approval may not be rescinded or modified unless the "
            "provider committed fraud or misrepresentation. A medical-necessity "
            "denial, other than for dental, vision or chiropractic care, must be made "
            "in writing by a medical director licensed in Arizona. Since July 1, "
            "2026, the medical director must review each denial individually, with "
            "independent medical judgment, and may not rely solely on recommendations "
            "from any other source."
        ),
        sources={
            "A.R.S. 20-3404(A), (C), (D)": "https://www.azleg.gov/ars/20/03404.htm",
            "A.R.S. 20-3401 (plans covered)": "https://www.azleg.gov/ars/20/03401.htm",
            "A.R.S. 20-3407 (individual review)": "https://www.azleg.gov/ars/20/03407.htm",
            "A.R.S. 20-2510(B) (medical director)": "https://www.azleg.gov/ars/20/02510.htm",
        },
        effective="in force, with the individual-review rule from July 1, 2026",
    ),
    # The text leaves out what a missed deadline means. Under 23-99-1116 the
    # request is deemed approved, but the plan may answer the provider's notice
    # by referring the matter to the State Insurance Department instead.
    StateLaw(
        abbr="AR",
        state="Arkansas",
        topic="prior-authorization law",
        text=(
            "For state-regulated plans, public employers' self-funded plans, and "
            "Medicaid managed care run by a health insurer. Once it has all necessary "
            "information, the plan must decide within 2 business days, or 1 business "
            "day if urgent. A denial must be made by a physician licensed in "
            "Arkansas, unless the ordering physician asked for a specialist or "
            "pharmacologist to review the request. An approval covers the whole "
            "course of treatment, though the plan may cap it at one year, and may be "
            "rescinded for medical necessity only with notice to the provider at "
            "least 3 business days before the scheduled date. A plan must pay without "
            "prior authorization for medical-benefit care that is part of a course of "
            "treatment begun before the coverage started, during the first 60 days."
        ),
        sources={
            "Act 510 of 2025 (one-year cap, first 60 days, two-day notice process for deemed approval under 23-99-1116)": "https://www.arkleg.state.ar.us/Acts/FTPDocument?path=%2FACTS%2F2025R%2FPublic%2F&file=510.pdf&ddBienniumSession=2025%2F2025R",
            "Act 575 of 2023, Ark. Code 23-99-1103(8), -1111 (plans covered, who may deny)": "https://www.arkleg.state.ar.us/Acts/FTPDocument?path=%2FACTS%2F2023R%2FPublic%2F&file=575.pdf&ddBienniumSession=2023%2F2023R",
            "Act 1106 of 2015, section 2 (enacted as 23-99-905(a), now Ark. Code 23-99-1105(a): 2 business days)": "https://www.arkleg.state.ar.us/Acts/FTPDocument?path=%2FACTS%2F2015%2FPublic%2F&file=1106.pdf&ddBienniumSession=2015%2F2015R",
            "Act 501 of 2023, Ark. Code 23-99-1106(a) (1 business day if urgent)": "https://www.arkleg.state.ar.us/Acts/FTPDocument?path=%2FACTS%2F2023R%2FPublic%2F&file=501.pdf&ddBienniumSession=2023%2F2023R",
            "Act 815 of 2017, Ark. Code 23-99-1109 (rescinding an approval)": "https://www.arkleg.state.ar.us/Acts/FTPDocument?path=%2FACTS%2F2017R%2FPublic%2F&file=815.pdf&ddBienniumSession=2017%2F2017R",
        },
        effective="in force, with changes effective August 5, 2025",
        medicaid_managed_care=True,
    ),
    # Its reach into Medi-Cal depends on federal approvals, so Medicaid is off.
    StateLaw(
        abbr="CA",
        state="California",
        topic="law barring AI medical-necessity denials",
        text=(
            "An AI, algorithm, or other software tool may not deny, delay, or modify "
            "care based, in whole or in part, on medical necessity. Only a licensed "
            "physician or a licensed health care professional competent in the "
            "clinical issues may make that decision, after considering the requesting "
            "provider's recommendation and the person's clinical history and "
            "individual circumstances. An appeal can ask whether such a tool was "
            "used, which clinician made the decision, and why."
        ),
        sources={
            "Cal. Health & Safety Code 1367.01(k) and Ins. Code 10123.135 (SB 1120 of 2024)": "https://leginfo.legislature.ca.gov/faces/billNavClient.xhtml?bill_id=202320240SB1120",
        },
        effective="effective January 1, 2025",
        effective_date=datetime.date(2025, 1, 1),
    ),
    StateLaw(
        abbr="CO",
        state="Colorado",
        topic="prior-authorization law",
        text=(
            "For state-regulated plans, not Denver Health's HMO or an HMO that "
            "provides most care through one contracted medical group. The plan must "
            "approve, deny or ask for specific missing information on a request for a "
            "service within 5 business days, or 2 business days and no more than 72 "
            "hours if urgent, and to an electronic drug request within 2 business "
            "days. A request is deemed granted if the plan misses the deadline, "
            "unless the provider left a request for more information unanswered for 2 "
            "business days. An approval for a service, not a drug benefit, lasts at "
            "least one calendar year, and an approved service generally may not be "
            "denied retroactively. A physician, or a dentist for dental care, who was "
            "not involved in the denial must evaluate a first-level appeal, "
            "consulting a clinical peer unless they are one."
        ),
        sources={
            "C.R.S. 10-16-112.5(1), (3), (5), 10-16-113(3)(b)(III), 10-16-124.5(2)(a), (6)": "https://leg.colorado.gov/sites/default/files/images/olls/crs2024-title-10.pdf",
            "HB24-1149 (one-year approvals)": "https://leg.colorado.gov/sites/default/files/documents/2024A/bills/sl/2024a_sl_333.pdf",
        },
        effective="in force, with one-year approvals for services from January 1, 2026",
    ),
    # It names some Medicaid behavioral health entities, but the denial rule
    # says "a carrier's", so Medicaid is off.
    StateLaw(
        abbr="CO",
        state="Colorado",
        topic="law on AI in utilization review",
        text=(
            "For state-regulated plans that use AI in utilization review, for actions "
            "on or after January 1, 2027. A medical-necessity denial may not be "
            "issued solely on the output of an AI system. A licensed clinician or "
            "other regulated professional competent to evaluate the clinical issues "
            "must review and approve it. The AI system must use the person's own "
            "clinical history and circumstances, not solely group data."
        ),
        sources={
            "C.R.S. 10-16-112.7(2), (3), (5)(b) (HB26-1139)": "https://leg.colorado.gov/laws/session-laws/HB26-1139/325/download",
        },
        effective="effective January 1, 2027",
        effective_date=datetime.date(2027, 1, 1),
    ),
    StateLaw(
        abbr="CT",
        state="Connecticut",
        topic="utilization-review law",
        text=(
            "For plans regulated by the state's insurance laws. The plan must decide "
            "a nonurgent request within 7 calendar days, and an urgent one within 24 "
            "hours unless needed information is missing. It may extend the 7 days "
            "once, by up to 5 days for causes beyond its control, or by up to 15 days "
            "if the provider says the care is at least three months away. A clinical "
            "peer must evaluate a medical-necessity denial, which since January 1, "
            "2026 generally means someone licensed in the same specialty as the "
            "treating physician, and the peers on an appeal may not have been "
            "involved in the denial. An approval generally lasts at least 60 days, "
            "unless rescinded with at least 3 business days' notice before the "
            "scheduled date."
        ),
        sources={
            "C.G.S. 38a-591a(7), -591c(a)(1), -591d(b), (c), -591e(c)(1)(B), -472g(a)": "https://www.cga.ct.gov/current/pub/chap_700c.htm",
        },
        effective="in force, with the clinical-peer rule from January 1, 2026",
    ),
    # The online code shows the terms for policies from 2027 on.
    StateLaw(
        abbr="DE",
        state="Delaware",
        topic="prior-authorization law",
        text=(
            "For state-regulated plans, not Medicare, Medicaid, other state or "
            "federal government plans, or self-funded ERISA plans. After a complete "
            "request, the plan must decide on a drug within 2 business days and on a "
            "service within 5 business days if sent electronically or 8 if not. For a "
            "policy issued or renewed after December 31, 2026, the service limits "
            "drop to 3 and 5 business days, urgent requests get 24 hours if "
            "electronic or 48 if not, and a denial of a physician's complete request "
            "must be made by a physician who has training or experience in the same "
            "or similar specialty, or who consulted a qualified provider in that "
            "specialty or with experience in the condition. A service is deemed "
            "preauthorized if the plan misses a deadline. An approval may not be "
            "revoked for medical necessity, though a properly noticed policy change "
            "can end it before the care is given. While coverage continues, it "
            "generally lasts a year for a drug and at least 60 days for a service, or "
            "90 under the newer policies."
        ),
        sources={
            "18 Del. C. 3371-3381 (individual policies)": "https://delcode.delaware.gov/title18/c033/sc02/index.html",
            "18 Del. C. 3581-3591 (group policies)": "https://delcode.delaware.gov/title18/c035/sc05/index.html",
        },
        effective="in force, with stronger terms for policies issued or renewed after December 31, 2026",
    ),
    StateLaw(
        abbr="DC",
        state="District of Columbia",
        topic="prior-authorization law",
        text=(
            "For plans regulated by the District. Once it has all required "
            "information, the plan must decide within 24 hours if urgent, and "
            "otherwise 3 business days for a request through its portal or 5 by mail, "
            "phone or fax. A request is deemed approved if the plan misses the "
            "deadline. A denial must be made by a physician licensed in DC, Maryland "
            "or Virginia in the same or a similar specialty, and the reviewer on an "
            "appeal may not have been involved in it. An approval lasts at least a "
            "year, or, for a course of treatment or a chronic condition, as long as "
            "is medically reasonable and necessary. Except for fraud, it may not be "
            "revoked for care given within 45 business days after the person gets "
            "notice of the approval. A new plan must honor an earlier plan's approval "
            "for the first 60 days once it has proof of it."
        ),
        sources={
            "D.C. Code 31-3875.03 (deadlines)": "https://code.dccouncil.gov/us/dc/council/code/sections/31-3875.03",
            "D.C. Code 31-3875.04 (length of approval)": "https://code.dccouncil.gov/us/dc/council/code/sections/31-3875.04",
            "D.C. Code 31-3875.06 (who may deny or review an appeal)": "https://code.dccouncil.gov/us/dc/council/code/sections/31-3875.06",
            "D.C. Code 31-3875.07 (new plan)": "https://code.dccouncil.gov/us/dc/council/code/sections/31-3875.07",
            "D.C. Code 31-3875.08(a) (missed deadline)": "https://code.dccouncil.gov/us/dc/council/code/sections/31-3875.08",
        },
    ),
    StateLaw(
        abbr="GA",
        state="Georgia",
        topic="AI utilization-review oversight law",
        text=(
            "An AI or other software tool may not issue a denial until a qualified "
            "person has done a utilization review with a clinical peer taking part, "
            "and it may not override the clinical peer's judgment. It starts January "
            "1, 2027, so it does not help with an earlier denial. An appeal can ask "
            "who the clinical peer was and for their reasoning."
        ),
        sources={
            "O.C.G.A. 33-46-7.1 (SB 444 of 2026)": "https://gov.georgia.gov/document/2026-signed-legislation/sb-444/download",
        },
        effective="effective January 1, 2027",
        effective_date=datetime.date(2027, 1, 1),
    ),
    StateLaw(
        abbr="ID",
        state="Idaho",
        topic="managed care prior-authorization law",
        text=(
            "For managed care plans, not Medicaid or self-funded ERISA plans. The "
            "plan must respond to a nonemergency request within 2 business days after "
            "it has complete medical information, unless exceptional circumstances "
            "call for longer. Once the approved service is provided, the approval is "
            "final except for fraud, misrepresentation, unpaid premiums, exhausted "
            "benefits or lost coverage. A medical-necessity or experimental denial "
            "must be open to timely review by a licensed physician, peer provider or "
            "peer panel."
        ),
        sources={
            "Idaho Code 41-3930": "https://legislature.idaho.gov/statutesrules/idstat/Title41/T41CH39/SECT41-3930/",
            "Idaho Code 41-3932 (plans left out)": "https://legislature.idaho.gov/statutesrules/idstat/Title41/T41CH39/SECT41-3932/",
        },
    ),
    # The official page could not be opened, so this rests on the KFF tracker,
    # which is listed first as the source shown to people, and stays general.
    StateLaw(
        abbr="IL",
        state="Illinois",
        topic="law restricting AI as the sole basis for a medical-necessity denial",
        text=(
            "Illinois law says AI or an algorithm may not be the only basis for a "
            "medical-necessity or utilization-review denial, and a qualified human "
            "clinician must make the decision. An appeal can ask for confirmation "
            "that a human reviewer looked at the person's full clinical picture."
        ),
        sources={
            "KFF tracker of state AI laws, April 2026": "https://www.kff.org/patient-consumer-protections/regulation-of-ai-in-prior-authorization-and-claims-review-a-look-at-federal-and-state-consumer-protections/",
            "215 ILCS 134/85 (P.A. 103-0656; page not opened)": "https://www.ilga.gov/Documents/legislation/ilcs/documents/021501340K85.htm",
        },
        effective="effective January 1, 2025",
    ),
    StateLaw(
        abbr="IN",
        state="Indiana",
        topic="law restricting AI as the sole basis for claim downcoding",
        text=(
            "An insurer may not use an automated tool, including AI, as the only "
            "basis for downcoding a claim over medical necessity (paying it at a "
            "lower level) unless one of its employees or contractors reviewed the "
            "medical record. If a claim is downcoded, the insurer must give the "
            "provider the specific reason, the clinical criteria used, and the "
            "original and revised codes. It must also disclose when AI was used to "
            "downcode a claim or deny prior authorization. An appeal can ask whether "
            "that review happened and whether AI was used."
        ),
        sources={
            "Ind. Code 27-1-52-0.3, -9, -11 (HB 1271 of 2026)": "https://iga.in.gov/ic/2026/Title_27/Article_1/Chapter_52.pdf",
        },
        effective="effective July 1, 2026",
        effective_date=datetime.date(2026, 7, 1),
    ),
    StateLaw(
        abbr="IN",
        state="Indiana",
        topic="prior-authorization deadlines and continuity law",
        text=(
            "A plan must answer a prior authorization request within 24 hours if it "
            "is urgent and 48 hours if not (or for a prescription drug), leaving out "
            "weekends and legal holidays. If it misses the deadline, the care counts "
            "as authorized. A clinical peer must make any medical-necessity denial, "
            "with specific reasons and suggested alternatives. An approval lasts at "
            "least one year if care starts within 45 business days, and a new plan "
            "that covers the service must honor an approval from the old plan for at "
            "least the first 90 days, once it has the paperwork. The first 12 "
            "physical therapy or chiropractic visits for a new problem need no prior "
            "authorization, except in Medicaid and state employee plans. It does not "
            "cover dental, vision, cosmetic surgery or step-therapy exception "
            "requests, and local government employer plans may be exempt from this "
            "law. In Medicaid it reaches managed care plans, not fee-for-service or "
            "the Pathways for Aging and Health and Wellness waivers."
        ),
        sources={
            "Ind. Code 27-1-37.5-1, -4, -5, -13.7, -20, -23, -25 to -28": "https://iga.in.gov/ic/2026/Title_27/Article_1/Chapter_37.5.pdf",
        },
        effective="effective July 1, 2025",
        effective_date=datetime.date(2025, 7, 1),
        medicaid_managed_care=True,
    ),
    StateLaw(
        abbr="IA",
        state="Iowa",
        topic="prior-authorization law",
        text=(
            "For health care services, not prescription drugs or dental care: a plan "
            "must decide within 48 hours of an urgent request and 10 calendar days of "
            "a nonurgent one (15 for complex cases or unusually high volume). Since "
            "July 1, 2026, AI may not be the only basis for denying, delaying or "
            "downgrading a request based on medical necessity. An approval lasts at "
            "least 90 days in the same plan and generally cannot be taken back after "
            "the care is given."
        ),
        sources={
            "Iowa Code 514F.8": "https://www.legis.iowa.gov/docs/code/514F.8.pdf",
        },
        effective="in force, with the AI limit effective July 1, 2026",
    ),
    # KRS 304.17A-611 (retrospective denial) does not reach Medicaid.
    StateLaw(
        abbr="KY",
        state="Kentucky",
        topic="prior-authorization law",
        text=(
            "For state-regulated plans and Medicaid managed care plans. Once it has "
            "all necessary information, the plan must decide within 5 days, or 24 "
            "hours if urgent, which includes requests for hospitalization and "
            "outpatient surgery. A missed deadline counts as a prior authorization, "
            "unless documented circumstances were beyond the insurer's control. Only "
            "a licensed physician may deny (a Kentucky chiropractor or optometrist "
            "for care by one), of the same or similar specialty as the ordering "
            "provider when possible. A drug approval for ongoing maintenance therapy "
            "lasts up to a year and covers dose changes, with exceptions such as "
            "opioids and benzodiazepines."
        ),
        sources={
            "KRS 304.17A-607 (deadlines, who may deny)": "https://apps.legislature.ky.gov/law/statutes/statute.aspx?id=57342",
            "KRS 304.17A-600 (what counts as urgent)": "https://apps.legislature.ky.gov/law/statutes/statute.aspx?id=57341",
            "KRS 304.17A-167 (drug approvals)": "https://apps.legislature.ky.gov/law/statutes/statute.aspx?id=49552",
            "KRS 205.522 (Medicaid managed care)": "https://apps.legislature.ky.gov/law/statutes/statute.aspx?id=58254",
        },
        medicaid_managed_care=True,
    ),
    # Medicaid has its own statute, R.S. 46:460.74, not described here.
    StateLaw(
        abbr="LA",
        state="Louisiana",
        topic="prior-authorization law",
        text=(
            "For plans regulated by the state's insurance laws, not Medicaid. The "
            "plan must decide within 5 business days of a standard request or 2 "
            "business days of an expedited one, or, if it asked for more information, "
            "within 5 business days (48 hours if expedited) of getting it. If it "
            "misses the deadline, it may not deny the claim for lack of prior "
            "authorization, which does not settle whether the care is medically "
            "necessary. When the provider asks for a peer review, the reviewer must "
            "have a similar background or be in the same or a similar specialty. An "
            "approval lasts at least 3 months, and a claim for an approved service "
            "may be denied only for listed reasons."
        ),
        sources={
            "La. R.S. 22:1260.44(B), (G) (deadlines)": "https://legis.la.gov/legis/Law.aspx?d=1337075",
            "La. R.S. 22:1260.46(C) (peer review)": "https://legis.la.gov/legis/Law.aspx?d=1337078",
            "La. R.S. 22:1260.47 (length of approval)": "https://legis.la.gov/legis/Law.aspx?d=1337079",
        },
    ),
    StateLaw(
        abbr="ME",
        state="Maine",
        topic="prior-authorization law",
        text=(
            "For state-regulated plans, not self-funded ERISA plans. The plan must "
            "answer a nonemergency request within 72 hours or 2 business days, "
            "whichever is less, with the same time again after it receives "
            "information it asked for or says it needs an outside consultation. A "
            "request is granted if the plan misses the deadline. An approved service "
            "may not be denied afterward unless the plan was given fraudulent or "
            "materially incorrect information. An appeal must be decided by a "
            "clinical peer, board certified in the same or similar specialty. A "
            "replacement plan must honor an earlier drug approval until it reviews it "
            "with the prescriber, and for up to 6 months if the prescriber takes part "
            "in that review and asks for it to continue, if the new policy covers the "
            "drug."
        ),
        sources={
            "24-A M.R.S. 4304(2), (4), (7)": "https://legislature.maine.gov/statutes/24-A/title24-Asec4304.html",
            "24-A M.R.S. 4303(7-A) (new plan)": "https://legislature.maine.gov/statutes/24-A/title24-Asec4303.html",
            "24-A M.R.S. 4301-A (clinical peer)": "https://legislature.maine.gov/statutes/24-A/title24-Asec4301-A.html",
        },
    ),
    StateLaw(
        abbr="MD",
        state="Maryland",
        topic="law on AI in utilization review",
        text=(
            "An AI tool, algorithm or other software may not deny, delay or change "
            "health care services, or replace the health care provider who makes the "
            "decision. Such a tool must look at the person's own clinical history, "
            "circumstances or record, not only at group data. An appeal can ask "
            "whether a tool was used, which clinician made the decision, and why."
        ),
        sources={
            "Md. Code, Ins. 15-10B-05.1(b), (c), (d) (HB 820 of 2025, ch. 747)": "https://mgaleg.maryland.gov/2025RS/chapters_noln/Ch_747_hb0820T.pdf",
        },
        effective="effective October 1, 2025",
        effective_date=datetime.date(2025, 10, 1),
    ),
    StateLaw(
        abbr="MA",
        state="Massachusetts",
        topic="prior-authorization regulation (211 CMR 52.07)",
        text=(
            "For fully insured Massachusetts plans. In network, no prior "
            "authorization may be required for primary, urgent, preventive, maternity "
            "or unscheduled inpatient acute care; vaccinations; physical, "
            "occupational or speech therapy; outpatient substance use treatment; "
            "drugs for serious persistent mental illness; the chronic-condition drugs "
            "the state's statutes identify; or imaging to stage or monitor a "
            "confirmed cancer, though the state can approve a temporary exception for "
            "some of these. Emergency care needs none in or out of network. Otherwise "
            "the plan has 2 working days after it has all necessary information, or "
            "24 hours when the provider asks electronically and documents serious "
            "jeopardy, and a request made on the state's form is deemed granted if "
            "the plan misses the deadline. A denial must be made by someone licensed "
            "in the appropriate specialty. An approval lasts at least 90 days or to "
            "the end of the benefit year, whichever is earlier, or for the whole "
            "course of treatment for a chronic condition stable on an evidence-based "
            "treatment plan. A new plan must honor an earlier approval of a covered "
            "benefit for 90 days. Insurers are phasing these rules in under plans the "
            "state approves, so some may not have started, and an appeal can ask "
            "whether the plan has."
        ),
        sources={
            "211 CMR 52.07(3)(d), (4), (5)": "https://www.sec.state.ma.us/reg_pub/pdf/200/211052.pdf",
            "Division of Insurance Filing Guidance Notice 2026-I (phase-in)": "https://www.mass.gov/doc/filing-guidance-notice-2026-i-filings-to-implement-amendments-to-211-cmr-5200-associated-with-prospective-review/download",
            "Division of Insurance Filing Guidance Notice 2026-L (inpatient care)": "https://www.mass.gov/doc/filing-guidance-notice-2026-l-filings-to-implement-amendments-to-211-cmr-52075/download",
        },
        effective="effective June 5, 2026",
    ),
    StateLaw(
        abbr="MI",
        state="Michigan",
        topic="prior-authorization law",
        text=(
            "For insured plans and the self-funded plans of the state and local "
            "governments, not Medicaid. A request sent through the plan's electronic "
            "process is considered granted if the plan does not grant it, deny it or "
            "ask for more information within 7 calendar days, or 72 hours when the "
            "provider certifies it as urgent. A denial must be made by a licensed "
            "physician, or for a drug a pharmacist or physician. A denial may be "
            "upheld on appeal only after review by a physician board certified or "
            "eligible in the same specialty, or a similar one if none can be found in "
            "time. An approval lasts at least 60 days or as long as is clinically "
            "appropriate, whichever is later."
        ),
        sources={
            "MCL 500.2212e(5), (6), (9)-(12), (17)(d)": "https://www.legislature.mi.gov/Laws/MCL?objectName=mcl-500-2212e",
        },
    ),
    StateLaw(
        abbr="MN",
        state="Minnesota",
        topic="prior-authorization law",
        text=(
            "For state-regulated plans and Medicaid managed care plans. The plan must "
            "decide a standard request within 5 business days, if it has the "
            "information it reasonably needs, and an expedited one within 48 hours "
            "that include a business day. A medical-necessity denial must generally "
            "come from a Minnesota-licensed physician in the same or a similar "
            "specialty, but a drug denial may come from a competent licensed "
            "pharmacist or physician, and mental health and substance use care and "
            "some small insurers follow different rules. An approval may not be "
            "revoked except for fraud, misinformation or conflict with law, and for a "
            "chronic condition it does not expire unless the standard of treatment "
            "changes. Except for medication, no prior authorization may be required "
            "for outpatient mental health or substance use treatment, or for "
            "cancer-fighting treatment consistent with National Comprehensive Cancer "
            "Network guidelines. A new insurer that uses a different review company "
            "must honor a documented earlier approval for at least the first 60 days."
        ),
        sources={
            "Minn. Stat. 62M.05 subd. 3a, 3b (deadlines)": "https://www.revisor.mn.gov/statutes/cite/62M.05",
            "Minn. Stat. 62M.07 subd. 2, 3, 5 (no authorization, revoking, chronic conditions)": "https://www.revisor.mn.gov/statutes/cite/62M.07",
            "Minn. Stat. 62M.09 subd. 3 (who may deny)": "https://www.revisor.mn.gov/statutes/cite/62M.09",
            "Minn. Stat. 62M.17 subd. 1 (new plan)": "https://www.revisor.mn.gov/statutes/cite/62M.17",
            "Minn. Stat. 62M.01 subd. 3(b) (Medicaid managed care)": "https://www.revisor.mn.gov/statutes/cite/62M.01",
        },
        effective="in force, with the chronic-condition and no-authorization rules for plans issued or renewed from January 1, 2026",
        effective_date=datetime.date(2026, 1, 1),
        medicaid_managed_care=True,
    ),
    StateLaw(
        abbr="MN",
        state="Minnesota",
        topic="law on automated denials",
        text=(
            "For state-regulated plans and Medicaid managed care plans, if the plan "
            "was issued or renewed on or after January 1, 2027. A denial may not be "
            "made by automated processing alone. An appropriate health professional "
            "has to review it first."
        ),
        sources={
            "Minn. Stat. 62M.09 subd. 3(f)": "https://www.revisor.mn.gov/statutes/cite/62M.09",
            "Laws 2026 ch. 124, art. 3, s. 6 (start date)": "https://www.revisor.mn.gov/laws/2026/0/Session+Law/Chapter/124/",
        },
        effective="effective January 1, 2027",
        effective_date=datetime.date(2027, 1, 1),
        medicaid_managed_care=True,
    ),
    StateLaw(
        abbr="MS",
        state="Mississippi",
        topic="prior-authorization law",
        text=(
            "For insured plans and Medicaid managed care plans, not self-funded ERISA "
            "plans. Once it has all necessary information, the plan must decide "
            "within 7 calendar days, 2 business days for a drug, or 48 hours if "
            "urgent, and a service is automatically deemed authorized if the plan "
            "misses the deadline. When a physician or a physician's representative "
            "appeals, the appeal must be reviewed by a physician board certified in "
            "the relevant specialty who was not directly involved in the denial. An "
            "approval may not be revoked while it is valid. It lasts 6 months, or "
            "until the treatment ends or the policy renews if sooner; for a chronic "
            "condition it lasts 12 months, or the length of the treatment if shorter. "
            "Those periods do not cover benzodiazepines or Schedule II narcotics. A "
            "new plan must honor a documented earlier approval for at least the first "
            "90 days, subject to its coverage terms."
        ),
        sources={
            "SB 2140 of 2024, sections 3, 7, 8, 10, 12-16; Miss. Code 83-9-6.3 brings in Medicaid": "https://billstatus.ls.state.ms.us/documents/2024/pdf/SB/2100-2199/SB2140SG.pdf",
        },
        medicaid_managed_care=True,
    ),
    StateLaw(
        abbr="MO",
        state="Missouri",
        topic="utilization-review law",
        text=(
            "For plans regulated by the state's insurance laws. The plan must decide "
            "on proposed care within 36 hours, including one working day, of having "
            "all necessary information, or within 30 working days for care already "
            "given. A licensed clinical peer, in the same or a similar specialty, "
            "must evaluate whether a denial is clinically appropriate. An approval "
            "may not be revoked or restricted within 45 working days after the "
            "provider receives it while the person is enrolled, or generally after "
            "the care is given."
        ),
        sources={
            "RSMo 376.1363.2, .4, .7 (deadlines, 45-day protection)": "https://revisor.mo.gov/main/OneSection.aspx?section=376.1363",
            "RSMo 376.1361.2, .13 (who may deny, revoking)": "https://revisor.mo.gov/main/OneSection.aspx?section=376.1361",
            "RSMo 376.1350(5) (clinical peer)": "https://revisor.mo.gov/main/OneSection.aspx?section=376.1350",
        },
    ),
    StateLaw(
        abbr="MT",
        state="Montana",
        topic="utilization-review law",
        text=(
            "For plans regulated by the state's insurance laws. The plan must decide "
            "a request made before care within 7 business days, or 48 hours if "
            "urgent, unless it lacks needed information; one extension is allowed for "
            "a nonurgent request. A review of care already given may take 30 days. If "
            "it does not follow the process, a person may generally go straight to "
            "external review. Only a physician whose specialty focuses on the "
            "condition may review a grievance. An approval lasts at least 6 months, "
            "or 12 for a chronic condition, unless safety concerns or FDA guidance "
            "call for less, and generally may not be rescinded after the service. A "
            "new plan must honor a documented earlier approval for at least the first "
            "3 months if it covers the service."
        ),
        sources={
            "MCA 33-32-211 (deadlines)": "https://mca.legmt.gov/bills/mca/title_0330/chapter_0320/part_0020/section_0110/0330-0320-0020-0110.html",
            "MCA 33-32-212 (urgent)": "https://mca.legmt.gov/bills/mca/title_0330/chapter_0320/part_0020/section_0120/0330-0320-0020-0120.html",
            "MCA 33-32-208(5) (external review)": "https://mca.legmt.gov/bills/mca/title_0330/chapter_0320/part_0020/section_0080/0330-0320-0020-0080.html",
            "MCA 33-32-210 (who reviews a grievance)": "https://mca.legmt.gov/bills/mca/title_0330/chapter_0320/part_0020/section_0100/0330-0320-0020-0100.html",
            "MCA 33-32-107 (length of approval)": "https://mca.legmt.gov/bills/mca/title_0330/chapter_0320/part_0010/section_0070/0330-0320-0010-0070.html",
            "MCA 33-32-108 (rescinding)": "https://mca.legmt.gov/bills/mca/title_0330/chapter_0320/part_0010/section_0080/0330-0320-0010-0080.html",
            "MCA 33-32-209 (new plan)": "https://mca.legmt.gov/bills/mca/title_0330/chapter_0320/part_0020/section_0090/0330-0320-0020-0090.html",
        },
        effective="in force, with changes effective January 1, 2026",
        effective_date=datetime.date(2026, 1, 1),
    ),
    StateLaw(
        abbr="NE",
        state="Nebraska",
        topic="prior-authorization transparency law",
        text=(
            "Once it has the information it needs, a plan must decide within 7 days, "
            "or 72 hours for urgent care (48 hours from January 1, 2028), and a "
            "service counts as authorized if the plan misses that deadline. No prior authorization may be required for "
            "emergency care. AI may not be the only basis for denying, delaying or "
            "changing care for medical necessity. An approval lasts at least a year, "
            "with exceptions for hospital stays and some drugs, and may not be "
            "revoked for care given within 60 days of the approval while the person "
            "is eligible. A new plan must honor a documented earlier approval for the "
            "first 60 days."
        ),
        sources={
            "LB 77 of 2025, sections 4, 7-12 and 17": "https://nebraskalegislature.gov/FloorDocs/109/PDF/Slip/LB77.pdf",
        },
        effective="effective January 1, 2026",
        effective_date=datetime.date(2026, 1, 1),
    ),
    # Medicaid's parallel rule (NRS 422.3072) has no deemed approval.
    StateLaw(
        abbr="NV",
        state="Nevada",
        topic="prior-authorization law",
        text=(
            "For state-regulated policies issued or renewed on or after January 1, "
            "2026, not Medicaid or the state employees' managed care plans. The plan "
            "must respond within 2 business days after it receives a request, or a "
            "longer time that national operating rules allow, but never more than 7 "
            "calendar days. A request is deemed approved if the plan misses the "
            "deadline. No prior authorization may be required for outpatient "
            "substance use treatment, recommended preventive care, or glucose test "
            "strips for diabetes. In a managed care plan, a denial must be made by a "
            "Nevada-licensed physician or dentist with the expertise to evaluate the "
            "condition who has reviewed the medical records."
        ),
        sources={
            "NRS 687B.960-.990": "https://www.leg.state.nv.us/nrs/nrs-687b.html",
            "NRS 695G.150 (who may deny in managed care)": "https://www.leg.state.nv.us/nrs/nrs-695g.html",
        },
        effective="effective January 1, 2026",
        effective_date=datetime.date(2026, 1, 1),
    ),
    StateLaw(
        abbr="NJ",
        state="New Jersey",
        topic="prior-authorization law",
        text=(
            "For state-regulated plans, not Medicaid or Medicare Advantage. The plan "
            "must make any denial of a planned service within 9 days if requested "
            "through its portal or 12 days on paper, an urgent request within 72 "
            "hours, and care for someone already in a hospital within 24 hours, with "
            "more time after it asks for missing information. A drug under the "
            "pharmacy benefit that was requested electronically in the standard "
            "format gets a response within 72 hours, or 24 hours if urgent, of the "
            "plan having the necessary information. A service is automatically deemed "
            "authorized if the plan misses the deadline, but a request is treated as "
            "withdrawn if the provider does not answer the plan's request for needed "
            "information within 72 hours. A physician must make the denial, and the "
            "one on an appeal must have same or similar specialty experience and not "
            "have been involved in it. An approval for a chronic or long-term "
            "condition generally lasts 180 days, and a new plan must honor a "
            "documented earlier approval for at least the first 60 days."
        ),
        sources={
            "N.J.S.A. 17B:30-55.3, .6, .7, .8, .10-.12, .15 (P.L. 2023, c. 296)": "https://pub.njleg.state.nj.us/Bills/2022/PL23/296_.HTM",
        },
        effective="effective January 1, 2025",
    ),
    StateLaw(
        abbr="NM",
        state="New Mexico",
        topic="prior-authorization law",
        text=(
            "For state-regulated plans, public employers' self-insured plans, and "
            "Medicaid managed care plans; it is not settled that the drug rules here "
            "reach Medicaid. Once it has the supporting documentation, the plan must "
            "decide within 7 days, or 24 hours when a health care professional states "
            "that delay could cause serious harm or severe pain, and the request is "
            "deemed granted if it misses the deadline. A request that software holds "
            "or denies for medical necessity must go to a health care professional "
            "who knows the condition, or consults a specialist who does, for the "
            "final decision, except for some drugs not on the formulary. For policies "
            "entered into, offered or issued since July 1, 2025, an FDA-approved drug "
            "for cancer, an autoimmune disorder, a rare disease or a substance use "
            "disorder needs no prior authorization if a health care professional in "
            "the same or a similar specialty that typically manages the condition has "
            "found it medically necessary, unless a generic, biosimilar or "
            "interchangeable biologic is available. Policies from January 1, 2027 get "
            "a 3 business day limit for drugs."
        ),
        sources={
            "SB 39 of 2025, NMSA 59A-22B-5, -8": "https://www.nmlegis.gov/Sessions/25%20Regular/final/SB0039.PDF",
            "SB 188 of 2019, sections 1 and 2 (public employers, Medicaid)": "https://www.nmlegis.gov/Sessions/19%20Regular/final/SB0188.PDF",
            "SB 20 of 2026 (3 business days for drugs)": "https://www.nmlegis.gov/Sessions/26%20Regular/final/SB0020.PDF",
        },
        medicaid_managed_care=True,
    ),
    StateLaw(
        abbr="NY",
        state="New York",
        topic="utilization-review law",
        text=(
            "For plans regulated by the state's insurance laws. The plan must decide "
            "a prior authorization request within 3 business days of having the "
            "necessary information. A missed deadline at that stage counts as a "
            "denial that can be appealed, not as an approval, except that a request "
            "to override step therapy is treated as granted if the plan misses its "
            "deadline (72 hours after receiving the supporting documentation, or 24 "
            "hours if the person's health is in serious jeopardy). An internal appeal "
            "must be decided within 30 days of having the necessary information, or 2 "
            "business days if expedited, and if the plan misses that deadline the "
            "denial is deemed reversed. Only a clinical peer may deny for medical "
            "necessity, and a different one must review the appeal. The plan must pay "
            "for care it pre-authorized, with listed exceptions."
        ),
        sources={
            "N.Y. Ins. Law 4903(a)(2), (b)(1), (c-1), (c-2), (g)": "https://www.nysenate.gov/legislation/laws/ISC/4903",
            "N.Y. Ins. Law 4904(b), (c), (d), (e) (appeals)": "https://www.nysenate.gov/legislation/laws/ISC/4904",
            "N.Y. Ins. Law 4900(b) (clinical peer)": "https://www.nysenate.gov/legislation/laws/ISC/4900",
            "N.Y. Ins. Law 3238(a) (paying for approved care)": "https://www.nysenate.gov/legislation/laws/ISC/3238",
        },
    ),
    StateLaw(
        abbr="NY",
        state="New York",
        topic="law on repeat reviews for chronic conditions",
        text=(
            "For state-regulated policies issued, renewed or changed on or after "
            "January 1, 2027. For an outpatient course of treatment for a chronic "
            "condition, the plan may not review it more than once a year after "
            "approving it, unless the person's provider recommends a change in the "
            "treatment. New treatment or tests outside the approved course may still "
            "need approval."
        ),
        sources={
            "N.Y. Ins. Law 4905(f) (L. 2026 ch. 58, part HH)": "https://nyassembly.gov/leg/?default_fld=&leg_video=&bn=S09008&term=2025&Summary=Y&Actions=Y&Text=Y",
        },
        effective="effective January 1, 2027",
        effective_date=datetime.date(2027, 1, 1),
    ),
    StateLaw(
        abbr="NC",
        state="North Carolina",
        topic="utilization-review law",
        text=(
            "For plans regulated by the state's insurance laws, not Medicaid. The "
            "plan must decide within 3 business days of having all necessary "
            "information for review before or during care, or 30 days for care "
            "already given. A medical doctor licensed in North Carolina must evaluate "
            "whether a denial is clinically appropriate, and a different one must "
            "evaluate the appeal. The denial notice must give all the reasons, "
            "including the clinical rationale, and how to ask for the criteria used. "
            "A standard appeal must be decided within 30 days."
        ),
        sources={
            "N.C.G.S. 58-50-61(a), (d), (f), (g), (h), (j), (k)": "https://www.ncleg.gov/EnactedLegislation/Statutes/HTML/BySection/Chapter_58/GS_58-50-61.html",
        },
    ),
    StateLaw(
        abbr="ND",
        state="North Dakota",
        topic="prior-authorization reform law",
        text=(
            "Once a plan has the information it needs, it must decide a prior "
            "authorization request within seven calendar days, or 72 hours if it is "
            "urgent. If it misses the deadline, the care counts as authorized. A "
            "licensed physician or pharmacist with experience treating the condition "
            "must make any denial, and a physician, or a pharmacist for a drug, who "
            "was not involved in the denial must review the appeal. An approval lasts "
            "at least six months, or 12 months for a chronic or long-term condition, "
            "and a new plan that covers the service must honor an approval from the "
            "old plan for at least the first 60 days, once it has the paperwork. "
            "Medicaid and the state public employees retirement system plans are "
            "exempt."
        ),
        sources={
            "N.D.C.C. 26.1-36.12-01, -03 to -06, -10 to -13": "https://ndlegis.gov/cencode/t26-1c36-12.pdf",
        },
        effective="effective January 1, 2026",
        effective_date=datetime.date(2026, 1, 1),
    ),
    # Medicaid has its own statute, R.C. 5160.34, not described here.
    StateLaw(
        abbr="OH",
        state="Ohio",
        topic="prior-authorization law",
        text=(
            "For insured plans and public employee plans. The plan must answer an "
            "electronic request, other than for emergency services, within 10 "
            "calendar days, or 48 hours if urgent, and give the specific reason for a "
            "denial. An appeal must be considered in the same time, between the "
            "requesting provider and a clinical peer in the same or a similar "
            "specialty. An approval for a chronic-condition drug lasts up to 12 "
            "months, with exceptions such as opioids. An approval may not be denied "
            "retroactively if the care was given as approved and the person's "
            "eligibility and condition had not changed, except for fraudulent or "
            "materially incorrect information."
        ),
        sources={
            "R.C. 3923.041(B)(4), (6), (12), (C)": "https://codes.ohio.gov/ohio-revised-code/section-3923.041",
            "R.C. 1751.72 (HMOs)": "https://codes.ohio.gov/ohio-revised-code/section-1751.72",
        },
    ),
    StateLaw(
        abbr="OK",
        state="Oklahoma",
        topic="prior-authorization law",
        text=(
            "For insured plans and the state employees' plan, for services rather "
            "than prescription drugs, and not Medicaid. Once it has all necessary "
            "information, the plan must decide within 7 days, or 72 hours if urgent. "
            "If the provider sent that information through the plan's own prior "
            "authorization system, a missed deadline means the service is deemed "
            "authorized. A physician or licensed mental health professional must make "
            "a denial, and an appeal needs a reviewer in the same or a similar "
            "specialty who was not involved in it. An approval may not be revoked for "
            "care given within 45 business days while the person is eligible, and for "
            "a chronic condition, other than for inpatient care, lasts at least 6 "
            "months unless the criteria change. A new plan must honor a documented "
            "earlier approval for at least the first 60 days."
        ),
        sources={
            "36 O.S. 6570.3, .4, .6, .8-.10 (HB 3190 of 2024)": "https://www.oklegislature.gov/cf_pdf/2023-24%20ENR/hB/HB3190%20ENR.PDF",
        },
        effective="effective January 1, 2025",
    ),
    StateLaw(
        abbr="OK",
        state="Oklahoma",
        topic="prescription-drug prior-authorization law",
        text=(
            "For insured plans, the state employees' plan and Medicaid managed care "
            "plans under the Oklahoma Medicaid State Plan, for prescription drugs "
            "only. Once it has all necessary information, the plan must decide within "
            "4 business days, or 24 hours if urgent. If the provider sent that "
            "information through the plan's own prior authorization system, a missed "
            "deadline means the drug is deemed authorized. A denial must list covered "
            "alternatives. An approval for a chronic condition lasts 3 years in the "
            "same plan unless the criteria change or the plan drops the drug or moves "
            "it to a less preferred tier, except for opioids, other controlled "
            "substances and weight-loss drugs. A new plan must honor a documented "
            "earlier approval for at least the first 60 days. The 3-year and 60-day "
            "rules give way where they conflict with the Medicaid State Plan."
        ),
        sources={
            "36 O.S. 6570.52-.54, .56, .57, .59 (search the title for the section)": "https://www.oklegislature.gov/OK_Statutes/CompleteTitles/os36.rtf",
        },
        effective="effective November 1, 2025",
        effective_date=datetime.date(2025, 11, 1),
        medicaid_managed_care=True,
    ),
    StateLaw(
        abbr="OR",
        state="Oregon",
        topic="prior-authorization law",
        text=(
            "For state-regulated plans, not self-funded ERISA plans. The plan must "
            "decide a nonemergency request within 2 business days of receiving it, "
            "with more time only if it asks in writing for missing information. A "
            "physician licensed in Oregon must make the final recommendation, and a "
            "denial must give a specific reason based on evidence-based, "
            "peer-reviewed literature or quote the policy language relied on. Except "
            "for misrepresentation, an approval binds the plan on coverage and "
            "medical necessity if obtained no more than 60 days before the service, "
            "or 5 business days for eligibility. While the person stays enrolled, "
            "approval of a treatment other than a drug binds the plan for the "
            "reasonable length of the treatment or 60 days after it begins, whichever "
            "is later, and approval of a qualifying maintenance drug binds it for a "
            "year unless a generic or equivalent is available. A request for a step "
            "therapy exception is deemed granted if the plan does not act in time."
        ),
        sources={
            "ORS 743B.420, 743B.423(2), 743B.602(2)(d)": "https://www.oregonlegislature.gov/bills_laws/ors/ors743B.html",
        },
    ),
    StateLaw(
        abbr="PA",
        state="Pennsylvania",
        topic="prior-authorization law",
        text=(
            "For insured plans and Medicaid and CHIP managed care plans. An insured "
            "plan must decide within 15 days, with more time if it promptly asked for "
            "missing information, or within 72 hours if urgent. For a drug it has 2 "
            "business days and no more than 72 hours, or 24 hours if urgent. A "
            "Medicaid or CHIP managed care plan must decide within 2 business days of "
            "having the information it reasonably needs. Other than for an "
            "administrative reason, a request may be denied only on review by a "
            "licensed provider with experience in the same or a similar specialty, or "
            "one consulting such a provider. The decision must give its basis and "
            "clinical rationale in writing, and the plan must consider the medical "
            "evidence the provider submitted."
        ),
        sources={
            "Act 146 of 2022, sections 2102, 2152(a)(6), 2155(a)(1), (d)(1), (h), (i)": "https://www.palegis.us/statutes/unconsolidated/law-information/view-statute?txtType=PDF&SessYr=2022&ActNum=0146.&SessInd=0",
        },
        effective="effective January 1, 2024",
        medicaid_managed_care=True,
    ),
    StateLaw(
        abbr="RI",
        state="Rhode Island",
        topic="utilization-review law",
        text=(
            "For plans regulated by the state's insurance laws. A plan may not "
            "require prior authorization for care, other than prescription drugs, "
            "that a primary care provider credentialed with the plan orders in the "
            "normal course of primary care. That rule began October 1, 2025 and "
            "expires October 1, 2028. Otherwise the plan must decide within 15 "
            "calendar days, with one extension in special circumstances, or 72 hours "
            "if urgent, and the clock pauses while it waits for information it asked "
            "for. An appeal on medical judgment needs a reviewer in the same or a "
            "similar specialty who was not involved in the denial. Approved care may "
            "not be denied afterward unless the approval rested on inaccurate "
            "information or the care did not follow the submitted plan, and coverage "
            "of ongoing treatment continues during an appeal."
        ),
        sources={
            "R.I. Gen. Laws 27-18.9-16 (primary care, expires 2028)": "http://webserver.rilegislature.gov/Statutes/TITLE27/27-18.9/27-18.9-16.htm",
            "R.I. Gen. Laws 27-18.9-6 (deadlines)": "http://webserver.rilegislature.gov/Statutes/TITLE27/27-18.9/27-18.9-6.htm",
            "R.I. Gen. Laws 27-18.9-5(b) (later denial)": "http://webserver.rilegislature.gov/Statutes/TITLE27/27-18.9/27-18.9-5.htm",
            "R.I. Gen. Laws 27-18.9-7 (appeals)": "http://webserver.rilegislature.gov/Statutes/TITLE27/27-18.9/27-18.9-7.htm",
        },
        effective="in force, with the primary care rule from October 1, 2025",
    ),
    StateLaw(
        abbr="SD",
        state="South Dakota",
        topic="utilization-review law",
        text=(
            "For plans regulated by the state's insurance laws. The plan must decide "
            "within 15 days of a request, with one 15-day extension for reasons "
            "beyond its control, or 24 hours if urgent and the plan has enough "
            "information. A licensed, clinically qualified provider must evaluate a "
            "denial, and an appeal needs providers with experience in the field who "
            "were not involved in it. If the plan cuts short ongoing care it had "
            "approved, coverage continues until the internal review is decided. A "
            "step therapy exception request is deemed granted if the plan does not "
            "act in time."
        ),
        sources={
            "SDCL 58-17H-18, -28, -29, -43, -55": "https://sdlegislature.gov/Statutes/58-17H",
            "SDCL 58-17I-7, -12 (appeals)": "https://sdlegislature.gov/Statutes/58-17I",
        },
    ),
    StateLaw(
        abbr="TN",
        state="Tennessee",
        topic="prior-authorization law",
        text=(
            "For insured plans and state employee plans, not TennCare, CoverKids or "
            "self-funded ERISA plans. A request sent electronically is deemed "
            "approved if the plan does not decide it, or ask for the information it "
            "needs, within 7 calendar days, or 72 hours and in some cases one more "
            "business day if urgent. Except for a first denial of a drug, a denial "
            "must be made by a licensed physician or a professional in the same or a "
            "similar specialty. An approval for a service, or for a drug treating a "
            "chronic condition, generally lasts at least 6 months. For chronic "
            "conditions the plan's clinical criteria may say otherwise, and that rule "
            "leaves out inpatient care and Schedule II to V drugs. The plan generally "
            "must pay for approved care other than drugs. A new plan must honor a "
            "documented earlier approval for at least the first 90 days."
        ),
        sources={
            "2023 Tenn. Pub. Ch. 395, read as House Amendment 1 to HB 885": "https://www.capitol.tn.gov/Bills/113/Amend/HA0265.pdf",
        },
        effective="effective January 1, 2025",
    ),
    StateLaw(
        abbr="TX",
        state="Texas",
        topic="law barring automated adverse determinations",
        text=(
            "A company reviewing care for a plan may not use an automated system, "
            "including an algorithm or AI, to make any part of a medical-necessity "
            "denial. Using one for administrative support or fraud detection is "
            "allowed. It covers plans issued or renewed on or after January 1, 2026, "
            "and Medicaid managed care through a health maintenance organization, not "
            "fee-for-service Medicaid. An appeal can ask whether such a system was "
            "used and which clinician made the decision."
        ),
        sources={
            "Tex. Ins. Code 4201.156, 4201.057(a), (b) (Medicaid)": "https://statutes.capitol.texas.gov/Docs/IN/htm/IN.4201.htm",
        },
        effective="plans issued or renewed on or after January 1, 2026",
        effective_date=datetime.date(2026, 1, 1),
        medicaid_managed_care=True,
    ),
    StateLaw(
        abbr="UT",
        state="Utah",
        topic="prior-authorization reform law",
        text=(
            "Once it has the information it needs, an insurer must decide within 7 "
            "calendar days, or 72 hours for urgent care. A medical-necessity denial "
            "must come from someone who knows the condition or consults a specialist "
            "who does, not solely from another source's recommendation. An approval "
            "lasts at least 12 months for a chronic or long-term condition, except "
            "that some drugs can be shorter and an outpatient service need only get 6 "
            "months. It starts January 1, 2027, so it does not help with an earlier "
            "denial."
        ),
        sources={
            "Utah SB 319 of 2026, subsections (5), (6)(e) and (7)": "https://le.utah.gov/~2026/bills/sbillenr/SB0319.pdf",
        },
        effective="effective January 1, 2027",
        effective_date=datetime.date(2027, 1, 1),
    ),
    StateLaw(
        abbr="VT",
        state="Vermont",
        topic="prior-authorization law",
        text=(
            "For plans regulated by the state's insurance laws. A plan may not "
            "require prior authorization for care that a provider enrolled with the "
            "plan as a primary care provider orders, other than prescription drugs "
            "and out-of-network care. Otherwise it must decide a complete nonurgent "
            "request within 2 business days and answer an urgent one within 24 hours, "
            "and a request the plan does not respond to in time is deemed granted. An "
            "approval lasts for the length of the treatment or one year, whichever is "
            "longer, and for treatment that continues beyond a year, renewal may not "
            "be required more than once every 5 years. For at least the first 90 days "
            "after enrollment, a new plan may not restrict treatment that an earlier "
            "plan approved and that a health care provider finds the person stable "
            "on."
        ),
        sources={
            "18 V.S.A. 9418b(a), (c), (g)(4)": "https://legislature.vermont.gov/statutes/section/18/221/09418b",
        },
        effective="effective January 1, 2025",
    ),
    StateLaw(
        abbr="VA",
        state="Virginia",
        topic="prescription-drug prior-authorization duration law",
        text=(
            "This law covers prescription drugs only. Once a drug is approved and has "
            "been scheduled, provided or delivered, the insurer may not take back or "
            "restrict the approval, apart from listed exceptions such as fraud, a "
            "safety issue, a drug interaction or a new generic or biosimilar. From January 1, 2027, "
            "an approval must also last at least six months, or 12 months for a "
            "continued approval. A new insurer must honor the old insurer's approval "
            "for at least the first 90 days, once it has proof and within the new "
            "plan's coverage terms. A licensed physician, or a pharmacist if none is "
            "available, must approve any denial. Some integrated HMOs are exempt."
        ),
        sources={
            "Va. Code 38.2-3407.15:2(B)(5), (B)(7), (E), (F)": "https://law.lis.virginia.gov/vacode/title38.2/chapter34/section38.2-3407.15:2/",
        },
        effective="in force, with the 6- and 12-month minimums effective January 1, 2027",
    ),
    StateLaw(
        abbr="WA",
        state="Washington",
        topic="prior-authorization AI-oversight and transparency law",
        text=(
            "For prior authorization decisions: an AI tool may not be the only means "
            "of denying, delaying or changing care, and only a licensed physician or "
            "licensed health professional may deny a request for medical necessity. "
            "The tool must account for the person's own clinical circumstances (not "
            "just group data), and the denial notice must give the credentials, board "
            "certifications and specialty of the provider who oversaw the decision. "
            "An appeal can ask for that reviewer's clinical reasoning and "
            "credentials, and whether AI was used."
        ),
        sources={
            "RCW 48.43.830 (E2SSB 5395, Laws of 2026 ch. 157, section 2)": "https://lawfilesext.leg.wa.gov/biennium/2025-26/Pdf/Bills/Session%20Laws/Senate/5395-S2.SL.pdf",
        },
        effective="effective June 11, 2026",
        effective_date=datetime.date(2026, 6, 11),
    ),
    StateLaw(
        abbr="WV",
        state="West Virginia",
        topic="public employee plan treatment-flexibility law",
        text=(
            "Only for coverage through West Virginia's Public Employees Insurance "
            "Agency (PEIA). Someone with an approved treatment may switch to a "
            "different covered treatment for the same condition without a new prior "
            "authorization, if it is medically appropriate, their provider documents "
            "that, and it costs the plan no more than the approved one. The two "
            "treatments may not run at the same time."
        ),
        sources={
            "W. Va. Code 5-16-7h (HB 4965 of 2026)": "https://www.wvlegislature.gov/Bill_Text_HTML/2026_SESSIONS/RS/bills/hb4965%20sub1%20enr.pdf",
        },
        effective="effective June 10, 2026",
        effective_date=datetime.date(2026, 6, 10),
        government_employer_only=True,
    ),
    StateLaw(
        abbr="WY",
        state="Wyoming",
        topic="prior-authorization law",
        text=(
            "For plans regulated by the state's insurance laws. Once it has all "
            "necessary information, the plan must decide within 5 calendar days, or "
            "72 hours if urgent, and an urgent request is considered authorized if "
            "the plan misses that deadline. A denial must be made by a licensed "
            "provider with knowledge of the specialty and of the person's medical "
            "history, and an appeal by someone the insurer does not employ who was "
            "not involved. An outpatient or drug approval lasts at least a year and "
            "may not be revoked for care given within 45 business days, except for "
            "benzodiazepines and Schedule II narcotics. A new plan must honor a "
            "documented earlier approval for at least 90 days if it covers the "
            "service."
        ),
        sources={
            "W.S. 26-55-104, -106 to -111 (HB 14 of 2024)": "https://www.wyoleg.gov/2024/Enroll/HB0014.pdf",
        },
        effective="effective July 1, 2024",
    ),
)
