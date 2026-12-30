"""A shared file whose own text gives its reader the statement of ERISA
rights is read as an employer plan under ERISA.

A plan under ERISA must put that statement in its summary plan description,
so a file that carries it for its own plan says what the plan is. Long plan
booklets state it most clearly and also carry the most boilerplate, so the
wide words that stop a guess ("a governmental entity") do not stop this
reading. What does: a doubt beside the statement about whether ERISA applies
(an insurer's "if your plan is subject to ERISA"), or words anywhere that
say the plan is not under ERISA. It fills only a plan type nobody gave, or a
guessed one, is marked as the file's own words, and needs no company.
link_plan_sponsors counts the stored rows it would read on a line of its
own.
"""

import contextlib
from io import StringIO
from unittest.mock import AsyncMock, patch

from asgiref.sync import async_to_sync
from django.core.management import call_command
from django.db import OperationalError
from django.test import SimpleTestCase, TestCase

from fighthealthinsurance import plan_documents_processing as processing
from fighthealthinsurance.models import PolicyDocument
from fighthealthinsurance.plan_coverage_kind import coverage_kind
from fighthealthinsurance.plan_documents_processing import (
    afill_plan_facts,
    alink_company,
    aretry_company_lookups,
    label_kind,
    may_read_erisa,
    read_erisa_rights,
)
from fighthealthinsurance.plan_erisa_rights import (
    DOUBT_BEFORE,
    SAME_STATEMENT,
    states_erisa_rights,
)
from fighthealthinsurance.plan_sponsor_reader import PlanFacts
from tests.parallel import (
    test_a_named_employer_with_no_plan_type_is_guessed_erisa as guess_tests,
)
from tests.parallel.test_a_named_employer_with_no_plan_type_is_guessed_erisa import (
    BODY,
    FEDERAL,
    GUESS,
    company,
    guessed,
    named,
    plan_type,
    read_as,
    reading,
    shared_row,
)
from tests.parallel.test_shared_files_that_are_not_plans_through_work import (
    read_through,
    received_row,
)

STATED = ("employer_erisa", "stated")
NOT_READ = ("unknown", "")
COVER = "Summary Plan Description\nPlan Sponsor: Crumpler Cooperative\n"
# The model statement, wrapped mid-sentence as a PDF's text is.
STATEMENT = (
    "Statement of ERISA Rights\n"
    "As a participant in the Crumpler Cooperative Health Plan you are entitled to "
    "certain rights and\nprotections under the Employee Retirement Income "
    "Security\nAct of 1974 (ERISA). ERISA provides that all plan participants "
    "shall be entitled to:\nReceive Information About Your Plan and Benefits\n"
)
IF_UNDER_ERISA = "If your group's plan is subject to ERISA, the following applies."
# Pages of a booklet: further than a doubt is read from the statement.
PAGES = BODY * 2
# A full line of a paragraph, which a PDF's text breaks mid-sentence.
LINE = "The plan pays for covered services after the deductible, as the schedule shows, and "


def booklet(elsewhere="", beside="", statement=STATEMENT, after=""):
    """A plan booklet with ``statement`` in it: ``beside`` right before it,
    ``after`` right after it, and ``elsewhere`` pages away."""
    assert len(PAGES) > DOUBT_BEFORE
    return (
        COVER + elsewhere + "\n" + PAGES + beside + "\n" + statement + after + "\n"
    ) + PAGES


def read(doc):
    read_erisa_rights(doc.pk, doc.cleaned_text)
    return plan_type(doc)


def unreadable():
    """The row's own words on ERISA can't be read: the database is gone."""
    return patch.object(
        processing, "read_erisa_rights", side_effect=OperationalError("gone")
    )


def staff_save(doc, *changed):
    """The plan type after staff save ``changed`` fields in the admin. By
    its module, so the guess's own test class is not collected here too."""
    return guess_tests.StaffChangingTheCompanyDropsTheGuessTest.save(
        None, doc, *changed
    )


class AStatementOfErisaRightsIsReadTest(TestCase):
    def test_a_file_with_the_statement_is_read_as_an_erisa_plan(self):
        self.assertEqual(read(shared_row(booklet())), STATED)

    def test_it_needs_no_company_on_the_row(self):
        doc = shared_row(booklet())
        self.assertIsNone(doc.plan_sponsor_id)
        self.assertEqual(read(doc), STATED)

    def test_a_company_with_a_public_name_does_not_stop_it(self):
        doc = named(booklet(), name="City of Fraser")
        self.assertEqual(read(doc), STATED)

    def test_im_not_sure_from_the_person_is_read(self):
        self.assertEqual(read(shared_row(booklet(), plan_category="unknown")), STATED)

    def test_boilerplate_about_public_bodies_does_not_stop_it(self):
        for words in (
            "Benefits paid by a governmental entity are not covered.",
            "Coverage under a governmental plan or a church plan is secondary.",
            "Care a public entity or a state agency must provide is not covered.",
            "This applies to any government employer plan you also have.",
            "See the Federal Employees Health Benefits rules.",
        ):
            with self.subTest(words):
                doc = named(booklet(elsewhere=words))
                # The same words stop a guess.
                self.assertEqual(guessed(doc), NOT_READ)
                self.assertEqual(read(doc), STATED)

    def test_a_row_it_reads_is_still_a_plan_through_work(self):
        doc = shared_row(booklet())
        read(doc)
        self.assertTrue(
            PolicyDocument.through_work(
                doc.document_type, doc.plan_category, doc.plan_category_source
            )
        )

    def test_a_reading_of_the_file_reads_it(self):
        doc = read_through(received_row(), booklet())
        self.assertEqual((doc.plan_category, doc.plan_category_source), STATED)

    def test_a_row_that_is_not_ready_is_not_read(self):
        doc = shared_row(
            booklet(), processing_status=PolicyDocument.PROCESSING_RECEIVED
        )
        self.assertEqual(read(doc), NOT_READ)


