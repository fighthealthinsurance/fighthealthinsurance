"""State prior-authorization and utilization-review laws, as plain data.

``regulatory_citations`` turns each row into a hook for the appeal prompt and
the public MCP server. Each row was read in the state's own published text
(code site, enrolled act, or session law) in December 2026; ``source_url`` is
the main text, and the comment above a row names every section it rests on,
some of them elsewhere in the same code. ``rules`` is shown to people as well as to the model,
so it states what the law says and gives no drafting instructions.

States checked and left out: Florida, Hawaii, Kansas and South Carolina have
no general prior-authorization rule that helps an individual appeal much, and
New Hampshire's and Wisconsin's official text could not be opened.
"""

import datetime
from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class StatePriorAuthLaw:
    abbr: str
    state: str
    # Which plans the law reaches, and the plans its text leaves out.
    reach: str
    rules: str
    source_url: str
    effective: str = "in force"
    # Not listed before this date. Set only where the start is recent.
    effective_date: Optional[datetime.date] = None
    # Medicaid managed care is named in the law's own text; ``reach`` says so.
    medicaid_managed_care: bool = False
    topic: str = "prior-authorization law"

    @property
    def name(self) -> str:
        return f"{self.state} {self.topic}"

    @property
    def text(self) -> str:
        return f"{self.reach} {self.rules}"


_INSURED = "For plans regulated by the state's insurance laws."
_INSURED_NOT_MEDICAID = (
    "For plans regulated by the state's insurance laws, not Medicaid."
)
_2027 = datetime.date(2027, 1, 1)

