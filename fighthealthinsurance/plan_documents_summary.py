"""The staff summary of shared plan documents: one email a week, and one
the same day when something is wrong.

The hourly plan documents sweep asks for it
(activities/plan_documents_sweep.send_plan_documents_staff_summary). The
first ask of a UTC day is that day's look at the counts; later asks that day
find it done. A look sends one email at most, to the staff list the
professional signup notifications use (utils.notify_staff,
settings.PROFESSIONAL_SIGNUP_NOTIFICATION_EMAILS), as HTML with a plain
text part saying the same:

- Monday's look sends the week's summary: the 7 days up to and including
  yesterday, UTC. Its first line, and its subject, say that nothing needs a
  look or how many things do, and how many are still open. Then the counts
  that should be zero and are not (STANDING_PROBLEMS, OURS_TO_FIX,
  EVENT_PROBLEMS), in two blocks. "Needs a look", marked: what happened
  this week, and a standing count that is new or grew this week. "Still
  open", quieter: a standing count staff know of that is no worse this
  week, so a number nobody clears does not make every Monday read as
  trouble. Then every other count that is not zero under four headings:
  arrived, read, not readable, storage check. A count of zero is left out.
  If Monday's look did not finish, the next day's sends the week instead,
  for the same 7 days up to Sunday, so no day is left out of every week
  and none is counted in two.
- Any other day's look sends a short email only when a count that should be
  zero is new or has grown since the last look, naming those counts alone.
  A number staff were told already is not sent again.

What "new or grown" means: a count kept by the day it happened (a copy left
out, a file storage lacked) is new when it happened on a day since the last
look. A count that stands from day to day (files stuck waiting, readings
that failed and wait to be tried again, copies waiting to be made again,
what the last nightly file check found) has grown when it is above what the
last look found. A look that finishes marks its day
(SharedPlanDocumentsDay.STAFF_SUMMARY_DONE) and keeps what it found in
STAFF_SUMMARY_TOLD rows for the next. A look cut off part way marks
nothing, so the next one goes back to the last that finished and tells
staff again, never less.

Counts only: never a file name, its text, a company or an address.
"""

import datetime
from typing import Any, NamedTuple, Optional

from django.db.models import Sum
from django.urls import reverse
from django.utils import timezone
from django.utils.html import format_html, format_html_join

from loguru import logger

from fighthealthinsurance.models import PolicyDocument, SharedPlanDocumentsDay
from fighthealthinsurance.shared_file_check import APPEAL_FILE_DAYS
from fighthealthinsurance.shared_plan_documents import (
    counted_files,
    is_document,
    SOURCE_PERSON,
    give_back,
    is_unreadable,
    reserve,
)

Day = SharedPlanDocumentsDay

#: Why a file was not readable, each its own row under "not readable"; rows
#: read before reasons were kept have none.
REASON_FIELDS = tuple(
    (f"unreadable_{reason}", label)
    for reason, label in PolicyDocument.UNREADABLE_REASON_CHOICES
) + (("unreadable_no_reason", "No reason recorded"),)

#: The documents read, by kind (PolicyDocument.kind_group): only a plan
#: through work is looked up for a company or counted toward the goal.
KIND_FIELDS = tuple(
    (f"read_{group}", label) for group, label in PolicyDocument.KIND_GROUP_LABELS
)

#: Counts that should be zero, kept by the day they happened (day counters):
#: copies left out that were ours to keep, and files storage lacked. New
#: when they happened on a day since the last look.
EVENT_PROBLEMS = (
    (Day.DROPPED_NOT_SAVED, "Copies left out: could not be saved"),
    (Day.DROPPED_OVER_BUDGET, "Copies left out: over the day's budget"),
    (Day.DROPPED_ORIGIN_GONE, "Copies left out: the page's own copy was gone"),
    (Day.NO_BUCKET_SHARE_PAGE, "Refused on the share page: storage lacked the file"),
    (Day.NO_BUCKET_OPT_IN, "Copies refused: storage lacked the file"),
    (Day.NO_BUCKET_APPEAL_PLAN, "Appeal plan files kept, but not in storage"),
    (Day.BUCKET_UNKNOWN_APPEAL_PLAN, "Appeal plan files kept, storage could not say"),
)

