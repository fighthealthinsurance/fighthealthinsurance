"""Which insurers are behind the denials people bring us, for staff.

The staff scoreboard (staff_views.InsurerScoreboardView) shows the insurers
with the most colonoscopy denials, in a month and of all time, and the
shittiest big insurance company overall, each as counted and per million
members (``InsuranceCompany.approx_members``). Only the BIGGEST_RANKED insurers
by members are ranked per million; the counts take in every insurer.

What the numbers are: people who brought us a denial. We never see the claims
an insurer paid, so "per million members" is our reports against the insurer's
size, not the share of claims it denies, and it leans toward insurers whose
members find us.

How things are counted:

* The denials are ``condition_rankings.eligible_denials`` (no test accounts,
  excluded rows, or professionals' patients), less claims for pets.
* People, not rows: one person filing the same denial three times is one.
* A subsidiary counts under its parent, whose ``approx_members`` covers it.
* A denial's insurer is its linked company, which the daily
  ``normalize_insurance_companies`` fills in, else its plan's company. Only a
  denial with neither is placed by the typed name, by the same rules
  (insurance_company_names.CompanyMatcher), so a bare "Blue Cross Blue
  Shield", which dozens of companies share, is not pinned on any of them.
* A colonoscopy is told by ``Denial.normalized_procedure``, else by the
  procedure as entered (denied_item_normalization.normalized_or_typed).
* A denial's day is the date on the letter, or the day it was brought to us
  when there is none (or it is later than that day, so mistyped).
"""

import datetime
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Set

from dateutil.relativedelta import relativedelta
from django.db.models import Case, DateField, F, QuerySet, When
from django.utils import timezone

from fighthealthinsurance.condition_rankings import eligible_denials
from fighthealthinsurance.denied_item_normalization import normalized_or_typed
from fighthealthinsurance.insurance_company_names import CompanyMatcher
from fighthealthinsurance.models import Denial

# How many insurers, the biggest by members, are ranked per million members.
BIGGEST_RANKED = 20
# The fewest people an insurer needs before it is ranked per million members:
# below this, one report against a 3-million-member plan outranks several
# against a national insurer.
MIN_PEOPLE_MONTH = 3
MIN_PEOPLE_OVERALL = 10
# Rows shown in each table of counts.
ROWS_SHOWN = 25

# A colonoscopy by name, or by its CPT and HCPCS codes. A CT colonography
# ("virtual colonoscopy") counts by name.
_COLONOSCOPY_RE = re.compile(
    r"colonoscop|\b(?:4537[89]|4538\d|4539[0-38]|G0105|G0121)\b", re.IGNORECASE
)


def parse_month(raw: Optional[str]) -> Optional[datetime.date]:
    """The first day of a ``YYYY-MM`` month, or None if it isn't one."""
    try:
        day = datetime.datetime.strptime(raw or "", "%Y-%m").date()
    except ValueError:
        return None
    return day if 2000 <= day.year <= 2100 else None


def with_denied_on(denials: "QuerySet[Denial]") -> "QuerySet[Any]":
    """``denials`` with ``denied_on``, the day each counts under. (Typed
    loosely: mypy doesn't carry an annotation out of a function.)"""
    return denials.annotate(
        denied_on=Case(
            When(denial_date__lte=F("date"), then=F("denial_date")),
            default=F("date"),
            output_field=DateField(),
        )
    )


def scoreboard_denials() -> "QuerySet[Any]":
    """The denials counted here, with ``denied_on``."""
    return with_denied_on(eligible_denials().filter(not_human_claim=False))


def is_colonoscopy(procedure: Optional[str]) -> bool:
    return bool(_COLONOSCOPY_RE.search(procedure or ""))


class InsurerCatalog:
    """The insurers, read once, so that placing each denial costs no query."""

    def __init__(self) -> None:
        self._matcher = CompanyMatcher()
        self.companies = self._matcher.companies
        self._typed: Dict[str, Optional[int]] = {}
        # The biggest insurers by members. Subsidiaries are left out: their
        # parent's number covers them. Equal sizes go by name.
        self.biggest: Set[int] = {
            company.pk
            for company in sorted(
                (
                    c
                    for c in self.companies.values()
                    if c.approx_members and self.top_parent(c.pk) == c.pk
                ),
                key=lambda c: (-(c.approx_members or 0), c.name),
            )[:BIGGEST_RANKED]
        }

    def from_typed_name(self, name: Optional[str]) -> Optional[int]:
        """The one company a typed name means, if any."""
        name = name or ""
        if name not in self._typed:
            company = self._matcher.match(name)
            self._typed[name] = company.pk if company else None
        return self._typed[name]

    def top_parent(self, pk: int) -> int:
        seen = {pk}
        while True:
            parent = self.companies[pk].parent_company_id
            if parent is None or parent in seen or parent not in self.companies:
                return pk
            seen.add(parent)
            pk = parent


