"""The company behind a shared plan document, and the plan's insurer, year
and type, read by our own model.

Plan documents name their sponsor in many ways ("Plan Sponsor: ...", "This
plan is sponsored by ...", a title, a table in the back), so fixed patterns
miss some and misread others (plan_sponsors.identify_sponsor, kept as the
fallback). Here one of our internal models reads the parts of the document
that name parties and answers in JSON: the employer that sponsors the plan,
its EIN, and the line that says so; and in the same answer the plan's
insurer, its plan year and its type, each with the line that says so.

Nothing it says is taken on trust. A sponsor is used only when:

* the line it quotes is in the document, word for word (spacing and case
  aside), and names the company in full;
* the name is a company, not an insurer from our catalog or a phrase;
* an EIN is nine digits and sits in that line or just after it, before
  another party is named (otherwise it is dropped and the company kept).

An answer whose sponsor fails a check counts as no answer and the next
model is asked; when none passes, the fixed patterns get their turn. The
insurer, year and type come from the answer used, or, when none was, from
the answers whose sponsor failed (a benefit summary names no employer, and
a model may give its insurer as one), each checked on its own and dropped
alone (checked_facts): its line must be in the document and, with personal
details taken out, still give it. The insurer's name must be in its line in
full; the fuller name of a catalog insurer is taken when the line gives one
(_fullest_name), and a name the line gives only part of passes when the
text gives it whole or the part is a catalog insurer. The year is four
digits from EARLIEST_PLAN_YEAR to next year, in a line with plan-year words
or in a heading near the top (_is_a_title). The type is one of
PolicyDocument.PLAN_CATEGORY_CHOICES with a word that names that kind of
plan.

When a model finds no sponsor in a document longer than its excerpt, it
reads once more: the passages around party words the excerpt left out
(second_excerpt), within the same TOTAL_TIMEOUT_SECONDS.

Only internal models are asked (infer_with_fallback's default), so the
document's text never leaves our servers. The company it finds counts at
once; staff can check it in the admin, where the quoted line is shown,
without anything waiting on them.
"""

from __future__ import annotations

import asyncio
import bisect
import json
import re
from typing import NamedTuple, Optional

from django.utils import timezone
from loguru import logger

from fighthealthinsurance.models import PolicyDocument
from fighthealthinsurance.plan_sponsors import (
    _OTHER_PARTY,
    EIN_WINDOW_CHARS,
    _is_insurer,
    SOURCE_MODEL,
    Sponsor,
    good_name,
    normalize_name,
    organization_name,
)

