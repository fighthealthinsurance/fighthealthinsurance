"""Start the denied-item normalization backfill (denied_item_normalization.py).

By default on the Ray cluster as the one-shot ``DeniedItemsNormalizeActor``,
non-blocking; ``--inline`` runs it in this process instead.
"""

import time
from typing import Any

from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.db.migrations.executor import MigrationExecutor


def migrations_pending() -> bool:
    executor = MigrationExecutor(connection)
    return bool(executor.migration_plan(executor.loader.graph.leaf_nodes()))


class Command(BaseCommand):
    help = (
        "Fill in the normalized procedure, diagnosis and denied item columns "
        "(as a Ray actor, non-blocking; --inline to run here)"
    )

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument(
            "--inline",
            action="store_true",
            help="Run in this process rather than as a Ray actor",
        )
        parser.add_argument(
            "--wait",
            type=int,
            default=60,
            help="Seconds to wait for the actor before leaving it to run in the background",
        )

        parser.add_argument(
            "--migration-wait",
            type=int,
            default=600,
            help=(
                "Seconds to wait for pending migrations: a deploy starts its "
                "migration job and this one together"
            ),
        )

    def _wait_for_migrations(self, seconds: int) -> None:
        deadline = time.monotonic() + seconds
        while migrations_pending():
            if time.monotonic() >= deadline:
                raise CommandError(
                    "Migrations are still pending; not starting the denied "
                    "item normalization"
                )
            self.stdout.write("Waiting for pending migrations")
            time.sleep(10)

    def handle(self, *args: Any, **options: Any) -> None:
        if options["inline"]:
            from fighthealthinsurance.denied_item_normalization import backfill

            self.stdout.write(f"Denied item normalization: {backfill()}")
            return

        import ray

        from fighthealthinsurance.denied_items_normalize_actor_ref import (
            denied_items_normalize_actor_ref,
        )

        if not ray.is_initialized():
            try:
                # "auto" attaches to a cluster and never starts a local one.
                ray.init(address="auto", ignore_reinit_error=True)
            except Exception as e:
                raise CommandError(f"Failed to connect to Ray cluster: {e}") from e

        self._wait_for_migrations(options["migration_wait"])
        _actor, task = denied_items_normalize_actor_ref.start()
        ready, _pending = ray.wait([task], timeout=options["wait"])
        if not ready:
            self.stdout.write(
                f"Denied item normalization still running after {options['wait']}s; "
                "continuing in the background"
            )
            return
        try:
            result = ray.get(task)
        except Exception as e:
            raise CommandError(f"Denied item normalization failed: {e}") from e
        self.stdout.write(self.style.SUCCESS(f"Denied item normalization: {result}"))
