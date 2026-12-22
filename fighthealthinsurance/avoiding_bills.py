"""
Avoiding the Bills: Navigating Your Health Insurance (very early).

Insurance navigation, not care navigation: what a patient can do BEFORE a
bill to stay in network, and the federal rules that protect them when a
network fails them. It never says what care someone needs, how soon, or
where to get it; the page opens by sending emergencies to 911. This first
version has the rules, a script for calling the plan, fill-in letters, care
that charges by income, and the hospitals that report a private equity owner
(hospital_ownership.py). Later ones add provider-directory checks (the
CMS-mandated FHIR directories some payers publish) and cost estimates.

The page (``avoiding_the_bills.html``) is staged behind
AVOIDING_THE_BILLS_PAGE_ENABLED: on in Dev/Test, 404 in production. The
chat's block is not behind the flag, but it names the page only while the
page is live.

This module is the one place that states the rules and holds the letters,
so the page and the chat's prompt block (``chat_prompt_block``) cannot
drift apart.

Every rule here was checked against the statute or regulation text it cites
(December 2026): the U.S. Code for the No Surprises Act sections and the
eCFR for the Medicare Advantage, Medicaid and good faith estimate rules. Cite
by section only; never add a section number, quotation or date that was not
checked. ``source_url`` is for the page and for us, and is not given to the
chat model (it would repeat URLs it cannot check).
"""

import re
from dataclasses import dataclass
from typing import Dict, List, Optional

from fighthealthinsurance.utils import avoiding_the_bills_page_enabled

PAGE_TITLE = "Avoiding the Bills: Navigating Your Health Insurance"
PAGE_PATH = "/avoiding-the-bills"
# The chat CTA's funnel slug, attribution only (microsites.ATTRIBUTION_ONLY_SLUGS).
CHAT_SLUG = "avoiding-the-bills"

# Which coverage a rule reaches, in words, shown with the rule. The No
# Surprises Act sections below reach group health plans (employer plans,
# self-funded ones included) and individual coverage; they do not reach
# Medicare, Medicaid or VA care, which have their own rules where any exist.
NSA_PLANS = (
    "Employer plans (including self-funded ones) and individual plans, "
    "including Marketplace plans. Not Medicare, Medicare Advantage, Medicaid "
    "or VA care."
)
MEDICARE_ADVANTAGE_PLANS = "Medicare Advantage plans."
MEDICAID_MANAGED_CARE_PLANS = "Medicaid managed care plans."
UNINSURED_OR_SELF_PAY = (
    "People without insurance, and people who choose not to bill their "
    "insurance (self-pay)."
)


@dataclass(frozen=True)
class Protection:
    """One rule a patient can lean on, worded for a patient to read."""

    slug: str
    name: str
    what_you_get: str
    reaches: str
    citation: str
    source_url: str


