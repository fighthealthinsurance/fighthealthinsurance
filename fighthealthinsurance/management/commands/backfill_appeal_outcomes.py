"""Run migration 0289's outcome backfill again.

During a rollout the migration finishes while old pods are still serving, so
a follow-up reply one of them stores after it has its answer but no
``appeal_outcome``, and the Appeal Outcomes page would not count it. Run this
once the old pods are gone. It is safe to run at any time and more than once:
an outcome the current code stored gives way only to a more definite answer.
"""

import importlib
from typing import Any

from django.apps import apps
from django.core.management.base import BaseCommand

from fighthealthinsurance.models import Denial, FollowUp


def _missing() -> int:
    """Stored answers with no outcome, on denials and on replies."""
    return sum(
        model.objects.filter(appeal_outcome__isnull=True)
        .exclude(appeal_result__isnull=True)
        .exclude(appeal_result="")
        .count()
        for model in (Denial, FollowUp)
    )


class Command(BaseCommand):
    help = "Fill in appeal outcomes for answers stored by old pods in a rollout."

    def handle(self, *args: Any, **options: Any) -> None:
        before = _missing()
        importlib.import_module(
            "fighthealthinsurance.migrations.0289_backfill_appeal_outcome"
        ).backfill(apps, None)
        self.stdout.write(
            f"{before} stored answers had no outcome; {_missing()} still have none."
        )
