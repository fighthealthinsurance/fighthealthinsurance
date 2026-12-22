"""A company can go by other names, and each finds the same company.

A company's plan documents often use a short name, and staff may rename a
company to its full one. A reading that then gives the short name must find
the company already on the list, not add a second: that would split its
files and count the company twice. So a company keeps its other names
(PlanSponsorOtherName), and plan_sponsors.match_sponsor looks by EIN, then by
the company's own name, then by another name, never to a company whose EIN
is a different number. No two companies share an other name and none is a
company's own name; staff add and remove them on the company's page, find a
company by one, and a rename keeps the old name unless they remove it.
"""

from io import StringIO
from unittest.mock import AsyncMock, patch

from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse

from fighthealthinsurance import plan_documents_processing as processing
from fighthealthinsurance.admin import PlanSponsorForm
from fighthealthinsurance.models import (
    PlanSponsor,
    PlanSponsorOtherName,
    PolicyDocument,
)
from fighthealthinsurance.plan_sponsor_reader import PlanReading
from fighthealthinsurance.plan_sponsors import (
    SOURCE_MODEL,
    SOURCE_PERSON,
    Sponsor,
    keep_old_name,
    link_sponsor,
    link_typed_employer,
    match_sponsor,
    normalize_name,
    other_name_problem,
)
from fighthealthinsurance.shared_plan_documents import (
    employer_plan_count,
    typed_employer_disagreements,
)
from tests.parallel.test_shared_plans_are_counted_by_company import (
    SPD_NAME_ONLY,
    shared_row,
)

FULL = "Crumpler Cooperative Holdings, Inc."
SHORT = "CCH"


def company(name=FULL, ein=None, *other_names):
    made = PlanSponsor.objects.create(
        name=name, normalized_name=normalize_name(name), ein=ein
    )
    for other in other_names:
        PlanSponsorOtherName.objects.create(sponsor=made, name=other)
    return made


def read_as(name, ein=""):
    return Sponsor(name, ein, source=SOURCE_MODEL)


def other_names(of):
    return sorted(of.other_names.values_list("name", flat=True))


