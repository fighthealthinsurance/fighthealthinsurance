"""A shared file that is a drug list, an individual policy, a Medicare plan
or a federal employee plan is kept and read, and is not a plan through work.

Such files once sat as employer plans waiting for a company. Now a reading
labels the kind its first page plainly gives (plan_coverage_kind): a drug
list as its document type, the others as its plan type, marked as read by
our rules. Only what nobody chose is filled. A file of these kinds keeps
its text, is never linked to a company, is not "naming no company" in the
staff summary, and a company already on its row no longer counts toward
the goal. The staff summary splits the documents read by kind.
check_shared_plan_kinds labels rows already read, counting unless --apply.
"""

import datetime
import json
import uuid
from io import StringIO
from unittest.mock import patch

from asgiref.sync import async_to_sync
from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from fighthealthinsurance.chat_forms import UnderstandPolicyForm
from fighthealthinsurance.models import PlanSponsor, PolicyDocument
from fighthealthinsurance.plan_coverage_kind import coverage_kind
from fighthealthinsurance.plan_documents_processing import (
    alink_company,
    aprocess_document,
    kind_changes,
    label_kind,
)
from fighthealthinsurance.plan_documents_summary import window_counts
from fighthealthinsurance.shared_plan_documents import employer_plan_count, share_counts

BODY = "Covered services and what the plan pays for them. " * 40
DRUG_LIST = "2026 Formulary\nCrumpler Health Mutual\n" + BODY
FEDERAL = "2026 Plan Brochure\nFederal Employees Health Benefits Program\n" + BODY
MEDICARE = "Evidence of Coverage\nCrumpler Gold is a Medicare Advantage plan.\n" + BODY
INDIVIDUAL = (
    "Individual Health Policy\nSold on the Health Insurance Marketplace.\n" + BODY
)
EMPLOYER = (
    "Summary of Benefits and Coverage\nPlan Sponsor: Crumpler Cooperative\n" + BODY
)
SPONSOR_ANSWER = json.dumps(
    {
        "sponsor": "Crumpler Cooperative",
        "ein": None,
        "evidence": "Plan Sponsor: Crumpler Cooperative",
    }
)
TODAY = datetime.date(2026, 11, 28)


def shared_row(text, **fields):
    values = {
        "source": PolicyDocument.SOURCE_SHARED,
        "share_batch": uuid.uuid4(),
        "shared_at": timezone.now(),
        "fingerprint": uuid.uuid4().hex,
        "processing_status": PolicyDocument.PROCESSING_READY,
        "cleaned_text": text,
    } | fields
    return PolicyDocument.objects.create(**values)


def labelled(text, **fields):
    doc = shared_row(text, **fields)
    label_kind(doc.pk, coverage_kind(text))
    doc.refresh_from_db()
    return doc


def kind(doc):
    return (doc.document_type, doc.plan_category, doc.plan_category_source)


def type_source(doc):
    return (doc.document_type, doc.document_type_source)


def company(name="Crumpler Cooperative"):
    return PlanSponsor.objects.create(name=name, normalized_name=name.lower())


async def _sponsor_said(system_prompts, prompt, validator=None, **kwargs):
    # Our models, faked: the sponsor's answer wherever it fits the question.
    return SPONSOR_ANSWER if validator is None or validator(SPONSOR_ANSWER) else None


def received_row(**fields):
    return shared_row(
        "",
        processing_status=PolicyDocument.PROCESSING_RECEIVED,
        filename="plan.txt",
        **fields,
    )


def read_through(doc, text):
    """The real reading of a received row whose stored file holds ``text``."""
    with patch(
        "fighthealthinsurance.plan_documents_processing._read_stored",
        return_value=text.encode(),
    ), patch("fighthealthinsurance.ml.ml_inference.infer_with_fallback", _sponsor_said):
        async_to_sync(aprocess_document)(str(doc.pk))
    doc.refresh_from_db()
    return doc


def staff_user():
    from django.contrib.auth import get_user_model

    return get_user_model().objects.create_superuser(
        username="mary_fraser", password="pw-for-tests", email=""
    )


