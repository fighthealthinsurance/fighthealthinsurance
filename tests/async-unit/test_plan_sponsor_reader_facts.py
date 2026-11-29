"""The insurer, plan year and plan type our model reads with a plan's
sponsor, and the second look at a long document that named no sponsor.

Each fact in the model's answer is checked against the document on its own
and dropped alone when it fails: its quoted line must be in the text and,
with personal details taken out, still give it. The insurer's whole name
must be in its line; the year must be four digits in its line, from 2000 to
next year; the type must be one of PolicyDocument's plan categories, with a
word in its line that names that kind of plan.

The second look reads the passages around party words that the first
excerpt left out, the sponsor's own words first, within its own budget.
Nothing here asks a model.
"""

import json

import pytest
from django.utils import timezone

from fighthealthinsurance.models import PolicyDocument
from fighthealthinsurance.plan_documents_processing import clean
from fighthealthinsurance.plan_sponsor_reader import (
    _PLAN_TYPE_WORDS,
    ASK,
    MAX_EXCERPT_CHARS,
    SECOND_EXCERPT_CHARS,
    PlanFacts,
    checked_facts,
    excerpt,
    second_excerpt,
)
from tests.plan_text_samples import long_spd

INSURER_LINE = "Crumpler Health Mutual: Gold PPO"
YEAR_LINE = "Coverage Period: 01/01/2026 - 12/31/2026"
TYPE_LINE = "This group health plan is subject to ERISA."
PAGE_ONE = (
    "Summary of Benefits and Coverage: What this Plan Covers & What You Pay\n"
    f"{INSURER_LINE}    {YEAR_LINE}\n"
    f"{TYPE_LINE}\n"
    "Member Name: Rebecca Lee Crumpler    Date of Birth: 03/14/2001\n"
    "Group number 202612\n"
) + ("Covered services and what the plan pays. " * 20)


def facts(text=PAGE_ONE, **fields):
    # Checked against the text as stored, as the reading does.
    data = {"sponsor": None, "ein": None, "evidence": None} | fields
    return checked_facts(json.dumps(data), clean(text))


class TestTheInsurer:
    def test_an_insurer_its_quoted_line_names_is_taken(self):
        found = facts(insurer="Crumpler Health Mutual", insurer_evidence=INSURER_LINE)
        assert found.insurer_name == "Crumpler Health Mutual"

    def test_an_insurer_whose_line_is_not_in_the_document_is_dropped(self):
        found = facts(
            insurer="Crumpler Health Mutual",
            insurer_evidence="Insured by Crumpler Health Mutual",
        )
        assert found.insurer_name == ""

    def test_an_insurer_its_line_does_not_name_in_full_is_dropped(self):
        found = facts(
            insurer="Crumpler Health Mutual of Ohio",
            insurer_evidence=INSURER_LINE,
        )
        assert found.insurer_name == ""

    def test_a_person_given_as_the_insurer_is_dropped(self):
        found = facts(
            insurer="Rebecca Lee Crumpler",
            insurer_evidence="Member Name: Rebecca Lee Crumpler",
        )
        assert found.insurer_name == ""

    def test_an_insurer_whose_quote_holds_an_email_is_still_taken(self):
        line = "Crumpler Health Mutual: Gold PPO  questions: rebecca@example.com"
        found = facts(
            PAGE_ONE + line, insurer="Crumpler Health Mutual", insurer_evidence=line
        )
        assert found.insurer_name == "Crumpler Health Mutual"

    def test_an_insurer_with_letters_its_line_does_not_have_is_dropped(self):
        found = facts(
            insurer="Crumpler Health Mutual 李", insurer_evidence=INSURER_LINE
        )
        assert found.insurer_name == ""

    def test_an_accented_insurer_its_line_names_is_taken(self):
        line = "Cooperativa Médica Crumpler: Plan Oro"
        found = facts(
            PAGE_ONE + line,
            insurer="Cooperativa Médica Crumpler",
            insurer_evidence=line,
        )
        assert found.insurer_name == "Cooperativa Médica Crumpler"

    def test_a_person_quoted_without_their_label_is_dropped(self):
        found = facts(
            insurer="Rebecca Lee Crumpler", insurer_evidence="Rebecca Lee Crumpler"
        )
        assert found.insurer_name == ""

    def test_the_employer_given_as_its_own_insurer_is_dropped(self):
        found = facts(
            sponsor="Crumpler Health Mutual",
            insurer="Crumpler Health Mutual",
            insurer_evidence=INSURER_LINE,
        )
        assert found.insurer_name == ""

    def test_an_insurer_we_know_given_as_the_sponsor_too_is_kept(self):
        data = {
            "sponsor": "Crumpler Health Mutual",
            "insurer": "Crumpler Health Mutual",
            "insurer_evidence": INSURER_LINE,
        }
        found = checked_facts(
            json.dumps(data), clean(PAGE_ONE), frozenset({"crumpler health mutual"})
        )
        assert found.insurer_name == "Crumpler Health Mutual"


