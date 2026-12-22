"""Fit the staff word model (ml/appeal_word_model.py) and store its results
for the Appeal Outcomes page. Reads stored word counts; calls no model.

Prints counts and scores only, never a word: the log outlives the page.
"""

from typing import Any

from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Fit the word model on stored letters and store how well it does."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Print the results without storing them.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        from fighthealthinsurance.ml import appeal_word_model
        from fighthealthinsurance.models import AppealWordModelRun

        results = appeal_word_model.evaluate()
        if options["dry_run"]:
            self.stdout.write("Dry run: nothing stored.")
        else:
            run = AppealWordModelRun.objects.create(results=results)
            self.stdout.write(f"Stored word model run {run.pk}.")
        for target, result in results.items():
            self.stdout.write(f"{target}:")
            for name in ("letters", "wins", "losses", "choices", "people"):
                if name in result:
                    self.stdout.write(f"  {name}: {result[name]}")
            if not result["enough"]:
                self.stdout.write("  not enough data to score")
                continue
            for name, value in result["baselines"].items():
                self.stdout.write(f"  baseline, {name}: {value:.3f}")
            for name, bag in result["bags"].items():
                self.stdout.write(
                    f"  {name} words: {bag['accuracy']:.3f} "
                    f"({bag['low']:.3f} to {bag['high']:.3f}), beats baselines: "
                    f"{'yes' if bag['beats_baselines'] else 'no'}"
                )
