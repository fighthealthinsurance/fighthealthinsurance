"""Check every outside service the site uses, and keep USPSTF's data fresh.

Syncs the USPSTF recommendations when the last sync is about a week old, then
runs the live checks the staff Integrations page shows (integrations.py) and
logs a warning for each service that is missing or failing.

Daily as its own CronJob (k8s/refresh-integrations-cronjob.yaml), and the
manual entry point::

    python manage.py refresh_integrations

A service being down is reported, not a failure of this command.
"""

import asyncio
from typing import Any

from django.core.management.base import BaseCommand
from django.utils import timezone
from loguru import logger

from fighthealthinsurance import integrations
from fighthealthinsurance.uspstf_api import USPSTFClient, cache_status


class Command(BaseCommand):
    help = "Sync USPSTF data when due, and check every outside integration."

    def handle(self, *args: Any, **options: Any) -> None:
        last = cache_status().last_synced
        if last is None or timezone.now() - last > integrations.USPSTF_SYNC_EVERY:
            # Logs why when it fails.
            stored = asyncio.run(USPSTFClient().sync_recommendations())
            logger.info(f"refresh_integrations: stored {stored} USPSTF row(s)")
        integrations.run_live_checks()
        rows = integrations.integration_states()
        for row in integrations.needing_attention(rows):
            logger.warning(
                f"Integration {row['integration'].label} is {row['state']}: "
                f"{row['detail']}"
            )
        self.stdout.write(
            ", ".join(f"{n} {state}" for state, n in integrations.summary(rows).items())
        )