class TheStatementInItsOwnWordsTest(SimpleTestCase):
    def test_the_statement_however_a_plan_words_it(self):
        for statement in (
            "As a participant in the Plan, you have certain rights and protections "
            "under ERISA.",
            "Participants in the Mahoney Works Welfare Plan are entitled to certain "
            "rights and protections under the Employee Retirement Income Security "
            "Act of 1974, as amended (ERISA).",
            "You are entitled to certain rights and protections under Title I of "
            "ERISA.",
            "You are entitled to certain rights and protections provided by ERISA.",
            "The Employee Retirement Income Security Act of 1974 (ERISA) provides "
            "that all plan participants shall be entitled to the following.",
            "ERISA provides that all participants are entitled to:",
            # Both of the model's sentences as one.
            "As a participant in the Plan you are entitled to certain rights and "
            "protections under ERISA, which provides that all Plan participants "
            "shall be entitled to:\nReceive Information About Your Plan and Benefits",
            "ERISA provides that all plan participants shall be entitled to "
            "receive information about their plan and benefits.",
        ):
            with self.subTest(statement):
                self.assertTrue(states_erisa_rights(booklet(statement=statement)))

    def test_a_heading_alone_is_not_the_statement(self):
        for heading in (
            "Statement of ERISA Rights",
            "Your Rights Under ERISA",
            "Statement of ERISA Rights ........ 87",
        ):
            with self.subTest(heading):
                self.assertFalse(states_erisa_rights(booklet(statement=heading)))

    def test_a_mention_of_erisa_is_not_the_statement(self):
        for words in (
            "If your plan is governed by ERISA you may bring a civil action under "
            "section 502(a).",
            "You have the right to bring a civil action under section 502(a) of "
            "ERISA.",
            "For information about your rights under ERISA, contact the Employee "
            "Benefits Security Administration.",
            "As a participant you have rights under the Employee Retirement Income "
            "Security Act of 1974 (ERISA).",
            "For information about certain rights and protections under ERISA, "
            "contact the plan administrator.",
            "This summary plan description is required by ERISA.",
        ):
            with self.subTest(words):
                self.assertFalse(states_erisa_rights(booklet(statement=words)))

    def test_a_statement_its_own_sentence_hedges_is_not_one(self):
        for statement in (
            "You are not entitled to certain rights and protections under ERISA.",
            "If eligible, you are entitled to certain rights and protections under "
            "ERISA.",
            "If your coverage is through an employer, you are entitled to certain "
            "rights and protections under ERISA.",
            "As a participant you may be entitled to certain rights and protections "
            "under ERISA.",
            # A hedge in the first sentence is on the second too.
            "You may be entitled to certain rights and protections under ERISA. "
            "ERISA provides that all plan participants shall be entitled to:",
            # A condition on a short line of its own, over the statement.
            "If your employer participates,\nAs a participant in the Plan, you are "
            "entitled to certain rights and protections under ERISA.",
            "(If eligible)\nAs a participant in the Plan, you are entitled to "
            "certain rights and protections under ERISA.",
        ):
            with self.subTest(statement):
                self.assertFalse(states_erisa_rights(booklet(statement=statement)))

    def test_a_condition_after_the_statement_in_its_sentence_hedges_it(self):
        entitled = "You are entitled to certain rights and protections under ERISA"
        for after in (
            " if eligible.",
            " if it applies to your plan.",
            " unless your employer is a church.",
            ", which may not apply to you.",
            " when your coverage is through a private employer.",
            # A condition on the person, not on the plan, leaves it unread
            # too: empty is better than wrong.
            " if you are a participant in the Plan.",
            # In the second sentence, and so on the first too.
            ". ERISA provides that all plan participants shall be entitled to "
            "the following if eligible:",
            # After a citation, whose full stops end no sentence.
            " (29 U.S.C. 1001 et seq.), if applicable.",
            " (29 U.S.C. 1003(b)), unless your employer is a church.",
            " [29 U.S.C. 1001], if eligible.",
        ):
            with self.subTest(after):
                hedged = booklet(statement=entitled + after)
                self.assertFalse(states_erisa_rights(hedged))

    def test_a_condition_on_a_short_line_of_its_own_under_it_hedges_it(self):
        for statement in (
            "You are entitled to certain rights and\nprotections under ERISA\n"
            "IF ELIGIBLE.",
            "You have certain rights and protections under ERISA\nUnless your "
            "employer is a church.",
            "You are entitled to certain rights and\nprotections under ERISA "
            "(29 U.S.C. 1001)\nIF ELIGIBLE.",
            "You are entitled to certain rights and\nprotections under ERISA "
            "(29 U.S.C. 1001 et seq.)\nIF ELIGIBLE.",
            "You are entitled to certain rights and\nprotections under ERISA\u00b9\n"
            "IF ELIGIBLE.",
            # A decimal is no full stop under a footnote mark.
            "You are entitled to certain rights and protections under ERISA "
            "1.5 If eligible.",
        ):
            with self.subTest(statement):
                self.assertFalse(states_erisa_rights(booklet(statement=statement)))

    def test_the_line_under_it_hedges_it_only_by_how_it_opens(self):
        entitled = "You are entitled to certain rights and\nprotections under ERISA"
        for under in (
            # A heading under the statement's full stop.
            ".\nIf You Have Questions\nContact the plan administrator.",
            # Another sentence, with its own condition later in it.
            "\nContact the plan administrator if you have questions.",
            # The same heading under a footnote mark on the full stop.
            ".\u00b9\nIf You Have Questions\nContact the plan administrator.",
            ".1\nIf You Have Questions\nContact the plan administrator.",
            '."\nIf You Have Questions\nContact the plan administrator.',
            # The same on one long line, where no line break is kept.
            " as described in this summary plan description.\u00b9\n"
            "If You Have Questions\nContact the plan administrator.",
            " as described in this summary plan description.1\n"
            "If You Have Questions\nContact the plan administrator.",
            # A long line is a new sentence, not a condition on its own line.
            "\nIf you have questions about your plan, contact the plan "
            "administrator at the address shown in this booklet.",
        ):
            with self.subTest(under):
                stated = booklet(statement=entitled + under)
                self.assertTrue(states_erisa_rights(stated))

    def test_what_the_next_sentence_says_does_not_hedge_it(self):
        for after in (
            "You may also have other rights under state law.",
            "If you have questions, contact the plan administrator.",
            "Benefits are not paid for services the plan does not cover.",
        ):
            with self.subTest(after):
                self.assertTrue(states_erisa_rights(booklet(after=after)))

    def test_nor_does_it_after_a_citation_or_a_bracket_left_open(self):
        entitled = "You are entitled to certain rights and protections under ERISA"
        for after in (
            " (29 U.S.C. 1001 et seq.). You may also have other rights.",
            " (see the Act. You may also have other rights under state law.",
            " [29 U.S.C. 1001]. You may also have other rights.",
            " [see the Act. You may also have other rights under state law.",
        ):
            with self.subTest(after):
                stated = booklet(statement=entitled + after)
                self.assertTrue(states_erisa_rights(stated))

    def test_a_heading_two_lines_over_the_statement_does_not_hedge_it(self):
        over = "\nWhat if I need help"
        self.assertTrue(states_erisa_rights(booklet(beside=over)))

    def test_no_text_is_no_statement(self):
        self.assertFalse(states_erisa_rights(""))