class AnotherNameFindsTheCompanyTest(TestCase):
    def test_a_reading_that_gives_the_short_name_finds_the_company(self):
        crumpler = company(FULL, None, SHORT)
        doc = shared_row(SPD_NAME_ONLY)
        self.assertEqual(link_sponsor(doc.pk, read_as(SHORT)), crumpler)
        doc.refresh_from_db()
        self.assertEqual((doc.plan_sponsor, PlanSponsor.objects.count()), (crumpler, 1))

    def test_without_the_other_name_it_would_be_a_second_company(self):
        company(FULL)
        link_sponsor(shared_row(SPD_NAME_ONLY).pk, read_as(SHORT))
        self.assertEqual(PlanSponsor.objects.count(), 2)

    def test_the_companys_files_count_as_one_company_under_either_name(self):
        company(FULL, None, SHORT)
        link_sponsor(shared_row(SPD_NAME_ONLY).pk, read_as(FULL))
        link_sponsor(shared_row(SPD_NAME_ONLY + " Again.").pk, read_as(SHORT))
        self.assertEqual(employer_plan_count(), 1)

    def test_it_matches_without_punctuation_or_legal_form(self):
        crumpler = company(FULL, None, "C.C.H., Inc.")
        self.assertEqual(match_sponsor(read_as("The CCH")), crumpler)

    def test_a_name_no_company_goes_by_finds_none(self):
        company(FULL, None, SHORT)
        self.assertIsNone(match_sponsor(read_as("Mahoney Shipyards")))

    def test_a_companys_own_name_comes_before_another_companys_other_name(self):
        mills = company("Fraser Mills")
        company("Mahoney Shipyards", None, "Fraser Mills")
        self.assertEqual(match_sponsor(read_as("Fraser Mills")), mills)

    def test_an_ein_comes_before_any_name(self):
        by_ein = company("Mahoney Shipyards", "12-3456789")
        company(FULL, None, SHORT)
        self.assertEqual(match_sponsor(read_as(SHORT, "12-3456789")), by_ein)

    def test_with_an_ein_it_never_finds_a_company_with_a_different_ein(self):
        company(FULL, "98-7654321", SHORT)
        self.assertIsNone(match_sponsor(read_as(SHORT, "12-3456789")))

    def test_without_an_ein_it_finds_the_company_whatever_its_ein(self):
        crumpler = company(FULL, "98-7654321", SHORT)
        self.assertEqual(match_sponsor(read_as(SHORT)), crumpler)

    def test_with_an_ein_it_finds_a_company_with_none_and_gives_it_the_ein(self):
        crumpler = company(FULL, None, SHORT)
        link_sponsor(shared_row(SPD_NAME_ONLY).pk, read_as(SHORT, "12-3456789"))
        crumpler.refresh_from_db()
        self.assertEqual((crumpler.ein, PlanSponsor.objects.count()), ("12-3456789", 1))

    def test_an_employer_typed_by_its_other_name_is_linked_as_the_persons(self):
        crumpler = company(FULL, None, SHORT)
        doc = shared_row(SPD_NAME_ONLY)
        link_typed_employer([doc.pk], "cch")
        doc.refresh_from_db()
        self.assertEqual(
            (doc.plan_sponsor, doc.plan_sponsor_source), (crumpler, SOURCE_PERSON)
        )

    def test_a_typed_other_name_agrees_with_the_company_found(self):
        company(FULL, None, SHORT)
        doc = shared_row(SPD_NAME_ONLY)
        PolicyDocument.objects.filter(pk=doc.pk).update(employer_name="CCH")
        link_sponsor(doc.pk, read_as(FULL))
        self.assertEqual(typed_employer_disagreements(), 0)

    def test_a_typed_name_the_company_does_not_go_by_still_disagrees(self):
        company(FULL, None, SHORT)
        company("Mahoney Shipyards", None, "Mahoney")
        doc = shared_row(SPD_NAME_ONLY)
        PolicyDocument.objects.filter(pk=doc.pk).update(employer_name="Mahoney")
        link_sponsor(doc.pk, read_as(FULL))
        self.assertEqual(typed_employer_disagreements(), 1)


class ALaterLookAtAFileAddsNoSecondCompanyTest(TestCase):
    """The case this was built for: the files are linked to the company
    under its full name, and a later look reads the short name."""

    def look_again(self, doc, reading):
        with patch.object(
            processing, "afind_company", new=AsyncMock(return_value=reading)
        ):
            return async_to_sync(processing.alink_company)(
                str(doc.pk), doc.cleaned_text, doc.cleaned_text
            )

    def linked_file(self, crumpler):
        doc = shared_row(SPD_NAME_ONLY)
        link_sponsor(doc.pk, read_as(FULL))
        doc.refresh_from_db()
        self.assertEqual(doc.plan_sponsor, crumpler)
        return doc

    def test_the_short_name_adds_no_company_and_the_file_keeps_its_own(self):
        crumpler = company(FULL, None, SHORT)
        doc = self.linked_file(crumpler)
        self.look_again(doc, PlanReading(read_as(SHORT), True))
        doc.refresh_from_db()
        self.assertEqual((doc.plan_sponsor, PlanSponsor.objects.count()), (crumpler, 1))

    def test_a_new_file_that_uses_the_short_name_joins_the_company(self):
        crumpler = company(FULL, None, SHORT)
        self.linked_file(crumpler)
        new = shared_row(SPD_NAME_ONLY + " A newer year.")
        self.look_again(new, PlanReading(read_as(SHORT), True))
        new.refresh_from_db()
        self.assertEqual((new.plan_sponsor, employer_plan_count()), (crumpler, 1))

    def test_the_list_of_what_would_be_linked_names_the_company_once(self):
        company(FULL, None, SHORT)
        shared_row(SPD_NAME_ONLY)
        out = StringIO()
        with patch(
            "fighthealthinsurance.management.commands.link_plan_sponsors.afind_company",
            new=AsyncMock(return_value=PlanReading(read_as(SHORT), True)),
        ):
            call_command("link_plan_sponsors", stdout=out)
        self.assertIn(f"  {FULL}: 1", out.getvalue())
        self.assertNotIn("(new)", out.getvalue())


