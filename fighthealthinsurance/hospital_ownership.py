"""Hospitals that told Medicare a private equity company owns part of them.

The numbers ship as static/pe_hospitals.json, built by hand from CMS's
Hospital All Owners file (scripts/pe_hospitals/build_pe_hospitals.py). It is
what the hospitals reported, and it misses many: say so wherever it is
shown, and never read a hospital's absence as an answer.
"""

import datetime
import functools
import json
from collections.abc import Mapping
from dataclasses import dataclass

from django.core.exceptions import ImproperlyConfigured

from fighthealthinsurance.state_help import get_state_help_by_abbreviation
from fighthealthinsurance.static_data import read_static_text

DATA_FILE = "pe_hospitals.json"
SOURCE_URL = (
    "https://data.cms.gov/provider-characteristics/"
    "hospitals-and-other-facilities/hospital-all-owners"
)


@dataclass(frozen=True)
class ReportedHospital:
    name: str
    city: str
    kind: str
    # The owners the hospital marked as private equity, as it named them.
    owners: tuple[str, ...]


@dataclass(frozen=True)
class ReportedOwnership:
    as_of: datetime.date
    count: int
    # State name to its hospitals, both in alphabetical order.
    by_state: Mapping[str, tuple[ReportedHospital, ...]]
    source_url: str = SOURCE_URL


def _state_name(abbreviation: str) -> str:
    state = get_state_help_by_abbreviation(abbreviation)
    return state.name if state else abbreviation


@functools.lru_cache(maxsize=1)
def load_ownership() -> ReportedOwnership:
    """The reported hospitals by state (read once per process)."""
    text = read_static_text(DATA_FILE)
    if text is None:
        raise ImproperlyConfigured(f"static/{DATA_FILE} is missing")
    data = json.loads(text)
    by_state: dict[str, list[ReportedHospital]] = {}
    for hospital in data["hospitals"]:
        by_state.setdefault(_state_name(hospital["state"]), []).append(
            ReportedHospital(
                name=hospital["name"],
                city=hospital["city"],
                kind=hospital["kind"],
                owners=tuple(hospital["owners"]),
            )
        )
    return ReportedOwnership(
        as_of=datetime.date.fromisoformat(data["as_of"]),
        count=len(data["hospitals"]),
        by_state={
            state: tuple(sorted(by_state[state], key=lambda h: (h.name, h.city)))
            for state in sorted(by_state)
        },
    )