STATE_PLAN_LINE = (
    "Insured by CrumplerCross CrumplerShield of Ohio, an independent licensee."
)
STATE_PLAN_PAGE = f"Benefit summary\n{STATE_PLAN_LINE}\n" + (
    "What the plan pays. " * 20
)
CATALOG = frozenset(
    {"crumpler cross crumpler shield of ohio", "crumplercross", "mahoney mutual"}
)


class TestTheFullestName:
    def named(self, given, catalog=CATALOG):
        data = {"sponsor": None, "insurer": given, "insurer_evidence": STATE_PLAN_LINE}
        return checked_facts(
            json.dumps(data), clean(STATE_PLAN_PAGE), catalog
        ).insurer_name

    def test_a_short_name_becomes_the_catalog_name_its_line_gives(self):
        assert self.named("CrumplerCross") == "CrumplerCross CrumplerShield of Ohio"

    def test_the_name_is_in_the_lines_own_words(self):
        # The catalog spaces it another way; the line's spelling is kept.
        assert "Crumpler Cross" not in self.named("CrumplerCross")

    def test_a_name_already_full_is_unchanged(self):
        full = "CrumplerCross CrumplerShield of Ohio"
        assert self.named(full) == full

    def test_a_name_with_no_longer_catalog_name_is_unchanged(self):
        assert self.named("CrumplerCross", frozenset({"mahoney mutual"})) == (
            "CrumplerCross"
        )

    def test_a_longer_catalog_name_the_line_does_not_give_is_not_used(self):
        catalog = frozenset({"crumplercross of texas"})
        assert self.named("CrumplerCross", catalog) == "CrumplerCross"

    def test_no_words_past_the_catalog_name_are_added(self):
        assert not self.named("CrumplerCross").endswith("licensee")


class TestThePlanYear:
    @pytest.mark.parametrize("given", [2026, "2026", " 2026 "])
    def test_a_year_in_its_quoted_line_is_taken(self, given):
        assert facts(plan_year=given, plan_year_evidence=YEAR_LINE).plan_year == 2026

    def test_a_year_its_line_does_not_give_is_dropped(self):
        found = facts(plan_year=2025, plan_year_evidence=YEAR_LINE)
        assert found.plan_year is None

    def test_a_year_whose_line_is_not_in_the_document_is_dropped(self):
        found = facts(plan_year=2026, plan_year_evidence="Plan year 2026")
        assert found.plan_year is None

    def test_a_year_before_2000_is_dropped(self):
        line = "Coverage Period: 01/01/1999 - 12/31/1999"
        found = facts(PAGE_ONE + line, plan_year=1999, plan_year_evidence=line)
        assert found.plan_year is None

    def test_a_year_after_next_year_is_dropped(self):
        later = timezone.now().year + 2
        line = f"Coverage Period: 01/01/{later} - 12/31/{later}"
        found = facts(PAGE_ONE + line, plan_year=later, plan_year_evidence=line)
        assert found.plan_year is None

    def test_next_year_is_taken(self):
        next_year = timezone.now().year + 1
        line = f"Coverage Period: 01/01/{next_year} - 12/31/{next_year}"
        found = facts(PAGE_ONE + line, plan_year=next_year, plan_year_evidence=line)
        assert found.plan_year == next_year

    def test_a_year_inside_a_longer_number_is_dropped(self):
        found = facts(plan_year=2026, plan_year_evidence="Group number 202612")
        assert found.plan_year is None

    @pytest.mark.parametrize(
        "line",
        [
            "Coverage Period: 07/01/2025 - 06/30/2026",
            "Plan year: July 1, 2025 through June 30, 2026",
            "Coverage period 2025-07-01 to 2026-06-30",
        ],
    )
    @pytest.mark.parametrize("given, kept", [(2025, 2025), (2026, None)])
    def test_a_range_across_two_years_gives_the_year_it_starts(self, line, given, kept):
        found = facts(PAGE_ONE + line, plan_year=given, plan_year_evidence=line)
        assert found.plan_year == kept

    @pytest.mark.parametrize("given, kept", [(2025, 2025), (2026, None)])
    def test_every_range_on_the_line_is_checked(self, given, kept):
        line = (
            "Open enrollment 11/01/2025 - 12/15/2025. "
            "Coverage Period: 07/01/2025 - 06/30/2026"
        )
        found = facts(PAGE_ONE + line, plan_year=given, plan_year_evidence=line)
        assert found.plan_year == kept

    def test_a_year_beside_a_range_within_one_year_is_kept(self):
        line = "Plan Year 2026. Open enrollment 11/01/2025 - 12/15/2025"
        found = facts(PAGE_ONE + line, plan_year=2026, plan_year_evidence=line)
        assert found.plan_year == 2026

    @pytest.mark.parametrize(
        "line",
        [
            "Plan Year 2026. Open enrollment 11/01/2025 - 01/15/2026",
            "2026 Plan Year Open Enrollment: November 1, 2025 - January 15, 2026",
        ],
    )
    def test_an_enrollment_window_ending_in_the_plan_year_keeps_it(self, line):
        found = facts(PAGE_ONE + line, plan_year=2026, plan_year_evidence=line)
        assert found.plan_year == 2026

    @pytest.mark.parametrize(
        "line",
        [
            "Plan Year 2026. Open enrollment period: 11/01/2025 - 01/15/2026",
            "Plan Year 2026. Annual Enrollment Window 11/01/2025 - 01/15/2026",
            "Año del plan 2026. Período de inscripción abierta: 11/01/2025 - 01/15/2026",
        ],
    )
    def test_an_enrollment_label_of_more_than_one_word_is_one_label(self, line):
        found = facts(PAGE_ONE + line, plan_year=2026, plan_year_evidence=line)
        assert found.plan_year == 2026

    def test_enrolled_members_of_a_coverage_period_name_no_enrollment_window(self):
        line = "Coverage period for enrolled members: 07/01/2025 - 06/30/2026"
        found = facts(PAGE_ONE + line, plan_year=2026, plan_year_evidence=line)
        assert found.plan_year is None

    def test_a_coverage_period_after_an_enrollment_window_is_still_coverage(self):
        line = (
            "Open enrollment: 11/01/2025 - 01/15/2026. "
            "Coverage Period: 07/01/2026 - 06/30/2027"
        )
        found = facts(PAGE_ONE + line, plan_year=2027, plan_year_evidence=line)
        assert found.plan_year is None

    def test_a_birth_year_is_dropped(self):
        found = facts(
            plan_year=2001,
            plan_year_evidence="Member Name: Rebecca Lee Crumpler    Date of Birth: 03/14/2001",
        )
        assert found.plan_year is None

    @pytest.mark.parametrize(
        "line",
        [
            "2026 Evidence of Coverage",
            "2026 Summary of Benefits",
            "Benefits Booklet 2026",
            "Open Enrollment 2026",
            "2026 Certificate of Coverage",
        ],
    )
    def test_a_year_in_the_documents_title_is_taken(self, line):
        found = facts(PAGE_ONE + line, plan_year=2026, plan_year_evidence=line)
        assert found.plan_year == 2026

    def test_a_year_from_a_line_that_is_not_the_plans_year_is_dropped(self):
        line = "Revision date: 2026"
        found = facts(PAGE_ONE + line, plan_year=2026, plan_year_evidence=line)
        assert found.plan_year is None

    def test_a_birth_date_quoted_without_its_label_is_dropped(self):
        found = facts(plan_year=2001, plan_year_evidence="03/14/2001")
        assert found.plan_year is None

    @pytest.mark.parametrize("given", [2026.0, True, "２０２６", "26", "2026-27"])
    def test_a_year_that_is_not_four_plain_digits_is_dropped(self, given):
        assert facts(plan_year=given, plan_year_evidence=YEAR_LINE).plan_year is None


