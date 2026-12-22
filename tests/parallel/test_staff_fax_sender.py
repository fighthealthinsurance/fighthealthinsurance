"""The staff page that sends waiting faxes, by number or by address.

It sends only faxes someone asked us to send, and only while a send can't
already be running for them.
"""

from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from fighthealthinsurance.models import Appeal, Denial, FaxesToSend

PATH = "/timbit/help/followup_fax_test"
DISPATCH = "fighthealthinsurance.helpers.fax_helpers._blocking_dispatch_or_ray_fax"


class StaffFaxSenderTest(TestCase):
    def setUp(self):
        self.client.force_login(
            get_user_model().objects.create_user(
                username="staff", password="pw123", is_staff=True
            )
        )

    def _fax(self, email="asked@test-fhi.com", age=timedelta(hours=3), **fields):
        """A fax as staging leaves it: asked for, and linked from its appeal."""
        hashed_email = Denial.get_hashed_email(email)
        linked = fields.pop("linked", True)
        denial = fields.pop("denial", None) or Denial.objects.create(
            denial_text="Denied.",
            hashed_email=hashed_email,
            raw_email=email,
            health_history="",
        )
        defaults = dict(
            paid=True,
            email=email,
            hashed_email=hashed_email,
            appeal_text="Please reconsider.",
            denial_id=denial,
            destination="4255551234",
        )
        fax = FaxesToSend.objects.create(**{**defaults, **fields})
        FaxesToSend.objects.filter(pk=fax.pk).update(date=timezone.now() - age)
        if linked:
            Appeal.objects.create(
                for_denial=denial,
                appeal_text="Please reconsider.",
                hashed_email=hashed_email,
                fax=fax,
            )
        return fax

    def _sent(self, typed):
        """The uuids sent, in order, after typing this into the page."""
        with patch(DISPATCH) as dispatch:
            response = self.client.post(PATH, {"email": typed})
        self.assertEqual(response.status_code, 200)
        return [call.args[1] for call in dispatch.call_args_list]

    def test_a_number_sends_that_many_oldest_first(self):
        self._fax(age=timedelta(hours=1))
        oldest = self._fax(age=timedelta(days=5))
        older = self._fax(age=timedelta(days=2))
        self.assertEqual(self._sent("2"), [str(oldest.uuid), str(older.uuid)])

    def test_an_address_sends_that_persons_faxes(self):
        self._fax(email="someone-else@test-fhi.com")
        theirs = self._fax()
        self.assertEqual(self._sent("Asked@test-fhi.com"), [str(theirs.uuid)])

    def test_faxes_that_should_not_go_out_are_left_alone(self):
        now = timezone.now()
        cases = {
            "never asked for": dict(paid=False),
            "already sent": dict(sent=True),
            "send in progress": dict(attempting_to_send_as_of=now),
            "handed to the vendor": dict(vendor_send_completed=True),
            "staged a moment ago": dict(age=timedelta(minutes=1)),
            "older than 30 days": dict(age=timedelta(days=31)),
            "staging showed an error": dict(linked=False),
        }
        for case, fields in cases.items():
            fax = self._fax(**fields)
            for typed in ("10", "asked@test-fhi.com"):
                with self.subTest(case=case, typed=typed):
                    self.assertEqual(self._sent(typed), [])
            fax.delete()

    def test_only_the_newest_fax_for_a_denial_goes_out(self):
        first = self._fax(age=timedelta(days=2))
        again = self._fax(age=timedelta(days=1), denial=first.denial_id)
        self.assertEqual(self._sent("10"), [str(again.uuid)])

    def test_an_attempt_that_died_can_be_sent_again(self):
        fax = self._fax(
            age=timedelta(days=1),
            attempting_to_send_as_of=timezone.now() - timedelta(hours=5),
        )
        self.assertEqual(self._sent("1"), [str(fax.uuid)])

    def test_a_fax_number_typed_by_mistake_sends_nothing(self):
        self._fax()
        self.assertEqual(self._sent("4255551234"), [])
