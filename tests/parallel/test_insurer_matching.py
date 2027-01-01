"""Which insurer a denial letter is from, over the real catalog: what the
letter names, when a model is asked, and what the review page offers."""

from unittest.mock import AsyncMock, patch

from asgiref.sync import async_to_sync
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase

from fighthealthinsurance import pa_requirements
from fighthealthinsurance.common_view_logic import (
    DenialCreatorHelper,
    FindNextStepsHelper,
)
from fighthealthinsurance.forms import PostInferedForm
from fighthealthinsurance.generate_appeal import (
    AppealGenerator,
    ExtractionUnavailable,
)
from fighthealthinsurance.insurance_company_names import (
    CompanyMatcher,
    suggestions_for,
)
from fighthealthinsurance.ml.ml_models import RemoteOpenLike
from fighthealthinsurance.models import (
    Denial,
    InsuranceCompany,
    InsuranceCompanyNameReview,
    InsurancePlan,
)
from fighthealthinsurance.views import review_form

CHOOSE = (
    "fighthealthinsurance.common_view_logic.appealGenerator.choose_insurance_company"
)
WEST_VIRGINIA = "Blue Cross Blue Shield of West Virginia"
#: Ordinary words that other insurers' names and patterns are made of.
ORDINARY_LETTER = (
    "Your medication was denied after a CT SCAN of your hip in New York, NY. "
    "See the HIPAA notice, or ask the parent or guardian on file. Your health "
    "partners and coordinated care team use the health network."
)


class CatalogTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("loaddata", "plan_source", "insurance_companies", verbosity=0)

    def setUp(self):
        # Patterns are cached for minutes, across tests.
        pa_requirements._regex_candidates.cache_clear()
        self.addCleanup(pa_requirements._regex_candidates.cache_clear)

    def company(self, name):
        return InsuranceCompany.objects.get(name=name)


class TypedNameTest(CatalogTestCase):
    def test_blue_company_with_its_state_in_two_letters_is_that_company(self):
        matcher = CompanyMatcher()
        for typed, name in (
            ("BCBS of MI", "Blue Cross Blue Shield of Michigan"),
            ("BCBS AZ", "Blue Cross Blue Shield of Arizona"),
            ("BCBS of TN", "BlueCross BlueShield of Tennessee"),
            ("BCBS TX", "Blue Cross Blue Shield of Texas"),
            ("BCBS of FL", "Florida Blue"),
        ):
            with self.subTest(typed=typed):
                self.assertEqual(matcher.match(typed), self.company(name))

    def test_medicare_advantage_is_not_read_as_massachusetts(self):
        self.assertIsNone(CompanyMatcher().match("BCBS MA PPO"))

    def test_blue_company_of_the_state_named_is_suggested(self):
        for typed, name in (
            ("BCBS of MA", "Blue Cross Blue Shield of Massachusetts"),
            ("Blue Shield of MD", "CareFirst BlueCross BlueShield"),
        ):
            with self.subTest(typed=typed):
                self.assertIn(self.company(name), CompanyMatcher().suggestions(typed))


class NamesInLetterTest(CatalogTestCase):
    def assert_names(self, letter, *companies, unlisted=()):
        names = CompanyMatcher().names_in(letter)
        self.assertEqual({c.name for c in names.companies}, set(companies))
        self.assertEqual(names.unlisted, tuple(unlisted))

    def test_ordinary_words_name_no_insurer(self):
        self.assert_names(ORDINARY_LETTER)

    def test_subsidiary_is_named_rather_than_its_parent(self):
        self.assert_names("UMR, a UnitedHealthcare Company", "UMR")

    def test_longer_name_wins(self):
        self.assert_names("Aetna Better Health of Illinois", "Aetna Better Health")

    def test_blue_company_we_do_not_have_is_named_as_unlisted(self):
        self.assert_names(f"{WEST_VIRGINIA} denied", unlisted=[WEST_VIRGINIA])

    def test_listed_blue_company_with_its_state_is_one_insurer(self):
        self.assert_names(
            "Regence BlueCross BlueShield of Oregon denied this.",
            "Regence BlueCross BlueShield",
        )

    def test_small_words_in_a_name_may_be_lowercase(self):
        for name in ("Health Plan of San Mateo", "Martin's Point Health Care"):
            with self.subTest(name=name):
                self.assert_names(f"{name} denied this.", name)

    def test_name_written_with_an_ampersand_is_the_whole_name(self):
        self.assert_names(
            "UnitedHealthcare Community & State denied this.",
            "UnitedHealthcare Community Plan",
        )

    def test_two_insurers_are_both_named(self):
        self.assert_names(
            "Cigna. Seen at Kaiser Permanente.", "Cigna", "Kaiser Permanente"
        )