THIS_YEAR = timezone.now().year
TITLE = f"Crumpler Cooperative {THIS_YEAR} Medical Plan"
TITLED = f"{TITLE}\nYour guide to what is covered.\n" + ("What the plan pays. " * 400)


class TestAYearInAHeading:
    """Seven shared files once quoted a short heading that held the year
    and none of the plan-year words, and got no plan year."""

    def year(self, line=TITLE, text=TITLED, given=THIS_YEAR):
        return facts(text=text, plan_year=given, plan_year_evidence=line).plan_year

    def test_a_heading_near_the_top_that_names_a_plan_gives_its_year(self):
        assert self.year() == THIS_YEAR

    def test_the_same_line_far_into_the_document_does_not(self):
        text = ("What the plan pays. " * 400) + f"\n{TITLE}\n"
        assert self.year(text=text) is None

    def test_a_long_line_is_not_a_heading(self):
        line = (
            TITLE + " and everything you need to know about how the plan works for you"
        )
        assert self.year(line, text=f"{line}\n" + "What the plan pays. " * 50) is None

    @pytest.mark.parametrize(
        "line",
        [
            f"Medical Plan Guide revised {THIS_YEAR}",
            f"Health Plan Booklet (c) {THIS_YEAR}",
            f"{THIS_YEAR} Formulary for the Gold Plan",
            f"{THIS_YEAR} Prescription Drug List: Gold Plan",
            f"Medical Plan form {THIS_YEAR}",
            f"Medical Plan, {THIS_YEAR} edition",
        ],
    )
    def test_a_revision_print_or_drug_list_year_is_not_the_plans(self, line):
        assert self.year(line, text=f"{line}\n" + "What the plan pays. " * 50) is None

    @pytest.mark.parametrize(
        "line",
        [f"Medical Plan 11/12/{THIS_YEAR}", f"Health Plan, November 12, {THIS_YEAR}"],
    )
    def test_a_date_in_a_heading_is_not_the_plans_year(self, line):
        assert self.year(line, text=f"{line}\n" + "What the plan pays. " * 50) is None

    def test_a_quote_of_part_of_a_line_is_not_a_heading(self):
        text = f"Medical Plan {THIS_YEAR} revised\n" + "What the plan pays. " * 50
        assert self.year(f"Medical Plan {THIS_YEAR}", text=text) is None

    def test_a_quote_of_part_of_a_long_line_is_not_a_heading(self):
        text = f"{TITLE} and a great deal more on the same line of the page\n" + (
            "What the plan pays. " * 50
        )
        assert self.year(text=text) is None

    def test_a_heading_over_two_stored_lines_is_one(self):
        text = (
            f"Crumpler Cooperative\n{THIS_YEAR} Medical Plan\n"
            + "What the plan pays. " * 50
        )
        assert (
            self.year(f"Crumpler Cooperative {THIS_YEAR} Medical Plan", text=text)
            == THIS_YEAR
        )

    def test_spaces_do_not_bring_a_far_line_near_the_top(self):
        text = ("What the plan pays.      \n" * 200) + f"{TITLE}\n"
        assert self.year(text=text) is None

    @pytest.mark.parametrize(
        "line",
        [
            f"Medical Plan 12 November {THIS_YEAR}",
            f"Medical Plan Nov {THIS_YEAR}",
            f"Health Plan 11 {THIS_YEAR}",
        ],
    )
    def test_a_month_or_another_number_makes_it_a_date(self, line):
        assert self.year(line, text=f"{line}\n" + "What the plan pays. " * 50) is None

    @pytest.mark.parametrize(
        "second_line", ["Date of Birth: 2001", "DOB 2001", "Born 2001", "Group: 2001"]
    )
    def test_a_persons_or_a_forms_field_is_not_a_heading(self, second_line):
        text = f"Health Plan\n{second_line}\n" + "What the plan pays. " * 50
        line = f"Health Plan {second_line}"
        assert self.year(line, text=text, given=2001) is None

    @pytest.mark.parametrize(
        "label",
        [
            "Group",
            "Group No.",
            "Group #",
            "Policy",
            "Policy Number",
            "Member ID",
            "Account",
            "Contract No",
            "ID",
            "Group -",
            "Group \u2013",
            "Policy No. -",
        ],
    )
    def test_a_number_under_a_label_with_no_colon_is_not_the_plan_year(self, label):
        # "Group 2026" under a title is a group number that looks like a year.
        text = (
            f"Health Plan\n{label} {THIS_YEAR}\n"
            f"Coverage Period: 01/01/{THIS_YEAR - 1} - 12/31/{THIS_YEAR - 1}\n"
        ) + "What the plan pays. " * 50
        assert self.year(f"Health Plan {label} {THIS_YEAR}", text=text) is None

    def test_a_group_plan_with_its_year_is_still_a_heading(self):
        line = f"Group Health Plan {THIS_YEAR}"
        text = f"{line}\n" + "What the plan pays. " * 50
        assert self.year(line, text=text) == THIS_YEAR

    def test_a_dotted_birth_label_is_not_a_heading(self):
        line = f"Health Plan D.O.B. {THIS_YEAR - 1}"
        text = f"{line}\n" + "What the plan pays. " * 50
        assert self.year(line, text=text, given=THIS_YEAR - 1) is None

    def test_a_year_long_past_in_a_heading_is_not_the_plans(self):
        line = f"Medical Plan {THIS_YEAR - 10}"
        text = f"{line}\n" + "What the plan pays. " * 50
        assert self.year(line, text=text, given=THIS_YEAR - 10) is None

    def test_a_heading_with_two_years_is_not_taken(self):
        line = f"Medical Plan {THIS_YEAR - 1} and {THIS_YEAR}"
        assert self.year(line, text=f"{line}\n" + "What the plan pays. " * 50) is None

    def test_a_heading_that_names_no_plan_is_not_taken(self):
        line = f"Crumpler Cooperative {THIS_YEAR}"
        assert self.year(line, text=f"{line}\n" + "What the plan pays. " * 50) is None


