"""The insurer name backfill, the queue it fills for staff, and their page."""

from io import StringIO
from pathlib import Path
from unittest.mock import patch

import yaml
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import IntegrityError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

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

#: Companies staff added that have since moved into the fixture, keeping their id.
PROMOTED_IDS: set[int] = set()


def make_denial(name, denial_text="Denied.", **kwargs):
    return Denial.objects.create(
        hashed_email="x", denial_text=denial_text, insurance_company=name, **kwargs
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

    def undo(self, entry):
        entry.refresh_from_db()
        return insurance_company_names.undo_decision(
            entry.pk, entry.decided_at.isoformat()
        )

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

    def test_name_only_a_pattern_fits_waits_for_staff(self):
        self.assert_links("Zenith of Ohio", None)
        self.assertEqual(self.waiting(), {"Zenith of Ohio": 1})

    def test_letter_naming_the_company_a_pattern_fits_links(self):
        self.assert_links(
            "Zenith of Ohio", self.zenith, denial_text="Zenith Care denied this."
        )

    def test_letter_naming_another_company_than_the_pattern_waits(self):
        self.assert_links(
            "Zenith of Ohio", None, denial_text="Acme Health denied this."
        )
        self.assertEqual(self.waiting(), {"Zenith of Ohio": 1})

    def test_listed_blue_company_with_its_state_links(self):
        regence = InsuranceCompany.objects.create(
            name="Regence BlueCross BlueShield", regex="regence"
        )
        self.assert_links("Regence BlueCross BlueShield of Oregon", regence)

    def test_plan_type_and_spacing_do_not_matter(self):
        self.assert_links("ZenithCare PPO", self.zenith)

    def test_company_already_set_is_kept(self):
        self.assert_links("Acme Health", self.zenith, insurance_company_obj=self.zenith)

    def test_company_cleared_on_review_stays_empty(self):
        self.assert_links("Acme Health", None, review_cleared=" insurance_company_obj ")

    def test_row_with_another_companys_plan_is_left_alone(self):
        plan = InsurancePlan.objects.create(
            insurance_company=self.zenith, plan_name="Gold"
        )
        self.assert_links("Acme Health", None, insurance_plan_obj=plan)

    def test_dry_run_does_not_count_a_row_with_another_companys_plan(self):
        plan = InsurancePlan.objects.create(
            insurance_company=self.zenith, plan_name="Gold"
        )
        make_denial("Acme Health", insurance_plan_obj=plan)
        self.assertEqual(normalize().linked_rows, 0)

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
        make_denial("Acme Health")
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


class SharedBrandLetterTest(NamesTestCase):
    """Rows that say only BCBS or the like: the letter may say which one."""

    def setUp(self):
        super().setUp()
        self.texas = InsuranceCompany.objects.create(
            name="Blue Cross Blue Shield of Texas", alt_names="BCBSTX"
        )
        self.kansas = InsuranceCompany.objects.create(
            name="Blue Cross and Blue Shield of Kansas"
        )
        self.anthem = InsuranceCompany.objects.create(
            name="Anthem Blue Cross Blue Shield", alt_names="BCBS"
        )

    def assert_read(self, letter, company, waiting=None, name="BCBS"):
        denial = make_denial(name, letter)
        normalize(apply=True)
        self.assertEqual(self.company_of(denial), company)
        self.assertEqual(self.waiting(), waiting or {})

    def test_full_name_in_the_letter_links(self):
        self.assert_read(
            "BlueCross\u00ae and BlueShield\u00ae of Texas, a Division of Health Care "
            "Service Corporation. Blue Cross Blue Shield Association licensee.",
            self.texas,
        )

    def test_abbreviation_in_the_letter_links(self):
        self.assert_read("Visit bcbstx.com.", self.texas, name="Blue Cross")

    def test_letters_exact_spelling_picks_between_like_named_companies(self):
        regional = InsuranceCompany.objects.create(
            name="Anthem Blue Cross and Blue Shield"
        )
        self.assert_read("Anthem Blue Cross and Blue Shield", regional)

    def test_state_elsewhere_in_the_letter_is_not_a_name(self):
        self.assert_read("Blue Cross Blue Shield. Your doctor is in Texas.", None)

    def test_letter_naming_two_companies_is_left_alone(self):
        self.assert_read(
            "Blue Cross Blue Shield of Texas for Anthem Blue Cross Blue Shield.", None
        )

    def test_letter_naming_only_the_brand_is_left_alone(self):
        self.assert_read("Blue Cross Blue Shield denied this.", None)

    def test_kansas_city_is_not_kansas(self):
        self.assert_read(
            "Blue Cross and Blue Shield of Kansas City",
            None,
            {"Blue Cross Blue Shield of Kansas City": 1},
        )

    def test_company_not_on_the_list_waits_for_staff(self):
        self.assert_read(
            "Blue Cross of Idaho has denied", None, {"Blue Cross of Idaho": 1}
        )

    def test_letter_is_not_read_when_the_name_says_more(self):
        self.assert_read(
            "Blue Cross Blue Shield of Texas", None, {"Borealis": 1}, name="Borealis"
        )

    def test_dry_run_counts_the_row_and_links_nothing(self):
        denial = make_denial("BCBS", "Blue Cross Blue Shield of Texas")
        self.assertEqual(normalize().linked_from_letter, 1)
        self.assertIsNone(self.company_of(denial))

    def test_letter_replaced_after_it_was_read_is_not_linked(self):
        denial = make_denial("BCBS", "Blue Cross Blue Shield of Texas")
        source = insurance_company_names._sources()[0]
        read = [(denial.pk, denial.denial_text)]
        Denial.objects.filter(pk=denial.pk).update(denial_text="Another letter")
        self.assertEqual(source.link("BCBS", self.texas, read), 0)

    def test_decision_on_a_name_from_a_letter_is_kept(self):
        make_denial("BCBS", "Blue Cross of Idaho has denied")
        normalize(apply=True)
        entry = InsuranceCompanyNameReview.objects.get()
        insurance_company_names.match_to_company(entry.pk, self.texas, "staffer")
        normalize(apply=True)
        self.assertTrue(InsuranceCompanyNameReview.objects.filter(pk=entry.pk).exists())

    def test_decision_links_rows_by_letter_and_undo_unlinks_them(self):
        by_letter = make_denial("BCBS", "Blue Cross of Idaho has denied")
        by_name = make_denial("Blue Cross of Idaho")
        normalize(apply=True)
        entry = InsuranceCompanyNameReview.objects.get()
        self.assertEqual(entry.row_count, 2)
        idaho, linked = insurance_company_names.add_company(
            entry.pk, "staffer", name="Blue Cross of Idaho"
        )
        self.assertEqual(linked, 2)
        self.assertEqual(self.company_of(by_letter), idaho)
        self.assertEqual(self.undo(entry), 2)
        self.assertIsNone(self.company_of(by_letter))
        self.assertIsNone(self.company_of(by_name))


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
        if action == "undo" and "decided_at" not in data:
            self.entry.refresh_from_db()
            data["decided_at"] = self.entry.decided_at.isoformat()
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

    def test_company_whose_pattern_fits_is_suggested_first(self):
        matcher = insurance_company_names.CompanyMatcher()
        self.assertEqual(matcher.suggestions("Zenith of Ohio")[0], self.zenith)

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

    def test_add_skips_ids_already_on_the_list(self):
        taken = FIRST_STAFF_COMPANY_ID + 5
        InsuranceCompany.objects.create(pk=taken, name="Promoted Health")
        self.post("add", name="Borealis Health Plan")
        added = InsuranceCompany.objects.get(name="Borealis Health Plan")
        self.assertEqual(added.pk, taken + 1)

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

    def test_ignored_name_is_not_linked_to_a_company_added_later(self):
        self.post("ignore")
        InsuranceCompany.objects.create(name="Borealis Plan")
        normalize(apply=True)
        self.assertIsNone(self.company_of(self.denial))

    def test_ignore_is_refused_once_every_row_has_a_company(self):
        Denial.objects.update(insurance_company_obj=self.zenith)
        self.assertContains(self.post("ignore"), "nothing to ignore")
        self.assertEqual(self.waiting(), {"Borealis Plan": 1})

    def test_cleanup_keeps_a_decision_made_since_it_looked(self):
        self.post("ignore")
        Denial.objects.all().delete()
        names = insurance_company_names.NameSource.names

        def decided_again_meanwhile(source, rows):
            InsuranceCompanyNameReview.objects.update(decided_at=timezone.now())
            return names(source, rows)

        matcher = insurance_company_names.CompanyMatcher()
        with patch.object(
            insurance_company_names.NameSource, "names", decided_again_meanwhile
        ):
            insurance_company_names._forget_unused_decisions(matcher)
        self.assertTrue(InsuranceCompanyNameReview.objects.exists())

    def test_decided_names_go_once_no_row_gives_them(self):
        for action in ("ignore", "match"):
            with self.subTest(action):
                self.post(action, company=self.zenith.pk)
                Denial.objects.all().delete()
                normalize(apply=True)
                self.assertFalse(InsuranceCompanyNameReview.objects.exists())
                make_denial("Borealis Plan")
                normalize(apply=True)
                self.entry = InsuranceCompanyNameReview.objects.get()

    def test_undo_during_a_run_is_not_reversed_by_it(self):
        self.post("match", company=self.zenith.pk)
        matcher = insurance_company_names.CompanyMatcher()
        self.post("undo")
        source = insurance_company_names._sources()[0]
        linked = insurance_company_names._link_as_decided(
            matcher, self.entry.name_key, source, "Borealis Plan", self.zenith
        )
        self.assertEqual(linked, 0)

    def test_name_undone_while_a_run_reads_the_rows_still_waits(self):
        self.post("match", company=self.zenith.pk)
        names = insurance_company_names.NameSource.names
        undos = iter([lambda: self.undo(self.entry)])

        def undone_after_reading(source, rows):
            found = names(source, rows)
            next(undos, lambda: None)()
            return found

        with patch.object(
            insurance_company_names.NameSource, "names", undone_after_reading
        ):
            normalize(apply=True)
        self.entry.refresh_from_db()
        self.assertTrue(self.entry.undone)

    def test_undo_from_a_stale_page_keeps_the_newer_decision(self):
        self.post("match", company=self.acme.pk)
        self.entry.refresh_from_db()
        stale = self.entry.decided_at.isoformat()
        self.post("undo")
        self.post("match", company=self.zenith.pk)
        self.assertContains(self.post("undo", decided_at=stale), "decided that name")
        self.assertEqual(self.company_of(self.denial), self.zenith)

    def test_undo_form_on_the_page_carries_the_decision(self):
        self.post("match", company=self.zenith.pk)
        self.entry.refresh_from_db()
        self.assertContains(
            self.client.get(self.url), f'value="{self.entry.decided_at.isoformat()}"'
        )

    def test_older_decisions_are_on_later_pages(self):
        self.post("ignore")
        for n in range(25):
            InsuranceCompanyNameReview.objects.create(
                name_key=f"other {n}",
                name=f"Other {n}",
                ignored=True,
                decided_at=timezone.now(),
            )
        self.assertNotContains(self.client.get(self.url), "Borealis Plan")
        self.assertContains(self.client.get(self.url + "?decided=2"), "Borealis Plan")

    def test_add_at_the_same_moment_as_another_is_refused(self):
        with patch.object(
            InsuranceCompany.objects, "create", side_effect=IntegrityError
        ):
            self.assertContains(self.post("add", name="Borealis"), "try again")
        self.assertEqual(self.waiting(), {"Borealis Plan": 1})

    def test_undo_unlinks_the_rows_and_queues_the_name(self):
        self.post("match", company=self.zenith.pk)
        self.post("undo")
        self.assertIsNone(self.company_of(self.denial))
        self.assertEqual(self.waiting(), {"Borealis Plan": 1})

    def test_undone_addition_is_not_linked_again_by_the_next_run(self):
        self.post("add", name="Borealis Plan")
        self.post("undo")
        normalize(apply=True)
        self.assertIsNone(self.company_of(self.denial))
        self.assertEqual(self.waiting(), {"Borealis Plan": 1})

    def test_undone_name_can_be_decided_again(self):
        self.post("add", name="Borealis Plan")
        self.post("undo")
        self.post("match", company=self.zenith.pk)
        self.assertEqual(self.company_of(self.denial), self.zenith)

    def test_match_beats_an_alt_name_two_companies_share(self):
        for company in (self.acme, self.zenith):
            company.alt_names = "Shared Name"
            company.save()
        make_denial("Shared Name")
        normalize(apply=True)
        self.entry = InsuranceCompanyNameReview.objects.get(name="Shared Name")
        self.post("match", company=self.zenith.pk)
        self.assertEqual(
            pa_requirements.resolve_insurance_company_by_name("Shared Name"),
            self.zenith,
        )

    def test_name_waits_again_when_its_company_is_deleted(self):
        self.post("match", company=self.zenith.pk)
        self.zenith.delete()
        normalize(apply=True)
        self.assertEqual(self.waiting(), {"Borealis Plan": 1})


class FixtureIdsTest(TestCase):
    def test_fixture_companies_stay_below_the_staff_ids(self):
        ids = {
            row["pk"]
            for row in yaml.safe_load(FIXTURE.read_text())
            if row["model"].lower() == "fighthealthinsurance.insurancecompany"
        }
        self.assertLess(max(ids - PROMOTED_IDS), FIRST_STAFF_COMPANY_ID)
