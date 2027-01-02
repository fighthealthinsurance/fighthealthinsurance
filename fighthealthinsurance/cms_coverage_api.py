"""Client for the CMS Medicare Coverage Database (MCD) Coverage API.

Finds the Medicare coverage policies that bear on a denied service, so appeal
letters can point at them:

* National Coverage Determinations (NCDs), which apply everywhere, with a
  short excerpt of the NCD's own indications-and-limitations text.
* Local Coverage Determinations (LCDs), written by the Medicare contractor
  (MAC) for a state, when we know the patient's state. An LCD binds only in
  its contractor's jurisdiction, and its citation says which state and
  contractor it is for.

Medicare rules are not automatically binding on commercial plans, but they
are strong evidence for medical-necessity standards, and Medicare/Medicare
Advantage plans are generally required to follow them.

We deliberately do not assert what a policy says: NCDs and LCDs come in
coverage, non-coverage, and limited-coverage varieties. Citations are framed
as neutral pointers ("see this NCD"). For an NCD the pointer carries an
excerpt of CMS's own words, so the appeal-generation LLM can see whether the
policy helps before citing it, without us inserting a factually wrong claim.
LCD text is not fetched: every LCD detail endpoint needs the AMA/ADA/AHA
license token (see docs/code-based-citations.md), so an LCD stays a bare
pointer.

What CMS is sent: the patient's state, as the id of the LCD list to return,
and the id of each matched NCD, for its text. The NCD list is fetched whole.
The procedure and diagnosis never leave: matching against titles happens
here.

The Coverage API is public (no auth required) as of 2024-02-08.
Docs: https://api.coverage.cms.gov/docs/swagger/index.html
"""

import asyncio
import html
import re
import threading
import time
from dataclasses import dataclass, field
from typing import (
    Any,
    Callable,
    Dict,
    Iterable,
    List,
    Optional,
    Protocol,
    Sequence,
    Tuple,
    TypeVar,
)

import httpx
from loguru import logger

from fighthealthinsurance.env_utils import get_env_variable


class _Titled(Protocol):
    """What the title matcher needs of a coverage document."""

    title: str

    @property
    def citable(self) -> bool: ...


_Doc = TypeVar("_Doc", bound=_Titled)

# The Medicare Coverage Database website. An NCD's page there is
# "/view/ncd.aspx?ncdid=108&ncdver=1". The report's own `url`
# ("/data/ncd?ncdid=108&ncdver=1") is the API's path for the NCD's data, and
# is a 404 on the website.
CMS_MCD_WEB_BASE = "https://www.cms.gov/medicare-coverage-database"

# Generic English words that show up in many medical-procedure phrases but
# carry no signal for matching against NCD titles.
_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "as",
        "by",
        "for",
        "from",
        "in",
        "is",
        "of",
        "on",
        "or",
        "the",
        "to",
        "with",
    }
)


# Words that name a kind of medical work rather than what it is done to or
# for. They appear in many unrelated NCD titles ("Hair Analysis", "Applied
# Behavior Analysis"; "Knee Replacement Surgery", "valve surgery";
# "Speech Generating Devices", "speech therapy"), so a
# title sharing only one of them with the query is not a match. They are
# dropped from both sides before matching.
_GENERIC_MEDICAL_WORDS = frozenset(
    {
        "analysis",
        "care",
        "disorder",
        "disorders",
        "evaluation",
        "management",
        "procedure",
        "procedures",
        "service",
        "services",
        "surgeries",
        "surgery",
        "surgical",
        "test",
        "testing",
        "tests",
        "therapies",
        "therapy",
        "treatment",
        "treatments",
    }
)


def _tokenize(text: str) -> List[str]:
    """Split text into lowercase alphanumeric tokens, dropping stopwords."""
    return [
        t
        for t in re.findall(r"[a-z0-9]+", text.lower())
        if t not in _STOPWORDS and len(t) >= 2
    ]


# Singular words that end in "s" and must not lose it.
_KEEP_TRAILING_S = frozenset(
    {
        "diabetes",
        "herpes",
        "measles",
        "mumps",
        "rabies",
        "rickets",
        "scabies",
        "series",
        "species",
    }
)


# Words the suffix rules below would get wrong, mapped to their singular.
_IRREGULAR_SINGULARS = {
    "analyses": "analysis",
    "axes": "axis",
    "diagnoses": "diagnosis",
    "lens": "lens",
    "lenses": "lens",
    "metastases": "metastasis",
    "prognoses": "prognosis",
    "prostheses": "prosthesis",
    "stenoses": "stenosis",
    "thromboses": "thrombosis",
    "viruses": "virus",
}


def _singular(token: str) -> str:
    """A light, conservative singular form, so "replacements" and
    "Replacement" count as the same word. Only plain plural endings are
    touched: words ending in -is, -us, -ss, -as or -os ("analysis",
    "lupus", "bypass", "pancreas") and the listed singulars ("diabetes")
    stay as they are, and a few irregular words ("lenses") are mapped."""
    if token in _IRREGULAR_SINGULARS:
        return _IRREGULAR_SINGULARS[token]
    if len(token) <= 3 or token in _KEEP_TRAILING_S:
        return token
    if token.endswith("ies") and len(token) > 4:
        return token[:-3] + "y"
    if token.endswith(("is", "us", "ss", "as", "os")):
        return token
    if token.endswith("aches"):  # "headaches", "backaches"
        return token[:-1]
    if token.endswith(("sses", "xes", "ches", "shes")):
        return token[:-2]
    if token.endswith("s"):
        return token[:-1]
    return token


_GENERIC_MEDICAL_STEMS = frozenset(_singular(w) for w in _GENERIC_MEDICAL_WORDS)


def _meaningful_tokens(text: str) -> List[str]:
    """``_tokenize`` in singular form without the generic medical words,
    deduplicated in order."""
    out: List[str] = []
    for t in _tokenize(text):
        t = _singular(t)
        if t not in _GENERIC_MEDICAL_STEMS and t not in out:
            out.append(t)
    return out


# Abbreviations people write for a service, and the words CMS titles spell
# out, so "MRI" finds "Magnetic Resonance Imaging" and the other way round
# (see ``_Abbreviations``). Only abbreviations with one reading belong here: "PT" is
# physical therapy and prothrombin time, "ICD" a device and a code set, and
# "PET" and "TENS" are also words, so those two are in _LAY_TERMS as the
# phrases people write ("PET scan", "TENS unit").
_ABBREVIATIONS: Dict[str, str] = {
    "aba": "applied behavior analysis",
    "cgm": "continuous glucose monitor",
    "cpap": "continuous positive airway pressure",
    "ct": "computed tomography",
    "dexa": "bone density",
    "dxa": "bone density",
    "ect": "electroconvulsive therapy",
    "emg": "electromyography",
    "esrd": "end stage renal disease",
    "hbot": "hyperbaric oxygen therapy",
    "hiv": "human immunodeficiency virus",
    "ivig": "intravenous immune globulin",
    "lvad": "left ventricular assist device",
    "mra": "magnetic resonance angiography",
    "mri": "magnetic resonance imaging",
    "ngs": "next generation sequencing",
    "osa": "obstructive sleep apnea",
    "spect": "single photon emission computed tomography",
    "tavr": "transcatheter aortic valve replacement",
    "tms": "transcranial magnetic stimulation",
    "vns": "vagus nerve stimulation",
}

