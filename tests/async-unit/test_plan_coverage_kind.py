"""The kind of coverage a shared plan file's first page plainly gives
(plan_coverage_kind): a drug list, a federal employee plan, Medicare
Advantage, or an individual policy on or off the Marketplace. Rules only,
and empty is better than wrong: only the first page's own cover or leading
title counts, and a page that is through work is never relabelled.

An employer's booklet that mentions Medicare or its formulary is none of
these, and a Medicare title that does not say which kind is left alone.
"""

import pytest

from fighthealthinsurance.plan_coverage_kind import (
    TITLE_CHARS,
    CoverageKind,
    coverage_kind,
    first_page,
)

BODY = "Covered services and what the plan pays for them. " * 200


def page(*lines):
    return "\n".join(lines) + "\n" + BODY


class TestADrugList:
    @pytest.mark.parametrize(
        "heading",
        [
            "2026 Formulary",
            "Crumpler Health Mutual Preferred Drug List",
            "Prescription Drug List",
            "List of Covered Drugs",
            "Lista de medicamentos 2026",
        ],
    )
    def test_a_heading_that_names_one_is_a_drug_list(self, heading):
        assert coverage_kind(page(heading)) == CoverageKind(document_type="formulary")

    def test_a_plan_documents_title_first_keeps_it_a_plan(self):
        text = page("Summary of Benefits and Coverage", "Formulary")
        assert coverage_kind(text) == CoverageKind()

    @pytest.mark.parametrize(
        "line",
        [
            "See our formulary for the drugs we cover.",
            "Check the plan's drug list before you fill a prescription.",
            "Your formulary is on our website.",
        ],
    )
    def test_a_line_about_a_drug_list_is_not_its_heading(self, line):
        assert coverage_kind(page("Gold Plan Booklet", line)) == CoverageKind()

    def test_a_long_line_is_not_a_heading(self):
        line = "Formulary " + "and many more words about how the plan works " * 3
        assert coverage_kind(page(line)) == CoverageKind()

    def test_a_drug_list_named_far_into_a_booklet_does_not_count(self):
        text = BODY[:TITLE_CHARS] + "\nFormulary\n" + BODY
        assert coverage_kind(text) == CoverageKind()


class TestAFederalEmployeePlan:
    @pytest.mark.parametrize(
        "line",
        [
            "Federal Employees Health Benefits Program",
            "A fee-for-service plan in the FEHB Program",
            "Postal Service Health Benefits Program",
        ],
    )
    def test_its_first_page_says_so(self, line):
        assert coverage_kind(page("2026 Plan Brochure", line)) == CoverageKind(
            plan_category="federal_employee"
        )

    def test_a_brochure_number_without_its_carrier_line_is_not_enough(self):
        assert coverage_kind(page("2026 Plan Brochure", "RI 71-005")) == CoverageKind()

    def test_group_words_leave_a_page_with_the_programs_name_alone(self):
        text = page("Federal Employees Health Benefits Program", "Group number 12")
        assert coverage_kind(text) == CoverageKind()


class TestMedicareAdvantage:
    def test_a_medicare_title_that_says_advantage_is_one(self):
        text = page(
            "Evidence of Coverage",
            "Crumpler Gold (HMO) is a Medicare Advantage plan.",
        )
        assert coverage_kind(text) == CoverageKind(plan_category="medicare_advantage")

    def test_a_medicare_title_that_does_not_say_which_kind_is_left_alone(self):
        text = page("Evidence of Coverage", "Your Medicare health benefits for 2026.")
        assert coverage_kind(text) == CoverageKind()

    def test_an_employers_booklet_that_mentions_it_is_left_alone(self):
        text = page(
            "Summary of Benefits",
            "Plan Sponsor: Crumpler Cooperative",
            "If you join a Medicare Advantage plan, this plan pays second.",
        )
        assert coverage_kind(text) == CoverageKind()

    def test_medicare_advantage_named_far_into_a_booklet_does_not_count(self):
        text = (
            "Evidence of Coverage\n" + BODY[:TITLE_CHARS] + "Medicare Advantage" + BODY
        )
        assert coverage_kind(text) == CoverageKind()