SHORT_LINE = "Your claims are paid by Crumpler Health."


class TestANameItsLineShortens:
    """A model wrote an insurer's name out in two words where its line
    held one of them, and the insurer was dropped."""

    def named(self, text, catalog=frozenset()):
        data = {
            "sponsor": None,
            "insurer": "Crumpler Health Mutual",
            "insurer_evidence": SHORT_LINE,
        }
        return checked_facts(json.dumps(data), clean(text), catalog).insurer_name

    def page(self, more=""):
        return f"Benefit summary\n{SHORT_LINE}\n{more}\n" + "What the plan pays. " * 20

    def test_the_name_is_taken_when_the_text_gives_it_whole_elsewhere(self):
        text = self.page("Crumpler Health Mutual is the insurer.")
        assert self.named(text) == "Crumpler Health Mutual"

    def test_a_fuller_name_the_text_gives_as_another_company_is_not_taken(self):
        # Found elsewhere is not found as the insurer.
        text = self.page("Crumpler Health Mutual is a separate affiliate.")
        assert self.named(text) == ""

    def test_the_lines_name_is_taken_when_the_fuller_one_is_another_company(self):
        text = self.page("Crumpler Health Mutual is a separate affiliate.")
        catalog = frozenset({"crumpler health", "crumpler health mutual"})
        assert self.named(text, catalog) == "Crumpler Health"

    def test_a_fuller_name_the_text_says_is_not_the_insurer_is_not_taken(self):
        text = self.page("Crumpler Health Mutual is not the insurer of this plan.")
        assert self.named(text) == ""

    def test_a_fuller_name_in_the_next_sentence_borrows_no_role_from_the_line(self):
        text = f"{SHORT_LINE} Crumpler Health Mutual owns the building.\n" + (
            "What the plan pays. " * 20
        )
        assert self.named(text) == ""

    def test_a_fuller_name_on_another_line_borrows_no_role_from_the_line(self):
        line = "Claims are paid by Crumpler Health"
        text = f"{line}\nBuilding owner: Crumpler Health Mutual\n" + (
            "What the plan pays. " * 20
        )
        data = {
            "sponsor": None,
            "insurer": "Crumpler Health Mutual",
            "insurer_evidence": line,
        }
        assert checked_facts(json.dumps(data), clean(text)).insurer_name == ""

    def test_a_name_is_not_made_fuller_by_one_its_line_says_is_not_the_insurer(self):
        line = (
            "Crumpler Health Mutual is not our insurer; "
            "claims are paid by Crumpler Health."
        )
        text = f"{line}\n" + "What the plan pays. " * 20
        data = {"sponsor": None, "insurer": "Crumpler Health", "insurer_evidence": line}
        catalog = frozenset({"crumpler health", "crumpler health mutual"})
        found = checked_facts(json.dumps(data), clean(text), catalog)
        assert found.insurer_name == "Crumpler Health"

    def test_a_last_word_shared_with_another_company_vouches_for_no_name(self):
        line = "Mahoney Mutual administers this plan."
        text = f"{line}\nInsured by Crumpler Health Mutual.\n" + (
            "What the plan pays. " * 20
        )
        data = {
            "sponsor": None,
            "insurer": "Crumpler Health Mutual",
            "insurer_evidence": line,
        }
        assert checked_facts(json.dumps(data), clean(text)).insurer_name == ""

    @pytest.mark.parametrize("word", ["Previous", "Prior"])
    def test_a_previous_insurer_is_not_the_plans(self, word):
        line = "Claims are paid by Crumpler Health."
        text = f"{line}\n{word} insurer: Crumpler Health Mutual.\n" + (
            "What the plan pays. " * 20
        )
        data = {
            "sponsor": None,
            "insurer": "Crumpler Health Mutual",
            "insurer_evidence": line,
        }
        assert checked_facts(json.dumps(data), clean(text)).insurer_name == ""

    def test_a_fuller_name_given_after_the_short_one_in_its_line_is_taken(self):
        line = "Crumpler Health (legal name: Crumpler Health Mutual) insures this plan."
        text = f"{line}\n" + "What the plan pays. " * 20
        data = {"sponsor": None, "insurer": "Crumpler Health", "insurer_evidence": line}
        catalog = frozenset({"crumpler health", "crumpler health mutual"})
        found = checked_facts(json.dumps(data), clean(text), catalog)
        assert found.insurer_name == "Crumpler Health Mutual"

    @pytest.mark.parametrize(
        "between",
        [" (", ", also known as ", " (doing business as ", " d/b/a ", " aka "],
    )
    def test_a_fuller_name_given_as_the_same_companys_is_taken(self, between):
        line = f"Crumpler Health{between}Crumpler Health Mutual) insures this plan."
        text = f"{line}\n" + "What the plan pays. " * 20
        data = {"sponsor": None, "insurer": "Crumpler Health", "insurer_evidence": line}
        catalog = frozenset({"crumpler health", "crumpler health mutual"})
        found = checked_facts(json.dumps(data), clean(text), catalog)
        assert found.insurer_name == "Crumpler Health Mutual"

    def test_another_company_later_in_the_sentence_does_not_widen_the_name(self):
        line = (
            "Crumpler Health insures this plan and rents office space from "
            "Crumpler Health Mutual."
        )
        text = f"{line}\n" + "What the plan pays. " * 20
        data = {"sponsor": None, "insurer": "Crumpler Health", "insurer_evidence": line}
        catalog = frozenset({"crumpler health", "crumpler health mutual"})
        found = checked_facts(json.dumps(data), clean(text), catalog)
        assert found.insurer_name == "Crumpler Health"

    @pytest.mark.parametrize(
        "rest",
        [
            "requires prior authorization",
            "requires prior approval",
            "must be told prior to a hospital stay",
        ],
    )
    def test_prior_authorization_does_not_make_it_a_prior_insurer(self, rest):
        line = "Claims are paid by Crumpler Health."
        text = f"{line}\nCrumpler Health Mutual is the insurer and {rest}.\n" + (
            "What the plan pays. " * 20
        )
        data = {
            "sponsor": None,
            "insurer": "Crumpler Health Mutual",
            "insurer_evidence": line,
        }
        found = checked_facts(json.dumps(data), clean(text))
        assert found.insurer_name == "Crumpler Health Mutual"

    def test_the_part_the_line_gives_is_taken_when_the_catalog_has_it(self):
        assert self.named(self.page(), frozenset({"crumpler health"})) == (
            "Crumpler Health"
        )

    def test_a_name_the_text_never_gives_whole_and_no_catalog_part_is_dropped(self):
        assert self.named(self.page()) == ""

    def test_a_name_longer_only_by_a_common_ending_is_dropped_without_the_catalog(self):
        # No catalog insurer in the text, and it never gives the longer name:
        # an empty insurer is better than a wrong one.
        data = {
            "sponsor": None,
            "insurer": "Crumpler Health Insurance Company",
            "insurer_evidence": SHORT_LINE,
        }
        found = checked_facts(json.dumps(data), clean(self.page()))
        assert found.insurer_name == ""

    def test_words_that_name_an_employer_never_vouch_for_a_shorter_name(self):
        line = "Medical plans offered by Crumpler Cooperative."
        data = {
            "sponsor": None,
            "insurer": "Crumpler Cooperative Insurance Company",
            "insurer_evidence": line,
        }
        text = f"{line}\n" + "What the plan pays. " * 20
        assert checked_facts(json.dumps(data), clean(text)).insurer_name == ""

    def test_a_single_common_word_is_never_an_insurer(self):
        line = "Your health claims are paid here."
        data = {
            "sponsor": None,
            "insurer": "Health Insurance Company",
            "insurer_evidence": line,
        }
        text = f"{line}\n" + "What the plan pays. " * 20
        assert checked_facts(json.dumps(data), clean(text)).insurer_name == ""

    def test_a_persons_name_the_cleaning_took_out_of_its_line_is_never_restored(self):
        # "will" is in the cleaned line, and the name stands unlabelled below.
        line = "Member Name: Will Young; This plan will cover medical care."
        text = f"{line}\nSigned, Will Young\n" + "What the plan pays. " * 20
        data = {"sponsor": None, "insurer": "Will Young", "insurer_evidence": line}
        assert checked_facts(json.dumps(data), clean(text)).insurer_name == ""

    def test_part_of_a_name_the_cleaning_took_out_is_never_restored_either(self):
        line = "Member Name: Will; This plan will cover medical care."
        text = f"{line}\nSigned, Will Young\n" + "What the plan pays. " * 20
        data = {"sponsor": None, "insurer": "Will Young", "insurer_evidence": line}
        assert checked_facts(json.dumps(data), clean(text)).insurer_name == ""

    def test_a_word_of_the_sentence_is_never_part_of_a_name(self):
        line = "This plan will cover medical care."
        text = f"{line}\nSigned, Will Young\n" + "What the plan pays. " * 20
        data = {"sponsor": None, "insurer": "Will Young", "insurer_evidence": line}
        assert checked_facts(json.dumps(data), clean(text)).insurer_name == ""

    @pytest.mark.parametrize(
        "given, line",
        [
            ("Benefit Insurance Company", "This benefit covers inpatient care."),
            ("Network Insurance Company", "Network providers cost you less."),
            ("Benefit Insurance Company", "Benefit levels are set each year."),
        ],
    )
    def test_a_common_word_less_an_ending_is_never_an_insurer(self, given, line):
        data = {"sponsor": None, "insurer": given, "insurer_evidence": line}
        text = f"{line}\n" + "What the plan pays. " * 20
        assert checked_facts(json.dumps(data), clean(text)).insurer_name == ""

    @pytest.mark.parametrize("given", ["Health", "Medical Insurance Company"])
    def test_common_words_alone_are_never_an_insurer(self, given):
        line = "Your medical and health claims are paid here."
        data = {"sponsor": None, "insurer": given, "insurer_evidence": line}
        text = f"{line}\n" + "What the plan pays. " * 20
        assert checked_facts(json.dumps(data), clean(text)).insurer_name == ""

    def test_common_words_that_are_a_catalog_insurer_are_one(self):
        line = "Your claims are paid by Group Health."
        data = {"sponsor": None, "insurer": "Group Health", "insurer_evidence": line}
        text = f"{line}\n" + "What the plan pays. " * 20
        found = checked_facts(
            json.dumps(data), clean(text), frozenset({"group health"})
        )
        assert found.insurer_name == "Group Health"

    def test_a_name_with_no_word_in_its_line_is_dropped(self):
        data = {
            "sponsor": None,
            "insurer": "Mahoney Mutual",
            "insurer_evidence": SHORT_LINE,
        }
        text = self.page("Mahoney Mutual is named here.")
        assert checked_facts(json.dumps(data), clean(text)).insurer_name == ""