class SuggestionsTest(CatalogTestCase):
    def suggested(self, name, **context):
        return [c.name for c in CompanyMatcher().suggestions(name, **context)]

    def test_shared_brand_suggests_the_states_company(self):
        self.assertEqual(
            self.suggested("BCBS", state="TX"), ["Blue Cross Blue Shield of Texas"]
        )

    def test_company_the_letter_names_comes_before_one_a_pattern_fits(self):
        self.assertEqual(
            self.suggested("Medicade", letter="Humana denied this.")[:2],
            ["Humana", "Medica"],
        )


class MatchFromLetterTest(CatalogTestCase):
    def match(self, letter, name=None, chosen=None):
        """``chosen`` is the company the model picks, None for none of them,
        or an exception."""

        async def choose(_letter, options):
            self.offered = options
            if isinstance(chosen, Exception):
                raise chosen
            return options.index(chosen) if chosen else None

        self.offered = None
        with patch(CHOOSE, side_effect=choose):
            company = async_to_sync(DenialCreatorHelper._match_insurance_company)(
                extracted_name=name, denial_text=letter
            )
        return company.name if company else None

    def test_name_read_from_the_letter_with_no_other_insurer_needs_no_pick(self):
        letter = "Aetna has denied your claim."
        self.assertEqual(self.match(letter, name="Aetna"), "Aetna")
        self.assertIsNone(self.offered)

    def test_only_insurer_named_can_be_someone_else(self):
        letter = "Acme Benefits denied this. Network: Aetna Signature."
        self.assertIsNone(self.match(letter, name="Acme Benefits"))
        self.assertIn("Aetna", self.offered)

    def test_affiliate_in_the_footer_is_not_the_insurer(self):
        letter = (
            "Aetna denied this. Aetna and its affiliates, including Meritain Health."
        )
        self.assertEqual(self.match(letter, name="Aetna", chosen="Aetna"), "Aetna")

    def test_without_a_model_the_only_insurer_named_is_used(self):
        down = ExtractionUnavailable("down")
        self.assertEqual(self.match("Aetna denied this.", chosen=down), "Aetna")

    def test_without_a_model_a_name_we_do_not_know_is_not_another_insurer(self):
        letter = "Acme Benefits denied this. Network: Aetna Signature."
        self.assertIsNone(
            self.match(letter, name="Acme Benefits", chosen=ExtractionUnavailable("x"))
        )

    def test_blue_company_we_do_not_have_is_not_another_one(self):
        self.assertIsNone(self.match(WEST_VIRGINIA, name=WEST_VIRGINIA))
        self.assertIsNone(self.offered)

    def test_listed_name_beside_a_blue_company_we_do_not_have_is_asked_about(self):
        letter = f"{WEST_VIRGINIA} denied this. Other coverage: Aetna."
        self.assertIsNone(self.match(letter, name="Aetna"))
        self.assertIn("Aetna", self.offered)

    def test_model_picks_between_two_insurers_named(self):
        letter = "Cigna denied this. Seen at Kaiser Permanente."
        self.assertEqual(self.match(letter, chosen="Cigna"), "Cigna")

    def test_model_saying_none_of_them_leaves_it_for_the_person(self):
        letter = "Cigna denied this. Seen at Kaiser Permanente."
        self.assertIsNone(self.match(letter, name="Kaiser"))

    def test_two_insurers_named_and_no_model_leaves_it_for_the_person(self):
        letter = "Cigna denied this. Seen at Kaiser Permanente."
        self.assertIsNone(self.match(letter, chosen=ExtractionUnavailable("down")))

    def test_without_a_model_a_plan_name_read_names_the_one_insurer(self):
        self.assertEqual(
            self.match(
                "Humana Gold Plus denied this.",
                name="Humana Gold Plus",
                chosen=ExtractionUnavailable("down"),
            ),
            "Humana",
        )

    def test_without_a_model_the_subsidiary_in_the_letter_wins(self):
        self.assertEqual(
            self.match(
                "UMR denied this.",
                name="UnitedHealthcare",
                chosen=ExtractionUnavailable("down"),
            ),
            "UMR",
        )


