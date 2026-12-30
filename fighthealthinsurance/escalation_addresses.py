"""
Address book for the escalation packet feature.

Given a Denial, this module computes the list of regulator / executive
recipients the user could escalate to in parallel with their appeal:

- The state insurance regulator — pulled from `state_help.py` using the
  denial's `your_state` abbreviation, when the plan is one a state may
  regulate. In California that is the Department of Managed Health Care
  unless the denial points to the Department of Insurance.
- The plan's medical director — a generic placeholder addressed to the
  insurer's medical director in care of the insurer (the user fills in
  the mailing address from the denial letter).
- DOL EBSA — for plans likely to be ERISA-covered (private employer and
  union plans, including those administered by a TPA).

The model `Regulator` already exists in the database for matching denial
text; this module is the complementary "where do we send a letter"
address book that combines per-state DOI data and national resources.
"""

import bisect
import re
from dataclasses import dataclass, field
from typing import Any, List, Optional

from fighthealthinsurance.external_review import get_state_config
from fighthealthinsurance.models import RegulatorEscalation
from fighthealthinsurance.regulator_routing import (
    FEDERAL_REGULATORS,
    RegulatorDefaults,
    letter_names_regulator,
    plan_source_regulator,
)
from fighthealthinsurance.regulatory_citations import (
    ERISA,
    ERISA_LETTER,
    EXCLUSIVE_OF_ERISA,
    MEDICAID,
    PRIVATE_COVERAGE,
    PUBLIC_PROGRAMS,
    TPA,
    classify_plan,
    self_insured_from,
)
from fighthealthinsurance.state_help import (
    StateHelp,
    get_state_help_by_abbreviation,
)

RECIPIENT_DOI = RegulatorEscalation.RECIPIENT_DOI
RECIPIENT_MEDICAL_DIRECTOR = RegulatorEscalation.RECIPIENT_MEDICAL_DIRECTOR
RECIPIENT_DOL_EBSA = RegulatorEscalation.RECIPIENT_DOL_EBSA

# National address for the DOL EBSA — the federal agency that enforces
# ERISA for self-funded employer health plans. Patients can request
# enforcement assistance from EBSA when a fiduciary appears to have
# violated ERISA's claims and appeals procedures (29 C.F.R. § 2560.503-1).
DOL_EBSA_NAME = "U.S. Department of Labor, Employee Benefits Security Administration"
DOL_EBSA_ADDRESS = (
    "Employee Benefits Security Administration\n"
    "U.S. Department of Labor\n"
    "200 Constitution Ave NW\n"
    "Washington, DC 20210"
)
DOL_EBSA_PHONE = "1-866-444-3272"
DOL_EBSA_URL = "https://www.dol.gov/agencies/ebsa"

# Who oversees Medicare plans, as shown to the person, with Medicare's own
# page on claims, appeals and complaints.
MEDICARE_AGENCY_NAME = "the Centers for Medicare & Medicaid Services (CMS)"
MEDICARE_HELP_URL = (
    "https://www.medicare.gov/providers-services/claims-appeals-complaints"
)


def sanitize_http_url(value: Optional[str]) -> str:
    """Return *value* only if it is an http(s) URL, else an empty string.

    Recipient URLs end up in ``<a href>`` attributes (server templates and
    the escalation packet's client-side rendering), so unexpected schemes
    like ``javascript:`` must never propagate into a clickable link.
    """
    url = (value or "").strip()
    if url.lower().startswith(("http://", "https://")):
        return url
    return ""


@dataclass
class EscalationRecipient:
    """A single recipient on an escalation packet."""

    recipient_type: str  # one of RegulatorEscalation.RECIPIENT_*
    name: str
    address: str = ""
    phone: str = ""
    url: str = ""
    # Plain English description shown to the user describing why we suggest
    # this recipient — used in the UI checklist and as light prompt context.
    rationale: str = ""
    # Free-form metadata the prompt builder can use (e.g. the state name).
    extra: dict = field(default_factory=dict)


def _doi_recipient(state: StateHelp) -> Optional[EscalationRecipient]:
    """Build a DOI recipient from a StateHelp object, if it has one."""
    dept = state.insurance_department
    if not dept or not dept.name:
        return None
    rationale = (
        f"State insurance regulators investigate complaints against "
        f"insurers and can require the insurer to respond. "
        f"{dept.name} also oversees the external review process in "
        f"{state.name}."
    )
    return EscalationRecipient(
        recipient_type=RECIPIENT_DOI,
        name=dept.name,
        # Complaints are filed on the department's site, and we have no
        # mailing address on file, so there is none to show as one.
        phone=dept.consumer_line or dept.phone or "",
        url=sanitize_http_url(dept.complaint_url) or sanitize_http_url(dept.url),
        rationale=rationale,
        extra={
            "state_name": state.name,
            "state_abbreviation": state.abbreviation,
            "external_review_available": bool(
                state.external_review and state.external_review.available
            ),
            "external_review_url": (
                state.external_review.info_url if state.external_review else None
            ),
        },
    )


