"""Link denials and shared plan documents to the InsuranceCompany their
insurer name means, and queue the names we can't match for staff.

Dry run by default::

    python manage.py normalize_insurance_companies
    python manage.py normalize_insurance_companies --apply

Runs daily with ``--apply`` (k8s/normalize-insurance-companies-cronjob.yaml).
Staff decide the queued names at /timbit/help/insurance_companies. What is
matched, and what is left alone, is in insurance_company_names. Prints counts
and our own company names only, never a name a person typed.
"""

from typing import Any

from django.core.management.base import BaseCommand

from fighthealthinsurance.insurance_company_names import normalize


class Command(BaseCommand):
    help = (
        "Link rows to the insurance company their insurer name means and queue "
        "unmatched names for staff (dry run by default; --apply to write)."
    )

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument(
            "--apply", action="store_true", help="Write the changes (default: report)."
        )

    def handle(self, *args: Any, **options: Any) -> None:
        apply = options["apply"]
        result = normalize(apply=apply)
        self.stdout.write(
            f"{result.linked_rows} row(s) {'linked' if apply else 'would be linked'} "
            f"to {len(result.companies)} company(ies), "
            f"from {result.linked_names} spelling(s)"
        )
        for name, count in result.companies.most_common():
            self.stdout.write(f"  {count:>6}  {name}")
        self.stdout.write(
            f"{result.waiting_names} name(s) on {result.waiting_rows} row(s) need "
            f"staff, {result.new_names} of them new"
        )
        self.stdout.write(
            f"{result.shared_brand_rows} row(s) say only Blue Cross Blue Shield, "
            "which names no one company; left alone"
        )
        if not apply:
            self.stdout.write("Dry run: nothing was written. Pass --apply to write.")