PROTECTIONS: tuple[Protection, ...] = (
    Protection(
        slug="written-network-answer",
        name="A written answer about whether a provider is in network",
        what_you_get=(
            "If you call your plan to ask whether a doctor or facility is in "
            "network, the plan must answer you in writing (by email or mail, "
            "as you ask) within 1 business day, and keep that answer in your "
            "file for at least 2 years. Plans must also check their online "
            "directory at least every 90 days."
        ),
        reaches=NSA_PLANS,
        citation="Public Health Service Act § 2799A-5(a) (42 U.S.C. § 300gg-115(a))",
        source_url="https://www.law.cornell.edu/uscode/text/42/300gg-115",
    ),
    Protection(
        slug="directory-reliance",
        name="In-network prices when the directory was wrong",
        what_you_get=(
            "If the plan's directory, or its answer to your question, said a "
            "provider was in network and it wasn't, the plan can't charge you "
            "more than your in-network cost sharing for covered care, and "
            "what you pay counts toward your in-network deductible and "
            "out-of-pocket maximum."
        ),
        reaches=NSA_PLANS,
        citation="Public Health Service Act § 2799A-5(b) (42 U.S.C. § 300gg-115(b))",
        source_url="https://www.law.cornell.edu/uscode/text/42/300gg-115",
    ),
    Protection(
        slug="continuity-of-care",
        name="Up to 90 days with your doctor after they leave the network",
        what_you_get=(
            "If your doctor or facility leaves your plan's network while you "
            "are a continuing care patient, the plan must tell you and let you "
            "keep getting that care on the same terms as before for up to 90 "
            "days from its notice, or until you no longer need it if that's "
            "sooner. You're a continuing care patient if you're being treated "
            "for a serious and complex condition, getting inpatient or "
            "institutional care, scheduled for non-elective surgery (and the "
            "care after it), pregnant and being treated for the pregnancy, or "
            "terminally ill and being treated for it. It doesn't apply when "
            "the contract ended because the provider failed quality standards "
            "or committed fraud."
        ),
        reaches=NSA_PLANS,
        citation="Public Health Service Act § 2799A-3 (42 U.S.C. § 300gg-113)",
        source_url="https://www.law.cornell.edu/uscode/text/42/300gg-113",
    ),
    Protection(
        slug="medicare-advantage-network-gap",
        name="Medicare Advantage: care outside the network when the network can't help",
        what_you_get=(
            "When no in-network provider can meet your medical needs, a "
            "Medicare Advantage plan must arrange for and cover the medically "
            "necessary care outside its network, at in-network cost sharing."
        ),
        reaches=MEDICARE_ADVANTAGE_PLANS,
        citation="42 C.F.R. § 422.112(a)(1)(iii)",
        source_url="https://www.ecfr.gov/current/title-42/section-422.112",
    ),
    Protection(
        slug="medicaid-network-gap",
        name="Medicaid: care outside the network when the network can't help",
        what_you_get=(
            "If a Medicaid managed care plan's network can't provide covered "
            "care you need, the plan must cover it out of network, in a timely "
            "way, for as long as its network can't, and your cost can't be "
            "higher than in network."
        ),
        reaches=MEDICAID_MANAGED_CARE_PLANS,
        citation="42 C.F.R. § 438.206(b)(4) and (5)",
        source_url="https://www.ecfr.gov/current/title-42/section-438.206",
    ),
    Protection(
        slug="medicaid-transition-of-care",
        name="Medicaid: keeping your care when you change plans",
        what_you_get=(
            "Every state must have a transition-of-care policy for people "
            "moving into a Medicaid managed care plan or between plans, when "
            "going without their care would seriously harm their health. It "
            "lets you keep your current provider for a time even if that "
            "provider isn't in the new plan's network. Ask your plan or state "
            "for its policy."
        ),
        reaches=MEDICAID_MANAGED_CARE_PLANS,
        citation="42 C.F.R. § 438.62(b)",
        source_url="https://www.ecfr.gov/current/title-42/section-438.62",
    ),
    Protection(
        slug="good-faith-estimate",
        name="A good faith estimate, and a way to dispute a bill far above it",
        what_you_get=(
            "If you're uninsured or paying yourself, providers must give you a "
            "good faith estimate of the expected charges when you schedule care "
            "or ask for one. If the bill comes in at least $400 more than the "
            "estimate from a provider or facility, you can start a federal "
            "dispute within 120 days of getting the bill, for a small fee."
        ),
        reaches=UNINSURED_OR_SELF_PAY,
        citation="45 C.F.R. §§ 149.610 and 149.620",
        source_url="https://www.ecfr.gov/current/title-45/section-149.620",
    ),
)


