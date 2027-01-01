"""An insurer copied onto a shared plan file from its appeal is settled by
the file, and a reading keeps what it learns of the plan even when the
company it names fails.

A copy shared from an appeal took the denial's insurer as the plan's. That
value describes the denial letter: it was once a different insurer than the
file named, and once ended in a stray possessive. Now it is marked as from
the appeal and unchecked, and the file's reading settles it: kept when the
text gives it as the insurer, left unchecked when the text only mentions
it, replaced by the insurer our model reads in
the file, dropped with the appeal's catalog company when the text never
names it. A row that is not a plan loses it unread. link_plan_sponsors does
the same for rows already read, counting unless told to apply.

A model that gives a benefit summary's insurer as its sponsor fails the
sponsor's checks; what its answer says of the insurer, year and type is
still checked and kept.
"""

import json
import uuid
from contextlib import contextmanager
from io import StringIO
from unittest.mock import AsyncMock, patch

from asgiref.sync import async_to_sync
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from fighthealthinsurance.models import (
    Denial,
    InsuranceCompany,
    PlanSponsor,
    PolicyDocument,
)
from fighthealthinsurance.plan_documents_processing import (
    DROPPED,
    KEPT,
    REPLACED,
    alink_company,
    lookup_finished,
    clean,
    settled_insurer,
)
from fighthealthinsurance.plan_sponsor_reader import PlanFacts, PlanReading, aread_plan
from fighthealthinsurance.plan_sponsors import Sponsor
from fighthealthinsurance.shared_plan_documents import details_from_denial

PAGE_ONE = (
    "Summary of Benefits and Coverage: What this Plan Covers & What You Pay\n"
    "Crumpler Health Mutual: Gold PPO    Coverage Period: 01/01/2026 - 12/31/2026\n"
    "This plan pays after Medicare when you have both.\n"
) + ("Covered services and what the plan pays. You pay less in network. " * 20)

FACTS = {
    "insurer": "Crumpler Health Mutual",
    "insurer_evidence": "Crumpler Health Mutual: Gold PPO",
    "plan_year": 2026,
    "plan_year_evidence": "Coverage Period: 01/01/2026 - 12/31/2026",
}
APPEAL = PolicyDocument.INSURER_FROM_APPEAL
CHECKED = PolicyDocument.INSURER_APPEAL_CHECKED


def answer(**fields):
    return json.dumps({"sponsor": None, "ein": None, "evidence": None} | fields)


@contextmanager
def models_say(*answers):
    """Our internal models, faked: each gives its answer in turn until the
    reading's check takes one."""

    async def fake(system_prompts, prompt, validator=None, **kwargs):
        for said in answers:
            if validator is None or validator(said):
                return said
        return None

    with patch("fighthealthinsurance.ml.ml_inference.infer_with_fallback", fake):
        yield


def reading(insurer="", answered=True):
    return PlanReading(None, answered, PlanFacts(insurer_name=insurer))


def appeal_copy(insurer, text=PAGE_ONE, **fields):
    values = {
        "source": PolicyDocument.SOURCE_SHARED_APPEAL,
        "share_batch": uuid.uuid4(),
        "shared_at": timezone.now(),
        "fingerprint": uuid.uuid4().hex,
        "processing_status": PolicyDocument.PROCESSING_READY,
        "cleaned_text": text,
        "insurer_name": insurer,
        "insurer_name_source": APPEAL,
    } | fields
    return PolicyDocument.objects.create(**values)


def link(doc, *answers):
    with models_say(*answers):
        async_to_sync(alink_company)(str(doc.pk), doc.cleaned_text, doc.cleaned_text)
    doc.refresh_from_db()
    return doc


def insurer(doc):
    return (doc.insurer_name, doc.insurer_name_source)