class WhatAnOtherNameCanBeTest(TestCase):
    def test_no_two_companies_share_one(self):
        crumpler = company(FULL, None, SHORT)
        mahoney = company("Mahoney Shipyards")
        self.assertIn(str(crumpler), other_name_problem("C.C.H.", mahoney))

    def test_a_company_is_not_given_one_twice(self):
        crumpler = company(FULL, None, SHORT)
        self.assertEqual(
            other_name_problem("cch", crumpler), "This company already has that name."
        )

    def test_it_is_not_another_companys_own_name(self):
        mills = company("Fraser Mills")
        mahoney = company("Mahoney Shipyards")
        self.assertIn(
            f"{mills} is already a company on the list",
            other_name_problem("Fraser Mills, Inc.", mahoney),
        )

    def test_it_is_not_the_companys_own_name(self):
        mills = company("Fraser Mills")
        self.assertEqual(
            other_name_problem("The Fraser Mills, LLC", mills),
            "That is this company's own name.",
        )

    def test_it_is_a_name(self):
        self.assertEqual(
            other_name_problem(" , Inc. ", company()), "Give the other name."
        )

    def test_a_name_nobody_has_is_fine(self):
        self.assertEqual(other_name_problem(SHORT, company()), "")

    def test_the_check_runs_when_one_is_validated(self):
        company(FULL, None, SHORT)
        second = PlanSponsorOtherName(sponsor=company("Mahoney Shipyards"), name="CCH")
        with self.assertRaises(ValidationError) as refused:
            second.full_clean()
        self.assertIn("name", refused.exception.message_dict)

    def test_the_database_refuses_a_second_copy_whatever_the_check_says(self):
        company(FULL, None, SHORT)
        mahoney = company("Mahoney Shipyards")
        with self.assertRaises(IntegrityError), transaction.atomic():
            PlanSponsorOtherName.objects.create(sponsor=mahoney, name="C.C.H.")

    def test_its_match_name_is_set_from_the_name_at_each_save(self):
        other = PlanSponsorOtherName.objects.create(sponsor=company(), name="C.C.H.")
        other.name = "Crumpler Co-op, LLC"
        other.save()
        other.refresh_from_db()
        self.assertEqual(other.normalized_name, "crumpler co op")

    def test_one_stored_and_not_changed_is_not_checked_again(self):
        # Two employers can share a name: a reading with its own EIN may add
        # a company under a name another goes by. That page still saves.
        crumpler = company(FULL, "98-7654321", SHORT)
        link_sponsor(shared_row(SPD_NAME_ONLY).pk, read_as(SHORT, "12-3456789"))
        self.assertEqual(PlanSponsor.objects.count(), 2)
        crumpler.other_names.get().full_clean()

    def test_one_changed_is_checked(self):
        company("Mahoney Shipyards")
        other = company(FULL, None, SHORT).other_names.get()
        other.name = "Mahoney Shipyards"
        with self.assertRaises(ValidationError):
            other.full_clean()

    def test_removing_the_company_removes_its_other_names(self):
        company(FULL, None, SHORT).delete()
        self.assertEqual(PlanSponsorOtherName.objects.count(), 0)