# Why nobody should stop to check a network in an emergency. Page only: these
# sit under the 911 notice, before anything about networks.
EMERGENCY_RULES: tuple[Protection, ...] = (
    Protection(
        slug="er-must-see-you",
        name="The emergency room has to see you",
        what_you_get=(
            "The hospital must examine you and, if it's an emergency, treat "
            "you until you're stable or transfer you properly, whether or not "
            "you have insurance. It can't hold that up to ask how you'll pay."
        ),
        reaches=(
            "Everyone, at any hospital that takes Medicare and has an "
            "emergency department."
        ),
        citation="42 U.S.C. § 1395dd",
        source_url="https://www.law.cornell.edu/uscode/text/42/1395dd",
    ),
    Protection(
        slug="emergency-any-network",
        name="Employer and individual plans: any emergency room, in-network prices",
        what_you_get=(
            "A plan that covers emergency care must cover it without prior "
            "authorization, in or out of network, and can't charge you more "
            "than its in-network cost sharing. This covers hospital emergency "
            "rooms and freestanding emergency rooms, but usually not urgent "
            "care centers."
        ),
        reaches=NSA_PLANS,
        citation="Public Health Service Act § 2799A-1(a) (42 U.S.C. § 300gg-111(a))",
        source_url="https://www.law.cornell.edu/uscode/text/42/300gg-111",
    ),
    Protection(
        slug="emergency-medicare-advantage",
        name="Medicare Advantage: emergency care anywhere, no approval needed",
        what_you_get=(
            "The plan must pay for emergency care in or out of its network, "
            "with no prior authorization, going by your symptoms and not the "
            "final diagnosis."
        ),
        reaches=MEDICARE_ADVANTAGE_PLANS,
        citation="42 C.F.R. § 422.113(b)(2)",
        source_url="https://www.ecfr.gov/current/title-42/section-422.113",
    ),
    Protection(
        slug="emergency-medicaid",
        name="Medicaid: emergency care in or out of network",
        what_you_get=(
            "The plan must cover emergency services whether or not the "
            "provider has a contract with it."
        ),
        reaches=MEDICAID_MANAGED_CARE_PLANS,
        citation="42 C.F.R. § 438.114(c)",
        source_url="https://www.ecfr.gov/current/title-42/section-438.114",
    ),
)

# Where the page's ZIP box goes: HRSA's own finder reads ``?zip=``, so the
# ZIP goes from the browser to HRSA and never reaches us.
HEALTH_CENTER_FINDER_URL = "https://findahealthcenter.hrsa.gov/"

# Places that must charge less to people who can't afford the full price.
# Page only, like EMERGENCY_RULES.
LOWER_COST_CARE: tuple[Protection, ...] = (
    Protection(
        slug="health-centers",
        name="Community health centers: a sliding fee scale",
        what_you_get=(
            "Federally funded health centers set what you pay by your income: "
            "a full discount at or below the federal poverty guidelines "
            "(there may be a small fee), part of the price up to twice that, "
            "and the full price above it. They can't turn you away because "
            "you can't pay."
        ),
        reaches=(
            "Everyone, with or without insurance. If you have insurance, ask "
            "whether the center is in network too."
        ),
        citation="42 U.S.C. § 254b(k)(3)(G) and 42 C.F.R. § 51c.303(f)",
        source_url="https://www.law.cornell.edu/uscode/text/42/254b",
    ),
    Protection(
        slug="hospital-financial-assistance",
        name="Nonprofit hospitals: financial assistance (charity care)",
        what_you_get=(
            "A tax-exempt hospital must have a written financial assistance "
            "policy that says who gets free or discounted care and how to "
            "apply. If you qualify, it can't charge you more for emergency or "
            "medically necessary care than it generally bills insured "
            "patients. You can still apply after the bill comes: the hospital "
            "must take applications for at least 240 days from its first bill "
            "after you leave."
        ),
        reaches=(
            "Patients of tax-exempt nonprofit hospitals who meet the "
            "hospital's own income rules. Ask even if you have insurance."
        ),
        citation="26 U.S.C. § 501(r)(4)-(6) and 26 C.F.R. § 1.501(r)-1(b)(3)",
        source_url="https://www.law.cornell.edu/uscode/text/26/501",
    ),
)