def _medical_director_recipient(
    insurance_company: Optional[str],
    insurance_company_obj: Any = None,
) -> EscalationRecipient:
    """Build a 'Medical Director' recipient for the plan.

    When the denial matched a known ``InsuranceCompany`` row we use its
    appeal-routing info (mailing address, member services / appeals phone,
    website) so the user gets a real number to call instead of a blank.
    """
    company = (
        insurance_company
        if insurance_company and insurance_company != "UNKNOWN"
        else "Your Health Plan"
    )
    # The plan's address isn't always known; the letter renders with an
    # obvious bracketed placeholder for the user to fill from the denial
    # letter when we don't have it on file.
    address = "[Insurance company mailing address from your denial letter]"
    phone = ""
    url = ""
    if insurance_company_obj is not None:
        known_address = getattr(insurance_company_obj, "appeal_address", "") or ""
        if known_address.strip():
            address = f"Medical Director\n{known_address.strip()}"
        phone = getattr(insurance_company_obj, "appeal_phone_number", "") or ""
        url = sanitize_http_url(
            getattr(insurance_company_obj, "member_services_url", "")
            or getattr(insurance_company_obj, "website", "")
        )
    return EscalationRecipient(
        recipient_type=RECIPIENT_MEDICAL_DIRECTOR,
        name=f"Medical Director, {company}",
        address=address,
        phone=phone,
        url=url,
        rationale=(
            "The plan's medical director is the physician responsible for "
            "coverage decisions. A direct, peer-to-peer-style letter to the "
            "medical director can prompt a faster clinical re-review."
        ),
        extra={"insurance_company": company},
    )


def _dol_ebsa_recipient() -> EscalationRecipient:
    """Build the DOL EBSA recipient for ERISA-covered plans."""
    return EscalationRecipient(
        recipient_type=RECIPIENT_DOL_EBSA,
        name=DOL_EBSA_NAME,
        address=DOL_EBSA_ADDRESS,
        phone=DOL_EBSA_PHONE,
        url=DOL_EBSA_URL,
        rationale=(
            "Private employer and union plans under ERISA are overseen "
            "federally by DOL EBSA. EBSA investigates fiduciary breaches and violations "
            "of the ERISA claims-and-appeals procedures (29 C.F.R. "
            "§ 2560.503-1)."
        ),
    )


def _plan_source_names(denial: Any) -> List[str]:
    manager = getattr(denial, "plan_source", None)
    if manager is None or not hasattr(manager, "all"):
        return []
    return [getattr(source, "name", "") or "" for source in manager.all()]


def _state_abbreviation(denial: Any) -> str:
    return getattr(denial, "your_state", None) or getattr(denial, "state", None) or ""


def _regulator_alt_name(denial: Any) -> str:
    regulator = getattr(denial, "regulator", None)
    return (getattr(regulator, "alt_name", "") or "").strip().upper()


def _plan_programs(denial: Any) -> frozenset[str]:
    """The kinds of plan this could be, as regulatory_citations.classify_plan
    names them. An ERISA regulator the model only inferred counts here too:
    it is a fair reason to suggest a recipient, if not to say the letter
    names one."""
    ic = getattr(denial, "insurance_company_obj", None)
    return frozenset(
        classify_plan(
            _plan_source_names(denial),
            is_tpa=bool(getattr(ic, "is_tpa", False)),
            regulator_alt_name=_regulator_alt_name(denial),
        )
    )


def _is_erisa_likely(denial: Any) -> bool:
    """Whether this looks like a private employer or union plan under ERISA.

    What the person said about the plan comes first. The letter naming ERISA,
    or an administrator of self-funded plans, counts only when no source says
    the plan is one ERISA can't govern (a government employer, Medicare...).
    """
    if _is_federal_program_by_regulator(denial):
        return False
    programs = _plan_programs(denial)
    if ERISA in programs:
        return True
    if ERISA_LETTER in programs and not programs & EXCLUSIVE_OF_ERISA:
        return True
    return self_insured_from(programs) is True


# Regulators linked to a denial (regulator_routing.FEDERAL_REGULATORS, by
# alt_name) that mean the plan is a federal program. CMS is not here: letters
# from private plans name it too.
_FEDERAL_PLAN_REGULATORS = frozenset({"OPM", "VA", "TRICARE"})


def _is_federal_program_by_regulator(denial: Any) -> bool:
    """Whether only the linked regulator tells us this is a federal program:
    what the person said about the plan, when they did, wins. A carrier that
    administers plans for others says nothing about which plan this is."""
    return (
        not _plan_programs(denial) - {TPA}
        and _regulator_alt_name(denial) in _FEDERAL_PLAN_REGULATORS
    )


