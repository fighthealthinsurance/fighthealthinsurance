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
line, or two that follow each other (a wrapped title), short, starting
with a capital or a digit, with no full stop at its end and none of the
words a sentence about something uses ("if you", "see", "is available",
"coordination"), and never a piece of a sentence wrapped over lines.

- A drug list: a title that names one ("2026 Formulary", "Your
  Prescription Drug List"), with no plan document's own title before it.
- A federal employee plan: the program's name in full ("Federal Employees
  Health Benefits", "Postal Service Health Benefits") or a federal brochure
  number (RI 71-005) on a line that is not about other coverage, or its
  short name ("FEHB", "FEHBP") in a title. Judged first: a federal
  brochure's "sponsored and administered by" names its carrier.
- Medicare Advantage: a Medicare plan's title ("Evidence of Coverage",
  "Annual Notice of Changes", "Summary of Benefits" but not "... and
  Coverage") and "Medicare Advantage", "Part C" or "MA-PD" in a title, the
  page saying the plan "is a ... Medicare Advantage" plan, or the model
  cover's own words ("Your Medicare Health Benefits and Services ...") or
  a material ID that starts with an H or R contract number. A stand-alone
  drug plan's cover has neither. A Medicare title that does not say which kind
  is left alone.
- An individual policy: a title that names an individual or family policy,
  on the Marketplace when a title or short line says so, off it when one
  says that; left alone when they say neither.

A first page that reads as a plan through work rules the rest out: a
named plan sponsor or employer, a summary plan description, or "your
employer".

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

# Words of a sentence about something, never of its title, whatever its
# capitals ("IF YOU ENROLL IN ..."). "May" alone is a month.
_SENTENCE = re.compile(
    r"\b(?:is|are|was|if|you|can|will|see|refer|check|at|when|please|also"
    r"|(?:you|they|it|we|plan)\s+may"
    r"|available|information|coordination|coordinated?|coordinates"
    r"|pays?|primary|secondary"
    r"|eligible|enroll(?:ed|s|ing)?|buy|shop|compare|contact|call|visit"
    r"|consulte|si|usted|puede)\b"
)
# The words a sentence starts with, whatever its capitals.
_SENTENCE_START = re.compile(
    r"(?:If|You|See|Please|When|This|These|Refer|Check|Contact|Call|Visit"
    r"|Coordination|For\s+(?:more\s+)?information|Important)\b"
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
    r"|\bbenefits?\s+(?:booklet|guide|handbook)\b"
    r"|\bguide\s+to\s+your\s+benefits\b|\b(?:member|employee)\s+handbook\b"
    r"|\bresumen\s+de\s+(?:los\s+)?beneficios\b|\bevidencia\s+de\s+cobertura\b",
    _FLAGS,
)
_FEDERAL = re.compile(
    r"\bfederal\s+employees?\s+health\s+benefits\b|\bFEHBP?\b"
    r"|\bfederal\s+employee\s+program\b"
    r"|\bpostal\s+service\s+health\s+benefits\b|\bPSHBP?\b"
    r"|\bRI\s?7[0-9]-[0-9]{3}\b",
    _FLAGS,
)
# What only a federal plan's own cover has: the program's name in full, or
# its brochure number. Read from any line that is not about other coverage.
_FEDERAL_COVER = re.compile(
    r"\bfederal\s+employees?\s+health\s+benefits\b"
    r"|\bpostal\s+service\s+health\s+benefits\b|\bRI\s?7[0-9]-[0-9]{3}\b",
    _FLAGS,
)
_ABOUT_OTHER_COVERAGE = re.compile(
    r"\bnot\b|\bif\s+you\b|\bwhen\s+you\b|\balso\b|\bcoordinat\w*"
    r"|\b(?:primary|secondary)\b|\beligible\b|\bother\s+coverage\b"
    r"|\benroll(?:ed|s|ing)?\s+in\b|\bcovered\s+(?:by|under)\b|\bpays?\b",
    _FLAGS,
)
# The government's model cover for a Medicare Advantage plan: its second
# title line, or a material ID that starts with an H or R contract number.
# A stand-alone drug plan's cover says "Your Medicare Prescription Drug
# Coverage as a Member of" and has an S contract number: not this.
_MEDICARE_ADVANTAGE_COVER = re.compile(
    r"\b(?i:medicare\s+health\s+benefits\s+and\s+services)\b"
    r"|\b[HR][0-9]{4}[_-][A-Za-z0-9]",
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
# The page saying what the plan is, in a sentence ("Crumpler Gold (HMO) is
# a Medicare Advantage plan"), never that it is not one or works beside one.
_IS_MEDICARE_ADVANTAGE = re.compile(
    r"\bis\s+an?\s+(?:[\w()-]+\s+){0,4}?(?:medicare\s+advantage|MA-?PD)\b", _FLAGS
)
_INDIVIDUAL = re.compile(
    r"\bindividual(?:\s+(?:and|&|or)\s+famil(?:y|ies))?\s+"
    r"(?:(?:health|medical|major\s+medical)\s+)?(?:insurance\s+)?"
    r"(?:policy|plan|contract|coverage|certificate|evidence\s+of\s+coverage)\b"
    # "Family Coverage" is a row of an employer's premium table; a family
    # policy says policy.
    r"|\bfamily\s+(?:(?:health|medical)\s+)?(?:insurance\s+)?"
    r"(?:policy|contract|certificate)\b",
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
    r"|\boutside\s+(?:of\s+)?(?:the\s+)?(?:health\s+insurance\s+)?"
    r"(?:marketplace|exchange)\b"
    r"|\bnot\s+(?:sold|offered|purchased|bought|available)\s+(?:on|through)\s+"
    r"(?:the\s+)?(?:health\s+insurance\s+)?(?:marketplace|exchange)\b",
    _FLAGS,
)
# A line about other coverage a person could get.
_ELSEWHERE = re.compile(
    r"\b(?:you|they)\s+(?:can|may|could|might)\b|\b(?:buy|shop|compare|also|if)\b"
    r"|\bfor\s+(?:more\s+)?information\b|\bvisit\b|\blearn\s+more\b|\bother\s+coverage\b",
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
    r"|\bemployer\s+identification\b|\bpatrocinador\s+del\s+plan\b"
    r"|\bemployer\s*:|\bsponsored\s+by\b|\bemployees?\s+of\b",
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
    titles = _titles(top)
    # Before the employer words: a federal brochure's cover says who it is
    # "sponsored and administered by", and that is its carrier.
    federal = FEDERAL_EMPLOYEE if _is_federal(top, titles) else ""
    if not federal and (_NAMES_AN_EMPLOYER.search(top) or _THROUGH_WORK.search(top)):
        return CoverageKind()
    if _is_drug_list(top):
        # A federal plan's drug list is both.
        return CoverageKind(document_type=FORMULARY, plan_category=federal)
    if federal:
        return CoverageKind(plan_category=federal)
    squashed = " ".join(top.split())
    if _MEDICARE_TITLE.search(top) and (
        any(_MEDICARE_ADVANTAGE.search(title) for title in titles)
        or _IS_MEDICARE_ADVANTAGE.search(squashed)
        or _MEDICARE_ADVANTAGE_COVER.search(squashed)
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


def _is_federal(top: str, titles: list[str]) -> bool:
    """The program's short name in a title, or what only its own cover has
    (_FEDERAL_COVER) on a line that is not about other coverage."""
    return any(_FEDERAL.search(title) for title in titles) or any(
        _FEDERAL_COVER.search(line) and not _ABOUT_OTHER_COVERAGE.search(line)
        for line in top.splitlines()
    )


def _is_title(line: str) -> bool:
    return (
        0 < len(line) <= TITLE_LINE_CHARS
        and len(line.split()) <= TITLE_WORDS
        and (line[0].isupper() or line[0].isdigit())
        and not line.endswith((".", ",", ";"))
        and "$" not in line
        # A contents line ends in its page number.
        and not re.search(r"[^\W\d]\W*\s[0-9]{1,3}$", line)
        and not _SENTENCE.search(line.lower())
        and not _SENTENCE_START.match(line.capitalize())
    )


# A page's own marker from the PDF reader, which is no line of the page.
_PAGE_MARKER = re.compile(r"\[Page [0-9]+\]")


def _titles(top: str) -> list[str]:
    """The titles in ``top``: each stored line that reads as one, and each
    two that follow one another and read as one together (a wrapped title).
    Never a piece of a sentence wrapped over lines: the line before a title
    is blank, a title itself, or ends its sentence, and the line after does
    not carry on in lower case."""
    lines = [
        "" if _PAGE_MARKER.fullmatch(line.strip()) else line.strip()
        for line in top.splitlines()
    ]

    def starts_fresh(at: int) -> bool:
        before = lines[at - 1] if at else ""
        return not before or _is_title(before) or before.endswith((".", ":", "!", "?"))

    def ends_there(at: int) -> bool:
        after = lines[at + 1] if at + 1 < len(lines) else ""
        return not after or not after[0].islower()

    found = []
    for at, line in enumerate(lines):
        if not line or not starts_fresh(at):
            continue
        if _is_title(line) and ends_there(at):
            found.append(line)
        if at + 1 < len(lines) and lines[at + 1]:
            pair = f"{line} {lines[at + 1]}"
            if _is_title(pair) and ends_there(at + 1):
                found.append(pair)
    return found


def _is_drug_list(top: str) -> bool:
    """A title names a drug list, before any plan document's own title."""
    title = _PLAN_TITLE.search(top)
    before_title = top[: title.start()] if title else top
    return any(_DRUG_LIST.search(line) for line in _titles(before_title))