def staff_changed(doc, fields):
    """An admin history entry from before document_type_source, as the
    admin writes one when staff change ``fields`` (their labels)."""
    from django.contrib.admin.models import CHANGE, LogEntry
    from django.contrib.contenttypes.models import ContentType

    LogEntry.objects.create(
        user=staff_user(),
        content_type=ContentType.objects.get_for_model(PolicyDocument),
        object_id=str(doc.pk),
        object_repr=str(doc.pk),
        action_flag=CHANGE,
        change_message=json.dumps([{"changed": {"fields": fields}}]),
    )


class AReadingLabelsTheKindTest(TestCase):
    def test_a_drug_list_is_one_by_its_document_type(self):
        self.assertEqual(kind(labelled(DRUG_LIST)), ("formulary", "unknown", ""))

    def test_the_other_kinds_are_plan_types_marked_as_read_by_our_rules(self):
        for text, category in (
            (FEDERAL, "federal_employee"),
            (MEDICARE, "medicare_advantage"),
            (INDIVIDUAL, "aca_marketplace"),
        ):
            with self.subTest(category):
                self.assertEqual(kind(labelled(text)), ("other", category, "rules"))

    def test_a_drug_list_is_marked_as_read_by_our_rules(self):
        self.assertEqual(type_source(labelled(DRUG_LIST)), ("formulary", "rules"))

    def test_a_document_type_staff_set_back_is_not_labelled_again(self):
        doc = labelled(DRUG_LIST, document_type="other", document_type_source="staff")
        self.assertEqual(type_source(doc), ("other", "staff"))

    def test_a_plan_through_work_is_left_as_it_is(self):
        self.assertEqual(kind(labelled(EMPLOYER)), ("other", "unknown", ""))

    def test_the_text_is_kept(self):
        self.assertEqual(labelled(DRUG_LIST).cleaned_text, DRUG_LIST)

    def test_a_plan_type_the_person_gave_is_kept(self):
        doc = labelled(FEDERAL, plan_category="employer_non_erisa")
        self.assertEqual(kind(doc), ("other", "employer_non_erisa", ""))

    def test_a_plan_type_staff_cleared_is_not_filled(self):
        doc = labelled(FEDERAL, plan_category_source="staff")
        self.assertEqual(kind(doc), ("other", "unknown", "staff"))

    def test_a_document_type_the_person_chose_is_kept(self):
        doc = labelled(DRUG_LIST, document_type="summary_of_benefits")
        self.assertEqual(doc.document_type, "summary_of_benefits")

    def test_a_row_that_is_not_ready_is_not_labelled(self):
        doc = labelled(
            DRUG_LIST, processing_status=PolicyDocument.PROCESSING_NOT_A_PLAN
        )
        self.assertEqual(doc.document_type, "other")


class TheReadingItselfLabelsTheKindTest(TestCase):
    def test_a_drug_list_read_from_its_file_is_labelled_and_not_linked(self):
        # The sponsor line is past the first page, where only the model reads it.
        text = DRUG_LIST + BODY * 2 + "\nPlan Sponsor: Crumpler Cooperative\n"
        doc = read_through(received_row(), text)
        self.assertEqual(
            (doc.processing_status, type_source(doc), doc.plan_sponsor),
            (PolicyDocument.PROCESSING_READY, ("formulary", "rules"), None),
        )

    def test_a_plan_through_work_read_from_its_file_is_linked(self):
        doc = read_through(received_row(), EMPLOYER)
        self.assertEqual(
            (type_source(doc), doc.plan_sponsor.name),
            (("other", ""), "Crumpler Cooperative"),
        )

    def test_a_labelling_error_still_looks_the_company_up(self):
        with patch(
            "fighthealthinsurance.plan_documents_processing.label_kind",
            side_effect=RuntimeError("Crumpler Cooperative's own words"),
        ), patch(
            "fighthealthinsurance.plan_documents_processing.logger.warning"
        ) as warn:
            doc = read_through(received_row(), EMPLOYER)
        self.assertEqual(
            (doc.processing_status, doc.plan_sponsor.name, doc.company_lookup_failures),
            (PolicyDocument.PROCESSING_READY, "Crumpler Cooperative", 0),
        )
        said = " ".join(str(call.args) for call in warn.call_args_list)
        self.assertIn("RuntimeError", said)
        self.assertNotIn("own words", said)