STUCK = "stuck"
READ_AGAIN = "read_again"
COPIES_WAITING = "copies_waiting"
FILE_CHECK_STALE = "file_check_stale"
#: A file the nightly check found in one of these is a problem.
FILE_CHECK_PROBLEMS = (
    (Day.FILE_CHECK_MISSING, "Files missing from storage"),
    (Day.FILE_CHECK_CUT_SHORT, "Files cut short in storage"),
    (Day.FILE_CHECK_WRONG_SIZE, "Files the wrong size in storage"),
    (Day.FILE_CHECK_APPEAL_MISSING, "Appeal plan files missing from storage"),
    (Day.FILE_CHECK_APPEAL_CUT_SHORT, "Appeal plan files cut short in storage"),
)
#: Counts that should be zero and stand from day to day. Grown when above
#: what the last look found (SharedPlanDocumentsDay.STAFF_SUMMARY_TOLD).
STANDING_PROBLEMS = (
    (STUCK, "Reading is stuck: files still waiting for a first reading"),
    (READ_AGAIN, "Readings that failed and wait to be tried again"),
    *FILE_CHECK_PROBLEMS,
    (FILE_CHECK_STALE, "The nightly file check did not run"),
    (COPIES_WAITING, "Copies waiting to be made again after a failed save"),
)

#: Why a file was not readable that is ours to fix, not the file's: these
#: reasons need a look in the week's summary. Not in the same-day email:
#: such a file waited to be read again first (READ_AGAIN), about two days,
#: and that was told the day it began.
OURS_TO_FIX = tuple(
    (f"unreadable_{reason}", f"Not readable: {label}")
    for reason, label in PolicyDocument.UNREADABLE_REASON_CHOICES
    if reason
    in (
        PolicyDocument.UNREADABLE_OCR_UNAVAILABLE,
        PolicyDocument.UNREADABLE_DID_NOT_FINISH,
        PolicyDocument.UNREADABLE_FILE_NOT_READ,
    )
)

#: The week's other counts under their headings, in the order the email
#: shows them: (key, label, indent). An indented row is part of the one
#: above it.
GROUPS = (
    (
        "Arrived",
        (
            ("received", "Files received", 0),
            (
                Day.DROPPED_REFUSED,
                "Copies left out: the file did not pass the checks",
                0,
            ),
        ),
    ),
    (
        "Read",
        (
            ("read", "Read as a document", 0),
            *((key, label, 1) for key, label in KIND_FIELDS),
            ("no_company", "A plan through work, but naming no company", 0),
            ("company_typed", "Company typed by the person, not confirmed", 0),
            ("personal", "A person's own papers (file kept, no text)", 0),
            ("not_a_plan", "Read, but not a plan", 0),
        ),
    ),
    (
        "Not readable",
        (
            ("unreadable", "Received but not readable", 0),
            *((key, label, 1) for key, label in REASON_FIELDS),
        ),
    ),
)

#: Every count a window holds. A file still waiting to be read is counted
#: as received and no more: STUCK and READ_AGAIN count those, in no window.
FIELDS = (
    tuple((key, label) for _, rows in GROUPS for key, label, _ in rows) + EVENT_PROBLEMS
)

#: What the last nightly file check found that is no problem, as the
#: storage check rows. Appeal plan files are those of recent appeals.
_APPEALS = f"(appeals of the last {APPEAL_FILE_DAYS} days)"
FILE_CHECK_ROWS = (
    (Day.FILE_CHECK_WHOLE, "Shared files whole"),
    (Day.FILE_CHECK_NO_SIZE, "Shared files whole, no size recorded"),
    (Day.FILE_CHECK_UNKNOWN, "Shared files storage could not tell about"),
    (Day.FILE_CHECK_NOT_CHECKED, "Shared files not checked (past the bound)"),
    (Day.FILE_CHECK_APPEAL_WHOLE, f"Appeal plan files whole {_APPEALS}"),
    (Day.FILE_CHECK_APPEAL_UNKNOWN, "Appeal plan files storage could not tell about"),
    (
        Day.FILE_CHECK_APPEAL_NOT_CHECKED,
        "Appeal plan files not checked (past the bound)",
    ),
)