# Abbreviations a title defines that are not taken from it, because the
# letters are a code set ("ICD-10") or an ordinary word ("tens of visits")
# more often than they are the title's subject.
_AMBIGUOUS_ACRONYMS = frozenset({"aids", "icds", "tens"})

# What people call a service, and what CMS titles call it. A query holding
# the first phrase is also searched with the second in its place.
_LAY_TERMS: Tuple[Tuple[str, str], ...] = (
    ("botox", "botulinum toxin injection"),
    ("cat scan", "ct"),
    ("dxa", "dexa"),
    ("dexa", "dxa"),
    ("gastric bypass", "bariatric surgery"),
    ("gastric sleeve", "bariatric surgery"),
    ("hip replacement", "total hip arthroplasty"),
    ("insulin pump", "infusion pump"),
    ("joint replacement", "total joint arthroplasty"),
    ("knee replacement", "total knee arthroplasty"),
    # The Magnetic Resonance Imaging NCD is also the one for angiography.
    ("mra", "magnetic resonance imaging"),
    ("pet ct", "positron emission tomography"),
    ("pet scan", "positron emission tomography"),
    ("sleep study", "polysomnography sleep testing"),
    ("sleeve gastrectomy", "bariatric surgery"),
    # Titles say both "Stimulation" and "Stimulators".
    ("tens unit", "transcutaneous electrical nerve"),
    ("weight loss surgery", "bariatric surgery"),
)

# "Long Form (ABBR)" in a title: the abbreviation, four to eight capitals
# with an optional plural s. Three-letter ones are not taken from titles:
# too many are also words ("CAR", "SET", "TIP", "PAD"), and the query has
# lost its capitals by the time it is matched. The common three-letter ones
# are in _ABBREVIATIONS.
_TITLE_ACRONYM_RE = re.compile(r"\(([A-Z]{4,8})s?\)")


def _title_acronyms(titles: Iterable[str]) -> Dict[str, str]:
    """The abbreviations a set of titles defines for itself, with the words
    each stands for: "Transcatheter Aortic Valve Replacement (TAVR)" gives
    tavr. Only an abbreviation spelled by the initials of the words right
    before it counts, so "(FDG)" or "(RETIRED)" define nothing, and one that
    two titles spell differently is left out.
    """
    found: Dict[str, str] = {}
    conflicted: set = set()
    for title in titles:
        for match in _TITLE_ACRONYM_RE.finditer(title or ""):
            acronym = match.group(1).lower()
            if acronym in _AMBIGUOUS_ACRONYMS or acronym in _ABBREVIATIONS:
                continue
            words = re.findall(r"[A-Za-z]+", title[: match.start()])
            words = words[-len(acronym) :]
            if "".join(w[0] for w in words).lower() != acronym:
                continue
            long_form = " ".join(w.lower() for w in words)
            if found.setdefault(acronym, long_form) != long_form:
                conflicted.add(acronym)
    return {a: long for a, long in found.items() if a not in conflicted}


def _raw_tokens(text: str) -> List[str]:
    """``_tokenize`` in singular form, generic medical words kept."""
    return [_singular(t) for t in _tokenize(text)]


def _without_generic(tokens: Iterable[str]) -> List[str]:
    """The tokens without the generic medical words, each once, in order."""
    out: List[str] = []
    for t in tokens:
        if t not in _GENERIC_MEDICAL_STEMS and t not in out:
            out.append(t)
    return out


def _contains_phrase(haystack: Sequence[str], phrase: Sequence[str]) -> bool:
    """Whether ``phrase`` appears in ``haystack`` as consecutive tokens."""
    n = len(phrase)
    if n == 0 or n > len(haystack):
        return False
    return any(
        list(haystack[i : i + n]) == list(phrase) for i in range(len(haystack) - n + 1)
    )


class _Abbreviations:
    """The abbreviations in play for one search (``_ABBREVIATIONS`` plus the
    ones the titles define), as raw tokens, and the two ways to line a text
    up with them: spell every abbreviation out, or collapse every long form
    to its abbreviation. An abbreviation is one word either way it is
    written, so "MRI brain" is two words, half of which "MRI for Spinal
    Cord" shares, not four of five.
    """

    def __init__(self, titles: Iterable[str] = ()) -> None:
        table = {**_title_acronyms(titles), **_ABBREVIATIONS}
        self.long_forms: Dict[str, List[str]] = {}
        for abbreviation, long_form in table.items():
            tokens = _raw_tokens(long_form)
            if tokens:
                self.long_forms[_singular(abbreviation)] = tokens
        # Longest first, so "single photon emission computed tomography"
        # becomes SPECT before its last two words can become CT.
        self._by_length = sorted(
            self.long_forms.items(), key=lambda item: -len(item[1])
        )
        # For each abbreviation, the others whose long form holds its own:
        # SPECT and LDCT for CT. A title about one of those is not about CT
        # just because the words "computed tomography" are in it.
        self.narrower: Dict[str, set] = {
            a: {
                b
                for b, other in self.long_forms.items()
                if b != a and len(other) > len(long) and _contains_phrase(other, long)
            }
            for a, long in self.long_forms.items()
        }

    def names_something_narrower(
        self, query: Sequence[str], title_collapsed: Sequence[str]
    ) -> bool:
        """Whether the title names a narrower thing than an abbreviation in
        the query, by an abbreviation of its own."""
        return any(
            not self.narrower.get(t, set()).isdisjoint(title_collapsed) for t in query
        )

    def spell_out(self, tokens: Sequence[str]) -> List[str]:
        out: List[str] = []
        for t in tokens:
            out.extend(self.long_forms.get(t, [t]))
        return out

    def collapse(self, tokens: Sequence[str]) -> List[str]:
        out = list(tokens)
        for abbreviation, long_form in self._by_length:
            n = len(long_form)
            i = 0
            while i <= len(out) - n:
                if out[i : i + n] == long_form:
                    out[i : i + n] = [abbreviation]
                i += 1
        return out