class ADoubtBesideTheStatementLeavesItUnreadTest(SimpleTestCase):
    def test_an_insurers_if_before_the_statement(self):
        for doubt in (
            IF_UNDER_ERISA,
            "The following applies only if your employer's plan is governed by the "
            "Employee Retirement\nIncome Security Act of 1974 (ERISA).",
            "This section applies if ERISA applies to your plan.",
            "Read this if yours is an ERISA plan.",
            "Your plan may be subject to ERISA.",
            "Your plan may or may not be an ERISA plan.",
            "For plans subject to ERISA:",
            "Not all plans are subject to ERISA.",
            "ERISA plans only.",
            "For ERISA group health plans:",
            "Whether your coverage is governed by ERISA depends on your employer.",
            "This applies to members whose plan is subject to ERISA.",
            "This applies to coverage that is subject to ERISA.",
            "To the extent your plan is governed by ERISA, the following applies.",
            "ERISA may apply to your plan.",
            "ERISA may not apply to your plan.",
            "If your employer's plan is an employee welfare benefit plan, the "
            "following applies.",
            "If you are covered under an employer group plan, the following ERISA "
            "rights apply.",
        ):
            with self.subTest(doubt):
                self.assertFalse(states_erisa_rights(booklet(beside=doubt)))

    def test_what_a_plan_under_erisa_says_before_its_statement_is_no_doubt(self):
        for words in (
            "If your appeal is denied, you have the right to bring a civil action "
            "under Section 502(a) of ERISA.",
            "Type of Plan: Employee welfare benefit plan. The Plan is governed by "
            "ERISA.",
        ):
            with self.subTest(words):
                self.assertTrue(states_erisa_rights(booklet(beside=words)))

    def test_a_governmental_plan_named_as_an_example_after_a_comma_is_not_erisa(self):
        for words in (
            "ERISA does not apply to governmental plans, such as this Plan.",
            "ERISA does not apply to governmental plans, including this Plan.",
        ):
            with self.subTest(words):
                self.assertFalse(states_erisa_rights(booklet(beside=words)))

    def test_a_doubt_that_opens_the_section_with_plan_details_between(self):
        details = "Plan number 501, and the plan year ends December 31. " * 28
        self.assertLess(len(details) + 200, DOUBT_BEFORE)
        doubted = booklet(beside=IF_UNDER_ERISA + " " + details)
        self.assertFalse(states_erisa_rights(doubted))

    def test_a_doubt_before_the_statement_is_before_both_its_sentences(self):
        first, second = STATEMENT.split(" ERISA provides")
        # Near enough for the first sentence, too far for the second alone.
        details = "Plan details follow here, with the plan year. " * 38
        between = " More about the plan, as the schedule shows, here" * 10 + "."
        self.assertLess(len(details) + 200, DOUBT_BEFORE)
        self.assertLess(len(between), SAME_STATEMENT)
        self.assertGreater(len(details) + len(between) + 200, DOUBT_BEFORE)
        statement = first + between + " ERISA provides" + second
        doubted = booklet(beside=IF_UNDER_ERISA + " " + details, statement=statement)
        self.assertFalse(states_erisa_rights(doubted))

    def test_a_doubt_under_the_heading_or_over_it(self):
        for heading in (
            "Statement of ERISA Rights (if applicable)\n",
            "(If applicable)\nStatement of ERISA Rights\n",
        ):
            with self.subTest(heading):
                statement = STATEMENT.replace("Statement of ERISA Rights\n", heading)
                self.assertFalse(states_erisa_rights(booklet(statement=statement)))

    def test_a_doubt_right_after_the_statement(self):
        after = "This statement applies only if your plan is covered by ERISA."
        self.assertFalse(states_erisa_rights(booklet(after=after)))

    def test_a_statement_about_erisa_plans_in_general(self):
        statement = (
            "As a participant in an ERISA plan you are entitled to certain rights "
            "and protections under ERISA."
        )
        self.assertFalse(states_erisa_rights(booklet(statement=statement)))

    def test_a_doubt_pages_away_says_nothing_about_the_statement(self):
        for doubt in (
            IF_UNDER_ERISA,
            "If your plan is governed by ERISA you may bring a civil action under "
            "section 502(a).",
        ):
            with self.subTest(doubt):
                self.assertTrue(states_erisa_rights(booklet(elsewhere=doubt)))

    def test_one_plain_statement_is_enough_beside_a_doubted_one(self):
        # An employer's own pages, then its insurer's booklet for any employer.
        text = booklet() + booklet(beside=IF_UNDER_ERISA)
        self.assertTrue(states_erisa_rights(text))


