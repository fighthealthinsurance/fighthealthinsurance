"""Normalized copies of what was denied, so different spellings group together.

People and models write the same procedure many ways ("MRI Scan.", "mri
scan - not medically necessary"). This fills ``Denial.normalized_procedure``,
``Denial.normalized_diagnosis`` and ``OngoingChat.normalized_denied_item``
with one comparison key for each, the same key condition_rankings.py uses. The
original columns are never changed: letters quote them.

Everything here is local string work. No model or outside service sees the
text, and only counts are logged.

``backfill`` reads every row and writes only those whose stored value differs,
so it can be run again at any time: a second run picks up rows added or edited
since, and a change to the rules. It runs on ``DeniedItemsNormalizeActor``,
started by ``manage.py normalize_denied_items``.
"""

from typing import Any, Dict, Optional, Tuple, Type

from django.db.models import Model
from loguru import logger

from fighthealthinsurance.condition_rankings import is_non_answer, normalize_term
from fighthealthinsurance.ml.bad_output_utils import strip_boilerplate_service
from fighthealthinsurance.models import Denial, OngoingChat

BATCH_SIZE = 500

# model -> ((source column, normalized column), ...)
TARGETS: Tuple[Tuple[Type[Model], Tuple[Tuple[str, str], ...]], ...] = (
    (
        Denial,
        (
            ("procedure", "normalized_procedure"),
            ("diagnosis", "normalized_diagnosis"),
        ),
    ),
    (OngoingChat, (("denied_item", "normalized_denied_item"),)),
)


def normalize_denied_text(raw: Optional[str]) -> Optional[str]:
    """``raw`` as a comparison key, or None when it names nothing (empty, only
    denial-letter boilerplate, or a non-answer such as "unknown")."""
    term = normalize_term(raw)
    if term is not None:
        # Two characters are enough: "PT", "OT" and "CT" are procedures.
        term = normalize_term(strip_boilerplate_service(term, min_length=2))
    if term is None or is_non_answer(term):
        return None
    return term


def _stored_key(model: Type[Model], column: str, raw: Optional[str]) -> Optional[str]:
    """What the backfill stores in ``column`` for ``raw``."""
    key = normalize_denied_text(raw)
    # Lower-casing can lengthen a string.
    width = getattr(model._meta.get_field(column), "max_length", None)
    return key[:width] if key is not None else None


def normalized_or_typed(
    typed: Optional[str],
    normalized: Optional[str],
    candidate: Optional[str] = None,
    cleared: bool = False,
) -> Optional[str]:
    """What to group or describe a denial's procedure or diagnosis by: the
    normalized copy, else (a row the backfill hasn't reached, a non-answer, or
    text edited since the copy was made) the text itself. A row with no text has
    what extraction read (``candidate``), unless the person ``cleared`` the
    field."""
    if typed:
        if normalized and normalized == _stored_key(
            Denial, "normalized_procedure", typed  # The diagnosis is as wide.
        ):
            return normalized
        return typed
    return None if cleared else candidate


def _backfill_model(
    model: Type[Model], columns: Tuple[Tuple[str, str], ...], batch_size: int
) -> Dict[str, int]:
    sources = [source for source, _ in columns]
    targets = [target for _, target in columns]
    rows = model._default_manager.order_by("pk").values("pk", *sources, *targets)
    scanned = updated = 0
    last_pk: Any = None
    while True:
        page = rows if last_pk is None else rows.filter(pk__gt=last_pk)
        batch = list(page[:batch_size])
        if not batch:
            break
        last_pk = batch[-1]["pk"]
        scanned += len(batch)
        for row in batch:
            changes = {}
            for source, target in columns:
                value = _stored_key(model, target, row[source])
                if value != row[target]:
                    changes[target] = value
            if changes:
                # Only while the row still holds the text this was made from:
                # a row edited meanwhile is left for the next run.
                updated += model._default_manager.filter(
                    pk=row["pk"], **{source: row[source] for source in sources}
                ).update(**changes)
    return {"scanned": scanned, "updated": updated}


def backfill(batch_size: int = BATCH_SIZE) -> Dict[str, Dict[str, int]]:
    """Bring every normalized column up to date. Returns, per model, how many
    rows were read and how many were written."""
    result = {}
    for model, columns in TARGETS:
        result[model.__name__] = _backfill_model(model, columns, batch_size)
        logger.info(
            f"Denied item normalization, {model.__name__}: {result[model.__name__]}"
        )
    return result
