"""Tests for the colonoscopy coverage rules: which denials trigger them, and
which set each kind of coverage and each Medicaid state gets."""

import unittest
from types import SimpleNamespace

from fighthealthinsurance.cms_coverage_api import resolve_state
from fighthealthinsurance.colonoscopy_coverage import (
    COLONOSCOPY_HEADER,
    MEDICARE_RULES,
    PRIVATE_RULES,
    get_colonoscopy_coverage_context,
    is_colonoscopy_denial,
)
from fighthealthinsurance.forms.questions import ColonoscopyQuestions
from fighthealthinsurance.generate_appeal import AppealGenerator
from fighthealthinsurance.medicaid_colonoscopy import STATE_MEDICAID_COLONOSCOPY
from fighthealthinsurance.regulatory_citations import (
    ERISA,
    FEHB,
    MARKETPLACE,
    MEDICAID,
    MEDICARE,
    MEDICARE_ADVANTAGE,
    TPA,
    VA,
)

PRIVATE = "Private plans:"
MEDICARE_SECTION = "\nMedicare:"
EXPANSION = "1396u-7"


def _denial(**fields):
    return SimpleNamespace(**{"denial_text": "", "procedure": "", **fields})


class TestIsColonoscopyDenial(unittest.TestCase):
    def test_named_procedure(self):
        self.assertTrue(is_colonoscopy_denial(_denial(procedure="Colonoscopy")))

    def test_billing_code_as_procedure(self):
        for code in ("45378", "45385", "G0105", "G0121"):
            with self.subTest(code=code):
                self.assertTrue(is_colonoscopy_denial(_denial(procedure=code)))

    def test_letter_denying_one(self):
        self.assertTrue(
            is_colonoscopy_denial(
                _denial(denial_text="Your claim for a colonoscopy was denied.")
            )
        )

    def test_ct_colonography_is_another_test(self):
        self.assertFalse(
            is_colonoscopy_denial(_denial(procedure="Virtual colonoscopy (CT)"))
        )

    def test_another_procedure(self):
        self.assertFalse(
            is_colonoscopy_denial(
                _denial(
                    procedure="Knee MRI",
                    denial_text="Your claim for a knee MRI was denied.",
                )
            )
        )


class TestCoverageSelection(unittest.TestCase):
    def test_private_plan_gets_only_the_private_rules(self):
        for program in (ERISA, MARKETPLACE, TPA):
            with self.subTest(program=program):
                block = get_colonoscopy_coverage_context([program], "TX")
                self.assertIn(PRIVATE, block)
                self.assertNotIn("410.37", block)
                self.assertNotIn("Medicaid (", block)

    def test_medicare_gets_only_the_medicare_rules(self):
        block = get_colonoscopy_coverage_context([MEDICARE], "TX")
        self.assertIn("410.37", block)
        self.assertNotIn(PRIVATE, block)
        self.assertNotIn("Medicaid (", block)

    def test_original_medicare_is_not_given_the_advantage_rule(self):
        self.assertNotIn("422.101", get_colonoscopy_coverage_context([MEDICARE]))

    def test_medicare_advantage_is_given_the_advantage_rule(self):
        self.assertIn("422.101", get_colonoscopy_coverage_context([MEDICARE_ADVANTAGE]))

    def test_medicaid_gets_only_the_medicaid_rules(self):
        block = get_colonoscopy_coverage_context([MEDICAID], "TX")
        self.assertIn("Medicaid (Texas):", block)
        self.assertNotIn(PRIVATE, block)
        self.assertNotIn("410.37", block)

    def test_an_employer_signal_beside_medicaid_is_not_a_second_plan(self):
        block = get_colonoscopy_coverage_context([TPA, MEDICAID], "TX")
        self.assertNotIn(PRIVATE, block)
        self.assertNotIn("More than one kind of coverage", block)

    def test_two_kinds_of_coverage_are_told_apart(self):
        block = get_colonoscopy_coverage_context([MARKETPLACE, MEDICARE])
        self.assertIn(PRIVATE, block)
        self.assertIn(MEDICARE_SECTION, block)
        self.assertIn("More than one kind of coverage", block)

    def test_va_care_alone_gets_nothing(self):
        self.assertIsNone(get_colonoscopy_coverage_context([VA]))

    def test_fehb_is_pointed_at_its_brochure(self):
        block = get_colonoscopy_coverage_context([FEHB])
        self.assertIn("brochure", block)
        self.assertNotIn(PRIVATE, block)

    def test_unknown_coverage_gets_the_private_rules_with_a_caveat(self):
        block = get_colonoscopy_coverage_context([])
        self.assertIn(PRIVATE, block)
        self.assertIn("The kind of plan is not known", block)