# What to ask when calling the plan before care. Each item is a question to
# ask and the reason it matters.
CALL_SCRIPT: tuple[tuple[str, str], ...] = (
    (
        "Is [provider's name], NPI [number], at [the address where you'll be "
        "seen], in network for my plan, [plan name from your card]?",
        "Networks are per plan and often per location: an insurer can have "
        "many plans with different networks, and a doctor can be in network at "
        'one office and not another. If they say "we take that insurance", '
        "ask again about your exact plan.",
    ),
    (
        "Is the facility, [hospital or surgery center], in network too?",
        "The facility bills separately from the doctor.",
    ),
    (
        "Who else will bill me for this, such as anesthesia, radiology, the lab "
        "or an assistant surgeon, and are they in network?",
        "For employer and individual plans, federal law limits what these "
        "clinicians can charge you at an in-network hospital or surgery center, "
        "but asking now avoids a fight later.",
    ),
    (
        "Does this care need prior authorization, and who asks for it?",
        "Usually your doctor's office asks, but a missing approval is a common "
        "reason for a denial.",
    ),
    (
        "What will I owe: how much of my deductible is left, and what is my "
        "copay or coinsurance for this?",
        "An answer now is something to compare the bill against later.",
    ),
    (
        "May I have a reference number for this call, and your name?",
        "Write down the date, time, name and reference number before you hang " "up.",
    ),
    (
        "Please send me your answer about the network in writing.",
        "For employer and individual plans, federal law says the plan must "
        "send it within 1 business day of your call. Our letter below asks for "
        "it.",
    ),
)


@dataclass(frozen=True)
class Reminder:
    """A warning the page puts before the steps, and the chat repeats."""

    slug: str
    heading: str
    text: str
    # The short version the chat model gets (chat_prompt_block).
    chat_note: str


REMINDERS: tuple[Reminder, ...] = (
    Reminder(
        slug="plan-not-company",
        heading="Taking your insurance isn't the same as being in your network",
        text=(
            'A doctor who says they "take" your insurance company may not be '
            "in network for your plan. Networks belong to plans, not "
            "companies: one insurer, such as Anthem in California, runs many "
            "plans with different networks. Its employer plans and its "
            "Marketplace (ACA) plans can have different networks, and so can "
            "two employers' plans from the same company. A doctor in network "
            "for one of them may be out of network for yours. Always ask "
            "about your exact plan, by the name on your card."
        ),
        chat_note=(
            "Taking an insurance company is not being in network: networks "
            "belong to plans, and one insurer's employer, Marketplace (ACA) and "
            "different employers' plans can each have a different network. "
            "Being in network for one says nothing about theirs, so always "
            "check the exact plan named on their card."
        ),
    ),
    Reminder(
        slug="directory-out-of-date",
        heading="Your insurer's provider list can be out of date",
        text=(
            "Insurers' provider directories are often wrong: doctors who left "
            "the network, moved, or aren't taking new patients can still be "
            "listed. Don't rely on a listing alone. Every time you check, "
            "record what it says: take a screenshot showing the date, your "
            "plan's name and the provider's address, and write down the date, "
            "time, name and reference number of every call. If the list turns "
            "out to be wrong, that record is what lets you hold the plan to it."
        ),
        chat_note=(
            "The insurer's provider list can be out of date. Tell them to "
            "record what it says every time they check: a dated screenshot "
            "with the plan name and address, and notes of every call (date, "
            "time, name, reference number). That record is what lets them "
            "use the directory rule if they're billed later."
        ),
    ),
)

# What to keep before care, so a wrong network answer can be fixed later.
EVIDENCE_CHECKLIST: tuple[str, ...] = (
    "A screenshot of the provider's directory listing that shows the date, the "
    "plan name and the address you'll be seen at.",
    "Your notes from the call: date, time, the representative's name and the "
    "reference number.",
    "The plan's written answer about the network, when it comes.",
    "Any estimate of what you'll owe, and the prior authorization approval if "
    "the care needs one.",
    "Later, every Explanation of Benefits and bill for the care.",
)


