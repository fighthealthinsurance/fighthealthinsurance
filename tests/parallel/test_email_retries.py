"""send_fallback_email tries again when the mail server has a passing problem."""

import smtplib
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch

from django.core import mail
from django.core.mail.backends.locmem import EmailBackend
from django.test import TestCase

from fighthealthinsurance.helpers.stripe_helpers import StripeWebhookHelper
from fighthealthinsurance.models import StripeWebhookEvents
from fighthealthinsurance.utils import EMAIL_SEND_RETRIES, send_fallback_email

PATIENT = "patient@test-fhi.com"
DROPPED = smtplib.SMTPServerDisconnected("Connection unexpectedly closed")


class EmailRetryTest(TestCase):
    def setUp(self):
        no_wait = patch("fighthealthinsurance.utils.EMAIL_RETRY_DELAY_SECONDS", 0)
        no_wait.start()
        self.addCleanup(no_wait.stop)

    @contextmanager
    def _mail_server(self, *errors):
        """A mail server that raises each error in turn, then works."""
        remaining = list(errors)
        deliver = EmailBackend.send_messages

        def send_messages(backend, messages):
            if remaining:
                raise remaining.pop(0)
            return deliver(backend, messages)

        with patch.object(
            EmailBackend, "send_messages", autospec=True, side_effect=send_messages
        ) as server:
            yield server

    def _send(self):
        send_fallback_email(
            "Subject",
            "checkout_session_expired",
            {"link": "https://www.fighthealthinsurance.com/x", "fax": False},
            PATIENT,
        )

    def _sent_to_patient(self):
        return [m for m in mail.outbox if m.to == [PATIENT]]

    def test_passing_failures_are_retried_until_the_email_goes_out_once(self):
        passing = {
            "dropped connection": DROPPED,
            "timeout": TimeoutError("timed out"),
            "refused connection": ConnectionRefusedError(),
            "busy server": smtplib.SMTPDataError(451, b"try again later"),
            "busy mailbox": smtplib.SMTPRecipientsRefused({PATIENT: (450, b"busy")}),
        }
        for name, error in passing.items():
            with self.subTest(name):
                mail.outbox.clear()
                with self._mail_server(*[error] * EMAIL_SEND_RETRIES):
                    self._send()
                self.assertEqual(len(self._sent_to_patient()), 1)

    def test_the_last_error_is_raised_once_the_retries_run_out(self):
        with self._mail_server(*[DROPPED] * (EMAIL_SEND_RETRIES + 1)) as server:
            with self.assertRaises(smtplib.SMTPServerDisconnected):
                self._send()
        self.assertEqual(server.call_count, EMAIL_SEND_RETRIES + 1)

    def test_a_permanent_refusal_is_not_retried(self):
        permanent = {
            "message": smtplib.SMTPDataError(554, b"rejected"),
            "mailbox": smtplib.SMTPRecipientsRefused({PATIENT: (550, b"no such user")}),
        }
        for name, error in permanent.items():
            with self.subTest(name):
                with self._mail_server(error) as server:
                    with self.assertRaises(type(error)):
                        self._send()
                self.assertEqual(server.call_count, 1)

    def test_a_failed_staff_copy_does_not_send_the_patient_a_second_email(self):
        real_send = mail.EmailMultiAlternatives.send

        def fail_staff_copy(msg, *args, **kwargs):
            if msg.to != [PATIENT]:
                raise DROPPED
            return real_send(msg, *args, **kwargs)

        with patch.object(
            mail.EmailMultiAlternatives,
            "send",
            autospec=True,
            side_effect=fail_staff_copy,
        ):
            self._send()
        self.assertEqual(len(self._sent_to_patient()), 1)

    def test_an_expired_checkout_webhook_survives_a_dropped_connection(self):
        # Stripe's redelivery is skipped as a duplicate event, so the email has
        # to go out while this delivery is handled.
        session = SimpleNamespace(
            id="cs_retry",
            customer_email=PATIENT,
            metadata={"payment_type": "fax", "line_items": "[]"},
        )
        event = SimpleNamespace(
            id="evt_retry",
            type="checkout.session.expired",
            data=SimpleNamespace(object=session),
        )
        with self._mail_server(DROPPED):
            StripeWebhookHelper.handle_stripe_webhook(None, event)
        self.assertEqual(len(self._sent_to_patient()), 1)
        self.assertTrue(
            StripeWebhookEvents.objects.get(event_stripe_id="evt_retry").success
        )
