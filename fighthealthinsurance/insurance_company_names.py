"""Link rows to the InsuranceCompany their insurer name means, and keep the
names we can't match for staff to decide (docs/insurance-company-names.md).

Denials and shared plan documents hold the insurer as free text, with a
foreign key beside it that is empty when nothing matched at the time.
``normalize`` (the ``normalize_insurance_companies`` command) fills that key
where the name means exactly one company, and files the rest in
InsuranceCompanyNameReview. Staff decide those on the page at
/timbit/help/insurance_companies, and a decision holds for later rows too.

A name that is only the Blue Cross Blue Shield brand could be any of dozens of
companies, so for those rows the denial letter is read for the one it names
(CompanyMatcher.read_letter).

The text itself is never changed: it is what the person wrote. A key that is
already set is never changed either. Names are typed by people and can hold
anything, so they are shown to staff but never logged or printed.
"""

import difflib
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from functools import cached_property
from typing import Any, Iterator, NamedTuple, Optional

from django.db import IntegrityError, transaction
from django.db.models import Count, Max, Q, QuerySet
from django.utils import timezone

from fighthealthinsurance.models import (
    Denial,
    InsuranceCompany,
    InsuranceCompanyNameReview,
    PolicyDocument,
)
from fighthealthinsurance.pa_requirements import regex_companies_for_name
from fighthealthinsurance.state_help import get_states_sorted_by_name

name_key = InsuranceCompanyNameReview.key_for

#: Ids below this belong to the insurance_companies fixture, which each deploy
#: loads by id: a company staff add must never sit on an id the fixture will
#: take later, or that deploy would turn it into another company.
FIRST_STAFF_COMPANY_ID = 10_000

#: Text that says there is no name.
NOT_NAMES = frozenset(
    {"", "unknown", "none", "n a", "na", "not sure", "not stated", "null", "test"}
)
#: The Blue Cross Blue Shield brand alone (as name_key spells it): dozens of
#: separate companies use it, so it names none of them. The denial letter may
#: say which one (CompanyMatcher.read_letter).
SHARED_BRAND = frozenset({"blue cross", "blue shield", "blue cross blue shield"})
#: Words after a company's name that don't change which company it is. Not
#: "co", which is also Colorado.
PLAN_TYPE_WORDS = frozenset(
    {"ppo", "hmo", "epo", "pos", "hdhp", "hsa", "inc", "llc", "corp", "company"}
)
#: Words written small inside a name: "Health Plan of San Mateo", and the "s"
#: of "Martin's Point".
SMALL_WORDS = frozenset({"of", "and", "the", "for", "s"})
#: Other names of companies that are also ordinary words in a letter ("parent
#: or guardian"). One word of up to five letters ("HIP", "SCAN") counts as one.
ORDINARY_WORDS = frozenset({"guardian", "clover", "devoted", "emblem", "scan health"})


def without_plan_type(key: str) -> str:
    return " ".join(word for word in key.split() if word not in PLAN_TYPE_WORDS)


def is_shared_brand(key: str) -> bool:
    """Whether ``key`` gives only the Blue Cross Blue Shield brand."""
    return without_plan_type(key) in SHARED_BRAND


#: Rows whose letter was read: the id, and the letter as it was then.
ReadRows = list[tuple[Any, str]]


class NameDecisionError(Exception):
    """A staff decision that can't be made; the message is for staff."""


@dataclass(frozen=True)
class NameSource:
    """Rows of one model with an insurer name in ``text_field``, linked to a
    company or able to be."""

    rows: QuerySet[Any]
    text_field: str
    #: The insurer's own letter on the row, where there is one.
    letter_field: str = ""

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

    def letters(self, rows: QuerySet[Any], name: str) -> Iterator[tuple[Any, str]]:
        """The id and letter of each of ``rows`` spelled ``name``."""
        if not self.letter_field:
            return iter(())
        return (
            rows.order_by()
            .filter(**{self.text_field: name})
            .values_list("pk", self.letter_field)
            .iterator(chunk_size=200)
        )

    def linkable(
        self, name: str, company: InsuranceCompany, read: Optional[ReadRows] = None
    ) -> QuerySet[Any]:
        """The unlinked rows spelled ``name``, or those of them in ``read``
        whose letter is still the one that was read. A row holding another
        company's plan is left out."""
        rows = self.unlinked().filter(
            Q(insurance_plan_obj__isnull=True)
            | Q(insurance_plan_obj__insurance_company=company),
            **{self.text_field: name},
        )
        if read is not None:
            same_letter = Q(pk__in=[])
            for pk, letter in read:
                same_letter |= Q(pk=pk, **{self.letter_field: letter})
            rows = rows.filter(same_letter)
        return rows

    def link(
        self, name: str, company: InsuranceCompany, read: Optional[ReadRows] = None
    ) -> int:
        """Link the ``linkable`` rows. Each statement has every condition in
        it, so a correction the person makes meanwhile is kept."""
        if read is None:
            return self.linkable(name, company).update(insurance_company_obj=company)
        return sum(
            self.linkable(name, company, read[start : start + 50]).update(
                insurance_company_obj=company
            )
            for start in range(0, len(read), 50)
        )

    def count_linkable(
        self, name: str, company: InsuranceCompany, read: Optional[ReadRows] = None
    ) -> int:
        """How many rows ``link`` would link."""
        if read is None:
            return self.linkable(name, company).count()
        return sum(
            self.linkable(name, company, read[start : start + 50]).count()
            for start in range(0, len(read), 50)
        )


