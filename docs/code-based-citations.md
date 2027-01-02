# Citations chosen by billing code and by the kind of care

Letters cite better when the citation is picked from what the denial is about
(a billing code, a kind of care, a plan type) rather than from words that
happen to appear in a document title. This note maps the free, public
government sources that can drive that, what triggers each one, and what is
built so far.

Only codes and public identifiers ever leave the app for these lookups. No
patient data, denial text or health history is sent to any outside service.

## Built

**Emergency care and surprise billing** (`regulatory_citations.py`,
`SURPRISE_BILLING_RULES`). Chosen by the facts of the denial, joined to the
regulatory block the appeal prompt already carries.

| Trigger | Rule | Plans it reaches |
|---|---|---|
| CPT 99281-99285, an emergency service as the procedure, or emergency care named near a claim word in the denial | No Surprises Act emergency services, PHS Act 2799A-1(a), 45 CFR 149.110 (for employer plans also 29 CFR 2590.716-4 and 26 U.S.C. 9816(a)): emergency services without prior authorization, in any network, with cost sharing no higher than in network, judged by the prudent layperson standard and not from diagnosis codes alone | Employer (including self-funded), individual including marketplace, non-federal government, FEHB; not short-term limited-duration insurance, excepted benefits or account-based plans such as HRAs |
| Same | 42 CFR 422.113(b) | Medicare Advantage |
| Same | 42 CFR 438.114 | Medicaid managed care |
| HCPCS A0430, A0431, A0435, A0436, an air ambulance as the procedure, or one named near a claim word in the denial | No Surprises Act air ambulance, PHS Act 2799A-2, 45 CFR 149.130 (also 29 CFR 2590.717-1 and 26 U.S.C. 9817): the same cost sharing as an in-network air ambulance | Same as the emergency row |
| An out-of-network phrase and a participating facility phrase within a few words of each other | PHS Act 2799A-1(b), 45 CFR 149.120 (also 29 CFR 2590.716-5 and 26 U.S.C. 9816(b)): cost sharing no higher than in network at a participating hospital, hospital outpatient department, critical access hospital or ambulatory surgical center, unless the clinician met the notice-and-consent criteria of 45 CFR 149.420(c)-(i), which never apply to ancillary services, care no participating provider could furnish, or unforeseen urgent needs (149.420(b)) | Same as the emergency row |

**State prior-authorization laws** (`state_laws.py`). Chosen by state, kind of
plan and start date, not by code. Each row says which plans it reaches and
links every section it rests on; Medicaid gets one only when the law covers
Medicaid managed care. Medicaid also gets the federal authorization rule,
42 CFR 438.210.

**What a letter can use, and what is for the model only.** Each rule has a
summary, written so a letter can quote it without handing the plan an exit
(the No Surprises Act summaries say a lack of out-of-network benefits is not
an exclusion), and a "Cite only if" line the model reads to decide whether the
rule fits:

- the plan covers emergency department services, air ambulance or the service
  itself at all;
- "emergency services" is the screening exam and stabilizing treatment, plus
  covered out-of-network care after stabilization in the same visit unless the
  provider met the conditions of 149.410(b) (149.110(c)(2));
- 149.110(b)(5) keeps only exclusions or coordination of benefits not
  inconsistent with emergency coverage, waiting periods and normal cost
  sharing;
- the air ambulance rule sets cost sharing for covered transport and does not
  override the plan's medical-necessity decision, and ground ambulances are
  out;
- 149.420 binds the clinician, so a letter uses it only for what makes consent
  valid, never as a rule the plan broke.

**Which plans see which rules.** Each rule is rendered with the coverage it
reaches. The act reaches group health plans, including employer plans and
state and local government plans (non-federal governmental plans), individual
coverage, and FEHB plans through 5 U.S.C. 8902(p). The Labor regulation and
the tax code section are added for an employer, TPA or unknown plan. ERISA and
the tax code leave out governmental plans and FEHB, so beside a government or
FEHB source those sections are offered only "if your plan is a private
employer plan", and a government or FEHB plan alone gets none. With known
public coverage and no plan source the act reaches, only the program's own
rule appears (a TPA flag beside Medicaid is not enough). When such a plan
source sits beside a public program, a caveat says the act's rules apply only
if the plan that denied this is a private or state or local government plan,
or an FEHB plan. With no plan information, a caveat names the plans the act
reaches. A known Original Medicare or VA patient gets none of these.

