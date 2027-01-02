"""The staff insurer scoreboard: colonoscopies denied in a month, as counted
and per million members, and the worst insurer overall."""

import datetime
from unittest import mock

from bs4 import BeautifulSoup
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from fighthealthinsurance import insurer_scoreboard
from fighthealthinsurance.denied_item_normalization import (
    backfill,
    normalized_or_typed,
)
from fighthealthinsurance.insurer_scoreboard import is_colonoscopy, parse_month
from fighthealthinsurance.models import (
    Denial,
    InsuranceCompany,
    InsuranceCompanyNameReview,
)

MARCH = datetime.date(2026, 3, 1)


class ScoreboardCase(TestCase):
    def setUp(self):
        self.big = InsuranceCompany.objects.create(
            name="Big Mutual", alt_names="BigMu", approx_members=40_000_000
        )
        self.small = InsuranceCompany.objects.create(
            name="Small Mutual", approx_members=1_000_000
        )
        self.people = 0

    def deny(self, company=None, count=1, **fields):
        fields = {
            "procedure": "Screening colonoscopy",
            "denial_date": datetime.date(2026, 3, 15),
            **fields,
        }
        for _ in range(count):
            self.people += 1
            denial = Denial.objects.create(
                **{
                    "hashed_email": f"person-{self.people}",
                    "denial_text": "Denied.",
                    "insurance_company_obj": company,
                    **fields,
                }
            )
        return denial

    def board(self, month=MARCH):
        return insurer_scoreboard.scoreboard(month)

    def counts(self, month=MARCH):
        tally = self.board(month)["colonoscopies"]
        return {row.name: row.people for row in tally.by_count}