class TheCopyTakesTheDenialsInsurerUncheckedTest(TestCase):
    def details(self, insurance_company):
        denial = Denial.objects.create(
            hashed_email="hashed", insurance_company=insurance_company
        )
        return details_from_denial(denial)

    def test_the_denials_insurer_is_marked_as_from_the_appeal(self):
        details = self.details("Crumpler Health Mutual")
        self.assertEqual(
            (details["insurer_name"], details["insurer_name_source"]),
            ("Crumpler Health Mutual", APPEAL),
        )

    def test_a_possessive_at_its_end_is_taken_off(self):
        for given in ("Crumpler Health Mutual's", "Crumpler Health Mutual’s"):
            with self.subTest(given):
                self.assertEqual(
                    self.details(given)["insurer_name"], "Crumpler Health Mutual"
                )

    def test_a_denial_with_no_insurer_marks_nothing(self):
        details = self.details("")
        self.assertEqual(
            (details["insurer_name"], details["insurer_name_source"]), ("", "")
        )


class WhatTheFileDecidesTest(TestCase):
    """settled_insurer, on its own."""

    def settle(self, carried, read="", answered=True, text=PAGE_ONE):
        return settled_insurer(carried, reading(read, answered), text)

    def test_one_the_text_names_is_kept_when_the_model_read_none(self):
        self.assertEqual(
            self.settle("Crumpler Health Mutual"),
            ("Crumpler Health Mutual", CHECKED, KEPT),
        )

    def test_one_the_text_never_names_is_dropped(self):
        self.assertEqual(self.settle("Mahoney Mutual"), ("", "", DROPPED))

    def test_a_clipped_word_is_not_named_by_the_whole_word(self):
        # "Medicar" is not supported by a text that says "Medicare".
        self.assertEqual(self.settle("Medicar"), ("", "", DROPPED))

    def test_the_insurer_the_model_read_replaces_another_the_text_mentions(self):
        self.assertEqual(
            self.settle("Medicare", read="Crumpler Health Mutual"),
            ("Crumpler Health Mutual", "model", REPLACED),
        )

    def test_the_fuller_name_the_model_read_replaces_the_shorter(self):
        self.assertEqual(
            self.settle("Crumpler Health", read="Crumpler Health Mutual"),
            ("Crumpler Health Mutual", "model", REPLACED),
        )

    def test_the_carried_name_is_kept_when_it_is_the_fuller_and_named(self):
        self.assertEqual(
            self.settle("Crumpler Health Mutual", read="Crumpler Health"),
            ("Crumpler Health Mutual", CHECKED, KEPT),
        )

    def test_a_name_spaced_another_way_is_still_named(self):
        self.assertEqual(
            self.settle("CrumplerHealth Mutual")[2],
            KEPT,
        )

    def test_one_the_text_only_mentions_waits_unchecked(self):
        # "This plan pays after Medicare" does not make Medicare its insurer.
        self.assertIsNone(self.settle("Medicare"))

    def test_one_the_text_names_as_the_insurer_is_kept(self):
        text = "Benefit summary\nThis plan is insured by Mahoney Mutual.\n" + (
            "What the plan pays. " * 20
        )
        self.assertEqual(
            self.settle("Mahoney Mutual", text=text),
            ("Mahoney Mutual", CHECKED, KEPT),
        )

    def test_one_the_text_says_is_not_the_insurer_waits(self):
        text = "Benefit summary\nMahoney Mutual is not the insurer of this plan.\n"
        self.assertIsNone(self.settle("Mahoney Mutual", text=text))

    def test_role_words_in_the_name_itself_do_not_make_it_the_insurer(self):
        text = "Benefit summary\nCopyright Crumpler Insurance Company.\n" + (
            "What the plan pays. " * 20
        )
        self.assertIsNone(self.settle("Crumpler Insurance Company", text=text))

    def test_a_fuller_carried_name_the_text_gives_as_another_company_is_replaced(self):
        text = (
            "Insured by Crumpler Health. "
            "Crumpler Health Mutual is a separate affiliate.\n"
        ) + ("What the plan pays. " * 20)
        self.assertEqual(
            self.settle("Crumpler Health Mutual", read="Crumpler Health", text=text),
            ("Crumpler Health", "model", REPLACED),
        )

    def test_the_employer_that_self_insures_the_plan_waits(self):
        text = "Benefit summary\nThe Plan is self-insured by Mahoney Clinic.\n" + (
            "What the plan pays. " * 20
        )
        self.assertIsNone(self.settle("Mahoney Clinic", text=text))

    def test_the_plans_sponsor_waits_even_where_the_text_says_it_pays(self):
        text = "Benefit summary\nBenefits are paid by Mahoney Clinic.\n" + (
            "What the plan pays. " * 20
        )
        sponsored = PlanReading(Sponsor("Mahoney Clinic", "12-3456789"), True)
        self.assertIsNone(settled_insurer("Mahoney Clinic", sponsored, text))

    def test_one_the_text_names_waits_when_no_model_answered(self):
        self.assertIsNone(self.settle("Medicare", answered=False))

    def test_one_the_text_never_names_is_dropped_without_a_model(self):
        self.assertEqual(
            self.settle("Mahoney Mutual", answered=False), ("", "", DROPPED)
        )