**Triggers.** This step only decides whether the block is offered; it says the
rules MAY apply, and the "Cite only if" lines do the rest, so the rule is
simple on purpose:

1. A billing code (CPT 99281-99285, HCPCS A0430, A0431, A0435, A0436), or the
   procedure field naming the care.
2. Otherwise, the care named in the denial text within 12 words of a claim
   word (denied, denial, claim, billed, charged) in the same sentence. A
   sentence ends at ".", "!" or "?" before a capital letter, except after
   common abbreviations (Dr., U.S., St., Inc., e.g., i.e., No., Mr., Ms.,
   Mrs.). A line with no claim word ("your plan covers air ambulance
   services"), or a policy sentence after the claim sentence ("Your MRI claim
   was denied. Emergency services do not require prior authorization."), is
   left out.
3. For the facility case, an out-of-network phrase and a participating
   facility phrase within 8 words of each other in one sentence, with a claim
   word near them when they come from the denial text.

A mention is skipped only when the care term itself is negated: "no",
"not", "never" or "without" right in front of it ("no ER visit"), "did not
involve" or "did not receive" in front of it, "non-" fixed to it
("non-emergency services"), or the care said not to have happened directly
after it with no other words between ("an ER visit did not occur", "air
ambulance was not used", "in-network hospital was not involved"). A negation
on another phrase does not count, so "no prior authorization for emergency
services", "emergency services: prior authorization was not provided" and
"consent was not given" still leave the care named.
Line breaks inside a term still match. The pre-2022 emergency rule (45 CFR
147.138(b)) only governs plan years that began before January 1, 2022 and is
not cited.

**Verification:** each rule's section was checked against eCFR's current
text, including its applicability date, and the tax code sections against the
U.S. Code. Recheck when eCFR shows an amendment to 45 CFR part 149, 29 CFR part
2590, or 42 CFR parts 422 and 438.

**Why the tax code is cited by statute.** Treasury's versions of these rules
(26 CFR 54.9816-4T, 54.9816-5T and 54.9817-1T) were issued as temporary
regulations in 2021, and eCFR still carries only those temporary versions,
with no final regulations. Rather than cite a temporary regulation, the
citation is the statute itself: 26 U.S.C. 9816(a) for emergency services,
9816(b) for non-emergency services at participating facilities, and 9817 for
air ambulances.

**Coverage rules by kind of care** (`service_coverage.py`). Each case we have
built-in letter text for (PrEP, weight-management drugs, gender-affirming care,
genetic testing, sleep studies, imaging, mental health, rehabilitation and
skilled nursing facilities, therapy, inpatient stays, devices, ground
ambulances, prescription drugs, preventive care, lab work), and clinical trials,
fertility care, bariatric surgery, breast reconstruction, home health, diabetes
devices, oxygen, cardiac rehabilitation and maternity care, has three separate
sets of rules: private plans, Medicare and Medicaid. The prompt carries only the
sets that reach the patient's coverage, in the same summary and "Cite only if"
form as above. Colonoscopies are handled separately.

- The procedure picks the case. The denial text does only when the procedure
  names none, by the same claim-word test as above. At most three cases are
  shown.
- A note on each case tells the model what not to claim, such as citing
  Medicare's Jimmo settlement or two-midnight rule against a private plan.
- An unknown plan gets the private rules with a caveat, FEHB a pointer to the
  plan brochure, and VA care nothing.

**State laws for insured plans** (`state_service_laws.py`). Private denials also
get the patient's own state's laws on biomarker testing, step therapy
exceptions, drug list changes during the year, fertility care and ground
ambulance bills, when the denial is about one. They are left out for a plan known
to be self-funded, and carry a warning otherwise, since state insurance law does
not reach those plans.

**State Medicaid policies** (`medicaid_state_policies.py`). Every Medicaid denial
also gets its own state's definition of medical necessity, and the state's policy
on weight-loss drugs, genetic testing, adult therapy limits or gender-affirming
care when the denial is about one. Each entry keeps the page it was read on. A
state or topic that could not be verified is left out, and the prompt then says
not to describe the state's coverage. An entry marked `excludes` is for the model
only, so a letter does not volunteer the exclusion.

**Keeping them current.** Entries can carry first and last days, and show only
between them. `python manage.py check_coverage_sources` finds the ones whose
source changed. See [updating-coverage-policies.md](updating-coverage-policies.md).

## Not built yet

**LCDs and coverage articles by CPT/HCPCS code (CMS Medicare Coverage
Database API).** The API lists the codes for each article and LCD
(`/v1/data/article/hcpc-code`, `/v1/data/lcd/hcpc-code`), but:

- Every code endpoint needs a license token from
  `/v1/metadata/license-agreement`, and requesting it means accepting the
  AMA (CPT), ADA and AHA license terms. That is a licensing decision for the
  organization, not something code should accept silently.
- There is no search by code. Finding the documents for a code means fetching
  the code list of every article (thousands, behind the token) and building
  our own index, refreshed weekly (the API publishes weekly update periods).

Once the license question is settled, the shape is: a weekly job builds a
code-to-document index into a new table, letters look up the denial's
CPT/HCPCS codes there first, and the title match below stays the fallback.

What is built without the token (`cms_coverage_api.py`), matched on the
procedure and diagnosis against document titles:

- **NCDs**, from the national report, each with an excerpt of its
  "Indications and Limitations of Coverage" text (`/v1/data/ncd`, no token
  needed), so the model writing the letter can tell a coverage NCD from a
  non-coverage one. When the text can't be read in time the NCD is still
  cited, as a bare pointer.
- **LCDs for the denial's state**, from that state's list of active final
  LCDs (`/v1/reports/local-coverage-final-lcds?state_id=...&status=A`). An LCD
  binds only in its contractor's (MAC's) jurisdiction, so there are none
  without a state on the denial, and each citation names the state and the
  contractor. The same LCD from two contractors in one state is one citation
  with both ids. LCD text sits behind the license token, so an LCD is a
  pointer with no excerpt. Coverage articles are not listed at all yet.
  CMS lists WPS's Part A/B LCDs under nearly every state (it still serves
  providers left from a nationwide contract), so those are kept only in
  WPS's own six states (`_NATIONWIDE_LISTED_CONTRACTORS`); the citation
  still tells the letter's author to check the contractor is the patient's.
  A denial's stored citations lose their LCDs when its state changes, and
  get the new state's when the citations are next used.