#: The day counters summed into a window's field of the same name.
_DAY_NAMES = (Day.DROPPED_REFUSED, *(name for name, _ in EVENT_PROBLEMS))

#: How far back a look looks for the one before it. With none that recent,
#: it sends the week's summary and everything in it is new.
LOOK_BACK_DAYS = 7

WEEK_SUBJECT = "Shared plan documents this week: {}"
PROBLEM_SUBJECT = "Shared plan documents today: {}"

#: An email: its subject, its plain text and its HTML.
Message = tuple[str, str, str]


class Row(NamedTuple):
    """One line of an email: what is counted, the number (None when the
    words say it all), its indent, and a few words after the number."""

    label: str
    number: Optional[int]
    indent: int = 0
    note: str = ""


#: How a section's rows are shown: marked as needing a look, set apart
#: as still open, or plain.
NEEDS_A_LOOK = "needs a look"
STILL_OPEN = "still open"


class Section(NamedTuple):
    """Rows under a heading. ``tone`` is NEEDS_A_LOOK, STILL_OPEN or
    nothing for plain rows; ``aside`` follows the heading, quieter."""

    heading: str
    rows: list[Row]
    tone: str = ""
    aside: str = ""


def _empty() -> dict[str, int]:
    return {key: 0 for key, _ in FIELDS}


def day_counts(first: datetime.date, last: datetime.date) -> dict[str, int]:
    """The day counters (_DAY_NAMES) summed over the UTC days ``first``
    through ``last``."""
    by_name = dict(
        Day.objects.filter(day__gte=first, day__lte=last, name__in=_DAY_NAMES)
        .values("name")
        .annotate(total=Sum("count"))
        .values_list("name", "total")
    )
    return {name: int(by_name.get(name) or 0) for name in _DAY_NAMES}


def window_counts(
    first: datetime.date,
    last: datetime.date,
    files: Optional[dict[Any, datetime.datetime]] = None,
) -> dict[str, int]:
    """The counts for the UTC days ``first`` through ``last``. Files are
    counted by the day they were first received, by where their reading is
    now; removed files and potential spam are left out, and a file stored
    as two rows is one file (counted_files, which a caller may pass)."""
    counts = _empty()
    start = datetime.datetime.combine(first, datetime.time.min, datetime.timezone.utc)
    end = datetime.datetime.combine(
        last + datetime.timedelta(days=1), datetime.time.min, datetime.timezone.utc
    )
    files = counted_files() if files is None else files
    # A file stored as two rows is one file: its reading from the row that
    # stands for it, its day from the first, the same rows the dashboard
    # counts. A later copy being read never moves the day it came.
    came = [pk for pk, at in files.items() if start <= at < end]
    rows = (
        PolicyDocument.objects.filter(
            pk__in=came,
            source__in=PolicyDocument.SHARED_FILE_SOURCES,
        )
        .exclude(
            processing_status__in=(
                PolicyDocument.PROCESSING_REMOVED,
                PolicyDocument.PROCESSING_SPAM,
            )
        )
        .values_list(
            "processing_status",
            "cleaned_text",
            "plan_sponsor_id",
            "plan_sponsor_source",
            "unreadable_reason",
            "document_type",
            "plan_category",
            "plan_category_source",
        )
    )
    for (
        status,
        text,
        sponsor_id,
        sponsor_source,
        reason,
        document_type,
        category,
        category_source,
    ) in rows:
        counts["received"] += 1
        if status == PolicyDocument.PROCESSING_PERSONAL:
            counts["personal"] += 1
        elif status == PolicyDocument.PROCESSING_NOT_A_PLAN:
            counts["not_a_plan"] += 1
        elif is_document(status, text):
            counts["read"] += 1
            group = PolicyDocument.kind_group(document_type, category, category_source)
            counts[f"read_{group}"] += 1
            # Only a plan through work has a company to find.
            through_work = PolicyDocument.through_work(
                document_type, category, category_source
            )
            if through_work and sponsor_id is None:
                counts["no_company"] += 1
            elif through_work and sponsor_source == SOURCE_PERSON:
                counts["company_typed"] += 1
        elif is_unreadable(status, text):
            counts["unreadable"] += 1
            key = f"unreadable_{reason}"
            counts[key if reason and key in counts else "unreadable_no_reason"] += 1
    counts.update(day_counts(first, last))
    return counts


