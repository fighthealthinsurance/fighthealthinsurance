"""Link shared plan documents already read to the companies they name, and
fill the insurer, plan year and plan type they state.

The reading links each new document to its company: our model's reading,
checked against the text, or the fixed patterns when no model answers
(plan_documents_processing.afind_company); the same model reading gives
the plan's insurer, plan year and plan type, each checked, which fill only
the ones the row has empty (afill_plan_facts). This does the same for
documents read before that, from their cleaned text. Lists what it would do
unless ``--apply``::

    python manage.py link_plan_sponsors
    python manage.py link_plan_sponsors --apply

An insurer copied from the appeal describes the denial, so the file's
reading settles it (plan_documents_processing.settled_insurer): kept when
the text gives it as the insurer, replaced by the one our model reads in the
file, dropped when the text never names it; one the text only mentions stays
unchecked and is looked at again on the next run. On a row that is not a plan (personal papers,
no plan words) it is dropped unread.

Only rows read and ready for review with no company yet, with one of
those facts empty, or with an insurer from the appeal still unchecked, are
looked at. A company the person typed gives way to
the one a reading finds, as in the sweep (plan_sponsors.link_sponsor); a
company staff set is never changed, and neither is a fact the person gave
or staff set or cleared. A file whose own text gives its reader the
statement of ERISA rights is read as an employer plan under ERISA, marked
as the file's own words (plan_documents_processing.may_read_erisa), where
the row has no plan type or only a guessed one; it is read before our
model's plan type, and counted on its own line. A file that names a private
employer and gives no plan type is taken as an employer plan under ERISA,
marked as a guess (plan_documents_processing.may_guess_erisa), and counted
on its own line; any later reading replaces a guess. A drug list, or coverage that is not through work
(PolicyDocument.through_work), is never linked to a company. Rows whose lookup did not finish
(company_lookup_failures: an error, or no model answered and the fixed
patterns found no company) are among them, and counted; the hourly sweep
also looks again at those, a few at a time.
Prints counts and company names only, never a document's text or the facts
read from it.
"""

import operator
from collections import Counter
from functools import reduce
from typing import Any

from asgiref.sync import async_to_sync
from django.core.management.base import BaseCommand
from django.db.models import F, Q

from fighthealthinsurance.models import PolicyDocument
from fighthealthinsurance.plan_documents_processing import (
    EMPTY_PLAN_FACTS,
    NO_INSURER,
    REPLACED,
    afill_plan_facts,
    afind_company,
    guess_erisa,
    lookup_finished,
    may_guess_erisa,
    may_read_erisa,
    not_plans_with_appeal_insurer,
    read_erisa_rights,
    settle_carried_insurer,
    ready_row,
)
from fighthealthinsurance.plan_sponsors import (
    SOURCE_PERSON,
    link_sponsor,
    match_sponsor,
    normalize_name,
)

#: How the counts name each plan fact.
_FACT_NAMES = {
    "insurer_name": "insurer",
    "plan_year": "plan year",
    "plan_category": "plan type",
}