class TestMedicaidByState(unittest.TestCase):
    def _block(self, state):
        return get_colonoscopy_coverage_context([MEDICAID], state)

    def test_every_entry_reaches_its_own_state(self):
        for abbr, entry in STATE_MEDICAID_COLONOSCOPY.items():
            with self.subTest(state=abbr):
                block = self._block(abbr)
                self.assertIn(f"{resolve_state(abbr)[1]} Medicaid's own policy", block)
                self.assertIn(entry.text, block)
                self.assertIn(entry.note, block)

    def test_a_state_gets_no_other_states_policy(self):
        block = self._block("KS")
        for abbr, entry in STATE_MEDICAID_COLONOSCOPY.items():
            if abbr != "KS":
                self.assertNotIn(entry.source, block)

    def test_a_full_state_name_works(self):
        self.assertIn("KanCare", self._block("Kansas"))

    def test_an_unchecked_state_is_said_to_be_unchecked(self):
        block = self._block("NY")
        self.assertIn("no checked New York Medicaid policy", block)
        self.assertNotIn("own policy (", block)

    def test_an_expansion_state_gets_the_expansion_rule(self):
        self.assertIn(EXPANSION, self._block("WA"))

    def test_a_state_without_the_expansion_does_not(self):
        block = self._block("TX")
        self.assertNotIn(EXPANSION, block)
        self.assertIn("has not adopted the ACA Medicaid expansion", block)

    def test_an_unknown_state_names_none(self):
        block = self._block(None)
        self.assertIn("state not known", block)
        self.assertNotIn("own policy (", block)


class TestRenderedBlock(unittest.TestCase):
    def test_source_urls_are_never_rendered(self):
        for programs in ([ERISA], [MEDICARE_ADVANTAGE], [MEDICAID]):
            for state in STATE_MEDICAID_COLONOSCOPY:
                self.assertNotIn(
                    "http", get_colonoscopy_coverage_context(programs, state)
                )

    def test_every_rule_keeps_its_source(self):
        for rule in PRIVATE_RULES + MEDICARE_RULES:
            self.assertTrue(rule.sources, rule.name)

    def test_the_prompts_regulatory_block_carries_it(self):
        denial = _denial(
            procedure="Screening colonoscopy",
            denial_text="Your claim for a colonoscopy was denied.",
        )
        self.assertIn(
            COLONOSCOPY_HEADER, AppealGenerator._collect_regulatory_context(denial)
        )

    def test_another_denial_does_not(self):
        denial = _denial(
            procedure="Knee MRI",
            denial_text="Your claim for a knee MRI was denied.",
        )
        self.assertNotIn(
            COLONOSCOPY_HEADER,
            AppealGenerator._collect_regulatory_context(denial) or "",
        )


class TestColonoscopyQuestionsText(unittest.TestCase):
    def _main(self, **answers):
        form = ColonoscopyQuestions(answers)
        self.assertTrue(form.is_valid(), form.errors)
        return " ".join(form.main())

    def test_polyp_removal_in_a_screening_cites_the_federal_faq(self):
        text = self._main(screening_or_diagnostic="screening", polyp_removal="True")
        self.assertIn("Part XII, Q5", text)
        self.assertNotIn("Consolidated Appropriations Act", text)

    def test_polyp_removal_in_a_diagnostic_makes_no_preventive_claim(self):
        text = self._main(screening_or_diagnostic="diagnostic", polyp_removal="True")
        self.assertNotIn("Part XII", text)

    def test_a_follow_up_to_a_positive_test_cites_part_51(self):
        self.assertIn("Part 51", self._main(screening_or_diagnostic="follow_up"))


if __name__ == "__main__":
    unittest.main()