class ARenameKeepsTheOldNameTest(TestCase):
    def renamed(self, crumpler, to):
        old = crumpler.name
        crumpler.name, crumpler.normalized_name = to, normalize_name(to)
        crumpler.save()
        return keep_old_name(crumpler, old)

    def test_the_old_name_becomes_another_name(self):
        crumpler = company(SHORT)
        self.renamed(crumpler, FULL)
        self.assertEqual(other_names(crumpler), [SHORT])

    def test_a_reading_that_still_gives_the_old_name_finds_the_company(self):
        crumpler = company(SHORT)
        self.renamed(crumpler, FULL)
        self.assertEqual(match_sponsor(read_as(SHORT)), crumpler)

    def test_a_rename_that_changes_only_punctuation_keeps_nothing(self):
        crumpler = company("Crumpler Cooperative")
        self.assertIsNone(self.renamed(crumpler, "The Crumpler Cooperative, LLC"))
        self.assertEqual(other_names(crumpler), [])

    def test_a_rename_to_one_of_its_other_names_swaps_the_two(self):
        crumpler = company(FULL, None, SHORT)
        self.renamed(crumpler, SHORT)
        self.assertEqual(other_names(crumpler), [FULL])

    def test_an_old_name_another_company_has_is_not_kept(self):
        mills = company("Fraser Mills")
        company("Fraser Mills", "12-3456789")
        self.assertIsNone(self.renamed(mills, "Fraser Lumber"))
        self.assertEqual(other_names(mills), [])

    def test_an_old_name_already_kept_is_kept_once(self):
        crumpler = company(SHORT)
        self.renamed(crumpler, FULL)
        self.assertIsNone(keep_old_name(crumpler, SHORT))
        self.assertEqual(other_names(crumpler), [SHORT])


class TheCompanyFormTest(TestCase):
    def test_a_new_company_under_a_name_another_goes_by_is_refused(self):
        crumpler = company(FULL, None, SHORT)
        form = PlanSponsorForm(data={"name": "C.C.H.", "ein": ""})
        self.assertIn(f"{crumpler} already goes by that name", str(form.errors["name"]))

    def test_it_is_refused_with_an_ein_of_its_own_too(self):
        company(FULL, None, SHORT)
        form = PlanSponsorForm(data={"name": SHORT, "ein": "12-3456789"})
        self.assertIn("name", form.errors)

    def test_a_rename_to_a_name_another_goes_by_is_refused(self):
        company(FULL, None, SHORT)
        form = PlanSponsorForm(
            data={"name": SHORT, "ein": ""}, instance=company("Mahoney Shipyards")
        )
        self.assertIn("name", form.errors)

    def test_a_rename_to_one_of_its_own_other_names_is_taken(self):
        form = PlanSponsorForm(
            data={"name": SHORT, "ein": ""}, instance=company(FULL, None, SHORT)
        )
        self.assertTrue(form.is_valid(), form.errors)

    def test_a_company_whose_name_is_not_changed_still_saves(self):
        # Its name is another's other name only by the EIN rule above.
        company(FULL, "98-7654321", SHORT)
        twin = company(SHORT, "12-3456789")
        form = PlanSponsorForm(data={"name": SHORT, "ein": "12-3456780"}, instance=twin)
        self.assertTrue(form.is_valid(), form.errors)