def _query_variants(keyword: str) -> List[str]:
    """The keyword first, then the keyword with each lay phrase it holds
    replaced by CMS's term for it (``_LAY_TERMS``)."""
    variants = [keyword]
    tokens = _raw_tokens(keyword)
    for lay, formal in _LAY_TERMS:
        lay_tokens = _raw_tokens(lay)
        n = len(lay_tokens)
        for i in range(len(tokens) - n + 1):
            if tokens[i : i + n] == lay_tokens:
                variant = " ".join(tokens[:i] + [formal] + tokens[i + n :])
                if variant not in variants:
                    variants.append(variant)
                break
    return variants


# Bumped whenever the NCD matcher or the citation's wording changes in a way
# that makes a stored lookup stale: a CMSCoverageCache list written under an
# older version is looked up again (ml_citations_helper). Version 2 spells
# out abbreviations, knows lay terms, matches whole phrases and quotes the
# NCD's text. Version 3 links to the NCD's page on the website, and doesn't
# take an empty "Non-Covered Indications" section for a list of uses.
NCD_MATCHER_VERSION = 3


def matcher_stamp(updated_at: Any) -> str:
    """What CMSCoverageCache stores beside a citation list to say which
    matcher wrote it: the version and the list's own timestamp. A list is
    the current matcher's only while its stamp matches its timestamp, so a
    write by code that predates the stamp (a pod still on the old release
    during a rollout), which moves the timestamp and leaves the stamp, is
    seen for what it is.
    """
    try:
        # To the microsecond, in whole numbers: two writes in one second
        # must not share a stamp.
        micros = int(updated_at.timestamp()) * 1_000_000 + updated_at.microsecond
        return f"{NCD_MATCHER_VERSION}:{micros}"
    except Exception:
        return ""


# The phrase every NCD citation carries since titles had to match the query
# closely. A cached citation without it was written by the older matcher,
# which accepted one shared word, so it may be off topic and is looked up
# again (ml_citations_helper).
NCD_CITATION_MARKER = "may apply to this service"


@dataclass
class NCDDocument:
    """A single National Coverage Determination summary record."""

    document_id: int
    document_display_id: str
    title: str
    last_updated: Optional[str] = None
    document_version: Optional[int] = None
    chapter: Optional[str] = None

    @property
    def citable(self) -> bool:
        """False for a retired NCD, which no longer binds anyone."""
        return not is_retired_ncd_title(self.title)

    @property
    def public_url(self) -> str:
        """Human-readable URL for the NCD document. Without a version the
        page shows the NCD all the same, so a missing one is left out."""
        url = f"{CMS_MCD_WEB_BASE}/view/ncd.aspx?ncdid={self.document_id}"
        if isinstance(self.document_version, int):
            url += f"&ncdver={self.document_version}"
        return url

    def as_citation(
        self, medicare_plan: bool = False, text: Optional[str] = None
    ) -> str:
        """Format as a neutral pointer to the NCD document.

        ``text`` is the NCD's indications-and-limitations text when we have
        it; an excerpt is quoted after the pointer, as CMS's words and
        marked as an excerpt, so the model can tell a coverage policy from
        a non-coverage one before citing it.

        We don't assert what the NCD says (some NCDs are non-coverage or
        narrowly limited determinations). The citation is a reference: the
        appeal-generation LLM can use the linked policy as authority for
        Medicare's medical-necessity criteria, but we don't preemptively
        characterize it as favorable. The match is on title words, so the
        citation says the policy may apply and leaves the model to use it
        only when it fits the case.
        """
        if medicare_plan:
            tail = (
                "; Medicare-administered plans are bound by this NCD's "
                "coverage standard."
            )
        else:
            tail = (
                "; Medicare's coverage standard is widely treated as "
                "evidence of medical necessity."
            )
        return (
            f"CMS National Coverage Determination {self.document_display_id} — "
            f'"{self.title}" ({self.public_url}): a Medicare coverage policy that '
            f"{NCD_CITATION_MARKER}; cite it only if it fits this case, for "
            f"the applicable coverage criteria{tail}{_excerpt_sentence(text)}"
        )


# How much of an NCD's indications-and-limitations text a citation quotes.
# Enough for the first covered indications; the whole text of a long NCD
# (Magnetic Resonance Imaging runs past 10,000 characters) would crowd the
# rest of the appeal's context.
NCD_EXCERPT_CHARS = 700

# An HTML tag or comment. Only names HTML has, and only attributes with a
# value: "BMI < 35 and age > 18", "BMI <baseline and age > 18" and
# "BMI <i and age > 18" are comparisons, not markup.
_HTML_TAGS = (
    "a|abbr|b|blockquote|body|br|caption|center|col|colgroup|dd|div|dl|dt|em"
    "|font|h[1-6]|head|hr|html|i|img|li|o:p|ol|p|pre|s|small|span|strike"
    "|strong|style|sub|sup|table|tbody|td|tfoot|th|thead|tr|u|ul"
)
_TAG_RE = re.compile(
    rf"<(?:/?(?:{_HTML_TAGS})(?:\s+[\w:-]+\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s<>\"']+))*"
    rf"\s*/?|!--.*?--)>",
    re.DOTALL | re.IGNORECASE,
)
# Wording that says a use is not covered. The standard heading "Nationally
# Non-Covered Indications" with only "N/A" under it lists no such use, and
# "may be covered or non-covered" names none.
_NON_COVERED_RE = re.compile(
    r"(?<!covered or )\bnon-?\s?covered\b"
    r"(?!\s+indications?\s*:?\s*(?:n/?a|none|not applicable)\b)"
    r"|\bnot (?:be |a |considered )?covered\b"
    r"|\bnot (?:considered )?reasonable and necessary\b"
    r"|\bmay not be made\b",
    re.IGNORECASE,
)


def clean_policy_text(raw: object) -> str:
    """Plain text from a Coverage API rich-text field.

    The API escapes its HTML ("&lt;p&gt;", "&sol;"), and the HTML has
    entities of its own ("&nbsp;", "&#39;"), so it is unescaped, stripped
    of tags and unescaped again, and whitespace is collapsed.
    """
    if not isinstance(raw, str) or not raw:
        return ""
    text = _TAG_RE.sub(" ", html.unescape(raw))
    text = html.unescape(text).replace("\xa0", " ")
    return re.sub(r"\s+", " ", text).strip()


# Put where an excerpt stops short of the text, so a list cut in the
# middle ("must meet all of the following: ...") can't read as the whole.
EXCERPT_CUT = " [...]"


