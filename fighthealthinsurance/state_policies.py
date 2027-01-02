"""The shape of one state rule in the coverage tables
(``medicaid_state_policies`` and ``state_service_laws``).

docs/updating-coverage-policies.md says how to add, change and recheck one.
"""

import datetime
from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class StatePolicy:
    source: str  # as a letter should name it
    url: str  # for checking; never rendered
    dated: str  # the effective or revision date the source shows, or ""
    text: str  # a letter can use this unless it is an exclusion
    # Word for word from ``url``, so check_coverage_sources can tell when the
    # page no longer says it. Never rendered.
    quote: str
    # When a person last read the source.
    checked: datetime.date
    # True when the state says it does not cover the service. The model then
    # knows, and the letter does not volunteer it.
    excludes: bool = False
    # The first and last day it applies, when a change has a date. An entry
    # outside them is not shown, so a mid-year change can be added beforehand.
    starts: Optional[datetime.date] = None
    ends: Optional[datetime.date] = None


def in_force(rule, today: datetime.date) -> bool:
    """Whether a rule with ``starts`` and ``ends`` applies on ``today``."""
    return not (
        (rule.starts and today < rule.starts) or (rule.ends and today > rule.ends)
    )