def state_regulator_applies(denial: Any) -> bool:
    """Whether a state insurance regulator may have a say over this plan.

    No for public coverage alone (Medicare, Medicaid, VA, federal employees,
    TRICARE), which state insurance law doesn't reach, and for an ERISA plan
    run by an administrator of self-funded plans. Anything less certain is a
    yes: an employer plan may be fully insured, and a regulator who gets a
    complaint that isn't theirs says whose it is.
    """
    programs = _plan_programs(denial)
    if programs & PUBLIC_PROGRAMS and not programs & PRIVATE_COVERAGE:
        return False
    if _is_federal_program_by_regulator(denial):
        return False
    known_erisa = bool(programs & {ERISA, ERISA_LETTER})
    return not (known_erisa and self_insured_from(programs) is True)


def medicaid_plan_needs_state(denial: Any) -> bool:
    """Whether this is a Medicaid plan whose state agency we can't name for
    want of a state we know."""
    return (
        _plan_programs(denial) & PUBLIC_PROGRAMS == {MEDICAID}
        and not state_regulator_applies(denial)
        and get_state_help_by_abbreviation(_state_abbreviation(denial)) is None
    )


def public_plan_overseer(denial: Any) -> Optional[RegulatorDefaults]:
    """Who oversees a public plan no state insurance regulator does, with
    their contact details, or None when we can't tell (or a state regulator
    applies). Shown on the packet page in place of a state regulator's
    letter: these plans have their own appeal and complaint routes.

    For Medicare the name and link are ones for the person reading: the
    regulator row's own are its short name, which letters are matched on,
    and the agency's home page."""
    if state_regulator_applies(denial):
        return None
    if _is_federal_program_by_regulator(denial):
        alt_name = _regulator_alt_name(denial)
        return next(d for d in FEDERAL_REGULATORS.values() if d.alt_name == alt_name)
    overseer = plan_source_regulator(
        _plan_source_names(denial), _state_abbreviation(denial)
    )
    if overseer is not None and overseer.alt_name == "CMS":
        return overseer._replace(name=MEDICARE_AGENCY_NAME, website=MEDICARE_HELP_URL)
    return overseer


_CA_DMHC_RE = re.compile(
    r"\bDepartment\s+of\s+Managed\s+(?:Health\s*)?Care\b|\bDMHC\b", re.IGNORECASE
)
# Not the bare "CDI": in a denial that is as likely a C. difficile infection.
_CA_CDI_RE = re.compile(r"\bCalifornia\s+Department\s+of\s+Insurance\b", re.IGNORECASE)


def _california_plan_is_under_cdi(denial: Any) -> bool:
    """Whether the Department of Insurance, not the Department of Managed
    Health Care (DMHC), oversees this California plan.

    The letter decides when it names one of the two, then the regulator
    linked to the denial. Otherwise it is taken as the DMHC, which licenses
    most of the state's health plans, as external_review does.
    """
    text = getattr(denial, "denial_text", "") or ""
    names_dmhc = bool(_CA_DMHC_RE.search(text))
    names_cdi = bool(_CA_CDI_RE.search(text))
    if names_dmhc != names_cdi:
        return names_cdi
    return _regulator_alt_name(denial) in {"CDI", "CA INSURANCE DEPARTMENT"}


def _dmhc_recipient(state: StateHelp) -> EscalationRecipient:
    """The California Department of Managed Health Care, in the state
    regulator's place."""
    config = get_state_config("CA")
    return EscalationRecipient(
        recipient_type=RECIPIENT_DOI,
        name=config["regulator_name"],
        phone=config["phone"],
        url=sanitize_http_url(config["external_review_url"]),
        rationale=(
            "The Department of Managed Health Care regulates most California "
            "health plans, takes complaints about them and runs their "
            "independent medical review. Some plans are under the California "
            "Department of Insurance instead (800-927-4357); your denial "
            "letter should say which."
        ),
        extra={
            "state_name": state.name,
            "state_abbreviation": state.abbreviation,
            "external_review_available": True,
            "external_review_url": config["form_url"],
        },
    )


def _state_regulator_recipient(denial: Any) -> Optional[EscalationRecipient]:
    """The state regulator for this plan, when one applies and we know the
    state."""
    state_abbr = _state_abbreviation(denial)
    if not state_abbr or not state_regulator_applies(denial):
        return None
    state = get_state_help_by_abbreviation(state_abbr)
    if state is None:
        return None
    if state.abbreviation == "CA" and not _california_plan_is_under_cdi(denial):
        return _dmhc_recipient(state)
    return _doi_recipient(state)


