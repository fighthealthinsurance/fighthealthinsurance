"""Tests for the curated regulatory-citation hooks, the make_open_prompt
injection, and the defensive _collect_regulatory_context wiring.

The selector only emits content for states we have a verified hook for, frames
every hook conservatively (cite only where applicable), and adjusts the ERISA
caveat by plan type without ever suppressing a hook.
"""

import datetime
import unittest
from types import SimpleNamespace

from fighthealthinsurance.generate_appeal import AppealGenerator
from fighthealthinsurance.regulatory_citations import (
    FEDERAL_HOOKS,
    STATE_HOOKS,
    get_regulatory_citation_context,
    self_insured_from,
)
from fighthealthinsurance.state_laws import STATE_LAWS


class TestGetRegulatoryCitationContext(unittest.TestCase):
    def test_returns_none_for_missing_state(self):
        self.assertIsNone(get_regulatory_citation_context(None))
        self.assertIsNone(get_regulatory_citation_context(""))

    def test_returns_none_for_state_without_hooks(self):
        # Kansas has no curated hook today, so we inject nothing.
        self.assertIsNone(get_regulatory_citation_context("KS"))

    def test_massachusetts_block_includes_state_and_federal_hooks(self):
        block = get_regulatory_citation_context("MA")
        self.assertIsNotNone(block)
        assert block is not None  # for type-checkers
        self.assertIn("REGULATORY CONTEXT", block)
        self.assertIn("Massachusetts", block)
        # Federal hooks are surfaced alongside the state hook.
        self.assertIn("CMS-0057-F", block)

    def test_full_state_name_is_normalized(self):
        block = get_regulatory_citation_context("Massachusetts")
        self.assertIsNotNone(block)
        assert block is not None
        self.assertIn("Massachusetts", block)

    def test_ai_oversight_state_hook(self):
        block = get_regulatory_citation_context("IL")
        assert block is not None
        self.assertIn("Illinois", block)
        self.assertIn("sole basis", block)

    def test_california_bars_ai_denials_in_part_as_well_as_in_whole(self):
        block = get_regulatory_citation_context("CA")
        assert block is not None
        self.assertIn("in whole or in part, on medical necessity", block)
        self.assertNotIn("sole basis", block)

    def test_washington_explicit_hook_supersedes_generic(self):
        # Washington has a specific, individually-verified SB 5395 hook, so the
        # block carries its real effective date and credential-disclosure demand
        # (which the generic AI-oversight framing lacked) and lists WA only once.
        block = get_regulatory_citation_context("WA")
        self.assertIsNotNone(block)
        assert block is not None
        self.assertIn("Washington", block)
        self.assertIn("June 11, 2026", block)
        self.assertIn("credentials", block)
        # AI-as-sole-basis framing is preserved.
        self.assertIn("only means", block)
        # Federal hooks still ride along with the state hook.
        self.assertIn("CMS-0057-F", block)
        # No generic + explicit duplication: Washington appears exactly once.
        self.assertEqual(block.count("Washington"), 1)

    def test_maryland_law_says_software_may_not_deny_care(self):
        # Md. Code, Insurance 15-10B-05.1(d) (HB 820 of 2025), once miscited
        # as HB 1563 of 2026.
        block = get_regulatory_citation_context("MD")
        assert block is not None
        self.assertIn("may not deny, delay or change health care services", block)
        self.assertNotIn("HB1563", block)
        # Listed exactly once (no generic + explicit duplication).
        self.assertEqual(block.count("Maryland"), 1)

    def test_indiana_downcoding_hook_gated_by_effective_date(self):
        # Indiana HB 1271 (downcoding-specific) takes effect 2026-07-01; before
        # then only the 2025 prior-authorization law is listed.
        before = get_regulatory_citation_context("IN", as_of=datetime.date(2026, 6, 30))
        assert before is not None
        self.assertNotIn("downcode", before)
        in_force = get_regulatory_citation_context(
            "IN", as_of=datetime.date(2026, 7, 1)
        )
        assert in_force is not None
        self.assertIn("downcode", in_force)

    def test_georgia_hook_gated_until_2027(self):
        # Georgia SB 444 is not in force until 2027-01-01; citing it earlier
        # cuts against the module's "cite only where it applies" framing.
        self.assertIsNone(
            get_regulatory_citation_context("GA", as_of=datetime.date(2026, 12, 31))
        )
        in_force = get_regulatory_citation_context(
            "GA", as_of=datetime.date(2027, 1, 1)
        )
        self.assertIsNotNone(in_force)
        assert in_force is not None
        self.assertIn("Georgia", in_force)
        self.assertIn("clinical peer", in_force)

    def test_prior_authorization_laws_start_on_their_effective_dates(self):
        for state, name, starts in (
            ("IN", "Indiana prior-authorization", datetime.date(2025, 7, 1)),
            ("ND", "North Dakota prior-authorization", datetime.date(2026, 1, 1)),
            ("AK", "Alaska prior-authorization", datetime.date(2027, 1, 1)),
            ("AL", "Alabama law on AI", datetime.date(2026, 10, 1)),
            ("WA", "Washington prior-authorization", datetime.date(2026, 6, 11)),
            ("UT", "Utah prior-authorization", datetime.date(2027, 1, 1)),
            ("NE", "Nebraska prior-authorization", datetime.date(2026, 1, 1)),
            ("NV", "Nevada prior-authorization", datetime.date(2026, 1, 1)),
        ):
            with self.subTest(state=state):
                self.assertIsNone(
                    get_regulatory_citation_context(
                        state, as_of=starts - datetime.timedelta(days=1)
                    )
                )
                block = get_regulatory_citation_context(state, as_of=starts)
                assert block is not None
                self.assertIn(name, block)

    def test_new_state_names_are_normalized(self):
        as_of = datetime.date(2027, 1, 1)
        for name, abbr in (
            ("North Dakota", "ND"),
            ("Alaska", "AK"),
            ("Virginia", "VA"),
        ):
            with self.subTest(state=name):
                by_name = get_regulatory_citation_context(name, as_of=as_of)
                self.assertIsNotNone(by_name)
                self.assertEqual(
                    by_name, get_regulatory_citation_context(abbr, as_of=as_of)
                )

    def test_prior_authorization_laws_skip_plans_they_do_not_reach(self):
        as_of = datetime.date(2027, 1, 1)
        for state, law in (
            ("IN", "Indiana"),
            ("ND", "North Dakota"),
            ("AK", "Alaska"),
            ("VA", "Virginia"),
        ):
            for plan in (
                {"self_insured": True},
                {"programs": ("medicare_advantage",)},
            ):
                with self.subTest(state=state, plan=plan):
                    block = get_regulatory_citation_context(state, as_of=as_of, **plan)
                    assert block is not None
                    self.assertNotIn(law, block)

    def test_indiana_law_reaches_medicaid_but_the_downcoding_law_does_not(self):
        block = get_regulatory_citation_context(
            "IN", as_of=datetime.date(2027, 1, 1), programs=("medicaid",)
        )
        assert block is not None
        self.assertIn("Indiana prior-authorization", block)
        self.assertIn("only if the denial is from a Medicaid managed care plan", block)
        self.assertNotIn("State insurance mandates", block)
        self.assertNotIn("downcode", block)

    def test_state_laws_that_leave_medicaid_out_are_not_listed_for_it(self):
        for state, law in (
            ("ND", "North Dakota"),
            ("AK", "Alaska"),
            ("VA", "Virginia"),
            ("WA", "Washington"),
        ):
            with self.subTest(state=state):
                block = get_regulatory_citation_context(
                    state, as_of=datetime.date(2027, 1, 1), programs=("medicaid",)
                )
                assert block is not None
                self.assertNotIn(law, block)

    def test_medicaid_beside_a_private_plan_keeps_the_indiana_exception(self):
        block = get_regulatory_citation_context(
            "IN", as_of=datetime.date(2027, 1, 1), programs=("medicaid", "erisa")
        )
        assert block is not None
        self.assertIn("The exception is a state law", block)

    def test_virginia_law_says_it_covers_prescription_drugs_only(self):
        block = get_regulatory_citation_context("VA", as_of=datetime.date(2027, 1, 1))
        assert block is not None
        self.assertIn("This law covers prescription drugs only", block)

    def test_virginia_law_is_in_force_before_its_2027_minimums(self):
        block = get_regulatory_citation_context("VA", as_of=datetime.date(2026, 12, 1))
        assert block is not None
        self.assertIn("may not take back or restrict the approval", block)
        self.assertIn("From January 1, 2027, an approval must also last", block)

    def test_deemed_approval_waits_on_the_dates_in_the_record(self):
        for state in ("IN", "ND", "AK"):
            with self.subTest(state=state):
                block = get_regulatory_citation_context(
                    state, as_of=datetime.date(2027, 1, 1)
                )
                assert block is not None
                self.assertIn(
                    "claim a missed deadline only where the dates show it", block
                )

    def test_self_insured_caveat_wording(self):
        self_insured = get_regulatory_citation_context("MA", self_insured=True)
        assert self_insured is not None
        self.assertIn("self-insured (ERISA)", self_insured)

        neutral = get_regulatory_citation_context("MA", self_insured=None)
        assert neutral is not None
        self.assertIn("fully-insured", neutral)

    def test_self_insured_drops_payer_specific_federal_hooks(self):
        block = get_regulatory_citation_context("MA", self_insured=True)
        assert block is not None
        # CMS-0057-F does not reach self-funded ERISA employer plans.
        self.assertNotIn("CMS-0057-F", block)
        # ACA internal/external review still reaches non-grandfathered
        # self-insured plans.
        self.assertIn("147.136", block)
        # State insurance mandates are dropped for self-insured plans.
        self.assertNotIn("Massachusetts", block)


