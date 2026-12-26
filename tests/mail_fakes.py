"""A mail server that fails on cue, for tests of what happens to the email."""

from contextlib import contextmanager
from unittest.mock import patch

from django.core.mail.backends.locmem import EmailBackend


@contextmanager
def failing_mail_server(*errors):
    """A mail server that raises each error in turn, then delivers to
    ``mail.outbox`` again. The wait between tries is skipped."""
    remaining = list(errors)
    deliver = EmailBackend.send_messages

    def send_messages(backend, messages):
        if remaining:
            raise remaining.pop(0)
        return deliver(backend, messages)

    with patch("fighthealthinsurance.utils.EMAIL_RETRY_DELAY_SECONDS", 0), patch.object(
        EmailBackend, "send_messages", autospec=True, side_effect=send_messages
    ) as server:
        yield server
