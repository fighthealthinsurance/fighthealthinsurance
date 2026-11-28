"""What kind of coverage a shared plan file is for, when its first page
says so plainly: a drug list, a Medicare Advantage plan, a federal employee
plan, or an individual policy bought on a marketplace or off it.

Most shared files are plans through work, and those wait for the company
that sponsors them. These kinds never have one. They are still documents we
keep and read; they are just not counted as a plan through work
(PolicyDocument.through_work) and are not looked up for a company.

Rules only, no model, on the first TITLE_CHARS characters, and on titles
there, not sentences: a booklet that mentions Medicare, its formulary, the
Marketplace or federal coverage is not relabelled. A title is one stored
line, or two that follow each other (a wrapped title), short, with no full
stop at its end and none of the words a sentence about something uses
("if you", "see", "is available", "coordination").

- A drug list: a title that names one ("2026 Formulary", "Your
  Prescription Drug List"), with no plan document's own title before it.
- A federal employee plan: a title with "Federal Employees Health
  Benefits", "FEHB", "FEHBP", "Postal Service Health Benefits", or a federal
  brochure number (RI 71-005).
- Medicare Advantage: a Medicare plan's title ("Evidence of Coverage",
  "Annual Notice of Changes", "Summary of Benefits" but not "... and
  Coverage") and "Medicare Advantage", "Part C" or "MA-PD" in a line that
  is not about having both. A Medicare title that does not say which kind
  is left alone.
- An individual policy: a title that names an individual or family policy,
  on the Marketplace when a title or short line says so, off it when one
  says that; left alone when they say neither.

A first page that reads as a plan through work rules all of them out: a
named plan sponsor, a summary plan description, or "your employer".

Nothing here changes a value a person or staff gave (label_kind's caller
fills only what is empty).
"""

import re
from typing import NamedTuple

#: How far into the text a title or first-page phrase counts.
TITLE_CHARS = 3_000
#: A title is this long at most, in characters and in words.
TITLE_LINE_CHARS = 70
TITLE_WORDS = 10

FORMULARY = "formulary"
FEDERAL_EMPLOYEE = "federal_employee"
MEDICARE_ADVANTAGE = "medicare_advantage"
MARKETPLACE = "aca_marketplace"
OFF_EXCHANGE = "individual_off_exchange"

_FLAGS = re.IGNORECASE