class WordsThatSayThePlanIsNotUnderErisaWinTest(SimpleTestCase):
    def test_a_plan_that_says_it_is_not_under_erisa(self):
        for words in (
            "This plan is a governmental plan and is not subject to ERISA.",
            "This plan is not subject to ERISA.",
            "This plan isn’t governed by ERISA.",
            "This is a governmental plan.",
            "This is a governmental health plan.",
            "The Fraser County Employee Health Plan is a self-funded governmental "
            "plan.",
            "The Plan is a church plan.",
            "As a governmental plan, the Plan has made other choices.",
            "The Plan is a self-funded non-federal governmental plan.",
            "A non-ERISA plan.",
            "ERISA does not apply to this plan.",
            "ERISA doesn't apply to this plan.",
            "The Employee Retirement Income Security Act of 1974 (ERISA) does not "
            "apply to this plan.",
            "This plan is exempt from the Employee Retirement Income Security Act "
            "of 1974.",
            "This plan is exempt from most provisions of ERISA.",
            "The Plan is an ERISA-exempt church plan.",
            "This plan is not an ERISA plan.",
            "This plan is not an employee welfare benefit plan subject to ERISA.",
            "The Plan is not intended to be subject to ERISA.",
            "This plan is not subject to regulation under ERISA.",
            "This plan does not fall under ERISA.",
            "The Plan is a “church plan” within the meaning of ERISA section 3(33).",
            "Because the Plan is a governmental plan, some rules differ.",
            "The County's health plans are governmental plans and are not subject "
            "to ERISA.",
            "These plans are governmental plans.",
            "The plans are not subject to ERISA.",
            "ERISA does not apply to the Plans.",
            "Plan type: Non-ERISA",
            "This plan is not an employee benefit plan within the meaning of ERISA.",
            "This arrangement is not an employee welfare benefit plan as defined in "
            "ERISA.",
            "This plan is not a plan under ERISA.",
            "The Plan is not an employee welfare benefit plan as that term is "
            "defined in ERISA.",
            "The Plan is excluded from coverage under ERISA.",
            "This plan is not ERISA-covered.",
            "The Fraser County Employee Benefit Health and Welfare Plan is a "
            "governmental plan.",
        ):
            with self.subTest(words):
                self.assertFalse(states_erisa_rights(booklet(elsewhere=words)))

    def test_a_plan_named_with_its_defined_term(self):
        for words in (
            'The Fraser County Employee Health Plan (the "Plan") is a governmental '
            "plan.",
            "The Fraser County Employee Health Plan (“Plan”) is a self-funded "
            "governmental plan.",
            'The Diocese of Fraser Health Plan (the "Plan") is a church plan.',
            'The "Plan" is a governmental plan.',
            "The “Plan” is a church plan.",
        ):
            with self.subTest(words):
                self.assertFalse(states_erisa_rights(booklet(elsewhere=words)))

    def test_another_plan_named_with_its_defined_term_is_not_this_one(self):
        for words in (
            'Benefits are reduced when the other plan (the "Primary Plan") is a '
            "governmental plan.",
            'Coverage under another "plan" is a governmental plan matter.',
            "Benefits are reduced because the other “plan” is a governmental plan.",
            'The Fraser Works Health Plan (the "Plan") is not a governmental plan.',
        ):
            with self.subTest(words):
                self.assertTrue(states_erisa_rights(booklet(elsewhere=words)))

    def test_a_plan_called_governmental_or_church_later_in_its_sentence(self):
        for words in (
            "The Plan is intended to be a church plan within the meaning of "
            "section 3(33).",
            "The Plan is maintained by a governmental employer and is therefore a "
            "governmental plan.",
            "The Plan, a governmental plan, is administered by the State.",
            "The Plan is established and maintained by a church and is a church "
            "plan.",
            "The Plan, which is a group health plan sponsored by the City, is a "
            "governmental plan.",
            "The Plan and the Dental Plan are governmental plans.",
            "If the Plan is amended, the Plan is a governmental plan.",
        ):
            with self.subTest(words):
                self.assertFalse(states_erisa_rights(booklet(elsewhere=words)))

    def test_an_employer_that_takes_its_plan_out_of_erisa(self):
        for words in (
            "The plan sponsor has elected to exempt the Plan from ERISA.",
            "The County has elected to be exempt from ERISA.",
            "The employer has opted out of ERISA.",
            "The City opted the Plan out of ERISA.",
            "The Plan has not elected to be covered by ERISA.",
            "The church has elected not to be subject to ERISA.",
        ):
            with self.subTest(words):
                self.assertFalse(states_erisa_rights(booklet(elsewhere=words)))

    def test_not_a_governmental_or_church_plan_the_plan_is_not_called(self):
        for words in (
            "The Plan is not a governmental plan or a church plan.",
            "Unlike a governmental plan, this Plan is subject to ERISA.",
            "Medicaid is a governmental plan, such as a state program.",
            "If you are also covered by another plan that is a governmental plan, "
            "this Plan pays first.",
            "Governmental plans and church plans are not subject to ERISA.",
            "This Plan is subject to ERISA and is not exempt from ERISA.",
            "This Plan pays after a governmental plan.",
            "Benefits under this Plan will be coordinated with a governmental plan.",
            "The Plan, unlike a governmental plan, is subject to ERISA.",
            "The Plan does not coordinate with any coverage that is a governmental "
            "plan.",
            "This Plan pays second when the other coverage is a governmental plan.",
            "The Plan, if it is a church plan, follows other rules.",
            "The Plan isn't a church plan.",
            "The plan sponsor is not a church and the Plan is not a church plan.",
            "The Plan has not opted out of ERISA.",
            "The employer does not exempt the Plan from ERISA.",
        ):
            with self.subTest(words):
                self.assertTrue(states_erisa_rights(booklet(elsewhere=words)))

    def test_a_clause_that_names_the_plan_is_about_the_plan(self):
        for words in (
            "If you are a retiree, note that this plan is not subject to ERISA.",
            "This plan is offered with an HSA and is not subject to ERISA.",
            "This plan, which includes a Health Savings Account, is a governmental "
            "plan not subject to ERISA.",
            "Unlike most employer plans this plan is not subject to ERISA.",
            "This plan is not subject to ERISA like other plans.",
            "This is a governmental plan for employers in the pool.",
            "Plans sponsored by the County are not subject to ERISA.",
            # Not a condition on what the plan is.
            "When you enroll in this plan you should understand that it is not "
            "subject to ERISA.",
            "When enrolling remember that this plan is not subject to ERISA.",
            "If enrolling remember that this plan is not subject to ERISA.",
            "If you enroll through your employer during the open enrollment period "
            "it is not subject to ERISA.",
            "Regardless of whether ERISA applies to other benefits, this plan is "
            "not subject to ERISA.",
            "Regardless of whether ERISA applies to other benefits, this plan is "
            "a governmental plan.",
        ):
            with self.subTest(words):
                self.assertFalse(states_erisa_rights(booklet(elsewhere=words)))

    def test_not_what_is_said_of_what_would_be_or_of_plans_in_general(self):
        for words in (
            "If your plan is not subject to ERISA, state law may give you more.",
            "If this plan is a governmental plan, other rules apply.",
            "If your plan is a governmental plan, it is not subject to ERISA.",
            "If your plan is a church plan, ERISA does not apply.",
            "Whether a plan is exempt from ERISA depends on its sponsor.",
            "If the plan under which you are covered is not subject to ERISA, state "
            "law applies.",
            "Plans that are not subject to ERISA follow state law.",
            "ERISA does not apply to governmental plans.",
            "For non-ERISA plans, the state's external review applies.",
        ):
            with self.subTest(words):
                self.assertTrue(states_erisa_rights(booklet(elsewhere=words)))

    def test_not_what_is_said_of_a_savings_or_spending_account(self):
        for words in (
            "The Health Savings Account is not subject to ERISA.",
            "Your HSA is not an ERISA plan.",
            "The Plan's HSA is not subject to ERISA.",
            "ERISA does not apply to your Health Savings Account.",
            "The Dependent Care FSA is not governed by ERISA.",
        ):
            with self.subTest(words):
                self.assertTrue(states_erisa_rights(booklet(elsewhere=words)))

    def test_not_words_that_say_what_the_plan_is_not_or_name_another_plan(self):
        for words in (
            "This plan is neither a governmental plan nor a church plan.",
            "The Plan is not exempt from ERISA.",
            "The plan is not insured and is governed by ERISA.",
            "The Plan is self-funded and is not subject to state insurance laws "
            "because ERISA preempts them.",
            "Other coverage, such as a governmental plan, is counted first.",
            "If the other plan is a governmental plan, it pays first.",
            "Benefits are reduced when the other plan is a governmental plan.",
            "Benefits are reduced because the other plan is a governmental plan.",
            "Self-funded non-federal governmental plans may opt out of some rules.",
        ):
            with self.subTest(words):
                self.assertTrue(states_erisa_rights(booklet(elsewhere=words)))

    def test_a_reason_after_the_words_is_not_what_they_are_said_of(self):
        for words in (
            "ERISA does not apply because governmental plans are exempt.",
            "ERISA does not apply (governmental plans are exempt).",
            "ERISA does not apply since church plans are exempt from it.",
            "It is not subject to ERISA as governmental plans are exempt.",
            "ERISA does not apply because it is paired with a Health Savings "
            "Account.",
            "ERISA does not apply - governmental plans are exempt.",
            # The plan itself, named after plans in general.
            "ERISA does not apply to governmental plans such as this plan.",
            "ERISA does not apply to governmental plans like this one.",
            "ERISA does not apply to governmental plans, like this one.",
            "ERISA does not apply to church plans such as ours.",
            "Church plans such as ours are not subject to ERISA.",
        ):
            with self.subTest(words):
                self.assertFalse(states_erisa_rights(booklet(elsewhere=words)))

    def test_what_the_words_are_said_of_is_still_read_after_them(self):
        for words in (
            "ERISA does not apply to governmental plans or church plans.",
            "ERISA does not apply for governmental plans.",
            "ERISA does not apply to church plans because they are exempt.",
            # An example of what they are said of, not a reason.
            "ERISA does not apply to accounts such as Health Savings Accounts.",
            "ERISA does not apply to benefits such as your Health Savings "
            "Account.",
            "ERISA does not apply to governmental plans such as Medicaid.",
            "ERISA does not apply to governmental plans, like Medicaid.",
            "Governmental plans such as Medicaid are not subject to ERISA.",
            # A condition before the words: what would be, with its reason.
            "If your plan is a governmental plan, ERISA does not apply because "
            "governmental plans are exempt.",
        ):
            with self.subTest(words):
                self.assertTrue(states_erisa_rights(booklet(elsewhere=words)))

    def test_words_in_or_after_a_citation_undo_none_of_it(self):
        # Even where the same words with no citation are of plans in general.
        for words in (
            "ERISA does not apply (see 29 U.S.C. 1003(b)) to this plan.",
            "This plan is not subject to ERISA (see 29 U.S.C. 1003(b)), as a "
            "governmental plan.",
            "ERISA does not apply (see 29 U.S.C. 1003(b) for exempt plans).",
            "ERISA does not apply (see 29 U.S.C. 1003(b)) to governmental plans.",
            "ERISA does not apply (see 29 U.S.C. 1003(b)) to your Health Savings "
            "Account.",
        ):
            with self.subTest(words):
                self.assertFalse(states_erisa_rights(booklet(elsewhere=words)))

    def test_a_heading_is_not_part_of_the_sentence_under_it(self):
        under_an_if = "What if I lose coverage\nThis plan is not subject to ERISA."
        self.assertFalse(states_erisa_rights(booklet(elsewhere=under_an_if)))
        under_a_plan = "Plan Information\nThe HSA is not subject to ERISA."
        self.assertTrue(states_erisa_rights(booklet(elsewhere=under_a_plan)))

    def test_a_sentence_wrapped_onto_the_next_line_is_one_sentence(self):
        for words, stated in (
            (LINE + "the Health Savings\nAccount is not subject to ERISA.", True),
            (LINE + "if your plan is not\nsubject to ERISA, state law applies.", True),
            (
                LINE + "this plan is not subject to the Employee Retirement Income "
                "Security\nAct of 1974.",
                False,
            ),
        ):
            with self.subTest(words):
                self.assertEqual(states_erisa_rights(booklet(elsewhere=words)), stated)

    def test_a_plan_called_governmental_in_a_sentence_on_a_columns_short_lines(self):
        for words in (
            "The Plan is maintained by the\nCity of Fraser and is a governmental plan.",
            "The Plan is sponsored by the\nDiocese of Fraser and is a church plan.",
            "The Plan is sponsored and maintained by the Fraser\nCounty Board of "
            "Commissioners and is therefore a\ngovernmental plan.",
        ):
            with self.subTest(words):
                self.assertFalse(states_erisa_rights(booklet(elsewhere=words)))

    def test_a_heading_that_ends_with_the_plan_is_not_in_the_sentence_under_it(self):
        under = "About the Plan\nMedicaid is a governmental plan."
        self.assertTrue(states_erisa_rights(booklet(elsewhere=under)))

    def test_a_heading_that_goes_on_after_the_plan_leaves_the_file_unread(self):
        # It reads like a sentence wrapped there: empty is better than wrong.
        under = "How the Plan Works\nMedicare is a governmental plan."
        self.assertFalse(states_erisa_rights(booklet(elsewhere=under)))


