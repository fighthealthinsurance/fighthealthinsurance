"""Rating how bullshit a denial is, offline: who is rated, by which models,
and what staff see."""

import datetime
import json
from io import StringIO
from unittest.mock import AsyncMock, patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.urls import reverse

from fighthealthinsurance.ml import denial_bullshit
from fighthealthinsurance.ml.denial_bullshit import Verdict, parse_verdict
from fighthealthinsurance.models import Denial, DenialBullshitRating, InsuranceCompany

LETTER = "Your screening colonoscopy is denied because you had no symptoms. " * 4
ANSWER = json.dumps(
    {"score": 92, "kind": "must_be_covered", "reason": "Screening needs no symptoms."}
)


def make_denial(**fields):
    return Denial.objects.create(
        **{
            "hashed_email": "someone",
            "raw_email": "someone@example.com",
            "denial_text": LETTER,
            "procedure": "colonoscopy",
            **fields,
        }
    )


class ParseVerdictTest(TestCase):
    def test_the_last_verdict_after_thinking_out_loud_wins(self):
        text = 'Maybe {"score": 5, "kind": "other", "reason": "x"}? No: ' + ANSWER
        self.assertEqual(
            parse_verdict(text),
            Verdict(92, "must_be_covered", "Screening needs no symptoms."),
        )

    def test_an_unknown_kind_becomes_other(self):
        self.assertEqual(
            parse_verdict('{"score": 50, "kind": "??", "reason": "y"}').kind, "other"
        )

    def test_unusable_answers_are_refused(self):
        for text in (
            None,
            "",
            "92",
            "{oops",
            '{"score": 101, "kind": "other", "reason": "y"}',
            '{"score": "92", "kind": "other", "reason": "y"}',
            '{"score": true, "kind": "other", "reason": "y"}',
            '{"score": 92, "kind": "other", "reason": ""}',
        ):
            self.assertIsNone(parse_verdict(text), text)


class CommandTest(TestCase):
    def run_command(self, answer=ANSWER, **options):
        """Runs the back-fill with one fake internal model behind it."""
        self.model = AsyncMock()
        self.model._infer_no_context.return_value = answer
        out = StringIO()
        with patch("fighthealthinsurance.ml.ml_inference.ml_router") as router:
            router.general_purpose_internal_models.return_value = [self.model]
            call_command(
                "rate_bullshit_denials", stdout=out, stderr=StringIO(), **options
            )
        return out.getvalue()

    @property
    def calls(self):
        return self.model._infer_no_context.await_count

    def test_a_contactable_denial_is_rated(self):
        denial = make_denial()
        self.run_command()
        rating = DenialBullshitRating.objects.get()
        self.assertEqual((rating.denial, rating.score), (denial, 92))

    def test_nobody_without_a_kept_email_is_rated(self):
        make_denial(raw_email=None)
        make_denial(raw_email="")
        self.run_command()
        self.assertEqual(self.calls, 0)

    def test_the_model_never_sees_the_email_or_health_history(self):
        make_denial(health_history="private history")
        self.run_command()
        sent = str(self.model._infer_no_context.await_args)
        self.assertNotIn("someone@example.com", sent)
        self.assertNotIn("private history", sent)

    def test_the_model_gets_the_normalized_names(self):
        make_denial(procedure="Colonoscopy.", normalized_procedure="colonoscopy")
        make_denial(diagnosis="Back Pain")
        self.run_command()
        prompts = [
            call.kwargs["prompt"]
            for call in self.model._infer_no_context.await_args_list
        ]
        self.assertIn("Diagnosis: Back Pain", prompts[0])
        self.assertIn("Procedure: colonoscopy\n", prompts[1])

    def test_a_second_run_rates_only_what_is_new_or_changed(self):
        denial = make_denial()
        self.run_command()
        self.run_command()
        self.assertEqual(self.calls, 0)
        Denial.objects.filter(pk=denial.pk).update(denial_text=LETTER + "Changed.")
        self.run_command()
        self.assertEqual(self.calls, 1)

    def test_a_rerating_keeps_the_persons_answer(self):
        make_denial()
        self.run_command()
        DenialBullshitRating.objects.update(share_permission="granted")
        self.run_command(rescore=True)
        self.assertEqual(self.calls, 1)
        self.assertEqual(DenialBullshitRating.objects.get().share_permission, "granted")

    def answer_after_a_new_letter(self, answer):
        denial = make_denial()
        self.run_command()
        DenialBullshitRating.objects.update(share_permission=answer)
        Denial.objects.filter(pk=denial.pk).update(denial_text=LETTER + "Changed.")
        self.run_command()
        self.assertEqual(self.calls, 1)
        return DenialBullshitRating.objects.get().share_permission

    def test_a_yes_does_not_carry_over_to_a_new_letter(self):
        self.assertEqual(self.answer_after_a_new_letter("granted"), "not_asked")

    def test_a_no_carries_over_to_a_new_letter(self):
        self.assertEqual(self.answer_after_a_new_letter("declined"), "declined")

    def test_limit_bounds_the_run(self):
        make_denial()
        make_denial()
        self.run_command(limit=1)
        self.assertEqual(DenialBullshitRating.objects.count(), 1)

    def test_a_dry_run_calls_no_model(self):
        make_denial()
        self.assertIn("Would rate 1", self.run_command(dry_run=True))
        self.assertEqual(self.calls, 0)

    def test_it_stops_when_the_models_are_down(self):
        for _ in range(7):
            make_denial()
        with self.assertRaises(CommandError):
            self.run_command(answer=None)
        self.assertEqual(self.calls, 5)

    def test_an_email_withdrawn_while_rating_stores_nothing(self):
        denial = make_denial()
        Denial.objects.filter(pk=denial.pk).update(raw_email=None)
        kept = denial_bullshit.store(denial.pk, LETTER, Verdict(92, "other", "Why."))
        self.assertFalse(kept)
        self.assertFalse(DenialBullshitRating.objects.exists())

    def test_nothing_is_stored_while_the_persons_data_is_being_deleted(self):
        denial = make_denial()
        with patch.object(denial_bullshit, "person_lock", return_value=False):
            kept = denial_bullshit.store(
                denial.pk, LETTER, Verdict(92, "other", "Why.")
            )
        self.assertFalse(kept)

    def test_the_output_says_nothing_of_the_letter(self):
        make_denial()
        self.assertNotIn("symptoms", self.run_command())


