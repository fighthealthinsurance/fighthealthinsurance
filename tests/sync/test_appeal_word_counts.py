"""Word counts stored at a pick, and their backfill (ml/appeal_words.py)."""

from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase

from fighthealthinsurance.common_view_logic import mark_proposal_chosen
from fighthealthinsurance.helpers.data_helpers import RemoveDataHelper
from fighthealthinsurance.models import AppealWordCounts, Denial, ProposedAppeal
from fighthealthinsurance.constants import TEST_ACCOUNT_EMAILS

EMAIL = "words@example.com"


class WordCountsCase(TestCase):
    def setUp(self):
        self.denial = Denial.objects.create(
            hashed_email=Denial.get_hashed_email(EMAIL),
            denial_text="lumbar scan refused",
            insurance_company="Acme",
        )
        self.drafts = [
            ProposedAppeal.objects.create(
                for_denial=self.denial, appeal_text=text, model_name=model
            )
            for text, model in (
                ("Dear {insurance_company}, lumbar evidence", "model-a"),
                ("Dear {insurance_company}, scan guidelines", "model-b"),
            )
        ]

    def pick(self, text="Dear Acme, scan guidelines, edited", draft=1, **kwargs):
        kwargs.setdefault("presented_ids", [d.pk for d in self.drafts])
        kwargs.setdefault("proposed_appeal_id", self.drafts[draft].pk)
        with self.captureOnCommitCallbacks(execute=True):
            return mark_proposal_chosen(self.denial, text, editted=True, **kwargs)

    def roles(self, pick):
        return list(
            AppealWordCounts.objects.filter(pick=pick)
            .order_by("id")
            .values_list("role", "position")
        )


class TestCapture(WordCountsCase):
    def test_a_pick_stores_the_sent_text_and_every_draft_shown(self):
        self.assertEqual(
            self.roles(self.pick()),
            [("sent", None), ("passed_over", 0), ("picked", 1)],
        )

    def test_the_sent_row_splits_the_final_text_against_the_case(self):
        sent = self.pick().word_counts.get(role="sent")
        self.assertEqual(sent.matching_words, {"acme": 1, "scan": 1})
        self.assertEqual(sent.new_words, {"dear": 1, "guidelines": 1, "edited": 1})

    def test_the_picked_row_is_the_draft_as_generated(self):
        """The sent copy's edits and filled-in blanks would give away which
        draft was picked."""
        picked = self.pick().word_counts.get(role="picked")
        self.assertEqual(picked.matching_words, {"scan": 1})
        self.assertEqual(picked.new_words, {"dear": 1, "guidelines": 1})

    def test_a_pick_that_did_not_report_its_page_stores_only_the_sent_text(self):
        self.assertEqual(
            self.roles(self.pick(presented_ids=None)), [("sent", None)]
        )

    def test_a_re_pick_of_an_earlier_copy_stores_no_comparison(self):
        first = self.pick()
        again = self.pick(
            proposed_appeal_id=first.pk,
            presented_ids=[first.pk, self.drafts[0].pk],
        )
        self.assertEqual(self.roles(again), [("sent", None)])

    def test_a_test_accounts_pick_is_not_stored(self):
        self.denial.hashed_email = Denial.get_hashed_email(TEST_ACCOUNT_EMAILS[0])
        self.denial.save()
        self.assertEqual(self.roles(self.pick()), [])

    def test_an_excluded_cases_pick_is_not_stored(self):
        self.denial.flag_for_exclude = True
        self.denial.save()
        self.assertEqual(self.roles(self.pick()), [])

    def test_a_professionals_pick_is_not_stored(self):
        self.assertEqual(self.roles(self.pick(professional_pick=True)), [])

    def test_a_failure_leaves_the_pick_in_place(self):
        with patch(
            "fighthealthinsurance.ml.appeal_words.record_pick",
            side_effect=RuntimeError,
        ):
            pick = self.pick()
        self.assertTrue(ProposedAppeal.objects.filter(pk=pick.pk).exists())

    def test_a_removal_request_takes_the_counts(self):
        self.pick()
        RemoveDataHelper.remove_data_for_email(EMAIL)
        self.assertFalse(AppealWordCounts.objects.exists())


class TestBackfill(WordCountsCase):
    def run_backfill(self, *args):
        out = StringIO()
        call_command("backfill_appeal_word_counts", *args, stdout=out)
        return out.getvalue()

    def old_pick(self, **kwargs):
        pick = self.pick(**kwargs)
        AppealWordCounts.objects.all().delete()
        return pick

    def test_it_finds_the_draft_an_old_pick_came_from(self):
        pick = self.old_pick()
        self.run_backfill()
        self.assertEqual(
            self.roles(pick), [("sent", None), ("passed_over", 0), ("picked", 1)]
        )
        self.assertFalse(AppealWordCounts.objects.filter(backfilled=False).exists())

    def test_two_drafts_from_one_model_are_told_apart_by_the_text(self):
        ProposedAppeal.objects.filter(chosen=False).update(model_name="model-a")
        pick = self.old_pick(text="Dear Acme, scan guidelines")
        self.run_backfill()
        self.assertEqual(pick.word_counts.get(role="picked").position, 1)

    def test_with_no_model_recorded_the_text_alone_can_find_the_draft(self):
        ProposedAppeal.objects.filter(chosen=False).update(model_name=None)
        pick = self.old_pick(text="Dear Acme, scan guidelines")
        self.run_backfill()
        self.assertEqual(pick.word_counts.get(role="picked").position, 1)

    def test_a_date_filled_in_on_another_day_still_matches(self):
        ProposedAppeal.objects.filter(chosen=False).update(model_name=None)
        ProposedAppeal.objects.filter(pk=self.drafts[1].pk).update(
            appeal_text="Date: [Date]\n\nDear Acme,\n\nscan guidelines"
        )
        pick = self.old_pick(
            text="Date: March 3, 2025\n\nDear Acme,\n\nscan guidelines"
        )
        self.run_backfill()
        self.assertEqual(pick.word_counts.get(role="picked").position, 1)

    def test_an_edited_pick_with_no_model_recorded_is_not_guessed(self):
        """One draft on screen has no model either, which says nothing."""
        ProposedAppeal.objects.filter(pk=self.drafts[1].pk).update(model_name=None)
        pick = self.old_pick()
        self.run_backfill()
        self.assertEqual(self.roles(pick), [("sent", None)])

    def test_an_edited_pick_between_two_drafts_of_one_model_is_not_guessed(self):
        ProposedAppeal.objects.filter(chosen=False).update(model_name="model-a")
        pick = self.old_pick()
        self.run_backfill()
        self.assertEqual(self.roles(pick), [("sent", None)])

    def test_a_dry_run_stores_nothing(self):
        self.old_pick()
        self.assertIn("picks without word counts: 1", self.run_backfill("--dry-run"))
        self.assertFalse(AppealWordCounts.objects.exists())

    def test_a_second_run_adds_nothing(self):
        self.old_pick()
        self.run_backfill()
        self.run_backfill()
        self.assertEqual(AppealWordCounts.objects.count(), 3)

    def test_the_output_holds_no_words_from_the_letter(self):
        self.old_pick()
        self.assertNotIn("guidelines", self.run_backfill())