#: How much of a document the model reads: the opening pages, the closing
#: pages (where an SPD's plan information section often sits) and the
#: passages around the words that name parties, within one budget that fits
#: our smallest internal model's context with room for its answer.
HEAD_CHARS = 6_000
TAIL_CHARS = 3_000
WINDOW_CHARS = 700
MAX_EXCERPT_CHARS = 14_000
#: The second look at a long document whose excerpt named no sponsor: the
#: passages around party words the excerpt left out, the sponsor's own
#: words first, at most this many characters. One more model call at most.
SECOND_EXCERPT_CHARS = 8_000
#: The quoted line kept as evidence, at most.
EVIDENCE_CHARS = 300
#: The earliest plan year taken from a document; the latest is next year.
EARLIEST_PLAN_YEAR = 2000
#: Words near which a sponsor is named.
_PARTY_WORDS = re.compile(
    r"sponsor|employer\s+identification|\bEIN\b|plan\s+administrator"
    r"|name\s+of\s+(?:the\s+)?plan|welfare\s+benefit|group\s+health\s+plan"
    r"|provided\s+by\s+your\s+employer|offered\s+by",
    re.IGNORECASE,
)
#: Words near which an insurer is named.
_INSURER_WORDS = re.compile(
    r"insured\s+by|underwritten|insurance\s+company|insurer|issued\s+by"
    r"|administered\s+by|claims\s+administrator|third[\s-]+party\s+administrator",
    re.IGNORECASE,
)
#: The party words that name the sponsor itself, read first the second time.
_SPONSOR_WORDS = re.compile(r"sponsor|employer\s+identification|\bEIN\b", re.IGNORECASE)
_NOT_UNDER_ERISA = (
    r"non-?erisa|not\s+(?:subject\s+to|governed\s+by|covered\s+by)\s+erisa"
    r"|exempt\s+from\s+erisa|not\s+an?\s+erisa"
)
_ERISA_DENIED = re.compile(_NOT_UNDER_ERISA, re.IGNORECASE)
_ERISA_ITSELF = re.compile(
    r"\berisa\b|employee\s+retirement\s+income\s+security\s+act", re.IGNORECASE
)
_OFF_EXCHANGE = re.compile(
    r"off[\s-]+(?:the[\s-]+)?(?:exchange|marketplace)"
    r"|outside\s+(?:of\s+)?(?:the\s+)?(?:health\s+insurance\s+)?(?:marketplace|exchange)"
    r"|not\s+(?:sold|offered|purchased|bought|available)\s+(?:on|through|in)\s+"
    r"(?:the\s+)?(?:health\s+insurance\s+)?(?:marketplace|exchange)",
    re.IGNORECASE,
)
#: Words that name each kind of plan (PolicyDocument.PLAN_CATEGORY_CHOICES
#: but "unknown"): a type is kept only when its quoted line holds one.
_PLAN_TYPE_WORDS = {
    "employer_erisa": re.compile(
        r"\berisa\b|employee\s+retirement\s+income\s+security\s+act"
        # What only an ERISA plan has: its summary plan description, and
        # the agency its notice of rights names.
        r"|summary\s+plan\s+description|employee\s+benefits\s+security\s+administration",
        re.IGNORECASE,
    ),
    "employer_non_erisa": re.compile(
        _NOT_UNDER_ERISA + r"|governmental\s+plan|church\s+plan|government\s+employer",
        re.IGNORECASE,
    ),
    "federal_employee": re.compile(
        r"federal\s+employees?\s+health\s+benefits|\bfehbp?\b"
        r"|federal\s+employee\s+program"
        r"|postal\s+service\s+health\s+benefits|\bpshbp?\b",
        re.IGNORECASE,
    ),
    "aca_marketplace": re.compile(
        r"marketplace|\bexchange\b|healthcare\.gov", re.IGNORECASE
    ),
    "medicare_traditional": re.compile(r"\bmedicare\b", re.IGNORECASE),
    "medicare_advantage": re.compile(
        r"medicare\s+advantage|\bpart\s+c\b|\bma-?pd\b", re.IGNORECASE
    ),
    "medicaid_chip": re.compile(
        r"\bmedicaid\b|\bchip\b|children'?s\s+health\s+insurance\s+program"
        r"|\bmedi-?cal\b",
        re.IGNORECASE,
    ),
    "tricare": re.compile(r"\btricare\b", re.IGNORECASE),
    "va": re.compile(r"\bveterans?\b", re.IGNORECASE),
    "individual_off_exchange": _OFF_EXCHANGE,
    "short_term": re.compile(r"\bshort[\s-]*term\b", re.IGNORECASE),
}
#: A line about another plan working alongside Medicare ("if you have
#: Medicare, this plan pays secondary"), which names Medicare without being
#: it. Not "Original Medicare pays primary", which is about Medicare itself.
_ALONGSIDE_MEDICARE = re.compile(
    r"\b(?:this|the|our|your)\s+(?:plan|coverage|policy)\s+(?:pays|is|will\s+pay)"
    r"\s+(?:as\s+)?(?:primary|secondary)|\b(?:primary|secondary)\s+to\s+medicare"
    r"|coordinat\w*\s+(?:of\s+)?benefits|if\s+you\s+(?:have|are\s+(?:eligible|enrolled))"
    r"|eligible\s+for\s+medicare",
    re.IGNORECASE,
)
#: Words in a quoted line that rule a type out though its own words are
#: there: Medicare Advantage, or a plan working alongside Medicare, is not
#: Original Medicare; an off-exchange plan is not a Marketplace one.
_PLAN_TYPE_DENIED: dict[str, tuple[re.Pattern[str], ...]] = {
    "employer_erisa": (
        _ERISA_DENIED,
        # A governmental or church plan has a summary plan description too.
        re.compile(
            r"governmental\s+plan|church\s+plan|government\s+employer", re.IGNORECASE
        ),
    ),
    "aca_marketplace": (_OFF_EXCHANGE,),
    "medicare_traditional": (
        _PLAN_TYPE_WORDS["medicare_advantage"],
        _ALONGSIDE_MEDICARE,
    ),
}
#: Words that make a quoted line give the plan's own year (its coverage
#: period or plan year, or a title such as "2026 Evidence of Coverage"),
#: not a revision or print date.
_PLAN_YEAR_WORDS = re.compile(
    r"plan\s+year|coverage\s+(?:period|year|begins|beginning|starts)"
    r"|(?:benefit|policy|contract)\s+(?:period|year)|calendar\s+year"
    r"|effective|begins|beginning"
    r"|evidence\s+of\s+coverage|certificate\s+of\s+coverage|summary\s+of\s+benefits"
    r"|benefits?\s+(?:booklet|guide|summary)|open\s+enrollment"
    r"|evidencia\s+de\s+cobertura|resumen\s+de\s+beneficios"
    r"|per[ií]odo\s+de\s+cobertura|a[ñn]o\s+del\s+plan|vigen(?:te|cia)",
    re.IGNORECASE,
)
#: A heading near the top can give the plan's year with none of those words
#: ("Crumpler Cooperative 2026 Medical Plan"): a short line, this far into
#: the text at most, that names a plan and holds one year and no other
#: number...
TITLE_CHARS = 3_000
TITLE_LINE_CHARS = 80
TITLE_LINES = 3
TITLE_YEARS_BACK = 3
_TITLE_WORDS = re.compile(
    r"\b(?:plans?|benefits?|coverage|health|medical|dental|vision|handbook"
    r"|booklet|guide|summary|certificate|enrollment|spd"
    r"|beneficios|cobertura|salud|m[eé]dico|gu[ií]a|resumen|certificado)\b",
    re.IGNORECASE,
)
#: ...and nothing that makes a year a revision or print date, or a drug
#: list's year.
_NOT_THE_PLAN_YEAR = re.compile(
    r"revis|\brev\b|updat|print|copyright|\u00a9|\(c\)|version|\bform\b|as\s+of"
    r"|publish|issued|dated|formular|drug\s+list|prescription|\bedition\b"
    # A label and its value ("Date of Birth: 2001") is a person's or a
    # form's field, never a title.
    r"|:\s*[0-9]|birth|\bd\.?\s*o\.?\s*b\b|\bborn\b|nacimiento"
    # A group, policy or member number can look like a year, colon or not.
    r"|\b(?:group|policy|member|account|contract|id|no|number)\b\.?"
    r"[\s:#‐-―-]*[0-9]|#\s*[0-9]"
    r"|actualiz|impres|formulario|medicamentos"
    # A month makes it a date, with or without a day.
    r"|\b(?:january|february|march|april|may|june|july|august|september"
    r"|october|november|december|jan|feb|mar|apr|jun|jul|aug|sept?|oct|nov|dec)\b"
    r"|\b(?:enero|febrero|marzo|abril|mayo|junio|julio|agosto|septiembre"
    r"|octubre|noviembre|diciembre)\b",
    re.IGNORECASE,
)
#: A type's words right after "not" ("not an ERISA plan", "not Original
#: Medicare") deny it.
_NEGATED = re.compile(
    r"\bnot\s+(?:an?\s+|the\s+)?(?:original\s+|traditional\s+)?$", re.IGNORECASE
)
_DATE = (
    r"(?:[0-9]{1,2}[/.-][0-9]{1,2}[/.-]([0-9]{4})|([0-9]{4})-[0-9]{2}-[0-9]{2}"
    r"|[a-z]{3,9}\.?\s+[0-9]{1,2},?\s+([0-9]{4}))"
)
#: A date range. One across two years ("07/01/2025 - 06/30/2026") is the
#: plan year it starts, never the one it ends.
_DATE_RANGE = re.compile(
    _DATE + r"\s*(?:[-\u2013\u2014]|to|through|thru)\s*" + _DATE, re.IGNORECASE
)
#: What a date range on a plan-year line is the period of: the last of these
#: before it. An open-enrollment window ("Plan Year 2026. Open enrollment
#: 11/01/2025 - 01/15/2026") ends in the year it enrolls for, so it says
#: nothing against that year. Only an enrollment label names one: "enrolled
#: members" of a coverage period do not, and "Open enrollment period" is one
#: label, not "period".
_RANGE_LABEL = re.compile(
    r"((?:open|annual)\s+enrol+ment(?:\s+(?:period|window))?"
    r"|enrol+ment\s+(?:period|window)"
    r"|per[ií]odo\s+de\s+inscripci[oó]n(?:\s+(?:abierta|anual))?"
    r"|inscripci[oó]n\s+(?:abierta|anual))"
    r"|plan\s+year|coverage|period|effective|a[ñn]o\s+del\s+plan"
    r"|vigen(?:te|cia)",
    re.IGNORECASE,
)


