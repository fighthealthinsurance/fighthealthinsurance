"""The site hashes passwords with Argon2, though the tests do not.

The test settings put a fast hasher first (``_TestBase`` in settings.py), so
no other test runs the site's own.
"""

from django.contrib.auth.hashers import check_password, identify_hasher, make_password
from django.test import SimpleTestCase, override_settings

from fighthealthinsurance.settings import Base


@override_settings(PASSWORD_HASHERS=Base.PASSWORD_HASHERS)
class SitePasswordHashersTest(SimpleTestCase):
    def test_a_new_password_is_hashed_with_argon2(self):
        self.assertEqual(identify_hasher(make_password("a-password")).algorithm, "argon2")

    def test_the_right_password_is_accepted(self):
        self.assertTrue(check_password("a-password", make_password("a-password")))

    def test_the_wrong_password_is_refused(self):
        self.assertFalse(check_password("another", make_password("a-password")))
