"""The staff Appeal Outcomes page and the numbers behind it."""

import datetime
from io import StringIO

from bs4 import BeautifulSoup
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from fhi_users.models import ProfessionalUser
from fighthealthinsurance import appeal_outcomes
from fighthealthinsurance.constants import TEST_ACCOUNT_EMAILS
from fighthealthinsurance.models import (
    Appeal,
    Denial,
    FollowUp,
    FollowUpSched,
    PlanSource,
    PlanSourceRelation,
    ProposedAppeal,
)
from fighthealthinsurance.staff_views import _pick_counts

NOW = timezone.now()


def days_ago(days):
    return NOW - datetime.timedelta(days=days)


class OutcomesCase(TestCase):
    made = 0

    def case(self, outcome=None, model="model-a", decided=1, picked=10, **denial):
        OutcomesCase.made += 1
        denial.setdefault("hashed_email", f"person-{self.made}")
        d = Denial.objects.create(
            denial_text="denied",
            appeal_outcome=outcome,
            appeal_outcome_at=days_ago(decided) if outcome else None,
            **denial,
        )
        if picked is not None:
            self.pick(d, model, picked)
        return d

    def pick(self, denial, model, picked):
        pick = ProposedAppeal.objects.create(
            for_denial=denial, appeal_text="letter", chosen=True, model_name=model
        )
        ProposedAppeal.objects.filter(pk=pick.pk).update(created_at=days_ago(picked))
        return pick

    def only_case(self):
        (case,) = appeal_outcomes.cases()
        return case


class TestCases(OutcomesCase):
    def test_a_later_pick_is_not_credited_with_an_earlier_result(self):
        denial = self.case("won", model="first", picked=30, decided=20)
        self.pick(denial, "second", picked=5)
        self.assertEqual(self.only_case().model, "first")

    def test_the_last_pick_before_the_result_is_credited(self):
        denial = self.case("won", model="first", picked=30, decided=5)
        self.pick(denial, "second", picked=20)
        self.assertEqual(self.only_case().model, "second")

    def test_a_result_from_before_any_pick_credits_no_letter(self):
        self.case("won", picked=5, decided=20)
        self.assertFalse(self.only_case().credited)

    def test_a_different_letter_sent_credits_no_letter(self):
        denial = self.case("won")
        FollowUp.objects.create(denial_id=denial, letter_sent="different")
        self.assertFalse(self.only_case().credited)

    def test_the_latest_answer_about_the_letter_counts(self):
        denial = self.case("won")
        for answer in ("none", "as_written", None):
            FollowUp.objects.create(denial_id=denial, letter_sent=answer)
        self.assertTrue(self.only_case().credited)

    def test_a_letter_answer_given_while_waiting_still_counts(self):
        denial = self.case("won")
        for outcome, letter in (("pending", "different"), ("won", None)):
            FollowUp.objects.create(
                denial_id=denial, appeal_outcome=outcome, letter_sent=letter
            )
        self.assertFalse(self.only_case().credited)

    def test_having_sent_nothing_yet_is_out_of_date_once_the_result_is_in(self):
        denial = self.case("won")
        for outcome, letter in (("pending", "none"), ("won", None)):
            FollowUp.objects.create(
                denial_id=denial, appeal_outcome=outcome, letter_sent=letter
            )
        self.assertTrue(self.only_case().credited)

    def test_nor_does_it_take_a_professionals_result_from_the_letter(self):
        denial = self.case("won")
        FollowUp.objects.create(
            denial_id=denial, appeal_outcome="pending", letter_sent="none"
        )
        self.assertTrue(self.only_case().credited)

    def test_a_result_reported_with_no_letter_sent_credits_no_letter(self):
        denial = self.case("won")
        FollowUp.objects.create(
            denial_id=denial, appeal_outcome="won", letter_sent="none"
        )
        self.assertFalse(self.only_case().credited)

    def test_a_professionals_case_with_no_result_is_not_a_silent_patient(self):
        user = get_user_model().objects.create_user(username="pro", password="pw123")
        self.case(
            None,
            creating_professional=ProfessionalUser.objects.create(
                user=user, active=True
            ),
        )
        self.assertEqual(self.only_case().source, "professional")

    def test_every_plan_source_of_a_case_is_named(self):
        denial = self.case("won")
        for name in ("Union", "Employer"):
            PlanSourceRelation.objects.create(
                denial=denial,
                plan_source=PlanSource.objects.create(name=name, regex=name),
            )
        self.assertEqual(self.only_case().plan_source, "Employer + Union")

    def test_reporting_the_same_result_again_keeps_its_letter(self):
        denial = self.case("won", model="first", picked=30, decided=20)
        self.pick(denial, "second", picked=5)
        denial.record_outcome("won")
        self.assertEqual(self.only_case().model, "first")

    def test_a_patients_answer_that_replaced_a_professionals_is_the_patients(self):
        Appeal.objects.create(for_denial=self.case("lost"), outcome="won")
        self.assertEqual(self.only_case().source, "patient")

    def test_a_later_reply_about_another_letter_keeps_the_results_own_answer(self):
        denial = self.case("lost")
        for outcome, letter in (("lost", "different"), ("pending", "as_written")):
            FollowUp.objects.create(
                denial_id=denial, appeal_outcome=outcome, letter_sent=letter
            )
        self.assertFalse(self.only_case().credited)

    def test_test_accounts_and_excluded_cases_are_left_out(self):
        self.case("won", hashed_email=Denial.get_hashed_email(TEST_ACCOUNT_EMAILS[0]))
        self.case("won", flag_for_exclude=True)
        self.assertEqual(appeal_outcomes.cases(), [])

    def test_a_professionals_record_is_told_apart(self):
        Appeal.objects.create(for_denial=self.case("won"), outcome="won")
        self.assertEqual(self.only_case().source, "professional")

    def test_wins_by_model_count_only_picks_in_the_window(self):
        self.case("won", picked=3)
        self.case("lost", picked=3)
        self.case("won", picked=40)
        self.case(None, picked=3)
        self.assertEqual(
            appeal_outcomes.wins_by_model(appeal_outcomes.cases(), days_ago(7)),
            {"model-a": (1, 2)},
        )

    def test_a_pick_with_no_model_goes_under_the_usage_pages_label(self):
        """The Reported wins column looks its rows up by these labels."""
        for fields in (
            {"context_level": "template"},
            {"editted": True},
            {"editted": False},
            {"created_at": None},
        ):
            denial = self.case("won", model=None)
            ProposedAppeal.objects.filter(for_denial=denial).update(**fields)
        self.assertEqual(
            {
                m: n
                for m, (_, n) in appeal_outcomes.wins_by_model(
                    appeal_outcomes.cases()
                ).items()
            },
            dict(_pick_counts(ProposedAppeal.objects.filter(chosen=True))),
        )