class TheReadingSettlesTheCopiedInsurerTest(TestCase):
    def test_one_the_file_names_is_kept_and_marked_checked(self):
        doc = link(appeal_copy("Crumpler Health Mutual"), answer())
        self.assertEqual(insurer(doc), ("Crumpler Health Mutual", CHECKED))

    def test_another_insurer_is_replaced_by_the_files(self):
        doc = link(appeal_copy("Medicare"), answer(**FACTS))
        self.assertEqual(insurer(doc), ("Crumpler Health Mutual", "model"))

    def test_one_the_file_never_names_is_dropped(self):
        doc = link(appeal_copy("Mahoney Mutual"), answer())
        self.assertEqual(insurer(doc), ("", ""))

    def test_a_dropped_one_takes_the_appeals_catalog_company_with_it(self):
        company = InsuranceCompany.objects.create(name="Mahoney Mutual")
        doc = link(
            appeal_copy("Mahoney Mutual", insurance_company_obj=company), answer()
        )
        self.assertIsNone(doc.insurance_company_obj)

    def test_a_replaced_one_takes_the_appeals_catalog_company_with_it(self):
        company = InsuranceCompany.objects.create(name="Medicare")
        doc = link(
            appeal_copy("Medicare", insurance_company_obj=company), answer(**FACTS)
        )
        self.assertIsNone(doc.insurance_company_obj)

    def test_a_kept_one_keeps_the_appeals_catalog_company(self):
        company = InsuranceCompany.objects.create(name="Crumpler Health Mutual")
        doc = link(
            appeal_copy("Crumpler Health Mutual", insurance_company_obj=company),
            answer(),
        )
        self.assertEqual(doc.insurance_company_obj, company)

    def test_a_fuller_name_for_the_same_company_keeps_the_catalog_company(self):
        company = InsuranceCompany.objects.create(name="Crumpler Health")
        doc = link(
            appeal_copy("Crumpler Health", insurance_company_obj=company),
            answer(**FACTS),
        )
        self.assertEqual(
            (doc.insurer_name, doc.insurance_company_obj),
            ("Crumpler Health Mutual", company),
        )

    def test_a_fuller_name_the_catalog_holds_as_another_company_takes_its_place(self):
        short = InsuranceCompany.objects.create(name="Crumpler Health")
        full = InsuranceCompany.objects.create(name="Crumpler Health Mutual")
        doc = link(
            appeal_copy("Crumpler Health", insurance_company_obj=short),
            answer(**FACTS),
        )
        self.assertEqual(
            (insurer(doc), doc.insurance_company_obj),
            (("Crumpler Health Mutual", "model"), full),
        )

    def test_a_part_of_the_company_with_a_longer_name_takes_its_place(self):
        parent = InsuranceCompany.objects.create(name="Crumpler")
        part = InsuranceCompany.objects.create(
            name="Crumpler Health", parent_company=parent
        )
        doc = link(
            appeal_copy("Crumpler", insurance_company_obj=parent), answer(**FACTS)
        )
        self.assertEqual(
            (doc.insurer_name, doc.insurance_company_obj),
            ("Crumpler Health Mutual", part),
        )

    def test_a_carried_name_the_catalog_holds_as_another_company_is_replaced(self):
        short = InsuranceCompany.objects.create(name="Crumpler Health")
        full = InsuranceCompany.objects.create(name="Crumpler Health Mutual")
        text = (
            "Insured by Crumpler Health. A sister company is Crumpler Health Mutual.\n"
        )
        doc = link(
            appeal_copy(
                "Crumpler Health Mutual",
                text=text + PAGE_ONE,
                insurance_company_obj=full,
            ),
            answer(
                insurer="Crumpler Health",
                insurer_evidence="Insured by Crumpler Health.",
            ),
        )
        self.assertEqual(
            (insurer(doc), doc.insurance_company_obj),
            (("Crumpler Health", "model"), short),
        )

    def test_an_insurer_the_person_gave_is_never_settled(self):
        doc = link(appeal_copy("Mahoney Mutual", insurer_name_source=""), answer())
        self.assertEqual(insurer(doc), ("Mahoney Mutual", ""))

    def test_an_insurer_staff_set_is_never_settled(self):
        doc = link(
            appeal_copy("Mahoney Mutual", insurer_name_source="staff"),
            answer(**FACTS),
        )
        self.assertEqual(insurer(doc), ("Mahoney Mutual", "staff"))

    def test_the_other_facts_are_still_filled(self):
        doc = link(appeal_copy("Medicare"), answer(**FACTS))
        self.assertEqual((doc.plan_year, doc.plan_year_source), (2026, "model"))