class TestThePlanType:
    def test_a_type_its_quoted_line_names_is_taken(self):
        found = facts(plan_type="employer_erisa", plan_type_evidence=TYPE_LINE)
        assert found.plan_category == "employer_erisa"

    @pytest.mark.parametrize(
        "line",
        [
            "This Summary Plan Description explains your benefits.",
            "Contact the Employee Benefits Security Administration.",
        ],
    )
    def test_what_only_an_erisa_plan_has_names_it(self, line):
        text = f"{line}\n" + "What the plan pays. " * 20
        found = facts(text=text, plan_type="employer_erisa", plan_type_evidence=line)
        assert found.plan_category == "employer_erisa"

    @pytest.mark.parametrize(
        "line",
        [
            "This Summary Plan Description describes a governmental plan.",
            "This Summary Plan Description is for a church plan.",
        ],
    )
    def test_a_governmental_or_church_plan_is_not_an_erisa_plan(self, line):
        text = f"{line}\n" + "What the plan pays. " * 20
        found = facts(text=text, plan_type="employer_erisa", plan_type_evidence=line)
        assert found.plan_category == ""

    def test_an_spd_heading_is_not_enough_when_the_document_says_it_is_not_erisa(self):
        line = "Summary Plan Description"
        text = (
            f"{line}\nThis is a governmental plan and is not subject to ERISA.\n"
            + "What the plan pays. " * 20
        )
        found = facts(text=text, plan_type="employer_erisa", plan_type_evidence=line)
        assert found.plan_category == ""

    def test_a_line_that_names_erisa_itself_stands_on_its_own(self):
        text = (
            f"{TYPE_LINE}\nA church plan is exempt from ERISA; this plan is not one.\n"
            + "What the plan pays. " * 20
        )
        found = facts(
            text=text, plan_type="employer_erisa", plan_type_evidence=TYPE_LINE
        )
        assert found.plan_category == "employer_erisa"

    def test_a_line_that_only_names_the_employer_gives_no_type(self):
        line = "Crumpler Cooperative offers this plan to its employees."
        text = f"{line}\n" + "What the plan pays. " * 20
        found = facts(text=text, plan_type="employer_erisa", plan_type_evidence=line)
        assert found.plan_category == ""

    @pytest.mark.parametrize("given", ["ppo", "unknown", "Employer Plan (ERISA)", 3])
    def test_a_type_that_is_not_one_of_our_plan_categories_is_dropped(self, given):
        found = facts(plan_type=given, plan_type_evidence=TYPE_LINE)
        assert found.plan_category == ""

    def test_a_type_its_line_does_not_name_is_dropped(self):
        found = facts(plan_type="medicaid_chip", plan_type_evidence=TYPE_LINE)
        assert found.plan_category == ""

    def test_a_type_whose_line_is_not_in_the_document_is_dropped(self):
        found = facts(
            plan_type="employer_erisa", plan_type_evidence="This plan is an ERISA plan."
        )
        assert found.plan_category == ""

    @pytest.mark.parametrize(
        "kind, kept",
        [("employer_erisa", ""), ("employer_non_erisa", "employer_non_erisa")],
    )
    def test_a_plan_not_subject_to_erisa_is_not_an_erisa_plan(self, kind, kept):
        line = "This plan is a governmental plan and is not subject to ERISA."
        found = facts(PAGE_ONE + line, plan_type=kind, plan_type_evidence=line)
        assert found.plan_category == kept

    @pytest.mark.parametrize(
        "kind, line",
        [
            ("medicare_traditional", "This is a Medicare Advantage plan."),
            ("aca_marketplace", "This individual plan is sold off-exchange."),
            (
                "individual_off_exchange",
                "This individual plan is sold on the Marketplace.",
            ),
            ("employer_erisa", "This is not an ERISA plan."),
            ("medicare_advantage", "This is not a Medicare Advantage plan."),
            ("medicare_traditional", "If you have Medicare, this plan pays secondary."),
            ("medicare_traditional", "This plan is secondary to Medicare."),
            ("medicare_traditional", "This plan is not Original Medicare."),
            ("medicare_traditional", "This is not traditional Medicare."),
        ],
    )
    def test_a_line_that_rules_its_type_out_drops_it(self, kind, line):
        found = facts(PAGE_ONE + line, plan_type=kind, plan_type_evidence=line)
        assert found.plan_category == ""

    @pytest.mark.parametrize(
        "kind, line",
        [
            ("medicare_advantage", "This is a Medicare Advantage plan."),
            ("individual_off_exchange", "This individual plan is sold off-exchange."),
            (
                "aca_marketplace",
                "This plan is sold on the Health Insurance Marketplace.",
            ),
            ("employer_non_erisa", "This is not an ERISA plan."),
            ("medicare_traditional", "Original Medicare Part A and Part B coverage."),
            (
                "medicare_traditional",
                "Original Medicare pays primary for covered services.",
            ),
        ],
    )
    def test_a_line_that_names_its_type_keeps_it(self, kind, line):
        found = facts(PAGE_ONE + line, plan_type=kind, plan_type_evidence=line)
        assert found.plan_category == kind

    def test_every_plan_category_but_unknown_has_the_words_that_name_it(self):
        categories = {key for key, _ in PolicyDocument.PLAN_CATEGORY_CHOICES}
        assert set(_PLAN_TYPE_WORDS) == categories - {"unknown"}

    def test_the_question_offers_every_plan_type(self):
        assert all(kind in ASK for kind in _PLAN_TYPE_WORDS)


