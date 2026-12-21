"""The insurer name backfill, the queue it fills for staff, and their page."""

from io import StringIO
from pathlib import Path

import yaml
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from fighthealthinsurance import insurance_company_names, pa_requirements
from fighthealthinsurance.insurance_company_names import (
    FIRST_STAFF_COMPANY_ID,
    normalize,
)
from fighthealthinsurance.models import (
    Denial,
    InsuranceCompany,
    InsuranceCompanyNameReview,
    InsurancePlan,
    PolicyDocument,
)

FIXTURE = (
    Path(insurance_company_names.__file__).parent
    / "fixtures"
    / "insurance_companies.yaml"
)


def make_denial(name, **kwargs):
    return Denial.objects.create(
        hashed_email="x", denial_text="Denied.", insurance_company=name, **kwargs
    )


class NamesTestCase(TestCase):
    def setUp(self):
        # Patterns are cached for minutes, across tests.
        pa_requirements._regex_candidates.cache_clear()
        self.addCleanup(pa_requirements._regex_candidates.cache_clear)
        self.acme = InsuranceCompany.objects.create(
            name="Acme Health", alt_names="AH\nAcme Mutual", regex=r"acme"
        )
        self.zenith = InsuranceCompany.objects.create(
            name="Zenith Care", regex=r"zenith"
        )

    def company_of(self, row):
        row.refresh_from_db()
        return row.insurance_company_obj

    def waiting(self):
        return {
            entry.name: entry.row_count
            for entry in insurance_company_names.waiting_names()
        }


class NormalizeTest(NamesTestCase):
    def assert_links(self, name, company, **kwargs):
        denial = make_denial(name, **kwargs)
        normalize(apply=True)
        self.assertEqual(self.company_of(denial), company)

    def test_name_links_ignoring_case_and_punctuation(self):
        self.assert_links("ACME-health.", self.acme)

    def test_alt_name_links(self):
        self.assert_links("ah", self.acme)

    def test_name_only_one_pattern_fits_links(self):
        self.assert_links("Zenith of Ohio", self.zenith)

    def test_name_two_patterns_fit_waits_for_staff(self):
        self.assert_links("Acme Zenith", None)
        self.assertEqual(self.waiting(), {"Acme Zenith": 1})

    def test_company_already_set_is_kept(self):
        self.assert_links("Acme Health", self.zenith, insurance_company_obj=self.zenith)

    def test_company_cleared_on_review_stays_empty(self):
        self.assert_links("Acme Health", None, review_cleared=" insurance_company_obj ")

    def test_row_with_another_companys_plan_is_left_alone(self):
        plan = InsurancePlan.objects.create(
            insurance_company=self.zenith, plan_name="Gold"
        )
        self.assert_links("Acme Health", None, insurance_plan_obj=plan)

    def test_typed_text_is_not_changed(self):
        denial = make_denial("acme mutual")
        normalize(apply=True)
        denial.refresh_from_db()
        self.assertEqual(denial.insurance_company, "acme mutual")

    def test_shared_brand_is_neither_linked_nor_queued(self):
        self.acme.alt_names = "BCBS"
        self.acme.save()
        self.assert_links("BCBS", None)
        self.assertEqual(self.waiting(), {})

    def test_placeholder_is_not_queued(self):
        make_denial("UNKNOWN")
        normalize(apply=True)
        self.assertEqual(self.waiting(), {})

    def test_spellings_of_one_name_wait_as_one_entry(self):
        for name in ("Borealis Plan", "Borealis Plan", "borealis plan."):
            make_denial(name)
        normalize(apply=True)
        self.assertEqual(self.waiting(), {"Borealis Plan": 3})

    def test_second_run_changes_nothing(self):
        make_denial("Acme")
        make_denial("Borealis")
        normalize(apply=True)
        again = normalize(apply=True)
        self.assertEqual((again.linked_rows, again.new_names), (0, 0))
        self.assertEqual(self.waiting(), {"Borealis": 1})

    def test_waiting_name_goes_once_no_row_gives_it(self):
        denial = make_denial("Borealis")
        normalize(apply=True)
        denial.delete()
        normalize(apply=True)
        self.assertEqual(self.waiting(), {})

    def test_plan_document_links(self):
        doc = PolicyDocument.objects.create(insurer_name="Acme Mutual")
        normalize(apply=True)
        self.assertEqual(self.company_of(doc), self.acme)

    def test_plan_document_insurer_not_checked_against_the_file_is_left(self):
        doc = PolicyDocument.objects.create(
            insurer_name="Acme Mutual",
            insurer_name_source=PolicyDocument.INSURER_FROM_APPEAL,
        )
        normalize(apply=True)
        self.assertIsNone(self.company_of(doc))

    def test_command_without_apply_writes_nothing(self):
        denial = make_denial("Acme Health")
        make_denial("Borealis")
        call_command("normalize_insurance_companies", stdout=StringIO())
        self.assertIsNone(self.company_of(denial))
        self.assertEqual(self.waiting(), {})

    def test_command_never_prints_a_typed_name(self):
        make_denial("Borealis")
        out = StringIO()
        call_command("normalize_insurance_companies", "--apply", stdout=out)
        self.assertIn("1 name(s) on 1 row(s) need staff, 1 of them new", out.getvalue())
        self.assertNotIn("Borealis", out.getvalue())


