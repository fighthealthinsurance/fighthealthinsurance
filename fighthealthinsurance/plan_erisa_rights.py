"""Whether a plan file's own words give its reader the statement of ERISA
rights as theirs.

A plan under ERISA must put that statement in its summary plan description,
and nearly all use the model one (29 CFR 2520.102-3(t)(2)): "As a
participant in (name of plan) you are entitled to certain rights and
protections under the Employee Retirement Income Security Act of 1974
(ERISA). ERISA provides that all plan participants shall be entitled to:".
A file that says so of its own plan is an employer plan under ERISA by its
own words.

Rules only, no model, and empty is better than wrong:

- Only the statement's own sentences count, said outright. A heading alone
  ("Your Rights Under ERISA") does not: a table of contents repeats it, and
  notices name a person's "rights under ERISA" in passing. Neither does a
  mention of ERISA, or of a civil action under section 502(a), or a
  sentence that hedges the statement, before it ("you may be entitled", "if
  eligible, you are") or after it ("under ERISA if eligible"), in its
  sentence or on a short line of its own over or under it.
- An insurer's booklet for many employers carries the statement for the
  plans it applies to ("If your group's plan is subject to ERISA, ..."). A
  doubt like that beside the statement (DOUBT_BEFORE characters before it,
  DOUBT_AFTER after) leaves it unread. One elsewhere in the file says
  nothing about the statement.
- Words anywhere that say the plan is not under ERISA win: "not subject to
  ERISA", "non-ERISA", "ERISA does not apply", "exempt the Plan from
  ERISA", "this plan is a governmental plan", and the plan called a
  governmental or church plan later in its own sentence ("the Plan is
  maintained by a church and is a church plan"). Not those said of what
  would be ("if your plan is not subject to
  ERISA"), of plans in general ("plans that are not subject to ERISA"), or
  of a savings or spending account, which is often outside ERISA in a plan
  that is under it. Each is read from the words' own clause, and a clause
  that names the plan itself is about the plan. A reason after the words is
  not what they are said of: "ERISA does not apply because governmental
  plans are exempt" is about this plan. An example after "such as" is:
  "to accounts such as Health Savings Accounts". A public body's name or
  boilerplate alone ("a governmental entity") says nothing either way.

English only: the doubts are read in English, so a statement in another
language is left unread.
"""

import re

#: ERISA, by its acronym or its full name.
ERISA = r"(?:erisa|employee\s+retirement\s+income\s+security\s+act(?:\s+of\s+1974)?)"
#: The same, with what may follow the full name: "(ERISA)", "as amended".
_NAMED = ERISA + r"(?:,?\s+as\s+amended,?)?(?:\s*\(\W*erisa\W*\))?"
#: What may stand between "under", "subject to" and the like, and ERISA.
_THE = (
    r"(?:(?:most|many|certain|some|all|any)\s+(?:of\s+)?)?(?:the\s+)?"
    r"(?:(?:provisions|requirements|rules)\s+of\s+)?(?:title\s+i\s+of\s+)?"
    r"(?:the\s+)?(?:federal\s+)?"
)
#: Being under ERISA, in the words a plan or an insurer uses.
_UNDER = (
    r"(?:subject\s+to(?:\s+regulation\s+under)?"
    r"|(?:governed|covered|regulated)\s+(?:by|under)"
    r"|defined\s+(?:by|in|under))\s+" + _THE
)

#: The model statement's first sentence, or its second. The first says the
#: reader has the rights: "for information about certain rights and
#: protections under ERISA" does not.
_RIGHTS_STATEMENT = re.compile(
    r"\b(?:entitled\s+to|ha(?:ve|s)|given|granted|afforded|guaranteed)\s+"
    r"certain\s+rights\s+and\s+protections?\s+"
    r"(?:under|(?:provided|afforded)\s+(?:by|under)|pursuant\s+to)\s+"
    + _THE
    + ERISA
    + r"\b|\b"
    + _NAMED
    + r"\s+provides\s+that\s+all\s+(?:plan\s+)?participants\s+"
    r"(?:shall\s+be|are|will\s+be)\s+entitled\s+to\b",
    re.IGNORECASE,
)
#: The statement's sentences sit this close together: they are read as one.
SAME_STATEMENT = 600