def waiting_files(
    today: datetime.date, files: dict[Any, datetime.datetime]
) -> dict[str, int]:
    """The files still waiting to be read, in no window: a file stuck for a
    month still needs a look. STUCK: no reading yet, and it came before
    ``today`` (UTC), so it has outlived many hourly sweeps. READ_AGAIN: a
    reading failed, and the sweep will try it again."""
    start = datetime.datetime.combine(today, datetime.time.min, datetime.timezone.utc)
    waiting = PolicyDocument.objects.filter(
        source__in=PolicyDocument.SHARED_FILE_SOURCES,
        processing_status=PolicyDocument.PROCESSING_RECEIVED,
    ).values_list("pk", "read_attempts")
    found = {STUCK: 0, READ_AGAIN: 0}
    for pk, attempts in waiting:
        if pk not in files:
            # Another row stands for this file.
            continue
        if attempts:
            found[READ_AGAIN] += 1
        elif files[pk] < start:
            found[STUCK] += 1
    return found


def last_file_check(today: datetime.date) -> Optional[dict[str, Any]]:
    """The counts of the latest nightly file check up to ``today``, with its
    day, or None if none is on record."""
    latest = (
        Day.objects.filter(day__lte=today, name__in=Day.FILE_CHECK_COUNTS)
        .order_by("-day")
        .values_list("day", flat=True)
        .first()
    )
    if latest is None:
        return None
    names = (*Day.FILE_CHECK_COUNTS, *Day.FILE_CHECK_APPEAL_COUNTS)
    found = dict(
        Day.objects.filter(day=latest, name__in=names).values_list("name", "count")
    )
    return {"day": latest, "counts": {name: found.get(name, 0) for name in names}}


def now_counts(
    today: datetime.date, files: dict[Any, datetime.datetime]
) -> dict[str, Any]:
    """What stands now, not by window: files still waiting to be read,
    copies waiting to be made again, and the last nightly file check."""
    from fighthealthinsurance.shared_copy_retries import copies_waiting

    return {
        **waiting_files(today, files),
        COPIES_WAITING: copies_waiting(),
        "file_check": last_file_check(today),
    }


def finished_looks(today: datetime.date) -> list[datetime.date]:
    """The days whose look finished, of the LOOK_BACK_DAYS days before
    ``today``, oldest first. A day only claimed does not count: its look
    may have been cut off."""
    return list(
        Day.objects.filter(
            name=Day.STAFF_SUMMARY_DONE,
            count__gt=0,
            day__lt=today,
            day__gte=today - datetime.timedelta(days=LOOK_BACK_DAYS),
        )
        .order_by("day")
        .values_list("day", flat=True)
    )


def last_look(today: datetime.date) -> Optional[datetime.date]:
    """The latest day before ``today`` whose look finished, or None with
    none in the last LOOK_BACK_DAYS days."""
    looks = finished_looks(today)
    return looks[-1] if looks else None


def _told_name(key: str) -> str:
    return f"told_{key}"


def told_levels(day: Optional[datetime.date]) -> dict[str, int]:
    """What the look of ``day`` found each standing count at: nothing kept
    is 0, and so is every count with no look to ask."""
    found: dict[str, int] = {}
    if day is not None:
        found = dict(
            Day.objects.filter(day=day, name__in=Day.STAFF_SUMMARY_TOLD).values_list(
                "name", "count"
            )
        )
    return {key: found.get(_told_name(key), 0) for key, _ in STANDING_PROBLEMS}


def week_levels(today: datetime.date) -> dict[str, dict[str, int]]:
    """What the looks of the LOOK_BACK_DAYS days before ``today`` found
    each standing count at: the lowest any of them found ("low") and what
    the oldest found ("first"). With no look, 0 for both."""
    looks = finished_looks(today)
    kept = {
        (day, name): count
        for day, name, count in Day.objects.filter(
            day__in=looks, name__in=Day.STAFF_SUMMARY_TOLD
        ).values_list("day", "name", "count")
    }
    low: dict[str, int] = {}
    first: dict[str, int] = {}
    for key, _ in STANDING_PROBLEMS:
        found = [kept.get((day, _told_name(key)), 0) for day in looks]
        low[key] = min(found, default=0)
        first[key] = found[0] if found else 0
    return {"low": low, "first": first}


