"""Fill in the outcome columns 0288 added, from the answers already stored.

Kept apart from 0288 and not atomic: on PostgreSQL, 0288's AddFields hold
ACCESS EXCLUSIVE locks on denial, followup and appeal until their transaction
ends, and this backfill must not run inside it. Here each statement or batch
commits on its own, so no lock is held for long and a failed run can simply
be run again: every step reads the stored answers, never its own output.
"""

import datetime

from django.db import migrations, models, transaction
from django.db.models import Case, Value, When

#: Denials replayed in one transaction: no lock is held for long.
BATCH = 500

# Frozen copies of models._FOLLOWUP_ANSWER_OUTCOMES and models._OUTCOME_RANK:
# a migration must not change when the live mapping does.
ANSWER_OUTCOMES = {
    "Yes": "won",
    "Partial": "partial",
    "No": "lost",
    "Do not know yet": "pending",
    "No Appeal Sent": "not_sent",
    "Do not wish to disclose": "undisclosed",
    "Other": "other",
}
RANK = {
    "won": 3,
    "partial": 3,
    "lost": 3,
    "not_sent": 2,
    "pending": 1,
    "undisclosed": 1,
    "other": 1,
}


def _outcome(answer):
    """A follow-up form answer as an outcome, as
    AppealOutcome.from_followup_answer reads it."""
    if not answer or not answer.strip():
        return None
    return ANSWER_OUTCOMES.get(answer.strip(), "other")


def _answer_to_outcome(field):
    """``_outcome`` as an SQL expression over ``field``, for rows with an
    answer (callers exclude nulls)."""
    return Case(
        *[
            When(**{field: answer}, then=Value(o))
            for answer, o in ANSWER_OUTCOMES.items()
        ],
        When(**{field: ""}, then=Value(None)),
        default=Value("other"),
        output_field=models.CharField(),
    )


def backfill(apps, schema_editor):
    FollowUp = apps.get_model("fighthealthinsurance", "FollowUp")
    Denial = apps.get_model("fighthealthinsurance", "Denial")

    # Denials with an answer, as each was last stored. One statement, so the
    # large denial table is scanned once rather than once per answer. Rows
    # the new code has already given an outcome are left to it.
    Denial.objects.filter(appeal_outcome__isnull=True).exclude(
        appeal_result__isnull=True
    ).update(appeal_outcome=_answer_to_outcome("appeal_result"))

    # Denial.appeal_result used to keep the LAST reply, so "do not know yet"
    # at 90 days erased a win reported at 30. Replay each denial's replies in
    # order under the rule that now applies (AppealOutcome.supersedes) and
    # keep the most definite, with its answer and the day it came. The same
    # outcome reported again keeps its first day, as Denial.record_outcome
    # does, so a letter picked in between is not taken for the one it is
    # about. Each batch locks its denials and reads their replies under the
    # lock, so a reply stored while this runs is replayed with the rest, and a
    # reply the new code stores after its batch sees the replayed outcome.
    #
    # An outcome with appeal_outcome_at set was written by the new code (or
    # by an earlier run of this replay), which already weighed the replies
    # before it: a professional's record, or a correction. The replay takes
    # its place only with a strictly more definite answer, which is a win the
    # old code overwrote before the new code first read the denial. One
    # without it came from the stored answer above, and the replay replaces
    # it.
    denial_ids = sorted(
        set(
            FollowUp.objects.exclude(appeal_result__isnull=True)
            .exclude(appeal_result="")
            .values_list("denial_id_id", flat=True)
        )
    )
    for at in range(0, len(denial_ids), BATCH):
        batch = denial_ids[at : at + BATCH]
        with transaction.atomic():
            locked = {
                pk: (outcome, outcome_at)
                for pk, outcome, outcome_at in Denial.objects.select_for_update()
                .filter(pk__in=batch)
                .values_list("pk", "appeal_outcome", "appeal_outcome_at")
            }
            best: dict = {}
            replies = (
                FollowUp.objects.filter(denial_id_id__in=batch)
                .order_by("response_date", "followup_result_id")
                .values_list("denial_id_id", "appeal_result", "response_date")
            )
            for denial_id, answer, day in replies:
                outcome = _outcome(answer)
                if outcome is None:
                    continue
                kept = best.get(denial_id)
                if kept is None or RANK[outcome] >= RANK[kept[0]]:
                    if kept is not None and kept[0] == outcome:
                        day = kept[2]
                    best[denial_id] = (outcome, answer, day)
            for denial_id, (outcome, answer, day) in best.items():
                if denial_id not in locked:
                    continue
                stored, stored_at = locked[denial_id]
                if stored_at is not None and RANK[outcome] <= RANK.get(stored or "", 0):
                    continue
                reported_at = (
                    datetime.datetime.combine(
                        day, datetime.time.min, tzinfo=datetime.timezone.utc
                    )
                    if day
                    else None
                )
                Denial.objects.filter(pk=denial_id).update(
                    appeal_outcome=outcome,
                    appeal_result=answer,
                    appeal_outcome_at=reported_at,
                )

    # Each reply as given; last, so replies stored while this ran are read.
    FollowUp.objects.filter(appeal_outcome__isnull=True).exclude(
        appeal_result__isnull=True
    ).update(appeal_outcome=_answer_to_outcome("appeal_result"))


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ("fighthealthinsurance", "0288_appeal_outcome"),
    ]

    operations = [
        migrations.RunPython(backfill, migrations.RunPython.noop),
    ]