#: How far around the statement a doubt about ERISA is still about it: an
#: insurer's "if your plan is subject to ERISA" opens the section the
#: statement is in, or follows its heading.
DOUBT_BEFORE = 2_000
DOUBT_AFTER = 300
_IF = (
    r"\b(?:if|whether|unless|when|where|to\s+the\s+extent|in\s+the\s+event"
    r"|provided\s+that)\b"
)
_IN_SENTENCE = r"[^.?!;]"
#: Words in the statement's own sentence, before it or after it, that make
#: it less than one: "if eligible, you are", "you may be", "you are not
#: entitled to", "under ERISA if eligible".
_HEDGED = re.compile(
    _IF + r"|\b(?:may|might|could|not|never|no\s+longer)\b|n['’]t\b", re.IGNORECASE
)
_PEOPLE = (
    r"(?:members|participants|employees|enrollees|subscribers|individuals"
    r"|persons|people|those|anyone)"
)
#: Words that leave open whether the reader's plan is under ERISA.
_IN_DOUBT = re.compile(
    # "If your group's plan is subject to ERISA".
    _IF + _IN_SENTENCE + r"{0,120}?\b" + _UNDER + ERISA + r"\b"
    # "If ERISA applies to your plan".
    r"|"
    + _IF
    + _IN_SENTENCE
    + r"{0,80}?\b"
    + _NAMED
    + r"\s+(?:[\w-]+\s+){0,2}?(?:appl|govern|cover|regulat)"
    # "ERISA may apply to your plan".
    r"|\b" + _NAMED + r"\s+(?:may|might|could)\s+(?:not\s+|or\s+may\s+not\s+)?"
    r"(?:also\s+)?(?:apply|govern|cover|regulate)"
    # "If your plan is an employee welfare benefit plan".
    r"|\b(?:if|whether|unless|to\s+the\s+extent|provided\s+that)\b"
    + _IN_SENTENCE
    + r"{0,120}?\bemployee\s+(?:welfare\s+)?benefit\s+plan\b"
    # "If yours is an ERISA plan".
    r"|"
    + _IF
    + _IN_SENTENCE
    + r"{0,80}?\ban?\s+"
    + ERISA
    + r"[\s-]+(?:[\w-]+\s+){0,3}?(?:plan|group)\b"
    # "Your plan may be subject to ERISA", "may be an ERISA plan".
    r"|\b(?:may|might|could)\s+(?:or\s+may\s+not\s+)?(?:also\s+)?be\s+(?:"
    + _UNDER
    + r"|an?\s+)"
    + ERISA
    + r"\b"
    # Plans in general: "for plans subject to ERISA", "not all plans are
    # subject to ERISA", "ERISA plans only", "ERISA group health plans".
    r"|\b(?:plans|groups|employers)\s+(?:(?:that|which)\s+)?"
    r"(?:(?:are|is|may\s+be)\s+)?" + _UNDER + ERISA + r"\b"
    r"|\b" + ERISA + r"[\s-]+(?:[\w-]+\s+){0,3}?(?:plans|groups)\b"
    r"|\bparticipants?\s+in\s+an?\s+" + ERISA + r"[\s-]+(?:[\w-]+\s+){0,3}?plan\b"
    # "Members whose plan is subject to ERISA", "coverage governed by ERISA".
    r"|\b"
    + _PEOPLE
    + r"\s+(?:whose|who|that)\s+(?:[\w'’-]+\s+){0,5}?"
    + _UNDER
    + ERISA
    + r"\b|\bcoverage\s+(?:(?:that|which)\s+is\s+)?"
    + _UNDER
    + ERISA
    + r"\b"
    # "Statement of ERISA Rights (if applicable)", or the other way round.
    r"|\b" + _NAMED + _IN_SENTENCE + r"{0,60}?\b(?:if|where|when|as)\s+applicable\b"
    r"|\b(?:if|where|when)\s+applicable\b"
    + _IN_SENTENCE
    + r"{0,60}?\b"
    + ERISA
    + r"\b",
    re.IGNORECASE,
)

