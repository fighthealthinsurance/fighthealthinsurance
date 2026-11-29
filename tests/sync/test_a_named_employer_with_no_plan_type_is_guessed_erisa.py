"""A shared file that names a private employer and gives no plan type is
taken as an employer plan under ERISA, and marked as a guess.

Most plans a private employer sponsors are under ERISA, and many files
never say so. The guess is made only when the file's own text named the
company, the name reads as a private employer's, and nothing says another
kind of coverage or a governmental or church plan. It fills only a plan
type nobody gave, never replaces one, and any later reading replaces it.
link_plan_sponsors counts the rows it would guess on a line of its own.
"""

import uuid
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

from asgiref.sync import async_to_sync
from django.contrib.admin.sites import AdminSite
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import RequestFactory, TestCase
from django.utils import timezone

from fighthealthinsurance.admin import PolicyDocumentAdmin
from fighthealthinsurance.models import PlanSponsor, PolicyDocument
from fighthealthinsurance.plan_coverage_kind import coverage_kind
from fighthealthinsurance.plan_documents_processing import (
    afill_plan_facts,
    alink_company,
    guess_erisa,
    label_kind,
    may_guess_erisa,
)
from fighthealthinsurance.plan_sponsor_reader import PlanFacts, PlanReading
from fighthealthinsurance.plan_sponsors import Sponsor

BODY = "Covered services and what the plan pays for them. " * 40
EMPLOYER = (
    "Summary of Benefits and Coverage\nPlan Sponsor: Crumpler Cooperative\n" + BODY
)
FEDERAL = "2026 Plan Brochure\nFederal Employees Health Benefits Program\n" + BODY
DRUG_LIST = "2026 Formulary\nCrumpler Health Mutual\n" + BODY
GUESS = ("employer_erisa", "guess")


def shared_row(text=EMPLOYER, **fields):
    values = {
        "source": PolicyDocument.SOURCE_SHARED,
        "share_batch": uuid.uuid4(),
        "shared_at": timezone.now(),
        "fingerprint": uuid.uuid4().hex,
        "processing_status": PolicyDocument.PROCESSING_READY,
        "cleaned_text": text,
    } | fields
    return PolicyDocument.objects.create(**values)


def company(name="Crumpler Cooperative"):
    # One company per name, as the list keeps them.
    return PlanSponsor.objects.get_or_create(
        normalized_name=name.lower(), defaults={"name": name}
    )[0]


def named(text=EMPLOYER, name="Crumpler Cooperative", source="model", **fields):
    return shared_row(
        text, plan_sponsor=company(name), plan_sponsor_source=source, **fields
    )


def plan_type(doc):
    doc.refresh_from_db()
    return (doc.plan_category, doc.plan_category_source)


def guessed(doc):
    guess_erisa(doc.pk, doc.cleaned_text)
    return plan_type(doc)


def reading(sponsor="Crumpler Cooperative", answered=True, **facts):
    return PlanReading(
        Sponsor(sponsor, "", source="model") if sponsor else None,
        answered,
        PlanFacts(**facts),
    )


def read_as(doc, found):
    async def afind(text, cleaned_text):
        return found

    with patch("fighthealthinsurance.plan_documents_processing.afind_company", afind):
        async_to_sync(alink_company)(str(doc.pk), doc.cleaned_text, doc.cleaned_text)
    return plan_type(doc)


class ANamedPrivateEmployerIsGuessedTest(TestCase):
    def test_a_file_naming_a_private_employer_is_guessed(self):
        self.assertEqual(guessed(named()), GUESS)

    def test_a_company_the_fixed_patterns_found_counts_as_named(self):
        self.assertEqual(guessed(named(source="rules")), GUESS)

    def test_im_not_sure_from_the_person_is_guessed(self):
        self.assertEqual(guessed(named(plan_category="unknown")), GUESS)

    def test_a_guessed_row_is_still_a_plan_through_work(self):
        doc = named()
        guessed(doc)
        self.assertTrue(
            PolicyDocument.through_work(
                doc.document_type, doc.plan_category, doc.plan_category_source
            )
        )

    def test_a_reading_guesses_after_it_links_the_company(self):
        self.assertEqual(read_as(shared_row(), reading()), GUESS)


