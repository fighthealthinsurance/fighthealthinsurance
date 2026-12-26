"""Rate how bullshit each denial is, offline, with our own models.

Rates the denials whose person let us keep their email (ml/denial_bullshit.py
says why only those), newest first, and skips any already rated by the present
rubric, so it can be stopped, rerun, or run in batches with ``--limit``. Never
runs on deploy. Rerun it now and then: kept emails are cleared once a case's
follow-ups end, and a denial has to be rated before then to be found.

Prints denial ids and scores, never what a letter or a model said.
"""

from typing import Any

from asgiref.sync import async_to_sync
from django.core.management.base import BaseCommand, CommandError

from fighthealthinsurance.ml import denial_bullshit
from fighthealthinsurance.models import DenialBullshitRating

# This many letters in a row with no answer means the models are down.
MAX_FAILURES_IN_A_ROW = 5


class Command(BaseCommand):
    help = "Rate how bullshit each contactable denial is, with internal models only"

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument(
            "--limit", type=int, default=None, help="Rate at most this many denials"
        )
        parser.add_argument(
            "--rescore",
            action="store_true",
            help="Rate every contactable denial again, not only the unrated ones",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Say how many denials would be rated, without calling a model",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        limit = options["limit"]
        if limit is not None and limit < 1:
            raise CommandError("--limit must be at least 1")
        denials = denial_bullshit.contactable_denials()
        # The ids first: a cursor must not stay open while models think.
        ids = list(denials.order_by("-pk").values_list("pk", flat=True))
        rated = dropped = failed = failed_in_a_row = 0
        for pk in ids:
            if limit is not None and rated + dropped + failed >= limit:
                break
            denial = (
                denials.filter(pk=pk)
                .only(
                    "denial_text",
                    "procedure",
                    "diagnosis",
                    "normalized_procedure",
                    "normalized_diagnosis",
                    "candidate_procedure",
                    "candidate_diagnosis",
                    "review_cleared",
                )
                .first()
            )
            if denial is None or not denial_bullshit.is_ratable(denial.denial_text):
                continue
            if not options["rescore"]:
                rating = DenialBullshitRating.objects.filter(denial_id=pk).first()
                if rating and denial_bullshit.is_current(rating, denial.denial_text):
                    continue
            if options["dry_run"]:
                rated += 1
                continue
            verdict = async_to_sync(denial_bullshit.rate)(
                denial.denial_text,
                denial_bullshit.named(denial, "procedure"),
                denial_bullshit.named(denial, "diagnosis"),
            )
            if verdict is None:
                failed += 1
                failed_in_a_row += 1
                self.stderr.write(f"denial {pk}: no model gave a usable answer")
                if failed_in_a_row >= MAX_FAILURES_IN_A_ROW:
                    raise CommandError(
                        f"Stopped: {failed_in_a_row} denials in a row got no "
                        f"answer, so the internal models look down. {rated} rated; "
                        "rerun to carry on."
                    )
                continue
            failed_in_a_row = 0
            if denial_bullshit.store(pk, denial.denial_text, verdict):
                rated += 1
                self.stdout.write(f"denial {pk}: {verdict.score}")
            else:
                dropped += 1
        if options["dry_run"]:
            self.stdout.write(f"Would rate {rated} denial(s)")
            return
        self.stdout.write(
            f"Rated {rated} denial(s); {failed} got no answer, {dropped} changed "
            "or went away while being read"
        )
        top = denial_bullshit.top_ratings(limit=1)
        if top:
            self.stdout.write(
                f"Most bullshit so far: denial {top[0].denial_id} ({top[0].score}/100)"
            )