class TheCompanyPageTest(TestCase):
    def setUp(self):
        self.client.force_login(
            get_user_model().objects.create_superuser(
                "staff", "staff@example.com", "made-up-password"
            )
        )

    def save(self, crumpler, name, rows=(), ein=""):
        """Post the company's page: ``rows`` are its other names as typed,
        the stored ones first, each (stored row or None, name, remove)."""
        data = {
            "name": name,
            "ein": ein,
            "other_names-TOTAL_FORMS": str(len(rows)),
            "other_names-INITIAL_FORMS": str(sum(1 for row in rows if row[0])),
            "other_names-MIN_NUM_FORMS": "0",
            "other_names-MAX_NUM_FORMS": "1000",
            "_save": "Save",
        }
        for n, (stored, typed, remove) in enumerate(rows):
            data[f"other_names-{n}-id"] = stored.pk if stored else ""
            data[f"other_names-{n}-sponsor"] = crumpler.pk if crumpler else ""
            data[f"other_names-{n}-name"] = typed
            if remove:
                data[f"other_names-{n}-DELETE"] = "on"
        url = (
            reverse("admin:fighthealthinsurance_plansponsor_change", args=[crumpler.pk])
            if crumpler
            else reverse("admin:fighthealthinsurance_plansponsor_add")
        )
        return self.client.post(url, data, follow=True)

    def refused(self, response):
        """The page came back with an error instead of saving."""
        self.assertEqual(response.redirect_chain, [])
        return response.content.decode()

    def test_the_page_shows_the_companys_other_names_to_edit(self):
        crumpler = company(FULL, None, SHORT)
        response = self.client.get(
            reverse("admin:fighthealthinsurance_plansponsor_change", args=[crumpler.pk])
        )
        self.assertContains(response, 'name="other_names-0-name" value="CCH"')

    def test_staff_add_an_other_name(self):
        crumpler = company(FULL)
        response = self.save(crumpler, FULL, [(None, SHORT, False)])
        self.assertEqual(len(response.redirect_chain), 1)
        self.assertEqual(other_names(crumpler), [SHORT])

    def test_staff_remove_one(self):
        crumpler = company(FULL, None, SHORT)
        self.save(crumpler, FULL, [(crumpler.other_names.get(), SHORT, True)])
        self.assertEqual(other_names(crumpler), [])

    def test_the_page_saves_with_its_other_names_left_alone(self):
        crumpler = company(FULL, None, SHORT)
        response = self.save(
            crumpler, FULL, [(crumpler.other_names.get(), SHORT, False)], "12-3456789"
        )
        self.assertEqual(len(response.redirect_chain), 1)
        self.assertEqual(other_names(crumpler), [SHORT])

    def test_one_another_company_has_is_refused_and_says_who_has_it(self):
        crumpler = company(FULL, None, SHORT)
        mahoney = company("Mahoney Shipyards")
        page = self.refused(self.save(mahoney, mahoney.name, [(None, "C.C.H.", False)]))
        self.assertIn(f"{crumpler} already has that name.", page.replace("&#x27;", "'"))
        self.assertEqual(other_names(mahoney), [])

    def test_one_that_is_another_companys_own_name_is_refused(self):
        company("Fraser Mills")
        mahoney = company("Mahoney Shipyards")
        page = self.refused(
            self.save(mahoney, mahoney.name, [(None, "Fraser Mills", False)])
        )
        self.assertIn("Fraser Mills is already a company on the list", page)

    def test_one_that_is_the_companys_own_name_is_refused(self):
        mahoney = company("Mahoney Shipyards")
        page = self.refused(
            self.save(mahoney, mahoney.name, [(None, "Mahoney Shipyards Inc", False)])
        )
        self.assertIn("own name", page)

    def test_one_typed_twice_is_refused(self):
        crumpler = company(FULL)
        page = self.refused(
            self.save(crumpler, FULL, [(None, SHORT, False), (None, "C.C.H.", False)])
        )
        self.assertIn("That name is here twice.", page)
        self.assertEqual(other_names(crumpler), [])

    def test_a_new_company_is_added_with_its_other_names(self):
        self.save(None, FULL, [(None, SHORT, False)])
        self.assertEqual(other_names(PlanSponsor.objects.get()), [SHORT])

    def test_a_new_companys_own_name_is_refused_as_its_other_name(self):
        page = self.refused(self.save(None, FULL, [(None, FULL, False)]))
        self.assertIn("own name", page)
        self.assertEqual(PlanSponsor.objects.count(), 0)

    def test_a_rename_keeps_the_old_name_and_says_so(self):
        crumpler = company(SHORT)
        response = self.save(crumpler, FULL)
        self.assertEqual(other_names(crumpler), [SHORT])
        self.assertIn("is kept as another name", response.content.decode())

    def test_after_a_rename_the_old_name_adds_no_second_company(self):
        crumpler = company(SHORT)
        self.save(crumpler, FULL)
        link_sponsor(shared_row(SPD_NAME_ONLY).pk, read_as(SHORT))
        self.assertEqual(PlanSponsor.objects.get(), crumpler)

    def test_a_kept_name_staff_remove_stays_removed(self):
        crumpler = company(SHORT)
        self.save(crumpler, FULL)
        self.save(crumpler, FULL, [(crumpler.other_names.get(), SHORT, True)])
        self.save(crumpler, FULL, [], "12-3456789")
        self.assertEqual(other_names(crumpler), [])

    def test_a_save_that_changes_no_name_keeps_nothing(self):
        crumpler = company(FULL)
        self.save(crumpler, FULL, [], "12-3456789")
        self.assertEqual(other_names(crumpler), [])

    def test_the_old_name_typed_in_the_same_save_is_kept_once(self):
        crumpler = company(SHORT)
        response = self.save(crumpler, FULL, [(None, SHORT, False)])
        self.assertEqual(len(response.redirect_chain), 1)
        self.assertEqual(other_names(crumpler), [SHORT])

    def test_a_rename_to_one_of_its_other_names_swaps_the_two(self):
        crumpler = company(FULL, None, SHORT)
        response = self.save(
            crumpler, SHORT, [(crumpler.other_names.get(), SHORT, False)]
        )
        self.assertEqual(len(response.redirect_chain), 1)
        crumpler.refresh_from_db()
        self.assertEqual((crumpler.name, other_names(crumpler)), (SHORT, [FULL]))

    def test_a_rename_to_a_name_another_goes_by_is_refused(self):
        company(FULL, None, SHORT)
        mahoney = company("Mahoney Shipyards")
        self.refused(self.save(mahoney, SHORT))
        mahoney.refresh_from_db()
        self.assertEqual(mahoney.name, "Mahoney Shipyards")

    def test_the_list_finds_a_company_by_an_other_name(self):
        crumpler = company(FULL, None, SHORT)
        company("Mahoney Shipyards")
        response = self.client.get(
            reverse("admin:fighthealthinsurance_plansponsor_changelist"), {"q": "cch"}
        )
        self.assertEqual(list(response.context["cl"].result_list), [crumpler])

    def test_the_list_shows_a_companys_other_names(self):
        company(FULL, None, SHORT, "Crumpler Co-op")
        response = self.client.get(
            reverse("admin:fighthealthinsurance_plansponsor_changelist")
        )
        self.assertContains(response, "CCH, Crumpler Co-op")

    def test_a_search_that_matches_two_other_names_counts_each_file_once(self):
        crumpler = company(FULL, None, SHORT, "CCH Group")
        for n in range(2):
            link_sponsor(shared_row(f"{SPD_NAME_ONLY} Page {n}.").pk, read_as(FULL))
        response = self.client.get(
            reverse("admin:fighthealthinsurance_plansponsor_changelist"), {"q": "cch"}
        )
        (found,) = response.context["cl"].result_list
        self.assertEqual((found, found.document_count), (crumpler, 2))

    def picked(self, term):
        """What the company picker on a document's page offers for ``term``."""
        response = self.client.get(
            reverse("admin:autocomplete"),
            {
                "app_label": "fighthealthinsurance",
                "model_name": "policydocument",
                "field_name": "plan_sponsor",
                "term": term,
            },
        )
        return [found["text"] for found in response.json()["results"]]

    def test_the_picker_on_a_file_finds_the_company_by_an_other_name(self):
        company(FULL, None, SHORT, "CCH Group")
        company("Mahoney Shipyards")
        self.assertEqual(self.picked("cch"), [FULL])

    def test_the_picker_lists_companies_by_name(self):
        company("Mahoney Shipyards", None, "Mahoney Yard Works")
        company("Fraser Mills", None, "Fraser Yard Works")
        self.assertEqual(self.picked("yard works"), ["Fraser Mills", "Mahoney Shipyards"])