class OtherKindsOfFileAreLeftAloneTest(TestCase):
    def test_a_drug_list_is_never_read(self):
        doc = shared_row(booklet(), document_type="formulary")
        self.assertEqual(read(doc), NOT_READ)
        titled = "2026 Formulary\nPlan Sponsor: Crumpler Cooperative\n" + booklet()
        self.assertEqual(read(shared_row(titled)), NOT_READ)

    def test_a_medicare_plan_on_its_first_page_is_never_read(self):
        text = "Evidence of Coverage\nGroup Medicare Advantage PPO\n" + booklet()
        self.assertEqual(read(shared_row(text)), NOT_READ)

    def test_a_federal_brochure_is_never_read(self):
        self.assertEqual(read(shared_row(FEDERAL + STATEMENT)), NOT_READ)


class ItFillsOnlyAPlanTypeNobodyGaveTest(TestCase):
    def kept(self, category, source):
        doc = shared_row(booklet(), plan_category=category, plan_category_source=source)
        self.assertEqual(read(doc), (category, source))

    def test_one_the_person_gave_is_kept(self):
        self.kept("aca_marketplace", "")
        self.kept("employer_non_erisa", "")

    def test_one_staff_set_is_kept(self):
        self.kept("employer_non_erisa", "staff")

    def test_one_staff_cleared_stays_empty(self):
        self.kept("unknown", "staff")

    def test_one_our_model_read_is_kept(self):
        self.kept("employer_non_erisa", "model")

    def test_one_the_first_page_gave_is_kept(self):
        self.kept("medicare_advantage", "rules")

    def test_a_guess_is_replaced_and_marked_as_the_files_own_words(self):
        doc = named(booklet())
        self.assertEqual(guessed(doc), GUESS)
        self.assertEqual(read(doc), STATED)

    def test_a_second_reading_changes_nothing(self):
        doc = shared_row(booklet())
        read(doc)
        self.assertFalse(read_erisa_rights(doc.pk, doc.cleaned_text))
        self.assertEqual(plan_type(doc), STATED)

    def test_a_plan_type_given_while_the_file_was_judged_is_kept(self):
        doc = shared_row(
            booklet(), plan_category="employer_non_erisa", plan_category_source="staff"
        )
        # As if staff set it after the row was read and before it was marked.
        with patch(
            "fighthealthinsurance.plan_documents_processing.may_read_erisa",
            return_value=True,
        ):
            self.assertFalse(read_erisa_rights(doc.pk, doc.cleaned_text))
        self.assertEqual(plan_type(doc), ("employer_non_erisa", "staff"))


