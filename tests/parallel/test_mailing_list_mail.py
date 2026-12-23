"""Test the mailing list mail admin page functionality"""

import smtplib

from django.contrib.auth import get_user_model
from django.test import Client, SimpleTestCase, TestCase
from unittest.mock import patch, MagicMock

from fighthealthinsurance.forms import SendMailingListMailForm
from fighthealthinsurance.models import MailingListSubscriber
from fighthealthinsurance.utils import (
    MAX_LOGGED_ERROR_CHARS,
    describe_error_for_logging,
    mask_email_for_logging,
)

User = get_user_model()


class TestMaskEmailForLogging(TestCase):
    """Test the mask_email_for_logging utility function."""

    def test_mask_normal_email(self):
        """Test masking a normal email address."""
        result = mask_email_for_logging("holden.karau@gmail.com")
        self.assertEqual(result, "h*****@gmail.com")

    def test_mask_short_local_part(self):
        """Test masking an email with a single character local part."""
        result = mask_email_for_logging("a@example.com")
        self.assertEqual(result, "a*****@example.com")

    def test_mask_invalid_email_no_at(self):
        """Test handling of invalid email without @."""
        result = mask_email_for_logging("invalidemail")
        self.assertEqual(result, "***invalid***")

    def test_mask_empty_email(self):
        """Test handling of empty email."""
        result = mask_email_for_logging("")
        self.assertEqual(result, "***invalid***")

    def test_mask_none_email(self):
        """Test handling of None email."""
        result = mask_email_for_logging(None)
        self.assertEqual(result, "***invalid***")


class TestDescribeErrorForLogging(SimpleTestCase):
    def test_every_address_in_the_message_is_masked(self):
        error = ValueError("<jane.doe@gmail.com> refused, cc 'o.b+x@mail.example.org'")
        self.assertEqual(
            describe_error_for_logging(error),
            "ValueError: <j*****@gmail.com> refused, cc 'o*****@mail.example.org'",
        )

    def test_a_mailbox_named_without_its_domain_is_masked(self):
        # A reply over two lines, which smtplib shows with an escaped break.
        reply = b"no user Jane.Doe\njane.doe+fhi is unknown"
        self.assertEqual(
            describe_error_for_logging(
                smtplib.SMTPDataError(550, reply), "jane.doe+fhi@gmail.com"
            ),
            "SMTPDataError: (550, b'no user J***** j***** is unknown')",
        )

    def test_a_mailbox_the_error_lists_as_refused_is_masked(self):
        refused = {"jane.doe@gmail.com": (550, b"no such user jane.doe")}
        self.assertEqual(
            describe_error_for_logging(smtplib.SMTPRecipientsRefused(refused)),
            "SMTPRecipientsRefused: "
            "{'j*****@gmail.com': (550, b'no such user j*****')}",
        )

    def test_a_message_over_several_lines_becomes_one(self):
        self.assertEqual(
            describe_error_for_logging(ValueError("first\n  second")),
            "ValueError: first second",
        )

    def test_an_error_without_a_message_is_its_type(self):
        self.assertEqual(describe_error_for_logging(TimeoutError()), "TimeoutError")

    def test_a_long_message_is_cut(self):
        self.assertEqual(
            describe_error_for_logging(ValueError("x" * 5000)),
            "ValueError: " + "x" * MAX_LOGGED_ERROR_CHARS + "...",
        )


class TestSendMailingListMailForm(TestCase):
    """Test the SendMailingListMailForm validation."""

    def test_form_valid_with_all_fields(self):
        """Test that form is valid with all required fields."""
        form = SendMailingListMailForm(
            data={
                "subject": "Test Subject",
                "html_content": "<p>Test HTML content</p>",
                "text_content": "Test plain text content",
                "test_email": "test@example.com",
            }
        )
        self.assertTrue(form.is_valid())

    def test_form_valid_without_test_email(self):
        """Test that form is valid without optional test_email."""
        form = SendMailingListMailForm(
            data={
                "subject": "Test Subject",
                "html_content": "<p>Test HTML content</p>",
                "text_content": "Test plain text content",
            }
        )
        self.assertTrue(form.is_valid())

    def test_form_invalid_missing_subject(self):
        """Test that form is invalid without subject."""
        form = SendMailingListMailForm(
            data={
                "html_content": "<p>Test HTML content</p>",
                "text_content": "Test plain text content",
            }
        )
        self.assertFalse(form.is_valid())
        self.assertIn("subject", form.errors)

    def test_form_invalid_missing_html_content(self):
        """Test that form is invalid without HTML content."""
        form = SendMailingListMailForm(
            data={
                "subject": "Test Subject",
                "text_content": "Test plain text content",
            }
        )
        self.assertFalse(form.is_valid())
        self.assertIn("html_content", form.errors)

    def test_form_invalid_missing_text_content(self):
        """Test that form is invalid without text content."""
        form = SendMailingListMailForm(
            data={
                "subject": "Test Subject",
                "html_content": "<p>Test HTML content</p>",
            }
        )
        self.assertFalse(form.is_valid())
        self.assertIn("text_content", form.errors)

    def test_form_invalid_bad_test_email(self):
        """Test that form is invalid with bad email format."""
        form = SendMailingListMailForm(
            data={
                "subject": "Test Subject",
                "html_content": "<p>Test HTML content</p>",
                "text_content": "Test plain text content",
                "test_email": "not-an-email",
            }
        )
        self.assertFalse(form.is_valid())
        self.assertIn("test_email", form.errors)