_QUOTE = r"[\"'“”‘’]?"
_NOT = r"(?:\bnot|n['’]t)\s+"
#: A plan said to be a governmental or church plan, which ERISA leaves out.
#: Never "not a governmental plan".
_LEFT_OUT = (
    r"(?:(?!(?:not|no|neither|never)\b)[\w-]+,?\s+){0,3}?"
    + _QUOTE
    + r"(?:governmental|church)\s+(?:[\w-]+\s+){0,2}?plans?\b"
)
#: "The plan", "its health plan": what an employer takes out of ERISA.
_ITS_PLAN = r"(?:the|this|its|their)\s+(?:[\w-]+\s+){0,3}?plans?\s+"
#: A word that keeps a sentence on the plan it began with: never "not",
#: "another", "unlike", "such as", a condition, or the plan named again. What
#: follows it is a space or a kept line break (_squash): a column's short lines
#: break a sentence before a name ("by the\nCity of Fraser").
_ON = (
    r"(?:(?!(?:not|no|neither|never|nor|cannot|other|another|unlike|such|if"
    r"|whether|unless|except|than)\b|(?:this|the)\splan\b)"
    r"[\w'’()/&-]+(?<!n['’]t),?\s)"
)
#: The plan, called a governmental or church plan later in its sentence:
#: "the Plan is maintained by a church and is a church plan", "the Plan, a
#: governmental plan, is". Not "the Plan pays after a governmental plan". Only
#: a space follows "the Plan": a line that ends there is a heading ("About the
#: Plan"), not part of the sentence under it.
_THIS_PLAN_IS = (
    r"\b(?:this|the)\s+plan(?:, (?=an?\s)|,? "
    + _ON
    + r"{0,40}?(?:is|are|be|been|being|remains?|constitutes?|qualif(?:y|ies)\sas)\s"
    r"(?:(?:therefore|thus|accordingly|also|still|hence|consequently|currently"
    r"|now|considered|deemed|treated\sas|classified\sas|intended\sto\sbe|to\sbe)\s)"
    r"{0,2})(?:an?\s(?:(?!(?:not|no|neither|never)\b)[\w-]+,?\s){0,3}?)?"
    + _QUOTE
    + r"(?:governmental|church)\s(?:[\w-]+\s){0,2}?plans?\b"
)
#: Words that say a plan is not under ERISA. "own": the words name the plan
#: they speak of themselves.
_NOT_UNDER_ERISA = re.compile(
    r"\bnon[\s-]*erisa\b"
    # "Not" or a contraction ("isn't"), with either apostrophe: "not subject
    # to ERISA", "not an ERISA plan", "not a plan governed by ERISA", "not a
    # plan within the meaning of ERISA", "not ERISA-covered".
    r"|" + _NOT + r"(?:(?:to\s+)?be\s+|(?:intended|elected)\s+to\s+be\s+"
    r"|(?:considered|deemed)\s+(?:to\s+be\s+)?)?"
    r"(?:an?\s+(?:[\w-]+\s+){0,4}?plan\s+(?:(?:that|which)\s+is\s+)?)?"
    r"(?:subject\s+to(?:\s+regulation\s+under)?"
    r"|(?:governed|covered|regulated)\s+(?:by|under)|fall\s+under"
    r"|within\s+the\s+meaning\s+of"
    r"|as\s+(?:that\s+term\s+is\s+)?defined\s+(?:in|by|under)"
    r"|for\s+(?:the\s+)?purposes\s+of|under|an?)\s+"
    + _THE
    + _QUOTE
    + ERISA
    + r"\b|"
    + _NOT
    + r"(?:an?\s+)?"
    + ERISA
    + r"[\s-]+(?:covered|governed|regulated|qualified)\b"
    # "Exempt from ERISA", "exempt the Plan from ERISA", "opted out of
    # ERISA": never "not exempt from ERISA".
    r"|(?<!not )(?<!n't )(?<!n’t )\b(?:(?:exempt(?:ed|s)?|excluded?|excludes|exemption)"
    r"\s+(?:"
    + _ITS_PLAN
    + r")?from|opt(?:s|ed|ing)?\s+(?:"
    + _ITS_PLAN
    + r")?out\s+of)"
    r"\s+(?:coverage\s+(?:under|by)\s+)?"
    + _THE
    + ERISA
    + r"\b|\b"
    + ERISA
    + r"[\s-]+exempt\b"
    # "ERISA does not apply".
    r"|\b" + _NAMED + r"\s+(?:(?:(?:does|do|will|shall|would)\s+not"
    r"|(?:does|do|wo|would)n['’]t)\s+(?:apply|govern|cover|regulate)"
    r"|(?:is\s+not|isn['’]t)\s+applicable)"
    # "This plan is a governmental plan", "the Fraser Health Plan (the "Plan")
    # is", never "the other plan is".
    r"|(?P<own>" + _THIS_PLAN_IS + r"|(?<!other )(?<!another )"
    r"(?<!other [\"'“‘])(?<!another [\"'“‘])"
    r"\b(?:plans?|programs?|coverage)[\"'”’]?(?:\s*\([^()\n]{0,40}\))?\s+"
    r"(?:is|are|qualif(?:y|ies)\s+as|(?:is|are)\s+considered|constitutes?)\s+"
    r"(?:an?\s+)?" + _LEFT_OUT + r"|\bthis\s+is\s+(?:an?\s+)?" + _LEFT_OUT
    # "As a governmental plan", never "such as a governmental plan".
    + r"|(?<!such )\bas\s+an?\s+"
    + _LEFT_OUT
    + r"|\bnon[\s-]*federal\s+governmental\s+plan\b)",
    re.IGNORECASE,
)
#: How far a sentence is read, each way, for what it is about.
SENTENCE_CHARS = 300
#: A sentence's end, and the same or a kept line break (_squash).
_FULL_STOP = re.compile(r"[.!?:;]\s")
#: A footnote mark or a closing quote after the full stop: "ERISA.\u00b9", "ERISA.1 If".
#: Not a decimal ("1.5 If").
_MARKED = r"(?:[\u00b9\u00b2\u00b3\u2070-\u2079*\u2020\u2021\"'\u201d\u2019]+|(?<!\d.)\d{1,2}(?=\s+[A-Z]))?"
_FULL_STOP_OR_LINE = re.compile(r"[.!?:;]" + _MARKED + r"\s|\n")
#: A sentence ended at the end of its line, under a footnote mark: "ERISA.\u00b9".
_ENDED = re.compile(
    r"[.!?:;][\d\u00b9\u00b2\u00b3\u2070-\u2079*\u2020\u2021\u00a7\"')\]\u201d\u2019]*$"
)
#: Closed brackets, whose full stops are a citation's and end no sentence:
#: "(29 U.S.C. 1003(b))", "[29 U.S.C. 1001]".
_BRACKETS = re.compile(r"\((?:[^()\n]|\([^()\n]*\))*\)|\[[^\[\]\n]*\]")
#: What opens words about what would be, never about this plan.
_WOULD_BE = re.compile(
    r"\b(?:if|whether|unless|regardless|in\s+the\s+event|to\s+the\s+extent)\b",
    re.IGNORECASE,
)
#: What opens words said outright, whatever came before: "remember that".
_THAT = re.compile(r"\bthat\b", re.IGNORECASE)
#: A condition that is itself about being under ERISA.
_OF_ERISA = re.compile(ERISA + r"|\bgovernmental\b|\bchurch\b", re.IGNORECASE)
#: A condition this short, with no comma, is about the words right after it.
NEAR_WORDS = 8
#: This file's plan, as a clause names it. Not "the plan's HSA".
_OWN_PLAN = re.compile(r"\b(?:plan|program|coverage)\b(?!['’]s)", re.IGNORECASE)
#: A savings or spending account, often outside ERISA in a plan under it.
_ACCOUNT = re.compile(
    r"\bhealth\s+savings\b|\bflexible\s+spending\b|\bdependent\s+care\b"
    r"|\b(?:savings|spending)\s+accounts?\b|\b[HF]SAs?\b",
    re.IGNORECASE,
)
#: Plans in general, unless a word makes them this file's own.
_PLANS = re.compile(r"\b(?:plans|groups|employers|programs)\b", re.IGNORECASE)
#: What opens a reason, a condition or an aside after words that deny ERISA:
#: "because governmental plans are exempt" is not what they are said of.
#: "Such as" opens an example of what they are said of, not a reason.
_REASON = re.compile(
    r"\b(?:because|since|(?<!\bsuch\s)as|given|due|so|while|whereas|although"
    r"|though|when|where|if|unless)\b|[(\[]|\s[-\u2013\u2014]\s",
    re.IGNORECASE,
)
_OURS = re.compile(
    r"\b(?:the|this|these|those|our|your|its|their|both)\b|['’]s\b", re.IGNORECASE
)
#: A line shorter than this may be a heading, which ends with no full stop.
SHORT_LINE = 60