class ARowThatIsNotAPlanLosesItTest(TestCase):
    def run_command(self, name, *args):
        out = StringIO()
        with patch(
            "fighthealthinsurance.plan_sponsor_reader.aread_plan",
            AsyncMock(return_value=reading()),
        ):
            call_command(name, *args, stdout=out)
        return out.getvalue()

    def not_a_plan(self, status):
        company = InsuranceCompany.objects.create(name=f"Mahoney Mutual {status}")
        return appeal_copy(
            "Mahoney Mutual",
            text="",
            processing_status=status,
            insurance_company_obj=company,
        )

    def test_the_list_counts_them_and_changes_nothing(self):
        doc = self.not_a_plan(PolicyDocument.PROCESSING_PERSONAL)
        out = self.run_command("link_plan_sponsors")
        doc.refresh_from_db()
        self.assertEqual(
            ("dropped on rows that are not plans 1" in out, insurer(doc)),
            (True, ("Mahoney Mutual", APPEAL)),
        )

    def test_apply_drops_it_with_its_catalog_company(self):
        for status in (
            PolicyDocument.PROCESSING_PERSONAL,
            PolicyDocument.PROCESSING_NOT_A_PLAN,
        ):
            with self.subTest(status):
                doc = self.not_a_plan(status)
                self.run_command("link_plan_sponsors", "--apply")
                doc.refresh_from_db()
                self.assertEqual(
                    (insurer(doc), doc.insurance_company_obj), (("", ""), None)
                )

    def test_a_row_newly_marked_not_a_plan_loses_it(self):
        doc = appeal_copy("Mahoney Mutual", text="A recipe for soup. " * 40)
        self.run_command("check_shared_document_kinds", "--apply")
        doc.refresh_from_db()
        self.assertEqual(
            (doc.processing_status, insurer(doc)),
            (PolicyDocument.PROCESSING_NOT_A_PLAN, ("", "")),
        )

    def test_the_kinds_check_counts_what_it_would_drop_and_changes_nothing(self):
        marked = self.not_a_plan(PolicyDocument.PROCESSING_PERSONAL)
        appeal_copy("Mahoney Mutual", text="A recipe for soup. " * 40)
        out = self.run_command("check_shared_document_kinds")
        marked.refresh_from_db()
        self.assertEqual(
            (
                "2 shared file(s) that are not plans would lose an insurer" in out,
                insurer(marked),
            ),
            (True, ("Mahoney Mutual", APPEAL)),
        )

    def test_the_kinds_check_says_how_many_it_dropped(self):
        self.not_a_plan(PolicyDocument.PROCESSING_PERSONAL)
        appeal_copy("Mahoney Mutual", text="A recipe for soup. " * 40)
        out = self.run_command("check_shared_document_kinds", "--apply")
        self.assertIn("2 lost an insurer copied from their appeal", out)

    def test_an_insurer_the_person_gave_stays_on_a_row_that_is_not_a_plan(self):
        doc = appeal_copy(
            "Mahoney Mutual",
            insurer_name_source="",
            processing_status=PolicyDocument.PROCESSING_NOT_A_PLAN,
        )
        self.run_command("link_plan_sponsors", "--apply")
        doc.refresh_from_db()
        self.assertEqual(insurer(doc), ("Mahoney Mutual", ""))