class IntakeTest(CatalogTestCase):
    def test_unlisted_blue_company_gets_no_other_companys_link_or_fax(self):
        denial = Denial.objects.create(
            hashed_email="x", denial_text=f"{WEST_VIRGINIA}\nYour MRI was denied."
        )
        with patch(
            "fighthealthinsurance.generate_appeal.ml_router.entity_extract_backends",
            return_value=[],
        ):
            async_to_sync(DenialCreatorHelper.extract_set_insurance_company)(
                denial.denial_id
            )
        denial.refresh_from_db()
        self.assertEqual(denial.insurance_company, WEST_VIRGINIA)
        self.assertIsNone(denial.insurance_company_obj_id)
        self.assertFalse(denial.appeal_fax_number)

    def test_ordinary_words_match_no_plan(self):
        letter = f"{ORDINARY_LETTER} United States Medicaid in Texas. Medicare."
        matched = [
            str(plan)
            for plan in InsurancePlan.objects.select_related("insurance_company")
            if plan.regex
            and plan.regex.pattern
            and plan.regex.search(letter)
            and not (
                plan.negative_regex
                and plan.negative_regex.pattern
                and plan.negative_regex.search(letter)
            )
        ]
        self.assertEqual(matched, [])

    def plan_read_from(self, letter, **fields):
        denial = Denial.objects.create(hashed_email="x", denial_text=letter, **fields)
        plan = async_to_sync(DenialCreatorHelper.match_insurance_plan_from_regex)(
            denial.denial_id
        )
        denial.refresh_from_db()
        return plan, denial

    def test_plan_named_in_the_letter_does_not_decide_the_insurer(self):
        plan, denial = self.plan_read_from(
            "Aetna denied this. Your Humana Medicare Advantage plan is primary."
        )
        self.assertIsNone(plan)
        self.assertIsNone(denial.insurance_company_obj_id)

    def test_plan_of_the_insurer_on_the_row_is_stored(self):
        humana = self.company("Humana")
        plan, denial = self.plan_read_from(
            "Your Humana Medicare Advantage claim was denied.",
            insurance_company_obj=humana,
        )
        self.assertEqual(plan.insurance_company, humana)
        self.assertEqual(denial.insurance_plan_obj, plan)


