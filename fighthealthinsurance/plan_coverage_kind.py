"""What kind of coverage a shared plan file is for, when its first page
says so plainly: a drug list, a Medicare Advantage plan, a federal employee
plan, or an individual policy bought on a marketplace or off it.

Most shared files are plans through work, and those wait for the company
that sponsors them. These kinds never have one. They are still documents we
keep and read; they are just not counted as a plan through work
(PolicyDocument.through_work) and are not looked up for a company.

Rules only, no model, and empty is better than wrong: a rule fires only on
the first page's own cover or its leading title, and anything less leaves
the file a plan through work. The first page ends at the PDF reader's next
page marker, or after TITLE_CHARS characters. A title is one stored line,
or two that follow each other (a wrapped title), short, starting with a
capital or a digit, with no full stop at its end and none of the words a
sentence uses ("if you", "see", "is available"). The page's cover is the
run of titles it opens with, before its first line that is not one; its
leading title is the first of them, alone or wrapped with the next.

First, a page that is through work is never relabelled: one that names an
employer or plan sponsor, a summary plan description, an employee benefits
title, a contribution tier, the employer's Marketplace notice, a group
Medicare plan, or retiree wording anywhere ("retirees", "retired
employees", "retirement system"). Group words ("group number") rule out
every kind but a federal brochure's cover, which carries them.

- A drug list: its leading title names one ("2026 Formulary", "Your
  Prescription Drug List") and is not a plan document's own title.
- A federal employee plan: a federal brochure's cover, its brochure number
  (RI 71-005) with its "sponsored and administered by" carrier line; or the
  program's name ("Federal Employees Health Benefits", "FEHB", "Postal
  Service Health Benefits", "Federal Employee Program") in a cover title.
  The name in a sentence is never enough.
- Medicare Advantage: a Medicare plan's title on the cover ("Evidence of
  Coverage", "Annual Notice of Changes", "Summary of Benefits" but not
  "... and Coverage") and "Medicare Advantage", "Part C" or "MA-PD" in a
  cover title, the page stating the plan "is a ... Medicare Advantage"
  plan (never a question or an "if"), or the model cover's own words ("Your
  Medicare Health Benefits and Services ...") or a material ID that starts
  with an H or R contract number. A stand-alone drug plan's cover has
  neither.
- An individual policy: its leading title names an individual or family
  policy, and that title or the line after it says it is on the
  Marketplace or off it. A contribution tier ("Individual Coverage") never
  does.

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
# The program's own names, read from a cover title only.
_FEDERAL = re.compile(
    r"\bfederal\s+employees?\s+health\s+benefits\b|\bFEHBP?\b"
    r"|\bfederal\s+employee\s+program\b"
    r"|\bpostal\s+service\s+health\s+benefits\b|\bPSHBP?\b",
    _FLAGS,
)
# A federal brochure's cover: its number and the line naming its carrier.
_BROCHURE_NUMBER = re.compile(r"\bRI\s?7[0-9]-[0-9]{3}\b", _FLAGS)
_CARRIER_LINE = re.compile(r"\bsponsored\s+and\s+administered\s+by\b", _FLAGS)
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
# A group Medicare plan an employer offers its retirees.
_GROUP_MEDICARE = r"\bgroup\s+medicare\b|\bEGWP\b|\bemployer\s+group\s+waiver\b"
# Medicare's drug coverage.
_MEDICARE_PART_D = re.compile(
    r"\bmedicare\s+part\s+d\b|\bpart\s+d\s+(?:prescription\s+)?(?:drug\s+)?"
    r"(?:plan|coverage)s?\b",
    _FLAGS,
)
# The page saying what the plan is, in a sentence ("Crumpler Gold (HMO) is
# a Medicare Advantage plan"), never that it is not one or works beside one.
_IS_MEDICARE_ADVANTAGE = re.compile(
    r"\bis\s+an?\s+(?:[\w()-]+\s+){0,4}?(?:medicare\s+advantage|MA-?PD)\b", _FLAGS
)
# A sentence that asks, or says what would be: never a statement about this plan.
_ASKS_OR_IF = re.compile(
    r"^(?:what|which|how|why|when|who|whether|is|are|can|could|do|does|should"
    r"|if|unless)\b|\b(?:if|whether|unless)\b"
    # A question heading, run into the next sentence when it has no mark.
    r"|\b(?:what|which|who|how|why|where|when)\s+(?:is|are)\b",
    _FLAGS,
)
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
# An individual or family policy's own title. "Individual Coverage" and
# "Family Coverage" are an employer's contribution tiers: a policy says so.
_INDIVIDUAL = re.compile(
    r"\b(?:individual(?:\s+(?:and|&|or)\s+famil(?:y|ies))?|family)\s+"
    r"(?:(?:health|medical|major\s+medical)\s+)?(?:insurance\s+)?"
    r"(?:policy|contract|certificate|evidence\s+of\s+coverage)\b",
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
# A page that is through work, read on the page with its spaces squashed.
# None of these is ever on a federal brochure's cover; "Federal Employees
# Health Benefits" is the program's name, not an employee benefits title.
_THROUGH_WORK = re.compile(
    r"\bplan\s+sponsor\b|\bsummary\s+plan\s+description\b|\byour\s+employer\b"
    r"|\bemployer\s+identification\b|\bpatrocinador\s+del\s+plan\b"
    r"|\bemployer\s*:|\bsponsored\s+by\b|\bemployees?\s+of\b"
    # An employee benefits title.
    r"|(?<!federal\s)\bemployees?\s+(?:medical\s+|health\s+|welfare\s+)?benefits?\b"
    r"|\bemployee\s+handbook\b"
    # A contribution tier, or what an employee pays from their pay.
    r"|\bemployee\s+only\b"
    r"|\bemployee\s*(?:\+|plus|and)\s*(?:spouse|partner|child(?:ren)?|family|one)\b"
    r"|\b(?:monthly|weekly|bi-?weekly|semi-?monthly)\s+contributions?\b"
    r"|\bper\s+pay(?:check|\s+period)\b|\bpayroll\b"
    # The notice an employer must give about the Marketplace.
    r"|\bmarketplace\s+(?:coverage\s+options|notice)\b"
    # A group or retiree plan, an employer's: any retiree wording.
    r"|" + _GROUP_MEDICARE + r"|\bemployer\s+group\b|\bformer\s+employer\b"
    r"|\bretirees?\b|\bretired\s+employees?\b|\bretirement\s+system\b",
    _FLAGS,
)
# Group words: through work, unless the page is a federal brochure's cover.
_GROUP_WORDS = re.compile(
    r"\bgroup\s+(?:health\s+)?plan\b|\bgroup\s+(?:number|no\.?|policy)\b", _FLAGS
)


class CoverageKind(NamedTuple):
    """What the first page says: "formulary" or "" for the document's type,
    a PolicyDocument plan category or "" for its coverage."""

    document_type: str = ""
    plan_category: str = ""


def coverage_kind(text: str) -> CoverageKind:
    """The kind of coverage ``text`` plainly is (module docstring); empty
    where its first page does not say."""
    page = first_page(text)
    squashed = " ".join(page.split())
    federal_cover = bool(_BROCHURE_NUMBER.search(page) and _CARRIER_LINE.search(page))
    if _THROUGH_WORK.search(squashed) or (
        _GROUP_WORDS.search(squashed) and not federal_cover
    ):
        return CoverageKind()
    lines = [line for line in _page_lines(page) if line]
    cover = _cover(lines)
    titles = [title for title, _ in cover]
    leading = _leading(cover, lines)
    federal = (
        FEDERAL_EMPLOYEE
        if federal_cover or any(_FEDERAL.search(title) for title in titles)
        else ""
    )
    if _names_drug_list(leading):
        # A federal plan's drug list is both.
        return CoverageKind(document_type=FORMULARY, plan_category=federal)
    if federal:
        return CoverageKind(plan_category=federal)
    if any(_MEDICARE_TITLE.search(title) for title in titles) and (
        any(_MEDICARE_ADVANTAGE.search(title) for title in titles)
        or _says_it_is_medicare_advantage(squashed)
        or _MEDICARE_ADVANTAGE_COVER.search(squashed)
    ):
        return CoverageKind(plan_category=MEDICARE_ADVANTAGE)
    # The policy's title is the first line when it names one, else the
    # first two read as one: never one line and the next title after it.
    named = [(title, end) for title, end in leading if _INDIVIDUAL.search(title)]
    if named:
        title, end = named[0]
        # Said in its title, or in the line after it, of this policy: not
        # as somewhere else a person may shop.
        said = [title] + lines[end + 1 : end + 2]
        said = [line for line in said if not _ELSEWHERE.search(line)]
        if any(_OFF_MARKETPLACE.search(line) for line in said):
            return CoverageKind(plan_category=OFF_EXCHANGE)
        if any(_ON_MARKETPLACE.search(line) for line in said):
            return CoverageKind(plan_category=MARKETPLACE)
    return CoverageKind()


def _leading(cover: list[tuple[str, int]], lines: list[str]) -> list[tuple[str, int]]:
    """The page's leading title: its first line when that is a title, and
    that line wrapped with the next when the two read as one."""
    leading = cover[:1]
    if len(cover) > 1 and cover[1][1] == 1 and cover[1][0] != lines[1]:
        leading.append(cover[1])
    return leading


def _names_drug_list(leading: list[tuple[str, int]]) -> bool:
    """A leading title that names a drug list and is not a plan document's
    own title."""
    return any(
        _DRUG_LIST.search(title) and not _PLAN_TITLE.search(title)
        for title, _ in leading
    )


def titled_drug_list(text: str) -> bool:
    """Whether the first page of ``text`` leads with a drug list's title,
    as coverage_kind reads one, even on a page that is through work: a plan
    sponsor's drug list is still a drug list."""
    lines = [line for line in _page_lines(first_page(text)) if line]
    return _names_drug_list(_leading(_cover(lines), lines))


