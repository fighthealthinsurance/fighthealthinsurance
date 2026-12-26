"""The companies behind shared plan documents.

A plan through work names its sponsor, the employer: a Summary Plan
Description has to give the sponsor's name and its Employer Identification
Number (29 CFR 2520.102-3(b) and (d)), and its title is often the company's
name, as in "Crumpler Cooperative Welfare Benefit Plan". identify_sponsor
reads both from a document's text with fixed patterns, and only when the
text reads like an employer's plan: an insurer's medical policy names an
insurer, not an employer, and an insurer named as the sponsor is left out
(the InsuranceCompany catalog). The reading asks our own model first
(plan_sponsor_reader) and uses these patterns when no model answers.

link_sponsor finds the company on the running list (PlanSponsor) by its
EIN, then by its name with the punctuation and "LLC", "Inc." and the like
taken off, then by another name it goes by (PlanSponsorOtherName: the short
name its documents use, or the one it had before staff renamed it), never
one with a different EIN, and adds it when it isn't there. The share page's
goal counts the
companies on the list, each once (shared_plan_documents.plan_shares).
Sharers never have to name a company: a document that names none stays
unlinked, and staff can link it in the admin. An employer the person types
on the share page is linked when it matches a company already on the list
(link_typed_employer), marked as theirs; it counts toward the goal only
once a reading or staff confirms the company.
"""

import re
import uuid
from typing import NamedTuple, Optional, Sequence, Union

from django.db import IntegrityError, transaction
from django.db.models import Q

from fighthealthinsurance.models import (
    InsuranceCompany,
    PlanSponsor,
    PlanSponsorOtherName,
    PolicyDocument,
)

#: How much of a document is looked at: the sponsor and its EIN come in the
#: first pages, or in the plan information section near the end.
HEAD_CHARS = 60_000
TAIL_CHARS = 40_000
#: How far past the sponsor's name its EIN may sit to be taken as its own:
#: an EIN elsewhere may be another organization's.
EIN_WINDOW_CHARS = 400