@dataclass(frozen=True)
class Letter:
    """A fill-in letter. Parts in [brackets] are for the person to fill in."""

    slug: str
    title: str
    when_to_use: str
    reaches: str
    body: str


_LETTER_HEADING = """[Date]

[Plan name]
[Member services or appeals address, fax or portal, from your insurance card or plan website]

Member: [Your name]
Member ID: [Member ID]
Group number: [Group number, if any]
"""

_LETTER_CLOSING = """Thank you,

[Your name]
[Your phone number]
[Your email address]"""

_NETWORK_GAP_BODY = _LETTER_HEADING + """
Re: Request for a network exception (no in-network provider available)
Care I need: [The service, treatment or specialist you need]
Ordered or recommended by: [Your doctor's name], if any

I need [the care]. I have not been able to get it from an in-network provider within a reasonable distance or time:

- [Provider 1]: [what happened, e.g. not taking new patients, first appointment on (date), does not provide this care] (checked [date])
- [Provider 2]: [what happened] (checked [date])
- [Provider 3]: [what happened] (checked [date])

I ask the plan to approve [out-of-network provider's name], NPI [number], to provide this care at my in-network cost sharing, through a single-case agreement if needed, and to count what I pay toward my in-network deductible and out-of-pocket maximum.

{rule}

Please answer in writing by [a date about 2 weeks away]. [If waiting could seriously harm your health: Waiting could seriously harm my health, so I ask for an expedited decision.] If you deny this request, please treat this letter as an appeal and send me a written decision with the reasons.

""" + _LETTER_CLOSING

_NETWORK_GAP_RULES: Dict[str, str] = {
    "medicare-advantage": (
        "Medicare Advantage plans must arrange for and cover any medically "
        "necessary covered benefit outside the plan's network, at in-network "
        "cost sharing, when an in-network provider or benefit is unavailable "
        "or inadequate to meet an enrollee's medical needs "
        "(42 C.F.R. § 422.112(a)(1)(iii))."
    ),
    "medicaid": (
        "When a Medicaid managed care plan's network is unable to provide "
        "necessary covered services to an enrollee, the plan must adequately "
        "and timely cover them out of network for as long as its network is "
        "unable to provide them, and must ensure the cost to the enrollee is "
        "no greater than it would be in network (42 C.F.R. § 438.206(b)(4) "
        "and (5))."
    ),
    "private": (
        "My plan is responsible for keeping a network that can provide the "
        "care it covers. I ask the plan to grant a network exception under "
        "its own exception procedures and any state law that applies."
    ),
}