def _is_enrollment_window(line: str, span: re.Match) -> bool:
    """Whether the date range ``span`` in ``line`` is an enrollment window."""
    labels = list(_RANGE_LABEL.finditer(line, 0, span.start()))
    return bool(labels) and labels[-1].group(1) is not None


#: Each model's answer, and all of them together, a second look included:
#: the reading's activity has 5 minutes
#: (workflows/shared_plan_documents.READ_TIMEOUT) and reading the file can
#: take a little over three with OCR, so the company step stays inside the
#: rest.
MODEL_TIMEOUT_SECONDS = 30.0
TOTAL_TIMEOUT_SECONDS = 70.0

SYSTEM_PROMPT = (
    "You read health plan documents and find the employer that sponsors the "
    "plan, and the plan's insurer, year and type. You answer with one JSON "
    "object and nothing else."
)

_PLAN_TYPES = "; ".join(
    f"{kind}: {label}"
    for kind, label in PolicyDocument.PLAN_CATEGORY_CHOICES
    if kind in _PLAN_TYPE_WORDS
)

ASK = (
    """Below are excerpts from a health plan document. Find the plan sponsor: the employer, company or organization that offers this plan to its employees or members. Also find the plan's insurer, plan year and plan type when the excerpts state them.

Rules:
- The sponsor is not the insurance company or claims administrator (for example Anthem, Aetna, Cigna, UnitedHealthcare, Blue Cross, Kaiser), not the plan's own name (such as "... Welfare Benefit Plan"), and not a person.
- An insurer's medical policy, a coverage booklet that names no employer, or a page of test text has no sponsor: answer null.
- "evidence" is one sentence or line copied word for word from the excerpts that names the sponsor.
- "ein" is the sponsor's Employer Identification Number (12-3456789) only when the excerpts give it as the sponsor's; otherwise null.
- "insurer" is the insurance company or claims administrator that runs the plan, never a person, by its name in full as the excerpts give it (with its state or region when they name one); "insurer_evidence" is the line copied word for word that names it.
- "plan_year" is the year the plan's coverage period or plan year begins, as a number (2026); "plan_year_evidence" is the line copied word for word that gives it.
- "plan_type" is one of these keys: """
    + _PLAN_TYPES
    + """; "plan_type_evidence" is the line copied word for word that shows it.
- When the excerpts don't state the insurer, plan year or plan type, answer null for it and its evidence.

Answer with exactly this JSON:
{"sponsor": "<company name>" or null, "ein": "<12-3456789>" or null, "evidence": "<copied line>" or null, "insurer": "<company name>" or null, "insurer_evidence": "<copied line>" or null, "plan_year": <year> or null, "plan_year_evidence": "<copied line>" or null, "plan_type": "<key>" or null, "plan_type_evidence": "<copied line>" or null}

Excerpts:
<<<
%s
>>>"""
)