_SP = r"[ \t]"
_EIN = r"(?P<ein>\d{2}-\d{7})(?!\d)"
# The EIN after its label, on the same line or the next.
_EIN_RULE = re.compile(
    rf"\b(?:employer{_SP}+identification{_SP}+(?:number|no\.?|#)|e\.?i\.?n\.?"
    rf"|(?:plan{_SP}+)?sponsor'?s?{_SP}+(?:ein|tax{_SP}+id(?:entification)?"
    rf"(?:{_SP}+(?:number|no\.?))?)|federal{_SP}+tax{_SP}+id(?:entification)?"
    rf"(?:{_SP}+(?:number|no\.?))?)"
    rf"[^\n\d]{{0,40}}\n?[^\n\d]{{0,20}}{_EIN}",
    re.IGNORECASE,
)
# The first character is matched case-sensitively, inside patterns that
# ignore case otherwise: a name starts with a capital or a digit, so a word
# ending ("...ed by Mahoney Mills") is never taken for one.
_NAME_CHARS = r"(?-i:[A-Z0-9])[A-Za-z0-9&.,'()/ -]{1,90}?"
# A line that starts another party's block: an EIN after it is theirs.
_OTHER_PARTY = re.compile(
    rf"^{_SP}*(?:(?:third{_SP}*-?{_SP}*party{_SP}+|claims{_SP}+|plan{_SP}+)?administrator"
    rf"|named{_SP}+fiduciary|trustees?|insurer|insurance{_SP}+company|issuer"
    rf"|agent{_SP}+for{_SP}+(?:service|legal)|service{_SP}+provider|recordkeeper)\b",
    re.IGNORECASE | re.MULTILINE,
)
# "Plan Sponsor: Crumpler Cooperative" or the name on the next line.
_SPONSOR_RULE = re.compile(
    rf"\b(?:plan{_SP}+sponsor|name{_SP}+of{_SP}+(?:the{_SP}+)?(?:plan{_SP}+)?"
    rf"sponsor|employer{_SP}*/{_SP}*plan{_SP}+sponsor|sponsoring{_SP}+employer)"
    # Whole words only: "plan sponsored by" is a sentence, not a label.
    rf"(?![A-Za-z])"
    # The rest of a header such as "Plan Sponsor Name and Address", read
    # whole so none of it is taken for the name.
    rf"(?:{_SP}*(?:[/,&]|and)?{_SP}*(?:name|address)\b)*"
    rf"{_SP}*(?::|is\b)?{_SP}*\n?{_SP}*(?P<name>{_NAME_CHARS})(?=\n|,{_SP}*\d|{_SP}{{2,}}|$)",
    re.IGNORECASE | re.MULTILINE,
)
# "Crumpler Cooperative Welfare Benefit Plan", "... Health and Welfare Plan",
# "... Employee Benefit Plan", "... Group Health Plan".
_PLAN_TITLE_RULE = re.compile(
    rf"(?P<name>[A-Z][A-Za-z0-9&.,'-]*(?:{_SP}+[A-Z0-9&][A-Za-z0-9&.,'-]*){{0,7}}?)"
    rf"{_SP}+(?:Health{_SP}+(?:and|&){_SP}+)?(?:Welfare{_SP}+Benefits?|Employee{_SP}+Benefits?"
    rf"|Welfare|Group{_SP}+Health|Health{_SP}+Benefits?|Medical){_SP}+Plans?\b"
)
# A text reads like an employer's plan with any of these.
_EMPLOYER_SIGNAL = re.compile(
    r"\b(?:plan\s+sponsor|employer\s+identification\s+number|summary\s+plan"
    r"\s+description|welfare\s+benefits?\s+plan|employee\s+benefits?\s+plan"
    r"|erisa|employee\s+retirement\s+income\s+security\s+act|plan\s+administrator"
    r"|group\s+health\s+plan|sponsoring\s+employer)\b",
    re.IGNORECASE,
)
# Words that can open a "... Welfare Plan" title without being a company.
_NOT_A_NAME = {
    "the",
    "this",
    "your",
    "our",
    "a",
    "an",
    "each",
    "any",
    "summary",
    "under",
    "of",
    "for",
    "and",
}
# Taken off the end of a name to match it: the legal form and the like.
_SUFFIXES = {
    "llc",
    "inc",
    "incorporated",
    "corp",
    "corporation",
    "co",
    "company",
    "ltd",
    "limited",
    "lp",
    "llp",
    "plc",
    "pc",
    "pllc",
    "na",
    "the",
}


#: Where a document's company came from (PolicyDocument.plan_sponsor_source).
SOURCE_MODEL = "model"
SOURCE_RULES = "rules"
SOURCE_STAFF = "staff"
#: The employer the person typed on the share page, matched to a company
#: already on the list. Staff see it; it counts toward the goal only once a
#: reading or staff confirms the company (COUNTED_SOURCES).
SOURCE_PERSON = "person"
#: The sources whose company the share page's goal counts.
COUNTED_SOURCES = (SOURCE_MODEL, SOURCE_RULES, SOURCE_STAFF)


class Sponsor(NamedTuple):
    name: str
    ein: str
    #: The document's own line that names the company, when one was quoted.
    evidence: str = ""
    source: str = SOURCE_RULES


def normalize_name(name: str) -> str:
    """A company name to match on: lower case, no punctuation, and no legal
    form ("Crumpler Cooperative, LLC" and "Crumpler Cooperative" match)."""
    lowered = name.lower().replace(".", "").replace("&", " & ")
    words = re.sub(r"[^a-z0-9& ]+", " ", lowered).split()
    while words and words[-1] in _SUFFIXES:
        words.pop()
    while words and words[0] == "the":
        words.pop(0)
    return " ".join(words)


def _clean_name(raw: str) -> str:
    name = re.sub(r"\s+", " ", raw).strip(" ,.;:-")
    # A trailing address or EIN on the same line is not part of the name.
    name = re.split(
        r",\s*\d|\s+\d{2}-\d{7}|\s+(?:EIN|Employer Identification)\b", name
    )[0]
    return name.strip(" ,.;:-")


def known_insurers() -> frozenset[str]:
    """Every insurer name and alternate name in the catalog, normalized."""
    names = set()
    for name, alt_names in InsuranceCompany.objects.values_list("name", "alt_names"):
        for known in [name, *(alt_names or "").splitlines()]:
            known_normalized = normalize_name(known)
            if known_normalized:
                names.add(known_normalized)
    return frozenset(names)


