"""An email that fails to send is kept: staff can send it again from the admin,
and Stripe does when it sends the event again."""

import datetime
import smtplib
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.messages import get_messages
from django.core import mail
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from fhi_users import emails as fhi_emails
from fhi_users.models import (
    ProfessionalDomainRelation,
    ProfessionalUser,
    UserDomain,
    VerificationToken,
)
from fighthealthinsurance import fax_send_core
from fighthealthinsurance.common_view_logic import (
    PatientNotificationHelper,
    ProfessionalNotificationHelper,
)
from fighthealthinsurance.followup_emails import (
    FollowUpEmailSender,
    ThankyouEmailSender,
)
from fighthealthinsurance.helpers.stripe_helpers import StripeWebhookHelper
from fighthealthinsurance.models import (
    Denial,
    FaxesToSend,
    FollowUpSched,
    InterestedProfessional,
    KnownNonFaxNumber,
    LostStripeSession,
    ScheduledEmail,
    StripeWebhookEvents,
)
from fighthealthinsurance.proconnector import send_proconnector_intro_email
from fighthealthinsurance.pro_signups import send_already_have_details_email
from fighthealthinsurance.scheduled_emails import (
    MAX_SEND_ATTEMPTS,
    EmailNotSentError,
    ScheduledEmailSender,
    send_again,
    unsent_emails,
)
from fighthealthinsurance.utils import EMAIL_SEND_RETRIES, send_fallback_email
from tests.mail_fakes import failing_mail_server

PATIENT = "patient@test-fhi.com"
DROPPED = smtplib.SMTPServerDisconnected("Connection unexpectedly closed")
NO_SUCH_USER = smtplib.SMTPRecipientsRefused({PATIENT: (550, b"no such user")})


def mail_server_down():
    """Every try at one email fails; the next email goes out."""
    return failing_mail_server(*[DROPPED] * (EMAIL_SEND_RETRIES + 1))


def sent_to_patient():
    return [m for m in mail.outbox if m.to == [PATIENT]]


def fail_to_send(send):
    with mail_server_down():
        try:
            send()
        except smtplib.SMTPServerDisconnected:
            pass  # Some callers let it through; others handle it.


def send_checkout_email(link="https://www.fighthealthinsurance.com/x"):
    fhi_emails.send_checkout_session_expired(None, PATIENT, link, "Fax")


def interested_professional():
    return InterestedProfessional.objects.create(name="Pat", email=PATIENT)


