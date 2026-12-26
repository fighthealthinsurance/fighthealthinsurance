"""Run migration 0289's outcome backfill again.

During a rollout the migration finishes while old pods are still serving, so
a follow-up reply one of them stores after it has its answer but no
``appeal_outcome``, and the Appeal Outcomes page would not count it. Run this
once the old pods are gone. Running it again does no harm, except that a win
or loss staff changed by hand to a less definite answer comes back.
"""

import importlib
from typing import Any

from django.apps import apps
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Fill in appeal outcomes for answers stored by old pods in a rollout."

    def handle(self, *args: Any, **options: Any) -> None:
        importlib.import_module(
            "fighthealthinsurance.migrations.0289_backfill_appeal_outcome"
        ).backfill(apps, None)
        self.stdout.write("Outcomes filled in from the stored answers.")