class OnlyWhenTheFileNamesAPrivateEmployerTest(TestCase):
    def test_no_company_no_guess(self):
        self.assertEqual(guessed(shared_row()), ("unknown", ""))

    def test_a_company_the_person_typed_is_not_the_file_naming_it(self):
        self.assertEqual(guessed(named(source="person")), ("unknown", ""))

    def test_a_company_staff_set_is_not_the_file_naming_it(self):
        self.assertEqual(guessed(named(source="staff")), ("unknown", ""))

    def test_a_public_or_religious_name_is_not_guessed(self):
        for name in (
            "City of Mahoney",
            "Fraser County",
            "Crumpler Unified School District",
            "Mahoney Public Schools",
            "University of Fraser",
            "State of Crumpler",
            "Fraser Transit Authority",
            "Diocese of Mahoney",
            "First Baptist Church of Fraser",
            "St. Crumpler Medical Center",
            "Mahoney Township",
            "U.S. Department of Fraser",
            "Mahoney Borough",
            "Crumpler State",
            "Fraser Community Colleges",
            "Mahoney Buddhist Association",
            "Crumpler Counties Cooperative",
        ):
            with self.subTest(name):
                self.assertEqual(guessed(named(name=name)), ("unknown", ""))

    def test_a_private_name_holding_part_of_such_a_word_is_guessed(self):
        for name in ("Mahoney National Stationery", "Fraser Statewide Logistics"):
            with self.subTest(name):
                self.assertEqual(guessed(named(name=name)), GUESS)

    def test_governmental_or_church_wording_wins(self):
        for words in (
            "This is a governmental plan.",
            "This plan is a church plan.",
            "This plan is not subject to ERISA.",
            "A non-ERISA plan.",
            "A non ERISA plan.",
            "ERISA does not apply to this plan.",
            "This is a governmental health plan.",
            "A church-sponsored health plan.",
            "The Federal Employee Plan covers this.",
        ):
            with self.subTest(words):
                doc = named(EMPLOYER + "\n" + words + "\n")
                self.assertEqual(guessed(doc), ("unknown", ""))

    def test_erisas_full_name_in_an_exemption_wins(self):
        for words in (
            "This plan is exempt from the Employee Retirement Income Security Act of 1974.",
            "This plan is not subject to the Employee Retirement Income Security Act.",
            "This plan is excluded from the Employee Retirement Income Security Act.",
            "The Employee Retirement Income Security Act does not apply to this plan.",
        ):
            with self.subTest(words):
                doc = named(EMPLOYER + "\n" + words + "\n")
                self.assertEqual(guessed(doc), ("unknown", ""))

    def test_a_contracted_exemption_wins(self):
        for words in (
            "ERISA doesn't apply to this plan.",
            "ERISA doesn\u2019t apply to this plan.",
            "This plan isn't subject to ERISA.",
            "This plan isn\u2019t subject to ERISA.",
            "The Employee Retirement Income Security Act doesn't apply to this plan.",
        ):
            with self.subTest(words):
                doc = named(EMPLOYER + "\n" + words + "\n")
                self.assertEqual(guessed(doc), ("unknown", ""))

    def test_a_public_body_with_a_short_name_is_not_guessed(self):
        text = "Summary Plan Description\nPlan Sponsor: Metro\nMetro is a municipal corporation.\n" + BODY
        self.assertEqual(guessed(named(text, name="Metro")), ("unknown", ""))

    def test_words_only_a_public_body_uses_win(self):
        for words in (
            "Crumpler is a municipal corporation.",
            "Crumpler is a public employer.",
            "Crumpler is a public entity.",
            "Crumpler is one of the public agencies of the region.",
            "Crumpler is a political subdivision of the state.",
            "Crumpler is a governmental entity.",
            "Crumpler is a governmental unit.",
            "Crumpler is a state agency.",
            "Crumpler serves the school districts of the county.",
        ):
            with self.subTest(words):
                doc = named(EMPLOYER + "\n" + words + "\n")
                self.assertEqual(guessed(doc), ("unknown", ""))

    def test_a_group_medicare_plan_is_not_guessed(self):
        text = (
            "Evidence of Coverage\nGroup Medicare Advantage PPO\n"
            "Plan Sponsor: Crumpler Manufacturing\n"
            "Coverage for retirees of Crumpler Manufacturing.\n" + BODY
        )
        self.assertEqual(
            guessed(named(text, name="Crumpler Manufacturing")), ("unknown", "")
        )

    def test_medicare_wording_on_the_first_page_wins(self):
        for words in (
            "Your Medicare Advantage plan through work.",
            "An EGWP for former staff.",
            "Your Medicare Part D drug coverage.",
            "A Part D prescription drug plan.",
            "An MA-PD plan.",
        ):
            with self.subTest(words):
                text = "Summary of Benefits and Coverage\n" + words + "\n"
                doc = named(text + "Plan Sponsor: Crumpler Cooperative\n" + BODY)
                self.assertEqual(guessed(doc), ("unknown", ""))

    def test_the_model_medicare_cover_wins_beside_a_plan_sponsor(self):
        for cover in (
            "Evidence of Coverage\nYour Medicare Health Benefits and Services\n",
            "Evidence of Coverage\nH1234_EOC26_C\n",
        ):
            with self.subTest(cover):
                doc = named(cover + "Plan Sponsor: Crumpler Cooperative\n" + BODY)
                self.assertEqual(guessed(doc), ("unknown", ""))

    def test_a_plain_private_employers_spd_is_still_guessed(self):
        text = (
            "Summary Plan Description\nPlan Sponsor: Crumpler Cooperative\n"
            "As a participant you have rights under the Employee Retirement Income "
            "Security Act of 1974 (ERISA).\n" + BODY
        )
        self.assertEqual(guessed(named(text)), GUESS)

    def test_an_sbc_with_an_employer_group_number_is_still_guessed(self):
        text = (
            "Summary of Benefits and Coverage\nPlan Sponsor: Crumpler Cooperative\n"
            "Employer Group Number: 12345\n" + BODY
        )
        self.assertEqual(guessed(named(text)), GUESS)

    def test_a_federal_employee_file_is_never_guessed(self):
        self.assertEqual(guessed(named(FEDERAL)), ("unknown", ""))

    def test_federal_wording_anywhere_stops_the_guess(self):
        doc = named(EMPLOYER + "\nSee the Federal Employees Health Benefits rules.\n")
        self.assertEqual(guessed(doc), ("unknown", ""))

    def test_a_drug_list_is_never_guessed(self):
        self.assertEqual(guessed(named(DRUG_LIST)), ("unknown", ""))
        doc = named(document_type="formulary")
        self.assertEqual(guessed(doc), ("unknown", ""))

    def test_a_plan_sponsors_drug_list_is_never_guessed(self):
        # The sponsor's line makes the page through work, so no kind is labelled.
        text = "2026 Formulary\nPlan Sponsor: Crumpler Cooperative\n" + BODY
        doc = named(text, document_type="other")
        self.assertEqual(guessed(doc), ("unknown", ""))

    def test_an_spd_that_mentions_its_drug_list_is_still_guessed(self):
        text = (
            "Summary Plan Description\nPlan Sponsor: Crumpler Cooperative\n"
            "Your prescription drug list is on the plan's website.\n" + BODY
        )
        self.assertEqual(guessed(named(text)), GUESS)

    def test_the_other_kinds_already_labelled_are_never_guessed(self):
        for category in ("medicare_advantage", "aca_marketplace", "federal_employee"):
            with self.subTest(category):
                doc = named(plan_category=category, plan_category_source="rules")
                self.assertEqual(guessed(doc), (category, "rules"))

    def test_a_row_that_is_not_ready_is_not_guessed(self):
        doc = named(processing_status=PolicyDocument.PROCESSING_RECEIVED)
        self.assertEqual(guessed(doc), ("unknown", ""))

    def test_no_guess_until_a_model_has_read_the_file(self):
        found = reading(answered=False)
        self.assertEqual(read_as(shared_row(), found), ("unknown", ""))