# Words of a sentence about something, never of its title.
_SENTENCE = re.compile(
    r"\b(?:is|are|was|if|you|can|may|will|see|refer|check|at|when|please|also"
    r"|available|information|coordinat\w*|pays?|primary|secondary|eligible"
    r"|enroll\w*|buy|shop|compare|contact|call|visit)\b"
    r"|\b(?:consulte|si|usted|puede)\b",
    _FLAGS,
)
_DRUG_LIST = re.compile(
    r"\bformulary\b|\b(?:preferred|prescription|covered)\s+drug\s+list\b"
    r"|\bdrug\s+list\b|\blist\s+of\s+covered\s+drugs\b"
    r"|\bformulario\b|\blista\s+de\s+medicamentos\b",
    _FLAGS,
)
_PLAN_TITLE = re.compile(
    r"\bsummary\s+of\s+benefits\b|\bbenefits?\s+summary\b"
    r"|\bsummary\s+plan\s+description\b|\bevidence\s+of\s+(?:coverage|benefits)\b"
    r"|\bcertificate\s+of\s+(?:coverage|insurance)\b|\bschedule\s+of\s+benefits\b"
    r"|\bbenefits?\s+(?:booklet|guide)\b|\bguide\s+to\s+your\s+benefits\b"
    r"|\bmember\s+handbook\b"
    r"|\bresumen\s+de\s+(?:los\s+)?beneficios\b|\bevidencia\s+de\s+cobertura\b",
    _FLAGS,
)
_FEDERAL = re.compile(
    r"\bfederal\s+employees?\s+health\s+benefits\b|\bFEHBP?\b"
    r"|\bpostal\s+service\s+health\s+benefits\b|\bPSHBP?\b"
    r"|\bRI\s?7[0-9]-[0-9]{3}\b",
    _FLAGS,
)
_MEDICARE_TITLE = re.compile(
    r"\bevidence\s+of\s+coverage\b|\bannual\s+notice\s+of\s+changes?\b"
    r"|\bsummary\s+of\s+benefits\b(?!\s+(?:and|&)\s+coverage)"
    r"|\bevidencia\s+de\s+cobertura\b",
    _FLAGS,
)
_MEDICARE_ADVANTAGE = re.compile(
    r"\bmedicare\s+advantage\b|\bmedicare\s*\(?\s*part\s+c\b|\bMA-?PD\b", _FLAGS
)
# A line about having Medicare Advantage as well as this plan.
_ALONGSIDE = re.compile(
    r"\bif\s+you\b|\bwhen\s+you\b|\benroll\w*\s+in\b|\bjoin\b|\balso\b"
    r"|\bcoordinat\w*|\bpays?\s+(?:first|second|primary|secondary)\b"
    r"|\b(?:primary|secondary)\b|\beligible\b|\bother\s+coverage\b",
    _FLAGS,
)
_INDIVIDUAL = re.compile(
    r"\bindividual(?:\s+(?:and|&|or)\s+famil(?:y|ies))?\s+"
    r"(?:(?:health|medical|major\s+medical)\s+)?(?:insurance\s+)?"
    r"(?:policy|plan|contract|coverage|certificate|evidence\s+of\s+coverage)\b",
    _FLAGS,
)
_ON_MARKETPLACE = re.compile(
    r"\bhealth\s+insurance\s+marketplace\b|\bhealthcare\.gov\b"
    r"|\bqualified\s+health\s+plan\b|\b(?:state|health)\s+(?:insurance\s+)?exchange\b"
    r"|\bon[\s-]+exchange\b",
    _FLAGS,
)
_OFF_MARKETPLACE = re.compile(
    r"\boff[\s-]+(?:the[\s-]+)?(?:exchange|marketplace)\b"
    r"|\bnot\s+(?:sold|offered|purchased|bought|available)\s+(?:on|through)\s+"
    r"(?:the\s+)?(?:health\s+insurance\s+)?(?:marketplace|exchange)\b",
    _FLAGS,
)
# A line about other coverage a person could get.
_ELSEWHERE = re.compile(
    r"\b(?:you|they)\s+(?:can|may|could|might)\b|\b(?:buy|shop|compare|also|if)\b",
    _FLAGS,
)
_THROUGH_WORK = re.compile(
    r"\bplan\s+sponsor\b|\bsummary\s+plan\s+description\b|\byour\s+employer\b"
    r"|\bemployer\s+identification\b|\bgroup\s+(?:health\s+)?plan\b"
    r"|\bgroup\s+(?:number|no\.?|policy)\b|\bpatrocinador\s+del\s+plan\b",
    _FLAGS,
)
# The strongest of those: a federal brochure can say "group", never these.
_NAMES_AN_EMPLOYER = re.compile(
    r"\bplan\s+sponsor\b|\bsummary\s+plan\s+description\b|\byour\s+employer\b"
    r"|\bemployer\s+identification\b|\bpatrocinador\s+del\s+plan\b",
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
    if _NAMES_AN_EMPLOYER.search(top):
        return CoverageKind()
    titles = _titles(top)
    if any(_FEDERAL.search(title) for title in titles):
        return CoverageKind(plan_category=FEDERAL_EMPLOYEE)
    if _THROUGH_WORK.search(top):
        return CoverageKind()
    if _is_drug_list(top):
        return CoverageKind(document_type=FORMULARY)
    if _MEDICARE_TITLE.search(top) and any(
        _MEDICARE_ADVANTAGE.search(line) and not _ALONGSIDE.search(line)
        for line in top.splitlines()
    ):
        return CoverageKind(plan_category=MEDICARE_ADVANTAGE)
    if any(_INDIVIDUAL.search(title) for title in titles):
        # Said of this policy, not as somewhere else a person may shop.
        said = [line for line in top.splitlines() if not _ELSEWHERE.search(line)]
        if any(_OFF_MARKETPLACE.search(line) for line in said):
            return CoverageKind(plan_category=OFF_EXCHANGE)
        if any(_ON_MARKETPLACE.search(line) for line in said):
            return CoverageKind(plan_category=MARKETPLACE)
    return CoverageKind()


def _is_title(line: str) -> bool:
    return (
        0 < len(line) <= TITLE_LINE_CHARS
        and len(line.split()) <= TITLE_WORDS
        and not line.endswith((".", ",", ";"))
        and not _SENTENCE.search(line)
    )


def _titles(top: str) -> list[str]:
    """The titles in ``top``: each stored line that reads as one, and each
    two that follow one another and read as one together (a wrapped title)."""
    lines = [line.strip() for line in top.splitlines() if line.strip()]
    pairs = [f"{first} {second}" for first, second in zip(lines, lines[1:])]
    return [line for line in lines + pairs if _is_title(line)]


def _is_drug_list(top: str) -> bool:
    """A title names a drug list, before any plan document's own title."""
    title = _PLAN_TITLE.search(top)
    before_title = top[: title.start()] if title else top
    return any(_DRUG_LIST.search(line) for line in _titles(before_title))