@dataclass
class InsurerRow:
    """One insurer's people and denials in one table."""

    name: str
    members: Optional[int] = None
    members_year: Optional[int] = None
    members_source: str = ""
    people_seen: Set[str] = field(default_factory=set)
    denials: int = 0

    @property
    def people(self) -> int:
        return len(self.people_seen)

    @property
    def per_million(self) -> Optional[float]:
        if not self.members:
            return None
        return self.people * 1_000_000 / self.members


class Tally:
    """People and denials per insurer, over one set of denials."""

    def __init__(self, catalog: InsurerCatalog, min_people: int) -> None:
        self._catalog = catalog
        self.min_people = min_people
        self._rows: Dict[int, InsurerRow] = {}
        self._people: Set[str] = set()
        self.denials = 0
        # Denials naming no insurer we know.
        self.unmatched = 0

    def add(self, company: Optional[int], person: str) -> None:
        self.denials += 1
        self._people.add(person)
        if company is None:
            self.unmatched += 1
            return
        row = self._rows.get(company)
        if row is None:
            info = self._catalog.companies[company]
            row = self._rows[company] = InsurerRow(
                name=info.name,
                members=info.approx_members,
                members_year=info.approx_members_year,
                members_source=info.approx_members_source,
            )
        row.denials += 1
        row.people_seen.add(person)

    @property
    def people(self) -> int:
        return len(self._people)

    @property
    def by_count(self) -> List[InsurerRow]:
        """Most people first."""
        return sorted(
            self._rows.values(), key=lambda r: (-r.people, -r.denials, r.name)
        )[:ROWS_SHOWN]

    @property
    def _big_rows(self) -> List[InsurerRow]:
        return [r for pk, r in self._rows.items() if pk in self._catalog.biggest]

    @property
    def by_rate(self) -> List[InsurerRow]:
        """Most people per million members first, of the biggest insurers
        with enough people to rank."""
        ranked = [r for r in self._big_rows if r.people >= self.min_people]
        return sorted(ranked, key=lambda r: (-(r.per_million or 0), r.name))

    @property
    def too_few(self) -> int:
        """Big insurers left out of by_rate for having too few people, or
        none."""
        return len(self._catalog.biggest) - len(self.by_rate)

    @property
    def size_unknown(self) -> List[str]:
        """Insurers with enough people to rank, left out of by_rate because
        we have no public size for them."""
        return sorted(
            r.name
            for r in self._rows.values()
            if r.people >= self.min_people and not r.members
        )


def scoreboard(month: datetime.date) -> Dict[str, Tally]:
    """The scoreboard's tallies, in one pass over the denials:
    ``colonoscopies`` denied in ``month`` (its first day) and
    ``colonoscopies_all_time``, and every denial in the last ``year`` (12
    months to today) and of ``all_time``."""
    month_end = month + relativedelta(months=1)
    today = timezone.localdate()
    year_start = today - relativedelta(years=1)
    catalog = InsurerCatalog()
    colonoscopies = Tally(catalog, MIN_PEOPLE_MONTH)
    colonoscopies_all_time = Tally(catalog, MIN_PEOPLE_OVERALL)
    year = Tally(catalog, MIN_PEOPLE_OVERALL)
    all_time = Tally(catalog, MIN_PEOPLE_OVERALL)
    rows: Iterable[Dict[str, Any]] = (
        scoreboard_denials()
        .order_by()
        .values(
            "denial_id",
            "hashed_email",
            "denied_on",
            "insurance_company_obj_id",
            "insurance_plan_obj__insurance_company_id",
            "insurance_company",
            "procedure",
            "normalized_procedure",
            "candidate_procedure",
            "review_cleared",
        )
        .iterator()
    )
    for row in rows:
        cleared = (row["review_cleared"] or "").split()
        company = (
            row["insurance_company_obj_id"]
            or row["insurance_plan_obj__insurance_company_id"]
        )
        # Emptied on the review page: they said the match was wrong.
        if company is None and "insurance_company_obj" not in cleared:
            company = catalog.from_typed_name(row["insurance_company"])
        if company is not None:
            # A company added since the catalog was read is no match.
            company = (
                catalog.top_parent(company) if company in catalog.companies else None
            )
        # No email at all: each denial is its own person.
        person = row["hashed_email"] or f"denial {row['denial_id']}"
        all_time.add(company, person)
        if row["denied_on"] > year_start:
            year.add(company, person)
        procedure = normalized_or_typed(
            row["procedure"],
            row["normalized_procedure"],
            row["candidate_procedure"],
            "procedure" in cleared,
        )
        if is_colonoscopy(procedure):
            colonoscopies_all_time.add(company, person)
            if month <= row["denied_on"] < month_end:
                colonoscopies.add(company, person)
    return {
        "colonoscopies": colonoscopies,
        "colonoscopies_all_time": colonoscopies_all_time,
        "year": year,
        "all_time": all_time,
    }