def summary_counts(
    today: datetime.date, last: Optional[datetime.date] = None
) -> dict[str, Any]:
    """All a look needs: the week's counts (the 7 days up to and including
    the Sunday before this week's Monday, week_end), what stands now, the day counters since the last look
    (``last``, last_look's answer), what that look found, and what the
    week's looks found."""
    yesterday = today - datetime.timedelta(days=1)
    since = last or today - datetime.timedelta(days=LOOK_BACK_DAYS)
    files = counted_files()
    sunday = week_end(today)
    return {
        "week": window_counts(sunday - datetime.timedelta(days=6), sunday, files),
        "now": now_counts(today, files),
        # The last look counted days up to the one before it.
        "new": day_counts(since, yesterday),
        "told": told_levels(last),
        "last_look": last,
        "week_looks": week_levels(today),
    }


def standing_levels(today: datetime.date, counts: dict[str, Any]) -> dict[str, int]:
    """Each standing count that should be zero, as it stands now. The file
    check is stale when yesterday's is not on record: a day's look comes
    before that day's check."""
    now = counts["now"]
    check = now["file_check"]
    found = check["counts"] if check else {}
    stale = check is None or check["day"] < today - datetime.timedelta(days=1)
    levels = {key: now[key] for key in (STUCK, READ_AGAIN, COPIES_WAITING)}
    levels[FILE_CHECK_STALE] = int(stale)
    for name, _ in FILE_CHECK_PROBLEMS:
        levels[name] = found.get(name, 0)
    return {key: levels[key] for key, _ in STANDING_PROBLEMS}


def _standing_row(
    key: str, label: str, level: int, counts: dict[str, Any], was: int = 0
) -> Row:
    if key == FILE_CHECK_STALE:
        check = counts["now"]["file_check"]
        when = f"last ran {check['day']}" if check else "none on record"
        return Row(f"{label} ({when})", None)
    return Row(label, level, note=f"was {was}" if was else "")


def problem_rows(today: datetime.date, counts: dict[str, Any]) -> list[Row]:
    """What needs a look in the week's summary: a standing count above the
    lowest a look of the week found it (new, grown, or gone and back); the
    day counters, and the files not readable for a reason that is ours to
    fix, over the week. With no look in the week, every standing count."""
    levels = standing_levels(today, counts)
    low = counts["week_looks"]["low"]
    rows = [
        _standing_row(key, label, levels[key], counts, low[key])
        for key, label in STANDING_PROBLEMS
        if levels[key] > low[key]
    ]
    week = counts["week"]
    by_week = (*OURS_TO_FIX, *EVENT_PROBLEMS)
    return rows + [Row(label, week[key]) for key, label in by_week if week[key]]


def still_open_rows(today: datetime.date, counts: dict[str, Any]) -> list[Row]:
    """The standing counts that are not zero and no worse this week: no
    look of the week found fewer. Staff were told of each already. One
    that fell says what the week's oldest look found."""
    levels = standing_levels(today, counts)
    looks = counts["week_looks"]
    return [
        _standing_row(
            key,
            label,
            levels[key],
            counts,
            looks["first"][key] if looks["first"][key] > levels[key] else 0,
        )
        for key, label in STANDING_PROBLEMS
        if 0 < levels[key] <= looks["low"][key]
    ]


def new_problem_rows(today: datetime.date, counts: dict[str, Any]) -> list[Row]:
    """The counts that should be zero and are new or have grown since the
    last look: a standing count above what that look found, a day counter
    with anything on a day since."""
    levels = standing_levels(today, counts)
    told = counts["told"]
    rows = [
        _standing_row(key, label, levels[key], counts, told[key])
        for key, label in STANDING_PROBLEMS
        if levels[key] > told[key]
    ]
    new = counts["new"]
    return rows + [Row(label, new[key]) for key, label in EVENT_PROBLEMS if new[key]]


