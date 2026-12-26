"""One-shot Ray actor for the denied-item normalization backfill (see
denied_item_normalization.py)."""

import os
from typing import Any

import ray

# loguru is imported inside the methods, not at module scope: Ray pickles the
# class by value, and a logger's sinks do not pickle
# (tests/parallel/test_actor_classes_survive_pickling.py).


# No restarts: a run cut short is picked up by the next deploy's launch.
@ray.remote(max_restarts=0, max_task_retries=0)
class DeniedItemsNormalizeActor:
    def __init__(self) -> None:
        os.environ.setdefault("DJANGO_SETTINGS_MODULE", "fighthealthinsurance.settings")
        from configurations.wsgi import get_wsgi_application

        get_wsgi_application()

    def backfill(self) -> Any:
        """Run the backfill once and return its counts."""
        from django.db import connections

        from fighthealthinsurance.denied_item_normalization import backfill

        try:
            return backfill()
        finally:
            # The actor stays up, idle, until the next launch replaces it; it
            # must not hold a database connection all that time.
            connections.close_all()