class KeepingUnsentEmailsTest(TestCase):
    def test_a_failed_email_is_kept_with_its_error(self):
        fail_to_send(send_checkout_email)
        kept = unsent_emails().get()
        self.assertEqual(
            (kept.to_email, kept.template_name, kept.last_error),
            (PATIENT, "checkout_session_expired", "Connection unexpectedly closed"),
        )

    def test_a_kept_email_is_not_sent_by_the_poller(self):
        fail_to_send(send_checkout_email)
        self.assertEqual(ScheduledEmailSender().find_candidates(), [])

    def test_an_email_that_goes_out_is_not_kept(self):
        send_checkout_email()
        self.assertFalse(ScheduledEmail.objects.exists())

    def test_each_kept_email_says_the_same_when_sent_again(self):
        """Covers that each one's context can be stored."""
        user = get_user_model().objects.create_user(
            username="pat", email=PATIENT, first_name="Pat"
        )
        invitation = {"practice_name": "Clinic", "inviter_name": "Dr. Crumpler"}
        senders = {
            "checkout": send_checkout_email,
            "activation": lambda: fhi_emails.send_verification_email(None, user),
            "practice invitation": lambda: (
                fhi_emails.send_professional_invitation_email(PATIENT, invitation)
            ),
            "account created": lambda: (
                fhi_emails.send_professional_created_email(PATIENT, invitation)
            ),
            "patient invitation": lambda: (
                PatientNotificationHelper.send_signup_invitation(PATIENT, "Dr. C", "1")
            ),
            "draft appeal": lambda: (
                PatientNotificationHelper.notify_of_draft_appeal(PATIENT, "Dr. C", "1")
            ),
            "coworker invitation": lambda: (
                ProfessionalNotificationHelper.send_signup_invitation(
                    PATIENT, "Dr. C", "1", "Clinic"
                )
            ),
            "repeat sign-up": lambda: (
                send_already_have_details_email(interested_professional())
            ),
        }
        for name, send in senders.items():
            with self.subTest(name):
                mail.outbox.clear()
                ScheduledEmail.objects.all().delete()
                with patch(
                    "fighthealthinsurance.utils.send_with_retries", side_effect=DROPPED
                ) as failed:
                    try:
                        send()
                    except smtplib.SMTPServerDisconnected:
                        pass
                first = failed.call_args.args[0]
                send_again(unsent_emails().get())
                (again,) = sent_to_patient()
                self.assertEqual(
                    (again.subject, again.body), (first.subject, first.body)
                )

    def test_emails_something_else_sends_again_are_not_kept(self):
        pro = interested_professional()
        denial = Denial.objects.create(
            denial_text="Denied", hashed_email="hash", raw_email=PATIENT
        )
        follow_up = FollowUpSched.objects.create(
            email=PATIENT, denial_id=denial, follow_up_date=datetime.date.today()
        )
        senders = {
            "password reset": lambda: (
                fhi_emails.send_password_reset_email(PATIENT, "token")
            ),
            "thank you": lambda: ThankyouEmailSender().dosend(pro),
            "introduction": lambda: send_proconnector_intro_email(pro, "Hi", "Body"),
            "follow-up": lambda: FollowUpEmailSender().dosend(follow_up),
        }
        for name, send in senders.items():
            with self.subTest(name):
                fail_to_send(send)
                self.assertEqual(sent_to_patient(), [])
                self.assertFalse(ScheduledEmail.objects.exists())

    def test_an_email_that_cannot_be_kept_still_raises_the_mail_servers_error(self):
        with mail_server_down(), self.assertRaises(smtplib.SMTPServerDisconnected):
            send_fallback_email(
                "Subject", "checkout_session_expired", {"link": object()}, PATIENT
            )
        self.assertFalse(ScheduledEmail.objects.exists())


class FaxFollowUpTest(TestCase):
    def setUp(self):
        KnownNonFaxNumber.objects.create(number="4255550134", label="Acme claims")
        fax = FaxesToSend.objects.create(
            hashed_email="hash",
            email=PATIENT,
            name="Pat",
            appeal_text="Appeal",
            destination="4255550134",
            paid=True,
        )
        with failing_mail_server(DROPPED), patch.object(
            fax_send_core, "send_fax_status_notification"
        ):
            fax_send_core.finalize_fax(fax, False, False)

    def test_sent_again_it_still_says_whose_number_it_was(self):
        send_again(unsent_emails().get())
        self.assertIn("the Acme claims phone line", sent_to_patient()[0].body)

    def test_sent_again_it_still_has_no_staff_copy(self):
        send_again(unsent_emails().get())
        self.assertEqual([m.to for m in mail.outbox], [[PATIENT]])


