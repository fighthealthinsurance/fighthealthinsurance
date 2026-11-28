"""What kind of coverage a shared plan file is for, when its first page
says so plainly: a drug list, a Medicare Advantage plan, a federal employee
plan, or an individual policy bought on a marketplace or off it.

Most shared files are plans through work, and those wait for the company
that sponsors them. These kinds never have one. They are still documents we
keep and read; they are just not counted as a plan through work
(PolicyDocument.through_work) and are not looked up for a company.

Rules only, no model, on the first TITLE_CHARS characters, so a booklet
that mentions Medicare or its formulary many pages in is not relabelled:

- A drug list: a short heading that names one ("2026 Formulary",
  "Preferred Drug List"), with no plan document's own title before it.
- A federal employee plan: "Federal Employees Health Benefits", "FEHB",
  "Postal Service Health Benefits", or a federal brochure number (RI 71-005).
- Medicare Advantage: a Medicare plan's title ("Evidence of Coverage",
  "Annual Notice of Changes", "Summary of Benefits") with "Medicare
  Advantage", "Part C" or "MA-PD" in those characters. A Medicare title
  that does not say which kind is left alone.
- An individual policy: a heading that names an individual or family
  policy, on the Marketplace when those characters say so, off it when
  they say that; left alone when they say neither.

The first page of a plan through work rules the last two out: a named plan
sponsor, a summary plan description, or "your employer".

Nothing here changes a value a person or staff gave (label_kind's caller
fills only what is empty).
"""

import re
from typing import NamedTuple

#: How far into the text a title or first-page phrase counts.
TITLE_CHARS = 3_000
#: A heading is a line this long at most.
HEADING_CHARS = 90

FORMULARY = "formulary"
FEDERAL_EMPLOYEE = "federal_employee"
MEDICARE_ADVANTAGE = "medicare_advantage"
MARKETPLACE = "aca_marketplace"
OFF_EXCHANGE = "individual_off_exchange"

_FLAGS = re.IGNORECASE

_DRUG_LIST = re.compile(
    r"\bformulary\b|\b(?:preferred|prescription|covered)\s+drug\s+list\b"
    r"|\bdrug\s+list\b|\blist\s+of\s+covered\s+drugs\b"
    r"|\bformulario\b|\blista\s+de\s+medicamentos\b",
    _FLAGS,
)
# Words that make a line about a drug list, not the list's own heading.
_ABOUT_A_DRUG_LIST = re.compile(
    r"\b(?:see|refer|check|our|your|the\s+plan'?s|in\s+the|on\s+the|a\s+copy)\b"
    r"|\b(?:consulte|nuestro|su)\b",
    _FLAGS,
)
_PLAN_TITLE = re.compile(
    r"\bsummary\s+of\s+benefits\b|\bbenefits?\s+summary\b"
    r"|\bsummary\s+plan\s+description\b|\bevidence\s+of\s+(?:coverage|benefits)\b"
    r"|\bcertificate\s+of\s+(?:coverage|insurance)\b|\bschedule\s+of\s+benefits\b"
    r"|\bbenefits?\s+(?:booklet|guide)\b|\bmember\s+handbook\b"
    r"|\bresumen\s+de\s+(?:los\s+)?beneficios\b|\bevidencia\s+de\s+cobertura\b",
    _FLAGS,
)
_FEDERAL = re.compile(
    r"\bfederal\s+employees?\s+health\s+benefits\b|\bFEHB\b"
    r"|\bpostal\s+service\s+health\s+benefits\b|\bPSHB\b"
    r"|\bRI\s?7[0-9]-[0-9]{3}\b",
    _FLAGS,
)
_MEDICARE_TITLE = re.compile(
    r"\bevidence\s+of\s+coverage\b|\bannual\s+notice\s+of\s+changes?\b"
    r"|\bsummary\s+of\s+benefits\b|\bevidencia\s+de\s+cobertura\b",
    _FLAGS,
)
_MEDICARE_ADVANTAGE = re.compile(
    r"\bmedicare\s+advantage\b|\bmedicare\s+part\s+c\b|\bMA-?PD\b", _FLAGS
)
_INDIVIDUAL = re.compile(
    r"\bindividual(?:\s+(?:and|&|or)\s+famil(?:y|ies))?\s+"
    r"(?:(?:health|medical|major\s+medical)\s+)?(?:insurance\s+)?"
    r"(?:policy|plan|contract|coverage|certificate)\b",
    _FLAGS,
)
_ON_MARKETPLACE = re.compile(
    r"\bhealth\s+insurance\s+marketplace\b|\bhealthcare\.gov\b"
    r"|\bqualified\s+health\s+plan\b|\b(?:state|health)\s+(?:insurance\s+)?exchange\b",
    _FLAGS,
)
_OFF_MARKETPLACE = re.compile(
    r"\boff[\s-]+(?:the[\s-]+)?(?:exchange|marketplace)\b"
    r"|\bnot\s+(?:sold|offered|purchased|bought|available)\s+(?:on|through)\s+"
    r"(?:the\s+)?(?:health\s+insurance\s+)?(?:marketplace|exchange)\b",
    _FLAGS,
)
_THROUGH_WORK = re.compile(
    r"\bplan\s+sponsor\b|\bsummary\s+plan\s+description\b|\byour\s+employer\b"
    r"|\bemployer\s+identification\b|\bgroup\s+(?:health\s+)?plan\b"
    r"|\bgroup\s+(?:number|no\.?|policy)\b|\bpatrocinador\s+del\s+plan\b",
    _FLAGS,
)


class CoverageKind(NamedTuple):
    """What the first page says: "formulary" or "" for the document's type,
    a PolicyDocument plan category or "" for its coverage."""

    document_type: str = ""
    plan_category: str = ""


def coverage_kind(text: str) -> CoverageKind:
    """The kind of coverage ``text`` plainly is (module docstring); empty
    where its first page does not say."""
    top = text[:TITLE_CHARS]
    if _is_drug_list(top):
        return CoverageKind(document_type=FORMULARY)
    if _FEDERAL.search(top):
        return CoverageKind(plan_category=FEDERAL_EMPLOYEE)
    if _THROUGH_WORK.search(top):
        return CoverageKind()
    if _MEDICARE_TITLE.search(top) and _MEDICARE_ADVANTAGE.search(top):
        return CoverageKind(plan_category=MEDICARE_ADVANTAGE)
    if any(_INDIVIDUAL.search(line) for line in _headings(top)):
        if _OFF_MARKETPLACE.search(top):
            return CoverageKind(plan_category=OFF_EXCHANGE)
        if _ON_MARKETPLACE.search(top):
            return CoverageKind(plan_category=MARKETPLACE)
    return CoverageKind()


def _headings(top: str) -> list[str]:
    return [
        line.strip()
        for line in top.splitlines()
        if 0 < len(line.strip()) <= HEADING_CHARS
    ]


def _is_drug_list(top: str) -> bool:
    """A heading names a drug list, before any plan document's own title."""
    title = _PLAN_TITLE.search(top)
    before_title = top[: title.start()] if title else top
    return any(
        _DRUG_LIST.search(line) and not _ABOUT_A_DRUG_LIST.search(line)
        for line in _headings(before_title)
    )