STATE_PRIOR_AUTH_LAWS: tuple[StatePriorAuthLaw, ...] = (
    # Ark. Code 23-99-1103(8), -1105(a), -1106(a), -1109(b), (f), -1111(b)(2),
    # (c)(1). Act 510 of 2025 ended the automatic approval for a missed
    # deadline, so the row does not mention one.
    StatePriorAuthLaw(
        abbr="AR",
        state="Arkansas",
        reach=(
            "For state-regulated plans, public employers' self-funded plans, "
            "and Medicaid managed care run by a health insurer."
        ),
        rules=(
            "Once it has all necessary information, the plan must decide within 2 "
            "business days, or 1 business day if urgent. A denial must be made by a "
            "physician licensed in Arkansas, unless the ordering physician asked "
            "for a specialist or pharmacologist to review the request. An approval "
            "covers the whole course of treatment, though the plan may cap it at "
            "one year, and may be rescinded for medical necessity only with notice "
            "to the provider at least 3 business days before the scheduled date. A "
            "plan must pay without prior authorization for medical-benefit care "
            "that is part of a course of treatment begun before the coverage "
            "started, during the first 60 days."
        ),
        source_url=(
            "https://www.arkleg.state.ar.us/Acts/FTPDocument?path=%2FACTS%2F"
            "2025R%2FPublic%2F&file=510.pdf&ddBienniumSession=2025%2F2025R"
        ),
        effective="in force, with changes effective August 5, 2025",
        medicaid_managed_care=True,
    ),
    # A.R.S. 20-3401, -3404(A), (C), (D), -3407; 20-2510(B).
    StatePriorAuthLaw(
        abbr="AZ",
        state="Arizona",
        reach=(
            "For insured plans, not experimental, investigational or "
            "off-label treatment, and not step therapy."
        ),
        rules=(
            "Once it has all necessary information, the plan must decide within 14 "
            "days, or 5 days if urgent, and a request is deemed granted if the plan "
            "misses the deadline. After care is given in good faith, an approval "
            "may not be rescinded or modified unless the provider committed fraud "
            "or misrepresentation. A medical-necessity denial, other than for "
            "dental, vision or chiropractic care, must be made in writing by a "
            "medical director licensed in Arizona. Since July 1, 2026, the medical "
            "director must review each denial individually, with independent "
            "medical judgment, and may not rely solely on recommendations from any "
            "other source."
        ),
        source_url="https://www.azleg.gov/ars/20/03404.htm",
        effective="in force, with the individual-review rule from July 1, 2026",
    ),
    # C.R.S. 10-16-112.5(3)(a), (b), (5); 10-16-124.5(2)(a), (6); 10-16-113.
    StatePriorAuthLaw(
        abbr="CO",
        state="Colorado",
        reach=(
            "For state-regulated plans, not Denver Health's HMO or an HMO "
            "that provides most care through one contracted medical group."
        ),
        rules=(
            "The plan must approve, deny or ask for specific missing information on "
            "a request for a service within 5 business days, or 2 business days and "
            "no more than 72 hours if urgent, and to an electronic drug request "
            "within 2 business days. A request is deemed granted if the plan misses "
            "the deadline, unless the provider left a request for more information "
            "unanswered for 2 business days. An approval for a service, not a drug "
            "benefit, lasts at least one calendar year, and an approved service "
            "generally may not be denied retroactively. A physician, or a dentist "
            "for dental care, who was not involved in the denial must evaluate a "
            "first-level appeal, consulting a clinical peer unless they are one."
        ),
        source_url=(
            "https://leg.colorado.gov/sites/default/files/documents/2024A/"
            "bills/sl/2024a_sl_333.pdf"
        ),
        effective=(
            "in force, with one-year approvals for services from January 1, 2026"
        ),
    ),
    # C.R.S. 10-16-112.7(3), (5)(b) (HB26-1139). It names some Medicaid
    # behavioral health entities, but the denial rule says "a carrier's".
    StatePriorAuthLaw(
        abbr="CO",
        state="Colorado",
        topic="law on AI in utilization review",
        reach=(
            "For state-regulated plans that use AI in utilization review, for "
            "actions on or after January 1, 2027."
        ),
        rules=(
            "A medical-necessity denial may not be issued solely on the output "
            "of an AI system. A licensed clinician or other regulated "
            "professional competent to evaluate the clinical issues must "
            "review and approve it. The AI system must use the person's own "
            "clinical history and circumstances, not solely group data."
        ),
        source_url="https://leg.colorado.gov/laws/session-laws/HB26-1139/325/download",
        effective="effective January 1, 2027",
        effective_date=_2027,
    ),
    # C.G.S. 38a-591a(7), -591c(a)(1), -591d(b)(1)(A), (c)(1), -591e(c)(1)(B),
    # -472g(a).
    StatePriorAuthLaw(
        abbr="CT",
        state="Connecticut",
        topic="utilization-review law",
        reach=_INSURED,
        rules=(
            "The plan must decide a nonurgent request within 7 calendar days, and "
            "an urgent one within 24 hours unless needed information is missing. It "
            "may extend the 7 days once, by up to 5 days for causes beyond its "
            "control, or by up to 15 days if the provider says the care is at least "
            "three months away. A clinical peer must evaluate a medical-necessity "
            "denial, which since January 1, 2026 generally means someone licensed "
            "in the same specialty as the treating physician, and the peers on an "
            "appeal may not have been involved in the denial. An approval generally "
            "lasts at least 60 days, unless rescinded with at least 3 business "
            "days' notice before the scheduled date."
        ),
        source_url="https://www.cga.ct.gov/current/pub/chap_700c.htm",
        effective="in force, with the clinical-peer rule from January 1, 2026",
    ),
    # 18 Del. C. 3371-3381 and 3581-3591. The online code shows the 2025
    # amendments (85 Del. Laws c. 176), which reach only policies issued or
    # renewed after December 31, 2026.
    StatePriorAuthLaw(
        abbr="DE",
        state="Delaware",
        reach=(
            "For state-regulated plans, not Medicare, Medicaid, other state or "
            "federal government plans, or self-funded ERISA plans."
        ),
        rules=(
            "After a complete request, the plan must decide on a drug within 2 "
            "business days and on a service within 5 business days if sent "
            "electronically or 8 if not. For a policy issued or renewed after "
            "December 31, 2026, the service limits drop to 3 and 5 business days, "
            "urgent requests get 24 hours if electronic or 48 if not, and a denial "
            "of a physician's complete request must be made by a physician who has "
            "training or experience in the same or similar specialty, or who "
            "consulted a qualified provider in that specialty or with experience in "
            "the condition. A service is deemed preauthorized if the plan misses a "
            "deadline. An approval may not be revoked for medical necessity, though "
            "a properly noticed policy change can end it before the care is given. "
            "While coverage continues, it generally lasts a year for a drug and at "
            "least 60 days for a service, or 90 under the newer policies."
        ),
        source_url="https://delcode.delaware.gov/title18/c033/sc02/index.html",
        effective="in force, with stronger terms for policies issued or renewed "
        "after December 31, 2026",
    ),
    # D.C. Code 31-3875.03(a), (b), .04(a), (c), .06, .07(a)(1), .08(a).
    StatePriorAuthLaw(
        abbr="DC",
        state="District of Columbia",
        reach="For plans regulated by the District.",
        rules=(
            "Once it has all required information, the plan must decide within 24 "
            "hours if urgent, and otherwise 3 business days for a request through "
            "its portal or 5 by mail, phone or fax. A request is deemed approved if "
            "the plan misses the deadline. A denial must be made by a physician "
            "licensed in DC, Maryland or Virginia in the same or a similar "
            "specialty, and the reviewer on an appeal may not have been involved in "
            "it. An approval lasts at least a year, or, for a course of treatment "
            "or a chronic condition, as long as is medically reasonable and "
            "necessary. Except for fraud, it may not be revoked for care given "
            "within 45 business days after the person gets notice of the approval. "
            "A new plan must honor an earlier plan's approval for the first 60 days "
            "once it has proof of it."
        ),
        source_url=(
            "https://code.dccouncil.gov/us/dc/council/code/sections/31-3875.03"
        ),
    ),
    # Idaho Code 41-3930(1)(b), (2), (3); 41-3932 leaves Medicaid out.
    StatePriorAuthLaw(
        abbr="ID",
        state="Idaho",
        topic="managed care prior-authorization law",
        reach="For managed care plans, not Medicaid or self-funded ERISA plans.",
        rules=(
            "The plan must respond to a nonemergency request within 2 business "
            "days after it has complete medical information, unless "
            "exceptional circumstances call for longer. Once the approved "
            "service is provided, the approval is final except for fraud, "
            "misrepresentation, unpaid premiums, exhausted benefits or lost "
            "coverage. A medical-necessity or experimental denial must be open "
            "to timely review by a licensed physician, peer provider or peer "
            "panel."
        ),
        source_url=(
            "https://legislature.idaho.gov/statutesrules/idstat/Title41/"
            "T41CH39/SECT41-3930/"
        ),
    ),
    # KRS 304.17A-607(2)(b), (2)(i), (3); -167(2); 205.522 applies those
    # sections, but not -611 (retrospective denial), to Medicaid plans.
    StatePriorAuthLaw(
        abbr="KY",
        state="Kentucky",
        reach="For state-regulated plans and Medicaid managed care plans.",
        rules=(
            "Once it has all necessary information, the plan must decide within 5 "
            "days, or 24 hours if urgent, which includes requests for "
            "hospitalization and outpatient surgery. A missed deadline counts as a "
            "prior authorization, unless documented circumstances were beyond the "
            "insurer's control. Only a licensed physician may deny (a Kentucky "
            "chiropractor or optometrist for care by one), of the same or similar "
            "specialty as the ordering provider when possible. A drug approval for "
            "ongoing maintenance therapy lasts up to a year and covers dose "
            "changes, with exceptions such as opioids and benzodiazepines."
        ),
        source_url="https://apps.legislature.ky.gov/law/statutes/statute.aspx?id=57342",
        medicaid_managed_care=True,
    ),
    # La. R.S. 22:1260.44(B), (G), .46(C), .47. Medicaid has its own statute,
    # R.S. 46:460.74, which this row does not describe.
    StatePriorAuthLaw(
        abbr="LA",
        state="Louisiana",
        reach=_INSURED_NOT_MEDICAID,
        rules=(
            "The plan must decide within 5 business days of a standard request or 2 "
            "business days of an expedited one, or, if it asked for more "
            "information, within 5 business days (48 hours if expedited) of getting "
            "it. If it misses the deadline, it may not deny the claim for lack of "
            "prior authorization, which does not settle whether the care is "
            "medically necessary. When the provider asks for a peer review, the "
            "reviewer must have a similar background or be in the same or a similar "
            "specialty. An approval lasts at least 3 months, and a claim for an "
            "approved service may be denied only for listed reasons."
        ),
        source_url="https://legis.la.gov/legis/Law.aspx?d=1337075",
    ),
    # 24-A M.R.S. 4304(2), (4), (7), 4301-A, 4303(7-A).
    StatePriorAuthLaw(
        abbr="ME",
        state="Maine",
        reach="For state-regulated plans, not self-funded ERISA plans.",
        rules=(
            "The plan must answer a nonemergency request within 72 hours or 2 "
            "business days, whichever is less, with the same time again after it "
            "receives information it asked for or says it needs an outside "
            "consultation. A request is granted if the plan misses the deadline. An "
            "approved service may not be denied afterward unless the plan was given "
            "fraudulent or materially incorrect information. An appeal must be "
            "decided by a clinical peer, board certified in the same or similar "
            "specialty. A replacement plan must honor an earlier drug approval "
            "until it reviews it with the prescriber, and for up to 6 months if the "
            "prescriber takes part in that review and asks for it to continue, if "
            "the new policy covers the drug."
        ),
        source_url=(
            "https://legislature.maine.gov/statutes/24-A/title24-Asec4304.html"
        ),
    ),
    # MCL 500.2212e(5), (6), (9)-(12), (17)(d).
    StatePriorAuthLaw(
        abbr="MI",
        state="Michigan",
        reach=(
            "For insured plans and the self-funded plans of the state and "
            "local governments, not Medicaid."
        ),
        rules=(
            "A request sent through the plan's electronic process is considered "
            "granted if the plan does not grant it, deny it or ask for more "
            "information within 7 calendar days, or 72 hours when the provider "
            "certifies it as urgent. A denial must be made by a licensed physician, "
            "or for a drug a pharmacist or physician. A denial may be upheld on "
            "appeal only after review by a physician board certified or eligible in "
            "the same specialty, or a similar one if none can be found in time. An "
            "approval lasts at least 60 days or as long as is clinically "
            "appropriate, whichever is later."
        ),
        source_url="https://www.legislature.mi.gov/Laws/MCL?objectName=mcl-500-2212e",
    ),
    # Minn. Stat. 62M.05 subd. 3a, 3b; 62M.07 subd. 2, 3, 5; 62M.09 subd. 3;
    # 62M.17; 62M.01 subd. 3(b) brings in Medicaid managed care.
    StatePriorAuthLaw(
        abbr="MN",
        state="Minnesota",
        reach="For state-regulated plans and Medicaid managed care plans.",
        rules=(
            "The plan must decide a standard request within 5 business days, if it "
            "has the information it reasonably needs, and an expedited one within "
            "48 hours that include a business day. A medical-necessity denial must "
            "generally come from a Minnesota-licensed physician in the same or a "
            "similar specialty, but a drug denial may come from a competent "
            "licensed pharmacist or physician, and mental health and substance use "
            "care and some small insurers follow different rules. An approval may "
            "not be revoked except for fraud, misinformation or conflict with law, "
            "and for a chronic condition it does not expire unless the standard of "
            "treatment changes. Except for medication, no prior authorization may "
            "be required for outpatient mental health or substance use treatment, "
            "or for cancer-fighting treatment consistent with National "
            "Comprehensive Cancer Network guidelines. A new insurer that uses a "
            "different review company must honor a documented earlier approval for "
            "at least the first 60 days."
        ),
        source_url="https://www.revisor.mn.gov/statutes/cite/62M/full",
        effective="in force, with the chronic-condition and no-authorization "
        "rules for plans issued or renewed from January 1, 2026",
        effective_date=datetime.date(2026, 1, 1),
        medicaid_managed_care=True,
    ),
    # Minn. Stat. 62M.09 subd. 3(f), dated by Laws 2026 ch. 124, art. 3, s. 6.
    StatePriorAuthLaw(
        abbr="MN",
        state="Minnesota",
        topic="law on automated denials",
        reach=(
            "For state-regulated plans and Medicaid managed care plans, if the "
            "plan was issued or renewed on or after January 1, 2027."
        ),
        rules=(
            "A denial may not be made by automated processing alone. An "
            "appropriate health professional has to review it first."
        ),
        source_url="https://www.revisor.mn.gov/laws/2026/0/Session+Law/Chapter/124/",
        effective="effective January 1, 2027",
        effective_date=_2027,
        medicaid_managed_care=True,
    ),
    # SB 2140 (2024), sections 3, 7, 8, 10, 12-16 (Miss. Code 83-5-901 et
    # seq.); 83-9-6.3 defines "health benefit plan" to include Medicaid.
    StatePriorAuthLaw(
        abbr="MS",
        state="Mississippi",
        reach=(
            "For insured plans and Medicaid managed care plans, not "
            "self-funded ERISA plans."
        ),
        rules=(
            "Once it has all necessary information, the plan must decide within 7 "
            "calendar days, 2 business days for a drug, or 48 hours if urgent, and "
            "a service is automatically deemed authorized if the plan misses the "
            "deadline. When a physician or a physician's representative appeals, "
            "the appeal must be reviewed by a physician board certified in the "
            "relevant specialty who was not directly involved in the denial. An "
            "approval may not be revoked while it is valid. It lasts 6 months, or "
            "until the treatment ends or the policy renews if sooner; for a chronic "
            "condition it lasts 12 months, or the length of the treatment if "
            "shorter. Those periods do not cover benzodiazepines or Schedule II "
            "narcotics. A new plan must honor a documented earlier approval for at "
            "least the first 90 days, subject to its coverage terms."
        ),
        source_url=(
            "https://billstatus.ls.state.ms.us/documents/2024/pdf/SB/"
            "2100-2199/SB2140SG.pdf"
        ),
        medicaid_managed_care=True,
    ),
    # RSMo 376.1350(5), .1361.2, .13, .1363.2, .7.
    StatePriorAuthLaw(
        abbr="MO",
        state="Missouri",
        topic="utilization-review law",
        reach=_INSURED,
        rules=(
            "The plan must decide on proposed care within 36 hours, including one "
            "working day, of having all necessary information, or within 30 working "
            "days for care already given. A licensed clinical peer, in the same or "
            "a similar specialty, must evaluate whether a denial is clinically "
            "appropriate. An approval may not be revoked or restricted within 45 "
            "working days after the provider receives it while the person is "
            "enrolled, or generally after the care is given."
        ),
        source_url="https://revisor.mo.gov/main/OneSection.aspx?section=376.1363",
    ),
    # MCA 33-32-107, -108, -208(5), -209(1), -210, -211(2)(a), -212(3)(a).
    StatePriorAuthLaw(
        abbr="MT",
        state="Montana",
        topic="utilization-review law",
        reach=_INSURED,
        rules=(
            "The plan must decide a request made before care within 7 business "
            "days, or 48 hours if urgent, unless it lacks needed information; one "
            "extension is allowed for a nonurgent request. A review of care already "
            "given may take 30 days. If it does not follow the process, a person "
            "may generally go straight to external review. Only a physician whose "
            "specialty focuses on the condition may review a grievance. An approval "
            "lasts at least 6 months, or 12 for a chronic condition, unless safety "
            "concerns or FDA guidance call for less, and generally may not be "
            "rescinded after the service. A new plan must honor a documented "
            "earlier approval for at least the first 3 months if it covers the "
            "service."
        ),
        source_url=(
            "https://mca.legmt.gov/bills/mca/title_0330/chapter_0320/part_0020/"
            "section_0100/0330-0320-0020-0100.html"
        ),
        effective="in force, with changes effective January 1, 2026",
        effective_date=datetime.date(2026, 1, 1),
    ),
    # NRS 687B.960-.990, 695G.150. Medicaid's parallel rule (NRS 422.3072) has
    # no deemed approval, so Medicaid is left out here.
    StatePriorAuthLaw(
        abbr="NV",
        state="Nevada",
        reach=(
            "For state-regulated policies issued or renewed on or after "
            "January 1, 2026, not Medicaid or the state employees' managed "
            "care plans."
        ),
        rules=(
            "The plan must respond within 2 business days after it receives a "
            "request, or a longer time that national operating rules allow, but "
            "never more than 7 calendar days. A request is deemed approved if the "
            "plan misses the deadline. No prior authorization may be required for "
            "outpatient substance use treatment, recommended preventive care, or "
            "glucose test strips for diabetes. In a managed care plan, a denial "
            "must be made by a Nevada-licensed physician or dentist with the "
            "expertise to evaluate the condition who has reviewed the medical "
            "records."
        ),
        source_url="https://www.leg.state.nv.us/nrs/nrs-687b.html",
        effective="effective January 1, 2026",
        effective_date=datetime.date(2026, 1, 1),
    ),
    # N.J.S.A. 17B:30-55.3, -55.6, -55.7, -55.8, -55.10-12, -55.15.
    StatePriorAuthLaw(
        abbr="NJ",
        state="New Jersey",
        reach="For state-regulated plans, not Medicaid or Medicare Advantage.",
        rules=(
            "The plan must make any denial of a planned service within 9 days if requested "
            "through its portal or 12 days on paper, an urgent request within 72 "
            "hours, and care for someone already in a hospital within 24 hours, "
            "with more time after it asks for missing information. A drug under the "
            "pharmacy benefit that was requested electronically in the standard "
            "format gets a response within 72 hours, or 24 hours if urgent, of the "
            "plan having the necessary information. A service is automatically "
            "deemed authorized if the plan misses the deadline, but a request is "
            "treated as withdrawn if the provider does not answer the plan's "
            "request for needed information within 72 hours. A physician must make "
            "the denial, and the one on an appeal must have same or similar "
            "specialty experience and not have been involved in it. An approval for "
            "a chronic or long-term condition generally lasts 180 days, and a new "
            "plan must honor a documented earlier approval for at least the first "
            "60 days."
        ),
        source_url="https://pub.njleg.state.nj.us/Bills/2022/PL23/296_.HTM",
        effective="effective January 1, 2025",
    ),
    # NMSA 59A-22B-5(B), (E), -8 (SB 39 of 2025, for policies from July 1,
    # 2025; SB 20 of 2026 for policies from January 1, 2027). SB 188 of 2019,
    # section 2, binds Medicaid managed care contracts to the act.
    StatePriorAuthLaw(
        abbr="NM",
        state="New Mexico",
        reach=(
            "For state-regulated plans, public employers' self-insured plans, "
            "and Medicaid managed care plans; it is not settled that the "
            "drug rules here reach Medicaid."
        ),
        rules=(
            "Once it has the supporting documentation, the plan must decide within "
            "7 days, or 24 hours when a health care professional states that delay "
            "could cause serious harm or severe pain, and the request is deemed "
            "granted if it misses the deadline. A request that software holds or "
            "denies for medical necessity must go to a health care professional who "
            "knows the condition, or consults a specialist who does, for the final "
            "decision, except for some drugs not on the formulary. For policies "
            "entered into, offered or issued since July 1, 2025, an FDA-approved "
            "drug for cancer, an autoimmune disorder, a rare disease or a substance "
            "use disorder needs no prior authorization if a health care "
            "professional in the same or a similar specialty that typically manages "
            "the condition has found it medically necessary, unless a generic, "
            "biosimilar or interchangeable biologic is available. Policies from "
            "January 1, 2027 get a 3 business day limit for drugs."
        ),
        source_url="https://www.nmlegis.gov/Sessions/25%20Regular/final/SB0039.PDF",
        medicaid_managed_care=True,
    ),
    # N.Y. Ins. Law 4900(b), 4903(a)(2), (b)(1), (g), 4904(d), (e), 3238(a). A
    # missed first deadline is a denial there, except for a step therapy override
    # (4903(c-1), (c-2), (g)).
    StatePriorAuthLaw(
        abbr="NY",
        state="New York",
        topic="utilization-review law",
        reach=_INSURED,
        rules=(
            "The plan must decide a prior authorization request within 3 business "
            "days of having the necessary information. A missed deadline at that "
            "stage counts as a denial that can be appealed, not as an approval, "
            "except that a request to override step therapy is treated as granted "
            "if the plan misses its deadline (72 hours after receiving the "
            "supporting documentation, or 24 hours if the person's health is in "
            "serious jeopardy). An internal appeal must be decided within 30 days "
            "of having the necessary information, or 2 business days if expedited, "
            "and if the plan misses that deadline the denial is deemed reversed. "
            "Only a clinical peer may deny for medical necessity, and a different "
            "one must review the appeal. The plan must pay for care it pre-"
            "authorized, with listed exceptions."
        ),
        source_url="http://public.leginfo.state.ny.us/lawssrch.cgi?NVLWO:",
    ),
    # N.Y. Ins. Law 4905(f), added by L. 2026 ch. 58, part HH.
    StatePriorAuthLaw(
        abbr="NY",
        state="New York",
        topic="law on repeat reviews for chronic conditions",
        reach=(
            "For state-regulated policies issued, renewed or changed on or "
            "after January 1, 2027."
        ),
        rules=(
            "For an outpatient course of treatment for a chronic condition, the "
            "plan may not review it more than once a year after approving it, "
            "unless the person's provider recommends a change in the treatment. New "
            "treatment or tests outside the approved course may still need "
            "approval."
        ),
        source_url=(
            "https://nyassembly.gov/leg/?default_fld=&leg_video=&bn=S09008"
            "&term=2025&Summary=Y&Actions=Y&Text=Y"
        ),
        effective="effective January 1, 2027",
        effective_date=_2027,
    ),
    # G.S. 58-50-61(a), (d), (f), (h), (j), (k).
    StatePriorAuthLaw(
        abbr="NC",
        state="North Carolina",
        topic="utilization-review law",
        reach=_INSURED_NOT_MEDICAID,
        rules=(
            "The plan must decide within 3 business days of having all necessary "
            "information for review before or during care, or 30 days for care "
            "already given. A medical doctor licensed in North Carolina must "
            "evaluate whether a denial is clinically appropriate, and a different "
            "one must evaluate the appeal. The denial notice must give all the "
            "reasons, including the clinical rationale, and how to ask for the "
            "criteria used. A standard appeal must be decided within 30 days."
        ),
        source_url=(
            "https://www.ncleg.gov/EnactedLegislation/Statutes/HTML/BySection/"
            "Chapter_58/GS_58-50-61.html"
        ),
    ),
    # R.C. 3923.041(B)(4), (6), (12), (C); HMOs are under the parallel
    # 1751.72 and Medicaid under 5160.34, which this row does not describe.
    StatePriorAuthLaw(
        abbr="OH",
        state="Ohio",
        reach="For insured plans and public employee plans.",
        rules=(
            "The plan must answer an electronic request, other than for emergency "
            "services, within 10 calendar days, or 48 hours if urgent, and give the "
            "specific reason for a denial. An appeal must be considered in the same "
            "time, between the requesting provider and a clinical peer in the same "
            "or a similar specialty. An approval for a chronic-condition drug lasts "
            "up to 12 months, with exceptions such as opioids. An approval may not "
            "be denied retroactively if the care was given as approved and the "
            "person's eligibility and condition had not changed, except for "
            "fraudulent or materially incorrect information."
        ),
        source_url="https://codes.ohio.gov/ohio-revised-code/section-3923.041",
    ),
    # 36 O.S. 6570.3, .4, .6, .8(A), .9(A), .10(A).
    StatePriorAuthLaw(
        abbr="OK",
        state="Oklahoma",
        reach=(
            "For insured plans and the state employees' plan, for services "
            "rather than prescription drugs, and not Medicaid."
        ),
        rules=(
            "Once it has all necessary information, the plan must decide within 7 "
            "days, or 72 hours if urgent. If the provider sent that information "
            "through the plan's own prior authorization system, a missed deadline "
            "means the service is deemed authorized. A physician or licensed mental "
            "health professional must make a denial, and an appeal needs a reviewer "
            "in the same or a similar specialty who was not involved in it. An "
            "approval may not be revoked for care given within 45 business days "
            "while the person is eligible, and for a chronic condition, other than "
            "for inpatient care, lasts at least 6 months unless the criteria "
            "change. A new plan must honor a documented earlier approval for at "
            "least the first 60 days."
        ),
        source_url=(
            "https://www.oklegislature.gov/OK_Statutes/CompleteTitles/os36.rtf"
        ),
        effective="effective January 1, 2025",
    ),
    # 36 O.S. 6570.52-.54, .56, .57, .59 (section .59 names Medicaid).
    StatePriorAuthLaw(
        abbr="OK",
        state="Oklahoma",
        topic="prescription-drug prior-authorization law",
        reach=(
            "For insured plans, the state employees' plan and Medicaid managed care "
            "plans under the Oklahoma Medicaid State Plan, for prescription drugs "
            "only."
        ),
        rules=(
            "Once it has all necessary information, the plan must decide within 4 "
            "business days, or 24 hours if urgent. If the provider sent that "
            "information through the plan's own prior authorization system, a "
            "missed deadline means the drug is deemed authorized. A denial must "
            "list covered alternatives. An approval for a chronic condition lasts 3 "
            "years in the same plan unless the criteria change or the plan drops "
            "the drug or moves it to a less preferred tier, except for opioids, "
            "other controlled substances and weight-loss drugs. A new plan must "
            "honor a documented earlier approval for at least the first 60 days. "
            "The 3-year and 60-day rules give way where they conflict with the "
            "Medicaid State Plan."
        ),
        source_url=(
            "https://www.oklegislature.gov/OK_Statutes/CompleteTitles/os36.rtf"
        ),
        effective="effective November 1, 2025",
        effective_date=datetime.date(2025, 11, 1),
        medicaid_managed_care=True,
    ),
    # ORS 743B.420(1), 743B.423(2)(f), (g), (i), (j), (m), (n); 743B.602(2)(d).
    StatePriorAuthLaw(
        abbr="OR",
        state="Oregon",
        reach="For state-regulated plans, not self-funded ERISA plans.",
        rules=(
            "The plan must decide a nonemergency request within 2 business days of "
            "receiving it, with more time only if it asks in writing for missing "
            "information. A physician licensed in Oregon must make the final "
            "recommendation, and a denial must give a specific reason based on "
            "evidence-based, peer-reviewed literature or quote the policy language "
            "relied on. Except for misrepresentation, an approval binds the plan on "
            "coverage and medical necessity if obtained no more than 60 days before "
            "the service, or 5 business days for eligibility. While the person "
            "stays enrolled, approval of a treatment other than a drug binds the "
            "plan for the reasonable length of the treatment or 60 days after it "
            "begins, whichever is later, and approval of a qualifying maintenance "
            "drug binds it for a year unless a generic or equivalent is available. "
            "A request for a step therapy exception is deemed granted if the plan "
            "does not act in time."
        ),
        source_url="https://www.oregonlegislature.gov/bills_laws/ors/ors743B.html",
    ),
    # Act 146 of 2022, sections 2102, 2152(a)(6), 2155(d)(1), (h), (i).
    StatePriorAuthLaw(
        abbr="PA",
        state="Pennsylvania",
        reach="For insured plans and Medicaid and CHIP managed care plans.",
        rules=(
            "An insured plan must decide within 15 days, with more time if it "
            "promptly asked for missing information, or within 72 hours if urgent. "
            "For a drug it has 2 business days and no more than 72 hours, or 24 "
            "hours if urgent. A Medicaid or CHIP managed care plan must decide "
            "within 2 business days of having the information it reasonably needs. "
            "Other than for an administrative reason, a request may be denied only "
            "on review by a licensed provider with experience in the same or a "
            "similar specialty, or one consulting such a provider. The decision "
            "must give its basis and clinical rationale in writing, and the plan "
            "must consider the medical evidence the provider submitted."
        ),
        source_url=(
            "https://www.palegis.us/statutes/unconsolidated/law-information/"
            "view-statute?txtType=PDF&SessYr=2022&ActNum=0146.&SessInd=0"
        ),
        effective="effective January 1, 2024",
        medicaid_managed_care=True,
    ),
    # R.I. Gen. Laws 27-18.9-5(b), -6(a), -7(a)(9), (b)(2), (b)(3)(iii), -16.
    # Section 16 expires October 1, 2028.
    StatePriorAuthLaw(
        abbr="RI",
        state="Rhode Island",
        topic="utilization-review law",
        reach=_INSURED,
        rules=(
            "A plan may not require prior authorization for care, other than "
            "prescription drugs, that a primary care provider credentialed with the "
            "plan orders in the normal course of primary care. That rule began "
            "October 1, 2025 and expires October 1, 2028. Otherwise the plan must "
            "decide within 15 calendar days, with one extension in special "
            "circumstances, or 72 hours if urgent, and the clock pauses while it "
            "waits for information it asked for. An appeal on medical judgment "
            "needs a reviewer in the same or a similar specialty who was not "
            "involved in the denial. Approved care may not be denied afterward "
            "unless the approval rested on inaccurate information or the care did "
            "not follow the submitted plan, and coverage of ongoing treatment "
            "continues during an appeal."
        ),
        source_url="http://webserver.rilegislature.gov/Statutes/TITLE27/27-18.9/INDEX.htm",
        effective="in force, with the primary care rule from October 1, 2025",
    ),
    # SDCL 58-17H-18, -28, -29, -43, -55; 58-17I-7, -12.
    StatePriorAuthLaw(
        abbr="SD",
        state="South Dakota",
        topic="utilization-review law",
        reach=_INSURED,
        rules=(
            "The plan must decide within 15 days of a request, with one "
            "15-day extension for reasons beyond its control, or 24 hours if "
            "urgent and the plan has enough information. A licensed, "
            "clinically qualified provider must evaluate a denial, and an "
            "appeal needs providers with experience in the field who were not "
            "involved in it. If the plan cuts short ongoing care it had "
            "approved, coverage continues until the internal review is "
            "decided. A step therapy exception request is deemed granted if "
            "the plan does not act in time."
        ),
        source_url="https://sdlegislature.gov/api/Statutes/58-17H.html?all=true",
    ),
    # 2023 Tenn. Pub. Ch. 395 (act sections 56-7-3603 to -3620; the code may
    # have renumbered them, so no section number is given in the text).
    StatePriorAuthLaw(
        abbr="TN",
        state="Tennessee",
        reach=(
            "For insured plans and state employee plans, not TennCare, "
            "CoverKids or self-funded ERISA plans."
        ),
        rules=(
            "A request sent electronically is deemed approved if the plan does not "
            "decide it, or ask for the information it needs, within 7 calendar "
            "days, or 72 hours and in some cases one more business day if urgent. "
            "Except for a first denial of a drug, a denial must be made by a "
            "licensed physician or a professional in the same or a similar "
            "specialty. An approval for a service, or for a drug treating a chronic "
            "condition, generally lasts at least 6 months. For chronic conditions "
            "the plan's clinical criteria may say otherwise, and that rule leaves "
            "out inpatient care and Schedule II to V drugs. The plan generally must "
            "pay for approved care other than drugs. A new plan must honor a "
            "documented earlier approval for at least the first 90 days."
        ),
        source_url="https://www.capitol.tn.gov/Bills/113/Amend/HA0265.pdf",
        effective="effective January 1, 2025",
    ),
    # 18 V.S.A. 9418b(a), (c)(1), (g)(4).
    StatePriorAuthLaw(
        abbr="VT",
        state="Vermont",
        reach=_INSURED,
        rules=(
            "A plan may not require prior authorization for care that a provider "
            "enrolled with the plan as a primary care provider orders, other than "
            "prescription drugs and out-of-network care. Otherwise it must decide a "
            "complete nonurgent request within 2 business days and answer an urgent "
            "one within 24 hours, and a request the plan does not respond to in "
            "time is deemed granted. An approval lasts for the length of the "
            "treatment or one year, whichever is longer, and for treatment that "
            "continues beyond a year, renewal may not be required more than once "
            "every 5 years. For at least the first 90 days after enrollment, a new "
            "plan may not restrict treatment that an earlier plan approved and that "
            "a health care provider finds the person stable on."
        ),
        source_url="https://legislature.vermont.gov/statutes/section/18/221/09418b",
        effective="effective January 1, 2025",
    ),
    # W.S. 26-55-104, -106 to -111.
    StatePriorAuthLaw(
        abbr="WY",
        state="Wyoming",
        reach=_INSURED,
        rules=(
            "Once it has all necessary information, the plan must decide "
            "within 5 calendar days, or 72 hours if urgent, and an urgent "
            "request is considered authorized if the plan misses that "
            "deadline. A denial must be made by a licensed provider with "
            "knowledge of the specialty and of the person's medical history, "
            "and an appeal by someone the insurer does not employ who was not "
            "involved. An outpatient or drug approval lasts at least a year "
            "and may not be revoked for care given within 45 business days, "
            "except for benzodiazepines and Schedule II narcotics. A new plan "
            "must honor a documented earlier approval for at least 90 days if "
            "it covers the service."
        ),
        source_url="https://www.wyoleg.gov/2024/Enroll/HB0014.pdf",
        effective="effective July 1, 2024",
    ),
)
