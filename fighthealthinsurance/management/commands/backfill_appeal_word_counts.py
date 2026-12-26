"""Store word counts (ml/appeal_words.py) for picks made before they were
kept. Prints counts only, never a word.

The case is read as it stands now, which for one edited since the pick is not
what the letter was written from, so the rows are marked ``backfilled``. Safe
to stop and rerun: a pick that has its counts is skipped.
"""

from collections import Counter
from typing import Any

from django.core.management.base import BaseCommand

from loguru import logger


class Command(BaseCommand):
    help = "Store word counts for letters picked before they were recorded."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Count the picks that would be read, and store nothing.",
        )
        parser.add_argument(
            "--limit", type=int, default=None, help="Read at most this many picks."
        )

    def handle(self, *args: Any, **options: Any) -> None:
        from fighthealthinsurance.condition_rankings import eligible_denials
        from fighthealthinsurance.ml import appeal_words
        from fighthealthinsurance.models import AppealOutcome, ProposedAppeal

        picks = ProposedAppeal.objects.filter(
            chosen=True,
            professional_pick=False,
            for_denial__in=eligible_denials(),
            word_counts__isnull=True,
        )
        if options["dry_run"]:
            decided = picks.filter(
                for_denial__appeal_outcome__in=AppealOutcome.decided()
            )
            self.stdout.write("Dry run: nothing stored.")
            self.stdout.write(f"  picks without word counts: {picks.count()}")
            self.stdout.write(f"  of those, on a decided case: {decided.count()}")
            self.stdout.write(
                "  of all, reporting what was on screen: "
                f"{picks.exclude(presented_ids__isnull=True).count()}"
            )
            return
        done: Counter = Counter()
        # The ids are few and small; the letters are read one pick at a time.
        for pk in list(picks.order_by("-pk").values_list("pk", flat=True))[
            : options["limit"]
        ]:
            try:
                pick = (
                    ProposedAppeal.objects.select_related("for_denial")
                    .filter(pk=pk)
                    .first()
                )
                if pick is None:
                    continue
                stored = appeal_words.record_pick(
                    pk, appeal_words.find_picked_draft(pick), backfilled=True
                )
            except Exception as e:
                # The type only: a database error's text can quote the row.
                logger.warning(f"Word counts for pick {pk}: {type(e).__name__}")
                done["failed"] += 1
                continue
            done["stored" if stored else "skipped"] += 1
            done["with the drafts passed over"] += stored > 1
        self.stdout.write("Word counts backfill:")
        for name in ("stored", "with the drafts passed over", "skipped", "failed"):
            self.stdout.write(f"  {name}: {done[name]}")