def week_sections(today: datetime.date, counts: dict[str, Any]) -> list[Section]:
    """The week's summary below its first lines: what needs a look, what
    is still open, then each heading with a count that is not zero."""
    sections: list[Section] = []
    problems = problem_rows(today, counts)
    if problems:
        sections.append(Section("Needs a look", problems, NEEDS_A_LOOK))
    still_open = still_open_rows(today, counts)
    if still_open:
        aside = "known, and no worse this week"
        sections.append(Section("Still open", still_open, STILL_OPEN, aside))
    week = counts["week"]
    for heading, fields in GROUPS:
        rows = [Row(label, week[key], indent) for key, label, indent in fields]
        rows = [row for row in rows if row.number]
        if rows:
            sections.append(Section(heading, rows))
    check = counts["now"]["file_check"]
    if check is not None:
        found = check["counts"]
        rows = [Row(label, found[name]) for name, label in FILE_CHECK_ROWS]
        rows = [row for row in rows if row.number]
        if rows:
            aside = f"nightly check of {check['day']}"
            sections.append(Section("Storage check", rows, aside=aside))
    return sections


def _verdict_parts(things: int, still_open: int = 0) -> tuple[str, str]:
    new = " new" if still_open else ""
    if things == 0:
        head = f"Nothing{new} needs a look"
    elif things == 1:
        head = f"1{new} thing needs a look"
    else:
        head = f"{things}{new} things need a look"
    return head, f", {still_open} still open" if still_open else ""


def verdict(things: int, still_open: int = 0) -> str:
    """The first line of an email, and the end of its subject: how many
    things need a look, and how many more are still open and no worse."""
    return "".join(_verdict_parts(things, still_open))


def _dashboard_url() -> str:
    from django.conf import settings

    path = reverse("plan_documents_dashboard")
    return f"https://{settings.FIGHT_HEALTH_INSURANCE_DOMAIN}{path}"


def _label(row: Row) -> str:
    return "  " * row.indent + row.label


def as_text(
    things: int,
    lines: list[str],
    sections: list[Section],
    closing: str,
    still_open: int = 0,
) -> str:
    """The plain text part: the verdict, ``lines``, each section's rows in
    one column of counts, then ``closing`` and the dashboard's address. A
    row that needs a look starts with "!"."""
    out = [verdict(things, still_open) + ".", *lines]
    width = max((len(_label(row)) for s in sections for row in s.rows), default=0)
    for section in sections:
        aside = f" ({section.aside})" if section.aside else ""
        out += ["", section.heading.upper() + aside]
        mark = "! " if section.tone == NEEDS_A_LOOK else "  "
        for row in section.rows:
            count = "" if row.number is None else str(row.number)
            note = f"  ({row.note})" if row.note else ""
            out.append(f"{mark}{_label(row):{width}}  {count:>6}{note}".rstrip())
    out += ["", closing, _dashboard_url()]
    return "\n".join(out)


_RED = "#b02a37"
_AMBER = "#8a5a00"
_GREEN = "#1e7e34"
_INK = "#222222"
_QUIET = "#555555"
_WARNING_SIGN = "⚠"
_CHECK_MARK = "✓"


#: A set-apart section's colour, the tint behind its rows, and their mark.
_TONES = {
    NEEDS_A_LOOK: (_RED, "#fdecea", _WARNING_SIGN + " "),
    STILL_OPEN: (_AMBER, "#fff6e0", ""),
}


