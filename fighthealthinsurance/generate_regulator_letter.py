"""
ML-driven generation of regulator-friendly cover letters.

Given a Denial and an EscalationRecipient (from
`fighthealthinsurance.escalation_addresses`), produces a one-shot cover
letter tailored to that recipient's role: state DOI, plan medical
director, DOL EBSA, employer or the person's doctor. Each recipient type gets a different prompt so
the letter cites the right regulatory framing — investigation /
external-review for DOI, peer-to-peer clinical review for the medical
director, ERISA § 503 / fiduciary duty for DOL EBSA. What the person did
not allow a recipient to be told (escalation_letters) stays out of its
prompt, rather than in it with an instruction not to repeat it.

We reuse `model.generate_prior_auth_response` because, like prior auths,
these are short letters (rather than long appeal letters that benefit
from parallel multi-temperature exploration) -- but with this module's
own system prompt and point of view, since the letter is from the
patient unless the denial is being finished by a professional.
"""

import asyncio
import datetime
import time
from typing import Any, Iterable, Optional

from loguru import logger

from fighthealthinsurance.denial_history_consent import ahistory_may_be_used
from fighthealthinsurance.escalation_addresses import (
    APPEAL_LEVEL_FINAL,
    APPEAL_LEVEL_SECOND,
    RECIPIENT_DOCTOR,
    RECIPIENT_DOI,
    RECIPIENT_DOL_EBSA,
    RECIPIENT_EMPLOYER,
    RECIPIENT_MEDICAL_DIRECTOR,
    EscalationRecipient,
    appeal_level,
)
from fighthealthinsurance.escalation_letters import (
    SHARE_ANSWERS,
    SHARE_CARE,
    SHARE_DENIAL_LETTER,
    SHARE_HEALTH_HISTORY,
    allowed_shares,
    share_policy,
)
from fighthealthinsurance.context_utils import truncate_at_boundary
from fighthealthinsurance.env_utils import get_env_variable
from fighthealthinsurance.ml import llm_usage
from fighthealthinsurance.ml.ml_models import RemoteModelLike, attempt_deadline
from fighthealthinsurance.ml.ml_router import ml_router

# How many distinct models one letter may ask: ours first, then (only when
# the user allows outside models) one outside model as a last resort.
MAX_INTERNAL_ATTEMPTS = 3
MAX_EXTERNAL_ATTEMPTS = 1
# One budget for the whole letter, shared out so each model still asked gets
# its turn: a slow first model used to hold the letter for its whole 300s
# timeout, and cutting the letter off at one deadline would instead give up
# before asking the others. Each call is bounded by its share (the attempt
# deadline clamps the model's own timeout); the grace is a backstop for a
# backend that does not honour it.
LETTER_BUDGET_SECONDS = 300.0
LETTER_GRACE_SECONDS = 10.0

# System prompt for this path. The prior-auth one it used to inherit
# ("helping a healthcare professional") pushed every letter toward the
# professional's voice even when the letter is from the patient.
REGULATOR_LETTER_SYSTEM_PROMPT = (
    "You write short, formal cover letters about health insurance denials to "
    "insurance regulators, health-plan executives, and others who can help the "
    "patient. Write in the voice the "
    "prompt specifies (the patient, or the treating professional), keep a "
    "factual and restrained tone, cite only statutes and facts that appear in "
    "the prompt, and output only the letter text."
)

_DOI_FRAMING = (
    "Frame this letter as a complaint to the state's insurance "
    "regulator. Politely ask the regulator to "
    "(1) investigate whether the plan complied with state and federal "
    "claims-handling rules, (2) confirm whether external (independent) "
    "medical review is available for this denial, and (3) require the "
    "insurer to respond. Say where the internal appeals stand, as given "
    "below. Use a respectful, factual tone — this is a regulator, "
    "not the insurer."
)

_MEDICAL_DIRECTOR_FRAMING = (
    "Frame this letter as a direct, peer-to-peer-style request to the "
    "plan's medical director asking for a clinical re-review. Briefly "
    "describe the patient's condition and the medical necessity of the "
    "service. Request a peer-to-peer review with the treating clinician "
    "and ask the medical director to personally re-examine the denial. "
    "Say that this letter supports the appeal and is not itself an appeal. "
    "Use a clinical, collegial tone."
)