class TestRates(OutcomesCase):
    def test_a_win_in_part_is_a_win_and_a_pending_case_is_undecided(self):
        for outcome in ("won", "partial", "lost", "pending", None):
            self.case(outcome)
        tally = appeal_outcomes.tally(appeal_outcomes.cases())
        self.assertEqual(
            (tally["wins"], tally["decided"], tally["undecided"]), (2, 3, 2)
        )

    def test_small_groups_are_folded_and_listed_last(self):
        for _ in range(appeal_outcomes.MIN_GROUP_DECIDED):
            self.case("won", model="big")
        self.case("lost", model="small-1")
        self.case("lost", model="small-2")
        rows = appeal_outcomes.breakdown(appeal_outcomes.cases(), lambda c: c.model)
        self.assertEqual(
            [(r["label"], r["decided"]) for r in rows],
            [("big", 5), (appeal_outcomes.SMALL_GROUPS, 2)],
        )

    def test_a_small_perfect_group_is_pulled_toward_the_overall_rate(self):
        for _ in range(5):
            self.case("won", model="lucky")
        for _ in range(15):
            self.case("lost", model="other")
        rows = appeal_outcomes.breakdown(appeal_outcomes.cases(), lambda c: c.model)
        lucky = next(r for r in rows if r["label"] == "lucky")
        self.assertTrue(25 < lucky["rate"] < 75, lucky["rate"])


class TestInterval(SimpleTestCase):
    def test_the_interval_matches_the_known_beta_quantiles(self):
        # Uniform: 2.5% and 97.5%.
        low, high = appeal_outcomes.beta_interval(1, 1)
        self.assertAlmostEqual(low, 0.025, delta=0.01)
        self.assertAlmostEqual(high, 0.975, delta=0.01)