def _excerpt(text: str, limit: int = NCD_EXCERPT_CHARS) -> str:
    """The start of ``text``: all of it when it fits ``limit``, else cut at
    the last sentence end within the limit (or the last word, when no
    sentence ends in its second half) and marked with EXCERPT_CUT."""
    if len(text) <= limit:
        return text
    head = text[:limit]
    stop = head.rfind(". ")
    if stop >= limit // 2:
        return head[: stop + 1] + EXCERPT_CUT
    last_space = head.rfind(" ")
    if last_space > 0:
        head = head[:last_space]
    return head.rstrip(",;:") + EXCERPT_CUT


def _excerpt_sentence(text: Optional[str]) -> str:
    """The sentence a citation ends with when the NCD's text is known."""
    if not text:
        return ""
    excerpt = _excerpt(text).replace('"', "'")
    more = ""
    shown = len(excerpt.removesuffix(EXCERPT_CUT))
    if _NON_COVERED_RE.search(text[shown:]):
        more = " Past this excerpt the NCD also lists uses that are not covered."
    return (
        f' Excerpt from its "Indications and Limitations of Coverage": '
        f'"{excerpt}" (An excerpt only: the full NCD may limit or exclude '
        f"coverage in ways not shown.{more})"
    )


# The states and territories as the Coverage API numbers them
# (/v1/metadata/states), by postal abbreviation. California, Missouri and
# New York are also split into regions there; the "Entire State" id, used
# here, lists the LCDs of every region (and of contractors listed
# everywhere: see ``_NATIONWIDE_LISTED_CONTRACTORS``).
_STATES: Dict[str, Tuple[int, str]] = {
    "AK": (1, "Alaska"),
    "AL": (2, "Alabama"),
    "AR": (3, "Arkansas"),
    "AS": (4, "American Samoa"),
    "AZ": (5, "Arizona"),
    "CA": (6, "California"),
    "CO": (8, "Colorado"),
    "CT": (9, "Connecticut"),
    "DC": (10, "District of Columbia"),
    "DE": (11, "Delaware"),
    "FL": (12, "Florida"),
    "GA": (14, "Georgia"),
    "GU": (15, "Guam"),
    "HI": (16, "Hawaii"),
    "IA": (17, "Iowa"),
    "ID": (18, "Idaho"),
    "IL": (19, "Illinois"),
    "IN": (20, "Indiana"),
    "KS": (21, "Kansas"),
    "KY": (22, "Kentucky"),
    "LA": (23, "Louisiana"),
    "MA": (24, "Massachusetts"),
    "MD": (25, "Maryland"),
    "ME": (26, "Maine"),
    "MI": (27, "Michigan"),
    "MN": (28, "Minnesota"),
    "MO": (29, "Missouri"),
    "MS": (31, "Mississippi"),
    "MT": (32, "Montana"),
    "NC": (34, "North Carolina"),
    "ND": (35, "North Dakota"),
    "NE": (36, "Nebraska"),
    "NH": (37, "New Hampshire"),
    "NJ": (38, "New Jersey"),
    "NM": (39, "New Mexico"),
    "NV": (40, "Nevada"),
    "NY": (41, "New York"),
    "OH": (42, "Ohio"),
    "OK": (43, "Oklahoma"),
    "OR": (44, "Oregon"),
    "PA": (45, "Pennsylvania"),
    "PR": (46, "Puerto Rico"),
    "RI": (47, "Rhode Island"),
    "SC": (48, "South Carolina"),
    "SD": (49, "South Dakota"),
    "TN": (50, "Tennessee"),
    "TX": (51, "Texas"),
    "UT": (52, "Utah"),
    "VA": (53, "Virginia"),
    "VI": (54, "Virgin Islands"),
    "VT": (55, "Vermont"),
    "WA": (56, "Washington"),
    "WI": (57, "Wisconsin"),
    "WV": (58, "West Virginia"),
    "WY": (59, "Wyoming"),
    "MP": (60, "Northern Mariana Islands"),
}
_STATE_BY_NAME = {name.lower(): abbr for abbr, (_id, name) in _STATES.items()}


def resolve_state(state: Optional[str]) -> Optional[Tuple[int, str]]:
    """The Coverage API's state id and the state's name, for a postal
    abbreviation or a state name; None for anything else."""
    if not isinstance(state, str):
        return None
    cleaned = " ".join(state.split())
    abbr = cleaned.upper()
    if abbr not in _STATES:
        abbr = _STATE_BY_NAME.get(cleaned.lower(), "")
    return _STATES.get(abbr)


LCD_WEB_PREFIX = "https://www.cms.gov/medicare-coverage-database/"

# How every LCD citation starts, so stored citation lists can be told apart
# (``without_lcd_citations``).
LCD_CITATION_PREFIX = "CMS Local Coverage Determination"

# Part A/B contractors whose LCDs CMS lists under nearly every state, and
# the state ids where each really is the Part A/B contractor. WPS still
# serves providers around the country left from an older nationwide
# contract, so its hundred-odd LCDs sit in California's list beside
# Noridian's (CMS's own regional lists for California have none of them).
# Elsewhere than its own jurisdictions (J5: Iowa, Kansas, Missouri,
# Nebraska; J8: Indiana, Michigan) a WPS LCD is not the local policy.
_NATIONWIDE_LISTED_CONTRACTORS: Dict[str, frozenset] = {
    "WPS Insurance Corporation": frozenset({17, 20, 21, 27, 29, 36}),
}


def _is_local_to(lcd: "LCDDocument", state_id: int) -> bool:
    """False for an LCD that a state's list holds only because its
    contractor is listed everywhere (``_NATIONWIDE_LISTED_CONTRACTORS``)."""
    for name, home in _NATIONWIDE_LISTED_CONTRACTORS.items():
        if lcd.contractor.startswith(name) and state_id not in home:
            return False
    return True


def without_lcd_citations(citations: object) -> Optional[List[Any]]:
    """A stored citation list without its LCD citations, or None when there
    were none to take out (or it isn't a list). LCDs are for one state; the
    rest of a list does not depend on where the patient lives."""
    if not isinstance(citations, list):
        return None
    kept = [
        c
        for c in citations
        if not (isinstance(c, str) and c.startswith(LCD_CITATION_PREFIX))
    ]
    return kept if len(kept) != len(citations) else None


