"""The word model on stored rows: which letters it reads, the command that
stores a run, and the page that shows it."""

from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from fighthealthinsurance.common_view_logic import mark_proposal_chosen
from fighthealthinsurance.ml import appeal_word_model
from fighthealthinsurance.models import (
    AppealWordCounts,
    AppealWordModelRun,
    Denial,
    FollowUp,
    ProposedAppeal,
)


class WordModelCase(TestCase):
    def pick_for(self, person, evidence_first=True):
        denial = Denial.objects.create(hashed_email=person, denial_text="refused")
        drafts = [
            ProposedAppeal.objects.create(
                for_denial=denial, appeal_text=text, model_name=text.split()[0]
            )
            for text in ("evidence trials", "unfair upsetting")
        ]
        picked = drafts[0 if evidence_first else 1]
        with self.captureOnCommitCallbacks(execute=True):
            mark_proposal_chosen(
                denial,
                picked.appeal_text,
                proposed_appeal_id=picked.pk,
                presented_ids=[d.pk for d in drafts],
            )
        return denial

    def decide(self, denial, outcome):
        denial.record_outcome(outcome)


class TestWhatIsRead(WordModelCase):
    def test_a_decided_letter_is_read_with_its_result(self):
        self.decide(self.pick_for("a"), "partial")
        self.pick_for("undecided")
        (letter,) = appeal_word_model.outcome_letters()
        self.assertEqual((letter.person, letter.better), ("a", True))

    def test_a_result_for_a_different_letter_is_not_read(self):
        denial = self.pick_for("a")
        self.decide(denial, "won")
        FollowUp.objects.create(denial_id=denial, letter_sent="different")
        self.assertEqual(appeal_word_model.outcome_letters(), [])

    def test_a_page_is_read_as_its_drafts_with_the_one_picked(self):
        self.pick_for("a", evidence_first=False)
        (choice,) = appeal_word_model.page_choices()
        self.assertEqual([d.better for d in choice.drafts], [False, True])

    def pick_again(self, denial, text):
        drafts = ProposedAppeal.objects.filter(for_denial=denial, chosen=False)
        draft = drafts.get(appeal_text=text)
        with self.captureOnCommitCallbacks(execute=True):
            mark_proposal_chosen(
                denial,
                text,
                proposed_appeal_id=draft.pk,
                presented_ids=[d.pk for d in drafts.order_by("pk")],
            )

    def test_only_a_cases_last_pick_is_read(self):
        denial = self.pick_for("a")
        self.pick_again(denial, "unfair upsetting")
        (choice,) = appeal_word_model.page_choices()
        self.assertEqual([d.better for d in choice.drafts], [False, True])

    def test_past_the_cap_the_newest_cases_are_read(self):
        for person in ("old", "newer", "newest"):
            self.pick_for(person)
        with patch.object(appeal_word_model, "MAX_CHOICES", 2):
            choices = appeal_word_model.page_choices()
        self.assertEqual({c.person for c in choices}, {"newer", "newest"})
        self.assertEqual([len(c.drafts) for c in choices], [2, 2])

    def test_a_case_excluded_later_is_not_read(self):
        denial = self.pick_for("a")
        self.decide(denial, "won")
        Denial.objects.filter(pk=denial.pk).update(flag_for_exclude=True)
        self.assertEqual(appeal_word_model.page_choices(), [])
        self.assertEqual(appeal_word_model.outcome_letters(), [])

    def test_rows_counted_another_way_are_not_read(self):
        self.decide(self.pick_for("a"), "won")
        AppealWordCounts.objects.update(tokenizer_version=0)
        self.assertEqual(appeal_word_model.page_choices(), [])
        self.assertEqual(appeal_word_model.outcome_letters(), [])


class TestRunAndPage(WordModelCase):
    def fit(self, *args):
        out = StringIO()
        call_command("fit_appeal_word_model", *args, stdout=out)
        return out.getvalue()

    def page(self):
        staff = get_user_model().objects.create_user(
            username="staff", password="pw123", is_staff=True
        )
        self.client.force_login(staff)
        return self.client.get(reverse("appeal_outcomes"))

    def enough(self):
        for i in range(appeal_word_model.MIN_CHOICES):
            won = i % 2 == 0
            self.decide(self.pick_for(f"p{i}", won), "won" if won else "lost")

    def test_a_dry_run_stores_nothing(self):
        self.assertIn("not enough data", self.fit("--dry-run"))
        self.assertFalse(AppealWordModelRun.objects.exists())

    def test_before_the_first_run_the_page_says_so(self):
        self.assertContains(self.page(), "Not fitted yet")

    def test_with_too_little_data_the_page_shows_no_score(self):
        self.pick_for("a")
        self.fit()
        self.assertContains(self.page(), "Not enough data yet", count=2)

    def test_with_enough_data_the_page_shows_scores_and_words(self):
        self.enough()
        self.assertNotIn("trials", self.fit())
        response = self.page()
        self.assertContains(response, "Beats the simple guesses?")
        self.assertContains(response, "trials")

    def test_the_page_says_professionals_cases_are_left_out(self):
        self.fit()
        words = self.page().content.decode().split('id="words"')[1]
        self.assertIn("professionals' cases are left out", words)
