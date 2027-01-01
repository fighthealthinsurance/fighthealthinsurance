"""What Explain My Denial, Understand My Policy and the chat's terms page say
when they are sent back with something missing.

They used to print Django's own error list, field names and all:
"first_name: This field is required." Now each field that needs something
has its message under it (partials/field_error.html, id id_<name>_error),
and a summary at the top of the form lists the same messages, each a link
to its field, the way the intake and assistant terms pages do.
"""

from typing import Any, Iterable, Optional

# The words for a field left empty. A field refused for another reason,
# such as an email address in the wrong shape or a file that is too big,
# keeps the server's own words, which say what is wrong with it.
FIELD_MESSAGES: dict[str, str] = {
    # Explain My Denial's letter box is not a form field; the view checks it.
    "denial_text": "Please enter your denial letter text.",
    "document_type": "Please choose the type of document.",
    "policy_document": "Please choose your policy document to upload.",
    "plan_category": "Please choose what kind of plan this is.",
    "first_name": "Please enter your first name.",
    "last_name": "Please enter your last name.",
    "email": "Please enter your email address.",
    "tos_agreement": "Please tick the box to agree to the Terms of Service.",
    "privacy_policy": "Please tick the box to say you have read the Privacy Policy.",
}

# The order the fields come in on the pages, so the summary reads top to
# bottom. A field not named here goes after the ones that are.
PAGE_ORDER: tuple[str, ...] = (
    "denial_text",
    "document_type",
    "policy_document",
    "plan_category",
    "user_question",
    "first_name",
    "last_name",
    "email",
    "phone",
    "address",
    "city",
    "state",
    "zip_code",
    "tos_agreement",
    "privacy_policy",
    "subscribe",
    "referral_source",
    "referral_source_details",
    "use_external_models",
    "share_for_research",
)


def _position(name: str) -> int:
    return PAGE_ORDER.index(name) if name in PAGE_ORDER else len(PAGE_ORDER)


def form_errors(
    form: Optional[Any], missing: Iterable[str] = ()
) -> tuple[list[dict[str, str]], dict[str, list[str]]]:
    """The summary and what goes under each field, in the same words.

    The summary is one {"field_id", "text"} per message, in page order; the
    second is each field's messages by field name. ``missing`` names checks
    the view makes outside the form (Explain My Denial's letter box), each
    linked to the element with that id. A form the upload limit refused is
    unbound but carries its error, so it is read too.
    """
    entries: list[tuple[int, dict[str, str]]] = []
    under: dict[str, list[str]] = {}
    for name in missing:
        entries.append(
            (_position(name), {"field_id": name, "text": FIELD_MESSAGES[name]})
        )
        under[name] = [FIELD_MESSAGES[name]]
    if form is not None:
        for name, errors in form.errors.as_data().items():
            if name not in form.fields:
                continue
            field_id = form[name].id_for_label or ""
            for error in errors:
                text = (
                    FIELD_MESSAGES[name]
                    if error.code == "required" and name in FIELD_MESSAGES
                    else " ".join(error.messages)
                )
                entries.append((_position(name), {"field_id": field_id, "text": text}))
                under.setdefault(name, []).append(text)
        entries.extend(
            (len(PAGE_ORDER) + 1, {"field_id": "", "text": str(error)})
            for error in form.non_field_errors()
        )
    entries.sort(key=lambda entry: entry[0])
    return [entry for _, entry in entries], under
