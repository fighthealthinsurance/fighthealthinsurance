"""#1441: the paperwork REST routes answered a logged-out request with a 500.

Every viewset below ran with DRF's default permissions, so an anonymous
request reached `PatientUser.objects.get(user=AnonymousUser)` inside
`filter_to_allowed_appeals` / `filter_to_allowed_denials`, which only catches
`DoesNotExist`, and raised `TypeError` instead. A logged-out request has to be
refused, not crashed.
"""

from django.test import TestCase, override_settings
from rest_framework.test import APIClient


@override_settings(FIGHT_PAPERWORK_ENABLED=True)
class AnonymousPaperworkRoutesTests(TestCase):
    def setUp(self) -> None:
        self.client = APIClient()

    def test_anonymous_requests_are_refused_not_crashed(self) -> None:
        for url in (
            "/ziggy/rest/appeals/",
            "/ziggy/rest/appeals/1/",
            "/ziggy/rest/appeals/stats/",
            "/ziggy/rest/appeals/absolute_stats/",
            "/ziggy/rest/appeals/get_full_details/",
            "/ziggy/rest/denials/1/",
            "/ziggy/rest/appeal_attachments/1/",
        ):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertIn(response.status_code, (401, 403), url)