@dataclass
class LCDDocument:
    """A Local Coverage Determination, as a state's report lists it."""

    document_id: int
    document_display_id: str
    title: str
    contractor: str = ""
    url: str = ""
    note: str = ""
    retirement_date: str = ""
    document_version: Optional[int] = None
    # Other LCDs of the same state with this title (another contractor's
    # copy), folded into this one's citation.
    same_title: List["LCDDocument"] = field(default_factory=list)

    @property
    def citable(self) -> bool:
        """An LCD in force: not retired, and not one that only takes effect
        later (the report notes those "Future")."""
        note = self.note.strip().lower()
        if note.startswith(("retired", "future")):
            return False
        return self.retirement_date.strip().upper() in ("", "N/A")

    def _label(self) -> str:
        contractor = f", {self.contractor}" if self.contractor else ""
        url = f", {self.url}" if self.url else ""
        return f"{self.document_display_id}{contractor}{url}"

    def as_citation(self, state_name: str, medicare_plan: bool = False) -> str:
        """Format as a neutral pointer, as ``NCDDocument.as_citation`` does.

        Says which state the LCD is for and whose it is: an LCD binds only
        in its contractor's jurisdiction. Medicare Advantage plans must
        follow the LCDs of the contractors for their service area
        (42 CFR 422.101(b)(3)).
        """
        labels = "; ".join(d._label() for d in [self, *self.same_title])
        if medicare_plan:
            tail = (
                "; Medicare plans, including Medicare Advantage plans "
                "(42 CFR 422.101(b)(3)), are generally required to follow "
                "the local coverage determinations of the Medicare "
                "contractor for their area."
            )
        else:
            tail = (
                "; a Medicare contractor's coverage standard is evidence of "
                "accepted medical practice, not a rule for other plans."
            )
        return (
            f'{LCD_CITATION_PREFIX} — "{self.title}" ({labels}): a local '
            f"Medicare coverage policy that CMS lists for {state_name} and "
            f"that {NCD_CITATION_MARKER}; cite it only if it fits this case "
            f"and the named contractor is the one for the patient's area, "
            f"for the applicable coverage criteria{tail}"
        )


def _clean_contractor(raw: object) -> str:
    """One line from the report's contractor field, which puts each
    contractor's contract types on a line of their own and a blank line
    between contractors."""
    if not isinstance(raw, str):
        return ""
    contractors = [
        " ".join(block.split()) for block in re.split(r"(?:\r?\n){2,}", raw.strip())
    ]
    return "; ".join(c for c in contractors if c)


def _parse_lcd_record(record: object) -> Optional[LCDDocument]:
    if not isinstance(record, dict):
        return None
    try:
        document_id = record.get("document_id")
        title = record.get("title")
        if document_id is None or not title:
            return None
        url = record.get("url")
        # Only CMS's own page for the LCD is ever put in a citation.
        if not isinstance(url, str) or not url.startswith(LCD_WEB_PREFIX):
            url = ""
        version = record.get("document_version")
        return LCDDocument(
            document_id=int(document_id),
            document_display_id=str(
                record.get("document_display_id") or f"L{document_id}"
            ),
            title=str(title),
            contractor=_clean_contractor(record.get("contractor_name_type")),
            url=url,
            note=str(record.get("note") or ""),
            retirement_date=str(record.get("retirement_date") or ""),
            document_version=version if isinstance(version, int) else None,
        )
    except (TypeError, ValueError) as e:
        logger.debug(f"Skipping malformed LCD record: {e}")
        return None


def _extract_records(payload: dict) -> List[dict]:
    """Pull the data array out of a Coverage API JSON response."""
    if not isinstance(payload, dict):
        return []
    data = payload.get("data")
    return data if isinstance(data, list) else []


def _parse_ncd_record(record: object) -> Optional[NCDDocument]:
    # Anything but a dict isn't a record; it counts as one that was dropped.
    if not isinstance(record, dict):
        return None
    try:
        document_id = record.get("document_id")
        title = record.get("title")
        if document_id is None or not title:
            return None
        return NCDDocument(
            document_id=int(document_id),
            document_display_id=str(record.get("document_display_id", "")),
            title=str(title),
            last_updated=record.get("last_updated"),
            document_version=record.get("document_version"),
            chapter=record.get("chapter"),
        )
    except (TypeError, ValueError) as e:
        logger.debug(f"Skipping malformed NCD record: {e}")
        return None


def _title_matches(query_tokens: List[str], title: str):
    """Score an NCD title against the query's meaningful tokens, or None.

    A title matches when the query names its subject closely, in one of two
    ways:

    * Most of the query is in the title: more than half of the query's
      meaningful tokens, and at least two.
    * Most of the title is in the query: at least two shared tokens that
      are more than half the title's, so a long procedure description
      still finds a short title ("Cardiac Rehabilitation Programs" for
      cardiac rehabilitation after valve surgery).
    * All of the title is in the query: every meaningful title token
      appears in it ("Ambulance Services" for "air ambulance").

    A one-word query can only match the last way, a title that is that one
    word. One shared word is not enough otherwise, which is what let "air
    ambulance" match "Air-Fluidized Bed" and "applied behavior analysis"
    match "Hair Analysis". Returns a sort key (best first) or None.

    The ECRI guideline lookup applies the same rule to its keyword phrases
    (ecri_guidelines_helper), so both sources agree on what a match is.
    """
    return _score_tokens(query_tokens, set(_meaningful_tokens(title)), len(title))


def _score_tokens(query_tokens: Sequence[str], title_tokens: set, title_len: int):
    """``_title_matches`` on a title already reduced to its meaningful
    tokens; ``title_len`` only breaks ties, towards the shorter title."""
    if not title_tokens:
        return None
    matched = sum(1 for t in query_tokens if t in title_tokens)
    if matched == 0:
        return None
    most_of_query = matched >= 2 and matched * 2 > len(query_tokens)
    most_of_title = matched >= 2 and matched * 2 > len(title_tokens)
    all_of_title = title_tokens.issubset(query_tokens)
    if not (most_of_query or most_of_title or all_of_title):
        return None
    query_share = matched / len(query_tokens)
    title_share = matched / len(title_tokens)
    # Best first: more of the query covered, then more of the title, then
    # more shared words, then the shorter title.
    return (-query_share, -title_share, -matched, title_len)


# CMS keeps retired NCDs in the report, titled "... - RETIRED" or
# "(RETIRED)". They no longer bind anyone, so they are never cited.
_RETIRED_RE = re.compile(r"\bretired\b", re.IGNORECASE)


def is_retired_ncd_title(title: str) -> bool:
    """Whether an NCD title marks the NCD as retired."""
    return bool(_RETIRED_RE.search(title or ""))


def _phrase_key(
    query_raw: Sequence[str], title_raw: Sequence[str], title_len: int
) -> Optional[tuple]:
    """The sort key for a title that holds the whole query as consecutive
    words, or None. It ranks with a query the title covers in full.

    A query with one specific word beside generic ones ("bariatric
    surgery") must open the title: anywhere else, "blood test" finds
    "Fecal Occult Blood Test" and "pain management" every title that ends
    "... for Pain Management".
    """
    query_tokens = _without_generic(query_raw)
    beside_generic = len(query_tokens) < 2 <= len(query_raw)
    if beside_generic and list(title_raw[: len(query_raw)]) != list(query_raw):
        return None
    if not _contains_phrase(title_raw, query_raw):
        return None
    title_tokens = _without_generic(title_raw)
    matched = sum(1 for t in query_tokens if t in title_tokens)
    if not matched:
        return None
    return (-1.0, -matched / len(title_tokens), -matched, title_len)