class Command(BaseCommand):
    help = (
        "Link shared plan documents already read to the companies they name, "
        "and fill the insurer, plan year and plan type they state."
    )

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument(
            "--apply", action="store_true", help="Link and fill them (default: list)."
        )

    def handle(self, *args: Any, **options: Any) -> None:
        apply = options["apply"]
        unchecked = Q(insurer_name_source=PolicyDocument.INSURER_FROM_APPEAL)
        rows = PolicyDocument.objects.filter(
            Q(plan_sponsor__isnull=True)
            | unchecked
            | reduce(operator.or_, EMPTY_PLAN_FACTS.values()),
            source__in=PolicyDocument.SHARED_FILE_SOURCES,
            processing_status=PolicyDocument.PROCESSING_READY,
        )
        # Each company once, by the same matching the linking uses
        # (match_sponsor): by its EIN, then its name or another it goes by.
        found: Counter[tuple[str, str]] = Counter()
        names: dict[tuple[str, str], str] = {}
        sources: Counter[str] = Counter()
        facts: Counter[str] = Counter()
        carried: Counter[str] = Counter()
        looked = guessed = stated = 0
        failed_before = rows.filter(company_lookup_failures__gt=0).count()
        failed_now = 0
        # The ids first, then each text on its own: the model's reading
        # takes seconds a document, longer than a database cursor should
        # stay open, and the texts together can be large.
        for pk in list(rows.values_list("pk", flat=True)):
            row = (
                rows.filter(pk=pk)
                .values_list(
                    "cleaned_text",
                    "plan_sponsor_id",
                    "plan_sponsor_source",
                    "document_type",
                    "plan_category",
                    "plan_category_source",
                )
                .first()
            )
            if row is None:
                continue
            (
                text,
                company_id,
                company_source,
                document_type,
                category,
                category_source,
            ) = row
            looked += 1
            filled: list[str] = []
            settled = ""
            guess = states = False
            try:
                # The file's own words first: our model fills, and a guess
                # is made, only where the plan type is still empty.
                states = (
                    read_erisa_rights(pk, text)
                    if apply
                    else may_read_erisa(
                        document_type=document_type,
                        plan_category=category,
                        plan_category_source=category_source,
                        text=text,
                    )
                )
                # The stored text is the cleaned one, so it is both.
                reading = async_to_sync(afind_company)(text, text)
                # A row with no company, or one the person typed (link_sponsor).
                open_to_link = company_id is None or company_source == SOURCE_PERSON
                # A drug list, or coverage that is not through work, has none.
                # A plan type this reading fills is the model's, and that
                # alone never takes a row out (PolicyDocument.through_work).
                through_work = PolicyDocument.through_work(
                    document_type, category, category_source
                )
                sponsor = reading.sponsor if open_to_link and through_work else None
                linked = (
                    link_sponsor(pk, sponsor) if apply and sponsor is not None else None
                )
                settled = settle_carried_insurer(pk, reading, text, apply=apply)
                if apply:
                    filled = async_to_sync(afill_plan_facts)(pk, reading.facts)
                    # Only once a model has had its look at the plan type.
                    guess = reading.answered and guess_erisa(pk, text)
                else:
                    filled = [
                        field
                        for field, empty in EMPTY_PLAN_FACTS.items()
                        if getattr(reading.facts, field)
                        and not (states and field == "plan_category")
                        and ready_row(pk).filter(empty).exists()
                    ]
                    # With the company this run would link, or the one there.
                    if sponsor is not None:
                        # The company on the list it would link, as stored.
                        on_list = match_sponsor(sponsor)
                        named = (
                            on_list.name if on_list is not None else sponsor.name,
                            sponsor.source,
                        )
                    else:
                        named = (
                            PolicyDocument.objects.filter(pk=pk)
                            .values_list("plan_sponsor__name", "plan_sponsor_source")
                            .first()
                        ) or ("", "")
                    guess = (
                        reading.answered
                        and not states
                        and "plan_category" not in filled
                        and may_guess_erisa(
                            document_type=document_type,
                            plan_category=category,
                            plan_category_source=category_source,
                            company_name=named[0] or "",
                            company_source=named[1],
                            text=text,
                        )
                    )
                if settled == REPLACED:
                    # Counted with the carried ones, not as an empty one filled.
                    filled = [field for field in filled if field != "insurer_name"]
            except Exception as e:
                failure = type(e).__name__
            else:
                failure = "" if lookup_finished(reading) else "no model answered"
            # Counted even when the lookup did not finish: an answer whose
            # company failed can still give facts, and an insurer the text
            # never names is dropped without one.
            facts.update(filled)
            stated += bool(states)
            guessed += bool(guess)
            if settled:
                carried[settled] += 1
            if failure:
                # Counted like one in a reading; the next row goes on.
                failed_now += 1
                self.stderr.write(f"  a lookup did not finish: {failure}")
                if apply:
                    ready_row(pk).update(
                        company_lookup_failures=F("company_lookup_failures") + 1
                    )
                continue
            if apply:
                # This lookup finished, so earlier failures no longer stand.
                ready_row(pk).filter(company_lookup_failures__gt=0).update(
                    company_lookup_failures=0
                )
            if sponsor is None:
                continue
            if linked is not None:
                key, name = ("on the list", str(linked.pk)), linked.name
            else:
                company = match_sponsor(sponsor)
                if company is not None:
                    key, name = ("on the list", str(company.pk)), company.name
                elif sponsor.ein:
                    key, name = ("new", sponsor.ein), f"{sponsor.name} (new)"
                else:
                    key = ("new", normalize_name(sponsor.name))
                    name = f"{sponsor.name} (new)"
            sources[sponsor.source] += 1
            found[key] += 1
            names.setdefault(key, name)
        verb = "linked" if apply else "would be linked"
        self.stdout.write(
            f"{looked} document(s) looked at, {sum(found.values())} {verb} "
            f"to {len(found)} compan{'y' if len(found) == 1 else 'ies'}"
        )
        self.stdout.write(
            f"  {failed_before} of them had a company lookup fail before; "
            f"{failed_now} failed this time"
        )
        self.stdout.write(
            f"  {'filled' if apply else 'would be filled'}: "
            + ", ".join(
                f"{label} {facts[field]}" for field, label in _FACT_NAMES.items()
            )
        )
        not_plans = not_plans_with_appeal_insurer()
        dropped_unread = not_plans.update(**NO_INSURER) if apply else not_plans.count()
        self.stdout.write(
            f"  insurers copied from the appeal{'' if apply else ' would be'}: "
            f"kept {carried['kept']}, replaced by the file's {carried['replaced']}, "
            f"dropped {carried['dropped']}; dropped on rows that are not plans "
            f"{dropped_unread}"
        )
        self.stdout.write(
            f"  {'read' if apply else 'would be read'} as an employer plan "
            f"under ERISA, from the file's statement of ERISA rights: {stated}"
        )
        self.stdout.write(
            f"  {'guessed' if apply else 'would be guessed'} to be an employer "
            f"plan under ERISA, from the employer named: {guessed}"
        )
        if sources:
            self.stdout.write(
                "  found by: "
                + ", ".join(f"{s} {n}" for s, n in sorted(sources.items()))
            )
        for key, count in sorted(found.items(), key=lambda item: names[item[0]]):
            self.stdout.write(f"  {names[key]}: {count}")
