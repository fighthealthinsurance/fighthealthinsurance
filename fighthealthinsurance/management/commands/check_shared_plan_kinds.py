"""Label shared plan documents already read with the kind of coverage their
first page plainly gives (plan_coverage_kind), as new readings now are.

A drug list, a Medicare Advantage plan, a federal employee plan and an
individual policy were all read as plans through work and left waiting for
a company. This judges each ready row's stored, cleaned text. It counts
them unless ``--apply``, and it never prints a row's text::

    python manage.py check_shared_plan_kinds
    python manage.py check_shared_plan_kinds --apply

Only a document type nobody chose and a plan type nobody gave, or only
our model read, are filled (plan_documents_processing.kind_changes). A row
whose plan type the person gave or staff set or cleared is left alone, and
so is one whose document type staff changed in the admin before such a
change was marked as theirs: it is counted as skipped. The text is kept and
nothing else on the row changes; a company already linked stays on the row
for staff, and is no longer counted toward the goal
(PolicyDocument.through_work).
"""

from collections import Counter
from typing import Any

from django.core.management.base import BaseCommand

from fighthealthinsurance.models import PolicyDocument
from fighthealthinsurance.plan_coverage_kind import coverage_kind
from fighthealthinsurance.plan_documents_processing import (
    STAFF_CHANGED_TYPE,
    kind_changes,
    kind_left_alone,
    label_kind,
)


class Command(BaseCommand):
    help = "Label shared plan documents already read with their kind of coverage."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument(
            "--apply", action="store_true", help="Change the rows (default: count)."
        )

    def handle(self, *args: Any, **options: Any) -> None:
        rows = PolicyDocument.objects.filter(
            source__in=PolicyDocument.SHARED_FILE_SOURCES,
            processing_status=PolicyDocument.PROCESSING_READY,
        ).only(
            "pk",
            "cleaned_text",
            "document_type",
            "document_type_source",
            "plan_category",
            "plan_category_source",
            "plan_sponsor_id",
        )
        labels = dict(PolicyDocument.KIND_GROUP_LABELS)
        found: Counter[str] = Counter()
        with_company = looked = staff_typed = 0
        # One row at a time: a reading can run to millions of characters.
        for row in rows.iterator(chunk_size=50):
            looked += 1
            kind = coverage_kind(row.cleaned_text or "")
            if (kind.document_type or kind.plan_category) and kind_left_alone(
                row
            ) == STAFF_CHANGED_TYPE:
                staff_typed += 1
                continue
            changes = kind_changes(row, kind)
            if options["apply"] and changes:
                changes = label_kind(row.pk, kind)
            if not changes:
                continue
            group = PolicyDocument.kind_group(
                changes.get("document_type", row.document_type),
                changes.get("plan_category", row.plan_category),
                changes.get("plan_category_source", row.plan_category_source),
            )
            found[group] += 1
            with_company += row.plan_sponsor_id is not None
        verb = "labelled" if options["apply"] else "would be labelled"
        self.stdout.write(
            f"{looked} shared file(s) read as ready looked at, "
            f"{sum(found.values())} {verb}"
        )
        for group, label in PolicyDocument.KIND_GROUP_LABELS:
            if group != "through_work":
                self.stdout.write(f"  {labels[group]}: {found[group]}")
        self.stdout.write(
            f"  {with_company} of them have a company linked: it stays on the "
            "row and is no longer counted toward the goal"
        )
        self.stdout.write(
            f"  {staff_typed} skipped: staff changed their document type in "
            "the admin"
        )