def _squash(text: str) -> str:
    """``text`` with one space for every run of white space, since a PDF
    wraps mid-sentence. A break after a short line and before a capital is
    kept, as a new line: a heading is not part of the sentence under it."""
    squashed = ""
    last = ""
    for line in text.splitlines():
        line = " ".join(line.split())
        if not line:
            continue
        if squashed:
            heading = len(last) < SHORT_LINE and line[0].isupper()
            squashed += "\n" if heading else " "
        squashed += line
        last = line
    return squashed


def states_erisa_rights(text: str) -> bool:
    """Whether ``text`` gives its reader the statement of ERISA rights as
    theirs: the statement is there with no doubt beside it about whether
    ERISA applies, and nothing says the plan is not under ERISA (module
    docstring)."""
    squashed = _squash(text or "")
    if not any(
        not hedged
        and not _IN_DOUBT.search(
            squashed[max(0, start - DOUBT_BEFORE) : end + DOUBT_AFTER]
        )
        for start, end, hedged in _statements(squashed)
    ):
        return False
    return not _says_not_under_erisa(squashed)


def _statements(squashed: str) -> list[tuple[int, int, bool]]:
    """Where each statement of ERISA rights is, and whether its own words
    hedge it, before it or after it in its sentence: its sentences as one,
    so a doubt before the first, or a hedge in either, is on them all."""
    spans: list[tuple[int, int, bool]] = []
    for found in _RIGHTS_STATEMENT.finditer(squashed):
        hedged = bool(
            _HEDGED.search(_lead(squashed, found.start(), lines=2))
            or _hedged_after(squashed, found.end())
        )
        if spans and found.start() - spans[-1][1] <= SAME_STATEMENT:
            spans[-1] = (spans[-1][0], found.end(), spans[-1][2] or hedged)
        else:
            spans.append((found.start(), found.end(), hedged))
    return spans