def _html_section(section: Section) -> str:
    colour, tint, mark = _TONES.get(section.tone, (_QUIET, "", ""))
    heading = format_html(
        '<tr><td colspan="2" style="padding: 16px 8px 6px 8px; font-size: 12px; '
        "font-weight: bold; letter-spacing: 0.5px; color: {}; "
        'border-bottom: 2px solid {};">{}'
        '<span style="font-weight: normal; letter-spacing: 0;">{}</span></td></tr>',
        colour,
        colour,
        section.heading.upper(),
        f" {section.aside}" if section.aside else "",
    )
    if tint:
        rows = format_html_join(
            "",
            '<tr><td style="padding: 7px 8px; background-color: {}; '
            'border-left: 4px solid {}; font-weight: bold;">{}{}</td>'
            '<td align="right" style="padding: 7px 8px; background-color: {}; '
            'font-weight: bold; white-space: nowrap;">{}'
            '<span style="font-weight: normal; color: {};">{}</span></td></tr>',
            (
                (
                    tint,
                    colour,
                    mark,
                    row.label,
                    tint,
                    "" if row.number is None else row.number,
                    _QUIET,
                    f" ({row.note})" if row.note else "",
                )
                for row in section.rows
            ),
        )
    else:
        rows = format_html_join(
            "",
            '<tr><td style="padding: 5px 8px 5px {}px; color: {}; '
            'border-bottom: 1px solid #eeeeee;">{}</td>'
            '<td align="right" style="padding: 5px 8px; color: {}; font-weight: {}; '
            'border-bottom: 1px solid #eeeeee; white-space: nowrap;">{}</td></tr>',
            (
                (
                    8 + 20 * row.indent,
                    _QUIET if row.indent else _INK,
                    row.label,
                    _QUIET if row.indent else _INK,
                    "normal" if row.indent else "bold",
                    "" if row.number is None else row.number,
                )
                for row in section.rows
            ),
        )
    return format_html("{}{}", heading, rows)


def as_html(
    things: int,
    lines: list[str],
    sections: list[Section],
    closing: str,
    still_open: int = 0,
) -> str:
    """The HTML part, saying what as_text says: the verdict large, green
    for nothing and red with a warning sign for something, with what is
    still open after it, quieter. Then one small table, the rows that need
    a look marked and tinted red, the rows still open tinted amber."""
    colour, mark = (_RED, _WARNING_SIGN) if things else (_GREEN, _CHECK_MARK)
    head, tail = _verdict_parts(things, still_open)
    table = format_html(
        '<table role="presentation" cellpadding="0" cellspacing="0" width="100%" '
        'style="border-collapse: collapse; margin: 0 0 16px 0;">{}</table>',
        format_html_join("", "{}", ((_html_section(s),) for s in sections)),
    )
    return format_html(
        '<div style="font-family: Arial, Helvetica, sans-serif; font-size: 14px; '
        'line-height: 1.4; color: {}; max-width: 600px;">'
        '<p style="margin: 0 0 6px 0; font-size: 20px; font-weight: bold; '
        'color: {};">{} {}{}.</p>'
        "{}{}"
        '<p style="margin: 0; color: {};">{} '
        '<a href="{}">Open the plan documents dashboard</a></p>'
        "</div>",
        _INK,
        colour,
        mark,
        head,
        (
            format_html(
                '<span style="font-weight: normal; color: {};">{}</span>', _QUIET, tail
            )
            if tail
            else ""
        ),
        format_html_join(
            "",
            '<p style="margin: 0 0 6px 0; color: {};">{}</p>',
            ((_QUIET, line) for line in lines),
        ),
        table if sections else "",
        _QUIET,
        closing,
        _dashboard_url(),
    )


def week_end(today: datetime.date) -> datetime.date:
    """The last day the week's summary counts: the Sunday before this
    week's Monday, which is yesterday on Monday. A summary sent late, on a
    later day, still counts that week: counting the 7 days before it would
    leave a day out of every summary and count another in two."""
    return today - datetime.timedelta(days=today.weekday() + 1)


def week_message(today: datetime.date, counts: dict[str, Any]) -> Message:
    """The week's summary: the 7 days up to and including week_end."""
    last_day = week_end(today)
    things = len(problem_rows(today, counts))
    still_open = len(still_open_rows(today, counts))
    lines = [f"Shared plan documents, the 7 days up to {last_day} (UTC). Counts only."]
    if not counts["week"]["received"]:
        lines.append("No files arrived in these 7 days.")
    sections = week_sections(today, counts)
    closing = (
        "Files are counted on the day they arrived, by where their reading is "
        "now. The plan documents dashboard has the rest:"
    )
    subject = WEEK_SUBJECT.format(verdict(things, still_open).lower())
    return (
        subject,
        as_text(things, lines, sections, closing, still_open),
        as_html(things, lines, sections, closing, still_open),
    )