class WhatCountsTest(ScoreboardCase):
    def test_a_colonoscopy_is_known_by_name_or_code(self):
        for text in ("COLONOSCOPY", "Colonoscopies", "CPT 45378", "G0121", "45398"):
            self.assertTrue(is_colonoscopy(text), text)

    def test_other_procedures_and_longer_numbers_are_not_colonoscopies(self):
        for text in ("Endoscopy", "43239", "claim 1453789", "45397", "", None):
            self.assertFalse(is_colonoscopy(text), text)

    def test_only_the_months_colonoscopies_count(self):
        self.deny(self.big)
        self.deny(self.big, procedure="MRI")
        self.deny(self.big, denial_date=datetime.date(2026, 4, 1))
        self.deny(self.big, denial_date=datetime.date(2026, 2, 28))
        self.assertEqual(self.counts(), {"Big Mutual": 1})

    def test_the_letters_read_procedure_counts_when_none_was_confirmed(self):
        self.deny(self.big, procedure="", candidate_procedure="colonoscopy")
        self.assertEqual(self.counts(), {"Big Mutual": 1})

    def test_a_normalized_copy_from_before_an_edit_is_not_used(self):
        self.deny(self.big, procedure="MRI", normalized_procedure="colonoscopy")
        self.deny(self.small, procedure="Colonoscopy", normalized_procedure="mri")
        self.assertEqual(self.counts(), {"Small Mutual": 1})

    def test_a_copy_cut_to_the_column_width_still_counts_as_up_to_date(self):
        # "\u0130" is two characters once lower-cased.
        denial = self.deny(self.big, procedure="colonoscopy " + "\u0130" * 280)
        backfill()
        denial.refresh_from_db()
        self.assertEqual(len(denial.normalized_procedure), 300)
        self.assertEqual(
            normalized_or_typed(denial.procedure, denial.normalized_procedure),
            denial.normalized_procedure,
        )

    def test_a_procedure_the_person_emptied_does_not_count(self):
        self.deny(
            self.big,
            procedure="",
            normalized_procedure="colonoscopy",
            candidate_procedure="colonoscopy",
            review_cleared=" procedure ",
        )
        self.assertEqual(self.counts(), {})

    def test_the_linked_company_beats_the_typed_name(self):
        self.deny(self.big, insurance_company="Small Mutual")
        self.assertEqual(self.counts(), {"Big Mutual": 1})

    def test_what_staff_matched_a_name_to_is_followed(self):
        InsuranceCompanyNameReview.objects.create(
            name_key="the big one", name="The Big One", company=self.big
        )
        self.deny(insurance_company="The Big One")
        self.assertEqual(self.counts(), {"Big Mutual": 1})

    def test_a_company_the_person_emptied_is_not_guessed_again(self):
        self.deny(
            insurance_company="Big Mutual", review_cleared=" insurance_company_obj "
        )
        self.assertEqual(self.counts(), {})

    def test_one_person_filing_twice_is_one_person(self):
        self.deny(self.big, count=2, hashed_email="same")
        row = self.board()["colonoscopies"].by_count[0]
        self.assertEqual((row.people, row.denials), (1, 2))

    def test_a_denial_without_a_date_counts_when_it_reached_us(self):
        denial = self.deny(self.big, denial_date=None)
        self.assertEqual(self.counts(denial.date.replace(day=1)), {"Big Mutual": 1})

    def test_a_date_after_the_denial_reached_us_is_not_believed(self):
        denial = self.deny(self.big, denial_date=datetime.date(2099, 1, 1))
        self.assertEqual(self.counts(datetime.date(2099, 1, 1)), {})
        self.assertEqual(self.counts(denial.date.replace(day=1)), {"Big Mutual": 1})

    def test_pets_and_excluded_rows_do_not_count(self):
        self.deny(self.big, not_human_claim=True)
        self.deny(self.big, flag_for_exclude=True)
        self.assertEqual(self.counts(), {})

    def test_a_subsidiary_counts_under_its_parent(self):
        child = InsuranceCompany.objects.create(
            name="Big Mutual of Ohio", parent_company=self.big
        )
        self.deny(child)
        self.assertEqual(self.counts(), {"Big Mutual": 1})

    def test_a_loop_of_parents_does_not_hang(self):
        self.big.parent_company = self.small
        self.big.save()
        self.small.parent_company = self.big
        self.small.save()
        self.deny(self.big)
        self.assertEqual(sum(self.counts().values()), 1)

    def test_a_typed_name_is_matched_to_its_company(self):
        self.deny(insurance_company="  bigmu ")
        self.assertEqual(self.counts(), {"Big Mutual": 1})

    def test_a_bare_blue_cross_is_not_pinned_on_one_company(self):
        InsuranceCompany.objects.create(
            name="Anthem Blue Cross Blue Shield",
            alt_names="BCBS\nBlue Cross Blue Shield\nAnthem",
        )
        for name in ("BCBS", "Blue Cross Blue Shield", "Blue Cross and Blue Shield"):
            self.deny(insurance_company=name)
        tally = self.board()["colonoscopies"]
        self.assertEqual((self.counts(), tally.unmatched), ({}, 3))