def _is_insurer(normalized: str, insurers: Optional[frozenset[str]] = None) -> bool:
    if not normalized:
        return False
    for known_normalized in known_insurers() if insurers is None else insurers:
        if normalized == known_normalized or normalized.startswith(
            known_normalized + " "
        ):
            return True
    return False


def organization_name(raw: str) -> Optional[str]:
    """``raw`` cleaned into an organization's name, or None when it isn't
    one: too short, or a phrase such as "the" or "summary"."""
    name = _clean_name(raw)
    normalized = normalize_name(name)
    if (
        len(normalized) < 2
        or normalized.split()[0] in _NOT_A_NAME
        or not re.search(r"[a-z]", normalized)
    ):
        return None
    return name


def good_name(raw: str, insurers: Optional[frozenset[str]] = None) -> Optional[str]:
    """``raw`` cleaned into a company name, or None when it isn't one
    (organization_name) or is an insurer we know. ``insurers`` is
    known_insurers(), given when the caller can't read the database itself
    (async code); without it the catalog is read here."""
    name = organization_name(raw)
    if name is None or _is_insurer(normalize_name(name), insurers):
        return None
    return name


def identify_sponsor(text: str) -> Optional[Sponsor]:
    """The employer a plan document names as its sponsor, or None when the
    text doesn't read like an employer's plan or names no company."""
    if not text:
        return None
    part = text[:HEAD_CHARS] + "\n" + text[-TAIL_CHARS:]
    if not _EMPLOYER_SIGNAL.search(part):
        return None
    insurers = known_insurers()
    for match in _SPONSOR_RULE.finditer(part):
        name = good_name(match.group("name"), insurers)
        if name:
            # Only an EIN right after the sponsor's own lines is its EIN.
            end = match.end() + EIN_WINDOW_CHARS
            other = _OTHER_PARTY.search(part, match.end(), end)
            near = _EIN_RULE.search(
                part, match.start(), other.start() if other else end
            )
            return Sponsor(name=name[:300], ein=near.group("ein") if near else "")
    # A plan title names the company but not whose EIN is where.
    for match in _PLAN_TITLE_RULE.finditer(part):
        name = good_name(match.group("name"), insurers)
        if name:
            return Sponsor(name=name[:300], ein="")
    return None


def match_sponsor(sponsor: Sponsor) -> Optional[PlanSponsor]:
    """The company already on the list for ``sponsor``, changing nothing:
    the one with its EIN; failing that one with its name, then one it is
    another name for (PlanSponsorOtherName), but never one whose EIN is a
    different number. Two employers can share a name; their EINs tell them
    apart."""
    normalized = normalize_name(sponsor.name)
    companies = PlanSponsor.objects.all()
    if sponsor.ein:
        company = companies.filter(ein=sponsor.ein).first()
        if company is not None:
            return company
        companies = companies.filter(ein__isnull=True)
    named = companies.filter(normalized_name=normalized).order_by("pk").first()
    if named is not None or not normalized:
        return named
    return (
        companies.filter(other_names__normalized_name=normalized).order_by("pk").first()
    )


def other_name_problem(
    name: str, company: Optional[PlanSponsor], row_id: Optional[int] = None
) -> str:
    """Why ``name`` can't be another name for ``company``, in words staff
    can act on, or "" when it can. No two companies share one, and none is
    a company's own name: match_sponsor would never reach it. ``company`` is
    read as given, saved or not (None: not known yet); ``row_id`` is the
    other name's own row, when it is being changed."""
    normalized = normalize_name(name or "")
    if not normalized:
        return "Give the other name."
    if company is not None and normalized == normalize_name(company.name or ""):
        return "That is this company's own name."
    others = PlanSponsorOtherName.objects.filter(normalized_name=normalized)
    if row_id is not None:
        others = others.exclude(pk=row_id)
    taken = others.select_related("sponsor").first()
    if taken is not None:
        if company is not None and taken.sponsor_id == company.pk:
            return "This company already has that name."
        return (
            f"{taken.sponsor} already has that name. Remove it there first, "
            "or use that company."
        )
    listed = PlanSponsor.objects.filter(normalized_name=normalized)
    if company is not None and company.pk:
        # Its own name as stored is checked above, as this request leaves it.
        listed = listed.exclude(pk=company.pk)
    first = listed.order_by("pk").first()
    if first is not None:
        return (
            f"{first} is already a company on the list. If it is this company, "
            "link its documents to this one and delete it, then add the name."
        )
    return ""


