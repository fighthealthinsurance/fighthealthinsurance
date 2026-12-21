"""Link rows to the InsuranceCompany their insurer name means, and keep the
names we can't match for staff to decide (docs/insurance-company-names.md).

Denials and shared plan documents hold the insurer as free text, with a
foreign key beside it that is empty when nothing matched at the time.
``normalize`` (the ``normalize_insurance_companies`` command) fills that key
where the name means exactly one company, and files the rest in
InsuranceCompanyNameReview. Staff decide those on the page at
/timbit/help/insurance_companies, and a decision holds for later rows too.

The text itself is never changed: it is what the person wrote. A key that is
already set is never changed either. Names are typed by people and can hold
anything, so they are shown to staff but never logged or printed.
"""

import difflib
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any, Iterator, Optional

from django.db import transaction
from django.db.models import Count, Max, Q, QuerySet
from django.utils import timezone

from fighthealthinsurance.models import (
    Denial,
    InsuranceCompany,
    InsuranceCompanyNameReview,
    PolicyDocument,
)
from fighthealthinsurance.pa_requirements import regex_companies_for_name

name_key = InsuranceCompanyNameReview.key_for

#: Ids below this belong to the insurance_companies fixture, which each deploy
#: loads by id: a company staff add must never sit on an id the fixture will
#: take later, or that deploy would turn it into another company.
FIRST_STAFF_COMPANY_ID = 10_000

#: Text that says there is no name.
NOT_NAMES = frozenset(
    {"", "unknown", "none", "n a", "na", "not sure", "not stated", "null", "test"}
)
#: The Blue Cross Blue Shield brand alone: dozens of separate companies use
#: it, so it names none of them, and no decision would be right for each row.
SHARED_BRAND = frozenset(
    {
        "bcbs",
        "blue cross",
        "blue shield",
        "blue cross blue shield",
        "blue cross and blue shield",
        "bluecross",
        "blueshield",
        "bluecross blueshield",
        "bluecross and blueshield",
    }
)


class NameDecisionError(Exception):
    """A staff decision that can't be made; the message is for staff."""


@dataclass(frozen=True)
class NameSource:
    """Rows of one model with an insurer name in ``text_field``, linked to a
    company or able to be."""

    rows: QuerySet[Any]
    text_field: str

    def unlinked(self) -> QuerySet[Any]:
        return self.rows.filter(insurance_company_obj__isnull=True)

    def names(self, rows: QuerySet[Any]) -> list[tuple[str, int]]:
        """Each distinct spelling in ``rows``, with how many rows give it."""
        return [
            (name, count)
            for name, count in rows.order_by()
            .values_list(self.text_field)
            .annotate(rows=Count("pk"))
            if name
        ]

    def link(self, name: str, company: InsuranceCompany) -> int:
        """Link the unlinked rows spelled ``name``. One statement with every
        condition in it, so a correction the person makes meanwhile is kept.
        A row holding another company's plan is left alone."""
        return (
            self.unlinked()
            .filter(
                Q(insurance_plan_obj__isnull=True)
                | Q(insurance_plan_obj__insurance_company=company),
                **{self.text_field: name},
            )
            .update(insurance_company_obj=company)
        )


def _sources() -> tuple[NameSource, ...]:
    return (
        NameSource(
            # A company the person emptied on review stays empty.
            Denial.objects.filter(
                Denial.not_cleared_on_review("insurance_company_obj")
            ),
            "insurance_company",
        ),
        NameSource(
            # An insurer copied from the appeal waits for the file's own
            # reading, and staff set or cleared the ones marked as theirs.
            PolicyDocument.objects.exclude(
                insurer_name_source__in=(PolicyDocument.INSURER_FROM_APPEAL, "staff")
            ),
            "insurer_name",
        ),
    )