class SettleInsurerTest(CatalogTestCase):
    """The person corrects the insurer on the review page."""

    def setUp(self):
        super().setUp()
        self.aetna = self.company("Aetna")
        self.cigna = self.company("Cigna")
        self.denial = Denial.objects.create(
            hashed_email="x",
            denial_text="Denied.",
            insurance_company="Aetna",
            insurance_company_obj=self.aetna,
            appeal_fax_number=self.aetna.appeal_fax_number,
        )

    def settle(self, **edits):
        prior = (
            self.denial.insurance_company,
            self.denial.insurance_company_obj_id,
            self.denial.insurance_plan_obj_id,
        )
        for field, value in edits.items():
            setattr(self.denial, field, value)
        return FindNextStepsHelper._settle_insurer(self.denial, *prior)

    def test_nothing_changed_changes_nothing(self):
        self.assertEqual(self.settle(), set())

    def test_picking_a_company_renames_the_insurer_and_moves_the_fax(self):
        self.settle(insurance_company_obj=self.cigna)
        self.assertEqual(self.denial.insurance_company, "Cigna")
        self.assertEqual(self.denial.appeal_fax_number, self.cigna.appeal_fax_number)

    def test_picking_a_company_replaces_a_name_we_do_not_know(self):
        self.denial.insurance_company = "Banner Health Network"
        self.settle(insurance_company_obj=self.cigna)
        self.assertEqual(self.denial.insurance_company, "Cigna")

    def test_typing_the_legal_name_keeps_the_match_and_fax(self):
        self.settle(insurance_company="Aetna Health Insurance Company of Ohio")
        self.assertEqual(self.denial.insurance_company_obj, self.aetna)
        self.assertEqual(self.denial.appeal_fax_number, self.aetna.appeal_fax_number)

    def test_typing_a_subsidiary_moves_the_match_and_drops_the_parents_fax(self):
        for typed in ("Aetna Better Health", "Aetna Better Health of Illinois"):
            with self.subTest(typed=typed):
                self.denial.insurance_company = "Aetna"
                self.denial.insurance_company_obj = self.aetna
                self.denial.appeal_fax_number = self.aetna.appeal_fax_number
                self.settle(insurance_company=typed)
                self.assertEqual(
                    self.denial.insurance_company_obj.name, "Aetna Better Health"
                )
                self.assertFalse(self.denial.appeal_fax_number)

    def test_typing_medicare_does_not_name_medica(self):
        self.denial.insurance_company = "Medica"
        self.denial.insurance_company_obj = self.company("Medica")
        self.settle(insurance_company="Medicare")
        self.assertIsNone(self.denial.insurance_company_obj)

    def test_typing_another_insurer_moves_the_match(self):
        self.settle(insurance_company="Cigna PPO")
        self.assertEqual(self.denial.insurance_company_obj, self.cigna)

    def test_typing_an_insurer_we_do_not_have_drops_the_match_and_fax(self):
        self.settle(insurance_company=WEST_VIRGINIA)
        self.assertIsNone(self.denial.insurance_company_obj)
        self.assertFalse(self.denial.appeal_fax_number)

    def test_fax_the_letter_gives_is_kept(self):
        fax = self.aetna.appeal_fax_number
        self.denial.denial_text = f"Fax your appeal to {fax}."
        self.settle(insurance_company_obj=self.cigna)
        self.assertEqual(self.denial.appeal_fax_number, fax)

    def test_fax_the_letter_gives_without_the_country_code_is_kept(self):
        fax = self.aetna.appeal_fax_number
        InsuranceCompany.objects.filter(pk=self.aetna.pk).update(
            appeal_fax_number=f"+1{fax}"
        )
        self.denial.appeal_fax_number = f"+1{fax}"
        self.denial.denial_text = f"Fax your appeal to {fax}."
        self.settle(insurance_company_obj=self.cigna)
        self.assertEqual(self.denial.appeal_fax_number, f"+1{fax}")

    def test_typing_one_insurer_and_picking_another_supplies_no_fax(self):
        self.settle(insurance_company="Humana", insurance_company_obj=self.cigna)
        self.assertFalse(self.denial.appeal_fax_number)

    def test_typing_a_subsidiary_and_picking_its_parent_supplies_no_fax(self):
        for typed in ("Aetna Better Health", "Aetna Better Health of Illinois"):
            with self.subTest(typed=typed):
                self.denial.insurance_company = "Cigna"
                self.denial.insurance_company_obj = self.cigna
                self.denial.appeal_fax_number = ""
                self.settle(insurance_company=typed, insurance_company_obj=self.aetna)
                self.assertFalse(self.denial.appeal_fax_number)

    def test_name_staff_ignored_is_not_read_as_part_of_a_company(self):
        InsuranceCompanyNameReview.objects.create(
            name="Aetna Better Health of Illinois",
            name_key=InsuranceCompanyNameReview.key_for(
                "Aetna Better Health of Illinois"
            ),
            ignored=True,
        )
        self.assertIsNone(
            CompanyMatcher().same_or_part("Aetna Better Health of Illinois", self.aetna)
        )

    def test_picking_the_insurer_matches_its_plan_and_fax(self):
        united = self.company("UnitedHealthcare")
        self.denial.denial_text = (
            "UnitedHealthcare. The Empire Plan denied your MRI. "
            "Hospital: Anthem Blue Cross."
        )
        self.denial.insurance_company = None
        self.denial.insurance_company_obj = None
        self.denial.appeal_fax_number = None
        self.settle(insurance_company_obj=united)
        plan = self.denial.insurance_plan_obj
        self.assertEqual(plan.insurance_company, united)
        self.assertEqual(self.denial.appeal_fax_number, plan.appeal_fax_number)

    def test_plan_the_person_cleared_is_not_matched_again(self):
        self.denial.denial_text = "Humana Medicare Advantage denied this."
        FindNextStepsHelper._note_cleared_on_review(self.denial, "insurance_plan_obj")
        self.settle(insurance_company_obj=self.company("Humana"))
        self.assertIsNone(self.denial.insurance_plan_obj)

    def test_plan_of_another_company_than_the_one_typed_goes(self):
        plan = InsurancePlan.objects.create(
            insurance_company=self.aetna, plan_name="Gold", regex="gold"
        )
        self.settle(insurance_company="Cigna", insurance_plan_obj=plan)
        self.assertIsNone(self.denial.insurance_plan_obj)

    def test_fax_the_person_gave_is_kept(self):
        self.denial.appeal_fax_number = "555-010-0199"
        self.settle(insurance_company_obj=self.cigna)
        self.assertEqual(self.denial.appeal_fax_number, "555-010-0199")

    def test_plan_of_the_old_company_goes(self):
        self.denial.insurance_plan_obj = InsurancePlan.objects.create(
            insurance_company=self.aetna, plan_name="Gold", regex="gold"
        )
        self.settle(insurance_company_obj=self.cigna)
        self.assertIsNone(self.denial.insurance_plan_obj)