class TestPage(OutcomesCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="staff", password="pw123", is_staff=True
        )
        self.client.force_login(self.user)

    def page(self, **query):
        return self.client.get(reverse("appeal_outcomes"), query)

    def test_it_is_for_staff_only(self):
        self.user.is_staff = False
        self.user.save()
        self.assertEqual(self.page().status_code, 302)

    def test_with_nothing_reported_it_shows_no_rate(self):
        response = self.page()
        self.assertContains(response, "No wins or losses reported yet.")
        self.assertNotContains(response, "0% <span")

    def test_the_rate_and_the_people_behind_it(self):
        won = self.case("won", hashed_email="p1")
        self.case("lost", hashed_email="p1")
        self.case(None, hashed_email="p2")
        FollowUpSched.objects.create(
            denial_id=won, follow_up_sent=True, follow_up_date=NOW.date()
        )
        FollowUp.objects.create(denial_id=won, appeal_outcome="won")
        ctx = self.page().context
        self.assertEqual(ctx["overall"]["rate"], 50)
        self.assertEqual([s["people"] for s in ctx["funnel"]], [2, 1, 1, 1])

    def test_one_source_can_be_shown_alone(self):
        Appeal.objects.create(for_denial=self.case("won"), outcome="won")
        self.case("lost")
        self.assertEqual(self.page(source="patient").context["overall"]["wins"], 0)

    def test_a_kind_of_case_can_be_opened_from_its_row(self):
        for _ in range(appeal_outcomes.MIN_GROUP_DECIDED):
            self.case("won", insurance_company="Acme & Sons")
        self.case("lost", insurance_company="Other")
        soup = BeautifulSoup(self.page().content, "html.parser")
        link = soup.find("a", string="Acme & Sons")
        ctx = self.client.get(reverse("appeal_outcomes") + link["href"]).context
        self.assertEqual((ctx["overall"]["wins"], ctx["overall"]["lost"]), (5, 0))

    def test_changing_the_period_keeps_the_kind_of_case(self):
        self.case("won", insurance_company="Acme")
        soup = BeautifulSoup(self.page(insurer="Acme").content, "html.parser")
        kept = soup.select_one('form.source-picker input[name="insurer"]')
        self.assertEqual(kept["value"], "Acme")

    def test_a_period_leaves_out_letters_picked_before_it(self):
        self.case("won", picked=10)
        self.case("lost", picked=100)
        self.assertEqual(self.page(days="90").context["overall"]["decided"], 1)

    def test_filters_the_page_does_not_know_are_ignored(self):
        self.case("won")
        ctx = self.page(days="abc", source="x", plan="", model="y").context
        self.assertEqual(ctx["overall"]["decided"], 1)

    def test_results_with_no_letter_picked_are_mentioned(self):
        self.case("won", picked=None)
        response = self.page()
        self.assertEqual(response.context["without_a_letter"], 1)
        self.assertContains(response, 'id="without-a-letter"')

    def test_an_uncredited_result_counts_overall_but_not_for_its_letter(self):
        FollowUp.objects.create(denial_id=self.case("won"), letter_sent="different")
        ctx = self.page().context
        self.assertEqual(ctx["overall"]["decided"], 1)
        self.assertEqual(ctx["breakdowns"][0]["rows"][0]["decided"], 0)

    def test_the_staff_dashboard_links_to_it(self):
        self.assertContains(
            self.client.get(reverse("staff_dashboard")), reverse("appeal_outcomes")
        )

    def test_the_model_usage_page_shows_reported_wins(self):
        self.case("won", picked=3)
        self.case("lost", picked=3)
        self.assertContains(self.client.get(reverse("model_usage_dashboard")), "1 of 2")


class TestBackfillCommand(OutcomesCase):
    def test_a_reply_stored_without_an_outcome_gets_one(self):
        denial = self.case()
        Denial.objects.filter(pk=denial.pk).update(appeal_result="Yes")
        call_command("backfill_appeal_outcomes", stdout=StringIO())
        denial.refresh_from_db()
        self.assertEqual(denial.appeal_outcome, "won")