class CompanyMatcher:
    """The one company a name means, or None. Loads the catalog and staff's
    decisions once, so it can go through many names.

    Stricter than ``resolve_insurance_company_by_name``, which takes the first
    of several companies: what this finds is stored, so when several fit, staff
    decide.
    """

    def __init__(self) -> None:
        self.companies = {
            company.pk: company for company in InsuranceCompany.objects.all()
        }
        self._by_name: dict[str, set[int]] = defaultdict(set)
        self._by_alt_name: dict[str, set[int]] = defaultdict(set)
        for company in self.companies.values():
            self._by_name[name_key(company.name)].add(company.pk)
            for alt_name in company.alt_names.splitlines():
                if key := name_key(alt_name):
                    self._by_alt_name[key].add(company.pk)
        self._decided = dict(
            InsuranceCompanyNameReview.objects.filter(
                company__isnull=False
            ).values_list("name_key", "company_id")
        )

    def match(self, name: str) -> Optional[InsuranceCompany]:
        key = name_key(name)
        if key in NOT_NAMES or key in SHARED_BRAND:
            return None
        if key in self._decided:
            return self.companies.get(self._decided[key])
        for index in (self._by_name, self._by_alt_name):
            if key in index:
                return self._only(index[key])
        return self._only({company.pk for company in regex_companies_for_name(name)})

    def _only(self, company_ids: set[int]) -> Optional[InsuranceCompany]:
        return (
            self.companies.get(next(iter(company_ids)))
            if len(company_ids) == 1
            else None
        )

    def suggestions(self, name: str, limit: int = 5) -> list[InsuranceCompany]:
        """The companies ``name`` most likely means, for staff to choose from:
        those whose pattern it fits, then those with the closest names."""
        key = name_key(name)
        found = {company.pk for company in regex_companies_for_name(name)}
        ordered = [pk for pk in self.companies if pk in found]
        known = {**self._by_alt_name, **self._by_name}
        for close in difflib.get_close_matches(key, known, n=limit, cutoff=0.6):
            ordered.extend(sorted(known[close]))
        return [self.companies[pk] for pk in dict.fromkeys(ordered)][:limit]


@dataclass
class NormalizeResult:
    """What a run did, or without ``apply`` would do, in rows and names."""

    linked_rows: int = 0
    linked_names: int = 0
    #: Rows giving only the shared Blue Cross Blue Shield brand.
    shared_brand_rows: int = 0
    waiting_rows: int = 0
    waiting_names: int = 0
    new_names: int = 0
    companies: Counter[str] = field(default_factory=Counter)


def normalize(apply: bool = False) -> NormalizeResult:
    """Link every unlinked row whose insurer name means one company, and
    bring the names waiting for staff up to date. Writes only with ``apply``.
    Safe to run again, or to cut off part way."""
    matcher = CompanyMatcher()
    result = NormalizeResult()
    waiting: dict[str, Counter[str]] = defaultdict(Counter)
    for source in _sources():
        for name, count in source.names(source.unlinked()):
            key = name_key(name)
            if key in NOT_NAMES:
                continue
            if key in SHARED_BRAND:
                result.shared_brand_rows += count
                continue
            company = matcher.match(name)
            if company is None:
                waiting[key][name] += count
                continue
            if apply:
                count = source.link(name, company)
            if count:
                result.linked_names += 1
                result.linked_rows += count
                result.companies[company.name] += count

    decided = set(
        InsuranceCompanyNameReview.objects.filter(
            Q(company__isnull=False) | Q(ignored=True)
        ).values_list("name_key", flat=True)
    )
    waiting = {key: names for key, names in waiting.items() if key not in decided}
    known = set(waiting_names().values_list("name_key", flat=True))
    result.waiting_names = len(waiting)
    result.waiting_rows = sum(names.total() for names in waiting.values())
    result.new_names = len(waiting.keys() - known)
    if apply:
        _file_waiting(waiting, known)
    return result


def _file_waiting(waiting: dict[str, Counter[str]], known: set[str]) -> None:
    for key, names in waiting.items():
        name = names.most_common(1)[0][0].strip()
        InsuranceCompanyNameReview.objects.get_or_create(name_key=key)
        # Only while it waits: staff may have decided it since.
        waiting_names().filter(name_key=key).update(name=name, row_count=names.total())
    # No row gives these any more: matched since, corrected, or removed at the
    # person's request, and then the name must go too.
    waiting_names().filter(name_key__in=known - waiting.keys()).delete()