def _lead(squashed: str, start: int, lines: int = 1) -> str:
    """The sentence up to ``start``: back to a full stop, and no further
    than ``lines`` kept lines (_squash). Two for the statement, since a
    condition on it may sit on a short line of its own above it."""
    lead = squashed[max(0, start - SENTENCE_CHARS) : start]
    ends = list(_FULL_STOP.finditer(lead))
    if ends:
        lead = lead[ends[-1].end() :]
    return "\n".join(lead.split("\n")[-lines:])


def _rest(squashed: str, end: int, through_brackets: bool = False) -> str:
    """The sentence from ``end`` on: up to a full stop or a kept line
    (_squash). ``through_brackets``: a full stop in closed brackets, a
    citation's, does not end it."""
    rest = plain = squashed[end : end + SENTENCE_CHARS]
    if through_brackets:
        plain = _BRACKETS.sub(lambda found: "_" * len(found.group()), rest)
    stop = _FULL_STOP_OR_LINE.search(plain)
    return rest[: stop.start()] if stop else rest


def _hedged_after(squashed: str, end: int) -> bool:
    """Whether the statement's sentence hedges it from ``end`` on, a
    citation in brackets read through, or the kept line (_squash) under it
    is short and opens with a hedge: a condition may sit on a short line of
    its own below the statement, as above it (_lead). Not once the sentence
    has ended, even under a footnote mark."""
    rest = _rest(squashed, end, through_brackets=True)
    if _HEDGED.search(rest):
        return True
    below = end + len(rest)
    # A citation's own full stop, in its brackets, ends no sentence.
    if squashed[below : below + 1] != "\n" or _ENDED.search(_BRACKETS.sub("", rest)):
        return False
    line = squashed[below + 1 :].split("\n", 1)[0]
    return len(line) < SHORT_LINE and bool(_HEDGED.match(line))