class PlanFacts(NamedTuple):
    """The plan's insurer, plan year and type as our model read them, each
    checked against the text; empty where none passed. Named as the
    PolicyDocument fields they fill."""

    insurer_name: str = ""
    plan_year: Optional[int] = None
    plan_category: str = ""


class PlanReading(NamedTuple):
    """What our models read in a document (aread_plan)."""

    sponsor: Optional[Sponsor]
    #: False when no model could be asked or none gave a usable answer, so
    #: the fixed patterns should try; True when a model read it, even if it
    #: found no sponsor.
    answered: bool
    #: From the answer used; with none used, from answers whose sponsor
    #: failed its checks.
    facts: PlanFacts = PlanFacts()
    #: True when a model gave an answer with a sponsor field, even one the
    #: checks turned down: the lookup finished, whatever it found.
    responded: bool = False


def excerpt(text: str) -> str:
    """The parts of ``text`` the model reads, in document order, joined by
    "..." where something was left out (_excerpt_spans)."""
    if len(text) <= MAX_EXCERPT_CHARS:
        return text
    return "\n...\n".join(
        text[start:end].strip() for start, end in _excerpt_spans(text)
    )


def _excerpt_spans(text: str) -> list[tuple[int, int]]:
    """Where excerpt() reads a ``text`` longer than MAX_EXCERPT_CHARS, as
    sorted spans that don't overlap: the head and the tail, then, as far as
    the budget goes, the passages around party words, those around the
    words that name an insurer, and what follows the head."""
    head_end, tail_start = HEAD_CHARS, len(text) - TAIL_CHARS
    room = MAX_EXCERPT_CHARS - HEAD_CHARS - TAIL_CHARS
    keep = [(0, head_end), (tail_start, len(text))]
    for words in (_PARTY_WORDS, _INSURER_WORDS):
        for match in words.finditer(text, head_end, tail_start):
            if room <= 0:
                break
            start = max(head_end, match.start() - WINDOW_CHARS)
            end = min(tail_start, match.end() + WINDOW_CHARS)
            room -= _add_span(keep, start, end, room)
    # A mid-length document names its insurer anywhere: read on from the head.
    _add_span(keep, head_end, tail_start, room)
    return keep


def _add_span(spans: list[tuple[int, int]], start: int, end: int, room: int) -> int:
    """Add to ``spans`` (sorted, apart) what they don't hold of start..end,
    earliest first, ``room`` characters at most. Returns how many it added."""
    added = 0
    at = start
    for held_start, held_end in list(spans) + [(end, end)]:
        gap_end = min(held_start, end)
        if at < gap_end and added < room:
            piece = (at, min(gap_end, at + room - added))
            spans.append(piece)
            added += piece[1] - piece[0]
        at = max(at, held_end)
        if at >= end:
            break
    spans.sort()
    merged: list[tuple[int, int]] = []
    for span in spans:
        if merged and span[0] <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], span[1]))
        else:
            merged.append(span)
    spans[:] = merged
    return added


def second_excerpt(text: str) -> str:
    """For a ``text`` longer than excerpt() reads: the passages around party
    words that excerpt() left out, those around the sponsor's own words
    (sponsor, EIN) first, within SECOND_EXCERPT_CHARS, in document order;
    "" when there are none."""
    if len(text) <= MAX_EXCERPT_CHARS:
        return ""
    head_end, tail_start = HEAD_CHARS, len(text) - TAIL_CHARS
    taken = _excerpt_spans(text)
    matches = sorted(
        _PARTY_WORDS.finditer(text, head_end, tail_start),
        key=lambda m: (_SPONSOR_WORDS.fullmatch(m.group()) is None, m.start()),
    )
    new: list[tuple[int, int]] = []
    room = SECOND_EXCERPT_CHARS
    for match in matches:
        if room <= 0:
            break
        # The head and the tail are taken, so a span sits before it, and
        # one after it unless it is inside the last.
        at = bisect.bisect_right(taken, (match.start(), len(text)))
        before = taken[at - 1]
        if before[1] > match.start():
            # Read already; in the last span, nothing follows it.
            continue
        after = taken[at]
        start = max(before[1], match.start() - WINDOW_CHARS)
        end = min(after[0], match.end() + WINDOW_CHARS, start + room)
        taken.insert(at, (start, end))
        new.append((start, end))
        room -= end - start
    parts: list[list[int]] = []
    for start, end in sorted(new):
        if parts and start <= parts[-1][1]:
            parts[-1][1] = end
        else:
            parts.append([start, end])
    return "\n...\n".join(text[start:end].strip() for start, end in parts)


