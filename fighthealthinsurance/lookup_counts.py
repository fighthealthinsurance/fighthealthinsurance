"""Use of the ownership pages' lookups, as daily totals: how many searches
found something, and whether people said it helped.

A lookup's name, an event's name and a count only. The browser never sends
what was typed or picked, and nothing here reads the address or a cookie.
"""

import datetime
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from django.db.models import F, Q, Sum
from django.utils import timezone

LOOKUPS: Tuple[Tuple[str, str], ...] = (
    ("owners", "Who owns your care: provider lookup"),
    ("private-equity", "Private equity: provider lookup"),
    ("practice-zips", "Private equity: ZIP code search"),
)

EVENTS: Tuple[Tuple[str, str], ...] = (
    ("started", "Used it"),
    ("found", "Found a match"),
    ("none", "No match"),
    ("error", "Didn't load"),
    ("up", "Thumbs up"),
    ("down", "Thumbs down"),
    ("not-listed", "Down: not listed"),
    ("unclear", "Down: hard to follow"),
    ("looks-wrong", "Down: looks wrong"),
)

LOOKUP_NAMES = frozenset(name for name, _ in LOOKUPS)
EVENT_NAMES = frozenset(name for name, _ in EVENTS)

# The windows the staff status page shows, in days, today included.
WINDOWS = (7, 30)

# Counted together for everyone, in each server process, so no address is read.
MAX_PER_MINUTE = 300
_budget_lock = threading.Lock()
_budget = {"minute": -1, "used": 0}


def take_budget() -> bool:
    """False once this process has taken its minute's worth of counts."""
    minute = int(time.monotonic() // 60)
    with _budget_lock:
        if _budget["minute"] != minute:
            _budget.update(minute=minute, used=0)
        if _budget["used"] >= MAX_PER_MINUTE:
            return False
        _budget["used"] += 1
        return True


def bump(lookup: str, event: str, day: Optional[datetime.date] = None) -> None:
    """Add one to the day's total. ValueError for a name not listed above, so
    a made-up one can't add a row."""
    from fighthealthinsurance.models import LookupCount

    if lookup not in LOOKUP_NAMES or event not in EVENT_NAMES:
        raise ValueError("unknown lookup or event")
    row, _ = LookupCount.objects.get_or_create(
        day=day or timezone.now().date(), lookup=lookup, event=event
    )
    LookupCount.objects.filter(pk=row.pk).update(count=F("count") + 1)


def summary(today: Optional[datetime.date] = None) -> List[Dict[str, Any]]:
    """One row per lookup and window, plus all time, each event in order."""
    from fighthealthinsurance.models import LookupCount

    today = today or timezone.now().date()
    sums = {
        f"d{days}": Sum(
            "count", filter=Q(day__gt=today - datetime.timedelta(days=days))
        )
        for days in WINDOWS
    }
    # Any: the window keys are built above, so they aren't literals.
    totals: Any = (
        LookupCount.objects.order_by()
        .values("lookup", "event")
        .annotate(total=Sum("count"), **sums)
    )
    windows = [(f"d{days}", f"{days} days") for days in WINDOWS]
    windows.append(("total", "All time"))
    counts: Dict[Tuple[str, str, str], int] = {
        (row["lookup"], row["event"], key): row[key]
        for row in totals
        for key, _ in windows
    }
    return [
        {
            "label": label,
            "window": window,
            "cells": [counts.get((lookup, event, key)) or 0 for event, _ in EVENTS],
        }
        for lookup, label in LOOKUPS
        for key, window in windows
    ]
