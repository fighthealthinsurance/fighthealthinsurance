"""Reference to the one-shot denied-item normalization actor (see
denied_items_normalize_actor.py)."""

from typing import Any, Tuple

import ray
from loguru import logger

from fighthealthinsurance.base_actor_ref import BaseActorRef, ray_cluster_available
from fighthealthinsurance.denied_items_normalize_actor import DeniedItemsNormalizeActor


class DeniedItemsNormalizeActorRef(BaseActorRef):
    actor_class = DeniedItemsNormalizeActor
    actor_name = "denied_items_normalize_actor"
    has_run_method = False

    def start(self) -> Tuple[Any, Any]:
        """Start a backfill on a new actor. Returns ``(actor, task)``.

        An actor from an earlier launch is killed first, since a detached
        actor keeps running the code it was created with. That is safe even
        mid-run: each write stands alone, and the new run redoes the rest.
        """
        existing = None
        if ray_cluster_available():
            try:
                # Not _existing_actor, which reads a failed lookup as "no such
                # actor": here that has to fail the launch.
                existing = ray.get_actor(self.actor_name, namespace="fhi")
            except ValueError:
                pass
        if existing is not None and not self._replace(
            existing, why="is from an earlier launch"
        ):
            # ``get`` would hand it back, and it would normalize by the rules
            # it was created with while this launch reported success.
            raise RuntimeError(f"Could not replace the earlier {self.actor_name}")
        self.invalidate()
        # ``BaseActorRef.get`` is a ``cached_property``; access without parens.
        actor = self.get
        task = actor.backfill.remote()
        logger.info(f"Started denied item normalization task: {task}")
        return (actor, task)


denied_items_normalize_actor_ref = DeniedItemsNormalizeActorRef()
