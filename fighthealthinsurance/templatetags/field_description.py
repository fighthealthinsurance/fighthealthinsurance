"""A form field drawn with its hint and its error message tied to it.

A screen reader reads what a field's aria-describedby names when the field
takes focus. A hint printed under a field is only connected to it that way,
and so is the message partials/field_error.html shows under a field the
server refused. Django draws the widget, so the ids go on through here
rather than in the widget's attrs, which are the same for every page.

    {% load field_description %}
    {{ form.email|described_by:"email_hint" }}

names email_hint, plus id_email_error (the id partials/field_error.html is
given under that field) and aria-invalid while the field has an error. Ids
the widget already carries are kept, first.
"""

from django import forms
from django import template
from django.utils.safestring import SafeString

register = template.Library()


def error_id(field: forms.BoundField) -> str:
    """The id of the message under ``field``: id_<name>_error, the id
    Django itself describes a field with an error by."""
    return f"{field.auto_id}_error"


@register.filter
def described_by(field: forms.BoundField, hint_ids: str = "") -> SafeString:
    ids: list[str] = []
    for token in (
        str(field.field.widget.attrs.get("aria-describedby", "")).split()
        + str(hint_ids).split()
        # Passing aria-describedby replaces the one Django would give a
        # field with help text, so its help text id is carried over.
        + ([f"{field.auto_id}_helptext"] if field.help_text else [])
    ):
        if token not in ids:
            ids.append(token)
    attrs: dict[str, str | bool] = {}
    if field.errors:
        ids.append(error_id(field))
        attrs["aria-invalid"] = "true"
    if ids:
        attrs["aria-describedby"] = " ".join(ids)
    return field.as_widget(attrs=attrs)
