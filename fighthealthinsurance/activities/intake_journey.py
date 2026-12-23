"""Temporal activities for the intake journey's bookkeeping.

Asyncio activities like the appeal-journey's: short, opaque identifiers
only, sanitized errors. No heartbeats needed -- both are seconds-long.
"""

from loguru import logger

from temporalio import activity
from temporalio.exceptions import ApplicationError

from fighthealthinsurance import intake_journey_core
from fighthealthinsurance.activities.appeal_journey import _aclose_old_connections

# Registered alongside the intake bookkeeping activities: the intake
# workflow calls it during post-collision reconciliation (the activity
# itself lives with the appeal-journey activities it belongs to).
from fighthealthinsurance.activities.appeal_journey import (  # noqa: F401
    check_generation_postcondition,
)
from fighthealthinsurance.utils import describe_error_for_logging


@activity.defn
async def send_abandonment_nudge(hashed_email: str, denial_uuid: str) -> bool:
    await _aclose_old_connections()
    try:
        return await intake_journey_core.send_abandonment_nudge(
            hashed_email, denial_uuid
        )
    except Exception as e:
        logger.opt(exception=True).error(
            f"Intake nudge failed for denial {denial_uuid}: "
            f"{describe_error_for_logging(e)}"
        )
        raise ApplicationError(f"nudge failed for denial {denial_uuid}") from None


@activity.defn
async def close_incomplete_journey(hashed_email: str, denial_uuid: str) -> bool:
    await _aclose_old_connections()
    try:
        return await intake_journey_core.close_incomplete_journey(
            hashed_email, denial_uuid
        )
    except Exception:
        logger.opt(exception=True).error(
            f"Intake close failed for denial {denial_uuid}"
        )
        raise ApplicationError(f"close failed for denial {denial_uuid}") from None