class RankingTest(ScoreboardCase):
    def test_count_and_rate_can_rank_differently(self):
        self.deny(self.big, count=8)
        self.deny(self.small, count=4)
        tally = self.board()["colonoscopies"]
        self.assertEqual(
            [r.name for r in tally.by_count], ["Big Mutual", "Small Mutual"]
        )
        self.assertEqual(
            [(r.name, r.per_million) for r in tally.by_rate],
            [("Small Mutual", 4.0), ("Big Mutual", 0.2)],
        )

    def test_too_few_people_are_not_ranked_by_rate(self):
        self.deny(self.small, count=insurer_scoreboard.MIN_PEOPLE_MONTH - 1)
        tally = self.board()["colonoscopies"]
        # Small Mutual, and Big Mutual with nobody at all.
        self.assertEqual((tally.by_rate, tally.too_few), ([], 2))

    def test_only_the_biggest_insurers_are_ranked_by_rate(self):
        self.deny(self.big, count=4)
        self.deny(self.small, count=4)
        with mock.patch.object(insurer_scoreboard, "BIGGEST_RANKED", 1):
            tally = self.board()["colonoscopies"]
        self.assertEqual([r.name for r in tally.by_rate], ["Big Mutual"])
        self.assertEqual(len(tally.by_count), 2)

    def test_a_subsidiary_takes_no_place_among_the_biggest(self):
        InsuranceCompany.objects.create(
            name="Big Mutual of Ohio",
            parent_company=self.big,
            approx_members=30_000_000,
        )
        with mock.patch.object(insurer_scoreboard, "BIGGEST_RANKED", 2):
            catalog = insurer_scoreboard.InsurerCatalog()
        self.assertEqual(catalog.biggest, {self.big.pk, self.small.pk})

    def test_all_time_colonoscopies_take_in_every_month_but_no_other_procedure(self):
        self.deny(self.big)
        self.deny(self.big, denial_date=datetime.date(2019, 1, 1))
        self.deny(self.big, procedure="MRI")
        self.assertEqual(self.board()["colonoscopies_all_time"].people, 2)

    def test_an_insurer_of_unknown_size_is_named_not_ranked(self):
        unknown = InsuranceCompany.objects.create(name="Mystery Health")
        self.deny(unknown, count=5)
        tally = self.board()["colonoscopies"]
        self.assertEqual((tally.by_rate, tally.size_unknown), ([], ["Mystery Health"]))

    def test_overall_counts_every_procedure_and_the_year_only_recent_ones(self):
        self.deny(self.big, procedure="MRI", denial_date=datetime.date(2019, 1, 1))
        self.deny(self.big, procedure="MRI", denial_date=None)
        board = self.board()
        self.assertEqual((board["all_time"].people, board["year"].people), (2, 1))


class PageTest(ScoreboardCase):
    def setUp(self):
        super().setUp()
        self.url = reverse("insurer_scoreboard")

    def log_in(self):
        self.client.force_login(
            get_user_model().objects.create_user("staff", is_staff=True)
        )

    def test_it_is_for_staff_only(self):
        self.assertEqual(self.client.get(self.url).status_code, 302)

    def test_it_shows_the_month_both_ways_and_the_worst_overall(self):
        self.log_in()
        self.deny(self.big, count=30)
        self.deny(self.small, count=12)
        page = BeautifulSoup(
            self.client.get(self.url, {"month": "2026-03"}).content, "html.parser"
        )
        self.assertIn("March 2026", page.select_one("#colonoscopies h2").text)
        self.assertIn(
            "Big Mutual", page.select_one("#colonoscopies-count tbody tr").text
        )
        first = page.select_one("#colonoscopies-rate tbody tr").text
        self.assertIn("Small Mutual", first)
        self.assertIn("1,000,000", first)
        self.assertIn(
            "Small Mutual",
            page.select_one("#colonoscopies-all-time-rate tbody tr").text,
        )
        self.assertIn("Small Mutual", page.select_one("#worst-overall").text)

    def test_a_bad_month_shows_the_present_one(self):
        self.log_in()
        for month in ("nonsense", "0001-01", "9999-12", "2026-13"):
            self.assertIsNone(parse_month(month))
            self.assertEqual(
                self.client.get(self.url, {"month": month}).status_code, 200
            )


class FixtureTest(TestCase):
    def test_every_size_has_a_source_and_sits_on_a_parent(self):
        call_command("loaddata", "plan_source", "insurance_companies", verbosity=0)
        sized = InsuranceCompany.objects.filter(approx_members__isnull=False)
        self.assertGreater(sized.count(), 40)
        self.assertFalse(sized.filter(approx_members_source="").exists())
        self.assertFalse(sized.filter(approx_members_year=None).exists())
        self.assertFalse(sized.filter(parent_company__isnull=False).exists())