class TestAnIndividualPolicy:
    def test_on_the_marketplace(self):
        text = page(
            "Individual and Family Health Policy",
            "This is a qualified health plan sold on the Health Insurance Marketplace.",
        )
        assert coverage_kind(text) == CoverageKind(plan_category="aca_marketplace")

    def test_off_the_marketplace(self):
        text = page("Individual Medical Policy", "This policy is sold off-exchange.")
        assert coverage_kind(text) == CoverageKind(
            plan_category="individual_off_exchange"
        )

    def test_one_that_says_neither_is_left_alone(self):
        assert coverage_kind(page("Individual Health Policy")) == CoverageKind()

    def test_a_marketplace_mention_without_the_heading_is_left_alone(self):
        text = page("Gold Plan Booklet", "You may also shop on healthcare.gov.")
        assert coverage_kind(text) == CoverageKind()

    def test_a_plan_through_work_is_left_alone(self):
        text = page(
            "Individual Coverage",
            "Your employer offers this group health plan.",
            "Compare it on healthcare.gov.",
        )
        assert coverage_kind(text) == CoverageKind()


class TestAnEmployersDocumentThatMentionsAnotherKind:
    """Each of these once relabelled a plan through work."""

    @pytest.mark.parametrize(
        "lines",
        [
            (
                "Summary Plan Description",
                "Plan Sponsor: Crumpler Cooperative",
                "Coordination of benefits with FEHB coverage.",
            ),
            (
                "Summary of Benefits and Coverage",
                "Crumpler Cooperative",
                "If you enroll in Medicare Advantage, this coverage pays second.",
            ),
            (
                "2026 Guide to Your Benefits",
                "Plan Sponsor: Crumpler Cooperative",
                "Formulary information is available at the pharmacy benefits website.",
            ),
            (
                "Certificate of Coverage",
                "Crumpler Cooperative",
                "You can buy individual coverage through the Health Insurance Marketplace.",
            ),
            (
                "Benefits Guide",
                "Crumpler Cooperative",
                "Formulary information is available online",
            ),
            (
                "Employee Benefits Guide",
                "This plan also covers people with FEHB coverage",
            ),
        ],
    )
    def test_it_stays_unlabelled(self, lines):
        assert coverage_kind(page(*lines)) == CoverageKind()

    @pytest.mark.parametrize(
        "lines",
        [
            (
                "Summary of Benefits",
                "If you enroll in a",
                "Medicare Advantage plan, this coverage",
                "pays second.",
            ),
            (
                "Summary of Benefits and Coverage",
                "Group number 12345",
                "Coordination of benefits with",
                "FEHB coverage",
                "is described on page 25.",
            ),
            (
                "2026 Employee Benefits Handbook",
                "See the",
                "Prescription Drug List",
                "for covered medications.",
            ),
            (
                "Certificate of Coverage",
                "You may purchase",
                "individual coverage",
                "through the Health Insurance Marketplace.",
            ),
            ("Summary of Benefits", "This is not a Medicare Advantage plan."),
            ("Summary of Benefits", "Employer: Crumpler Cooperative", "2026 Formulary"),
        ],
    )
    def test_a_sentence_wrapped_over_lines_is_never_a_title(self, lines):
        assert coverage_kind(page(*lines)) == CoverageKind()

    @pytest.mark.parametrize(
        "lines",
        [
            (
                "Crumpler Cooperative",
                "2026 Employee Benefits Guide",
                "Medical Plan Monthly Contributions",
                "Employee Only Coverage $120",
                "Family Coverage $340",
                "Other Coverage Options",
                "For information about the Health Insurance Marketplace, visit HealthCare.gov.",
            ),
            (
                "Crumpler Cooperative",
                "2026 Summary of Benefits",
                "IMPORTANT NOTICE",
                "IF YOU ENROLL IN A MEDICARE ADVANTAGE PLAN",
                "THIS COVERAGE PAYS SECOND.",
            ),
            (
                "Crumpler Cooperative",
                "Summary of Benefits and Coverage",
                "Group number 12345",
                "COORDINATION WITH FEHB COVERAGE",
                "Benefits are coordinated with other coverage.",
            ),
            (
                "Crumpler Cooperative",
                "2026 Employee Benefits Handbook",
                "Contents",
                "Medical Benefits 3",
                "Prescription Drug List 7",
                "Dental Benefits 8",
            ),
            (
                "Crumpler Cooperative",
                "Welcome",
                "Contents",
                "Medical Benefits 3",
                "Prescription Drug List 7",
            ),
        ],
    )
    def test_tables_capitals_and_contents_are_never_titles(self, lines):
        assert coverage_kind(page(*lines)) == CoverageKind()