class WhatItReadStaysTest(TestCase):
    def setUp(self):
        self.doc = named(booklet())
        read(self.doc)

    def test_our_models_plan_type_does_not_replace_it(self):
        async_to_sync(afill_plan_facts)(
            self.doc.pk, PlanFacts(plan_category="employer_non_erisa")
        )
        self.assertEqual(plan_type(self.doc), STATED)

    def test_a_later_reading_of_the_company_leaves_it(self):
        found = reading(plan_category="employer_non_erisa")
        self.assertEqual(read_as(self.doc, found), STATED)

    def test_no_guess_is_made_over_it(self):
        self.assertEqual(guessed(self.doc), STATED)

    def test_the_first_pages_rules_leave_it(self):
        label_kind(self.doc.pk, coverage_kind(FEDERAL))
        self.assertEqual(plan_type(self.doc), STATED)

    def test_it_does_not_go_with_a_company_staff_change(self):
        # Unlike a guess, it never came from the company.
        self.doc.refresh_from_db()
        self.doc.plan_sponsor = company("Fraser Works")
        self.assertEqual(staff_save(self.doc, "plan_sponsor"), STATED)

    def test_a_plan_type_staff_set_is_theirs(self):
        self.doc.refresh_from_db()
        self.doc.plan_category = "employer_non_erisa"
        self.assertEqual(
            staff_save(self.doc, "plan_category"), ("employer_non_erisa", "staff")
        )