_DOL_EBSA_FRAMING = (
    "Frame this letter as a request for enforcement assistance to the "
    "U.S. Department of Labor's Employee Benefits Security "
    "Administration (EBSA). The plan appears to be an ERISA-covered "
    "employer or union plan. You may reference the ERISA "
    "claims-and-appeals regulations at 29 C.F.R. § 2560.503-1 (ERISA "
    "§ 503); summarize the denial and the specific provisions that may "
    "have been violated (e.g. failure to provide the specific reason for "
    "denial, failure to identify the internal rule or guideline relied "
    "on, or failure to meet timing requirements). Request that EBSA "
    "review the plan's compliance and open an inquiry if appropriate. "
    "Tone: factual, formal, restrained."
)

_EMPLOYER_FRAMING = (
    "Frame this letter as a request for help to the benefits administrator "
    "of the employer or union that sponsors the plan. Say that a claim was "
    "denied, and ask them to (1) press the insurer or claims administrator "
    "about it, (2) send the plan document and the summary plan description, "
    "and say how to get the claim file, and (3) say who makes the final "
    "decision on appeals under the plan. Ask them to keep the matter "
    "confidential. Tone: friendly, brief, businesslike."
)

_DOCTOR_FRAMING = (
    "Frame this letter as a request to the patient's own doctor for help "
    "with the appeal. Ask the doctor to (1) ask the insurer for a "
    "peer-to-peer review, (2) write a letter of medical necessity that "
    "answers the plan's reason for the denial, when one is given below, and "
    "(3) send copies of the records that support it. Address it to "
    "{{Doctor's Name}}. Tone: warm, brief, and easy for a busy office to act "
    "on."
)

_DEFAULT_FRAMING = (
    "Frame this letter as a respectful request for the recipient to "
    "review the denial."
)

_FRAMING_BY_RECIPIENT_TYPE = {
    RECIPIENT_DOI: _DOI_FRAMING,
    RECIPIENT_MEDICAL_DIRECTOR: _MEDICAL_DIRECTOR_FRAMING,
    RECIPIENT_DOL_EBSA: _DOL_EBSA_FRAMING,
    RECIPIENT_EMPLOYER: _EMPLOYER_FRAMING,
    RECIPIENT_DOCTOR: _DOCTOR_FRAMING,
}

# The one concrete ask each letter must close with, per recipient.
_ASK_BY_RECIPIENT_TYPE = {
    RECIPIENT_DOI: (
        "an investigation of the plan's handling of this claim and "
        "confirmation of whether external (independent) medical review is "
        "available"
    ),
    RECIPIENT_MEDICAL_DIRECTOR: (
        "a peer-to-peer review with the treating clinician and a personal "
        "re-examination of the denial"
    ),
    RECIPIENT_DOL_EBSA: (
        "an EBSA review of the plan's compliance and an inquiry if appropriate"
    ),
    RECIPIENT_EMPLOYER: (
        "help getting the plan to look at this claim again, and the plan " "documents"
    ),
    RECIPIENT_DOCTOR: (
        "a peer-to-peer call with the insurer and a letter of medical necessity"
    ),
}
_DEFAULT_ASK = "a review of the denial"

# Human-readable roles; the internal codes ("doi", "dol_ebsa") mean nothing
# to the model.
_ROLE_LABEL_BY_RECIPIENT_TYPE = {
    RECIPIENT_DOI: "state insurance regulator",
    RECIPIENT_MEDICAL_DIRECTOR: "the health plan's medical director",
    RECIPIENT_DOL_EBSA: (
        "U.S. Department of Labor, Employee Benefits Security Administration"
    ),
    RECIPIENT_EMPLOYER: (
        "benefits administrator for the employer or union that sponsors the plan"
    ),
    RECIPIENT_DOCTOR: "the patient's own treating doctor",
}