class TestCommonTitleForms:
    @pytest.mark.parametrize(
        "lines, kind",
        [
            (
                ("Your 2026 Prescription Drug List", "Essential 4-Tier"),
                CoverageKind(document_type="formulary"),
            ),
            (
                ("Summary of Benefits and Coverage", "Crumpler High Option", "FEHBP"),
                CoverageKind(plan_category="federal_employee"),
            ),
            (
                ("Evidence of Coverage", "Crumpler Health Medicare (Part C) HMO"),
                CoverageKind(plan_category="medicare_advantage"),
            ),
            (
                (
                    "Individual & Family",
                    "Health Insurance Policy",
                    "Sold off-exchange.",
                ),
                CoverageKind(plan_category="individual_off_exchange"),
            ),
            (
                ("Individual and Family Evidence of Coverage", "Off-Exchange"),
                CoverageKind(plan_category="individual_off_exchange"),
            ),
        ],
    )
    def test_each_is_read(self, lines, kind):
        assert coverage_kind(page(*lines)) == kind

    @pytest.mark.parametrize(
        "lines, kind",
        [
            (("May 2026 Formulary",), CoverageKind(document_type="formulary")),
            (
                ("2026 Formulary for the Gold Plan",),
                CoverageKind(document_type="formulary"),
            ),
            (
                (
                    "2026 Formulary",
                    "Federal Employees Health Benefits Program",
                    "Prescription Drug List",
                ),
                CoverageKind("formulary", "federal_employee"),
            ),
            (
                (
                    "2026 Federal Employee Program",
                    "Service Benefit Plan",
                    "Summary of Benefits and Coverage",
                ),
                CoverageKind(plan_category="federal_employee"),
            ),
            (
                ("2026 Evidence of Coverage", "Medicare", "Advantage (HMO)"),
                CoverageKind(plan_category="medicare_advantage"),
            ),
            (
                ("Family Health Insurance Policy", "Off-Exchange"),
                CoverageKind(plan_category="individual_off_exchange"),
            ),
            (
                (
                    "Individual Health Insurance Policy",
                    "This policy is purchased outside the Health Insurance Marketplace.",
                ),
                CoverageKind(plan_category="individual_off_exchange"),
            ),
        ],
    )
    def test_more_forms_are_read(self, lines, kind):
        assert coverage_kind(page(*lines)) == kind

    @pytest.mark.parametrize(
        "lines, kind",
        [
            (
                ("[Page 1]", "2026 Formulary", "Crumpler Health Mutual"),
                CoverageKind(document_type="formulary"),
            ),
            (
                (
                    "[Page 1]",
                    "Federal Employees Health Benefits Program",
                    "2026 Plan Brochure",
                ),
                CoverageKind(plan_category="federal_employee"),
            ),
            (
                (
                    "[Page 1]",
                    "Crumpler Medicare Advantage (HMO)",
                    "2026 Evidence of Coverage",
                ),
                CoverageKind(plan_category="medicare_advantage"),
            ),
            (
                ("2026 FORMULARY", "CRUMPLER HEALTH MUTUAL"),
                CoverageKind(document_type="formulary"),
            ),
        ],
    )
    def test_a_pdfs_page_marker_and_capitals_do_not_hide_a_title(self, lines, kind):
        assert coverage_kind(page(*lines)) == kind


