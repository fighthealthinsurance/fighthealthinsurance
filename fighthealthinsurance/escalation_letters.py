"""
Which escalation letters a person wants, what each may say, and their approval.

``escalation_addresses`` works out who could get a letter. This module holds
the person's side of it, stored on each letter's ``RegulatorEscalation`` row:

- whether they want the letter at all (an employer's is never written unless
  they tick it);
- what it may share. Anything they did not allow is left out of the prompt,
  so the model never sees it (generate_regulator_letter);
- their approval of the exact text and destination. Changing either ends it
  (RegulatorEscalation.is_approved).
"""

import datetime
import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any, Iterable, List, Mapping, Optional

from django.utils import timezone

from fighthealthinsurance import escalation_addresses
from fighthealthinsurance.denial_history_consent import history_may_be_used
from fighthealthinsurance.escalation_addresses import (
    RECIPIENT_DOCTOR,
    RECIPIENT_DOI,
    RECIPIENT_DOL_EBSA,
    RECIPIENT_EMPLOYER,
    RECIPIENT_MEDICAL_DIRECTOR,
    EscalationRecipient,
)
from fighthealthinsurance.models import Denial, RegulatorEscalation

SHARE_CARE = "care"
SHARE_DENIAL_LETTER = "denial_letter"
SHARE_ANSWERS = "answers"
SHARE_HEALTH_HISTORY = "health_history"

SHARE_LABELS = {
    SHARE_CARE: "Your treatment and diagnosis",
    SHARE_DENIAL_LETTER: (
        "What your denial letter says, including your treatment and diagnosis"
    ),
    SHARE_ANSWERS: "Your answers to our questions",
    SHARE_HEALTH_HISTORY: "Your health history",
}


@dataclass(frozen=True)
class SharePolicy:
    """What a kind of recipient may be told: ``allowed`` is all a person can
    tick, ``default`` is what starts ticked."""

    allowed: tuple[str, ...]
    default: tuple[str, ...]


_ABOUT_THE_DENIAL = (SHARE_CARE, SHARE_DENIAL_LETTER)
_NOTHING_MEDICAL = SharePolicy(allowed=(SHARE_CARE,), default=())
_SHARE_POLICIES = {
    RECIPIENT_DOI: SharePolicy(
        allowed=(*_ABOUT_THE_DENIAL, SHARE_ANSWERS, SHARE_HEALTH_HISTORY),
        default=_ABOUT_THE_DENIAL,
    ),
    RECIPIENT_MEDICAL_DIRECTOR: SharePolicy(
        allowed=(*_ABOUT_THE_DENIAL, SHARE_ANSWERS, SHARE_HEALTH_HISTORY),
        default=_ABOUT_THE_DENIAL,
    ),
    # EBSA looks at how the plan handled the claim, not at the medicine.
    RECIPIENT_DOL_EBSA: SharePolicy(
        allowed=(*_ABOUT_THE_DENIAL, SHARE_ANSWERS), default=_ABOUT_THE_DENIAL
    ),
    # The doctor has the history already.
    RECIPIENT_DOCTOR: SharePolicy(
        allowed=(*_ABOUT_THE_DENIAL, SHARE_ANSWERS), default=_ABOUT_THE_DENIAL
    ),
    RECIPIENT_EMPLOYER: _NOTHING_MEDICAL,
}


def share_policy(recipient_type: str) -> SharePolicy:
    return _SHARE_POLICIES.get(recipient_type, _NOTHING_MEDICAL)


def allowed_shares(recipient_type: str, wanted: Iterable[str]) -> tuple[str, ...]:
    """*wanted*, less anything this recipient may never be told. The denial
    letter names the treatment, so allowing it allows that too, as its label
    says."""
    keys = set(wanted)
    if SHARE_DENIAL_LETTER in keys:
        keys.add(SHARE_CARE)
    return tuple(k for k in share_policy(recipient_type).allowed if k in keys)


def _row_shares(row: RegulatorEscalation) -> tuple[str, ...]:
    """What a stored letter was written from. Letters from before people could
    choose (NULL) had the denial letter and the answers in their prompt."""
    if row.disclosures is None:
        return allowed_shares(row.recipient_type, (*_ABOUT_THE_DENIAL, SHARE_ANSWERS))
    return allowed_shares(row.recipient_type, row.disclosures)


@dataclass
class PlannedLetter:
    """One possible letter, with the person's choices about it."""

    recipient: EscalationRecipient
    selected: bool
    shares: tuple[str, ...]
    # The stored letter to show, or the empty one waiting to be written.
    # None when a new one is needed.
    row: Optional[RegulatorEscalation]
    # A fingerprint of everything the letter is written from.
    facts_digest: str
    # The person edited or saved this letter and the case changed since: it
    # is theirs to update, so it is not written again.
    facts_changed: bool = False
    # The stored letter that holds the choices above, if they were ever made.
    choice: Optional[RegulatorEscalation] = None

    @property
    def written(self) -> bool:
        return self.row is not None and bool(self.row.letter_text)