def names_medicare_plan(text: str) -> bool:
    """Whether the first page of ``text`` names a Medicare plan: Medicare
    Advantage, Part C or MA-PD, a group Medicare plan (EGWP), Part D, or
    the model Medicare Advantage cover's words or contract number.
    Medicare's appeal rules apply to such a plan, even an employer's."""
    squashed = " ".join(first_page(text).split())
    return bool(
        _MEDICARE_ADVANTAGE.search(squashed)
        or re.search(_GROUP_MEDICARE, squashed, _FLAGS)
        or _MEDICARE_PART_D.search(squashed)
        or _MEDICARE_ADVANTAGE_COVER.search(squashed)
    )


def first_page(text: str) -> str:
    """The first page of ``text``: up to the PDF reader's next page marker,
    and never past TITLE_CHARS characters. A marker with nothing before it
    opens the first page."""
    top = text[:TITLE_CHARS]
    for marker in _PAGE_MARKER_LINE.finditer(top):
        if top[: marker.start()].strip():
            return top[: marker.start()]
    return top


def _says_it_is_medicare_advantage(squashed: str) -> bool:
    """A statement that this plan is a Medicare Advantage plan: never a
    question, and never what would be if something were so."""
    return any(
        _IS_MEDICARE_ADVANTAGE.search(sentence)
        and not sentence.rstrip().endswith("?")
        and not _ASKS_OR_IF.search(sentence)
        for sentence in _SENTENCE_END.split(squashed)
    )