def get_recipients_for_denial(denial: Any) -> List[EscalationRecipient]:
    """
    Build the list of escalation recipients for a denial.

    Always returns at least the medical director recipient. Adds the state
    regulator if the denial has a usable state and the plan is one a state
    may regulate, and the DOL EBSA recipient if the plan looks ERISA-covered.
    """
    recipients: List[EscalationRecipient] = []

    state_regulator = _state_regulator_recipient(denial)
    if state_regulator is not None:
        recipients.append(state_regulator)

    insurance_company = getattr(denial, "insurance_company", None)
    ic_obj = getattr(denial, "insurance_company_obj", None)
    if not insurance_company and ic_obj is not None:
        insurance_company = getattr(ic_obj, "name", None)
    recipients.append(_medical_director_recipient(insurance_company, ic_obj))

    if _is_erisa_likely(denial):
        recipients.append(_dol_ebsa_recipient())

    return recipients


# Wording in a denial letter that says the insurer has upheld itself once:
# an appeal was decided against the person. Most plans have more than one
# internal level, so on its own this is still a job for the next appeal,
# not a regulator; it is only named back as a supporting reason.
_APPEAL_UPHELD_RE = re.compile(
    r"("
    r"\b(we|has|have|is|are|was|were|been)\s+(also\s+)?uph[eo]ld\b"
    r"|\buph[eo]ld\s+(our|the|its|this|that)\b"
    # "Our original decision" alone is in every first denial's rights notice
    # ("you have the right to appeal our initial determination"), so it
    # counts only with a verb saying it was kept.
    r"|\b(maintain|affirm|reaffirm|uph[eo]ld|stand\s+by)(s|ed|ing)?\s+"
    r"(our|the|its)\s+(original|initial|previous|prior|earlier)\s+"
    r"(decision|determination|denial)\b"
    r"|\bour (original|initial|previous|prior|earlier) "
    r"(decision|determination|denial)\b[^.;:!?\n]{0,60}?"
    r"\b(stands|remains|(is|was|has\s+been|have\s+been)\s+"
    r"(upheld|maintained|affirmed|reaffirmed|unchanged))\b"
    # An appeal said to be denied: "your first-level appeal was denied",
    # "we denied your appeal". A later level named so is read by
    # _later_level_decided; "we denied your second-level appeal" has no
    # first-level word before "appeal", so it does not match here.
    # The person's own appeal, and not a request to hurry it: "your request
    # to expedite your appeal is denied" decides no appeal, nor does "late
    # appeals are denied". The lookbehind also reads across a wrapped line;
    # _appeal_already_decided catches the longer ways to say it.
    r"|(?<!expedite\s)\b(?:your|the|this)\s+(?:(?:first|1st|initial)[- ]level\s+"
    r"|level[- ](?:1|one|i)\s+)?appeal\s+(?:was|has\s+been|is)\s+"
    r"(?:also\s+)?denied\b"
    r"|\bdenied\s+your\s+(?:(?:first|1st|initial)[- ]level\s+"
    r"|level[- ](?:1|one|i)\s+)?appeal\b"
    r")",
    re.IGNORECASE | re.UNICODE | re.DOTALL,
)
# Wording that says the internal appeals are done: the insurer's final
# word or appeals exhausted. This is the point where the regulator (and
# external review) is the next step. Deliberately not "external review" or
# "independent review": a first-level denial carries those as a required
# notice of rights, so they say nothing about where this person is in the
# process.
_INTERNAL_APPEALS_DONE_RE = re.compile(
    r"("
    # "Our final decision at this level" is the last word of one level
    # while the letter offers the next, so it does not count.
    r"\bfinal (adverse|internal)? ?(benefit )?(determination|decision)\b"
    r"(?!\s+(at|for|on|of)\s+(this|the\s+first|the\s+current)\s+level\b)"
    r"|\bexhausted\b.{0,40}\bappeal"
    # Appeals before "exhausted", with no negation between them ("your
    # appeals have not been exhausted").
    r"|\bappeals?\b(?:(?!\b(?:not|never|yet)\b|n['\u2019]t\b)[^.;:!?\n]){0,40}"
    r"\bexhausted\b"
    r")",
    re.IGNORECASE | re.UNICODE | re.DOTALL,
)
# A second- or third-level appeal named. On its own that is only a level: a
# rights notice ("you have the right to request a third-level appeal") and
# an acknowledgement ("we received your second level appeal and it is under
# review") name one too, while appeals remain or are pending. So it counts
# only in a sentence that also states a decision on it and says nothing of
# filing, rights or a review still under way (_later_level_decided).
_LATER_LEVEL_RE = re.compile(
    r"\b(second|2nd|third|3rd|level[- ](2|two|ii|3|three|iii))[- ]level\b"
    r"|\blevel[- ](2|two|ii|3|three|iii)\b.{0,20}\bappeal",
    re.IGNORECASE | re.UNICODE | re.DOTALL,
)
# A clause about some other appeal: its decision is not the later level's.
_OTHER_APPEAL_RE = re.compile(
    r"\b(first|1st|initial|level[- ](1|one|i))[- ](level\b|appeal)",
    re.IGNORECASE,
)
_DECISION_RE = re.compile(
    r"\b(uph[eo]ld|denied|decided|decision|determination|stands|unchanged"
    r"|affirmed|reaffirmed|maintained|overturn(ed)?)\b",
    re.IGNORECASE,
)
# Wording for a decision still under way or still to come (not "we will
# mail you the decision").
_PENDING_WORDS = (
    r"under review|being reviewed|being processed|processing|pending"
    r"|in progress|are reviewing|is reviewing"
    r"|will (be )?(review|decid|consider|issue|make|notify|respond)\w*"
    r"|decision will"
)
_PENDING_OR_RIGHTS_RE = re.compile(
    r"\b(right to|you can|to request|request (a|an)|to file|to submit|"
    + _PENDING_WORDS
    + r")\b",
    re.IGNORECASE,
)
# Only the still-under-way part of that: a rights notice later in the
# clause ("…, and you can request external review") says nothing about
# whether this appeal was decided.
_PENDING_RE = re.compile(r"\b(" + _PENDING_WORDS + r")\b", re.IGNORECASE)
# The same words in a clause about what could happen, not what did: the
# rights notice on a first denial says "If our decision is upheld you may
# request an external review", and "once you have exhausted your internal
# appeals". Any of these in the clause before the match disqualifies it.
_CONDITIONAL_CLAUSE_RE = re.compile(
    r"\b(if|should|unless|in the event|may|might|would|will|could"
    r"|once(?!\s+again\b)|(when|after|until)\s+(you|your|all|the))\b",
    re.IGNORECASE,
)
_CLAUSE_BREAK_RE = re.compile(r"[.;:!?\n]")
# A whole sentence, for reading a later-level appeal with its decision:
# "Your second-level appeal has concluded; the decision is upheld."
_SENTENCE_BREAK_RE = re.compile(r"[.!?\n]")
# A negation just before the match: "this is not a final decision", "we
# cannot affirm our original decision", "we can't uphold the denial".
# A few small words may sit between: "this is not yet a final decision",
# "this is not considered a final decision".
_NEGATED_RE = re.compile(
    r"\b(not|never|no|cannot|\w+n['\u2019]t)\s+"
    r"(?:(?:a|an|the|our|its|this|that|yet|be|been|considered|deemed)\s+){0,3}$",
    re.IGNORECASE,
)
# How far back a clause is read for a conditional. Longer than any clause
# a letter is likely to hold, short enough that the sentence before cannot
# lend its "if" to this one when the break between them is unpunctuated.
_CLAUSE_LOOKBACK_CHARS = 200