class PageTest(TestCase):
    def setUp(self):
        self.url = reverse("bullshit_denials")
        self.client.force_login(
            get_user_model().objects.create_superuser("staff", password="x")
        )

    def rated(self, score, reason, **fields):
        denial = make_denial(**fields)
        denial_bullshit.store(
            denial.pk, denial.denial_text, Verdict(score, "other", reason)
        )
        return denial

    def shown(self, **query):
        ratings = self.client.get(self.url, query).context["ratings"]
        return [rating.reason for rating in ratings]

    def test_it_is_for_staff_only(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)

    def test_the_most_bullshit_comes_first(self):
        self.rated(40, "meh")
        self.rated(95, "wow")
        self.assertEqual(self.shown(), ["wow", "meh"])

    def test_the_email_is_not_on_the_page(self):
        self.rated(95, "wow")
        self.assertNotContains(self.client.get(self.url), "someone@example.com")

    def test_a_denial_leaves_once_its_email_is_cleared(self):
        denial = self.rated(95, "wow")
        Denial.objects.filter(pk=denial.pk).update(raw_email=None)
        self.assertEqual(self.shown(), [])

    def test_a_yes_outlasts_the_kept_email(self):
        denial = self.rated(95, "wow")
        Denial.objects.filter(pk=denial.pk).update(raw_email=None)
        DenialBullshitRating.objects.update(share_permission="granted")
        self.assertEqual(self.shown(), ["wow"])

    def test_someone_who_said_no_is_not_listed(self):
        self.rated(95, "wow")
        DenialBullshitRating.objects.update(share_permission="declined")
        self.assertEqual(self.shown(), [])

    def test_a_rating_of_a_replaced_letter_is_not_shown(self):
        denial = self.rated(95, "wow")
        Denial.objects.filter(pk=denial.pk).update(denial_text="Another letter.")
        self.assertEqual(self.shown(), [])

    def test_a_month_narrows_the_list(self):
        self.rated(95, "march", denial_date=datetime.date(2026, 3, 31))
        self.rated(90, "april", denial_date=datetime.date(2026, 4, 1))
        self.assertEqual(self.shown(month="2026-03"), ["march"])

    def test_normalized_names_are_shown_and_others_as_entered(self):
        company = InsuranceCompany.objects.create(name="Big Mutual")
        self.rated(
            95,
            "normalized",
            procedure="Colonoscopy.",
            normalized_procedure="colonoscopy",
            insurance_company="bigmu",
            insurance_company_obj=company,
        )
        self.rated(90, "entered", procedure="MRI", insurance_company="Tiny Health")
        with self.assertNumQueries(1):
            top = denial_bullshit.top_ratings()
        self.assertEqual(
            [(r.insurer, r.procedure) for r in top],
            [("Big Mutual", "colonoscopy"), ("Tiny Health", "MRI")],
        )

    def answer_yes(self, denial, meanwhile=lambda: None):
        """Opens the admin form, then saves a yes on it after ``meanwhile``.
        Returns the permission that ends up stored."""
        rating = DenialBullshitRating.objects.get(denial=denial)
        url = reverse(
            "admin:fighthealthinsurance_denialbullshitrating_change", args=[rating.pk]
        )
        form = self.client.get(url).context["adminform"].form
        meanwhile()
        self.client.post(
            url,
            {
                "share_permission": "granted",
                "rated_letter": form["rated_letter"].value(),
            },
        )
        rating.refresh_from_db()
        return rating.share_permission

    def test_the_admin_can_record_the_answer(self):
        self.assertEqual(self.answer_yes(self.rated(95, "wow")), "granted")

    def test_a_yes_is_refused_once_the_letter_was_replaced(self):
        denial = self.rated(95, "wow")
        Denial.objects.filter(pk=denial.pk).update(denial_text=LETTER + "New.")
        self.assertEqual(self.answer_yes(denial), "not_asked")

    def test_a_yes_is_refused_when_a_new_letter_was_rated_meanwhile(self):
        denial = self.rated(95, "wow")

        def replace_and_rate():
            new = LETTER + "New."
            Denial.objects.filter(pk=denial.pk).update(denial_text=new)
            denial_bullshit.store(denial.pk, new, Verdict(90, "other", "Why."))

        self.assertEqual(self.answer_yes(denial, replace_and_rate), "not_asked")