class AGuessNeverReplacesAPlanTypeTest(TestCase):
    def test_one_the_person_gave_is_kept(self):
        doc = named(plan_category="employer_non_erisa")
        self.assertEqual(guessed(doc), ("employer_non_erisa", ""))

    def test_one_our_model_read_is_kept(self):
        doc = named(plan_category="employer_non_erisa", plan_category_source="model")
        self.assertEqual(guessed(doc), ("employer_non_erisa", "model"))

    def test_one_staff_set_is_kept(self):
        doc = named(plan_category="employer_non_erisa", plan_category_source="staff")
        self.assertEqual(guessed(doc), ("employer_non_erisa", "staff"))

    def test_one_staff_cleared_stays_empty(self):
        doc = named(plan_category="unknown", plan_category_source="staff")
        self.assertEqual(guessed(doc), ("unknown", "staff"))

    def test_the_type_a_reading_states_is_stored_and_not_guessed_over(self):
        found = reading(plan_category="employer_non_erisa")
        self.assertEqual(read_as(shared_row(), found), ("employer_non_erisa", "model"))


class AnyReadingReplacesAGuessTest(TestCase):
    def setUp(self):
        self.doc = named()
        guessed(self.doc)

    def test_our_models_reading_replaces_it(self):
        async_to_sync(afill_plan_facts)(
            self.doc.pk, PlanFacts(plan_category="employer_non_erisa")
        )
        self.assertEqual(plan_type(self.doc), ("employer_non_erisa", "model"))

    def test_the_first_pages_rules_replace_it(self):
        label_kind(self.doc.pk, coverage_kind(FEDERAL))
        self.assertEqual(plan_type(self.doc), ("federal_employee", "rules"))

    def test_a_reading_with_no_plan_type_leaves_it(self):
        async_to_sync(afill_plan_facts)(self.doc.pk, PlanFacts())
        self.assertEqual(plan_type(self.doc), GUESS)

    def test_a_second_guess_changes_nothing(self):
        self.assertFalse(guess_erisa(self.doc.pk, self.doc.cleaned_text))
        self.assertEqual(plan_type(self.doc), GUESS)