def _sources() -> tuple[NameSource, ...]:
    return (
        NameSource(
            # A company the person emptied on review stays empty.
            Denial.objects.filter(
                Denial.not_cleared_on_review("insurance_company_obj")
            ),
            "insurance_company",
            letter_field="denial_text",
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


class LetterReading(NamedTuple):
    """The one Blue Cross or Blue Shield company a letter names, and its
    catalog row when we have it."""

    name: str
    company: Optional[InsuranceCompany]


class LetterNames(NamedTuple):
    """The insurers a letter names."""

    #: Those on our list, without one whose subsidiary is named too: "UMR, a
    #: UnitedHealthcare company" is UMR's letter.
    companies: tuple[InsuranceCompany, ...] = ()
    #: Blue Cross or Blue Shield companies we don't have.
    unlisted: tuple[str, ...] = ()

    @property
    def only(self) -> Optional[InsuranceCompany]:
        if len(self.companies) == 1 and not self.unlisted:
            return self.companies[0]
        return None


class Decision(NamedTuple):
    """What staff decided about a name; the defaults mean nothing yet."""

    company_id: Optional[int] = None
    ignored: bool = False
    undone: bool = False


class CompanyMatcher:
    """The one company a name means, or None. Loads the catalog and staff's
    decisions once, so it can go through many names.

    Stricter than ``resolve_insurance_company_by_name``: what this finds is
    stored, so staff decide when several companies fit, or when only a
    company's ``regex`` does. The patterns are written to find a company in a
    whole letter, and in a short name they also fit others: "Blue Cross Blue
    Shield of West Virginia" fits only CareFirst's.
    """

    def __init__(self) -> None:
        self.companies = {
            company.pk: company for company in InsuranceCompany.objects.all()
        }
        self._by_exact_name = {
            company.name.casefold(): company for company in self.companies.values()
        }
        self._by_name: dict[str, set[int]] = defaultdict(set)
        self._by_alt_name: dict[str, set[int]] = defaultdict(set)
        # Without spaces, "of" or plan types: "United Health Care PPO".
        self._by_loose_name: dict[str, set[int]] = defaultdict(set)
        for company in self.companies.values():
            self._by_name[name_key(company.name)].add(company.pk)
            for alt_name in company.alt_names.splitlines():
                if key := name_key(alt_name):
                    self._by_alt_name[key].add(company.pk)
        for index in (self._by_name, self._by_alt_name):
            for key, company_ids in index.items():
                if not is_shared_brand(key):
                    self._by_loose_name[self._loose(key)] |= company_ids
        self._decisions = {
            key: Decision(*decision)
            for key, *decision in InsuranceCompanyNameReview.objects.values_list(
                "name_key", *Decision._fields
            )
        }

    def decision(self, key: str) -> Decision:
        """What staff had decided about the name when this was loaded."""
        return self._decisions.get(key, Decision())

    def match(self, name: str) -> Optional[InsuranceCompany]:
        key = name_key(name)
        decision = self.decision(key)
        if key in NOT_NAMES or is_shared_brand(key):
            return None
        if decision.ignored or decision.undone:
            return None
        exact = self._by_exact_name.get(name.strip().casefold())
        if exact is not None:
            return exact
        if decision.company_id is not None:
            return self.companies.get(decision.company_id)
        for index in (self._by_name, self._by_alt_name):
            if key in index:
                return self._only(index[key])
        loose = self._only(self._by_loose_name.get(self._loose(key), set()))
        if loose is not None:
            return loose
        # A listed Blue Cross company with a place after it: "Regence
        # BlueCross BlueShield of Oregon".
        head = key.partition(" of ")[0]
        if "blue" in key and head != key and not is_shared_brand(head):
            if head in self._by_name or head in self._by_alt_name:
                return self._only(set(self._fitting(name)))
        # A name that only fits a pattern is left to suggestions.
        return None

    @staticmethod
    def _loose(key: str) -> str:
        words = without_plan_type(key).split()
        return "".join(word for word in words if word != "of")

    def _only(self, company_ids: set[int]) -> Optional[InsuranceCompany]:
        return (
            self.companies.get(next(iter(company_ids)))
            if len(company_ids) == 1
            else None
        )

    def read_letter(self, letter: str) -> Optional[LetterReading]:
        """Which Blue Cross or Blue Shield company ``letter`` is from: the only
        one it names, on our list or "Blue Cross of" some state, or None when
        it names none or several. The brand alone says nothing, so it neither
        counts nor stands in the way."""
        found = self._blue_readings(letter)
        return found[0] if len(found) == 1 else None

    def _blue_readings(self, letter: str) -> list[LetterReading]:
        """Each Blue Cross or Blue Shield company ``letter`` names."""
        found: dict[Any, LetterReading] = {}
        # Matched as the letter spells it: "Anthem Blue Cross and Blue Shield"
        # and "Anthem Blue Cross Blue Shield" are two companies on our list.
        for mention in self._blue_names.finditer(
            InsuranceCompanyNameReview.plain(letter)
        ):
            company = self.match(mention.group())
            name = name_key(mention.group())
            found.setdefault(
                company.pk if company is not None else name,
                LetterReading(name.title().replace(" Of ", " of "), company),
            )
        return list(found.values())

    def names_in(self, letter: str) -> LetterNames:
        """The insurers ``letter`` names outright: by a name or alt name on
        our list, written as a name, or as a Blue Cross company."""
        found: dict[int, InsuranceCompany] = {}
        for mention in self._other_names.finditer(letter):
            words = [
                word
                for word in re.findall(r"[^\W_]+", mention.group())
                if word not in SMALL_WORDS
            ]
            # "your coordinated care" is not Coordinated Care.
            if all(not word[0].islower() for word in words):
                company = self.match(mention.group())
                if company is not None:
                    found[company.pk] = company
        unlisted = []
        for reading in self._blue_readings(letter):
            if reading.company is not None:
                found[reading.company.pk] = reading.company
            else:
                unlisted.append(reading.name)
        parents = {pk for company in found.values() for pk in self._parents(company)}
        return LetterNames(
            tuple(company for pk, company in found.items() if pk not in parents),
            tuple(unlisted),
        )

    def _parents(self, company: InsuranceCompany) -> set[int]:
        parents: set[int] = set()
        parent = company.parent_company_id
        while parent is not None and parent not in parents | {company.pk}:
            parents.add(parent)
            above = self.companies.get(parent)
            parent = above.parent_company_id if above is not None else None
        return parents

    def is_part_of(self, company: InsuranceCompany, parent: InsuranceCompany) -> bool:
        return parent.pk in self._parents(company)

    def same_or_part(
        self, name: str, company: InsuranceCompany
    ) -> Optional[InsuranceCompany]:
        """``company``, or one that is part of it, when a longer name we don't
        have gives it: "Aetna Better Health of Illinois" is Aetna Better
        Health, not Aetna. Not for a name staff ignored or undid."""
        decision = self.decision(name_key(name))
        if decision.ignored or decision.undone:
            return None
        within = self.names_in(name.title()).only
        if within is None:
            return None
        if within.pk == company.pk or self.is_part_of(within, company):
            return within
        return None

    @cached_property
    def _other_names(self) -> re.Pattern[str]:
        """Finds the listed names other than Blue Cross and Blue Shield ones
        (``_blue_names``), the longest first."""
        names = set(self._by_name) | {
            key
            for key in self._by_alt_name
            if key not in ORDINARY_WORDS and (" " in key or len(key) > 5)
        }
        longest_first = sorted(
            (key for key in names if key and not re.search(r"\bblue\b|bcbs", key)),
            key=lambda key: (-len(key), key),
        )

        def spelled(word: str) -> str:
            # name_key spells "&" out.
            return "(?:and|&)" if word == "and" else re.escape(word)

        return re.compile(
            r"\b(?:"
            + "|".join(
                r"[\W_]{0,3}".join(map(spelled, key.split())) for key in longest_first
            )
            + r"|(?!))\b",
            re.IGNORECASE,
        )

    def is_blue_name(self, key: str) -> bool:
        """Whether ``key`` is a name ``read_letter`` can find, so made only of
        names on our list and of states."""
        return self._blue_names.fullmatch(key) is not None

    @cached_property
    def _blue_names(self) -> re.Pattern[str]:
        """Finds the names in a letter's ``plain`` text."""
        # A name ending in a state's two letters ("Blue Cross LA") is also
        # ordinary words, in a Spanish notice for one.
        listed = {
            key
            for key in (*self._by_name, *self._by_alt_name)
            if re.search(r"\bblue\b|bcbs", key)
            and key not in SHARED_BRAND
            and len(key.split()[-1]) > 2
        }
        places = {name_key(state.name) for state in get_states_sorted_by_name()}
        # Not the Kansas company, nor "Kansas" with a word after it.
        places.add("kansas city")

        def any_of(names: set[str]) -> str:
            longest_first = sorted(names, key=lambda name: (-len(name), name))
            return "|".join(map(re.escape, longest_first)).replace(
                re.escape("blue cross blue shield"),
                re.escape("blue cross ") + "(?:and )?" + re.escape("blue shield"),
            )

        of_place = (
            r" of (?:(?:greater|central|northern|southern|eastern|western"
            rf"|northeastern|northwestern|southeastern|southwestern) )?(?:{any_of(places)})"
        )
        listed_or = f"{any_of(listed)}|" if listed else ""
        # A listed name takes a place after it too: "Anthem Blue Cross Blue
        # Shield of Ohio" is more than the name before "of".
        return re.compile(
            rf"\b(?:(?:{any_of(set(SHARED_BRAND))}){of_place}"
            rf"|(?:{listed_or}(?!))(?:{of_place})?)\b(?! city\b)"
        )

    def suggestions(
        self, name: str, limit: int = 5, letter: str = "", state: str = ""
    ) -> list[InsuranceCompany]:
        """The companies ``name`` most likely means, for a person or a model to
        choose from, likeliest first: the one it is a name of, those
        ``letter`` names, the Blue Cross companies of ``state`` when it gives
        only the brand, those whose pattern it fits, those with the closest
        names, and those whose pattern the letter fits."""
        key = name_key(name)
        exact = self.match(name)
        ordered = [exact.pk] if exact is not None else []
        ordered.extend(company.pk for company in self.names_in(letter).companies)
        if is_shared_brand(key):
            ordered.extend(self._blue_companies_of(state))
        else:
            if "blue" in key:  # "BCBS of AZ"
                ordered.extend(self._blue_companies_of(key.split()[-1]))
            ordered.extend(self._fitting(name))
            known = {**self._by_alt_name, **self._by_name}
            for close in difflib.get_close_matches(key, known, n=limit, cutoff=0.6):
                ordered.extend(sorted(known[close]))
        ordered.extend(self._fitting(letter))
        return [
            self.companies[pk] for pk in dict.fromkeys(ordered) if pk in self.companies
        ][:limit]

    def _fitting(self, text: str) -> list[int]:
        """The companies whose pattern ``text`` fits, in the catalog's order."""
        found = {company.pk for company in regex_companies_for_name(text)}
        return [pk for pk in self.companies if pk in found]

    def _blue_companies_of(self, state: str) -> list[int]:
        names = {
            name_key(known.name)
            for known in get_states_sorted_by_name()
            if state.strip().casefold()
            in (known.abbreviation.casefold(), known.name.casefold())
        }
        return sorted(
            {
                pk
                for index in (self._by_name, self._by_alt_name)
                for key, company_ids in index.items()
                if "blue" in key
                and any(re.search(rf"\b{re.escape(name)}\b", key) for name in names)
                for pk in company_ids
            }
        )

    def confirmed_by_letter(self, name: str, letter: str) -> Optional[InsuranceCompany]:
        """The company ``name`` only fits the pattern of, when it is also the
        one insurer ``letter`` names."""
        decision = self.decision(name_key(name))
        if decision.ignored or decision.undone:
            return None
        named = self.names_in(letter).only
        if named is None or named.pk not in self._fitting(name):
            return None
        return named


def suggestions_for(denial: Denial) -> list[InsuranceCompany]:
    """The companies to offer on the review page, the one it has first."""
    matcher = CompanyMatcher()
    suggested = matcher.suggestions(
        denial.insurance_company or "",
        letter=denial.denial_text or "",
        state=denial.your_state or denial.state or "",
    )
    stored = matcher.companies.get(denial.insurance_company_obj_id or 0)
    if stored is not None:
        others = [company for company in suggested if company.pk != stored.pk]
        return [stored, *others][:5]
    return suggested


@dataclass
class NormalizeResult:
    """What a run did, or without ``apply`` would do, in rows and names."""

    linked_rows: int = 0
    linked_names: int = 0
    #: Of the linked rows, those whose name doesn't settle the company and
    #: whose letter does.
    linked_from_letter: int = 0
    #: Rows giving only the brand whose letter doesn't settle it.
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
    # Before the rows are read: a name undone meanwhile is not one of these, so
    # it is not taken for one no row gives.
    known = set(waiting_names().values_list("name_key", flat=True))
    result = NormalizeResult()
    waiting: dict[str, Counter[str]] = defaultdict(Counter)
    for source in _sources():
        for name, count in source.names(source.unlinked()):
            key = name_key(name)
            if key in NOT_NAMES:
                continue
            if is_shared_brand(key):
                by_reading: dict[LetterReading, ReadRows] = defaultdict(list)
                read = 0
                for pk, letter, reading in _readings(
                    source, source.unlinked(), name, matcher
                ):
                    read += 1
                    if reading.company is not None:
                        by_reading[reading].append((pk, letter))
                    else:
                        waiting[name_key(reading.name)][reading.name] += 1
                result.shared_brand_rows += count - read
                for reading, rows in by_reading.items():
                    blue = reading.company
                    assert blue is not None
                    if apply:
                        linked = _link_as_decided(
                            matcher, name_key(reading.name), source, name, blue, rows
                        )
                    else:
                        linked = source.count_linkable(name, blue, rows)
                    result.linked_from_letter += linked
                    result.linked_rows += linked
                    if linked:
                        result.companies[blue.name] += linked
                continue
            company = matcher.match(name)
            if company is None:
                linked = _link_confirmed(matcher, source, name, result, apply)
                if count > linked:
                    waiting[key][name] += count - linked
                continue
            if apply:
                count = _link_as_decided(matcher, key, source, name, company)
            else:
                count = source.count_linkable(name, company)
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
    result.waiting_names = len(waiting)
    result.waiting_rows = sum(names.total() for names in waiting.values())
    result.new_names = len(waiting.keys() - known)
    if apply:
        _file_waiting(waiting, known)
        _forget_unused_decisions(matcher)
    return result


def _link_confirmed(
    matcher: CompanyMatcher,
    source: NameSource,
    name: str,
    result: NormalizeResult,
    apply: bool,
) -> int:
    """Link the rows spelled ``name`` whose letter confirms the company it
    fits the pattern of. Returns how many."""
    by_company: dict[int, ReadRows] = defaultdict(list)
    for pk, letter in source.letters(source.unlinked(), name):
        confirmed = matcher.confirmed_by_letter(name, letter or "")
        if confirmed is not None:
            by_company[confirmed.pk].append((pk, letter))
    total = 0
    for company_id, rows in by_company.items():
        company = matcher.companies[company_id]
        if apply:
            linked = _link_as_decided(
                matcher, name_key(name), source, name, company, rows
            )
        else:
            linked = source.count_linkable(name, company, rows)
        total += linked
        if linked:
            result.companies[company.name] += linked
    result.linked_rows += total
    result.linked_from_letter += total
    return total


def _link_as_decided(
    matcher: CompanyMatcher,
    key: str,
    source: NameSource,
    name: str,
    company: InsuranceCompany,
    read: Optional[ReadRows] = None,
) -> int:
    """Link the rows unless staff changed their decision about ``key`` since
    ``matcher`` loaded it. Holds the entry, so an undo either comes first and
    is seen here, or comes after and unlinks these rows too."""
    with transaction.atomic():
        now = (
            InsuranceCompanyNameReview.objects.select_for_update()
            .filter(name_key=key)
            .values_list(*Decision._fields)
            .first()
        )
        if Decision(*(now or ())) != matcher.decision(key):
            return 0
        return source.link(name, company, read)


def _forget_unused_decisions(matcher: CompanyMatcher) -> None:
    """Delete the decisions on names no row gives any more. A name is what a
    person typed, so it must not outlast their rows. One a letter can give is
    kept: it holds only names on our list and states, and the rows it came from
    say just the brand."""
    decided = list(decided_names().values_list("pk", "name_key", "decided_at"))
    given = {
        name_key(name)
        for rows, text_field in (
            (Denial.objects.all(), "insurance_company"),
            (PolicyDocument.objects.all(), "insurer_name"),
        )
        for name, _ in NameSource(rows, text_field).names(rows)
    }
    for pk, key, decided_at in decided:
        if key not in given and not matcher.is_blue_name(key):
            # Only that decision, not one made since.
            decided_names().filter(pk=pk, decided_at=decided_at).delete()


def _readings(
    source: NameSource, rows: QuerySet[Any], name: str, matcher: CompanyMatcher
) -> Iterator[tuple[Any, str, LetterReading]]:
    """The rows spelled ``name``, only the shared brand, whose letter says
    which company it is, with that letter."""
    for pk, letter in source.letters(rows, name):
        reading = matcher.read_letter(letter or "")
        if reading is not None:
            yield pk, letter, reading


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


def _read_as(rows: QuerySet[Any], source: NameSource, key: str) -> dict[str, ReadRows]:
    """Those of ``rows`` that give only the shared brand and whose letter
    names ``key``, by the row's spelling."""
    if not re.search(r"\bblue\b|bcbs", key):
        return {}
    matcher = CompanyMatcher()
    return {
        name: [
            (pk, letter)
            for pk, letter, reading in _readings(source, rows, name, matcher)
            if name_key(reading.name) == key
        ]
        for name, _ in source.names(rows)
        if is_shared_brand(name_key(name))
    }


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
    entry.undone = False
    entry.decided_by = actor
    entry.decided_at = timezone.now()
    entry.save()
    return entry


@transaction.atomic
def match_to_company(entry_id: int, company: InsuranceCompany, actor: str) -> int:
    """The name means ``company``: link its rows now, and later ones as they
    come. Returns how many rows were linked."""
    entry = _decide(entry_id, actor, company=company)
    linked = 0
    for source in _sources():
        for name in _spellings(source.unlinked(), source, entry.name_key):
            linked += source.link(name, company)
        for name, read in _read_as(source.unlinked(), source, entry.name_key).items():
            linked += source.link(name, company, read)
    return linked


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
    try:
        company = InsuranceCompany.objects.create(
            pk=max(highest + 1, FIRST_STAFF_COMPANY_ID),
            name=name,
            website=website,
            is_tpa=is_tpa,
        )
    except IntegrityError as e:
        # Someone else took that id, or added that name, just now.
        raise NameDecisionError(
            "Someone else added a company at the same moment. Please try again."
        ) from e
    return company, match_to_company(entry_id, company, actor)


@transaction.atomic
def ignore_name(entry_id: int, actor: str) -> None:
    """Not an insurer: leave its rows unlinked and stop asking."""
    entry = _decide(entry_id, actor, ignored=True)
    for source in _sources():
        if any(_spellings(source.unlinked(), source, entry.name_key)) or any(
            _read_as(source.unlinked(), source, entry.name_key).values()
        ):
            return
    # The daily job linked them while this name was still on the page.
    raise NameDecisionError(
        "Every row with that name has a company now, so there is nothing to ignore."
    )


@transaction.atomic
def undo_decision(entry_id: int, decided_at: str) -> int:
    """Take a decision back, so the name waits until staff decide again. A
    company added for it stays on the list, where other rows may use it. Rows
    with this name and that company, and no plan chosen since, are unlinked
    with it. ``decided_at`` (ISO format) says which decision, so a page opened
    before a newer one can't undo that. Returns how many rows were unlinked."""
    entry = (
        InsuranceCompanyNameReview.objects.select_for_update()
        .filter(Q(company__isnull=False) | Q(ignored=True), pk=entry_id)
        .first()
    )
    if entry is None:
        raise NameDecisionError("That name is already waiting.")
    if entry.decided_at is None or entry.decided_at.isoformat() != decided_at:
        raise NameDecisionError(
            "Someone has decided that name again since. Check the new decision."
        )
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
            for read in _read_as(linked, source, entry.name_key).values():
                unlinked += linked.filter(pk__in=[pk for pk, _ in read]).update(
                    insurance_company_obj=None
                )
        entry.row_count = unlinked
    entry.company = None
    entry.ignored = False
    entry.undone = True
    entry.decided_by = ""
    entry.decided_at = None
    entry.save()
    return unlinked