class TestPublicProgramFiltering(unittest.TestCase):
    """For Medicare, Medicaid, VA and FEHB coverage the block keeps only the
    federal rules written for the program: the plan-law block tells the model
    that state insurance law and the ACA appeal rules do not apply, and the
    prompt must not say both (review)."""

    def test_medicare_advantage_keeps_only_the_rules_written_for_it(self):
        block = get_regulatory_citation_context("MA", programs=("medicare_advantage",))
        assert block is not None
        self.assertIn("CMS-0057-F", block)
        self.assertIn("CMS-4201-F", block)
        self.assertNotIn("147.136", block)
        self.assertNotIn("Massachusetts", block)
        self.assertIn("this is Medicare Advantage coverage", block)

    def test_medicaid_keeps_cms_0057_f_only(self):
        block = get_regulatory_citation_context("MA", programs=("medicaid",))
        assert block is not None
        self.assertIn("CMS-0057-F", block)
        self.assertNotIn("CMS-4201-F", block)
        self.assertNotIn("147.136", block)
        self.assertNotIn("Massachusetts", block)

    def test_original_medicare_va_and_fehb_get_no_block(self):
        for program in ("medicare", "va", "fehb"):
            with self.subTest(program=program):
                self.assertIsNone(
                    get_regulatory_citation_context("MA", programs=(program,))
                )

    def test_a_government_employer_plan_keeps_state_and_aca_hooks(self):
        block = get_regulatory_citation_context("MA", programs=("government",))
        assert block is not None
        self.assertIn("Massachusetts", block)
        self.assertIn("147.136", block)

    def test_private_coverage_is_unchanged_by_the_classification(self):
        """Known private coverage gets the same block as no plan information,
        less the sentence about the unknown plan type and the CMS rule that
        does not reach an employer plan."""
        private = get_regulatory_citation_context("MA", programs=("erisa", "tpa"))
        unknown = get_regulatory_citation_context("MA")
        assert private is not None and unknown is not None
        self.assertNotIn("The plan type is not known", private)
        self.assertIn("The plan type is not known", unknown)
        expected = unknown[: unknown.index(" The plan type is not known")]
        self.assertEqual(
            [line for line in expected.split("\n") if "CMS-0057-F" not in line],
            private.split("\n"),
        )

    def test_unknown_plan_waits_on_the_letter_for_external_review(self):
        block = get_regulatory_citation_context("MA")
        assert block is not None
        self.assertIn(
            "claim them only if the denial letter shows a private plan or a "
            "state or local government employer plan",
            block,
        )
        self.assertIn("not Medicare, Medicaid or VA coverage", block)

    def test_aca_hook_states_the_external_review_scope(self):
        """45 C.F.R. 147.136(d)(1): medical judgment (a non-exhaustive list),
        rescissions, and No Surprises Act compliance; not eligibility."""
        block = get_regulatory_citation_context("MA", programs=("erisa",))
        assert block is not None
        self.assertNotIn("Insist on both", block)
        self.assertIn("involves medical judgment (including medical necessity", block)
        self.assertIn("a rescission", block)
        self.assertIn("surprise-billing and cost-sharing protections", block)
        self.assertIn("failing eligibility requirements is not eligible", block)
        self.assertIn("grandfathered plan owes it only for the surprise-billing", block)

    def test_aca_hook_allows_a_supported_challenge_to_the_plans_label(self):
        block = get_regulatory_citation_context("MA", programs=("erisa",))
        assert block is not None
        self.assertIn(
            "argue that the denial is really one of these only where the "
            "record supports it",
            block,
        )
        self.assertIn(
            "For a denial in one of these categories, claim the right to "
            "external review",
            block,
        )
        self.assertNotIn("Claim it for such a denial", block)

    def test_regulatory_block_keeps_the_plans_reason_accurate(self):
        """Misattributing the plan's reason is not allowed; a supported
        challenge to it, such as cosmetic versus reconstructive, is."""
        block = get_regulatory_citation_context("MA", programs=("erisa",))
        assert block is not None
        self.assertIn("never misstate what the plan said", block)
        self.assertIn("argue that the plan's reason or its category is wrong", block)
        self.assertIn("a service labelled cosmetic is reconstructive", block)
        self.assertIn("do not recast the denial only so that a right", block)

    def test_unknown_plan_caveat_names_who_the_aca_rules_bind(self):
        block = get_regulatory_citation_context("MA")
        assert block is not None
        self.assertIn("apply to private health plans and insurers", block)
        self.assertIn("to state or local government employer plans", block)
        self.assertIn("not Medicare, Medicaid or VA coverage", block)
        self.assertIn("which have their own appeal rights", block)

    def test_public_and_private_coverage_together_keeps_the_private_rules(self):
        """A Medicare Advantage member with an employer plan too: we do not
        know which plan denied, so the state and ACA items stay, with a
        sentence saying whom they reach (review)."""
        block = get_regulatory_citation_context(
            "MA", programs=("medicare_advantage", "erisa")
        )
        assert block is not None
        self.assertIn("Massachusetts", block)
        self.assertIn("147.136", block)
        self.assertIn("More than one coverage source was given", block)
        self.assertIn("not the Medicare Advantage coverage", block)
        self.assertNotIn("this is Medicare Advantage coverage", block)

    def test_a_tpa_carrier_is_not_a_second_plan(self):
        """The flag says who administers the plan; beside a public program it
        must not turn the coverage into "more than one source" (review)."""
        self.assertIsNone(
            get_regulatory_citation_context("MA", programs=("medicare", "tpa"))
        )
        block = get_regulatory_citation_context(
            "MA", programs=("medicare_advantage", "tpa")
        )
        assert block is not None
        self.assertIn("this is Medicare Advantage coverage", block)
        self.assertNotIn("More than one coverage source", block)
        self.assertNotIn("Massachusetts", block)

    def test_the_self_insured_signal_defers_to_a_source_erisa_cannot_govern(self):
        self.assertTrue(self_insured_from(("tpa",)))
        self.assertTrue(self_insured_from(("erisa", "tpa")))
        for source in (
            "government",
            "fehb",
            "medicare_advantage",
            "medicaid",
            "marketplace",
            "other_group",
        ):
            with self.subTest(source=source):
                self.assertIsNone(self_insured_from((source, "tpa")))
        self.assertIsNone(self_insured_from(("erisa",)))

    def test_a_government_plan_with_a_tpa_gets_the_neutral_caveat(self):
        denial = SimpleNamespace(
            your_state="MA",
            denial_text=None,
            procedure=None,
            diagnosis=None,
            insurance_company_obj=SimpleNamespace(is_tpa=True),
            plan_source=SimpleNamespace(
                all=lambda: [SimpleNamespace(name="Employer -- State Government")]
            ),
        )
        result = AppealGenerator._collect_regulatory_context(denial)
        assert result is not None
        # The neutral caveat, not the self-insured one (which opens with
        # "this appears to be a self-insured (ERISA) employer plan").
        self.assertNotIn("this appears to be a self-insured", result)
        self.assertIn("confirm the plan type before relying on a state mandate", result)
        self.assertIn("Massachusetts", result)

    def test_cms_0057_f_is_left_out_for_employer_plans(self):
        for programs in (("erisa",), ("government",), ("other_group",)):
            with self.subTest(programs=programs):
                block = get_regulatory_citation_context("NY", programs=programs)
                assert block is not None
                self.assertNotIn("CMS-0057-F", block)

    def test_cms_0057_f_names_its_plans_when_the_plan_is_unknown(self):
        block = get_regulatory_citation_context("NY")
        assert block is not None
        self.assertIn("CHIP and HealthCare.gov plans only", block)
        for text in (block, FEDERAL_HOOKS[0].plain_summary):
            self.assertIn("a state that runs its own exchange on that site", text)

    def test_cms_0057_f_says_it_excludes_drugs(self):
        block = get_regulatory_citation_context("MA", programs=("medicaid",))
        assert block is not None
        self.assertIn("prescription drugs are outside this rule", block)

    def test_the_collector_classifies_from_the_plan_source(self):
        denial = SimpleNamespace(
            your_state="MA",
            denial_text=None,
            procedure=None,
            diagnosis=None,
            plan_source=SimpleNamespace(
                all=lambda: [SimpleNamespace(name="Medicare Advantage")]
            ),
        )
        result = AppealGenerator._collect_regulatory_context(denial)
        assert result is not None
        self.assertNotIn("147.136", result)
        self.assertNotIn("Massachusetts", result)
        self.assertIn("CMS-0057-F", result)