def _covers_one_side(key: Optional[tuple]) -> Optional[tuple]:
    """``key`` when the match covers the whole query or the whole title,
    else None."""
    if key is not None and (key[0] == -1.0 or key[1] == -1.0):
        return key
    return None


def _match_key(
    queries: Sequence[List[str]], title: str, abbreviations: _Abbreviations
) -> Optional[tuple]:
    """The best sort key any form of the query earns against a title, or
    None. ``queries`` are the query's variants as raw tokens, the query as
    written first.

    Each variant is tried three ways:

    * as written, against the title as written (``_title_matches``'s rule);
    * with its abbreviations spelled out, against the title as written, so
      "CPAP" is searched as "continuous positive airway pressure";
    * with long forms collapsed to their abbreviations on both sides, so
      "MRI brain" finds "Magnetic Resonance Imaging".

    Words we put in the query ourselves, by spelling an abbreviation out or
    by swapping a lay term for CMS's, only count when the match covers the
    whole query or the whole title. Scored word by word like the person's
    own, two of the four words of "transcatheter aortic valve replacement"
    found the tricuspid valve policy for "TAVR", and "total" and
    "arthroplasty" found the hip policy for "knee replacement".

    Besides the token rule, a title matches when it holds the query whole,
    as consecutive words ("bariatric surgery" in "Bariatric Surgery for
    Treatment of ..."), provided the query is two words or more, or is one
    abbreviation ("MRI" in "Lumbar MRI"). That is what lets a query whose
    only specific word sits beside a generic one find its title without one
    shared ordinary word ever being enough: "speech therapy" still does not
    find "Speech Generating Devices".
    """
    title_raw = _raw_tokens(title)
    title_collapsed = abbreviations.collapse(title_raw)
    best: Optional[tuple] = None
    for position, typed in enumerate(queries):
        ours = position > 0  # a lay-term variant
        spelled = abbreviations.spell_out(typed)
        forms = [
            (typed, title_raw, ours),
            (spelled, title_raw, ours or spelled != typed),
            (abbreviations.collapse(typed), title_collapsed, ours),
        ]
        spelled_misleads = spelled != typed and abbreviations.names_something_narrower(
            typed, title_collapsed
        )
        for query_raw, against, strict in forms:
            query_tokens = _without_generic(query_raw)
            if not query_tokens:
                continue
            if query_raw is spelled and spelled_misleads:
                continue
            key = _score_tokens(
                query_tokens, set(_without_generic(against)), len(title)
            )
            if strict:
                key = _covers_one_side(key)
            if key is None and (
                len(query_raw) >= 2 or query_raw[0] in abbreviations.long_forms
            ):
                key = _phrase_key(query_raw, against, len(title))
            if key is not None and (best is None or key < best):
                best = key
    return best


def _filter_by_keyword(
    records: List[_Doc], keyword: str, max_results: int
) -> List[_Doc]:
    """Token-based keyword filter on coverage document titles (NCD or LCD).

    Tokenizes both the input keyword and each title (dropping stopwords,
    short tokens and generic medical words), then keeps only titles that
    match the query closely (see ``_title_matches`` and ``_match_key``) and
    ranks them by how much of the query they cover. This lets multi-word
    inputs like "MRI brain" match titles like "MRI of the Brain" or
    "Magnetic Resonance Imaging" without a single shared word pulling in an
    unrelated policy. Nothing matching means no document: an off-topic
    citation is worse than none.

    The MCD reports endpoints don't accept a keyword filter, so we pull the
    report and filter locally. A report is small enough (hundreds of
    documents) that this is cheap.
    """
    if not keyword:
        return []
    queries = [q for q in (_raw_tokens(v) for v in _query_variants(keyword)) if q]
    if not queries:
        return []
    abbreviations = _Abbreviations(r.title for r in records)
    scored: List[tuple] = []
    for r in records:
        if not r.citable:
            continue
        key = _match_key(queries, r.title, abbreviations)
        if key is not None:
            scored.append((key, r))
    scored.sort(key=lambda x: x[0])
    return [r for _, r in scored[:max_results]]


def _fold_same_titles(records: List[LCDDocument]) -> List[LCDDocument]:
    """One LCD per title, in order, with the citable others of that title
    attached: a state can have the same LCD from two contractors, and the
    appeal should see them as one policy with both ids."""
    by_title: Dict[str, LCDDocument] = {}
    out: List[LCDDocument] = []
    for r in records:
        if not r.citable:
            continue
        key = " ".join(r.title.lower().split())
        first = by_title.get(key)
        if first is None:
            # A copy: the cached report's own records are left as they are.
            first = LCDDocument(
                document_id=r.document_id,
                document_display_id=r.document_display_id,
                title=r.title,
                contractor=r.contractor,
                url=r.url,
                note=r.note,
                retirement_date=r.retirement_date,
                document_version=r.document_version,
            )
            by_title[key] = first
            out.append(first)
        elif r.document_id != first.document_id and all(
            r.document_id != o.document_id for o in first.same_title
        ):
            first.same_title.append(r)
    return out