class RowsAlreadyReadAreSettledByTheCommandTest(TestCase):
    def run_command(self, read, *args):
        out = StringIO()
        with patch(
            "fighthealthinsurance.plan_sponsor_reader.aread_plan",
            AsyncMock(return_value=read),
        ):
            call_command("link_plan_sponsors", *args, stdout=out)
        return out.getvalue()

    def full_row(self, carried):
        # Every other fact given, so only the unchecked insurer brings it in.
        company = PlanSponsor.objects.create(
            name=f"Fraser Mills {uuid.uuid4().hex[:6]}",
            normalized_name=uuid.uuid4().hex,
        )
        return appeal_copy(
            carried,
            plan_year=2025,
            plan_category="aca_marketplace",
            plan_sponsor=company,
            plan_sponsor_source="staff",
        )

    def test_a_row_with_an_unchecked_insurer_is_looked_at(self):
        self.full_row("Medicare")
        out = self.run_command(reading("Crumpler Health Mutual"))
        self.assertIn("1 document(s) looked at", out)

    def test_the_list_counts_what_it_would_do_and_writes_nothing(self):
        kept = self.full_row("Crumpler Health Mutual")
        self.full_row("Medicare")
        self.full_row("Mahoney Mutual")
        out = self.run_command(reading())
        kept.refresh_from_db()
        self.assertEqual(
            (
                # "Medicare" is only mentioned, so it waits uncounted.
                "insurers copied from the appeal would be: kept 1, "
                "replaced by the file's 0, dropped 1" in out,
                insurer(kept),
            ),
            (True, ("Crumpler Health Mutual", APPEAL)),
        )

    def test_the_list_names_no_insurer(self):
        self.full_row("Mahoney Mutual")
        out = self.run_command(reading("Crumpler Health Mutual"))
        for name in ("Mahoney", "Crumpler Health"):
            with self.subTest(name):
                self.assertNotIn(name, out)

    def test_apply_replaces_it_and_counts_it_once(self):
        doc = self.full_row("Medicare")
        out = self.run_command(reading("Crumpler Health Mutual"), "--apply")
        doc.refresh_from_db()
        self.assertEqual(
            (insurer(doc), "replaced by the file's 1" in out, "insurer 0" in out),
            (("Crumpler Health Mutual", "model"), True, True),
        )

    def test_a_checked_row_is_not_looked_at_again(self):
        self.full_row("Crumpler Health Mutual")
        self.run_command(reading(), "--apply")
        self.assertIn("0 document(s) looked at", self.run_command(reading()))


class TheCommandCountsWhatAnUnfinishedLookupChangesTest(TestCase):
    """A lookup no model finished can still fill facts (from an answer whose
    company failed) and drop an insurer the text never names."""

    UNFINISHED = PlanReading(None, False, PlanFacts(plan_year=2026))

    def run_command(self, *args):
        out = StringIO()
        with patch(
            "fighthealthinsurance.plan_sponsor_reader.aread_plan",
            AsyncMock(return_value=self.UNFINISHED),
        ), patch(
            "fighthealthinsurance.plan_sponsors.identify_sponsor", return_value=None
        ):
            call_command("link_plan_sponsors", *args, stdout=out, stderr=StringIO())
        return out.getvalue()

    def test_the_list_counts_them(self):
        appeal_copy("Mahoney Mutual")
        out = self.run_command()
        self.assertEqual(
            ("plan year 1" in out, "dropped 1;" in out, "1 failed this time" in out),
            (True, True, True),
        )

    def test_apply_counts_what_it_changed(self):
        doc = appeal_copy("Mahoney Mutual")
        out = self.run_command("--apply")
        doc.refresh_from_db()
        self.assertEqual(
            (doc.plan_year, insurer(doc), "plan year 1" in out, "dropped 1;" in out),
            (2026, ("", ""), True, True),
        )