class TestStatePriorAuthLaws(unittest.TestCase):
    """The table of state laws, across every row."""

    IN_2027 = datetime.date(2027, 1, 2)

    def test_every_law_is_listed_for_an_insured_plan(self):
        for law in STATE_LAWS:
            for state in (law.abbr, law.state):
                with self.subTest(law=law.name, state=state):
                    block = get_regulatory_citation_context(
                        state,
                        as_of=self.IN_2027,
                        programs=(
                            (
                                "government"
                                if law.government_employer_only
                                else "marketplace"
                            ),
                        ),
                    )
                    self.assertIn(law.name, block or "")

    def test_every_law_links_the_sections_it_rests_on(self):
        for law in STATE_LAWS:
            with self.subTest(law=law.name):
                self.assertTrue(law.sources)
                for citation, url in law.sources.items():
                    self.assertRegex(citation, r"\d")
                    self.assertRegex(url, r"^https?://\S+$")

    def test_no_source_is_at_an_address_that_fails_or_expires(self):
        # Virginia's update list drops a section after its year, and that
        # Oklahoma host has no valid HTTPS address.
        for law in STATE_LAWS:
            for url in law.sources.values():
                with self.subTest(law=law.name, url=url):
                    self.assertNotIn("/vacodeupdates/", url)
                    self.assertNotIn("webserver1.lsb.state.ok.us", url)

    def test_arkansas_sources_cover_the_deadline_and_deemed_approval(self):
        law = next(law for law in STATE_LAWS if law.abbr == "AR")
        labels = list(law.sources)
        # The first source is the one shown to people.
        self.assertIn("Act 510 of 2025", labels[0])
        self.assertIn("deemed approval under 23-99-1116", labels[0])
        self.assertTrue(
            any("Act 1106 of 2015" in x and "2 business days" in x for x in labels)
        )

    def test_no_wrapped_line_splits_a_hyphenated_word(self):
        for hook in STATE_HOOKS:
            with self.subTest(law=hook.name):
                text = f"{hook.summary} {hook.plain_summary}"
                self.assertNotRegex(text, r"\w- (?!and |or )")
                self.assertNotIn("  ", text)

    def test_no_law_is_listed_for_self_insured_or_medicare_plans(self):
        for law in STATE_LAWS:
            for plan in (
                {"self_insured": True},
                {"programs": ("medicare_advantage",)},
            ):
                with self.subTest(law=law.name, plan=plan):
                    block = get_regulatory_citation_context(
                        law.abbr, as_of=self.IN_2027, **plan
                    )
                    self.assertNotIn(law.name, block or "")

    def test_medicaid_gets_a_law_only_when_its_text_names_medicaid(self):
        for law in STATE_LAWS:
            with self.subTest(law=law.name):
                block = get_regulatory_citation_context(
                    law.abbr, as_of=self.IN_2027, programs=("medicaid",)
                )
                assert block is not None
                self.assertEqual(law.name in block, law.medicaid_managed_care)
                if law.medicaid_managed_care:
                    self.assertRegex(law.text, "Medicaid.{0,20} managed care")

    def test_later_laws_wait_for_their_dates(self):
        before = datetime.date(2026, 12, 31)
        for state, name in (
            ("CO", "Colorado law on AI"),
            ("MN", "Minnesota law on automated denials"),
            ("NY", "New York law on repeat reviews"),
        ):
            with self.subTest(state=state):
                self.assertNotIn(
                    name, get_regulatory_citation_context(state, as_of=before) or ""
                )
                self.assertIn(
                    name,
                    get_regulatory_citation_context(state, as_of=self.IN_2027) or "",
                )

    def test_texas_automation_ban_reaches_medicaid_managed_care(self):
        block = get_regulatory_citation_context("TX", programs=("medicaid",))
        assert block is not None
        self.assertIn("Texas law barring automated adverse determinations", block)

    def test_west_virginia_law_is_only_for_the_state_employee_plan(self):
        block = get_regulatory_citation_context("WV")
        assert block is not None
        self.assertIn("Only for coverage through West Virginia", block)
        self.assertIsNotNone(
            get_regulatory_citation_context("WV", programs=("government",))
        )
        for programs in (("marketplace",), ("erisa",), ("erisa_letter",)):
            with self.subTest(programs=programs):
                block = get_regulatory_citation_context("WV", programs=programs)
                assert block is not None
                self.assertNotIn("West Virginia", block)

    def test_west_virginia_marketplace_plan_keeps_the_federal_rules(self):
        block = get_regulatory_citation_context("WV", programs=("marketplace",))
        assert block is not None
        self.assertIn("CMS-0057-F", block)

    def test_note_beside_the_west_virginia_law_is_about_the_plan_it_names(self):
        for programs in ((), ("government",), ("government", "medicare_advantage")):
            with self.subTest(programs=programs):
                block = get_regulatory_citation_context(
                    "WV", programs=programs, as_of=self.IN_2027
                )
                assert block is not None
                self.assertIn("West Virginia public employee plan", block)
                self.assertNotIn("generally apply to fully-insured plans", block)
                self.assertIn("covers only the government employer plan", block)

    def test_note_beside_an_ordinary_state_law_is_about_insured_plans(self):
        block = get_regulatory_citation_context("MA", programs=("government",))
        assert block is not None
        self.assertIn("generally apply to fully-insured plans", block)
        self.assertNotIn("covers only the government employer plan", block)

    def test_note_does_not_mention_state_laws_when_none_is_listed(self):
        block = get_regulatory_citation_context("WV", programs=("marketplace",))
        assert block is not None
        self.assertNotIn("the state laws listed above", block)
        self.assertIn("do not cite a state mandate", block)

    def test_illinois_source_shown_to_people_is_one_we_opened(self):
        hook = next(h for h in STATE_HOOKS if h.jurisdiction == "IL")
        self.assertIn("kff.org", hook.source_url)

    def test_new_york_step_therapy_override_is_granted_on_a_missed_deadline(self):
        block = get_regulatory_citation_context("NY")
        assert block is not None
        self.assertIn("override step therapy is treated as granted", block)

    def test_missed_deadline_is_not_an_approval_in_new_york(self):
        block = get_regulatory_citation_context("NY")
        assert block is not None
        self.assertIn("counts as a denial that can be appealed", block)

    def test_arkansas_text_makes_no_claim_about_a_missed_deadline(self):
        # The plan may refer the matter to the state instead of approving.
        law = next(law for law in STATE_LAWS if law.abbr == "AR")
        self.assertNotRegex(law.text, "deemed|automatic")