class TheFilesOwnWordsComeBeforeOurModelTest(TestCase):
    """Every look at a row's company (alink_company) reads its own words on
    ERISA first, when a file is shared and in the hourly sweep. When they
    could not be read, no model is asked in that look, so our model's plan
    type never fills first, and the next look reads them first."""

    NOT_ERISA = dict(plan_category="employer_non_erisa")

    def setUp(self):
        self.doc = shared_row(booklet())

    def look(self, found, reads=True):
        """One look at the row's company with our model answering ``found``,
        and its statement of ERISA rights readable or not. What the look
        returned, and the model's mock."""
        asked = AsyncMock(return_value=found)
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch.object(processing, "afind_company", asked))
            if not reads:
                stack.enter_context(unreadable())
            finished = async_to_sync(alink_company)(
                str(self.doc.pk), self.doc.cleaned_text, self.doc.cleaned_text
            )
        return finished, asked

    def sweep(self, found):
        with patch.object(processing, "afind_company", AsyncMock(return_value=found)):
            return async_to_sync(aretry_company_lookups)()

    def test_one_look_reads_the_statement_before_our_models_plan_type(self):
        finished, asked = self.look(reading(**self.NOT_ERISA))
        self.assertTrue(finished)
        asked.assert_awaited_once()
        self.assertEqual(plan_type(self.doc), STATED)

    def test_a_statement_that_could_not_be_read_asks_no_model(self):
        finished, asked = self.look(reading(**self.NOT_ERISA), reads=False)
        self.assertFalse(finished)
        asked.assert_not_awaited()
        # Nothing is filled, and the look is counted for the sweep.
        self.assertEqual(plan_type(self.doc), NOT_READ)
        self.assertIsNone(self.doc.plan_sponsor_id)
        self.assertEqual(self.doc.company_lookup_failures, 1)

    def test_the_next_look_reads_it_first_and_the_row_is_the_files_own_words(self):
        self.look(reading(**self.NOT_ERISA), reads=False)
        self.assertEqual(self.sweep(reading(**self.NOT_ERISA)), 1)
        self.assertEqual(plan_type(self.doc), STATED)
        self.assertEqual(self.doc.plan_sponsor.name, "Crumpler Cooperative")
        self.assertEqual(self.doc.company_lookup_failures, 0)

    def test_a_row_with_no_statement_still_gets_our_models_plan_type(self):
        self.doc = shared_row(BODY)
        self.look(reading(**self.NOT_ERISA), reads=False)
        self.assertEqual(plan_type(self.doc), NOT_READ)
        self.assertEqual(self.sweep(reading(**self.NOT_ERISA)), 1)
        self.assertEqual(plan_type(self.doc), ("employer_non_erisa", "model"))

    def test_a_row_already_read_goes_through_the_sweep_unchanged(self):
        read(self.doc)
        PolicyDocument.objects.filter(pk=self.doc.pk).update(company_lookup_failures=1)
        self.assertEqual(self.sweep(reading(**self.NOT_ERISA)), 1)
        self.assertEqual(plan_type(self.doc), STATED)

    def test_a_newly_shared_file_and_the_sweep_read_it_in_the_same_one_place(self):
        with patch.object(
            processing, "read_erisa_rights", wraps=read_erisa_rights
        ) as reads:
            # No model answers, so the look does not finish and the sweep is due.
            with patch.object(
                processing, "afind_company", AsyncMock(return_value=reading(None, False))
            ):
                doc = read_through(received_row(), booklet())
            reads.assert_called_once_with(str(doc.pk), doc.cleaned_text)
            self.assertEqual((doc.plan_category, doc.plan_category_source), STATED)
            self.assertEqual(doc.company_lookup_failures, 1)
            reads.reset_mock()
            self.assertEqual(self.sweep(reading()), 1)
            reads.assert_called_once_with(doc.pk, doc.cleaned_text)

    def test_a_newly_shared_file_whose_statement_could_not_be_read_waits(self):
        asked = AsyncMock(return_value=reading(**self.NOT_ERISA))
        with unreadable(), patch.object(processing, "afind_company", asked):
            doc = read_through(received_row(), booklet())
        asked.assert_not_awaited()
        self.assertEqual(doc.processing_status, PolicyDocument.PROCESSING_READY)
        self.assertEqual((doc.plan_category, doc.plan_category_source), NOT_READ)
        self.assertEqual(doc.company_lookup_failures, 1)
        self.assertEqual(self.sweep(reading(**self.NOT_ERISA)), 1)
        self.assertEqual(plan_type(doc), STATED)