class StaffChangingTheCompanyDropsTheGuessTest(TestCase):
    def save(self, doc, *changed):
        staff = get_user_model().objects.create_superuser(
            "mahoney", "mahoney@example.com", "not-a-real-password"
        )
        request = RequestFactory().post("/")
        request.user = staff
        form = SimpleNamespace(changed_data=list(changed))
        PolicyDocumentAdmin(PolicyDocument, AdminSite()).save_model(
            request, doc, form, change=True
        )
        return plan_type(doc)

    def setUp(self):
        self.doc = named()
        guessed(self.doc)
        self.doc.refresh_from_db()

    def test_a_guess_goes_with_the_company_it_came_from(self):
        self.doc.plan_sponsor = company("Fraser Works")
        self.assertEqual(self.save(self.doc, "plan_sponsor"), ("unknown", ""))

    def test_the_guess_is_not_made_again_from_staffs_company(self):
        self.doc.plan_sponsor = company("Fraser Works")
        self.save(self.doc, "plan_sponsor")
        self.assertEqual(guessed(self.doc), ("unknown", ""))

    def test_a_plan_type_staff_set_with_it_is_theirs(self):
        self.doc.plan_sponsor = company("Fraser Works")
        self.doc.plan_category = "employer_non_erisa"
        self.assertEqual(
            self.save(self.doc, "plan_sponsor", "plan_category"),
            ("employer_non_erisa", "staff"),
        )

    def test_a_guess_made_after_the_page_was_opened_goes_too(self):
        stale = named(name="Mahoney Works")
        guess_erisa(stale.pk, stale.cleaned_text)
        stale.plan_sponsor = company("Fraser Works")
        self.assertEqual(self.save(stale, "plan_sponsor"), ("unknown", ""))

    def test_a_reading_that_replaced_the_guess_meanwhile_is_kept(self):
        PolicyDocument.objects.filter(pk=self.doc.pk).update(
            plan_category="employer_non_erisa", plan_category_source="model"
        )
        self.doc.plan_sponsor = company("Fraser Works")
        self.assertEqual(
            self.save(self.doc, "plan_sponsor"), ("employer_non_erisa", "model")
        )

    def test_another_edit_leaves_the_guess(self):
        self.doc.plan_year = 2026
        self.assertEqual(self.save(self.doc, "plan_year"), GUESS)