class CMSCoverageClient:
    """Async client for the CMS Medicare Coverage Database Coverage API."""

    # The full NCD report is small and stable; keep it in-process for the
    # life of the client to avoid refetching for every denial. A state's
    # LCD report is kept the same way.
    _NCD_REPORT_TTL = 3600.0
    _LCD_REPORT_TTL = 3600.0

    def __init__(
        self,
        base_url: Optional[str] = None,
        timeout: float = 15.0,
    ) -> None:
        self.base_url = base_url or get_env_variable(
            "CMS_COVERAGE_API_URL", "https://api.coverage.cms.gov"
        )
        self.timeout = httpx.Timeout(timeout, connect=5.0)
        self._client: Optional[httpx.AsyncClient] = None
        # The event loop ``_client`` was made on, and a lock for the pair:
        # background citation runs call from threads of their own.
        self._client_loop: Optional[asyncio.AbstractEventLoop] = None
        self._client_lock = threading.Lock()
        self._ncd_report_cache: Optional[List[NCDDocument]] = None
        self._ncd_report_cached_at: float = 0.0
        # Whether every record in the cached report parsed. A report that
        # lost some is still searched, but an empty search of it can't say
        # nothing applies: the dropped record might have been the match.
        self._ncd_report_complete: bool = False
        # Per state id: (records, cached at, complete), as for the NCD report.
        self._lcd_report_cache: Dict[int, Tuple[List[LCDDocument], float, bool]] = {}
        # NCD text by (document id, version). A version's text never
        # changes, and there are only a few hundred NCDs.
        self._ncd_text_cache: Dict[Tuple[int, int], str] = {}

    async def _get_client(self) -> httpx.AsyncClient:
        """The HTTP client for the running event loop.

        This object is shared by the whole process, but a background
        citation run has an event loop of its own that is closed when the
        run ends, and a kept-alive connection only works on the loop that
        opened it. So a client made on another loop is replaced. It is not
        closed here: its loop may be gone, or still have a request in
        flight on it.
        """
        loop = asyncio.get_running_loop()
        with self._client_lock:
            client = self._client
            other_loop = self._client_loop is not None and self._client_loop is not loop
            if client is None or client.is_closed or other_loop:
                client = httpx.AsyncClient(
                    base_url=self.base_url,
                    timeout=self.timeout,
                    headers={"Accept": "application/json"},
                )
                self._client = client
                self._client_loop = loop
            return client

    async def _get_data(
        self, path: str, params: Optional[Dict[str, Any]], label: str
    ) -> Optional[List[Any]]:
        """The ``data`` list of one Coverage API response, or None when the
        request failed or the response isn't one (logged, never raised)."""
        page = await self._get_page(path, params, label)
        return None if page is None else page[0]

    async def _get_page(
        self, path: str, params: Optional[Dict[str, Any]], label: str
    ) -> Optional[Tuple[List[Any], bool]]:
        """``_get_data``, with whether the response says there is more
        (``meta.next_token``). The reports have always come whole; one that
        does not is not the whole list."""
        try:
            client = await self._get_client()
            if params:
                response = await client.get(path, params=params)
            else:
                response = await client.get(path)
            if response.status_code != 200:
                logger.warning(f"CMS {label} returned status {response.status_code}")
                return None
            payload = response.json()
            if not isinstance(payload, dict) or not isinstance(
                payload.get("data"), list
            ):
                # Not a report: don't let it stand in for a finished search.
                logger.warning(f"CMS {label} response had no data list")
                return None
            meta = payload.get("meta")
            more = bool(isinstance(meta, dict) and meta.get("next_token"))
            return _extract_records(payload), more
        except httpx.TimeoutException:
            logger.warning(f"CMS Coverage API request timed out ({label})")
            return None
        except httpx.RequestError as e:
            logger.warning(f"CMS Coverage API request failed ({label}): {e}")
            return None
        except Exception as e:
            logger.opt(exception=True).warning(
                f"Unexpected error fetching CMS {label}: {e}"
            )
            return None

    async def _fetch_report(
        self,
        path: str,
        params: Optional[Dict[str, Any]],
        parse: Callable[[object], Optional[_Doc]],
        label: str,
    ) -> Optional[Tuple[List[_Doc], bool]]:
        """A report's parsed records and whether every record parsed, or
        None when there is no usable report: a failed request, a response
        that isn't a report, or one whose every record fails to parse."""
        page = await self._get_page(path, params, label)
        records, more = page if page is not None else (None, False)
        if records is None:
            return None
        parsed = [doc for doc in (parse(r) for r in records) if doc is not None]
        if records and not parsed:
            logger.warning(f"CMS {label} had no record that could be parsed")
            return None
        if more:
            logger.warning(f"CMS {label} came in pages; only the first was read")
        complete = len(parsed) == len(records) and not more
        if len(parsed) != len(records):
            logger.warning(
                f"CMS {label}: {len(records) - len(parsed)} record(s) "
                f"could not be parsed"
            )
        return parsed, complete

    async def load_report(self) -> Tuple[List[NCDDocument], bool]:
        """The NCD report, and whether it is a fresh, complete one.

        Serves the in-process copy while it is within its TTL; otherwise
        fetches it. On any error, or a response that isn't a report, returns
        the previously-cached report if we have one (otherwise an empty
        list) with False, so transient CMS outages don't zero out our
        citations but nobody mistakes the result for a finished search. A
        data list whose every record fails to parse isn't a report either,
        and one that lost only some records is kept and searched but
        reported as incomplete, on later cache hits too.
        """
        now = time.monotonic()
        if (
            self._ncd_report_cache is not None
            and (now - self._ncd_report_cached_at) < self._NCD_REPORT_TTL
        ):
            return self._ncd_report_cache, self._ncd_report_complete
        fetched = await self._fetch_report(
            "/v1/reports/national-coverage-ncd", None, _parse_ncd_record, "NCD report"
        )
        if fetched is None:
            return self._ncd_report_cache or [], False
        parsed, complete = fetched
        self._ncd_report_cache = parsed
        self._ncd_report_cached_at = now
        self._ncd_report_complete = complete
        return parsed, complete

    async def load_lcd_report(self, state_id: int) -> Tuple[List[LCDDocument], bool]:
        """A state's active final LCDs, and whether the list is a fresh,
        complete one: ``load_report``'s rules, per state.

        The state id is all the request says. Retired LCDs are left out by
        the API (``status=A``); ones not yet in effect are in the list and
        dropped when matching (``LCDDocument.citable``).
        """
        now = time.monotonic()
        cached = self._lcd_report_cache.get(state_id)
        if cached is not None and (now - cached[1]) < self._LCD_REPORT_TTL:
            return cached[0], cached[2]
        fetched = await self._fetch_report(
            "/v1/reports/local-coverage-final-lcds",
            {"state_id": state_id, "status": "A"},
            _parse_lcd_record,
            "LCD report",
        )
        if fetched is None:
            return (cached[0] if cached is not None else []), False
        parsed, complete = fetched
        self._lcd_report_cache[state_id] = (parsed, now, complete)
        return parsed, complete

    async def fetch_ncd_text(self, ncd: NCDDocument) -> Optional[str]:
        """An NCD's indications-and-limitations text as plain text ("" when
        the NCD has none), or None when it could not be read.

        Sends CMS the NCD's id and version, nothing else.
        """
        if not isinstance(ncd.document_version, (int, str)):
            # None, or something a malformed record put there.
            return None
        key = (ncd.document_id, ncd.document_version)
        if key in self._ncd_text_cache:
            return self._ncd_text_cache[key]
        records = await self._get_data(
            "/v1/data/ncd",
            {"ncdid": ncd.document_id, "ncdver": ncd.document_version},
            "NCD text",
        )
        if not records or not isinstance(records[0], dict):
            return None
        raw = records[0].get("indications_limitations")
        if not isinstance(raw, str):
            # No such field is not "this NCD has no text": don't keep it.
            return None
        text = clean_policy_text(raw)
        self._ncd_text_cache[key] = text
        return text

    async def _fetch_ncd_report(self) -> List[NCDDocument]:
        """The NCD report, fresh or the last good one (see ``load_report``)."""
        records, _valid = await self.load_report()
        return records

    async def search_ncds(
        self, keyword: str, max_results: int = 5
    ) -> List[NCDDocument]:
        """Search NCDs whose title names the keyword's subject closely.

        Empty list if the API is unavailable and we have no cached report.
        """
        if not keyword or not keyword.strip():
            return []
        records = await self._fetch_ncd_report()
        return _filter_by_keyword(records, keyword, max_results)