class TestSendMailingListMailView(TestCase):
    """Test the SendMailingListMailView."""

    fixtures = ["./fighthealthinsurance/fixtures/initial.yaml"]

    def setUp(self):
        """Set up test client and staff user."""
        self.client = Client()
        self.staff_user = User.objects.create_user(
            username="staffuser",
            password="testpass123",
            email="staff@example.com",
            is_staff=True,
        )
        self.regular_user = User.objects.create_user(
            username="regularuser",
            password="testpass123",
            email="regular@example.com",
            is_staff=False,
        )

    def test_access_denied_for_anonymous_user(self):
        """Test that anonymous users are redirected to login."""
        response = self.client.get("/timbit/help/send_mailing_list_mail")
        # Staff member required redirects to login
        self.assertIn(response.status_code, [302, 403])

    def test_access_denied_for_regular_user(self):
        """Test that regular users are denied access."""
        self.client.login(username="regularuser", password="testpass123")
        response = self.client.get("/timbit/help/send_mailing_list_mail")
        # Non-staff users should be denied or redirected
        self.assertIn(response.status_code, [302, 403])

    def test_access_granted_for_staff_user(self):
        """Test that staff users can access the page."""
        self.client.login(username="staffuser", password="testpass123")
        response = self.client.get("/timbit/help/send_mailing_list_mail")
        self.assertEqual(response.status_code, 200)

    def test_page_shows_subscriber_count(self):
        """Test that the page shows the subscriber count."""
        # Create some test subscribers
        MailingListSubscriber.objects.create(email="sub1@example.com", name="Sub 1")
        MailingListSubscriber.objects.create(email="sub2@example.com", name="Sub 2")

        self.client.login(username="staffuser", password="testpass123")
        response = self.client.get("/timbit/help/send_mailing_list_mail")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "2")  # subscriber count

    def test_subscriber_count_dedupes_by_email(self):
        """Duplicate signups count once, matching what the actor sends."""
        MailingListSubscriber.objects.create(email="dupe@example.com")
        MailingListSubscriber.objects.create(email="DUPE@example.com")
        MailingListSubscriber.objects.create(email="other@example.com")

        self.client.login(username="staffuser", password="testpass123")
        response = self.client.get("/timbit/help/send_mailing_list_mail")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["recipient_count"], 2)

    # ray_cluster_available is forced True to model production. Without a
    # cluster the view returns 503 rather than auto-initing a local Ray cluster
    # in the web process just to send staff mail.
    @patch("fighthealthinsurance.staff_views.ray_cluster_available", return_value=True)
    @patch("fighthealthinsurance.staff_views.mailing_list_actor_ref")
    @patch("fighthealthinsurance.staff_views.ray")
    def test_form_submission_test_email(
        self, mock_ray, mock_actor_ref, mock_cluster_available
    ):
        """Test form submission with test email."""
        # Mock the ray actor
        mock_actor = MagicMock()
        mock_actor_ref.get = mock_actor
        mock_actor.send_mailing_list_email.remote.return_value = "future"
        mock_ray.get.return_value = (1, 0, 0)

        self.client.login(username="staffuser", password="testpass123")
        response = self.client.post(
            "/timbit/help/send_mailing_list_mail",
            data={
                "subject": "Test Subject",
                "html_content": "<p>Test HTML</p>",
                "text_content": "Test text",
                "test_email": "test@example.com",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Test email sent successfully")


class TestStaffDashboardView(TestCase):
    """Test the StaffDashboardView."""

    fixtures = ["./fighthealthinsurance/fixtures/initial.yaml"]

    def setUp(self):
        """Set up test client and users."""
        self.client = Client()
        self.staff_user = User.objects.create_user(
            username="staffuser",
            password="testpass123",
            email="staff@example.com",
            is_staff=True,
        )
        self.regular_user = User.objects.create_user(
            username="regularuser",
            password="testpass123",
            email="regular@example.com",
            is_staff=False,
        )

    def test_access_denied_for_anonymous_user(self):
        """Test that anonymous users are redirected to login."""
        response = self.client.get("/timbit/help/")
        self.assertIn(response.status_code, [302, 403])

    def test_access_denied_for_regular_user(self):
        """Test that regular users are denied access."""
        self.client.login(username="regularuser", password="testpass123")
        response = self.client.get("/timbit/help/")
        self.assertIn(response.status_code, [302, 403])

    def test_access_granted_for_staff_user(self):
        """Test that staff users can access the dashboard."""
        self.client.login(username="staffuser", password="testpass123")
        response = self.client.get("/timbit/help/")
        self.assertEqual(response.status_code, 200)

    def test_dashboard_contains_key_links(self):
        """Test that the dashboard contains links to key staff views."""
        self.client.login(username="staffuser", password="testpass123")
        response = self.client.get("/timbit/help/")
        self.assertEqual(response.status_code, 200)
        # Check for key sections and links
        self.assertContains(response, "Staff Dashboard")
        self.assertContains(response, "Send Mailing List Email")
        self.assertContains(response, "Send Interested Professional Email")
        self.assertContains(response, "Activate Pro User")
        self.assertContains(response, "Enable Beta Features")
        self.assertContains(response, "Charts")