def problem_message(
    today: datetime.date, counts: dict[str, Any], rows: list[Row]
) -> Message:
    """The same-day email: only the counts that are new or have grown."""
    lines = [
        "Shared plan documents: counts that should be zero, new or grown "
        f"since the last look on {counts['last_look']} (UTC). Counts only."
    ]
    sections = [Section("Needs a look", rows, NEEDS_A_LOOK)]
    closing = (
        "Monday's summary has the rest, and the plan documents dashboard "
        "shows where things stand now:"
    )
    subject = PROBLEM_SUBJECT.format(verdict(len(rows)).lower())
    return (
        subject,
        as_text(len(rows), lines, sections, closing),
        as_html(len(rows), lines, sections, closing),
    )


def week_is_due(today: datetime.date, last: Optional[datetime.date]) -> bool:
    """Whether ``today``'s look sends the week's summary: on Monday, and on
    a later day when no look has finished since this week's Monday began
    (Monday's failed or was cut off, or the sweep was down)."""
    monday = today - datetime.timedelta(days=today.weekday())
    return today == monday or last is None or last < monday


def message_for(today: datetime.date, counts: dict[str, Any]) -> Optional[Message]:
    """The email ``today``'s look sends, or None for nothing: the week's
    summary when it is due, else the counts that should be zero and are new
    or have grown since the last look, if any."""
    if week_is_due(today, counts["last_look"]):
        return week_message(today, counts)
    rows = new_problem_rows(today, counts)
    return problem_message(today, counts, rows) if rows else None


#: How many times one UTC day tries its look: a failed send or count gives
#: the day back, and a later hourly sweep tries again, up to this.
MAX_TRIES_PER_DAY = 3


def send_summary_if_due(today: Optional[datetime.date] = None) -> bool:
    """Take today's look at the counts unless it is done already, and send
    what it calls for (message_for). True when an email was sent. The day
    is claimed while looking, so two sweeps at once send one. A send that
    fails, or a count that raises, gives the claim back so a later sweep
    that day tries again, at most MAX_TRIES_PER_DAY times."""
    from fighthealthinsurance.utils import notify_staff

    today = today or timezone.now().date()
    if _taken(today):
        return False
    claimed = reserve(Day.STAFF_SUMMARY, 1, 1, day=today)
    if claimed is None:
        return False
    # A try is counted only by the sweep holding the claim.
    if reserve(Day.STAFF_SUMMARY_TRIES, 1, MAX_TRIES_PER_DAY, day=today) is None:
        give_back(Day.STAFF_SUMMARY, 1, claimed)
        return False
    try:
        counts = summary_counts(today, last_look(today))
        levels = standing_levels(today, counts)
        message = message_for(today, counts)
    except Exception as e:
        give_back(Day.STAFF_SUMMARY, 1, claimed)
        logger.error(
            f"The shared plan documents staff summary failed: {type(e).__name__}"
        )
        return False
    if message is not None:
        subject, text, html = message
        if not notify_staff(subject, text, html_body=html):
            give_back(Day.STAFF_SUMMARY, 1, claimed)
            logger.error("The shared plan documents staff summary was not sent")
            return False
    # The claim stays, sent or nothing to say: the day's look is done.
    _finish(today, levels)
    return message is not None


def _finish(today: datetime.date, levels: dict[str, int]) -> None:
    """Mark ``today``'s look finished and keep what it found each standing
    count at, for the next look; drop what looks too old to be asked kept.
    The mark goes last. Never raises: a look that could not finish its
    notes is taken for one cut off, and the next tells staff the same
    numbers again, the safe way to be wrong."""
    try:
        Day.objects.filter(
            name__in=(Day.STAFF_SUMMARY_DONE, *Day.STAFF_SUMMARY_TOLD),
            day__lt=today - datetime.timedelta(days=LOOK_BACK_DAYS),
        ).delete()
        for key, level in levels.items():
            if level:
                Day.objects.update_or_create(
                    day=today, name=_told_name(key), defaults={"count": level}
                )
        Day.objects.update_or_create(
            day=today, name=Day.STAFF_SUMMARY_DONE, defaults={"count": 1}
        )
    except Exception as e:
        logger.error(
            "The shared plan documents staff summary could not keep what it "
            f"told: {type(e).__name__}"
        )


def _taken(today: datetime.date) -> bool:
    return Day.objects.filter(day=today, name=Day.STAFF_SUMMARY, count__gt=0).exists()