class StaffSettingTheCatalogCompanySettlesTheInsurerTest(TestCase):
    def test_a_catalog_company_staff_set_marks_the_insurer_as_theirs(self):
        from django.contrib.admin.sites import AdminSite
        from django.contrib.auth import get_user_model
        from django.test import RequestFactory

        from fighthealthinsurance.admin import PolicyDocumentAdmin

        doc = appeal_copy("Mahoney Mutual")
        request = RequestFactory().post("/")
        request.user = get_user_model().objects.create_superuser(
            username="rebecca_cole", password="pw-for-tests", email=""
        )

        class Form:
            changed_data = ["insurance_company_obj"]

        doc.insurance_company_obj = InsuranceCompany.objects.create(name="Mahoney")
        PolicyDocumentAdmin(PolicyDocument, AdminSite()).save_model(
            request, doc, Form(), change=True
        )
        link(doc, answer())
        self.assertEqual(
            (insurer(doc), doc.insurance_company_obj.name),
            (("Mahoney Mutual", "staff"), "Mahoney"),
        )


class StaffMarkingARowPersonalDropsTheUncheckedInsurerTest(TestCase):
    def test_the_admin_action_drops_it(self):
        from django.contrib.auth import get_user_model
        from django.urls import reverse

        doc = appeal_copy("Mahoney Mutual")
        self.client.force_login(
            get_user_model().objects.create_superuser(
                username="rebecca_cole", password="pw-for-tests", email=""
            )
        )
        self.client.post(
            reverse("admin:fighthealthinsurance_policydocument_changelist"),
            {"action": "mark_personal", "_selected_action": [str(doc.pk)]},
        )
        doc.refresh_from_db()
        self.assertEqual(
            (doc.processing_status, insurer(doc)),
            (PolicyDocument.PROCESSING_PERSONAL, ("", "")),
        )


class TheActionWorksOnAListFilteredByStatusTest(TestCase):
    def test_a_row_picked_from_the_ready_list_still_loses_it(self):
        from django.contrib.admin.sites import AdminSite
        from django.contrib.auth import get_user_model
        from django.contrib.messages.storage.fallback import FallbackStorage
        from django.test import RequestFactory

        from fighthealthinsurance.admin import PolicyDocumentAdmin

        doc = appeal_copy("Mahoney Mutual")
        request = RequestFactory().post("/")
        request.user = get_user_model().objects.create_superuser(
            username="rebecca_cole", password="pw-for-tests", email=""
        )
        request.session = {}
        request._messages = FallbackStorage(request)
        ready_only = PolicyDocument.objects.filter(
            processing_status=PolicyDocument.PROCESSING_READY
        )
        PolicyDocumentAdmin(PolicyDocument, AdminSite()).mark_personal(
            request, ready_only
        )
        doc.refresh_from_db()
        self.assertEqual(insurer(doc), ("", ""))


class TheActionTouchesOnlyTheRowsItWasGivenTest(TestCase):
    def test_a_row_that_joins_the_list_mid_action_is_left_whole(self):
        from django.contrib.admin.sites import AdminSite
        from django.contrib.auth import get_user_model
        from django.contrib.messages.storage.fallback import FallbackStorage
        from django.test import RequestFactory

        from fighthealthinsurance.admin import PolicyDocumentAdmin

        picked = appeal_copy("Mahoney Mutual")
        late = []

        class ListThatGrows:
            # The changelist's rows, with one more arriving once they are read.
            def values_list(self, *args, **kwargs):
                found = list(PolicyDocument.objects.values_list(*args, **kwargs))
                late.append(appeal_copy("Mahoney Mutual"))
                return found

            def filter(self, *args, **kwargs):
                return PolicyDocument.objects.filter(*args, **kwargs)

        request = RequestFactory().post("/")
        request.user = get_user_model().objects.create_superuser(
            username="rebecca_cole", password="pw-for-tests", email=""
        )
        request.session = {}
        request._messages = FallbackStorage(request)
        PolicyDocumentAdmin(PolicyDocument, AdminSite()).mark_personal(
            request, ListThatGrows()
        )
        picked.refresh_from_db()
        late[0].refresh_from_db()
        self.assertEqual(
            (picked.processing_status, insurer(picked)),
            (PolicyDocument.PROCESSING_PERSONAL, ("", "")),
        )
        self.assertEqual(
            (late[0].processing_status, insurer(late[0])),
            (PolicyDocument.PROCESSING_READY, ("Mahoney Mutual", "appeal")),
        )