LETTERS: tuple[Letter, ...] = (
    Letter(
        slug="written-network-answer",
        title="Ask for the plan's network answer in writing",
        when_to_use=(
            "Send this after you call your plan to ask whether a provider is in "
            "network, so you have the answer on paper before you get care."
        ),
        reaches=NSA_PLANS,
        body=_LETTER_HEADING + """
Re: Written confirmation of network status

On [date of your call], I called member services and asked whether the provider below has a contract with my plan to provide this care. I was told [what you were told] (call reference number [number], representative [name]).

Provider or facility: [Name]
NPI, if known: [NPI]
Address where I will be seen: [Address]
Care I plan to get: [Service or procedure, and the date if it's scheduled]

Public Health Service Act § 2799A-5(a)(3) (42 U.S.C. § 300gg-115(a)(3)) requires the plan, when a member asks by phone whether a provider is in network, to answer in writing within 1 business day and to keep that answer in the member's file for at least 2 years. Please send your written answer to [your email address or mailing address].

Please also tell me whether this care needs prior authorization under my plan.

""" + _LETTER_CLOSING,
    ),
    Letter(
        slug="network-gap-medicare-advantage",
        title="No in-network provider can treat me: Medicare Advantage",
        when_to_use=(
            "Send this when you can't find an in-network provider who can give "
            "you the care you need in a reasonable time or distance."
        ),
        reaches=MEDICARE_ADVANTAGE_PLANS,
        body=_NETWORK_GAP_BODY.format(rule=_NETWORK_GAP_RULES["medicare-advantage"]),
    ),
    Letter(
        slug="network-gap-medicaid",
        title="No in-network provider can treat me: Medicaid managed care",
        when_to_use=(
            "Send this when you can't find an in-network provider who can give "
            "you the care you need in a reasonable time or distance."
        ),
        reaches=MEDICAID_MANAGED_CARE_PLANS,
        body=_NETWORK_GAP_BODY.format(rule=_NETWORK_GAP_RULES["medicaid"]),
    ),
    Letter(
        slug="network-gap-private",
        title="No in-network provider can treat me: employer, Marketplace or other private plan",
        when_to_use=(
            "Send this when you can't find an in-network provider who can give "
            "you the care you need. No single federal rule covers these plans; "
            "many states have network adequacy laws, so ask your state's "
            "insurance department too."
        ),
        reaches=("Employer plans, Marketplace plans and other private insurance."),
        body=_NETWORK_GAP_BODY.format(rule=_NETWORK_GAP_RULES["private"]),
    ),
    Letter(
        slug="continuity-of-care",
        title="My doctor is leaving my plan's network in the middle of my care",
        when_to_use=(
            "Send this as soon as you learn your doctor or facility is leaving "
            "the network (or has left) while you're in the middle of care."
        ),
        reaches=NSA_PLANS,
        body=_LETTER_HEADING + """
Re: Election of continued transitional care
Provider or facility: [Name], NPI [number]
Date the provider leaves (or left) the network: [Date]
Date of the plan's notice to me: [Date, or "I have not received one"]

I am a continuing care patient of [provider]. [Keep the line that fits and delete the others:]
- I am undergoing a course of treatment for a serious and complex condition: [condition].
- I am undergoing a course of institutional or inpatient care.
- I am scheduled to undergo nonelective surgery, including postoperative care: [surgery and date].
- I am pregnant and undergoing a course of treatment for the pregnancy.
- I have been determined to be terminally ill and am receiving treatment for that illness.

Under Public Health Service Act § 2799A-3 (42 U.S.C. § 300gg-113), when a provider's contract with my plan ends while I am a continuing care patient, the plan must notify me and let me elect to continue my course of treatment with that provider under the same terms and conditions as if the contract had not ended, for up to 90 days from the plan's notice or until I am no longer a continuing care patient, whichever comes first. I elect this transitional care. [If you have not received a notice: I have not received the notice this section requires. Please send it.]

Please confirm in writing that claims from [provider] for this course of treatment will be covered on in-network terms during this period.

""" + _LETTER_CLOSING,
    ),
    Letter(
        slug="directory-reliance",
        title="I was billed out of network, but the plan said the provider was in network",
        when_to_use=(
            "Send this when a claim was processed as out of network after the "
            "plan's directory or a plan representative told you the provider "
            "was in network."
        ),
        reaches=NSA_PLANS,
        body=_LETTER_HEADING + """
Re: Request to reprocess a claim at in-network cost sharing (incorrect network information)
Claim number: [Claim number from the Explanation of Benefits]
Date of service: [Date]
Provider or facility: [Name], NPI [number]

On [the date you checked], [your online provider directory / your representative, call reference number (number) / your written answer dated (date)] told me that [provider] was in network for my plan. Relying on that, I got care from [provider] on [date of service]. The claim was then processed as out of network, and I was charged [amount].

Under Public Health Service Act § 2799A-5(b) (42 U.S.C. § 300gg-115(b)), when a member receives covered care from a nonparticipating provider after the plan's directory, database or response to the member's inquiry said the provider was participating, the plan may not impose cost sharing greater than the in-network amount, and must apply the in-network deductible and out-of-pocket maximum.

I enclose [a screenshot of the directory listing dated (date) / my notes from the call / your written answer]. Please reprocess the claim at in-network cost sharing, apply what I paid to my in-network deductible and out-of-pocket maximum, and send me a corrected Explanation of Benefits. If you deny this request, please treat this letter as an appeal and send me a written decision with the reasons.

""" + _LETTER_CLOSING,
    ),
)