class SendAgainTest(TestCase):
    def setUp(self):
        fail_to_send(send_checkout_email)
        self.kept = unsent_emails().get()

    def test_it_is_marked_sent(self):
        send_again(self.kept)
        self.kept.refresh_from_db()
        self.assertTrue(self.kept.sent)
        self.assertIsNotNone(self.kept.sent_at)

    def test_it_is_sent_once_however_often_it_is_asked_for(self):
        send_again(self.kept)
        with self.assertRaises(EmailNotSentError):
            send_again(self.kept)
        self.assertEqual(len(sent_to_patient()), 1)

    def test_one_being_sent_now_is_left_alone(self):
        ScheduledEmail.objects.update(
            send_after=timezone.now() + datetime.timedelta(minutes=30)
        )
        with self.assertRaises(EmailNotSentError):
            send_again(self.kept)
        self.assertEqual(sent_to_patient(), [])

    def test_failing_again_it_stays_as_one_email_with_the_new_error(self):
        with failing_mail_server(NO_SUCH_USER):
            with self.assertRaises(smtplib.SMTPRecipientsRefused):
                send_again(self.kept)
        self.assertIn("no such user", unsent_emails().get().last_error)

    def test_it_can_be_tried_again_straight_after_failing(self):
        with mail_server_down(), self.assertRaises(smtplib.SMTPServerDisconnected):
            send_again(self.kept)
        send_again(self.kept)
        self.assertEqual(len(sent_to_patient()), 1)

    def test_a_blocked_address_is_not_marked_sent(self):
        with patch(
            "fighthealthinsurance.scheduled_emails.is_blocked_email", return_value=True
        ), self.assertRaises(EmailNotSentError):
            send_again(self.kept)
        self.assertEqual(unsent_emails().count(), 1)

    def test_a_scheduled_email_out_of_attempts_can_be_sent_at_once(self):
        ScheduledEmail.objects.update(attempts=MAX_SEND_ATTEMPTS - 1)
        with patch(
            "fighthealthinsurance.scheduled_emails.is_within_business_hours",
            return_value=True,
        ), mail_server_down():
            ScheduledEmailSender().dosend(scheduled_email_id=self.kept.pk)
        send_again(self.kept)
        self.assertEqual(len(sent_to_patient()), 1)


class KeptActivationEmailTest(TestCase):
    """Its link works only while its token is the person's current one."""

    def setUp(self):
        user = get_user_model().objects.create_user(username="pat", email=PATIENT)
        fail_to_send(lambda: fhi_emails.send_verification_email(None, user))
        self.kept = unsent_emails().get()
        self.tokens = VerificationToken.objects.filter(user=user)

    def assert_not_sent(self):
        with self.assertRaises(EmailNotSentError):
            send_again(self.kept)
        self.assertEqual(sent_to_patient(), [])

    def test_a_link_that_still_works_is_sent(self):
        send_again(self.kept)
        self.assertEqual(len(sent_to_patient()), 1)

    def test_a_replaced_link_is_not_sent(self):
        self.tokens.update(token="a-newer-token")
        self.assert_not_sent()

    def test_a_used_link_is_not_sent(self):
        self.tokens.all().delete()
        self.assert_not_sent()

    def test_an_expired_link_is_not_sent(self):
        self.tokens.update(expires_at=timezone.now() - datetime.timedelta(minutes=1))
        self.assert_not_sent()

    def test_staff_still_see_it_and_why_it_was_not_sent(self):
        self.tokens.all().delete()
        self.assert_not_sent()
        self.assertIn("Activation link was replaced", unsent_emails().get().last_error)