class WhoseKindWinsTest(TestCase):
    def test_a_drug_list_never_takes_out_a_plan_type_staff_set(self):
        doc = labelled(
            DRUG_LIST, plan_category="employer_erisa", plan_category_source="staff"
        )
        self.assertEqual(
            (type_source(doc), kind(doc)),
            (("other", ""), ("other", "employer_erisa", "staff")),
        )

    def test_nor_one_the_person_gave(self):
        doc = labelled(DRUG_LIST, plan_category="employer_erisa")
        self.assertEqual(kind(doc), ("other", "employer_erisa", ""))

    def test_the_cover_replaces_a_plan_type_only_our_model_read(self):
        doc = labelled(
            MEDICARE, plan_category="employer_erisa", plan_category_source="model"
        )
        self.assertEqual(kind(doc), ("other", "medicare_advantage", "rules"))

    def test_a_drug_list_is_labelled_over_a_plan_type_our_model_read(self):
        doc = labelled(
            DRUG_LIST, plan_category="employer_erisa", plan_category_source="model"
        )
        self.assertEqual(type_source(doc), ("formulary", "rules"))


class StaffChoicesFromBeforeTheyWereMarkedTest(TestCase):
    def test_a_document_type_staff_changed_in_the_admin_is_not_relabelled(self):
        doc = shared_row(DRUG_LIST)
        staff_changed(doc, ["Document type"])
        label_kind(doc.pk, coverage_kind(DRUG_LIST))
        doc.refresh_from_db()
        self.assertEqual(type_source(doc), ("other", ""))

    def test_a_change_to_another_field_does_not_count(self):
        doc = shared_row(DRUG_LIST)
        staff_changed(doc, ["Insurer name"])
        self.assertEqual(
            kind_changes(doc, coverage_kind(DRUG_LIST)),
            {"document_type": "formulary", "document_type_source": "rules"},
        )

    def test_the_command_skips_them_and_says_how_many(self):
        doc = shared_row(DRUG_LIST)
        staff_changed(doc, ["Document type"])
        out = StringIO()
        call_command("check_shared_plan_kinds", "--apply", stdout=out)
        doc.refresh_from_db()
        self.assertEqual(type_source(doc), ("other", ""))
        self.assertIn("1 skipped: staff changed their document type", out.getvalue())


class StaffChangingTheDocumentTypeTest(TestCase):
    def test_the_admin_form_marks_it_as_staffs(self):
        from django.contrib.admin.sites import AdminSite
        from django.test import RequestFactory

        from fighthealthinsurance.admin import PolicyDocumentAdmin

        doc = labelled(DRUG_LIST)
        request = RequestFactory().post("/")
        request.user = staff_user()
        model_admin = PolicyDocumentAdmin(PolicyDocument, AdminSite())
        Form = model_admin.get_form(request, doc, change=True)
        data = {
            name: value
            for name, value in Form(instance=doc).initial.items()
            if value is not None
        }
        data["document_type"] = "other"
        form = Form(data, instance=doc)
        self.assertTrue(form.is_valid(), form.errors)
        model_admin.save_model(request, form.save(commit=False), form, change=True)
        doc.refresh_from_db()
        self.assertEqual(type_source(doc), ("other", "staff"))