class TestEachFactStandsAlone:
    def test_one_fact_that_fails_leaves_the_others(self):
        found = facts(
            insurer="Crumpler Health Mutual",
            insurer_evidence=INSURER_LINE,
            plan_year=2019,
            plan_year_evidence=YEAR_LINE,
            plan_type="employer_erisa",
            plan_type_evidence=TYPE_LINE,
        )
        assert found == PlanFacts("Crumpler Health Mutual", None, "employer_erisa")

    def test_an_answer_that_is_not_json_has_no_facts(self):
        assert checked_facts("The insurer is Crumpler Health Mutual.", PAGE_ONE) == (
            PlanFacts()
        )

    def test_an_answer_with_no_facts_has_none(self):
        assert facts() == PlanFacts()


FILLER = "Covered services and what the plan pays for them. "


class TestWhatTheModelReadsOfAMidLengthDocument:
    """A 21,000 character benefit summary once named its insurer past the
    head, and the model read 9,000 characters of it with room to spare."""

    def summary(self, line, at=12_000, length=21_000):
        body = FILLER * (length // len(FILLER) + 1)
        return body[:at] + f"\n{line}\n" + body[at:length]

    def test_a_line_that_names_the_insurer_past_the_head_is_read(self):
        text = self.summary("This plan is underwritten by Crumpler Health Mutual.")
        assert "Crumpler Health Mutual" in excerpt(text)

    def test_room_left_over_reads_on_from_the_head(self):
        text = self.summary("Crumpler Health Mutual Gold PPO", at=8_000)
        assert "Crumpler Health Mutual" in excerpt(text)

    def test_it_reads_as_much_as_its_budget_allows(self):
        text = self.summary("nothing to see")
        assert MAX_EXCERPT_CHARS - 100 < len(excerpt(text)) <= MAX_EXCERPT_CHARS + 100

    def test_party_words_come_before_insurer_words(self):
        sponsors = "\n".join(
            f"Plan Sponsor: Crumpler Cooperative {n}. " + FILLER * 30 for n in range(12)
        )
        text = (
            FILLER * 130
            + sponsors
            + "\nUnderwritten by Mahoney Mutual.\n"
            + FILLER * 80
        )
        read = excerpt(text)
        assert "Plan Sponsor" in read and "Mahoney Mutual" not in read


class TestTheSecondLookAtAMidLengthDocument:
    def test_a_party_word_just_before_the_tail_does_not_break_it(self):
        # Its passage joins the tail in the first excerpt, so no span follows.
        body = FILLER * 420
        text = (
            body[:17_500]
            + "\nPlan Sponsor: Crumpler Cooperative\n"
            + body[17_500:21_000]
        )
        assert "Plan Sponsor" in excerpt(text)
        assert second_excerpt(text) == ""


class TestTheSecondLook:
    def test_it_reads_the_plan_information_the_first_excerpt_left_out(self):
        text = long_spd(generic_blocks=5)
        assert "Plan Sponsor: Crumpler Cooperative" not in excerpt(text)
        assert "Plan Sponsor: Crumpler Cooperative" in second_excerpt(text)

    def test_the_sponsors_own_words_come_before_other_party_words(self):
        # In document order the general passages before it would fill the
        # budget first.
        text = long_spd(generic_blocks=40)
        assert "Plan Sponsor: Crumpler Cooperative" in second_excerpt(text)

    def test_it_reads_nothing_the_first_excerpt_read(self):
        assert "Summary Plan Description" not in second_excerpt(long_spd())

    def test_it_stays_within_its_budget(self):
        more = second_excerpt(long_spd(generic_blocks=40))
        assert 0 < len(more) <= SECOND_EXCERPT_CHARS + 50

    def test_a_document_the_first_excerpt_reads_whole_has_none(self):
        text = PAGE_ONE * 5
        assert len(text) <= MAX_EXCERPT_CHARS
        assert second_excerpt(text) == ""

    def test_a_long_document_with_no_party_words_left_out_has_none(self):
        text = "Plan Sponsor: Crumpler Cooperative\n" + (
            "Covered services and what it pays. " * 1000
        )
        assert second_excerpt(text) == ""