# Where the internal appeals stand (escalation_addresses.appeal_level). A
# letter after the insurer's final word must not say an appeal is pending.
_APPEAL_STATUS_BY_LEVEL = {
    APPEAL_LEVEL_FINAL: (
        "The denial letter reads like the plan's final decision on its "
        "internal appeals. Do NOT say that an internal appeal is pending or "
        "being pursued."
    ),
    APPEAL_LEVEL_SECOND: (
        "The plan has already turned down one internal appeal, and a further "
        "internal appeal is being pursued in parallel with this letter."
    ),
}
_DEFAULT_APPEAL_STATUS = (
    "An internal appeal is being pursued in parallel with this letter."
)

# How much of the denial letter to quote. Cut at a sentence/paragraph
# boundary so the excerpt reads as a coherent document, not a torn page.
DENIAL_EXCERPT_MAX_CHARS = 4000
HEALTH_HISTORY_MAX_CHARS = 4000


def _letter_is_from_professional(denial: Any, professional: Optional[bool]) -> bool:
    if professional is not None:
        return professional
    return bool(getattr(denial, "professional_to_finish", False))


def make_regulator_letter_prompt(
    denial: Any,
    recipient: EscalationRecipient,
    professional: Optional[bool] = None,
    shares: Optional[Iterable[str]] = None,
    health_history: str = "",
    today: Optional[datetime.date] = None,
) -> str:
    """Build the prompt for a single regulator/executive cover letter.

    ``professional`` picks the letter's voice; when None it follows the
    denial's ``professional_to_finish`` flag (the same signal the appeal
    itself uses), so the cover letter and the appeal it accompanies are
    written by the same person.

    ``shares`` is what the person lets this recipient be told
    (escalation_letters.SHARE_*); None means that recipient's defaults. The
    caller passes ``health_history`` only when it may be used, and it still
    goes in only if ``shares`` allows it.
    """
    kind = recipient.recipient_type
    share = set(
        share_policy(kind).default if shares is None else allowed_shares(kind, shares)
    )
    framing = _FRAMING_BY_RECIPIENT_TYPE.get(recipient.recipient_type, _DEFAULT_FRAMING)
    ask = _ASK_BY_RECIPIENT_TYPE.get(recipient.recipient_type, _DEFAULT_ASK)
    role_label = _ROLE_LABEL_BY_RECIPIENT_TYPE.get(
        recipient.recipient_type, recipient.recipient_type
    )
    from_professional = _letter_is_from_professional(denial, professional)

    if from_professional:
        author = (
            "the treating healthcare professional, writing about their patient "
            "in the third person"
        )
        placeholder_note = (
            "Use placeholders like {{Your Name}}, {{Your Practice}}, "
            "{{Your Phone Number}} for the professional's details and "
            "{{FIRST_NAME}} {{LAST_NAME}} and {{SCSID}} for the patient's; "
            "the user will fill those in."
        )
    else:
        author = "the patient, writing in the first person"
        placeholder_note = (
            "Use placeholders like {{FIRST_NAME}} {{LAST_NAME}}, "
            "{{Your Address}}, {{Your Phone Number}}, and {{SCSID}} where "
            "personal information is needed; the user will fill those in."
        )

    insurance_company = (
        denial.insurance_company
        if getattr(denial, "insurance_company", None)
        and denial.insurance_company != "UNKNOWN"
        else "the insurance company"
    )
    procedure = getattr(denial, "procedure", "") or "[procedure]"
    diagnosis = getattr(denial, "diagnosis", "") or "[diagnosis]"
    claim_id = getattr(denial, "claim_id", "") or "[claim id from your denial letter]"
    plan_id = getattr(denial, "plan_id", "") or ""
    state_name = recipient.extra.get("state_name", "")
    external_review_available = recipient.extra.get("external_review_available", False)

    extras = []
    if state_name:
        extras.append(f"- State: {state_name}")
    if recipient.recipient_type == RECIPIENT_DOI and external_review_available:
        extras.append(
            "- Note: external (independent) medical review IS available in this "
            "state — ask the regulator to point the patient to the right "
            "form/process."
        )
    if plan_id:
        extras.append(f"- Plan ID: {plan_id}")

    summary = [f"- Insurance company: {insurance_company}"]
    if SHARE_CARE in share:
        key_facts = "insurance company, procedure, diagnosis, and claim id"
        summary += [f"- Procedure: {procedure}", f"- Diagnosis: {diagnosis}"]
    else:
        key_facts = (
            "insurance company and claim id. Do NOT name or hint at any "
            "treatment, procedure, drug, diagnosis or health condition, and "
            "leave no placeholder for one: the patient has chosen to keep "
            "those private from this recipient"
        )
    summary += [f"- Claim id: {claim_id}", *extras]
    summary_block = "\n".join(summary)
    if recipient.address:
        address = recipient.address
    elif recipient.recipient_type == RECIPIENT_DOI:
        # Filed on the regulator's complaint page (escalation_addresses).
        address = "(none: this goes in through their website, so leave it out)"
    elif recipient.recipient_type == RECIPIENT_DOCTOR:
        address = "(none on file, so leave it out)"
    else:
        address = "(see denial letter for address)"
    appeal_status = _APPEAL_STATUS_BY_LEVEL.get(
        appeal_level(denial) or "", _DEFAULT_APPEAL_STATUS
    )

    sections = []
    if SHARE_ANSWERS in share:
        qa_context = getattr(denial, "qa_context", "") or ""
        sections.append(f"Patient context (Q&A): {qa_context or '(none provided)'}")
    if SHARE_HEALTH_HISTORY in share and health_history:
        history = truncate_at_boundary(health_history, HEALTH_HISTORY_MAX_CHARS)
        sections.append(f"Patient's health history:\n{history}")
    if SHARE_DENIAL_LETTER in share:
        denial_text = getattr(denial, "denial_text", "") or ""
        excerpt = truncate_at_boundary(denial_text, DENIAL_EXCERPT_MAX_CHARS)
        sections.append(f"Denial letter excerpt:\n{excerpt}")
    sections_block = "\n\n".join(sections)

    prompt = f"""\
Write a one-page cover letter from {author} to the recipient below.
The letter should fit on a single page and be ready to print and mail
or fax.

Recipient: {recipient.name}
Recipient role: {role_label}
Recipient address: {address}

{framing}

Where the internal appeals stand: {appeal_status}

Important rules:
- Do NOT fabricate citations, statutes, regulations, study names, or
  PMIDs. Only reference statutes or regulations that appear in this
  prompt.
- {placeholder_note}
- Where a value below is shown in [square brackets] it is unknown: keep
  a bracketed placeholder for the user to fill in rather than inventing
  one.
- Keep the tone professional and restrained. This is being read by the
  recipient above, not the insurer's appeals department.
- End with one concrete ask: {ask}.
- Reference the denial below by its key facts: {key_facts}.

Denial summary:
{summary_block}

{sections_block}

Today's date is {(today or datetime.date.today()).isoformat()}.

Write the letter now. Output only the letter text — no preamble, no
explanation, no markdown headings.
"""
    return prompt