def _facts_digest(
    denial: Denial, recipient: EscalationRecipient, shares: tuple[str, ...]
) -> str:
    from fighthealthinsurance.generate_regulator_letter import (
        make_regulator_letter_prompt,
    )

    history = denial.health_history if history_may_be_used(denial) else ""
    prompt = make_regulator_letter_prompt(
        denial,
        recipient,
        shares=shares,
        health_history=history or "",
        # A letter is not out of date because a day went by.
        today=datetime.date.min,
    )
    return hashlib.sha256(prompt.encode("utf-8")).hexdigest()


def plan_letters(denial: Denial) -> List[PlannedLetter]:
    """Every letter this case could have, with the person's choices so far."""
    rows = list(
        RegulatorEscalation.objects.filter(
            for_denial=denial, hashed_email=denial.hashed_email
        ).order_by("-created", "-id")
    )
    recipients = escalation_addresses.get_recipients_for_denial(denial)
    return [_plan_letter(denial, r, rows) for r in recipients]


def _plan_letter(
    denial: Denial,
    recipient: EscalationRecipient,
    rows: List[RegulatorEscalation],
) -> PlannedLetter:
    of_type = [r for r in rows if r.recipient_type == recipient.recipient_type]
    named = [r for r in of_type if r.recipient_name == recipient.name]
    # The newest row holds the choices. They carry over when the suggested
    # agency changes, so a limit someone set still holds; a yes to writing to
    # one employer is not a yes to writing to another.
    choice = next(iter(of_type if recipient.starts_selected else named), None)
    selected = choice.selected if choice else recipient.starts_selected
    shares = (
        _row_shares(choice)
        if choice
        else share_policy(recipient.recipient_type).default
    )
    digest = _facts_digest(denial, recipient, shares)
    planned = PlannedLetter(recipient, selected, shares, None, digest, choice=choice)
    row = next(iter(named), None)
    if row is None or _row_shares(row) != shares:
        return planned
    changed = bool(row.facts_digest) and row.facts_digest != digest
    theirs = row.edited or row.chosen
    if row.letter_text and changed and not theirs:
        return planned
    planned.row = row
    planned.facts_changed = bool(row.letter_text) and changed
    return planned


def new_letter_row(denial: Denial, planned: PlannedLetter) -> RegulatorEscalation:
    """An unsaved, unwritten row for this letter, holding its choices."""
    recipient = planned.recipient
    return RegulatorEscalation(
        for_denial=denial,
        hashed_email=denial.hashed_email,
        recipient_type=recipient.recipient_type,
        recipient_name=recipient.name,
        recipient_address=recipient.address,
        recipient_phone=recipient.phone,
        recipient_url=recipient.url,
        selected=planned.selected,
        disclosures=list(planned.shares),
    )


def share_options(denial: Denial, planned: PlannedLetter) -> List[dict]:
    """The boxes to show for what a letter may share: only things we have."""
    options = []
    for key in share_policy(planned.recipient.recipient_type).allowed:
        if key == SHARE_ANSWERS and not denial.qa_context:
            continue
        if key == SHARE_HEALTH_HISTORY and not (
            denial.health_history and history_may_be_used(denial)
        ):
            continue
        options.append(
            {"key": key, "label": SHARE_LABELS[key], "ticked": key in planned.shares}
        )
    return options


def save_choices(
    denial: Denial, wanted: Iterable[str], shares: Mapping[str, Iterable[str]]
) -> None:
    """Store the choices form: the recipient types ticked, and what each may
    share. A letter whose sharing changed gets a new row, so what was written
    under the old choice is never shown as the letter under the new one."""
    wanted = set(wanted)
    for planned in plan_letters(denial):
        kind = planned.recipient.recipient_type
        selected = kind in wanted
        new_shares = planned.shares
        if selected:
            # What we did not ask about stays as it was.
            asked = {o["key"] for o in share_options(denial, planned)}
            kept = [k for k in planned.shares if k not in asked]
            new_shares = allowed_shares(kind, (*shares.get(kind, ()), *kept))
        if selected == planned.selected and new_shares == planned.shares:
            continue
        if new_shares == planned.shares and planned.choice is not None:
            planned.choice.selected = selected
            planned.choice.save(update_fields=["selected", "mod_date"])
        else:
            planned.selected, planned.shares = selected, new_shares
            new_letter_row(denial, planned).save()


# Words too common in any letter about a claim to give a condition away.
_ORDINARY_WORDS = frozenset("""
    a an and any are as at be but by care claim coverage denial denied for from
    general health in insurance is it item medical medically necessary no none
    not of on or other out over patient per plan procedure request review
    service services supplies the their this to treatment type under unknown
    unspecified visit when which with without your
    """.split())