def keep_old_name(
    company: PlanSponsor, old_name: str
) -> Optional[PlanSponsorOtherName]:
    """After staff rename ``company`` from ``old_name``: keep the old name
    as another name for it, so a file that still uses it finds this company
    instead of adding a second, and drop an other name that is now its own.
    None when the old name is not kept: it matches the new one, or another
    company has it (other_name_problem)."""
    with transaction.atomic():
        company.other_names.filter(
            normalized_name=normalize_name(company.name)
        ).delete()
        if other_name_problem(old_name, company):
            return None
        return PlanSponsorOtherName.objects.create(sponsor=company, name=old_name)


def link_typed_employer(
    doc_ids: Sequence[Union[str, uuid.UUID]], name: str
) -> Optional[PlanSponsor]:
    """Link the documents ``doc_ids`` that have no company yet to the
    company on the list matching ``name``, the employer a person typed on
    the share page, marked as theirs (SOURCE_PERSON). Only a company
    already on the list: with no match, nothing is made or linked, and the
    typed name stays in employer_name for staff."""
    name = name.strip()
    if not name or not normalize_name(name):
        return None
    company = match_sponsor(Sponsor(name=name, ein="", source=SOURCE_PERSON))
    if company is None:
        return None
    PolicyDocument.objects.filter(
        pk__in=list(doc_ids), plan_sponsor__isnull=True
    ).update(
        plan_sponsor=company,
        plan_sponsor_source=SOURCE_PERSON,
        plan_sponsor_evidence="",
    )
    return company


def link_sponsor(doc_id: Union[str, uuid.UUID], sponsor: Sponsor) -> PlanSponsor:
    """The company on the running list for ``sponsor`` (match_sponsor),
    added when it isn't there, linked to the document ``doc_id`` if that
    has no company yet and wasn't removed while it was being read."""
    with transaction.atomic():
        company = match_sponsor(sponsor)
        if company is not None and sponsor.ein and not company.ein:
            company.ein = sponsor.ein
            try:
                with transaction.atomic():
                    company.save(update_fields=["ein"])
            except IntegrityError:
                company.refresh_from_db()
        if company is None:
            try:
                with transaction.atomic():
                    company = PlanSponsor.objects.create(
                        name=sponsor.name,
                        normalized_name=normalize_name(sponsor.name),
                        ein=sponsor.ein or None,
                        first_document_id=doc_id,
                    )
            except IntegrityError:
                # Added at the same moment by another reading.
                company = match_sponsor(sponsor)
                if company is None:
                    raise
        # A company the person typed gives way to the one a reading finds:
        # the same company is now confirmed; a different one is linked, and
        # the typed employer_name stays for staff to compare
        # (shared_plan_documents.typed_employer_disagreements).
        open_to_link = Q(plan_sponsor__isnull=True)
        if sponsor.source != SOURCE_PERSON:
            open_to_link |= Q(plan_sponsor_source=SOURCE_PERSON)
        # A person's own papers keep no text, so no quoted line either; a
        # row marked potential spam, or read as not a plan, while it was
        # being looked up gets no company. (The employer a person typed is
        # linked at the save by link_typed_employer.)
        PolicyDocument.objects.filter(open_to_link, pk=doc_id).exclude(
            processing_status__in=(
                PolicyDocument.PROCESSING_REMOVED,
                PolicyDocument.PROCESSING_PERSONAL,
                PolicyDocument.PROCESSING_SPAM,
                PolicyDocument.PROCESSING_NOT_A_PLAN,
            )
            # Nor does a drug list, or coverage that is not through work,
            # as the row stands at this write.
        ).exclude(PolicyDocument.not_through_work()).update(
            plan_sponsor=company,
            plan_sponsor_source=sponsor.source,
            plan_sponsor_evidence=sponsor.evidence,
        )
    return company