def _clause_before(denial_text: str, start: int) -> str:
    """The part of the clause that comes before *start*."""
    before = denial_text[max(0, start - _CLAUSE_LOOKBACK_CHARS) : start]
    return _CLAUSE_BREAK_RE.split(before)[-1]


def _own_voice_matches(pattern: re.Pattern, denial_text: str):
    """Each match of *pattern* the letter states as so, not in a
    conditional or negated clause."""
    for match in pattern.finditer(denial_text):
        clause = _clause_before(denial_text, match.start())
        if _CONDITIONAL_CLAUSE_RE.search(clause) or _NEGATED_RE.search(clause):
            continue
        yield match


_SUBCLAUSE_BREAK_RE = re.compile(r",|\b(?:and|but)\b", re.IGNORECASE)
_AND_BUT_RE = re.compile(r"\b(?:and|but)\b", re.IGNORECASE)


def _subclause_breaks(denial_text: str, start: int, end: int) -> List[int]:
    """Comma and "and"/"but" breaks between *start* and *end*, with the
    clause's own edges, for splitting a clause that names two appeals."""
    return (
        [start - 1]
        + [m.start() for m in _SUBCLAUSE_BREAK_RE.finditer(denial_text, start, end)]
        + [end]
    )


def _states_decision(text: str) -> bool:
    """Whether *text* states a decision (_DECISION_RE) that is not negated:
    "has not been decided" and "has not yet been reviewed and decided" are
    no decision."""
    return any(
        not _NEGATED_RE.search(text[: match.start()])
        for match in _DECISION_RE.finditer(text)
    )