def _letter_backends(use_external: bool) -> list[RemoteModelLike]:
    """The models to ask for a letter, in order: up to MAX_INTERNAL_ATTEMPTS
    distinct models of ours, then, only with ``use_external``, up to
    MAX_EXTERNAL_ATTEMPTS outside ones.

    get_chat_backends is the chat fan-out's list (the lead twice, the outside
    models, then our others), so taking its first three asked the lead twice
    and one outside model and never reached our other models: a dead outside
    model (out of credit, retired) then failed the letter while a healthy
    model of ours sat further down the list.

    Ours come from that list asked without outside models, and the outside
    one is chosen by _letter_outside_models: asking the chat list for its
    outside models judged them by chat's budget and spent chat's hourly
    "every outside chat model is down" warning, though a letter is not chat.
    A FORCE_MODEL naming an outside model still picks it, as for chat.

    The outside model is chosen first, because it decides whether ours fail
    open. With one that can answer, ours marked down are left out, as they
    are for chat: a dead model of ours ahead of it would hold the letter for
    its whole share of the budget, and log the router's fail-open ERROR.
    Without one (or without ``use_external``), ours are the letter's only
    answerers and fail open as before.
    """
    outside_ids = {id(m) for m in ml_router.external_models_by_cost}
    outside_ids.update(id(m) for m in ml_router.chat_outside_models_by_name.values())
    seen: set[int] = set()
    internal: list[RemoteModelLike] = []
    external: list[RemoteModelLike] = []
    forced = use_external and bool(get_env_variable("FORCE_MODEL"))
    # _letter_outside_models only returns models that can answer, so a
    # non-empty list means ours need not fail open.
    outside = _letter_outside_models() if use_external else []
    for model in ml_router.get_chat_backends(
        use_external=forced, fail_open=not outside
    ):
        if id(model) in seen:
            continue
        seen.add(id(model))
        if id(model) in outside_ids or getattr(model, "external", False) is True:
            external.append(model)
        else:
            internal.append(model)
    chosen = internal[:MAX_INTERNAL_ATTEMPTS]
    if use_external:
        chosen += (external or outside)[:MAX_EXTERNAL_ATTEMPTS]
    return chosen