class OnlyAPlanThroughWorkGetsACompanyTest(TestCase):
    def link(self, doc):
        async def says(system_prompts, prompt, validator=None, **kwargs):
            return SPONSOR_ANSWER if validator(SPONSOR_ANSWER) else None

        with patch("fighthealthinsurance.ml.ml_inference.infer_with_fallback", says):
            async_to_sync(alink_company)(
                str(doc.pk), doc.cleaned_text, doc.cleaned_text
            )
        doc.refresh_from_db()
        return doc

    def with_sponsor_line(self, text):
        # Far past the first page, where it does not make the file a plan
        # through work; the model still reads it there.
        return text + BODY * 2 + "\nPlan Sponsor: Crumpler Cooperative\n"

    def test_a_plan_through_work_is_linked(self):
        doc = self.link(shared_row(EMPLOYER))
        self.assertEqual(doc.plan_sponsor.name, "Crumpler Cooperative")

    def test_the_other_kinds_are_never_linked(self):
        for text in (DRUG_LIST, FEDERAL, MEDICARE, INDIVIDUAL):
            with self.subTest(text[:20]):
                doc = self.link(labelled(self.with_sponsor_line(text)))
                self.assertIsNone(doc.plan_sponsor)

    def test_the_link_itself_refuses_a_row_that_is_not_through_work(self):
        from fighthealthinsurance.plan_sponsors import Sponsor, link_sponsor

        doc = shared_row(FEDERAL, plan_category="federal_employee")
        link_sponsor(doc.pk, Sponsor("Crumpler Cooperative", "", source="model"))
        doc.refresh_from_db()
        self.assertIsNone(doc.plan_sponsor)

    def test_their_lookup_still_counts_as_finished(self):
        doc = self.link(labelled(self.with_sponsor_line(FEDERAL)))
        self.assertEqual(doc.company_lookup_failures, 0)

    def test_settling_or_filling_that_fails_still_leaves_the_company(self):
        for step in ("asettle_carried_insurer", "afill_plan_facts"):
            with self.subTest(step):
                with patch(
                    f"fighthealthinsurance.plan_documents_processing.{step}",
                    side_effect=RuntimeError,
                ):
                    doc = self.link(shared_row(EMPLOYER))
                self.assertEqual(
                    (doc.plan_sponsor.name, doc.company_lookup_failures),
                    ("Crumpler Cooperative", 1),
                )