class StripeSendsTheEventAgainTest(TestCase):
    def deliver(self, session_id="cs_1", event_type="expired", **metadata):
        session = SimpleNamespace(
            id=session_id,
            customer_email=PATIENT,
            customer="cus_1",
            subscription="sub_1",
            metadata={"payment_type": "fax", "line_items": "[]", **metadata},
        )
        StripeWebhookHelper.handle_stripe_webhook(
            None,
            SimpleNamespace(
                id="evt_1",
                type=f"checkout.session.{event_type}",
                data=SimpleNamespace(object=session),
            ),
        )

    def deliver_and_fail(self, **kwargs):
        with mail_server_down(), self.assertRaises(smtplib.SMTPServerDisconnected):
            self.deliver(**kwargs)

    def event(self):
        return StripeWebhookEvents.objects.get(event_stripe_id="evt_1")

    def test_the_email_that_failed_goes_out(self):
        self.deliver_and_fail()
        self.deliver()
        (email,) = sent_to_patient()
        self.assertIn(LostStripeSession.objects.get().secure_token, email.body)
        self.assertTrue(self.event().success)

    def test_a_third_delivery_sends_nothing_more(self):
        self.deliver_and_fail()
        self.deliver()
        self.deliver()
        self.assertEqual(len(sent_to_patient()), 1)

    def test_failing_again_it_asks_stripe_for_another(self):
        self.deliver_and_fail()
        self.deliver_and_fail()
        self.deliver()
        self.assertEqual(len(sent_to_patient()), 1)
        self.assertFalse(unsent_emails().exists())

    def test_an_email_staff_already_sent_is_not_sent_twice(self):
        self.deliver_and_fail()
        send_again(unsent_emails().get())
        self.deliver()
        self.assertEqual(len(sent_to_patient()), 1)
        self.assertTrue(self.event().success)

    def test_an_email_staff_deleted_is_not_sent(self):
        self.deliver_and_fail()
        # Removing someone's data takes both of these.
        unsent_emails().delete()
        LostStripeSession.objects.all().delete()
        self.deliver()
        self.assertEqual(sent_to_patient(), [])
        self.assertFalse(LostStripeSession.objects.exists())

    def test_an_address_refused_for_good_is_left_to_staff(self):
        with failing_mail_server(NO_SUCH_USER):
            self.deliver()  # Returns, so Stripe gets a 200 and stops.
        self.assertEqual(unsent_emails().count(), 1)
        self.assertFalse(self.event().success)

    def test_an_event_that_failed_before_its_email_is_handled_from_the_start(self):
        with patch.object(
            LostStripeSession.objects, "create", side_effect=RuntimeError("no database")
        ), self.assertRaises(RuntimeError):
            self.deliver()
        self.deliver()
        self.assertEqual(len(sent_to_patient()), 1)

    def test_an_email_staff_send_during_a_retry_is_not_sent_twice(self):
        self.deliver_and_fail()

        def staff_send_it_first(reference):
            send_again(unsent_emails().get())
            raise EmailNotSentError("Already sent, or being sent now")

        with patch(
            "fighthealthinsurance.helpers.stripe_helpers.send_again_for",
            staff_send_it_first,
        ), self.assertRaises(EmailNotSentError):
            self.deliver()
        # Removing someone's data takes this, so a replay would email them.
        LostStripeSession.objects.all().delete()
        self.deliver()
        self.assertEqual(len(sent_to_patient()), 1)

    def test_a_checkout_email_that_could_not_be_kept_goes_out(self):
        with patch.object(
            ScheduledEmail.objects, "create", side_effect=RuntimeError("no database")
        ):
            self.deliver_and_fail()
        self.deliver()
        (email,) = sent_to_patient()
        self.assertIn(LostStripeSession.objects.get().secure_token, email.body)

    def test_an_event_still_being_handled_is_skipped(self):
        StripeWebhookEvents.objects.create(event_stripe_id="evt_1")
        self.deliver()
        self.assertEqual(sent_to_patient(), [])

    def paid_subscription(self):
        user = get_user_model().objects.create_user(username="pro", email=PATIENT)
        pro = ProfessionalUser.objects.create(user=user, active=False)
        domain = UserDomain.objects.create(
            name="clinic",
            visible_phone_number="4255550199",
            internal_phone_number="4255550199",
            active=False,
        )
        return {
            "event_type": "completed",
            "payment_type": "professional_domain_subscription",
            "domain_id": domain.pk,
            "professional_id": pro.pk,
        }

    def test_a_paid_subscriptions_activation_email_goes_out(self):
        paid = self.paid_subscription()
        self.deliver_and_fail(**paid)
        self.deliver(**paid)
        (email,) = sent_to_patient()
        self.assertEqual(email.subject, "Activate your account.")

    def replace_the_link_and_redeliver(self):
        paid = self.paid_subscription()
        self.deliver_and_fail(**paid)
        VerificationToken.objects.update(token="a-newer-token")
        self.deliver(**paid)

    def test_a_kept_activation_email_with_a_replaced_link_stays_unsent(self):
        self.replace_the_link_and_redeliver()
        self.assertEqual(sent_to_patient(), [])
        self.assertEqual(unsent_emails().count(), 1)

    def test_a_replaced_activation_link_does_not_fail_the_event(self):
        self.replace_the_link_and_redeliver()
        self.assertTrue(self.event().success)

    def expired_subscription_email_kept(self):
        expired = {**self.paid_subscription(), "event_type": "expired"}
        # Stripe's metadata is text, and this session's is stored as JSON.
        expired["domain_id"] = str(expired["domain_id"])
        self.deliver_and_fail(**expired)
        self.assertEqual(unsent_emails().count(), 1)
        return expired

    def pay_in_another_checkout(self):
        UserDomain.objects.update(active=True, stripe_subscription_id="sub_2")

    def test_an_expired_checkout_paid_for_since_is_not_emailed_about(self):
        expired = self.expired_subscription_email_kept()
        self.pay_in_another_checkout()
        self.deliver(**expired)
        self.assertEqual(sent_to_patient(), [])

    def test_the_kept_email_of_a_checkout_paid_for_since_is_dropped(self):
        expired = self.expired_subscription_email_kept()
        self.pay_in_another_checkout()
        self.deliver(**expired)
        self.assertFalse(unsent_emails().exists())
        self.assertTrue(self.event().success)

    def test_a_professional_with_an_active_domain_is_not_emailed_about_it(self):
        expired = self.expired_subscription_email_kept()
        ProfessionalDomainRelation.objects.create(
            professional=ProfessionalUser.objects.get(),
            domain=UserDomain.objects.create(name="other clinic", active=True),
            pending_domain_relation=False,
        )
        self.deliver(**expired)
        self.assertEqual(sent_to_patient(), [])

    def test_an_expired_checkout_still_unpaid_is_emailed_about(self):
        expired = self.expired_subscription_email_kept()
        self.deliver(**expired)
        self.assertEqual(len(sent_to_patient()), 1)

    def test_an_activation_email_that_could_not_be_kept_goes_out(self):
        paid = self.paid_subscription()
        with patch.object(
            ScheduledEmail.objects, "create", side_effect=RuntimeError("no database")
        ):
            self.deliver_and_fail(**paid)
        self.deliver(**paid)
        (email,) = sent_to_patient()
        self.assertIn(VerificationToken.objects.get().token, email.body)

    def test_an_activation_link_sent_before_the_event_keeps_working(self):
        paid = self.paid_subscription()
        fhi_emails.send_verification_email(None, get_user_model().objects.get())
        link = VerificationToken.objects.get().token
        with patch.object(
            fhi_emails, "send_verification_email", side_effect=RuntimeError("no user")
        ), self.assertRaises(RuntimeError):
            self.deliver(**paid)
        self.deliver(**paid)
        self.assertEqual(VerificationToken.objects.get().token, link)
        self.assertEqual(len(sent_to_patient()), 1)