class ReviewPageTest(CatalogTestCase):
    def form_html(self, **fields):
        denial = Denial.objects.create(
            hashed_email="x", denial_text="Denied.", **fields
        )
        return str(
            review_form(denial, "a@example.com", None, date_from_letter=False)[
                "insurance_company_obj"
            ]
        )

    def test_likely_companies_are_shown_as_choices(self):
        html = self.form_html(insurance_company="BCBS", your_state="TX")
        texas = self.company("Blue Cross Blue Shield of Texas")
        self.assertInHTML(
            f'<label for="id_insurance_company_obj_{texas.pk}">{texas.name}</label>',
            html,
        )

    def returned_form(self, **wrong):
        """The form on the page an unusable answer comes back to."""
        denial = Denial.objects.create(
            hashed_email=Denial.get_hashed_email("a@example.com"),
            denial_text="Cigna denied this.",
        )
        posted = {
            "denial_id": denial.denial_id,
            "email": "a@example.com",
            "semi_sekret": denial.semi_sekret,
            "your_state": "not a state",
            **wrong,
        }
        response = self.client.post("/find_next_steps_loading", posted)
        return response.context["post_infered_form"]

    def test_choices_are_still_there_when_the_page_comes_back(self):
        widget = self.returned_form().fields["insurance_company_obj"].widget
        self.assertEqual(widget.suggested, [str(self.company("Cigna").pk)])

    def test_choices_are_not_shown_without_the_cases_secret(self):
        form = self.returned_form(semi_sekret="wrong")
        self.assertEqual(form.fields["insurance_company_obj"].widget.suggested, [])

    def test_matched_company_is_offered_first(self):
        cigna = self.company("Cigna")
        denial = Denial(insurance_company="Aetna", insurance_company_obj=cigna)
        self.assertEqual(suggestions_for(denial)[0], cigna)

    def test_page_says_why_the_match_matters(self):
        help_text = PostInferedForm().fields["insurance_company_obj"].help_text
        self.assertIn("tailored to this insurer", help_text)

    def posted(self, **data):
        return (
            PostInferedForm()
            .fields["insurance_company_obj"]
            .widget.value_from_datadict(
                {f"insurance_company_obj{suffix}": v for suffix, v in data.items()},
                {},
                "insurance_company_obj",
            )
        )

    def test_list_counts_only_when_another_company_is_ticked(self):
        self.assertEqual(self.posted(**{"": "other", "_other": "4"}), "4")
        self.assertEqual(self.posted(**{"": "3", "_other": "4"}), "3")
        self.assertEqual(self.posted(**{"": "", "_other": "4"}), "")


class ModelAnswerTest(SimpleTestCase):
    """Reading the number a model answers with."""

    def choose(self, answer):
        model = RemoteOpenLike.__new__(RemoteOpenLike)
        with patch.object(
            RemoteOpenLike, "_infer_no_context", new=AsyncMock(return_value=answer)
        ), patch.object(
            RemoteOpenLike, "_shared_context_prompt", new=AsyncMock(return_value=None)
        ):
            return async_to_sync(model.choose_insurance_company)("x", ["A", "B"])

    def test_number_is_read(self):
        for answer in ("2", "2.", "**2**", "2. B"):
            with self.subTest(answer=answer):
                self.assertEqual(self.choose(answer), 2)

    def test_zero_is_none_of_them(self):
        self.assertEqual(self.choose("0"), 0)

    def test_anything_else_is_no_answer(self):
        for answer in (None, "", "Aetna", "3", "-1", "1 or 2", "Not option 2"):
            with self.subTest(answer=answer):
                self.assertIsNone(self.choose(answer))

    def test_next_model_is_asked_when_one_gives_no_answer(self):
        silent, sure = AsyncMock(), AsyncMock()
        silent.choose_insurance_company.return_value = None
        sure.choose_insurance_company.return_value = 2
        with patch(
            "fighthealthinsurance.generate_appeal.ml_router.entity_extract_backends",
            return_value=[silent, sure],
        ):
            chosen = async_to_sync(AppealGenerator().choose_insurance_company)(
                "x", ["A", "B"]
            )
        self.assertEqual(chosen, 1)