class StaffPageTest(NamesTestCase):
    def setUp(self):
        super().setUp()
        self.url = reverse("insurance_company_names")
        staff = get_user_model().objects.create_user(
            username="staffer", password="pw", is_staff=True
        )
        self.client.force_login(staff)
        self.denial = make_denial("Borealis Plan")
        normalize(apply=True)
        self.entry = InsuranceCompanyNameReview.objects.get()

    def post(self, action, **data):
        return self.client.post(
            self.url, {"action": action, "entry": self.entry.pk, **data}, follow=True
        )

    def test_page_needs_staff(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)

    def test_page_lists_the_waiting_name(self):
        self.assertContains(self.client.get(self.url), "Borealis Plan")

    def test_close_company_is_suggested(self):
        matcher = insurance_company_names.CompanyMatcher()
        self.assertEqual(matcher.suggestions("Zenit Care"), [self.zenith])

    def test_match_links_waiting_rows(self):
        self.post("match", company=self.zenith.pk)
        self.assertEqual(self.company_of(self.denial), self.zenith)
        self.assertEqual(self.waiting(), {})

    def test_match_holds_for_later_rows(self):
        self.post("match", company=self.zenith.pk)
        later = make_denial("borealis plan")
        normalize(apply=True)
        self.assertEqual(self.company_of(later), self.zenith)

    def test_match_is_used_by_the_live_name_lookup(self):
        self.post("match", company=self.zenith.pk)
        self.assertEqual(
            pa_requirements.resolve_insurance_company_by_name("Borealis Plan"),
            self.zenith,
        )

    def test_match_without_a_company_is_refused(self):
        self.assertContains(self.post("match", company=""), "Choose a company")
        self.assertEqual(self.waiting(), {"Borealis Plan": 1})

    def test_add_creates_the_company_above_the_fixture_ids(self):
        self.post("add", name="Borealis Health Plan", website="borealis.example")
        company = InsuranceCompany.objects.get(name="Borealis Health Plan")
        self.assertGreaterEqual(company.pk, FIRST_STAFF_COMPANY_ID)
        self.assertEqual(self.company_of(self.denial), company)

    def test_add_refuses_a_company_already_on_the_list(self):
        self.assertContains(self.post("add", name="ACME health"), "already on the list")
        self.assertEqual(InsuranceCompany.objects.count(), 2)

    def test_add_for_a_decided_name_creates_no_company(self):
        self.post("ignore")
        self.assertContains(self.post("add", name="Borealis"), "no longer waiting")
        self.assertEqual(InsuranceCompany.objects.count(), 2)

    def test_ignored_name_does_not_come_back(self):
        self.post("ignore")
        normalize(apply=True)
        self.assertEqual(self.waiting(), {})
        self.assertIsNone(self.company_of(self.denial))

    def test_undo_unlinks_the_rows_and_queues_the_name(self):
        self.post("match", company=self.zenith.pk)
        self.post("undo")
        self.assertIsNone(self.company_of(self.denial))
        self.assertEqual(self.waiting(), {"Borealis Plan": 1})

    def test_name_waits_again_when_its_company_is_deleted(self):
        self.post("match", company=self.zenith.pk)
        self.zenith.delete()
        normalize(apply=True)
        self.assertEqual(self.waiting(), {"Borealis Plan": 1})


class FixtureIdsTest(TestCase):
    def test_fixture_companies_stay_below_the_staff_ids(self):
        ids = [
            row["pk"]
            for row in yaml.safe_load(FIXTURE.read_text())
            if row["model"].lower() == "fighthealthinsurance.insurancecompany"
        ]
        self.assertLess(max(ids), FIRST_STAFF_COMPANY_ID)