# ---- Staff's decisions ------------------------------------------------------


def waiting_names() -> QuerySet[InsuranceCompanyNameReview]:
    return InsuranceCompanyNameReview.objects.filter(
        company__isnull=True, ignored=False
    )


def decided_names() -> QuerySet[InsuranceCompanyNameReview]:
    # Not select_related: an ignored name has no company, and RegexField
    # raises on the NULLs a join gives for it.
    return InsuranceCompanyNameReview.objects.filter(
        Q(company__isnull=False) | Q(ignored=True)
    ).prefetch_related("company")


def _spellings(rows: QuerySet[Any], source: NameSource, key: str) -> Iterator[str]:
    return (name for name, _ in source.names(rows) if name_key(name) == key)


def _decide(entry_id: int, actor: str, **decision: Any) -> InsuranceCompanyNameReview:
    """Record a decision on a name that still waits. Call in a transaction."""
    entry = waiting_names().select_for_update().filter(pk=entry_id).first()
    if entry is None:
        raise NameDecisionError(
            "That name is no longer waiting: someone decided it, or no row "
            "gives it any more."
        )
    for attribute, value in decision.items():
        setattr(entry, attribute, value)
    entry.decided_by = actor
    entry.decided_at = timezone.now()
    entry.save()
    return entry


@transaction.atomic
def match_to_company(entry_id: int, company: InsuranceCompany, actor: str) -> int:
    """The name means ``company``: link its rows now, and later ones as they
    come. Returns how many rows were linked."""
    entry = _decide(entry_id, actor, company=company)
    return sum(
        source.link(name, company)
        for source in _sources()
        for name in _spellings(source.unlinked(), source, entry.name_key)
    )


@transaction.atomic
def add_company(
    entry_id: int, actor: str, name: str, website: str = "", is_tpa: bool = False
) -> tuple[InsuranceCompany, int]:
    """Add a company the catalog lacks and match the name to it. Returns the
    company and how many rows were linked."""
    key = name_key(name)
    if any(
        name_key(existing) == key
        for existing in InsuranceCompany.objects.values_list("name", flat=True)
    ):
        raise NameDecisionError(
            "A company with that name is already on the list. Match to it instead."
        )
    highest = InsuranceCompany.objects.aggregate(highest=Max("pk"))["highest"] or 0
    company = InsuranceCompany.objects.create(
        pk=max(highest + 1, FIRST_STAFF_COMPANY_ID),
        name=name,
        website=website,
        is_tpa=is_tpa,
    )
    return company, match_to_company(entry_id, company, actor)


@transaction.atomic
def ignore_name(entry_id: int, actor: str) -> None:
    """Not an insurer: leave its rows unlinked and stop asking."""
    _decide(entry_id, actor, ignored=True)


@transaction.atomic
def undo_decision(entry_id: int) -> int:
    """Take a decision back, so the name waits again. Rows with this name and
    that company, and no plan chosen since, are unlinked with it. Returns how
    many."""
    entry = (
        InsuranceCompanyNameReview.objects.select_for_update()
        .filter(Q(company__isnull=False) | Q(ignored=True), pk=entry_id)
        .first()
    )
    if entry is None:
        raise NameDecisionError("That name is already waiting.")
    unlinked = 0
    if entry.company_id is not None:
        for source in _sources():
            linked = source.rows.filter(
                insurance_company_obj_id=entry.company_id,
                insurance_plan_obj__isnull=True,
            )
            for name in _spellings(linked, source, entry.name_key):
                unlinked += linked.filter(**{source.text_field: name}).update(
                    insurance_company_obj=None
                )
        entry.row_count = unlinked
    entry.company = None
    entry.ignored = False
    entry.decided_by = ""
    entry.decided_at = None
    entry.save()
    return unlinked