class TheCountsLeaveThemOutOfPlansThroughWorkTest(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_through_work_is_the_employer_kinds_and_not_known(self):
        through = {
            category
            for category, _ in PolicyDocument.PLAN_CATEGORY_CHOICES
            if PolicyDocument.through_work("other", category)
        }
        self.assertEqual(through, {"employer_erisa", "employer_non_erisa", "unknown"})

    def test_a_drug_list_is_never_through_work(self):
        self.assertFalse(PolicyDocument.through_work("formulary", "employer_erisa"))

    def test_the_filter_agrees_with_the_rule(self):
        docs = [
            shared_row(
                BODY,
                document_type=document_type,
                plan_category=category,
                plan_category_source=source,
            )
            for document_type in ("other", "formulary")
            for category, _ in PolicyDocument.PLAN_CATEGORY_CHOICES
            for source in ("", "model", "rules", "staff")
        ]
        not_work = set(
            PolicyDocument.objects.filter(
                PolicyDocument.not_through_work()
            ).values_list("pk", flat=True)
        )
        for doc in docs:
            with self.subTest(doc.document_type, category=doc.plan_category):
                self.assertEqual(
                    doc.pk not in not_work,
                    PolicyDocument.through_work(
                        doc.document_type, doc.plan_category, doc.plan_category_source
                    ),
                )

    def test_a_plan_type_only_our_model_read_keeps_a_row_through_work(self):
        # An employer's retiree Medicare plan reads as Medicare.
        self.assertEqual(
            (
                PolicyDocument.through_work("other", "medicare_advantage", "model"),
                PolicyDocument.through_work("other", "medicare_advantage", "rules"),
                PolicyDocument.through_work("other", "medicare_advantage", ""),
                PolicyDocument.through_work("formulary", "unknown", "model"),
            ),
            (True, False, False, False),
        )

    def test_a_company_on_a_row_whose_type_our_model_read_still_counts(self):
        shared_row(
            MEDICARE,
            plan_category="medicare_advantage",
            plan_category_source="model",
            plan_sponsor=company(),
            plan_sponsor_source="model",
        )
        self.assertEqual(employer_plan_count(), 1)

    def test_a_company_on_a_plan_through_work_counts_toward_the_goal(self):
        shared_row(EMPLOYER, plan_sponsor=company(), plan_sponsor_source="model")
        self.assertEqual(employer_plan_count(), 1)

    def test_a_company_on_another_kind_does_not(self):
        shared_row(
            FEDERAL,
            plan_category="federal_employee",
            plan_sponsor=company(),
            plan_sponsor_source="model",
        )
        shared_row(
            DRUG_LIST,
            document_type="formulary",
            plan_sponsor=company("Fraser Mills"),
            plan_sponsor_source="model",
        )
        self.assertEqual(employer_plan_count(), 0)

    def test_a_batch_takes_its_kind_from_its_first_row_counted(self):
        batch = uuid.uuid4()
        shared_row(
            "",
            share_batch=batch,
            processing_status=PolicyDocument.PROCESSING_UNREADABLE,
            plan_category="employer_erisa",
        )
        shared_row(DRUG_LIST, share_batch=batch, document_type="formulary")
        kinds = {row["kind"]: row["plans"] for row in share_counts(TODAY)["kinds"]}
        self.assertEqual(kinds, {"Drug List (Formulary)": 1})

    def test_the_staff_counts_show_a_drug_list_as_its_own_kind(self):
        shared_row(DRUG_LIST, document_type="formulary", plan_category="employer_erisa")
        kinds = {row["kind"]: row["plans"] for row in share_counts(TODAY)["kinds"]}
        self.assertEqual(kinds, {"Drug List (Formulary)": 1})


class TheStaffSummarySplitsByKindTest(TestCase):
    def counts(self):
        today = timezone.now().date()
        return window_counts(today, today)

    def test_each_kind_read_is_its_own_count(self):
        shared_row(EMPLOYER)
        shared_row(DRUG_LIST, document_type="formulary")
        shared_row(FEDERAL, plan_category="federal_employee")
        shared_row(MEDICARE, plan_category="medicare_advantage")
        shared_row(MEDICARE, plan_category="medicare_traditional")
        shared_row(INDIVIDUAL, plan_category="aca_marketplace")
        shared_row(BODY * 2, plan_category="medicaid_chip")
        counts = self.counts()
        self.assertEqual(
            {key: n for key, n in counts.items() if key.startswith("read")},
            {
                "read": 7,
                "read_through_work": 1,
                "read_formulary": 1,
                "read_individual": 1,
                "read_medicare": 2,
                "read_federal": 1,
                "read_other_coverage": 1,
            },
        )

    def test_a_plan_type_only_our_model_read_counts_as_through_work(self):
        shared_row(
            MEDICARE, plan_category="medicare_advantage", plan_category_source="model"
        )
        counts = self.counts()
        self.assertEqual((counts["read_through_work"], counts["read_medicare"]), (1, 0))

    def test_only_a_plan_through_work_is_naming_no_company(self):
        shared_row(EMPLOYER)
        shared_row(DRUG_LIST, document_type="formulary")
        shared_row(FEDERAL, plan_category="federal_employee")
        self.assertEqual(self.counts()["no_company"], 1)


class LabellingRowsAlreadyReadTest(TestCase):
    def run_command(self, *args):
        out = StringIO()
        call_command("check_shared_plan_kinds", *args, stdout=out)
        return out.getvalue()

    def setUp(self):
        self.drug_list = shared_row(DRUG_LIST)
        self.federal = shared_row(
            FEDERAL, plan_sponsor=company(), plan_sponsor_source="model"
        )
        self.employer = shared_row(EMPLOYER)

    def test_it_counts_what_it_would_label(self):
        out = self.run_command()
        for line in (
            "3 shared file(s) read as ready looked at, 2 would be labelled",
            "A drug list: 1",
            "A federal employee plan: 1",
            "A Medicare plan: 0",
            "1 of them have a company linked",
        ):
            with self.subTest(line):
                self.assertIn(line, out)

    def test_counting_changes_nothing(self):
        self.run_command()
        self.drug_list.refresh_from_db()
        self.assertEqual(self.drug_list.document_type, "other")

    def test_counting_leaves_every_field_of_every_row_as_it_was(self):
        rows = PolicyDocument.objects.order_by("pk")
        before = list(rows.values())
        self.run_command()
        self.assertEqual(list(rows.values()), before)

    def test_it_prints_no_text_from_a_file(self):
        out = self.run_command()
        for word in ("Formulary", "Crumpler", "Brochure"):
            with self.subTest(word):
                self.assertNotIn(word, out)

    def test_apply_labels_them_and_keeps_the_company_on_the_row(self):
        self.run_command("--apply")
        for doc in (self.drug_list, self.federal, self.employer):
            doc.refresh_from_db()
        self.assertEqual(
            (kind(self.drug_list), kind(self.federal), kind(self.employer)),
            (
                ("formulary", "unknown", ""),
                ("other", "federal_employee", "rules"),
                ("other", "unknown", ""),
            ),
        )
        self.assertIsNotNone(self.federal.plan_sponsor)

    def test_a_drug_list_staff_set_back_stays_as_staff_left_it(self):
        self.run_command("--apply")
        PolicyDocument.objects.filter(pk=self.drug_list.pk).update(
            document_type="other", document_type_source="staff"
        )
        self.run_command("--apply")
        self.drug_list.refresh_from_db()
        self.assertEqual(self.drug_list.document_type, "other")

    def test_a_second_run_finds_nothing_left(self):
        self.run_command("--apply")
        self.assertIn("0 would be labelled", self.run_command())

    def test_a_plan_type_staff_set_is_left_alone(self):
        PolicyDocument.objects.filter(pk=self.federal.pk).update(
            plan_category="employer_non_erisa", plan_category_source="staff"
        )
        self.run_command("--apply")
        self.federal.refresh_from_db()
        self.assertEqual(self.federal.plan_category, "employer_non_erisa")


class AFederalEmployersAppealCopyTest(TestCase):
    def test_a_federal_government_employer_is_a_federal_employee_plan(self):
        from fighthealthinsurance.models import Denial, PlanSource
        from fighthealthinsurance.shared_plan_documents import details_from_denial

        denial = Denial.objects.create(hashed_email="hashed")
        denial.plan_source.add(
            PlanSource.objects.get_or_create(name="Employer -- Federal Government")[0]
        )
        self.assertEqual(
            details_from_denial(denial)["plan_category"], "federal_employee"
        )


class EveryPlanTypeHasWhatItNeedsTest(TestCase):
    def test_every_plan_type_but_not_sure_has_its_regulator_context(self):
        from fighthealthinsurance.ml.ml_policy_doc_helper import MLPolicyDocHelper

        missing = [
            category
            for category, _ in PolicyDocument.PLAN_CATEGORY_CHOICES
            if category != "unknown"
            and category not in MLPolicyDocHelper.PLAN_REGULATOR_CONTEXT
        ]
        self.assertEqual(missing, [])

    def test_a_federal_employee_plans_context_gives_its_appeal_steps(self):
        from fighthealthinsurance.ml.ml_policy_doc_helper import MLPolicyDocHelper

        context = MLPolicyDocHelper.PLAN_REGULATOR_CONTEXT["federal_employee"]
        self.assertIn("U.S. Office of Personnel Management (OPM)", context)
        self.assertIn(
            "goes to the plan for reconsideration first, then to OPM for review",
            context,
        )

    def test_the_form_and_the_model_offer_the_same_plan_types(self):
        self.assertEqual(
            [category for category, _ in UnderstandPolicyForm.PLAN_CATEGORY_CHOICES],
            [category for category, _ in PolicyDocument.PLAN_CATEGORY_CHOICES],
        )


class TheFormsOfferTheNewChoicesTest(TestCase):
    def test_explain_my_policy_offers_a_federal_employee_plan(self):
        self.assertIn(
            "federal_employee", dict(UnderstandPolicyForm.PLAN_CATEGORY_CHOICES)
        )

    def test_the_plan_types_offer_a_federal_employee_plan(self):
        self.assertIn("federal_employee", dict(PolicyDocument.PLAN_CATEGORY_CHOICES))

    def test_the_document_types_offer_a_drug_list(self):
        self.assertIn("formulary", dict(PolicyDocument.DOCUMENT_TYPE_CHOICES))
