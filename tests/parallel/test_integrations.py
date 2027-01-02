"""The staff Integrations page and dashboard figures (integrations.py)."""

import os
import smtplib
from io import StringIO
from unittest.mock import AsyncMock, patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from fighthealthinsurance import integrations
from fighthealthinsurance.models import IntegrationCheck, USPSTFRecommendation
from fighthealthinsurance.uspstf_api import USPSTFClient, USPSTFError, USPSTFKeyError

User = get_user_model()

SMTP = override_settings(
    EMAIL_BACKEND="django.core.mail.backends.smtp.EmailBackend",
    EMAIL_HOST="mail.invalid",
    EMAIL_HOST_USER="support",
    EMAIL_HOST_PASSWORD="smtp-password-never-shown",
)
COUNTS = "fighthealthinsurance.cms_coverage_api.count_coverage_policies"
SMTP_OPEN = "django.core.mail.backends.smtp.EmailBackend.open"


def _row(key):
    return next(
        r for r in integrations.integration_states() if r["integration"].key == key
    )


def _with_key(value="uspstf-key-never-shown"):
    return patch.dict(os.environ, {"USPSTF_API_KEY": value})


def _synced(when=None):
    USPSTFRecommendation.objects.create(
        uspstf_id="101", title="Live", grade="A", last_synced=when or timezone.now()
    )


class IntegrationStatesTest(TestCase):
    def test_uspstf_without_a_key_is_missing(self):
        row = _row("uspstf")
        self.assertEqual(
            (row["state"], row["detail"]), ("missing", "Not set: USPSTF_API_KEY.")
        )

    def _checked_with(self, outcome):
        with (
            _with_key(),
            patch.object(USPSTFClient, "fetch", AsyncMock(side_effect=outcome)),
            patch(COUNTS, AsyncMock(return_value=(1, 1))),
        ):
            integrations.run_live_checks()
            return _row("uspstf")

    def test_a_key_uspstf_refuses_is_missing(self):
        self.assertEqual(
            self._checked_with(USPSTFKeyError("refused"))["state"], "missing"
        )

    def test_uspstf_being_down_is_failing(self):
        self.assertEqual(self._checked_with(USPSTFError("down"))["state"], "failing")

    def test_a_good_key_that_never_synced_is_failing(self):
        row = self._checked_with([[{"id": "1"}]])
        self.assertEqual(row["state"], "failing")
        self.assertIn("sync_uspstf", row["detail"])

    def test_a_good_key_and_a_recent_sync_is_working(self):
        _synced()
        self.assertEqual(self._checked_with([[{"id": "1"}]])["state"], "ok")

    def test_an_old_sync_is_failing(self):
        _synced(timezone.now() - integrations.USPSTF_STALE_AFTER * 2)
        self.assertEqual(self._checked_with([[{"id": "1"}]])["state"], "failing")

    def test_an_optional_service_with_nothing_set_is_off(self):
        with patch.dict(os.environ, {"NICE_API_KEY": ""}):
            self.assertEqual(_row("nice")["state"], "off")

    @override_settings(RENTAHUMAN_API_KEY="k", RENTAHUMAN_WEBHOOK_SECRET="")
    def test_an_optional_service_half_set_up_is_missing(self):
        with patch.dict(os.environ, {"RENTAHUMAN_WEBHOOK_SECRET": ""}):
            row = _row("rentahuman")
        self.assertEqual(
            (row["state"], row["detail"]),
            ("missing", "Not set: RENTAHUMAN_WEBHOOK_SECRET."),
        )

    def test_a_server_that_does_not_use_smtp_has_no_email_check(self):
        self.assertEqual(_row("email")["state"], "off")


@SMTP
class EmailLoginCheckTest(TestCase):
    def _state(self, **open_mock):
        with (
            patch(SMTP_OPEN, **open_mock) as opened,
            patch(COUNTS, AsyncMock(return_value=(1, 1))),
        ):
            integrations.run_live_checks()
        self.assertEqual(opened.call_count, 1)
        return _row("email")

    def test_a_login_that_works_is_working(self):
        self.assertEqual(self._state(return_value=True)["state"], "ok")

    def test_a_refused_login_is_missing_and_never_quotes_the_server(self):
        row = self._state(
            side_effect=smtplib.SMTPAuthenticationError(535, b"bad user support")
        )
        self.assertEqual(
            (row["state"], row["detail"]),
            ("missing", "The email server refused our login (code 535)."),
        )

    def test_a_server_that_does_not_answer_is_failing(self):
        self.assertEqual(self._state(side_effect=TimeoutError())["state"], "failing")

    @override_settings(EMAIL_HOST_PASSWORD="")
    def test_no_password_is_missing_without_connecting(self):
        # Django skips the login when there is no password, so an open
        # connection would prove nothing.
        with (
            patch.dict(os.environ, {"EMAIL_HOST_PASSWORD": ""}),
            patch(SMTP_OPEN) as opened,
            patch(COUNTS, AsyncMock(return_value=(1, 1))),
        ):
            integrations.run_live_checks()
            row = _row("email")
        self.assertEqual(row["detail"], "Not set: EMAIL_HOST_PASSWORD.")
        opened.assert_not_called()


