"""Word counts of the letters people were offered, split by whether the case
already used the word, kept for the word model (ml/appeal_word_model.py).

A letter's words fall in two bags against the input it was written from (the
denial letter, the health history, the questions and answers, and the
procedure, diagnosis and insurer):

- matching words, which the input used too: the letter addressing this case;
- new words, which it did not: what the letter brought, evidence we looked up
  included, since the person never gave us that.

All of a letter's words are the two together, so only the two are stored.
They are stored at the pick because the case can be edited afterwards.

The counts are patient-derived and can hold a name or another rare word, so
rows go with their case (they cascade from the pick) and nothing shows a word
fewer than appeal_word_model.MIN_PEOPLE different people's letters used.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any, Dict, List, Optional, Tuple

from loguru import logger

from fighthealthinsurance.document_grep import MIN_TERM_LENGTH, STOPWORDS, WORD_RE

# Raise when words() changes what it returns: the model reads rows of the
# current version only, so two ways of counting are never fitted together.
TOKENIZER_VERSION = 1

# Longer "words" are run-together text or codes.
_MAX_WORD_LENGTH = 40

# Links, addresses, and a draft's unfilled blanks: "[Your Name]",
# "{claim_id}", "{{SCSID}}", "$DATE". A blank is filled in on the copy the
# person sends and not in the stored draft, so its words say which of the two
# a text is, not how it reads. An address is looked for only from the start of
# its token: from every character, a long unbroken string takes minutes.
_NOT_WORDS = re.compile(
    r"https?://\S+|(?<!\S)\S+@\S+|\[[^\[\]\n]{1,120}\]|\{\{?[^{}\n]{1,120}\}\}?|\$[A-Za-z_]\w*"
)


def words(text: Optional[str]) -> Counter[str]:
    """How often each word occurs: lowercased, without stopwords, blanks,
    links and anything holding a digit (dates, claim numbers, codes)."""
    counts: Counter[str] = Counter()
    cleaned = _NOT_WORDS.sub(" ", (text or "").replace("\u2019", "'")).lower()
    for word in WORD_RE.findall(cleaned):
        word = word.removesuffix("'s")
        if (
            MIN_TERM_LENGTH <= len(word) <= _MAX_WORD_LENGTH
            and word not in STOPWORDS
            and not any(c.isdigit() for c in word)
        ):
            counts[word] += 1
    return counts


def input_text(denial: Any) -> str:
    """What the person gave us for this case."""
    from fighthealthinsurance.denial_context import load_qa

    parts: List[Optional[str]] = [
        denial.denial_text,
        denial.health_history,
        denial.procedure,
        denial.diagnosis,
        denial.insurance_company,
    ]
    for question, answer in load_qa(denial).items():
        parts += [question, answer]
    return "\n".join(p for p in parts if p)


def split_words(
    letter: Optional[str], input_words: Counter[str]
) -> Tuple[Dict[str, int], Dict[str, int]]:
    """The letter's (new, matching) word counts against the input's words."""
    new: Dict[str, int] = {}
    matching: Dict[str, int] = {}
    for word, count in words(letter).items():
        (matching if word in input_words else new)[word] = count
    return new, matching


def record_pick(
    pick_id: int, picked_draft_id: Optional[int] = None, backfilled: bool = False
) -> int:
    """Store the word counts for one pick: the text the person sent and, when
    the page reported what was on screen and the picked draft was on it, each
    draft shown. Returns how many rows were stored.

    The picked draft is counted as it was generated. The chosen copy has the
    case's names filled in and the person's edits, so comparing that with the
    other drafts would tell the model which one won.

    Nothing is stored for a professional's, a test account's or an excluded
    case (condition_rankings.eligible_denials), nor for a pick already
    recorded.
    """
    from django.db import transaction

    from fighthealthinsurance.condition_rankings import eligible_denials
    from fighthealthinsurance.models import AppealWordCounts, ProposedAppeal

    pick = (
        ProposedAppeal.objects.select_related("for_denial")
        .filter(pk=pick_id, chosen=True, professional_pick=False)
        .first()
    )
    if (
        pick is None
        or pick.for_denial is None
        or not eligible_denials().filter(pk=pick.for_denial.pk).exists()
        or AppealWordCounts.objects.filter(pick=pick).exists()
    ):
        return 0
    input_words = words(input_text(pick.for_denial))

    def row(
        role: str,
        text: Optional[str],
        proposal_id: Optional[int] = None,
        position: Optional[int] = None,
    ) -> AppealWordCounts:
        new, matching = split_words(text, input_words)
        return AppealWordCounts(
            pick=pick,
            role=role,
            proposal_id=proposal_id,
            position=position,
            new_words=new,
            matching_words=matching,
            tokenizer_version=TOKENIZER_VERSION,
            backfilled=backfilled,
        )

    rows = [row(AppealWordCounts.Role.SENT, pick.appeal_text)]
    shown = pick.presented_ids if isinstance(pick.presented_ids, list) else []
    drafts = dict(
        ProposedAppeal.objects.filter(
            for_denial=pick.for_denial, pk__in=shown, chosen=False
        ).values_list("pk", "appeal_text")
    )
    # A page replaying an earlier pick shows its filled-in copy, which is not
    # a draft: with one on screen there is no fair comparison to store.
    if picked_draft_id in drafts and len(drafts) == len(shown) > 1:
        for position, draft_id in enumerate(shown):
            role = (
                AppealWordCounts.Role.PICKED
                if draft_id == picked_draft_id
                else AppealWordCounts.Role.PASSED_OVER
            )
            rows.append(row(role, drafts[draft_id], draft_id, position))
    with transaction.atomic():
        AppealWordCounts.objects.bulk_create(rows)
    return len(rows)


def record_pick_safely(pick_id: int, picked_draft_id: Optional[int] = None) -> None:
    """record_pick for the pick itself: a failure is logged, never raised, so
    it cannot cost the person their letter."""
    try:
        record_pick(pick_id, picked_draft_id)
    except Exception:
        logger.opt(exception=True).warning(
            f"Could not store word counts for pick {pick_id}; the pick is unaffected"
        )


def find_picked_draft(pick: Any) -> Optional[int]:
    """The draft a past pick was made from, or None when that is not certain.

    A pick copies its draft's model, prompt version and the rest but not its
    id, so this is the one draft on screen that shares them all. When several
    do, or no model was recorded to compare, it is the one whose text, with or
    without the case's values filled in, is the pick's.
    """
    from fighthealthinsurance.common_view_logic import (
        _same_but_the_date_line,
        substitute_appeal_fields,
    )
    from fighthealthinsurance.models import ProposedAppeal

    if not isinstance(pick.presented_ids, list) or not pick.presented_ids:
        return None
    alike = list(
        ProposedAppeal.objects.filter(
            for_denial_id=pick.for_denial_id, pk__in=pick.presented_ids, chosen=False
        )
    )
    if pick.model_name:
        copied = ("model_name", "synthesized", "context_level", "prompt_version")
        alike = [
            draft
            for draft in alike
            if all(getattr(draft, f) == getattr(pick, f) for f in copied)
        ]
    if len(alike) > 1 or not pick.model_name:
        # Blanks are filled in with today's date, not the pick's.
        alike = [
            draft
            for draft in alike
            if any(
                _same_but_the_date_line(text, pick.appeal_text or "")
                for text in (
                    draft.appeal_text or "",
                    substitute_appeal_fields(pick.for_denial, draft.appeal_text or ""),
                )
            )
        ]
    return alike[0].pk if len(alike) == 1 else None