The title match spells out abbreviations ("MRI", "CPAP", and four-letter-plus
ones the titles define, such as "(LAAC)"), knows a short list of lay terms
("gastric bypass" for bariatric surgery), and accepts a title that holds the
whole query as consecutive words. Words the matcher adds itself (a spelled
out abbreviation, CMS's term for a lay one) only count when the match covers
the whole query or the whole title, so "TAVR" does not find the tricuspid
valve policy. Add to `_ABBREVIATIONS` and `_LAY_TERMS`
when a common service finds nothing; bump `NCD_MATCHER_VERSION` when a change
should make stored lookups (`CMSCoverageCache`) be done again. Each stored
list carries a stamp of that version and its own timestamp, so a list written
by a pod still on an older release during a rollout is not taken for a
current one.

**NCCI edits for coding and bundling denials.** CMS publishes the
procedure-to-procedure (PTP) and medically unlikely edit (MUE) files quarterly,
free. Trigger: a denial citing bundling, unbundling, a modifier, or units.
Verify by the file's quarter and version. Note the PTP files are CPT based, so
the same AMA license question applies to redistributing their content.

**Preventive services under ACA section 2713.** The app already holds USPSTF
data. Trigger: a preventive code or a preventive-care denial. Cite only A and
B grades, with the grade's date, for non-grandfathered private plans.

## Ways a citation can apply

Beyond codes, the full map of citation categories (evidence and criteria, the
plan's own documents, appeal rights, drugs, parity, precedent, state mandates,
prior-authorization reform, network rules) is tracked with the citation work;
this note covers the code-driven and federal-rule pieces.