class UnsentEmailsPageTest(TestCase):
    URL = reverse("unsent_emails")

    def setUp(self):
        # Staff without the Django admin's permissions, as for the other tools.
        self.client.force_login(
            get_user_model().objects.create_user(
                username="staff", password="pw123", is_staff=True
            )
        )
        for _ in range(2):
            fail_to_send(send_checkout_email)
        self.kept, self.other = unsent_emails().order_by("pk")

    def send(self, **data):
        response = self.client.post(self.URL, data, follow=True)
        return [str(m) for m in get_messages(response.wsgi_request)]

    def test_the_dashboard_links_to_it_with_how_many_wait(self):
        response = self.client.get(reverse("staff_dashboard"))
        self.assertContains(response, f'href="{self.URL}"')
        self.assertContains(response, "Emails That Didn't Send (2 waiting)")

    def test_it_says_who_each_was_for_and_why_it_failed(self):
        response = self.client.get(self.URL)
        self.assertContains(response, PATIENT)
        self.assertContains(response, "Connection unexpectedly closed")

    def test_only_the_ticked_email_is_sent(self):
        messages = self.send(
            send="ticked", email=self.kept.pk, shown=[self.kept.pk, self.other.pk]
        )
        self.assertEqual(messages, ["Sent: 1."])
        self.assertEqual(unsent_emails().get(), self.other)

    def test_all_on_the_page_can_be_sent_at_once(self):
        messages = self.send(send="page", shown=[self.kept.pk, self.other.pk])
        self.assertEqual(messages, ["Sent: 2."])
        self.assertContains(self.client.get(self.URL), "Every email has gone out.")

    def test_ticking_none_sends_none(self):
        messages = self.send(send="ticked", shown=[self.kept.pk, self.other.pk])
        self.assertEqual(messages, ["Tick the emails to send first."])
        self.assertEqual(sent_to_patient(), [])