class TestMedicaidManagedCareRule(unittest.TestCase):
    """42 C.F.R. 438.210 is listed for Medicaid in every state, and only then."""

    RULE = "42 C.F.R. § 438.210"

    def test_medicaid_gets_the_rule_whatever_the_state(self):
        for state in ("CA", "IN", "KS", "", None):
            with self.subTest(state=state):
                block = get_regulatory_citation_context(state, programs=("medicaid",))
                assert block is not None
                self.assertIn(self.RULE, block)
                self.assertIn("this is Medicaid coverage", block)
                self.assertNotIn("147.136", block)

    def test_no_other_plan_gets_the_rule(self):
        for programs in (
            (),
            ("erisa",),
            ("erisa", "tpa"),
            ("marketplace",),
            ("government",),
            ("other_group",),
            ("medicare_advantage",),
            ("medicare",),
            ("va",),
            ("fehb",),
        ):
            for state in ("CA", "KS", None):
                with self.subTest(programs=programs, state=state):
                    block = get_regulatory_citation_context(state, programs=programs)
                    self.assertNotIn(self.RULE, block or "")

    def test_other_plans_still_get_no_block_without_a_state_law(self):
        for programs in ((), ("erisa",), ("medicare_advantage",)):
            with self.subTest(programs=programs):
                self.assertIsNone(
                    get_regulatory_citation_context("KS", programs=programs)
                )

    def test_medicaid_beside_another_plan_says_whose_denial_it_covers(self):
        for other in ("erisa", "medicare_advantage"):
            with self.subTest(other=other):
                block = get_regulatory_citation_context(
                    "KS", programs=("medicaid", other)
                )
                assert block is not None
                self.assertIn(self.RULE, block)
                self.assertNotIn("147.136", block)
                self.assertIn("If the denial is from the Medicaid plan", block)
                # The other coverage is not called Medicaid.
                self.assertNotIn("this is Medicaid coverage", block)
                self.assertIn("use the rules written for that coverage", block)

    def test_the_collector_adds_it_from_the_plan_source(self):
        denial = SimpleNamespace(
            your_state="KS",
            denial_text=None,
            procedure=None,
            diagnosis=None,
            plan_source=SimpleNamespace(all=lambda: [SimpleNamespace(name="Medicaid")]),
        )
        result = AppealGenerator._collect_regulatory_context(denial)
        assert result is not None
        self.assertIn(self.RULE, result)