class TheMigrationMarksOnlyRowsStaffNeverTouchedTest(TestCase):
    def test_a_row_whose_insurer_fields_staff_changed_is_left_unmarked(self):
        import importlib

        from django.apps import apps
        from django.contrib.admin.models import CHANGE, LogEntry
        from django.contrib.auth import get_user_model
        from django.contrib.contenttypes.models import ContentType

        touched = appeal_copy("Mahoney Mutual", insurer_name_source="")
        untouched = appeal_copy("Mahoney Mutual", insurer_name_source="")
        typed = appeal_copy(
            "Mahoney Mutual",
            insurer_name_source="",
            source=PolicyDocument.SOURCE_SHARED,
        )
        LogEntry.objects.create(
            user=get_user_model().objects.create_superuser(
                username="rebecca_cole", password="pw-for-tests", email=""
            ),
            content_type=ContentType.objects.get_for_model(PolicyDocument),
            object_id=str(touched.pk),
            object_repr="a shared file",
            action_flag=CHANGE,
            change_message='[{"changed": {"fields": ["Insurance company obj"]}}]',
        )
        migration = importlib.import_module(
            "fighthealthinsurance.migrations."
            "0281_policydocument_insurer_from_the_appeal"
        )
        migration.mark_appeal_insurers(apps, None)
        for doc in (touched, untouched, typed):
            doc.refresh_from_db()
        self.assertEqual(
            (
                touched.insurer_name_source,
                untouched.insurer_name_source,
                typed.insurer_name_source,
            ),
            ("", APPEAL, ""),
        )


class AnAnswerWhoseCompanyFailsStillGivesThePlanFactsTest(TestCase):
    def setUp(self):
        InsuranceCompany.objects.create(name="Crumpler Health Mutual")

    def read(self, *answers):
        with models_say(*answers):
            return async_to_sync(aread_plan)(PAGE_ONE, clean(PAGE_ONE))

    INSURER_AS_SPONSOR = answer(
        sponsor="Crumpler Health Mutual",
        evidence="Crumpler Health Mutual: Gold PPO",
        **FACTS,
    )

    def test_the_insurer_given_as_the_sponsor_is_no_sponsor(self):
        self.assertIsNone(self.read(self.INSURER_AS_SPONSOR).sponsor)

    def test_its_insurer_and_year_are_kept(self):
        facts = self.read(self.INSURER_AS_SPONSOR).facts
        self.assertEqual(
            (facts.insurer_name, facts.plan_year), ("Crumpler Health Mutual", 2026)
        )

    def test_it_is_no_answer_used(self):
        self.assertFalse(self.read(self.INSURER_AS_SPONSOR).answered)

    def test_the_lookup_is_finished_all_the_same(self):
        # The same answer would come back on every retry.
        self.assertTrue(lookup_finished(self.read(self.INSURER_AS_SPONSOR)))

    def test_the_row_gets_the_facts(self):
        doc = appeal_copy("", insurer_name_source="")
        link(doc, self.INSURER_AS_SPONSOR)
        self.assertEqual(
            (insurer(doc), doc.plan_year, doc.company_lookup_failures),
            (("Crumpler Health Mutual", "model"), 2026, 0),
        )

    def test_each_fact_comes_from_the_earliest_answer_that_gives_it(self):
        made_up = answer(sponsor="Nobody Named Here", evidence="not in the file")
        year_only = answer(
            sponsor="Nobody Named Here",
            evidence="not in the file",
            plan_year=2026,
            plan_year_evidence=FACTS["plan_year_evidence"],
        )
        facts = self.read(made_up, year_only, self.INSURER_AS_SPONSOR).facts
        self.assertEqual(
            (facts.insurer_name, facts.plan_year), ("Crumpler Health Mutual", 2026)
        )

    def test_an_answer_that_is_used_gives_the_facts_alone(self):
        used = answer(insurer=None, plan_year=None)
        facts = self.read(self.INSURER_AS_SPONSOR, used).facts
        self.assertEqual(facts, PlanFacts())