class UnsentEmailAdminTest(TestCase):
    URL = reverse("admin:fighthealthinsurance_scheduledemail_changelist")

    def setUp(self):
        self.client.force_login(
            get_user_model().objects.create_superuser(
                username="admin", password="pw123", email="admin@test-fhi.com"
            )
        )
        fail_to_send(send_checkout_email)
        self.kept = unsent_emails().get()
        self.scheduled = ScheduledEmail.objects.create(
            to_email=PATIENT, subject="Later", template_name="proconnector_intro"
        )

    def send_again(self, *emails):
        response = self.client.post(
            self.URL,
            {
                "action": "send_selected_again",
                "_selected_action": [e.pk for e in emails],
            },
            follow=True,
        )
        return [str(m) for m in get_messages(response.wsgi_request)]

    def test_each_state_lists_its_own_emails(self):
        sent = ScheduledEmail.objects.create(
            to_email=PATIENT, subject="Gone", template_name="x", sent=True
        )
        for state, email in {
            "unsent": self.kept,
            "scheduled": self.scheduled,
            "sent": sent,
        }.items():
            with self.subTest(state):
                response = self.client.get(self.URL, {"state": state})
                self.assertEqual(list(response.context["cl"].queryset), [email])

    def test_the_chosen_email_is_sent(self):
        self.assertEqual(self.send_again(self.kept), ["Sent: 1."])
        self.assertEqual(len(sent_to_patient()), 1)

    def test_an_email_waiting_for_its_time_is_skipped(self):
        (message,) = self.send_again(self.scheduled)
        self.assertIn("Skipped: 1", message)
        self.assertEqual(sent_to_patient(), [])

    def test_one_that_fails_again_does_not_stop_the_rest(self):
        fail_to_send(lambda: send_checkout_email("https://www.example.org/second"))
        with failing_mail_server(NO_SUCH_USER):
            messages = self.send_again(*unsent_emails())
        self.assertEqual(
            messages, ["Sent: 1.", "Not sent: 1. Each one's last error says why."]
        )

    def test_a_long_selection_is_sent_in_parts(self):
        fail_to_send(send_checkout_email)
        with patch("fighthealthinsurance.scheduled_emails.SEND_AGAIN_LIMIT", 1):
            messages = self.send_again(*unsent_emails())
        self.assertEqual(
            messages, ["Sent: 1.", "Not tried yet: 1. Run this again for them."]
        )

    def test_an_emails_own_page_opens(self):
        url = reverse(
            "admin:fighthealthinsurance_scheduledemail_change", args=[self.kept.pk]
        )
        page = self.client.get(url)
        self.assertContains(page, "Connection unexpectedly closed")
        self.assertNotContains(page, self.kept.context["link"])
