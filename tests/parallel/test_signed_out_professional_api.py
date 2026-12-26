"""The professional API's appeal routes answer a signed-out caller with a 403.

Each works on the caller's own appeals, so with nobody signed in there is
nothing to look up, and the lookup itself used to fail with a server error.
"""

from django.contrib.auth import get_user_model
from django.test import override_settings
from rest_framework import status
from rest_framework.test import APITestCase

SIGNED_IN_ONLY = [
    ("get", "/ziggy/rest/appeals/"),
    ("get", "/ziggy/rest/appeals/1/"),
    ("get", "/ziggy/rest/appeals/stats/"),
    ("get", "/ziggy/rest/appeals/search/"),
    ("post", "/ziggy/rest/appeals/send_fax/"),
    ("post", "/ziggy/rest/appeals/assemble_appeal/"),
    ("get", "/ziggy/rest/appeal_attachments/?appeal_id=1"),
    ("get", "/ziggy/rest/prior-auth/"),
    ("post", "/ziggy/rest/prior-auth/"),
    ("get", "/ziggy/rest/prior-auth/1/proposals/"),
]


@override_settings(FIGHT_PAPERWORK_ENABLED=True)
class SignedOutProfessionalApiTest(APITestCase):
    def test_signed_out_callers_get_a_403(self):
        for method, url in SIGNED_IN_ONLY:
            with self.subTest(method=method, url=url):
                response = getattr(self.client, method)(url, {}, format="json")
                self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_a_signed_in_caller_still_lists_their_appeals(self):
        user = get_user_model().objects.create_user(
            username="appeal-lister", password="test-pass-1"
        )
        self.client.force_login(user)
        response = self.client.get("/ziggy/rest/appeals/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.json(), [])