def letters_by_slug() -> Dict[str, Letter]:
    return {letter.slug: letter for letter in LETTERS}


# Phrases that put a chat on this topic. Lower-case; matched as whole words
# (a phrase may contain spaces or hyphens). Kept narrow: the block costs
# context on every turn it is attached to, so plain "network" (which shows
# up in many denials) is not enough; a phrase about being in or out of a
# network, a directory, or a surprise bill is.
NETWORK_KEYWORDS: tuple[str, ...] = (
    "in-network",
    "in network",
    "out-of-network",
    "out of network",
    "oon",
    "non-participating",
    "nonparticipating",
    "provider directory",
    "network directory",
    "ghost network",
    "left the network",
    "leaving the network",
    "leaving my network",
    "left my network",
    "no longer in network",
    "network exception",
    "network gap",
    "gap exception",
    "single case agreement",
    "single-case agreement",
    "continuity of care",
    "transition of care",
    "balance bill",
    "balance billing",
    "balance billed",
    "surprise bill",
    "surprise billing",
    "no surprises act",
    "good faith estimate",
    "avoiding the bills",
)

_NETWORK_RE = re.compile(
    r"(?<![\w-])(?:"
    + "|".join(re.escape(k) for k in sorted(NETWORK_KEYWORDS, key=len, reverse=True))
    + r")(?![\w-])"
)


def chat_mentions_network(
    current_message: str,
    previous_context_summary: Optional[str],
    history: Optional[List[Dict[str, str]]],
) -> bool:
    """Whether networks or surprise bills come up anywhere in this chat turn.

    Same shape as ``ml_models.chat_mentions_medicaid``: the message, the
    summary and the history the turn was given.
    """
    parts = [current_message or ""]
    if previous_context_summary:
        parts.append(previous_context_summary)
    for msg in history or ():
        content = msg.get("content", "")
        if content:
            parts.append(content)
    return any(_NETWORK_RE.search(part.lower()) for part in parts)


def chat_prompt_block() -> str:
    """The chat model's guide to this topic, built from the rules above."""
    rules = "\n".join(
        f"- {p.name} ({p.citation}). {p.what_you_get} Applies to: {p.reaches}"
        for p in PROTECTIONS
    )
    letters = "\n".join(f"- {letter.title}" for letter in LETTERS)
    reminders = "\n".join(f"- {r.chat_note}" for r in REMINDERS)
    # Name the page only while it is live, so nobody is sent to a 404.
    if avoiding_the_bills_page_enabled():
        letters_intro = (
            f"Our page {PAGE_PATH} has fill-in letters for these; you can draft "
            "a tailored version of any of them:"
        )
    else:
        letters_intro = "You can draft a tailored letter for any of these:"
    return f"""***AVOIDING THE BILLS: NETWORKS AND SURPRISE BILLS***
When someone asks whether a provider is in network, is about to get care, has a doctor leaving their network, can't find an in-network provider, or got an out-of-network or surprise bill, help them using these rules. Each says which plans it applies to; ask what kind of plan they have (employer, Marketplace, Medicare Advantage, Medicaid, Original Medicare, none) before relying on one, and never apply a rule to a plan it doesn't reach. Cite only these sections, as written.
{rules}

Before care, suggest they call the plan (not just the provider's office) and ask: is this provider in network for my exact plan at this address; is the facility; who else will bill (anesthesia, radiology, lab); does it need prior authorization; what will I owe; and get a reference number. Then ask for the answer in writing. Never tell someone a provider is definitely in network. Help them double-check, and remind them of these:
{reminders}
To point them at their plan's provider directory or member page, check the link with check_links first; if you don't know the exact page, send them to the plan's home page or the member services number on their card.

{letters_intro}
{letters}
Original Medicare has no network: what matters there is whether the provider accepts Medicare (and accepts assignment)."""
