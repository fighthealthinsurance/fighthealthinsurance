from django.test import TestCase, override_settings
from rest_framework.test import APIClient
from django.urls import reverse
from django.contrib.auth.models import User
from fighthealthinsurance.models import Appeal
from fhi_users.models import (
    UserDomain,
    PatientUser,
    ProfessionalUser,
    ProfessionalDomainRelation,
)
from django.core.files.uploadedfile import SimpleUploadedFile


@override_settings(FIGHT_PAPERWORK_ENABLED=True)
class AppealFileViewTest(TestCase):
    def setUp(self):
        # Note: we need to use APIClient here not just regular client since we use the rest APIs
        # to setup a number of the users.
        self.client = APIClient()
        # Create the initial provider user has domain access
        professional_create_url = reverse("professional_user-list")
        self.domain = "newdomain"
        self.user_password = "newLongerPasswordMagicCheetoCheeto123"
        data = {
            "user_signup_info": {
                "username": "newprouser_domain_admin@example.com",
                "password": self.user_password,
                "email": "newprouser_domain_admin@example.com",
                "first_name": "New",
                "last_name": "User",
                "domain_name": self.domain,
                "visible_phone_number": "1234567891",
                "continue_url": "http://example.com/continue",
            },
            "make_new_domain": True,
            "skip_stripe": True,
            "user_domain": {
                "name": self.domain,
                "visible_phone_number": "1234567891",
                "internal_phone_number": "0987654322",
                "display_name": "New Domain",
                "country": "USA",
                "state": "CA",
                "city": "New City",
                "address1": "456 New St",
                "zipcode": "67890",
            },
        }
        response = self.client.post(professional_create_url, data, format="json")
        self.assertIn(response.status_code, range(200, 300))
        # Activate the domain, normally triggered by stripe webhook
        domain = UserDomain.objects.get(name=self.domain)
        domain.active = True
        domain.save()
        # Create a second provider user in same domain (should not have access)
        data = {
            "user_signup_info": {
                "username": "newprouser_unrelated@example.com",
                "password": self.user_password,
                "email": "newprouser_unrelated@example.com",
                "first_name": "New",
                "last_name": "User",
                "domain_name": self.domain,
                "visible_phone_number": "1234567891",
                "continue_url": "http://example.com/continue",
            },
            "make_new_domain": False,
        }
        response = self.client.post(professional_create_url, data, format="json")
        self.assertIn(response.status_code, range(200, 300))
        # Create a third provider user in same domain (this one creates the appeal so should have access)
        data = {
            "user_signup_info": {
                "username": "newprouser_creator@example.com",
                "password": self.user_password,
                "email": "newprouser_creator@example.com",
                "first_name": "New",
                "last_name": "User",
                "domain_name": self.domain,
                "visible_phone_number": "1234567891",
                "continue_url": "http://example.com/continue",
            },
            "make_new_domain": False,
        }
        response = self.client.post(professional_create_url, data, format="json")
        self.assertIn(response.status_code, range(200, 300))
        # Create the initial patient user in same domainm (should have access)
        create_patient_url = reverse("patient_user-list")
        initial_patient_data = {
            "username": "initiial_patient@example.com",
            "password": self.user_password,
            "email": "intiial_patient@example.com",
            "provider_phone_number": "1234567890",
            "country": "USA",
            "state": "CA",
            "city": "Test City",
            "address1": "123 Test St",
            "address2": "",
            "zipcode": "12345",
            "domain_name": self.domain,
        }
        response = self.client.post(
            create_patient_url, initial_patient_data, format="json"
        )
        # Activate the primary patient
        ipu = PatientUser.objects.get(
            user=User.objects.get(email="intiial_patient@example.com")
        )
        ipu.active = True
        ipu.user.is_active = True
        ipu.user.save()
        ipu.save()
        self.assertIn(response.status_code, range(200, 300))
        # Create a second patient user in the same domain (should not have access)
        second_patient_data = {
            "username": "secondary_patient@example.com",
            "password": self.user_password,
            "email": "secondary_patient@example.com",
            "provider_phone_number": "1234567890",
            "country": "USA",
            "state": "CA",
            "city": "Test City",
            "address1": "123 Test St",
            "address2": "",
            "zipcode": "12345",
            "domain_name": self.domain,
        }
        response = self.client.post(
            create_patient_url, second_patient_data, format="json"
        )
        self.assertIn(response.status_code, range(200, 300))
        # Activate the secondary patient
        spu = PatientUser.objects.get(
            user=User.objects.get(email="secondary_patient@example.com")
        )
        spu.active = True
        spu.user.is_active = True
        spu.user.save()
        spu.save()
        # Get the pro user
        self._professional_user = User.objects.get(
            email="newprouser_creator@example.com"
        )
        self._professional_user.is_active = True
        self._professional_user.save()
        self.professional_user = ProfessionalUser.objects.get(
            user=self._professional_user
        )
        self.professional_user.active = True
        self.professional_user.save()
        self.professional_user_domain_relation = ProfessionalDomainRelation.objects.get(
            professional=self.professional_user, domain__name=self.domain
        )
        self.professional_user_domain_relation.pending_domain_relation = False
        self.professional_user_domain_relation.save()

        # Activate the domain admin
        self._professional_user_domain_admin = User.objects.get(
            email="newprouser_domain_admin@example.com"
        )
        self._professional_user_domain_admin.is_active = True
        self._professional_user_domain_admin.save()
        self.professional_user_domain_admin = ProfessionalUser.objects.get(
            user=self._professional_user_domain_admin
        )
        self.professional_user_domain_admin.active = True
        self.professional_user_domain_admin.save()
        self.professional_user_domain_admin_relation = (
            ProfessionalDomainRelation.objects.get(
                professional=self.professional_user_domain_admin,
                domain__name=self.domain,
            )
        )
        self.professional_user_domain_admin_relation.pending_domain_relation = False
        self.professional_user_domain_admin_relation.save()

        # Activate the unrelated professional user
        self._professional_user_unrelated = User.objects.get(
            email="newprouser_unrelated@example.com"
        )
        self._professional_user_unrelated.is_active = True
        self._professional_user_unrelated.save()
        self.professional_user_unrelated = ProfessionalUser.objects.get(
            user=self._professional_user_unrelated
        )
        self.professional_user_unrelated.active = True
        self.professional_user_unrelated.save()
        self.professional_user_unrelated = ProfessionalDomainRelation.objects.get(
            professional=self.professional_user_unrelated, domain__name=self.domain
        )
        self.professional_user_domain_relation.pending_domain_relation = False
        self.professional_user_domain_relation.save()

        # Setup the patients
        self._primary_patient_user = User.objects.get(
            email="intiial_patient@example.com"
        )
        self._secondary_patient_user = User.objects.get(
            email="secondary_patient@example.com"
        )
        self.primary_patient_user = PatientUser.objects.get(
            user=self._primary_patient_user
        )
        self.primary_patient_user.active = True
        self.primary_patient_user.save()
        self.secondary_patient_user = PatientUser.objects.get(
            user=self._secondary_patient_user
        )
        # Create the appeals manually
        self.appeal = Appeal.objects.create(
            appeal_text="This is a test appeal.",
            document_enc=SimpleUploadedFile("farts.pdf", b"Test PDF content"),
            patient_user=self.primary_patient_user,
            primary_professional=self.professional_user,
            domain=UserDomain.objects.get(name=self.domain),
        )
        self.secondary_appeal = Appeal.objects.create(
            appeal_text="This is a test appeal.",
            document_enc=SimpleUploadedFile("farts.pdf", b"Test PDF content"),
            patient_user=self.secondary_patient_user,
            primary_professional=self.professional_user,
            domain=UserDomain.objects.get(name=self.domain),
        )

    def do_login(self, username, password, client=None):
        url = reverse("rest_login-login")
        data = {
            "username": username,
            "password": password,
            "domain": self.domain,
            "phone": "",
        }
        if client is None:
            client = self.client
        response = client.post(url, data, format="json")
        self.assertIn(response.status_code, range(200, 300))

    def test_appeal_file_view_unauthenticated(self):
        response = self.client.get(
            reverse("appeal_file_view", kwargs={"appeal_uuid": self.appeal.uuid})
        )
        self.assertEqual(response.status_code, 401)

    def test_appeal_file_view_authenticated_admin(self):
        # Check for the domain admin
        self.do_login(
            username="newprouser_domain_admin@example.com",
            password=self.user_password,
        )
        response = self.client.get(
            reverse("appeal_file_view", kwargs={"appeal_uuid": self.appeal.uuid})
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")

    def test_appeal_file_view_authenticated_combined(self):
        # Check for self
        self.do_login(
            username="initiial_patient@example.com", password=self.user_password
        )
        response = self.client.get(
            reverse("appeal_file_view", kwargs={"appeal_uuid": self.appeal.uuid})
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        # Check for provider
        self.do_login(
            username="newprouser_creator@example.com",
            password=self.user_password,
        )
        response = self.client.get(
            reverse("appeal_file_view", kwargs={"appeal_uuid": self.appeal.uuid})
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")

    def expired_appeal(self, with_fax, linked=True, fax_text="This is a test appeal."):
        """One of the patient's own appeals whose stored PDF has expired."""
        from fighthealthinsurance.models import Denial, FaxesToSend

        denial = Denial.objects.create(hashed_email="h")
        appeal = Appeal.objects.create(
            appeal_text="This is a test appeal.",
            document_enc=SimpleUploadedFile("mine.pdf", b"Test PDF content"),
            patient_user=self.primary_patient_user,
            for_denial=denial,
        )
        self.assertTrue(appeal.document_enc.name.startswith("expiring/appeals/"))
        appeal.document_enc.storage.delete(appeal.document_enc.name)
        if with_fax:
            fax = FaxesToSend.objects.create(
                hashed_email="h",
                email="p@example.com",
                denial_id=denial,
                paid=False,
                appeal_text=fax_text,
                combined_document_enc=appeal.document_enc,
            )
            if linked:
                appeal.fax = fax
                appeal.save()
        self.do_login(
            username="initiial_patient@example.com", password=self.user_password
        )
        self.expired = appeal
        return self.client.get(
            reverse("appeal_file_view", kwargs={"appeal_uuid": appeal.uuid})
        )

    def test_an_expired_appeal_pdf_is_rebuilt_from_its_fax(self):
        from unittest.mock import patch

        from fighthealthinsurance.models import FaxesToSend

        with patch.object(
            FaxesToSend, "get_fax_document", return_value=b"%PDF rebuilt"
        ):
            response = self.expired_appeal(with_fax=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"%PDF rebuilt")

    def test_an_expired_appeal_pdf_is_rebuilt_from_a_fax_it_was_never_linked_to(self):
        from unittest.mock import patch

        from fighthealthinsurance.models import FaxesToSend

        with patch.object(
            FaxesToSend, "get_fax_document", return_value=b"%PDF rebuilt"
        ):
            response = self.expired_appeal(with_fax=True, linked=False)
        self.assertEqual(response.status_code, 200)

    def test_rebuilding_from_an_unlinked_fax_does_not_link_it_to_the_appeal(self):
        """The link is what lets the stranded-fax sweep send a fax."""
        from unittest.mock import patch

        from fighthealthinsurance.models import FaxesToSend

        with patch.object(
            FaxesToSend, "get_fax_document", return_value=b"%PDF rebuilt"
        ):
            self.expired_appeal(with_fax=True, linked=False)
        self.expired.refresh_from_db()
        self.assertIsNone(self.expired.fax)

    def test_an_expired_appeal_pdf_downloads_again_after_its_unlinked_fax_is_renamed(
        self,
    ):
        """The first download rebuilds the fax's PDF under a new name; the
        second finds the fax by its denial and letter instead."""
        from unittest.mock import patch

        from fighthealthinsurance.models import FaxesToSend

        with patch.object(
            FaxesToSend,
            "_regenerate_document_from_appeal_data",
            return_value=b"%PDF rebuilt",
        ):
            first = self.expired_appeal(with_fax=True, linked=False)
            fax = FaxesToSend.objects.get()
            self.assertNotEqual(
                fax.combined_document_enc.name, self.expired.document_enc.name
            )
            second = self.client.get(
                reverse("appeal_file_view", kwargs={"appeal_uuid": self.expired.uuid})
            )
        self.assertEqual((first.status_code, second.status_code), (200, 200))

    def test_an_expired_appeal_pdf_is_rebuilt_from_an_unlinked_fax_that_rebuilt_first(
        self,
    ):
        """The fax's sender rebuilt its PDF, under a new name, before any
        download: the fax is found by its denial and letter instead."""
        from unittest.mock import patch

        from fighthealthinsurance.models import Denial, FaxesToSend

        denial = Denial.objects.create(hashed_email="h")
        appeal = Appeal.objects.create(
            appeal_text="This is a test appeal.",
            document_enc=SimpleUploadedFile("mine.pdf", b"Test PDF content"),
            patient_user=self.primary_patient_user,
            for_denial=denial,
        )
        appeal.document_enc.storage.delete(appeal.document_enc.name)
        FaxesToSend.objects.create(
            hashed_email="h",
            email="p@example.com",
            denial_id=denial,
            paid=False,
            appeal_text=appeal.appeal_text,
            combined_document_enc=SimpleUploadedFile("rebuilt.pdf", b"rebuilt"),
        )
        self.do_login(
            username="initiial_patient@example.com", password=self.user_password
        )
        with patch.object(
            FaxesToSend, "get_fax_document", return_value=b"%PDF rebuilt"
        ):
            response = self.client.get(
                reverse("appeal_file_view", kwargs={"appeal_uuid": appeal.uuid})
            )
        self.assertEqual(response.status_code, 200)

    def renamed_faxes_of_one_letter(self, fax_pmids):
        """An expired appeal PDF and unlinked faxes of its letter, one per
        article selection given, whose PDFs no longer share its name."""
        from fighthealthinsurance.models import Denial, FaxesToSend

        denial = Denial.objects.create(hashed_email="h")
        appeal = Appeal.objects.create(
            appeal_text="This is a test appeal.",
            document_enc=SimpleUploadedFile("mine.pdf", b"Test PDF content"),
            patient_user=self.primary_patient_user,
            for_denial=denial,
            pubmed_ids_json=["2"],
        )
        appeal.document_enc.storage.delete(appeal.document_enc.name)
        faxes = [
            FaxesToSend.objects.create(
                hashed_email="h",
                email="p@example.com",
                denial_id=denial,
                paid=False,
                appeal_text=appeal.appeal_text,
                pmids=pmids,
                combined_document_enc=SimpleUploadedFile(
                    "rebuilt.pdf", f"articles {pmids}".encode()
                ),
            )
            for pmids in fax_pmids
        ]
        self.do_login(
            username="initiial_patient@example.com", password=self.user_password
        )
        response = self.client.get(
            reverse("appeal_file_view", kwargs={"appeal_uuid": appeal.uuid})
        )
        return response

    def test_an_unlinked_renamed_fax_is_matched_by_its_articles(self):
        response = self.renamed_faxes_of_one_letter([["1"], ["2"]])
        self.assertEqual(response.content, b"articles ['2']")

    def test_an_expired_appeal_pdf_is_not_rebuilt_when_several_faxes_could_be_its(
        self,
    ):
        response = self.renamed_faxes_of_one_letter([["2"], ["2"]])
        self.assertEqual(response.status_code, 404)

    def test_an_expired_appeal_pdf_is_not_rebuilt_from_a_fax_of_another_letter(self):
        response = self.expired_appeal(with_fax=True, fax_text="An earlier letter.")
        self.assertEqual(response.status_code, 404)

    def test_an_expired_appeal_pdf_is_not_rebuilt_from_a_fax_of_other_articles(self):
        from fighthealthinsurance.models import FaxesToSend

        self.expired_appeal(with_fax=True)
        FaxesToSend.objects.update(pmids=["1"])
        response = self.client.get(
            reverse("appeal_file_view", kwargs={"appeal_uuid": self.expired.uuid})
        )
        self.assertEqual(response.status_code, 404)

    def test_an_expired_appeal_pdf_with_no_fax_is_not_found(self):
        response = self.expired_appeal(with_fax=False)
        self.assertEqual(response.status_code, 404)

    def test_appeal_file_view_authenticated_incorrect(self):
        # Check for different patient
        self.do_login(
            username="secondary_patient@example.com", password=self.user_password
        )
        response = self.client.get(
            reverse("appeal_file_view", kwargs={"appeal_uuid": self.appeal.uuid})
        )
        self.assertEqual(response.status_code, 404)
        # For different non-domain admin provider
        self.do_login(
            username="newprouser_unrelated@example.com",
            password=self.user_password,
        )
        response = self.client.get(
            reverse("appeal_file_view", kwargs={"appeal_uuid": self.appeal.uuid})
        )
        self.assertEqual(response.status_code, 404)

    def test_appeal_file_view_wrong_http_method(self):
        # Test wrong HTTP methods
        self.do_login(
            username="initiial_patient@example.com", password=self.user_password
        )
        for method in ["post", "put", "patch", "delete"]:
            response = getattr(self.client, method)(
                reverse("appeal_file_view", kwargs={"appeal_uuid": self.appeal.uuid})
            )
            self.assertEqual(response.status_code, 405)  # Method Not Allowed

    def test_appeal_file_view_suspended_professional(self):
        # Test access when professional is suspended
        self.do_login(
            username="newprouser_creator@example.com",
            password=self.user_password,
        )
        self.professional_user.active = False
        self.professional_user.save()
        response = self.client.get(
            reverse("appeal_file_view", kwargs={"appeal_uuid": self.appeal.uuid})
        )
        self.assertEqual(response.status_code, 404)

    def test_appeal_file_view_concurrent_access(self):
        # Test concurrent access from same user different sessions
        self.do_login(
            username="initiial_patient@example.com", password=self.user_password
        )
        client2 = APIClient()
        self.do_login(
            username="initiial_patient@example.com",
            password=self.user_password,
            client=client2,
        )

        response1 = self.client.get(
            reverse("appeal_file_view", kwargs={"appeal_uuid": self.appeal.uuid})
        )
        response2 = client2.get(
            reverse("appeal_file_view", kwargs={"appeal_uuid": self.appeal.uuid})
        )

        self.assertEqual(response1.status_code, 200)
        self.assertEqual(response2.status_code, 200)

    def test_appeal_file_view_large_file(self):
        # Test handling of large files (e.g., 5MB)
        large_content = b"x" * (5 * 1024 * 1024)
        large_appeal = Appeal.objects.create(
            appeal_text="Large file test",
            document_enc=SimpleUploadedFile("large.pdf", large_content),
            patient_user=self.primary_patient_user,
            primary_professional=self.professional_user,
            domain=UserDomain.objects.get(name=self.domain),
        )

        self.do_login(
            username="initiial_patient@example.com", password=self.user_password
        )
        response = self.client.get(
            reverse("appeal_file_view", kwargs={"appeal_uuid": large_appeal.uuid})
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.content), len(large_content))

    def test_appeal_file_view_permission_changes(self):
        # Test access after permission changes
        self.do_login(
            username="initiial_patient@example.com", password=self.user_password
        )

        # Initial access
        response1 = self.client.get(
            reverse("appeal_file_view", kwargs={"appeal_uuid": self.appeal.uuid})
        )
        self.assertEqual(response1.status_code, 200)

        # Remove permissions
        self.primary_patient_user.active = False
        self.primary_patient_user.save()

        # Try access after permission removal
        response2 = self.client.get(
            reverse("appeal_file_view", kwargs={"appeal_uuid": self.appeal.uuid})
        )
        self.assertEqual(response2.status_code, 404)

    def test_appeal_file_view_corrupted_file(self):
        # Test handling of corrupted files
        corrupted_appeal = Appeal.objects.create(
            appeal_text="Corrupted file test",
            document_enc=SimpleUploadedFile("corrupted.pdf", b"Invalid PDF content"),
            patient_user=self.primary_patient_user,
            primary_professional=self.professional_user,
            domain=UserDomain.objects.get(name=self.domain),
        )

        self.do_login(
            username="initiial_patient@example.com", password=self.user_password
        )
        response = self.client.get(
            reverse("appeal_file_view", kwargs={"appeal_uuid": corrupted_appeal.uuid})
        )
        self.assertEqual(response.status_code, 200)