class TestMedicareAdvantageOnlyHooks(unittest.TestCase):
    """CMS-4201-F binds Medicare Advantage only, so the prompt lists it only then."""

    def test_the_hook_is_named_for_its_real_sources(self):
        names = " ".join(h.name for h in FEDERAL_HOOKS)
        self.assertIn("CMS-4201-F", names)
        self.assertIn("422.101(b)(6) and (c)(1)(i)", names)
        self.assertIn("February 6, 2024 FAQ memo", names)
        self.assertNotIn("CMS 2024 Final Rule", names)

    def test_its_summary_opens_with_its_scope(self):
        hook = next(h for h in FEDERAL_HOOKS if "CMS-4201-F" in h.name)
        self.assertTrue(
            hook.summary.startswith(
                "Medicare Advantage plans only, for Part A and Part B benefits"
            )
        )

    def test_left_out_unless_a_public_program_is_known(self):
        for programs in ((), ("marketplace",), ("erisa",)):
            for self_insured in (False, None):
                with self.subTest(programs=programs, self_insured=self_insured):
                    block = get_regulatory_citation_context(
                        "CA", programs=programs, self_insured=self_insured
                    )
                    assert block is not None
                    self.assertIn("California", block)
                    self.assertNotIn("CMS-4201-F", block)
                    self.assertNotIn("Medicare Advantage plans only", block)

    def test_kept_for_a_medicare_advantage_plan(self):
        block = get_regulatory_citation_context("CA", programs=("medicare_advantage",))
        assert block is not None
        self.assertIn("CMS-4201-F", block)
        self.assertIn("Medicare Advantage plans only", block)

    def test_kept_when_medicare_advantage_sits_beside_a_private_plan(self):
        block = get_regulatory_citation_context(
            "CA", programs=("medicare_advantage", "erisa")
        )
        assert block is not None
        self.assertIn("CMS-4201-F", block)

    def test_left_out_for_another_public_program_beside_a_private_plan(self):
        for programs in (("medicare", "erisa"), ("medicaid", "erisa")):
            with self.subTest(programs=programs):
                block = get_regulatory_citation_context("CA", programs=programs)
                assert block is not None
                self.assertNotIn("CMS-4201-F", block)

    def test_cms_0057_f_still_rides_along_for_marketplace_plans(self):
        block = get_regulatory_citation_context("CA", programs=("marketplace",))
        assert block is not None
        self.assertIn("CMS-0057-F", block)