def _is_title(line: str) -> bool:
    return (
        0 < len(line) <= TITLE_LINE_CHARS
        and len(line.split()) <= TITLE_WORDS
        and (line[0].isupper() or line[0].isdigit())
        and not line.endswith((".", ",", ";", "?"))
        and "$" not in line
        # A contents line ends in its page number.
        and not re.search(r"[^\W\d]\W*\s[0-9]{1,3}$", line)
        and not _SENTENCE.search(line.lower())
        and not _SENTENCE_START.match(line.capitalize())
    )


# A page's own marker from the PDF reader, which is no line of the page.
_PAGE_MARKER = re.compile(r"\[Page [0-9]+\]")
_PAGE_MARKER_LINE = re.compile(r"^[ \t]*\[Page [0-9]+\][ \t]*$", re.MULTILINE)


def _page_lines(page: str) -> list[str]:
    return [
        "" if _PAGE_MARKER.fullmatch(line.strip()) else line.strip()
        for line in page.splitlines()
    ]


def _cover(lines: list[str]) -> list[tuple[str, int]]:
    """The titles the page opens with, before its first line that is not a
    title, each with the index of its last line: each line, and each two
    that follow one another and read as one together (a wrapped title).
    Never a piece of a sentence wrapped over lines: a title is not followed
    by a line that carries on in lower case."""

    def carries_on(at: int) -> bool:
        return at < len(lines) and lines[at][:1].islower()

    found: list[tuple[str, int]] = []
    for at, line in enumerate(lines):
        if not _is_title(line) or carries_on(at + 1):
            break
        found.append((line, at))
        if at + 1 < len(lines):
            pair = f"{line} {lines[at + 1]}"
            if _is_title(pair) and not carries_on(at + 2):
                found.append((pair, at + 1))
    return found