class CoveragePolicyCountsTest(TestCase):
    def test_a_failed_count_keeps_the_last_figures(self):
        with patch(COUNTS, AsyncMock(side_effect=[(316, 850), None])):
            integrations.run_live_checks()
            integrations.run_live_checks()
        counts = integrations.coverage_policy_counts()
        self.assertEqual((counts["ncds"], counts["lcds"]), (316, 850))
        self.assertEqual(_row("cms_coverage")["state"], "failing")


class IntegrationsPageTest(TestCase):
    def setUp(self):
        User.objects.create_user(username="staff", password="pw123", is_staff=True)
        self.client.login(username="staff", password="pw123")

    def test_anonymous_user_is_redirected_to_login(self):
        self.client.logout()
        response = self.client.get(reverse("staff_integrations"))
        self.assertEqual(response.status_code, 302)

    @SMTP
    def test_the_page_lists_everything_and_shows_no_secret(self):
        with (
            _with_key(),
            patch.object(
                USPSTFClient, "fetch", AsyncMock(side_effect=USPSTFError("x"))
            ),
            patch(SMTP_OPEN, return_value=True),
            patch(COUNTS, AsyncMock(return_value=(316, 850))),
        ):
            body = self.client.get(reverse("staff_integrations")).content.decode()
        for integration in integrations.INTEGRATIONS:
            self.assertIn(integration.label, body)
        self.assertIn("Logged in to the email server.", body)
        self.assertNotIn("never-shown", body)

    def test_the_dashboard_shows_counts_and_what_is_missing(self):
        IntegrationCheck.objects.create(
            key="cms_coverage",
            state="ok",
            checked_at=timezone.now(),
            data={"ncds": 316, "lcds": 850},
            data_at=timezone.now(),
        )
        with patch.object(integrations, "run_live_checks") as live:
            response = self.client.get(reverse("staff_dashboard"))
        live.assert_not_called()
        self.assertContains(response, f'href="{reverse("staff_integrations")}"')
        self.assertContains(response, "USPSTF preventive services: missing")
        self.assertContains(response, "<dd>316</dd>", html=True)
        self.assertContains(response, "<dd>850</dd>", html=True)

    def test_the_dashboard_says_when_nothing_was_counted_yet(self):
        self.assertContains(
            self.client.get(reverse("staff_dashboard")), "not counted yet"
        )


class StartupWarningTest(TestCase):
    def _warnings(self, **env):
        with (
            patch.dict(os.environ, env),
            patch.object(integrations, "_startup_warning_emitted", False),
            patch.object(integrations.logger, "warning") as warning,
        ):
            integrations.warn_if_integrations_missing()
        return [call.args[0] for call in warning.call_args_list]

    def test_a_deployment_without_the_uspstf_key_warns(self):
        (message,) = self._warnings(FHI_DEPLOYED="1")
        self.assertIn("USPSTF_API_KEY", message)

    def test_a_local_run_does_not(self):
        self.assertEqual(
            self._warnings(FHI_DEPLOYED="", KUBERNETES_SERVICE_HOST=""), []
        )


class RefreshIntegrationsCommandTest(TestCase):
    def _synced_by_command(self):
        with (
            _with_key(),
            patch.object(
                USPSTFClient, "sync_recommendations", AsyncMock(return_value=1)
            ) as sync,
            patch.object(integrations, "run_live_checks"),
        ):
            call_command("refresh_integrations", stdout=StringIO())
        return sync.await_count

    def test_it_syncs_uspstf_when_never_synced(self):
        self.assertEqual(self._synced_by_command(), 1)

    def test_it_leaves_a_recent_sync_alone(self):
        _synced()
        self.assertEqual(self._synced_by_command(), 0)

    def test_the_cronjob_is_deployed_and_runs_it(self):
        from django.conf import settings

        def read(path):
            with open(os.path.join(settings.BASE_DIR, path)) as f:
                return f.read()

        self.assertIn("k8s/refresh-integrations-cronjob.yaml", read("scripts/build.sh"))
        self.assertIn(
            "REFRESH_INTEGRATIONS", read("k8s/refresh-integrations-cronjob.yaml")
        )
        self.assertIn("manage.py refresh_integrations", read("scripts/start-server.sh"))