class TestTheStandardCovers:
    """The public formats: a federal plan brochure's cover, and the
    government's model Evidence of Coverage for a Medicare Advantage plan."""

    FEDERAL_COVER = (
        "Crumpler Health Benefit Plan",
        "www.example.org",
        "2026",
        "A Fee-for-Service Plan with a Preferred Provider Organization",
        "IMPORTANT",
        "Rates: Back Cover",
        "Sponsored and administered by: The Crumpler Association",
        "Who may enroll in this Plan: All Federal employees",
        "RI 71-005",
        "Federal Employees Health Benefits Program",
    )

    def test_a_federal_brochures_cover_is_a_federal_plan(self):
        assert coverage_kind(page(*self.FEDERAL_COVER)) == CoverageKind(
            plan_category="federal_employee"
        )

    def test_its_brochure_number_and_carrier_line_are_enough(self):
        cover = [line for line in self.FEDERAL_COVER if "Federal" not in line]
        assert coverage_kind(page(*cover)).plan_category == "federal_employee"

    def test_its_cover_is_one_even_with_group_words_on_it(self):
        text = page(*self.FEDERAL_COVER, "Group number 12")
        assert coverage_kind(text).plan_category == "federal_employee"

    def test_its_cover_that_names_an_employer_is_left_alone(self):
        text = page(*self.FEDERAL_COVER, "Plan Sponsor: Crumpler Cooperative")
        assert coverage_kind(text) == CoverageKind()

    @pytest.mark.parametrize(
        "line",
        [
            "This plan is not part of the Federal Employees Health Benefits Program.",
            "If you are also covered under the Federal Employees Health Benefits "
            "Program, that plan pays first.",
            "Coordination with the Federal Employees Health Benefits Program",
        ],
    )
    def test_an_employers_page_about_federal_coverage_is_not_one(self, line):
        text = page("Benefits Guide", "Plan Sponsor: Crumpler Cooperative", line)
        assert coverage_kind(text) == CoverageKind()

    @pytest.mark.parametrize(
        "lines",
        [
            (
                "H1234_26EOC_C",
                "January 1 - December 31, 2026",
                "Evidence of Coverage:",
                "Your Medicare Health Benefits and Services and Prescription Drug Coverage",
                "as a Member of Crumpler Gold (HMO)",
            ),
            (
                "January 1 - December 31, 2026",
                "Evidence of Coverage:",
                "Your Medicare Health Benefits and Services as a Member of Crumpler Gold",
            ),
            ("R1234-001", "Evidence of Coverage", "Crumpler Regional (PPO)"),
        ],
    )
    def test_the_model_cover_is_medicare_advantage(self, lines):
        assert coverage_kind(page(*lines)) == CoverageKind(
            plan_category="medicare_advantage"
        )

    def test_a_stand_alone_drug_plans_cover_is_not(self):
        text = page(
            "S1234_26EOC_C",
            "Evidence of Coverage:",
            "Your Medicare Prescription Drug Coverage as a Member of Crumpler Rx (PDP)",
        )
        assert coverage_kind(text) == CoverageKind()

    def test_the_model_cover_with_an_employer_named_is_left_alone(self):
        text = page(
            "Evidence of Coverage:",
            "Your Medicare Health Benefits and Services as a Member of Crumpler Gold",
            "Plan Sponsor: Crumpler Cooperative",
        )
        assert coverage_kind(text) == CoverageKind()


def test_a_plain_plan_document_has_no_kind():
    assert coverage_kind(page("Summary of Benefits and Coverage")) == CoverageKind()


def test_text_with_nothing_in_it_has_no_kind():
    assert coverage_kind("") == CoverageKind()


class TestTheFirstPageEndsAtItsMarker:
    def test_a_short_cover_does_not_borrow_the_next_pages_heading(self):
        text = (
            "\n\n[Page 1]\nCrumpler Cooperative Gold Plan\n\n"
            "[Page 2]\nPrescription Drug List\n" + BODY
        )
        assert coverage_kind(text) == CoverageKind()

    def test_a_drug_list_on_page_two_does_not_count(self):
        text = "\n\n[Page 1]\nWelcome\n\n[Page 2]\n2026 Formulary\n" + BODY
        assert coverage_kind(text) == CoverageKind()

    def test_the_first_pages_own_title_still_counts(self):
        text = "\n\n[Page 1]\n2026 Formulary\n\n[Page 2]\nCrumpler Gold\n" + BODY
        assert coverage_kind(text) == CoverageKind(document_type="formulary")

    def test_the_first_page_is_the_text_before_the_second_marker(self):
        text = "\n\n[Page 1]\nWelcome\n\n[Page 2]\nFormulary\n"
        assert first_page(text) == "\n\n[Page 1]\nWelcome\n\n"

    def test_text_with_no_markers_is_read_to_the_bound(self):
        assert first_page(BODY) == BODY[:TITLE_CHARS]