def _later_level_decided(denial_text: str) -> bool:
    """Whether the letter states a decision on a second- or third-level
    appeal (see _LATER_LEVEL_RE).

    The decision counts in the clause naming the appeal, or in a later
    clause of the same sentence that names no other appeal ("has
    concluded; the decision is upheld"), never in an earlier one ("we
    denied your first-level appeal; we received your second-level
    appeal"). Only the appeal's own clause can say it is pending or still
    open, so a rights notice in a later clause ("…; you can request an
    external review") does not cancel the decision.
    """
    sentence_breaks = [m.start() for m in _SENTENCE_BREAK_RE.finditer(denial_text)]
    clause_breaks = [m.start() for m in _CLAUSE_BREAK_RE.finditer(denial_text)]

    def bounds(breaks: List[int], start: int, end: int) -> tuple[int, int]:
        before = bisect.bisect_left(breaks, start)
        after = bisect.bisect_left(breaks, end)
        return (
            breaks[before - 1] + 1 if before else 0,
            breaks[after] if after < len(breaks) else len(denial_text),
        )

    for match in _own_voice_matches(_LATER_LEVEL_RE, denial_text):
        _, s_end = bounds(sentence_breaks, match.start(), match.end())
        c_start, c_end = bounds(clause_breaks, match.start(), match.end())
        clause_end = c_end
        if _OTHER_APPEAL_RE.search(denial_text[c_start:c_end]):
            # Another appeal in the same clause ("your level 1 appeal has
            # been denied and a level 2 appeal is available"): its decision
            # is not this one's, so read only this appeal's part.
            c_start, c_end = bounds(
                _subclause_breaks(denial_text, c_start, c_end),
                match.start(),
                match.end(),
            )
        # Pending wording after this appeal's part, up to the next "and" or
        # "but" (which starts something else: "…, and your external review
        # is pending"), still speaks of it: "your second-level appeal, which
        # is pending, will be decided next month".
        rest = denial_text[c_end:clause_end]
        next_part = _AND_BUT_RE.search(rest)
        if next_part:
            rest = rest[: next_part.start()]
        if _PENDING_OR_RIGHTS_RE.search(
            denial_text[c_start:c_end]
        ) or _PENDING_RE.search(rest):
            continue
        if _states_decision(denial_text[c_start:c_end]):
            return True
        later = denial_text[c_end:s_end]
        for clause in _CLAUSE_BREAK_RE.split(later):
            if _OTHER_APPEAL_RE.search(clause) or _LATER_LEVEL_RE.search(clause):
                break
            if _states_decision(clause):
                return True
    return False


# "When", "after" or "until" right before the match: "you can ask for an
# external review after your appeal is denied" says what comes next, not
# that it was denied.
_NOT_YET_BEFORE_RE = re.compile(r"\b(?:when|after|until)\s+$", re.IGNORECASE)
# A request to hurry the appeal: "your request for an expedited review of
# your appeal has been denied" refuses the hurry and leaves the appeal open.
_EXPEDITE_REQUEST_RE = re.compile(
    r"\brequest\b.*\bexpedit|\bexpedit\w*\b.*\brequest\b", re.IGNORECASE
)
# "your appeal" is part of that request, not a new statement after it: "in
# response to your expedited appeal request your appeal was denied" is a
# decision.
_GOVERNS_APPEAL_RE = re.compile(
    r"\b(?:of|for|on|to|regarding|about|with|expedite|expediting)\s+$",
    re.IGNORECASE,
)
# A line break inside a paragraph, which a wrapped sentence runs across.
_WRAPPED_LINE_RE = re.compile(r"[ \t\r]*(?<!\n)\n(?![ \t\r]*\n)[ \t]*")


def _refuses_only_the_hurry(denial_text: str, start: int) -> bool:
    """Whether "your appeal is denied" at *start* ends a request to expedite
    that appeal, so what was denied is the request. Only its own part of the
    clause counts, read across wrapped lines: "we granted your request to
    expedite, and your appeal was denied" is a decision."""
    before = denial_text[max(0, start - _CLAUSE_LOOKBACK_CHARS) : start]
    clause = _CLAUSE_BREAK_RE.split(_WRAPPED_LINE_RE.sub(" ", before))[-1]
    part = _SUBCLAUSE_BREAK_RE.split(clause)[-1]
    return bool(_EXPEDITE_REQUEST_RE.search(part) and _GOVERNS_APPEAL_RE.search(part))


def _appeal_already_decided(denial_text: str) -> bool:
    """Whether the letter says an appeal on this denial was upheld once."""
    for match in _own_voice_matches(_APPEAL_UPHELD_RE, denial_text):
        words = match.group(0).lower()
        # "After your first-level appeal was denied, you asked..." tells what
        # happened, so "was" still counts.
        if "was" not in words.split() and _NOT_YET_BEFORE_RE.search(
            denial_text, 0, match.start()
        ):
            continue
        # Only "your appeal is denied" can have the request as its subject
        # ("we denied your appeal" cannot).
        if words.endswith("denied") and _refuses_only_the_hurry(
            denial_text, match.start()
        ):
            continue
        return True
    return False