class TheRuleItselfTest(SimpleTestCase):
    def may(self, **changed):
        values = {
            "document_type": "summary_plan_description",
            "plan_category": "unknown",
            "plan_category_source": "",
            "text": booklet(),
        } | changed
        return may_read_erisa(**values)

    def test_the_plain_case(self):
        self.assertTrue(self.may())

    def test_a_guessed_type_may_be_read_over(self):
        self.assertTrue(
            self.may(plan_category="employer_erisa", plan_category_source="guess")
        )

    def test_a_plan_type_somebody_gave_is_not_read_over(self):
        for category, source in (
            ("aca_marketplace", ""),
            ("employer_non_erisa", ""),
            ("employer_non_erisa", "staff"),
            ("unknown", "staff"),
            ("employer_non_erisa", "model"),
            ("medicare_advantage", "rules"),
            ("employer_erisa", "stated"),
        ):
            with self.subTest(category=category, source=source):
                self.assertFalse(
                    self.may(plan_category=category, plan_category_source=source)
                )

    def test_a_drug_list_by_its_type_is_not_read(self):
        self.assertFalse(self.may(document_type="formulary"))

    def test_no_text_is_not_read(self):
        self.assertFalse(self.may(text=""))
        self.assertFalse(self.may(text=None))


class TheCommandCountsWhatItWouldReadTest(TestCase):
    LINE = "from the file's statement of ERISA rights: "

    def run_command(self, *args, found=None, fails=False):
        async def afind(text, cleaned_text):
            if fails:
                raise TimeoutError()
            return found or reading(sponsor=None)

        out = StringIO()
        with patch(
            "fighthealthinsurance.management.commands.link_plan_sponsors.afind_company",
            afind,
        ):
            call_command("link_plan_sponsors", *args, stdout=out, stderr=StringIO())
        return out.getvalue()

    def setUp(self):
        self.stated = shared_row(booklet())
        self.doubted = shared_row(booklet(beside=IF_UNDER_ERISA))
        self.guessed = named(booklet(), name="Mahoney Works")
        guessed(self.guessed)
        # Looked at for its empty insurer; its plan type is the person's.
        self.theirs = shared_row(booklet(), plan_category="employer_non_erisa")

    def test_counting_gives_them_their_own_line(self):
        out = self.run_command()
        self.assertIn(
            "would be read as an employer plan under ERISA, " + self.LINE + "2", out
        )

    def test_counting_changes_nothing(self):
        self.run_command()
        self.assertEqual(plan_type(self.stated), NOT_READ)
        self.assertEqual(plan_type(self.guessed), GUESS)

    def test_apply_reads_them_and_replaces_a_guess(self):
        out = self.run_command("--apply")
        self.assertIn("  read as an employer plan under ERISA, " + self.LINE + "2", out)
        self.assertEqual(plan_type(self.stated), STATED)
        self.assertEqual(plan_type(self.guessed), STATED)
        self.assertEqual(plan_type(self.doubted), NOT_READ)
        self.assertEqual(plan_type(self.theirs), ("employer_non_erisa", ""))

    def test_a_row_it_reads_is_not_counted_as_filled_or_guessed_too(self):
        found = reading(plan_category="employer_non_erisa")
        for args in ((), ("--apply",)):
            with self.subTest(args):
                out = self.run_command(*args, found=found)
                # The doubted row alone takes our model's plan type.
                self.assertIn("plan type 1", out)
                self.assertIn("from the employer named: 0", out)

    def test_they_are_counted_when_the_company_lookup_fails(self):
        self.assertIn(self.LINE + "2", self.run_command(fails=True))

    def test_a_second_run_reads_nothing_more(self):
        self.run_command("--apply")
        self.assertIn(self.LINE + "0", self.run_command("--apply"))