class TheRuleItselfTest(TestCase):
    def may(self, **changes):
        values = {
            "document_type": "other",
            "plan_category": "",
            "plan_category_source": "",
            "company_name": "Crumpler Cooperative",
            "company_source": "model",
            "text": EMPLOYER,
        } | changes
        return may_guess_erisa(**values)

    def test_the_plain_case(self):
        self.assertTrue(self.may())

    def test_no_name_no_guess(self):
        self.assertFalse(self.may(company_name=""))

    def test_no_text_is_no_bar(self):
        self.assertTrue(self.may(text=""))


class TheCommandCountsItsGuessesTest(TestCase):
    def run_command(self, *args, found=None):
        async def afind(text, cleaned_text):
            return found or reading()

        out = StringIO()
        with patch(
            "fighthealthinsurance.management.commands.link_plan_sponsors.afind_company",
            afind,
        ):
            call_command("link_plan_sponsors", *args, stdout=out, stderr=StringIO())
        return out.getvalue()

    def setUp(self):
        self.new = shared_row()
        self.linked = named(name="Mahoney Works")
        self.public = named(name="City of Fraser", plan_year=2026)

    def test_counting_gives_the_guesses_their_own_line(self):
        out = self.run_command(found=reading(sponsor=None))
        self.assertIn(
            "would be guessed to be an employer plan under ERISA, "
            "from the employer named: 1",
            out,
        )

    def test_counting_includes_a_company_this_run_would_link(self):
        self.assertIn("from the employer named: 2", self.run_command())

    def test_counting_changes_nothing(self):
        self.run_command()
        self.assertEqual(plan_type(self.linked), ("unknown", ""))

    def test_counting_judges_the_name_the_list_holds_for_the_company(self):
        on_list = PlanSponsor.objects.create(
            name="Crumpler Public Health Authority",
            normalized_name="crumpler public health authority",
            ein="12-3456789",
        )
        found = PlanReading(
            Sponsor("Crumpler Health", on_list.ein, source="model"), True, PlanFacts()
        )
        self.assertIn("from the employer named: 1", self.run_command(found=found))

    def test_apply_guesses_them(self):
        out = self.run_command("--apply")
        self.assertIn("  guessed to be an employer plan under ERISA", out)
        self.assertIn("from the employer named: 2", out)
        self.assertEqual(plan_type(self.new), GUESS)
        self.assertEqual(plan_type(self.linked), GUESS)
        self.assertEqual(plan_type(self.public), ("unknown", ""))

    def test_a_type_the_reading_states_is_filled_and_not_counted_as_a_guess(self):
        found = reading(sponsor=None, plan_category="employer_non_erisa")
        self.assertIn("from the employer named: 0", self.run_command(found=found))

    def test_a_second_run_guesses_nothing_more(self):
        self.run_command("--apply")
        self.assertIn("from the employer named: 0", self.run_command("--apply"))

    def test_no_guess_when_no_model_answered(self):
        found = reading(answered=False)
        out = self.run_command("--apply", found=found)
        self.assertIn("from the employer named: 0", out)