def _internal_appeals_done(denial_text: str) -> bool:
    """Whether the letter says the internal appeals are finished (a final
    determination, appeals exhausted, a second- or third-level decision)."""
    return _final_word_stated(denial_text) or _later_level_decided(denial_text)


_REASON_WORD_RE = re.compile(
    r"\b(?:because|since|given that|now that)\b", re.IGNORECASE
)
# Exhaustion or a final determination named as what must come first, not
# as what happened: "external review is available after internal appeals
# are exhausted", "upon a final adverse determination, you may...", "your
# plan requires that appeals be exhausted". A first-level rights notice
# says this. The preposition must end the clause, so "After careful review,
# this is our final adverse determination" still counts.
_PREREQUISITE_BEFORE_RE = re.compile(
    r"\b(?:after|upon|following|before|prior\s+to)\s+"
    r"(?:(?:a|an|the|your|all|any|internal)\s+)*$"
    # "required to have exhausted", "requires that appeals be exhausted",
    # "rules require that you notify the Department of a final...": not "as
    # required by law, this is our final adverse determination" or "we are
    # required to inform you that this is our final...", which reports this
    # letter's own decision to the reader, as does "notify you of your final
    # adverse determination" ("notify you of a final adverse determination"
    # is still only a requirement).
    r"|\brequire[sd]?\s+(?:that|(?:you\s+)?to)\b"
    r"(?!.*\b(?:(?:inform|notify|tell|advise)\s+you|let\s+you\s+know)"
    r"\s+(?:that|this|your|of\s+(?:your|our|this))\b"
    # ...and only when that notice governs the match: "notify you of your
    # appeal rights and obtain a final adverse determination" is still a
    # requirement, while "inform you that your appeal was denied and this is
    # our final adverse determination" adds another statement about the
    # decision to the notice. "Or" offers an alternative, so it always ends
    # the notice, and an unrelated clause ("and your application is
    # incomplete without a final...") does too.
    r"(?:(?!\bor\b|\b(?:and|but)\s+(?!(?:(?:this|that|it)\s+|(?:your|our|the)\s+"
    r"(?:\w+\s+){0,2}?(?:appeals?|determination|decision|denial)\s+)"
    r"(?:is|was|are|were|constitutes?|(?:has|have)\s+been)\b)).)*$)"
    # "You must obtain a final adverse determination to request...".
    r"|\b(?:must|need\s+to)\s+(?:obtain|receive|get|have)\s+"
    r"(?:(?:a|an|the|your)\s+)*$",
    re.IGNORECASE,
)
_PREREQUISITE_MATCH_RE = re.compile(r"\b(?:must|be|need\s+to)\b", re.IGNORECASE)
# After the match: "...exhausted before external review", "a final adverse
# determination is required (is a prerequisite, must be obtained) to request
# external review".
_PREREQUISITE_AFTER_RE = re.compile(
    r"\s*(?:before|prior\s+to|(?:is|are)\s+(?:required|needed|a\s+prerequisite)"
    r"|must\s+(?:first\s+)?be\s+(?:obtained|issued|received))\b",
    re.IGNORECASE,
)


def _final_word_stated(denial_text: str) -> bool:
    """Whether the letter says, as so, that this is the final word or the
    appeals are exhausted. A rights notice names a final determination
    without being one ("you have the right to an external review of the
    final adverse benefit determination"), and a first-level denial must
    carry that notice, so a match in a clause stating a right or a request
    does not count. A reason clause is its own statement ("you can seek
    review because this is our final determination"), so a right named before
    the "because" doesn't govern the determination."""
    for match in _own_voice_matches(_INTERNAL_APPEALS_DONE_RE, denial_text):
        clause = _clause_before(denial_text, match.start())
        if (
            _PREREQUISITE_BEFORE_RE.search(clause)
            or _PREREQUISITE_MATCH_RE.search(match.group(0))
            or _PREREQUISITE_AFTER_RE.match(denial_text, match.end())
        ):
            continue
        if not _PENDING_OR_RIGHTS_RE.search(_REASON_WORD_RE.split(clause)[-1]):
            return True
    return False


# Denial types where the denial itself is the kind of thing a regulator
# looks into, by name (fixture rows are matched by name, never by pk, as
# ml/denial_triage.py does). "Limit for filing expired" is left out: that
# is usually the provider's timely-filing problem, not the insurer's.
# "Preventive Care" is left out too: its fixture regex tags the kind of care
# ("prep", "screening", "STD", "vaccine"...), not anything the plan did wrong,
# so a plain first-level medical-necessity denial of PrEP carried it. The
# ACA preventive-care argument belongs in the appeal (the type's appeal_text
# already puts it there).
_REGULATOR_POLICED_DENIAL_TYPES: dict[str, str] = {
    "Pre-Existing Condition": (
        "Your denial cites a pre-existing condition. Health plans generally "
        "may not deny coverage on that basis, and regulators look into "
        "denials that do."
    ),
    "In-Network Treated as Out of Network": (
        "An in-network provider was billed as out of network. Network "
        "adequacy and out-of-network billing are things regulators police."
    ),
    "Provider Bill (possible balance billing)": (
        "This looks like a balance bill. Surprise and balance billing is "
        "regulated, and regulators take complaints about it."
    ),
}