async def count_coverage_policies(timeout: float = 15.0) -> Optional[Tuple[int, int]]:
    """How many NCDs and how many LCDs are in force nationwide, or None when
    either list could not be read whole.

    Counts what an appeal could cite: retired NCDs are left out, and so are
    LCDs that are retired or not yet in effect.
    """
    client = CMSCoverageClient(timeout=timeout)
    try:
        ncds, lcds = await asyncio.gather(
            client._fetch_report(
                "/v1/reports/national-coverage-ncd",
                None,
                _parse_ncd_record,
                "NCD report",
            ),
            client._fetch_report(
                "/v1/reports/local-coverage-final-lcds",
                {"status": "A"},
                _parse_lcd_record,
                "LCD report",
            ),
        )
    finally:
        if client._client is not None:
            await client._client.aclose()
    if ncds is None or lcds is None or not (ncds[1] and lcds[1]):
        return None
    return (
        len({d.document_id for d in ncds[0] if d.citable}),
        len({d.document_id for d in lcds[0] if d.citable}),
    )


_cms_client: Optional[CMSCoverageClient] = None


def get_cms_coverage_client() -> CMSCoverageClient:
    """Return the process-global CMS Coverage client.

    A brief race creating two instances is harmless; the constructor is
    side-effect-free and the last one wins.
    """
    global _cms_client
    if _cms_client is None:
        _cms_client = CMSCoverageClient()
    return _cms_client


def _candidate_keywords(
    procedure: Optional[str], diagnosis: Optional[str]
) -> List[str]:
    """Build the ordered keyword list used to query the CMS API."""
    keywords: List[str] = []
    seen: set = set()
    for raw in (procedure, diagnosis):
        if not raw:
            continue
        cleaned = raw.strip()
        if not cleaned:
            continue
        lowered = cleaned.lower()
        if lowered in seen:
            continue
        seen.add(lowered)
        keywords.append(cleaned)
    return keywords


class CMSCoverageCitations(List[str]):
    """The citations one lookup found, a plain list to its callers, plus
    whether the lookup was complete: every keyword searched against one
    fresh, valid report, and the text read for every NCD cited. Only a
    complete empty lookup means no policy applies; an incomplete one may
    just be an outage."""

    def __init__(self, citations: Iterable[str] = (), complete: bool = False):
        super().__init__(citations)
        self.complete = complete


def _matches_for_keywords(
    records: List[_Doc], keywords: List[str], max_results: int
) -> List[_Doc]:
    """The documents the keywords match, the first keyword's first, each
    document once, at most ``max_results``."""
    out: List[_Doc] = []
    seen_ids: set = set()
    for keyword in keywords:
        for doc in _filter_by_keyword(records, keyword, max_results):
            if len(out) >= max_results:
                return out
            doc_id = getattr(doc, "document_id", None)
            if doc_id in seen_ids:
                continue
            seen_ids.add(doc_id)
            out.append(doc)
    return out


# How long a citation waits for its NCD's text. The texts are read after
# the report, and the appeal is waiting on both: a slow read gives the
# pointer without the excerpt rather than a late citation.
NCD_TEXT_SECONDS = 8.0


async def _text_in_time(client: CMSCoverageClient, ncd: NCDDocument) -> Optional[str]:
    """``fetch_ncd_text`` within NCD_TEXT_SECONDS, or None."""
    try:
        return await asyncio.wait_for(client.fetch_ncd_text(ncd), NCD_TEXT_SECONDS)
    except asyncio.TimeoutError:
        return None


async def get_cms_coverage_citations(
    procedure: Optional[str],
    diagnosis: Optional[str],
    medicare_plan: bool = False,
    max_results: int = 3,
) -> CMSCoverageCitations:
    """Return formatted NCD citations for a procedure/diagnosis.

    `medicare_plan=True` triggers framing emphasizing that
    Medicare-administered plans are bound by these policies.

    The report is loaded once and both keywords are searched against that
    same copy, then each matched NCD's text is read for its excerpt. The
    result's ``complete`` flag says whether all of it came from a fresh,
    valid report and every text was read; an NCD whose text could not be
    read is still cited, without an excerpt. Returns an empty list if no
    usable keywords are present or if the CMS API is unreachable AND we
    have no cached report. Transient outages where the in-process report
    cache is still warm continue to return citations from the cached data,
    marked incomplete.
    """
    keywords = _candidate_keywords(procedure, diagnosis)
    if not keywords:
        return CMSCoverageCitations()
    client = get_cms_coverage_client()
    records, report_valid = await client.load_report()
    ncds = _matches_for_keywords(records, keywords, max_results)
    texts = await asyncio.gather(*(_text_in_time(client, ncd) for ncd in ncds))
    citations = [
        ncd.as_citation(medicare_plan=medicare_plan, text=text)
        for ncd, text in zip(ncds, texts)
    ]
    complete = report_valid and all(text is not None for text in texts)
    return CMSCoverageCitations(citations, complete=complete)


async def get_lcd_citations(
    procedure: Optional[str],
    diagnosis: Optional[str],
    state: Optional[str],
    medicare_plan: bool = False,
    max_results: int = 2,
) -> CMSCoverageCitations:
    """Return formatted LCD citations for a procedure/diagnosis in a state.

    ``state`` is a postal abbreviation or a state name. Without a state we
    know, there are none: an LCD binds only where its contractor has
    jurisdiction, and citing another region's would mislead. LCDs with the
    same title (two contractors in one state) share one citation.

    ``complete`` is as for ``get_cms_coverage_citations``; a lookup with no
    keywords or no known state is complete and empty.
    """
    keywords = _candidate_keywords(procedure, diagnosis)
    resolved = resolve_state(state)
    if not keywords or resolved is None:
        return CMSCoverageCitations(complete=True)
    state_id, state_name = resolved
    client = get_cms_coverage_client()
    records, report_valid = await client.load_lcd_report(state_id)
    local = [r for r in records if _is_local_to(r, state_id)]
    lcds = _matches_for_keywords(_fold_same_titles(local), keywords, max_results)
    return CMSCoverageCitations(
        (lcd.as_citation(state_name, medicare_plan=medicare_plan) for lcd in lcds),
        complete=report_valid,
    )