def _letter_outside_models() -> list[RemoteModelLike]:
    """The outside models a letter may ask, first choice first: chat's
    roster as it stands, else the best hosted models.

    The roster can be empty for reasons that are chat's alone: its
    provider's chat budget is spent, or every roster model is down while
    ours are up. A letter spends under its own use ("other", or "assistant"),
    and best_external_models judges each provider's spend for that use, so a
    healthy hosted model still gets the letter's last attempt. The roster is
    read with fail_open=False, so it never fails open onto a model known to
    be down (the hosted models are the fallback here) and never sets off
    chat's hourly warning.
    """
    roster: list[RemoteModelLike] = ml_router.chat_outside_models(
        limit=MAX_EXTERNAL_ATTEMPTS, fail_open=False
    )
    if roster:
        return roster
    best: list[RemoteModelLike] = ml_router.best_external_models(
        limit=MAX_EXTERNAL_ATTEMPTS
    )
    return best


@llm_usage.for_denial(task="regulator_letter")
async def generate_regulator_letter(
    denial: Any,
    recipient: EscalationRecipient,
    use_external: bool = False,
    professional: Optional[bool] = None,
    shares: Optional[Iterable[str]] = None,
) -> Optional[str]:
    """
    Generate a single regulator/executive cover letter for the denial.

    ``professional`` picks the letter's voice; when None it follows the
    denial's ``professional_to_finish`` flag, as in
    ``make_regulator_letter_prompt``, which also explains ``shares``.

    Returns the letter text, or None if no model is available or
    generation failed.
    """
    professional = _letter_is_from_professional(denial, professional)
    history = ""
    if shares is not None and SHARE_HEALTH_HISTORY in set(shares):
        if await ahistory_may_be_used(denial):
            history = denial.health_history or ""
    prompt = make_regulator_letter_prompt(
        denial,
        recipient,
        professional=professional,
        shares=shares,
        health_history=history,
    )
    models = _letter_backends(use_external)
    if not models:
        logger.warning("No chat backends available for regulator letter generation")
        return None

    last_error: Optional[Exception] = None
    ends_at = time.monotonic() + LETTER_BUDGET_SECONDS
    for left_to_ask, model in zip(range(len(models), 0, -1), models):
        share = (ends_at - time.monotonic()) / left_to_ask
        if share <= 0:
            logger.warning(
                f"Regulator letter for recipient {recipient.recipient_type} "
                f"used its {LETTER_BUDGET_SECONDS:.0f}s budget; giving up"
            )
            return None
        try:
            with attempt_deadline(share):
                text: Optional[str] = await asyncio.wait_for(
                    model.generate_prior_auth_response(
                        prompt,
                        system_prompt=REGULATOR_LETTER_SYSTEM_PROMPT,
                        prof_pov=professional,
                    ),
                    timeout=share + LETTER_GRACE_SECONDS,
                )
            if text and len(text.strip()) > 50:
                return text
        except Exception as e:
            last_error = e
            logger.opt(exception=True).debug(
                f"Regulator letter generation failed on {model}: {e}"
            )
    if last_error is not None:
        logger.warning(
            f"All regulator-letter backends failed for recipient "
            f"{recipient.recipient_type}: {last_error}"
        )
    return None