class TestWhatOnceRelabelledAPlanThroughWork:
    """Each of these gave a kind before the rules were kept to the cover
    and the leading title; each must give none."""

    @pytest.mark.parametrize(
        "lines",
        [
            # An employer's plan that points at the federal program.
            (
                "Summary Plan Description",
                "Plan Sponsor: Crumpler Cooperative",
                "For information about the Federal Employees Health Benefits Program,",
                "visit OPM.",
            ),
            # A drug list as a section heading, not the leading title.
            (
                "Crumpler Cooperative",
                "2026 Employee Medical Benefits",
                "Formulary Changes",
            ),
            ("Crumpler Cooperative", "Gold PPO", "Formulary Changes"),
            # Medicare Advantage asked about, or as a group or retiree plan.
            ("Summary of Benefits", "What is a Medicare Advantage plan?"),
            (
                "Crumpler Gold (HMO)",
                "2026 Summary of Benefits",
                "What is a Medicare Advantage plan",
            ),
            (
                "Evidence of Coverage",
                "If your plan is a Medicare Advantage plan, it pays first.",
            ),
            (
                "Crumpler Cooperative Group Medicare Advantage (PPO)",
                "Evidence of Coverage",
            ),
            ("Employer Group Medicare Advantage (PPO)", "Evidence of Coverage"),
            (
                "Evidence of Coverage",
                "For retirees of Crumpler Cooperative",
                "Crumpler Gold (HMO) is a Medicare Advantage plan.",
            ),
            (
                "Evidence of Coverage",
                "Coverage through your former employer",
                "Crumpler Gold (HMO) is a Medicare Advantage plan.",
            ),
            # Retiree wording anywhere on the page.
            (
                "2026 Summary of Benefits",
                "Medicare Advantage (PPO)",
                "For Retired Employees and Their Dependents",
            ),
            (
                "Retired Employees Health Program",
                "2026 Evidence of Coverage",
                "Crumpler Gold (HMO) is a Medicare Advantage plan.",
            ),
            ("2026 Retiree Medicare Advantage (PPO)", "Evidence of Coverage"),
            (
                "Crumpler County Employees' Retirement System",
                "Evidence of Coverage",
                "Medicare Advantage (PPO)",
            ),
            # A contribution tier and the employer's Marketplace notice.
            (
                "2026 Employee Benefits Guide",
                "Monthly Contributions",
                "Individual Coverage",
                "$120/month",
                "Health Insurance Marketplace Notice",
            ),
            (
                "Monthly Contributions",
                "Individual Coverage",
                "Sold on the Health Insurance Marketplace.",
            ),
            ("Individual Coverage", "Sold on the Health Insurance Marketplace."),
            (
                "Health Insurance Marketplace Coverage Options",
                "Individual Health Policy",
                "Sold on the Health Insurance Marketplace.",
            ),
            # Marketplace words that are not beside the policy's title.
            (
                "Individual Health Policy",
                "Crumpler Health Mutual",
                "Sold on the Health Insurance Marketplace.",
            ),
            # An employee benefits title rules out every kind.
            ("Employee Benefits Guide", "Federal Employees Health Benefits Program"),
            ("2026 Employee Benefits", "Prescription Drug List"),
        ],
    )
    def test_it_gives_no_kind(self, lines):
        assert coverage_kind(page(*lines)) == CoverageKind()

    def test_the_federal_programs_name_is_no_employee_benefits_title(self):
        text = page("Federal Employees Health Benefits Program", "2026 Plan Brochure")
        assert coverage_kind(text) == CoverageKind(plan_category="federal_employee")