def regulator_escalation_reasons(denial: Any) -> List[str]:
    """Plain-English reasons a regulator should hear about this denial now.

    A regulator is brought in at two points only: once the internal appeals
    are done (the insurer's final word, a second- or third-level appeal
    decided), or when the care is time-critical and a regulator complaint
    should go out in parallel with the appeal. Each is read from the letter
    and form by the rules here, or from Jev's stored triage answers when
    triage is on, consented to, current and confident. Without one of those this is
    empty, whatever else the letter says, and the appeal pages show the
    regulator-letter callout at its normal size. With one, the other signals
    (a regulator the letter names, an ERISA plan, a denial type regulators
    police, an appeal already upheld once) are added as supporting reasons.

    Each reason is a sentence for the person, in the same restrained voice
    as the recipient rationales above. Read from the row as it is: no model
    call here (the triage was stored earlier), no extra lookups beyond the
    denial's own relations.
    """
    denial_text = getattr(denial, "denial_text", "") or ""
    reasons: List[str] = []

    # Two ways to see each trigger: the rules here, read from the letter and
    # the form, and Jev's triage answers (ml/denial_triage.regulator_signals)
    # when a usable, confident triage is stored. Either one is enough.
    from fighthealthinsurance.ml.denial_triage import regulator_signals

    jev = regulator_signals(denial)

    internal_done = _internal_appeals_done(denial_text) or jev.appeals_done
    if internal_done:
        reasons.append(
            "Your letter reads like the insurer's final decision on your "
            "internal appeals. That is when a regulator complaint helps most."
        )

    if getattr(denial, "urgent", False):
        reasons.append(
            "You marked this care as urgent. A regulator complaint can go out "
            "in parallel with your appeal instead of waiting on it."
        )
    elif jev.urgent:
        reasons.append(
            "Your letter reads like this care is time-critical. A regulator "
            "complaint can go out in parallel with your appeal instead of "
            "waiting on it."
        )

    if not reasons:
        return []

    if not internal_done and _appeal_already_decided(denial_text):
        reasons.append(
            "Your letter reads like an appeal that has already been denied once."
        )

    regulator = getattr(denial, "regulator", None)
    regulator_name = (getattr(regulator, "name", "") or "").strip()
    # Only a regulator the letter names: one the model inferred (no regex
    # match) is a guess about the plan, not a sign from the letter.
    if regulator_name and letter_names_regulator(denial):
        reasons.append(
            f"Your denial letter names {regulator_name}, a regulator that "
            "oversees this kind of plan and takes consumer complaints."
        )

    if _is_erisa_likely(denial):
        reasons.append(
            "This looks like an employer or union plan under ERISA, so the "
            "U.S. Department of Labor also oversees how the appeal is handled."
        )

    denial_type_manager = getattr(denial, "denial_type", None)
    if denial_type_manager is not None and hasattr(denial_type_manager, "all"):
        for denial_type in denial_type_manager.all():
            reason = _REGULATOR_POLICED_DENIAL_TYPES.get(
                getattr(denial_type, "name", "") or ""
            )
            if reason is not None and reason not in reasons:
                reasons.append(reason)

    return reasons


APPEAL_LEVEL_FIRST = "first"
APPEAL_LEVEL_SECOND = "second"
APPEAL_LEVEL_FINAL = "final"


def appeal_level(denial: Any) -> Optional[str]:
    """Where an appeal of this denial stands in the insurer's internal
    appeals, as the letter reads:

    - APPEAL_LEVEL_FINAL when the letter says the internal appeals are done
      (the insurer's final word, a second- or third-level decision): the
      next step is an external review now, not after another denial.
    - APPEAL_LEVEL_SECOND when it says an appeal was turned down once and
      another internal level may remain.
    - APPEAL_LEVEL_FIRST otherwise.
    - None when there is no letter text to read it from.

    The same reading regulator_escalation_reasons uses, from the letter and
    form by the rules here or from Jev's stored triage when that is usable
    and confident. No model call here.
    """
    denial_text = getattr(denial, "denial_text", "") or ""
    if not denial_text.strip():
        return None
    from fighthealthinsurance.ml.denial_triage import regulator_signals

    if _internal_appeals_done(denial_text) or regulator_signals(denial).appeals_done:
        return APPEAL_LEVEL_FINAL
    if _appeal_already_decided(denial_text):
        return APPEAL_LEVEL_SECOND
    return APPEAL_LEVEL_FIRST