def _squash(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip().lower()


def _letters(s: str) -> str:
    # Every letter and digit, in any script: none may go unchecked.
    return re.sub(r"[\W_]+", " ", s.casefold()).strip()


_PLAN_WORDS_AT_END = re.compile(
    r"\s+(?:health\s+(?:and|&)\s+)?(?:welfare\s+benefits?|employee\s+benefits?"
    r"|welfare|group\s+health|health\s+benefits?|medical)\s+plans?$",
    re.IGNORECASE,
)


def _parse(answer: str) -> Optional[dict]:
    start, end = answer.find("{"), answer.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(answer[start : end + 1])
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


class _NoSponsor(Exception):
    """The model said the document names no sponsor."""


def checked_sponsor(
    answer: str, text: str, insurers: frozenset[str]
) -> Optional[Sponsor]:
    """The sponsor in a model's ``answer`` once it passes every check
    against the document ``text``; None when it doesn't. ``insurers`` is
    plan_sponsors.known_insurers(). Raises _NoSponsor when the model
    answered that the document names none."""
    data = _parse(answer)
    if data is None:
        return None
    if "sponsor" not in data:
        # An answer without the field isn't an answer; only an explicit
        # null says the document names no sponsor.
        return None
    raw = data["sponsor"]
    if raw is None or (
        isinstance(raw, str) and raw.strip().lower() in ("", "null", "none")
    ):
        raise _NoSponsor()
    if not isinstance(raw, str):
        return None
    evidence = data.get("evidence")
    if not isinstance(evidence, str) or len(evidence.strip()) < 4:
        return None
    squashed = _squash(text)
    if _squash(evidence) not in squashed:
        return None
    name = good_name(_PLAN_WORDS_AT_END.sub("", raw.strip()).strip(" ,.;:-"), insurers)
    if not name:
        return None
    # The whole name must be in the line it quotes, punctuation aside, so
    # the line is about this company and not another that shares a word.
    if _words(name) not in _words(evidence):
        return None
    return Sponsor(
        name=name[:300],
        ein=_sponsors_ein(data.get("ein"), evidence, text),
        evidence=_kept_evidence(evidence),
        source=SOURCE_MODEL,
    )


def _words(s: str) -> str:
    """``s`` as space-padded words, so one name matches only whole words."""
    return f" {_letters(s)} "


def _sponsors_ein(raw_ein: object, evidence: str, text: str) -> str:
    """The EIN the model gave, when the document gives it as the sponsor's:
    in the quoted line, or on the lines just after it (as in "Plan Sponsor:
    ... / Employer Identification Number: ..."), before another party is
    named. An EIN elsewhere may be another party's, so it is dropped."""
    if not isinstance(raw_ein, str):
        return ""
    digits = re.sub(r"[^0-9]", "", raw_ein)
    if len(digits) != 9:
        return ""
    ein = re.compile(rf"(?<!\d){digits[:2]}-?{digits[2:]}(?!\d)")
    if ein.search(evidence):
        return f"{digits[:2]}-{digits[2:]}"
    # The quoted line where it sits in the document, spacing and case aside.
    line = re.compile(
        r"\s+".join(re.escape(word) for word in evidence.split()), re.IGNORECASE
    )
    for found in line.finditer(text):
        end = found.end() + EIN_WINDOW_CHARS
        other = _OTHER_PARTY.search(text, found.end(), end)
        if ein.search(text, found.end(), other.start() if other else end):
            return f"{digits[:2]}-{digits[2:]}"
    return ""


def _kept_evidence(evidence: str) -> str:
    """The quoted line as stored and shown to staff."""
    return _scrubbed(evidence)[:EVIDENCE_CHARS]


def _scrubbed(line: str) -> str:
    """A quoted line cleaned the way the stored text is: the model reads the
    text before personal details are taken out."""
    from fighthealthinsurance.plan_document_scrub import scrub

    return scrub(re.sub(r"\s+", " ", line).strip())


def checked_facts(
    answer: str, cleaned_text: str, insurers: frozenset[str] = frozenset()
) -> PlanFacts:
    """The insurer, plan year and plan type in a model's ``answer``, each
    kept only when it passes its checks against ``cleaned_text``, the
    document as it is stored, personal details taken out
    (plan_documents_processing.clean): a quoted line must be there, so a
    detail the cleaning takes out never becomes a fact. ``insurers`` is
    plan_sponsors.known_insurers()."""
    data = _parse(answer)
    if data is None:
        return PlanFacts()
    squashed = _squash(cleaned_text)
    return PlanFacts(
        insurer_name=_checked_insurer(data, squashed, insurers, cleaned_text),
        plan_year=_checked_year(data, squashed, cleaned_text),
        plan_category=_checked_plan_type(data, squashed),
    )


def _quoted_line(data: dict, key: str, squashed_text: str) -> str:
    """The line an answer quotes under ``key``, with personal details taken
    out, when it is word for word in the stored text; "" otherwise. The
    model reads the text before cleaning, so its quote is cleaned first."""
    line = data.get(key)
    if not isinstance(line, str) or len(line.strip()) < 4:
        return ""
    scrubbed = _scrubbed(line)
    if _squash(scrubbed) not in squashed_text:
        return ""
    return scrubbed


def _checked_insurer(
    data: dict, squashed_text: str, insurers: frozenset[str], cleaned_text: str = ""
) -> str:
    raw = data.get("insurer")
    if not isinstance(raw, str):
        return ""
    name = organization_name(raw)
    if not name:
        return ""
    if _only_common_words(name) and not _is_insurer(normalize_name(name), insurers):
        return ""
    line = _quoted_line(data, "insurer_evidence", squashed_text)
    if _words(name) not in _words(line):
        quoted = data.get("insurer_evidence")
        if not isinstance(quoted, str) or _squash(_scrubbed(quoted)) != _squash(
            re.sub(r"\s+", " ", quoted)
        ):
            # A name the cleaning takes out of its line was a person's
            # detail: a line the cleaning changed is never read for more.
            return ""
        # The text with its line breaks: another line lends no role.
        name = _name_its_line_shortens(
            name, line, cleaned_text or squashed_text, insurers
        )
        if not name:
            return ""
    sponsor = data.get("sponsor")
    if (
        isinstance(sponsor, str)
        and normalize_name(sponsor) == normalize_name(name)
        and not _is_insurer(normalize_name(name), insurers)
    ):
        # A self-funded plan's employer is not its insurer. An insurer we
        # know, given as the sponsor too, is still the insurer.
        return ""
    return _fullest_name(name, line, insurers)[:200]


def _name_its_line_shortens(
    name: str, line: str, text: str, insurers: frozenset[str]
) -> str:
    """For a ``name`` its quoted ``line`` gives only part of (a model may
    write out "Crumpler Health Mutual" where the line says "Crumpler
    Health"): the name, when the stored text gives it whole elsewhere as
    the insurer (names_as_insurer); or
    the part the line gives, in the line's words, when that is an insurer
    in the catalog; else "". With no catalog to vouch for it, a shorter
    name is never taken: an empty insurer is better than a wrong one."""
    words = _letters(name).split()
    for size in range(len(words) - 1, 0, -1):
        for at in range(len(words) - size + 1):
            part = words[at : at + size]
            spelled = re.compile(
                r"(?<![^\W_])" + r"[\W_]+".join(map(re.escape, part)) + r"(?![^\W_])",
                re.IGNORECASE,
            )
            for found in spelled.finditer(line):
                written = found.group()
                # As a name is written, each word with a capital or a digit
                # first: never a word of the sentence ("this plan will").
                if not all(
                    word[0].isupper() or word[0].isdigit()
                    for word in re.split(r"[\W_]+", written)
                    if word
                ):
                    continue
                known = _is_insurer(normalize_name(written), insurers)
                if _only_common_words(written) and not known:
                    continue
                # Only a part with the name's first word vouches for the whole.
                if at == 0 and names_as_insurer(text, name):
                    return name
                if known:
                    return organization_name(written) or ""
    return ""


#: Words that give a company as the plan's insurer, in its own sentence.
_INSURER_ROLE = re.compile(
    r"\binsurers?\b|\binsurance\s+(?:company|carrier)\b|\bcarrier\b|\bunderwrit"
    # "Self-insured by" gives the employer that funds the plan, no insurer.
    r"|(?<!self-)(?<!self\s)\b(?:insured|issued|offered|provided|administered"
    r"|paid|processed)\s+by\b"
    r"|\bclaims\s+administrator\b|\bcoverage\s+period\b",
    re.IGNORECASE,
)
#: Words that give it as some other party, or deny the role.
_NOT_THE_INSURER = re.compile(
    r"\bnot\b|n['\u2019]t\b|\bseparate|\baffiliate|\bsubsidiar|\bparent\b"
    r"|\bother\b|\bafter\b|\bprimary\b|\bsecondary\b|\bformer|\bprevious"
    # "prior authorization" and "prior to" say nothing of who insures.
    r"|\bprior\b(?!\s+(?:authori[sz]ation|approval|to\b))|\bsuch\s+as\b",
    re.IGNORECASE,
)
#: Where a sentence or a line ends; never after a company's "Inc." or "Co.".
_SENTENCE_END = re.compile(
    r"(?:(?<!\binc)(?<!\bco)(?<!\bcorp)(?<!\bltd)[.;!?](?=\s|$))|\n", re.IGNORECASE
)


def names_as_insurer(text: str, name: str) -> bool:
    """Whether ``text`` gives ``name`` as the plan's insurer: in one
    sentence or line with words for that role (_INSURER_ROLE) and none that
    make it another party (_NOT_THE_INSURER). A mention alone ("pays after
    Medicare") is not the plan's insurer."""
    letters = _spaceless(name)
    if not letters:
        return False
    spelled = _spelled(letters)
    for sentence in _SENTENCE_END.split(text):
        if not spelled.search(sentence) or _NOT_THE_INSURER.search(sentence):
            continue
        # Role words in the name itself ("... Insurance Company") say nothing.
        if _INSURER_ROLE.search(spelled.sub(" ", sentence)):
            return True
    return False


def _only_common_words(name: str) -> bool:
    """Whether ``name`` is made of words any plan document uses ("Health",
    "Medical Insurance Company"): no insurer's name."""
    return all(word in _COMMON_WORDS for word in _letters(name).split())


#: Words any plan document uses, which alone are no insurer's name.
_COMMON_WORDS = frozenset(
    "health healthcare insurance assurance company companies corporation corp "
    "inc incorporated llc plan plans services group life benefits "
    "the a an of and for your our my this medical dental vision care coverage "
    "insurer insurers administrator claims member members benefit network "
    "networks provider providers policy program option options".split()
)


def _spaceless(s: str) -> str:
    return re.sub(r"[\W_]+", "", s.casefold())


def _fullest_name(name: str, line: str, insurers: frozenset[str]) -> str:
    """``name``, or the longer name of a catalog insurer that ``line`` gives
    where it gives ``name`` ("BlueCross" in a line that reads "BlueCross
    BlueShield of Tennessee"), in the line's own words."""
    short = _spaceless(name)
    if not short:
        return name
    best = name
    for sentence in _SENTENCE_END.split(line):
        hits = list(_spelled(short).finditer(sentence))
        # A sentence that says who is not the insurer names no fuller one.
        if not hits or _NOT_THE_INSURER.search(sentence):
            continue
        for known in insurers:
            letters = _spaceless(known)
            if len(letters) <= len(short) or short not in letters:
                continue
            for found in _spelled(letters).finditer(sentence):
                within = [
                    at
                    for at in hits
                    if found.start() <= at.start() and at.end() <= found.end()
                ]
                if not within or len(found.group()) <= len(best):
                    continue
                # Past the first place the sentence gives the name, only
                # one it ties to it as the same company's.
                before = [at for at in hits if at.end() <= found.start()]
                if hits[0] in within or (
                    before
                    and _SAME_COMPANY.fullmatch(
                        sentence[before[-1].end() : found.start()]
                    )
                ):
                    best = found.group()
    return best


#: What stands between a name and the same company's fuller name: an
#: opening parenthesis, or words that give another name for it.
_SAME_COMPANY = re.compile(
    r"[\s,]*(?:\(\s*(?:(?:legal\s+name|also\s+known\s+as|a\.?k\.?a\.?"
    r"|doing\s+business\s+as|d/b/a|dba)\b[\s:,]*)?"
    r"|(?:legal\s+name|also\s+known\s+as|a\.?k\.?a\.?"
    r"|doing\s+business\s+as|d/b/a|dba)\b[\s:,]*)",
    re.IGNORECASE,
)


def _spelled(letters: str) -> re.Pattern[str]:
    # These letters as whole words, however the line spaces or joins them.
    return re.compile(
        r"(?<![^\W_])" + r"[\W_]*".join(map(re.escape, letters)) + r"(?![^\W_])",
        re.IGNORECASE,
    )


def _checked_year(
    data: dict, squashed_text: str, cleaned_text: str = ""
) -> Optional[int]:
    raw = data.get("plan_year")
    if isinstance(raw, str) and re.fullmatch(r"[0-9]{4}", raw.strip()):
        year = int(raw.strip())
    elif isinstance(raw, int) and not isinstance(raw, bool):
        year = raw
    else:
        return None
    if not EARLIEST_PLAN_YEAR <= year <= timezone.now().year + 1:
        return None
    line = _quoted_line(data, "plan_year_evidence", squashed_text)
    # The year whole, not part of a longer number; a birth date is cleaned out.
    if not re.search(rf"(?<![0-9]){year}(?![0-9])", line):
        return None
    if not _PLAN_YEAR_WORDS.search(line) and not _is_a_title(line, cleaned_text):
        return None
    for span in _DATE_RANGE.finditer(line):
        start, end = (
            int(next(y for y in part if y))
            for part in (span.groups()[:3], span.groups()[3:])
        )
        if start != end and year == end and not _is_enrollment_window(line, span):
            return None
    return year


def _is_a_title(line: str, cleaned_text: str) -> bool:
    """Whether ``line``, which holds a year, is a heading near the top of
    the stored text: one to TITLE_LINES whole lines of it, as stored, that
    start in its first TITLE_CHARS characters, TITLE_LINE_CHARS at most
    together, that name a plan (_TITLE_WORDS) with one year and no other
    number, month or word that makes it another kind of year
    (_NOT_THE_PLAN_YEAR). The lines as stored are judged, never the quote:
    a quote of part of a line is not a heading."""
    wanted = _squash(line)
    # A plan shared now is a recent one; an older year in a heading is more
    # likely something else (a founding year, a person's year).
    recent = range(timezone.now().year - TITLE_YEARS_BACK, timezone.now().year + 2)
    if not any(str(year) in line for year in recent):
        return False
    lines, start = [], 0
    for stored in cleaned_text[: TITLE_CHARS + TITLE_LINE_CHARS + 1].split("\n"):
        if start >= TITLE_CHARS:
            break
        if stored.strip():
            lines.append(stored.strip())
        start += len(stored) + 1
    for at in range(len(lines)):
        for size in range(1, TITLE_LINES + 1):
            heading = " ".join(lines[at : at + size])
            if len(heading) > TITLE_LINE_CHARS:
                break
            if _squash(heading) == wanted:
                return bool(
                    _TITLE_WORDS.search(heading)
                    and not _NOT_THE_PLAN_YEAR.search(heading)
                    and len(re.findall(r"[0-9]+", heading)) == 1
                )
    return False


def _checked_plan_type(data: dict, squashed_text: str) -> str:
    raw = data.get("plan_type")
    if not isinstance(raw, str):
        return ""
    kind = raw.strip().lower()
    words = _PLAN_TYPE_WORDS.get(kind)
    if words is None:
        return ""
    line = _quoted_line(data, "plan_type_evidence", squashed_text)
    if not any(not _NEGATED.search(line, 0, m.start()) for m in words.finditer(line)):
        return ""
    denied = _PLAN_TYPE_DENIED.get(kind, ())
    if any(words.search(line) for words in denied):
        return ""
    if kind == "employer_erisa" and not _ERISA_ITSELF.search(line):
        # A line that names ERISA only by what an ERISA plan has ("Summary
        # Plan Description") is not enough when the document says elsewhere
        # that the plan is not under it.
        if any(words.search(squashed_text) for words in denied):
            return ""
    return kind


async def aread_plan(text: str, cleaned_text: str) -> PlanReading:
    """What our models read in ``text``: the sponsor, whether a model
    answered (PlanReading.answered), and the plan's insurer, year and type,
    those three checked against ``cleaned_text`` (checked_facts).

    When a model finds no sponsor in a document longer than its excerpt, it
    reads the passages the excerpt left out (second_excerpt), once, if
    MODEL_TIMEOUT_SECONDS are still left of TOTAL_TIMEOUT_SECONDS. The
    insurer, year and type come from the first reading; when no answer in
    it could be used, from its answers whose sponsor failed the checks."""
    from channels.db import database_sync_to_async

    from fighthealthinsurance.plan_sponsors import known_insurers

    if not text or not text.strip():
        return PlanReading(None, True)
    insurers = await database_sync_to_async(known_insurers)()
    clock = asyncio.get_running_loop().time
    deadline = clock() + TOTAL_TIMEOUT_SECONDS
    seen: dict[str, bool] = {}
    first = await _aask(excerpt(text), text, insurers, deadline, seen)
    if first.answer is None:
        # No answer's sponsor passed. What those answers say of the plan
        # itself is still checked, fact by fact, the earliest answer first.
        facts = PlanFacts()
        for rejected in first.rejected:
            read = checked_facts(rejected, cleaned_text, insurers)
            facts = PlanFacts(
                facts.insurer_name or read.insurer_name,
                facts.plan_year or read.plan_year,
                facts.plan_category or read.plan_category,
            )
        return PlanReading(None, False, facts, responded=bool(seen))
    sponsor = first.sponsor
    facts = checked_facts(first.answer, cleaned_text, insurers)
    if sponsor is None and deadline - clock() >= MODEL_TIMEOUT_SECONDS:
        more = second_excerpt(text)
        second = await _aask(more, text, insurers, deadline, seen) if more else None
        if second is not None and second.answer is not None:
            sponsor = second.sponsor
    if sponsor is not None and normalize_name(sponsor.name) == normalize_name(
        facts.insurer_name
    ):
        # A self-funded plan's employer is not its insurer, by the sponsor's
        # name as checked, from either reading.
        facts = facts._replace(insurer_name="")
    return PlanReading(sponsor, True, facts, responded=True)


class _Asked(NamedTuple):
    """What _aask got: the sponsor in the answer used (None when it says
    there is none), that answer (None when no model gave a usable one in
    time), and the answers whose sponsor failed its checks."""

    sponsor: Optional[Sponsor] = None
    answer: Optional[str] = None
    rejected: tuple[str, ...] = ()


async def _aask(
    part: str,
    text: str,
    insurers: frozenset[str],
    deadline: float,
    seen: Optional[dict[str, bool]] = None,
) -> _Asked:
    """Our models' reading of ``part``, an excerpt of ``text``, by
    ``deadline`` on the event loop's clock. ``seen["responded"]`` is set
    when a model gave an answer with a sponsor field, even one the checks
    turned down."""
    from fighthealthinsurance.ml.ml_inference import infer_with_fallback

    found: dict[str, Sponsor] = {}
    rejected: list[str] = []

    def usable(answer: str) -> bool:
        data = _parse(answer)
        if seen is not None and data is not None and "sponsor" in data:
            seen["responded"] = True
        try:
            sponsor = checked_sponsor(answer, text, insurers)
        except _NoSponsor:
            return True
        if sponsor is None:
            if _parse(answer) is not None:
                rejected.append(answer)
            return False
        found["sponsor"] = sponsor
        return True

    try:
        answer = await asyncio.wait_for(
            infer_with_fallback(
                system_prompts=[SYSTEM_PROMPT],
                prompt=ASK % part,
                temperature=0.0,
                timeout=MODEL_TIMEOUT_SECONDS,
                label="plan_sponsor",
                validator=usable,
                task="entity_extraction",
            ),
            timeout=deadline - asyncio.get_running_loop().time(),
        )
    except asyncio.TimeoutError:
        logger.warning("Plan sponsor model read ran out of time")
        return _Asked(rejected=tuple(rejected))
    except Exception as e:
        # The class only: a model error's message can quote the document.
        logger.warning(f"Plan sponsor model read failed: {type(e).__name__}")
        return _Asked(rejected=tuple(rejected))
    if answer is None:
        return _Asked(rejected=tuple(rejected))
    return _Asked(found.get("sponsor"), answer, tuple(rejected))