def _says_not_under_erisa(squashed: str) -> bool:
    """Whether ``squashed`` says the plan is not under ERISA: never in words
    about what would be, about plans in general, or about a savings or
    spending account."""
    for found in _NOT_UNDER_ERISA.finditer(squashed):
        lead = _lead(squashed, found.start())
        # Never through brackets: words in or after a citation undo no denial.
        rest = _rest(squashed, found.end())
        own = bool(found.group("own"))
        if _would_be(lead, names_plan=own):
            continue
        if not own and _of_something_else(lead, rest):
            continue
        return True
    return False


def _would_be(lead: str, names_plan: bool) -> bool:
    """Whether a sentence's ``lead`` puts what follows under a condition:
    a short one right before it ("if your plan is"), or one that is itself
    about ERISA, with what follows not naming the plan ("if your plan is a
    governmental plan, it is"). Not "if you enroll remember that this plan
    is", and not "whether or not ERISA applies to other benefits, this plan
    is". ``names_plan``: the words that follow name the plan themselves."""
    before = lead.rpartition(",")[2]
    for cue in _WOULD_BE.finditer(lead):
        condition, comma, _ = lead[cue.end() :].partition(",")
        if not comma:
            if len(condition.split()) <= NEAR_WORDS and not _THAT.search(condition):
                return True
        elif (
            _OF_ERISA.search(condition)
            and not names_plan
            and not _OWN_PLAN.search(before)
        ):
            return True
    return False


#: What opens an example of the plans just named.
_EXAMPLE = re.compile(
    r"\s*(?:such\s+as|including|like|e\.\s?g\.|for\s+example)\b", re.IGNORECASE
)
#: This file's plan, as an example names it: "like this one", "such as ours".
_OWN_EXAMPLE = re.compile(
    _OWN_PLAN.pattern + r"|\b(?:this|our)\s+one\b|\bours\b", re.IGNORECASE
)


def _gives_own_plan(words: str) -> bool:
    """Whether ``words``, right after plans in general, give this file's plan
    as an example of them: "such as this Plan", "like this one"."""
    return bool(_EXAMPLE.match(words) and _OWN_EXAMPLE.search(words))


def _of_something_else(lead: str, rest: str) -> bool:
    """Whether the clause around words that deny ERISA speaks of a savings
    or spending account, or of plans in general, and not of this file's
    plan: by what comes before the words in their clause ("the HSA is",
    "governmental plans are"), or with nothing there, by what comes after
    ("does not apply to your HSA"), up to a reason for it: "because
    governmental plans are exempt" says why of this plan. A clause that
    names the plan itself ("this plan is offered with an HSA and is") is
    about the plan."""
    before = lead.rpartition(",")[2]
    after, _, more = rest.partition(",")
    # An example set off by a comma names the plan too: "to governmental
    # plans, such as this Plan".
    if _gives_own_plan(more.partition(",")[0]):
        return False
    for first, clause in ((True, before), (False, after)):
        if _OWN_PLAN.search(clause):
            return False
        if not first:
            clause = _REASON.split(clause, maxsplit=1)[0]
        if _ACCOUNT.search(clause):
            return True
        plans = _PLANS.search(clause)
        if plans:
            if _gives_own_plan(clause[plans.end() :]):
                return False
            # Before the words, or between them and the plans they speak of.
            said = clause if first else before + " " + clause[: plans.end()]
            return not _OURS.search(said)
    return False