class TestRegulatoryPromptInjection(unittest.TestCase):
    def setUp(self):
        self.gen = AppealGenerator()

    def test_block_is_injected_when_present(self):
        prompt = self.gen.make_open_prompt(
            denial_text="Service denied.",
            regulatory_citation_context="REG-BLOCK-SENTINEL",
        )
        assert prompt is not None
        self.assertIn("REG-BLOCK-SENTINEL", prompt)

    def test_no_block_when_absent(self):
        prompt = self.gen.make_open_prompt(denial_text="Service denied.")
        assert prompt is not None
        self.assertNotIn("REGULATORY CONTEXT", prompt)


class TestCollectRegulatoryContext(unittest.TestCase):
    def _denial(self, **overrides):
        base = dict(
            your_state=None,
            insurance_company_obj=None,
            denial_text=None,
            procedure=None,
            diagnosis=None,
        )
        base.update(overrides)
        return SimpleNamespace(**base)

    def test_collects_for_state_with_hook(self):
        result = AppealGenerator._collect_regulatory_context(
            self._denial(your_state="MA")
        )
        self.assertIsNotNone(result)
        assert result is not None
        self.assertIn("Massachusetts", result)

    def test_returns_none_for_state_without_hook(self):
        self.assertIsNone(
            AppealGenerator._collect_regulatory_context(self._denial(your_state="KS"))
        )

    def test_returns_none_when_state_missing(self):
        self.assertIsNone(AppealGenerator._collect_regulatory_context(self._denial()))

    def test_tpa_carrier_selects_self_insured_caveat(self):
        denial = self._denial(
            your_state="MA",
            insurance_company_obj=SimpleNamespace(is_tpa=True),
        )
        result = AppealGenerator._collect_regulatory_context(denial)
        assert result is not None
        self.assertIn("self-insured (ERISA)", result)


if __name__ == "__main__":
    unittest.main()