_WORD_RE = re.compile(r"[^\W_][\w'\u2019-]*")


def medical_details_in(text: str, denial: Any) -> List[str]:
    """Words of this case's treatment or diagnosis that *text* gives away."""
    names = " ".join(
        getattr(denial, f, None) or "" for f in ("insurance_company", "employer_name")
    )
    ordinary = _ORDINARY_WORDS | {w.lower() for w in _WORD_RE.findall(names)}
    found: dict[str, str] = {}
    for field in (
        "procedure",
        "diagnosis",
        "normalized_procedure",
        "normalized_diagnosis",
    ):
        value = (getattr(denial, field, None) or "").strip()
        words = _WORD_RE.findall(value)
        for word in words:
            if word.lower() in ordinary:
                continue
            if len(word) < 4:
                # "MRI", or a whole diagnosis of "MS": only as written, since
                # "ms" and "als" are also other things.
                if len(word) < 3 and len(words) > 1:
                    continue
                match = re.search(rf"\b{re.escape(word)}\b", text)
            else:
                # Plurals too: "migraine" is in "migraines".
                match = re.search(
                    rf"\b{re.escape(word)}\w{{0,2}}\b", text, re.IGNORECASE
                )
            if match:
                found.setdefault(match.group().lower(), match.group())
    return list(found.values())


def destination_digest(recipient: EscalationRecipient) -> str:
    """Names the destination a review page showed, so approving it cannot
    approve a different one."""
    shown = [recipient.name, recipient.address, recipient.phone, recipient.url]
    return hashlib.sha256(json.dumps(shown).encode("utf-8")).hexdigest()


def planned_letter_for(letter: RegulatorEscalation) -> Optional[PlannedLetter]:
    """The plan for this letter's recipient today, or None if we no longer
    suggest writing to them."""
    for planned in plan_letters(letter.for_denial):
        recipient = planned.recipient
        if (recipient.recipient_type, recipient.name) == (
            letter.recipient_type,
            letter.recipient_name,
        ):
            return planned
    return None


def _is_the_planned_letter(
    letter: RegulatorEscalation, planned: Optional[PlannedLetter]
) -> bool:
    """False for a letter written under choices the person has since changed."""
    return (
        planned is not None
        and planned.selected
        and planned.row is not None
        and planned.row.pk == letter.pk
    )


def approval_stands(
    letter: RegulatorEscalation, planned: Optional[PlannedLetter]
) -> bool:
    """Whether this letter may go out: the person approved this text for the
    destination we would use today, and still wants it sent."""
    return (
        planned is not None
        and _is_the_planned_letter(letter, planned)
        and letter.is_approved
        and (letter.recipient_address, letter.recipient_phone, letter.recipient_url)
        == (
            planned.recipient.address,
            planned.recipient.phone,
            planned.recipient.url,
        )
    )


def approve_letter(
    letter: RegulatorEscalation,
    planned: Optional[PlannedLetter],
    destination_seen: str,
) -> str:
    """Record the person's approval of this letter as it stands.

    ``planned`` is planned_letter_for(letter). Returns why the letter could
    not be approved, or "".
    """
    if planned is None:
        return (
            "This is no longer who we'd suggest for your plan. Go back to all "
            "letters to see who we suggest now."
        )
    if not _is_the_planned_letter(letter, planned):
        return (
            "You've changed your choices since this letter was written. Go "
            "back to all letters to see the current one."
        )
    current = planned.recipient
    if destination_seen != destination_digest(current):
        return (
            "Where this letter goes has changed since you opened this page. "
            "Check the recipient below, then approve it again."
        )
    if letter.recipient_type == RECIPIENT_EMPLOYER and SHARE_CARE not in planned.shares:
        found = medical_details_in(letter.letter_text, letter.for_denial)
        if found:
            return (
                "You chose not to tell your employer about your treatment or "
                f"diagnosis, but this letter says: {', '.join(found)}. Take that "
                "out, or go back to all letters and allow it for this one."
            )
    letter.recipient_address = current.address
    letter.recipient_phone = current.phone
    letter.recipient_url = current.url
    # They have now read it against the case as it is.
    letter.facts_digest = planned.facts_digest
    letter.approved_at = timezone.now()
    letter.approved_digest = letter.approval_fingerprint()
    letter.save(
        update_fields=[
            "recipient_address",
            "recipient_phone",
            "recipient_url",
            "facts_digest",
            "approved_at",
            "approved_digest",
            "mod_date",
        ]
    )
    return ""


def end_approval(letter: RegulatorEscalation) -> None:
    """The person wants to change a letter they had approved."""
    letter.approved_at = None
    letter.approved_digest = ""
    letter.save(update_fields=["approved_at", "approved_digest", "mod_date"])
