"""Unit tests for the regulator escalation packet feature."""

import json
import re
from unittest.mock import AsyncMock, patch

from asgiref.sync import async_to_sync
from django.test import TestCase, Client, override_settings
from django.utils import timezone
from django.urls import reverse

from fighthealthinsurance.common_view_logic import (
    EscalationPacketHelper,
    get_denial_for_action,
)
from fighthealthinsurance.escalation_addresses import (
    DOL_EBSA_NAME,
    RECIPIENT_DOI,
    RECIPIENT_DOL_EBSA,
    RECIPIENT_MEDICAL_DIRECTOR,
    APPEAL_LEVEL_FINAL,
    APPEAL_LEVEL_FIRST,
    APPEAL_LEVEL_SECOND,
    EscalationRecipient,
    appeal_level,
    get_recipients_for_denial,
    public_plan_overseer,
    regulator_escalation_reasons,
)
from fighthealthinsurance.generate_regulator_letter import (
    make_regulator_letter_prompt,
)
from fighthealthinsurance.ml import denial_triage
from fighthealthinsurance.models import Denial, RegulatorEscalation
from fighthealthinsurance.state_help import StateHelp
from tests.back_links import back_link

CALIFORNIA_DATA = {
    "slug": "california",
    "name": "California",
    "abbreviation": "CA",
    "insurance_department": {
        "name": "California Department of Insurance",
        "url": "https://www.insurance.ca.gov/",
        "phone": "916-492-3500",
        "consumer_line": "800-927-4357",
        "complaint_url": "https://cdi.ca.gov/complaint",
    },
    "consumer_assistance": {
        "cap_name": "CHA",
    },
    "medicaid": {
        "agency_name": "DHCS",
    },
    "external_review": {"available": True, "info_url": "https://example.com"},
}


class _FakeDenial:
    """Lightweight stand-in for Denial when tests don't need DB."""

    def __init__(
        self,
        state="CA",
        insurance_company="Aetna",
        regulator=None,
        is_tpa=False,
        denial_text="Service denied because not medically necessary.",
        procedure="MRI",
        diagnosis="Lower back pain",
        claim_id="CLAIM123",
        plan_id="PLAN9",
        qa_context="",
        urgent=False,
        denial_types=(),
        plan_sources=(),
    ):
        self.your_state = state
        self.state = state
        self.insurance_company = insurance_company
        self.insurance_company_obj = (
            type("ICO", (), {"is_tpa": is_tpa, "name": insurance_company})()
            if insurance_company
            else None
        )
        self.regulator = regulator
        self.denial_text = denial_text
        self.procedure = procedure
        self.diagnosis = diagnosis
        self.claim_id = claim_id
        self.plan_id = plan_id
        self.qa_context = qa_context
        self.use_external = False
        self.urgent = urgent

        class _PlanSourceManager:
            def all(self):
                return [type("PS", (), {"name": name})() for name in plan_sources]

        self.plan_source = _PlanSourceManager()

        class _DenialTypeManager:
            def all(self):
                return [type("DT", (), {"name": name})() for name in denial_types]

        self.denial_type = _DenialTypeManager()


def _fake_regulator(name, alt_name="", regex=None):
    """A stand-in Regulator; its regex is its name unless given (empty for
    one the model inferred), compiled as the RegexField would."""
    pattern = name if regex is None else regex
    return type(
        "Reg",
        (),
        {
            "alt_name": alt_name,
            "name": name,
            "regex": re.compile(pattern, re.IGNORECASE),
            "negative_regex": re.compile(""),
        },
    )()


def _make_ico(**overrides):
    """Build a stand-in matched ``InsuranceCompany`` object for recipient tests.

    Defaults model a plain (non-TPA) carrier with no appeal-routing info;
    pass keyword overrides for the fields a given test exercises.
    """
    attrs = {
        "is_tpa": False,
        "name": "Aetna",
        "appeal_address": "",
        "appeal_phone_number": "",
        "member_services_url": "",
        "website": "",
    }
    attrs.update(overrides)
    return type("ICO", (), attrs)()


class EscalationAddressesTest(TestCase):
    """Recipient assembly logic."""

    @patch("fighthealthinsurance.escalation_addresses.get_state_help_by_abbreviation")
    def test_recipients_with_state_includes_doi_and_medical_director(self, mock_state):
        mock_state.return_value = StateHelp(CALIFORNIA_DATA)
        denial = _FakeDenial(state="CA", insurance_company="Aetna")
        recipients = get_recipients_for_denial(denial)
        types = [r.recipient_type for r in recipients]
        self.assertIn("doi", types)
        self.assertIn("medical_director", types)
        self.assertNotIn("dol_ebsa", types)

        doi = next(r for r in recipients if r.recipient_type == "doi")
        self.assertEqual(doi.name, "California Department of Managed Health Care")
        self.assertTrue(doi.extra["external_review_available"])

    def test_recipients_without_state_still_includes_medical_director(self):
        denial = _FakeDenial(state="", insurance_company="Cigna")
        recipients = get_recipients_for_denial(denial)
        types = [r.recipient_type for r in recipients]
        self.assertEqual(types, ["medical_director"])
        self.assertIn("Cigna", recipients[0].name)

    @patch("fighthealthinsurance.escalation_addresses.get_state_help_by_abbreviation")
    def test_doi_recipient_includes_consumer_phone_number(self, mock_state):
        mock_state.return_value = StateHelp(CALIFORNIA_DATA)
        denial = _FakeDenial(
            state="CA",
            denial_text="You may contact the California Department of Insurance.",
        )
        recipients = get_recipients_for_denial(denial)
        doi = next(r for r in recipients if r.recipient_type == "doi")
        self.assertEqual(doi.phone, "800-927-4357")

    @patch("fighthealthinsurance.escalation_addresses.get_state_help_by_abbreviation")
    def test_doi_recipient_links_the_complaint_page(self, mock_state):
        mock_state.return_value = StateHelp(CALIFORNIA_DATA)
        denial = _FakeDenial(
            state="CA",
            denial_text="You may contact the California Department of Insurance.",
        )
        doi = get_recipients_for_denial(denial)[0]
        self.assertEqual(doi.url, "https://cdi.ca.gov/complaint")

    def test_state_regulators_never_show_a_web_page_as_an_address(self):
        for state in ("CA", "NY", "TX"):
            with self.subTest(state=state):
                doi = get_recipients_for_denial(_FakeDenial(state=state))[0]
                self.assertEqual(doi.address, "")

    def test_medical_director_uses_insurer_appeal_contact_info(self):
        denial = _FakeDenial(state="", insurance_company="Aetna")
        denial.insurance_company_obj = _make_ico(
            appeal_address="Aetna Appeals\nPO Box 14463\nLexington, KY 40512",
            appeal_phone_number="1-800-872-3862",
            member_services_url="https://www.aetna.com/contact-us.html",
            website="https://www.aetna.com/",
        )
        recipients = get_recipients_for_denial(denial)
        md = next(r for r in recipients if r.recipient_type == "medical_director")
        self.assertEqual(md.phone, "1-800-872-3862")
        self.assertTrue(md.address.startswith("Medical Director\n"))
        self.assertIn("PO Box 14463", md.address)
        self.assertEqual(md.url, "https://www.aetna.com/contact-us.html")

    def test_medical_director_falls_back_to_insurer_website_url(self):
        denial = _FakeDenial(state="", insurance_company="Aetna")
        denial.insurance_company_obj = _make_ico(website="https://www.aetna.com/")
        recipients = get_recipients_for_denial(denial)
        md = next(r for r in recipients if r.recipient_type == "medical_director")
        self.assertEqual(md.url, "https://www.aetna.com/")

    def test_medical_director_keeps_placeholder_without_matched_insurer(self):
        denial = _FakeDenial(state="", insurance_company="Cigna")
        denial.insurance_company_obj = None
        recipients = get_recipients_for_denial(denial)
        md = next(r for r in recipients if r.recipient_type == "medical_director")
        self.assertEqual(md.phone, "")
        self.assertIn("[Insurance company mailing address", md.address)

    def test_medical_director_drops_non_http_insurer_url(self):
        """Recipient URLs become clickable links, so schemes other than
        http(s) must be dropped at construction."""
        denial = _FakeDenial(state="", insurance_company="Aetna")
        denial.insurance_company_obj = _make_ico(
            member_services_url="javascript:alert(1)"
        )
        recipients = get_recipients_for_denial(denial)
        md = next(r for r in recipients if r.recipient_type == "medical_director")
        self.assertEqual(md.url, "")

    def test_erisa_branch_via_tpa_flag_adds_dol_ebsa(self):
        denial = _FakeDenial(
            state="",
            insurance_company="UnitedHealthcare",
            is_tpa=True,
        )
        recipients = get_recipients_for_denial(denial)
        types = [r.recipient_type for r in recipients]
        self.assertIn("dol_ebsa", types)
        ebsa = next(r for r in recipients if r.recipient_type == "dol_ebsa")
        self.assertEqual(ebsa.name, DOL_EBSA_NAME)

    def test_erisa_branch_via_regulator_alt_name_adds_dol_ebsa(self):
        regulator = type("Reg", (), {"alt_name": "ERISA"})()
        denial = _FakeDenial(state="", regulator=regulator, insurance_company="X")
        recipients = get_recipients_for_denial(denial)
        types = [r.recipient_type for r in recipients]
        self.assertIn("dol_ebsa", types)


def _recipient_types(**kwargs):
    return {
        r.recipient_type for r in get_recipients_for_denial(_FakeDenial(**kwargs))
    }


class RecipientRoutingByPlanTest(TestCase):
    """Which regulators a plan's own kind brings in, with a state on file."""

    def test_regulators_by_plan_source(self):
        # The names are the PlanSource fixture's.
        expected = {
            "Employer -- Private": {"doi", "dol_ebsa"},
            "Union": {"doi", "dol_ebsa"},
            "Employer -- State Government": {"doi"},
            "Employer -- Other Government": {"doi"},
            "State Marketplace / Affordable Care Act": {"doi"},
            "Other Group": {"doi"},
            "Other": {"doi"},
            "Don't know": {"doi"},
            "Medicare Advantage": set(),
            "Medicare Regular": set(),
            "Medicaid": set(),
            "Employer -- Federal Government": set(),
            "Veterans Affairs": set(),
        }
        for source, regulators in expected.items():
            with self.subTest(source=source):
                self.assertEqual(
                    _recipient_types(state="NY", plan_sources=(source,)),
                    regulators | {"medical_director"},
                )

    def test_a_self_funded_employer_plan_skips_the_state(self):
        types = _recipient_types(
            state="NY", is_tpa=True, plan_sources=("Employer -- Private",)
        )
        self.assertEqual(types, {"medical_director", "dol_ebsa"})

    def test_an_administrator_alone_keeps_the_state(self):
        self.assertIn("doi", _recipient_types(state="NY", is_tpa=True))

    def test_a_government_plan_with_an_administrator_is_not_erisa(self):
        types = _recipient_types(
            state="NY", is_tpa=True, plan_sources=("Employer -- State Government",)
        )
        self.assertNotIn("dol_ebsa", types)

    def test_erisa_in_the_letter_does_not_override_medicare(self):
        types = _recipient_types(
            state="NY",
            regulator=_fake_regulator("DOL", alt_name="ERISA"),
            plan_sources=("Medicare Advantage",),
        )
        self.assertEqual(types, {"medical_director"})

    def test_medicare_beside_an_employer_plan_keeps_the_state(self):
        types = _recipient_types(
            state="NY", plan_sources=("Medicare Regular", "Employer -- Private")
        )
        self.assertIn("doi", types)

    def test_a_tricare_regulator_skips_the_state(self):
        regulator = _fake_regulator("Defense Health Agency", alt_name="TRICARE")
        self.assertNotIn("doi", _recipient_types(state="NY", regulator=regulator))

    def test_an_administrator_does_not_hide_a_federal_program(self):
        regulator = _fake_regulator("Defense Health Agency", alt_name="TRICARE")
        types = _recipient_types(state="NY", regulator=regulator, is_tpa=True)
        self.assertEqual(types, {"medical_director"})

    def test_a_cms_regulator_alone_keeps_the_state(self):
        regulator = _fake_regulator("Centers for Medicare", alt_name="CMS")
        self.assertIn("doi", _recipient_types(state="NY", regulator=regulator))

    def test_tricare_overseer_has_its_website(self):
        regulator = _fake_regulator("Defense Health Agency", alt_name="TRICARE")
        overseer = public_plan_overseer(_FakeDenial(regulator=regulator))
        self.assertEqual(overseer.website, "https://tricare.mil/appeals")

    def test_a_federal_employee_plan_overseer_links_the_disputed_claims_page(self):
        overseer = public_plan_overseer(
            _FakeDenial(plan_sources=("Employer -- Federal Government",))
        )
        self.assertEqual(
            overseer.website,
            "https://www.opm.gov/healthcare-insurance/healthcare/"
            "consumer-protections/#url=Disputed-Claims",
        )

    def test_medicare_overseer_links_medicares_own_appeals_page(self):
        for source in ("Medicare Advantage", "Medicare Regular"):
            with self.subTest(source=source):
                overseer = public_plan_overseer(_FakeDenial(plan_sources=(source,)))
                self.assertEqual(
                    overseer.website,
                    "https://www.medicare.gov/providers-services/"
                    "claims-appeals-complaints",
                )

    def test_medicaid_overseer_is_the_state_agency(self):
        overseer = public_plan_overseer(
            _FakeDenial(state="CA", plan_sources=("Medicaid",))
        )
        self.assertEqual(overseer.alt_name, "CA Medicaid")


class CaliforniaRegulatorTest(TestCase):
    DMHC = "California Department of Managed Health Care"
    CDI = "California Department of Insurance"

    def _name(self, **kwargs):
        recipients = get_recipients_for_denial(_FakeDenial(state="CA", **kwargs))
        return next(r.name for r in recipients if r.recipient_type == "doi")

    def test_the_letter_naming_the_cdi_decides(self):
        self.assertEqual(self._name(denial_text=f"Contact the {self.CDI}."), self.CDI)

    def test_the_letter_naming_the_cdi_in_capitals_decides(self):
        text = f"CONTACT THE {self.CDI.upper()}."
        self.assertEqual(self._name(denial_text=text), self.CDI)

    def test_a_linked_cdi_regulator_decides_when_the_letter_does_not(self):
        regulator = _fake_regulator(self.CDI, alt_name="CDI")
        self.assertEqual(self._name(regulator=regulator), self.CDI)

    def test_the_letter_wins_over_the_linked_regulator(self):
        regulator = _fake_regulator(self.CDI, alt_name="CDI")
        name = self._name(regulator=regulator, denial_text="Call the DMHC.")
        self.assertEqual(name, self.DMHC)

    def test_a_c_difficile_infection_is_not_the_department(self):
        self.assertEqual(self._name(denial_text="Treatment for CDI."), self.DMHC)


class RegulatorEscalationReasonsTest(TestCase):
    """What makes the appeal pages say a regulator should hear about a denial:
    internal appeals done, or urgent care that needs a parallel complaint."""

    def test_a_plain_first_denial_gives_no_reason(self):
        denial = _FakeDenial(
            state="", denial_text="The service is not medically necessary."
        )
        self.assertEqual(regulator_escalation_reasons(denial), [])

    def test_a_first_medical_necessity_denial_of_prep_gives_no_reason(self):
        """The reported case: PrEP is tagged Preventive Care from the kind of
        care alone; a first-level medical-necessity denial is an appeal, not
        yet a regulator case."""
        denial = _FakeDenial(
            state="",
            procedure="PrEP",
            denial_text=(
                "Your request for prep has been denied as not medically "
                "necessary."
            ),
            denial_types=("Preventive Care",),
        )
        self.assertEqual(regulator_escalation_reasons(denial), [])

    def test_an_appeal_upheld_once_is_not_yet_a_reason(self):
        """Most plans have a second internal level, so one upheld appeal is
        still a job for the next appeal."""
        denial = _FakeDenial(
            state="",
            denial_text="After review we have upheld our original decision.",
        )
        self.assertEqual(regulator_escalation_reasons(denial), [])

    def test_a_final_adverse_benefit_determination_is_a_reason(self):
        denial = _FakeDenial(
            state="", denial_text="This is our final adverse benefit determination."
        )
        reasons = regulator_escalation_reasons(denial)
        self.assertEqual(len(reasons), 1)
        self.assertIn("final decision on your internal appeals", reasons[0])

    def test_later_level_appeals_decided_are_a_reason(self):
        for text in (
            "Your second level appeal has been reviewed and the denial stands.",
            "We reviewed your level 2 appeal and the denial is upheld.",
            "We decided your third-level appeal and the denial stands.",
            "You have exhausted all internal appeals.",
        ):
            with self.subTest(text=text):
                denial = _FakeDenial(state="", denial_text=text)
                self.assertTrue(regulator_escalation_reasons(denial))

    def test_a_later_level_named_without_a_decision_is_not_a_reason(self):
        for text in (
            "You have the right to request a third-level appeal within 60 days.",
            "You have the right to a second level appeal of this decision.",
            "We have received your third-level appeal and it is under review.",
            "Your second level appeal is pending; a decision will follow.",
            "We will review your second-level appeal and make a decision within 30 days.",
            "Your internal appeals have not been exhausted.",
            "After all internal appeals have been exhausted, you may request an external review.",
            "We denied your first-level appeal; we received your second-level appeal.",
            "Your second-level appeal concerns our original denial decision and is being processed.",
            "This responds to your third-level appeal.",
            "Your level 1 appeal has been denied and a level 2 appeal is available within 60 days.",
            "We denied your first-level appeal, and a second-level appeal is available.",
            "Your first-level appeal was denied, and your second-level appeal, which is pending, will be decided next month.",
        ):
            with self.subTest(text=text):
                denial = _FakeDenial(state="", denial_text=text)
                self.assertEqual(regulator_escalation_reasons(denial), [])

    def test_exhaustion_as_a_prerequisite_is_not_a_reason(self):
        for text in (
            "This is not medically necessary. You may appeal this decision within 180 days. External review is available after internal appeals are exhausted.",
            "External review is available only after internal appeals have been exhausted.",
            "Before requesting external review, internal appeals must be exhausted.",
            "Typically, internal appeals must be exhausted before external review.",
            "You are not required to have exhausted your appeals before contacting the Department.",
            "Your plan requires that internal appeals be exhausted prior to filing a lawsuit.",
            "Upon a final adverse determination, you may request an external review.",
            "Following a final adverse benefit determination, you can request external review.",
            "A final adverse determination is required to request external review.",
            "You must obtain a final adverse determination to request external review.",
            "A final adverse determination is a prerequisite for external review.",
            "A final adverse determination must be obtained before you request external review.",
            "State rules require that you notify the Department of a final adverse determination.",
            "You are required to notify the Department of a final adverse determination.",
            "State rules require that we notify you of a final adverse determination.",
            "State rules require that we notify you of your appeal rights and obtain a final adverse determination to request external review.",
            "State rules require that we notify you of your appeal rights and your application is incomplete without a final adverse determination.",
            "We are required to inform you that your appeal was denied or that this is our final adverse determination.",
        ):
            with self.subTest(text=text):
                denial = _FakeDenial(state="", denial_text=text)
                self.assertEqual(regulator_escalation_reasons(denial), [])

    def test_a_final_determination_after_an_opening_phrase_is_a_reason(self):
        for text in (
            "After careful review, this is our final adverse determination.",
            "We upheld our first-level decision and denied your second-level appeal.",
            "As required by law, this is our final adverse determination.",
            "We are required to inform you that this is our final adverse determination.",
            "The law requires that we tell you this is our final adverse determination.",
            "We are required to notify you that your internal appeals are exhausted.",
            "We are required to inform you that your appeal was denied and this is our final adverse determination.",
            "We are required to notify you of your final adverse determination: your appeal was denied.",
        ):
            with self.subTest(text=text):
                denial = _FakeDenial(state="", denial_text=text)
                self.assertTrue(regulator_escalation_reasons(denial))

    def test_more_ways_to_say_the_internal_appeals_are_done(self):
        for text in (
            "All available internal appeals have been exhausted.",
            "Your second-level appeal has concluded; the decision is upheld.",
            "We received and denied your second-level appeal.",
            "Your second-level appeal was denied and we will mail you the written decision.",
            "We denied your second-level appeal; you can request an external review.",
            "Your first-level appeal was denied, and your second-level appeal was denied, and you can request external review.",
            "Your first-level appeal was denied, and your second-level appeal was denied, and your external review is pending.",
            "After review of your second level appeal we have once again upheld the denial; this is our final decision.",
            "We have once again reached our final adverse determination.",
        ):
            with self.subTest(text=text):
                denial = _FakeDenial(state="", denial_text=text)
                self.assertTrue(regulator_escalation_reasons(denial))

    def test_a_final_decision_at_this_level_is_not_the_end(self):
        denial = _FakeDenial(
            state="",
            denial_text=(
                "This is our final decision at this level. You may request a "
                "second level appeal within 60 days."
            ),
        )
        self.assertEqual(regulator_escalation_reasons(denial), [])

    def test_appeals_exhausted_in_a_rights_notice_is_not_a_reason(self):
        denial = _FakeDenial(
            state="",
            denial_text="Once your internal appeals are exhausted, you may ask for an external review.",
        )
        self.assertEqual(regulator_escalation_reasons(denial), [])

    def test_not_considered_a_final_decision_is_negated(self):
        denial = _FakeDenial(
            state="", denial_text="This is not considered a final decision."
        )
        self.assertEqual(regulator_escalation_reasons(denial), [])

    def test_not_yet_a_final_decision_is_negated(self):
        denial = _FakeDenial(
            state="", denial_text="This is not yet a final decision."
        )
        self.assertEqual(regulator_escalation_reasons(denial), [])

    def test_a_rights_notice_about_later_levels_is_not_a_reason(self):
        """A first denial's rights notice uses the same words about what
        could happen next (the triage fixture's letter is one)."""
        denial = _FakeDenial(
            state="",
            denial_text=(
                "The MRI was denied as not medically necessary. You have the "
                "right to appeal. If our decision is upheld you may request "
                "a second level appeal or an external review by 10/15/2026. "
                "Once you have exhausted your internal appeals, you will "
                "receive a final adverse determination letter."
            ),
        )
        self.assertEqual(regulator_escalation_reasons(denial), [])

    def test_a_conditional_sentence_does_not_shield_the_next_one(self):
        denial = _FakeDenial(
            state="",
            denial_text=(
                "If you disagree you may contact us. This is our final "
                "adverse determination."
            ),
        )
        self.assertTrue(regulator_escalation_reasons(denial))

    def test_a_negated_final_decision_is_not_a_reason(self):
        denial = _FakeDenial(state="", denial_text="This is not a final decision.")
        self.assertEqual(regulator_escalation_reasons(denial), [])

    def test_the_external_review_rights_notice_alone_is_not_a_reason(self):
        """Every first-level denial carries this notice, so it says nothing
        about where the person is in the process."""
        denial = _FakeDenial(
            state="",
            denial_text=(
                "You may have the right to an external review by an "
                "independent review organization within four months."
            ),
        )
        self.assertEqual(regulator_escalation_reasons(denial), [])

    def test_a_rights_notice_naming_the_final_determination_is_not_a_reason(
        self,
    ):
        """Required rights notices on a first denial name "the final adverse
        determination" as the thing a right applies to."""
        for notice in (
            "You have the right to bring a civil action under section 502(a) "
            "of ERISA following a final adverse benefit determination on "
            "review.",
            "You have the right to request an external review of a final "
            "adverse determination.",
            "The MRI was denied as not medically necessary. You have the "
            "right to an independent external review of the final adverse "
            "benefit determination.",
        ):
            with self.subTest(notice=notice):
                denial = _FakeDenial(state="", denial_text=notice)
                self.assertEqual(regulator_escalation_reasons(denial), [])

    def test_a_final_determination_given_as_the_reason_for_a_right_is_a_reason(
        self,
    ):
        denial = _FakeDenial(
            state="",
            denial_text=(
                "You can seek external review because this is our final "
                "adverse determination."
            ),
        )
        self.assertTrue(regulator_escalation_reasons(denial))

    def test_a_final_determination_after_now_that_is_a_reason(self):
        denial = _FakeDenial(
            state="",
            denial_text=(
                "You can seek external review now that this is our final "
                "adverse determination."
            ),
        )
        self.assertTrue(regulator_escalation_reasons(denial))

    def test_a_final_determination_followed_by_a_rights_notice_is_a_reason(
        self,
    ):
        denial = _FakeDenial(
            state="",
            denial_text=(
                "This is our final adverse determination. You have the right "
                "to request an external review."
            ),
        )
        self.assertTrue(regulator_escalation_reasons(denial))

    def test_urgent_care_is_a_reason(self):
        denial = _FakeDenial(state="", urgent=True)
        reasons = regulator_escalation_reasons(denial)
        self.assertEqual(len(reasons), 1)
        self.assertIn("in parallel with your appeal", reasons[0])

    def test_supporting_signals_alone_are_not_a_reason(self):
        """A named regulator, an ERISA plan and a policed denial type say who
        to write to, not that it is time to."""
        denial = _FakeDenial(
            state="",
            regulator=_fake_regulator("Texas Department of Insurance"),
            denial_text="Contact the Texas Department of Insurance with questions.",
            is_tpa=True,
            denial_types=("Pre-Existing Condition",),
        )
        self.assertEqual(regulator_escalation_reasons(denial), [])

    def test_a_regulator_named_in_the_letter_supports_an_urgent_denial(self):
        denial = _FakeDenial(
            state="",
            urgent=True,
            regulator=_fake_regulator("Texas Department of Insurance"),
            denial_text="Contact the Texas Department of Insurance with questions.",
        )
        reasons = regulator_escalation_reasons(denial)
        self.assertTrue(
            any("Texas Department of Insurance" in r for r in reasons), reasons
        )

    def test_a_regulator_the_model_inferred_is_not_said_to_be_named(self):
        """The model links a regulator the letter never names (no regex
        match): that is a guess about the plan, not a reason from the letter."""
        regulator = _fake_regulator("Texas Department of Insurance", regex="")
        denial = _FakeDenial(state="", urgent=True, regulator=regulator)
        self.assertEqual(len(regulator_escalation_reasons(denial)), 1)

    def test_a_regulator_row_without_a_regex_is_named_when_its_name_is_in_the_letter(
        self,
    ):
        """The state rows the model's answer creates carry no regex; the
        letter naming one is still the letter naming it."""
        regulator = _fake_regulator("Texas Department of Insurance", regex="")
        denial = _FakeDenial(
            state="",
            urgent=True,
            regulator=regulator,
            denial_text="You may contact the Texas  Department of\nInsurance.",
        )
        reasons = regulator_escalation_reasons(denial)
        self.assertTrue(
            any("Texas Department of Insurance" in r for r in reasons), reasons
        )

    def test_first_denial_rights_notices_do_not_count_as_upheld(self):
        for text in (
            "You have the right to appeal our initial determination within 180 days.",
            "To appeal our initial decision, send a letter to the address below.",
            "This notice explains your rights to appeal our original decision.",
            "You can ask us to review our initial determination.",
            "We cannot affirm our original decision without more records.",
            "We can\u2019t uphold the denial on this record.",
        ):
            with self.subTest(text=text):
                denial = _FakeDenial(state="", urgent=True, denial_text=text)
                self.assertEqual(len(regulator_escalation_reasons(denial)), 1)

    def test_an_upheld_appeal_supports_an_urgent_denial(self):
        for text in (
            "Upon review, our initial determination stands.",
            "We are maintaining our original denial.",
            "Our original decision to deny coverage has been upheld.",
            "After review, our original decision is unchanged.",
            "We reviewed your appeal. Our decision is upheld.",
        ):
            with self.subTest(text=text):
                denial = _FakeDenial(state="", urgent=True, denial_text=text)
                reasons = regulator_escalation_reasons(denial)
                self.assertTrue(
                    any("denied once" in r for r in reasons), reasons
                )

    def test_a_tpa_plan_brings_in_the_department_of_labor_when_urgent(self):
        denial = _FakeDenial(state="", urgent=True, is_tpa=True)
        reasons = regulator_escalation_reasons(denial)
        self.assertTrue(any("Department of Labor" in r for r in reasons), reasons)

    def test_a_denial_type_regulators_police_supports_a_final_denial(self):
        denial = _FakeDenial(
            state="",
            denial_text="This is our final adverse determination.",
            denial_types=("Pre-Existing Condition",),
        )
        reasons = regulator_escalation_reasons(denial)
        self.assertTrue(any("pre-existing condition" in r for r in reasons), reasons)

    def test_preventive_care_is_never_a_supporting_reason(self):
        denial = _FakeDenial(
            state="", urgent=True, denial_types=("Preventive Care",)
        )
        self.assertEqual(len(regulator_escalation_reasons(denial)), 1)

    def test_every_signal_present_gives_one_reason_each(self):
        regulator = _fake_regulator("DOL", alt_name="ERISA", regex="ERISA")
        denial = _FakeDenial(
            state="",
            denial_text="This is our final adverse determination. See your ERISA rights.",
            regulator=regulator,
            urgent=True,
            denial_types=("Pre-Existing Condition",),
        )
        # final, urgent, named regulator, ERISA, pre-existing condition.
        self.assertEqual(len(regulator_escalation_reasons(denial)), 5)


class AppealLevelTest(TestCase):
    """Which internal appeal level the follow-up emails name, read from the
    denial letter: an appeal of a first denial is first-level, an appeal of
    a letter that already turned one down is second-level, and a letter
    ending the internal appeals is final (external review is next now)."""

    def test_a_plain_first_denial_is_a_first_level_appeal(self):
        denial = _FakeDenial(denial_text="The service is not medically necessary.")
        self.assertEqual(appeal_level(denial), APPEAL_LEVEL_FIRST)

    def test_a_first_denial_naming_later_appeal_rights_is_still_first_level(self):
        denial = _FakeDenial(
            denial_text=(
                "Your request is denied. You have the right to a second level "
                "appeal of this decision. Upon a final adverse determination, "
                "you may request an external review."
            )
        )
        self.assertEqual(appeal_level(denial), APPEAL_LEVEL_FIRST)

    def test_an_appeal_upheld_once_makes_the_next_one_second_level(self):
        denial = _FakeDenial(
            denial_text="After review we have upheld our original decision."
        )
        self.assertEqual(appeal_level(denial), APPEAL_LEVEL_SECOND)

    def test_internal_appeals_done_is_final_not_second_level(self):
        for text in (
            "This is our final adverse benefit determination.",
            "You have exhausted all internal appeals.",
            "Your second level appeal has been reviewed and the denial stands.",
        ):
            with self.subTest(text=text):
                denial = _FakeDenial(denial_text=text)
                self.assertEqual(appeal_level(denial), APPEAL_LEVEL_FINAL)

    def test_a_denied_first_level_appeal_makes_the_next_one_second_level(self):
        for text in (
            "Your first-level appeal was denied. You may request a second-level appeal.",
            "We denied your appeal.",
            "Your level 1 appeal has been denied and a level 2 appeal is available within 60 days.",
        ):
            with self.subTest(text=text):
                denial = _FakeDenial(denial_text=text)
                self.assertEqual(appeal_level(denial), APPEAL_LEVEL_SECOND)

    def test_an_appeal_that_may_be_denied_is_still_first_level(self):
        denial = _FakeDenial(
            denial_text=(
                "Your request was denied. If your appeal is denied, you may "
                "request external review."
            )
        )
        self.assertEqual(appeal_level(denial), APPEAL_LEVEL_FIRST)

    def test_a_refused_expedite_or_a_rule_about_appeals_is_still_first_level(self):
        for text in (
            "Your request for an expedited appeal is denied. Your appeal will "
            "be processed under the standard timeframe.",
            "Your request to expedite your appeal has been denied. We will "
            "decide your appeal within 30 days.",
            "The service is not medically necessary. Late appeals are denied.",
            "Your request for an expedited review of your appeal has been "
            "denied. We will decide your appeal within 30 days.",
            "Your request to expedite the review of your appeal has been denied.",
            "Your request for expedited handling of your appeal was denied "
            "because your condition is not urgent.",
            "Your request to expedite processing of the appeal is denied.",
            "Your request to expedite  your appeal is denied.",
            "Your request to expedite\nyour appeal is denied.",
            "Your expedited review request for your appeal has been denied.",
            "Your request for an expedited decision on your appeal has been denied.",
            "Your request for an\nexpedited review of your appeal has been denied.",
            "Your request for an expedited review of\nyour appeal has been denied.",
        ):
            with self.subTest(text=text):
                denial = _FakeDenial(denial_text=text)
                self.assertEqual(appeal_level(denial), APPEAL_LEVEL_FIRST)

    def test_a_denied_appeal_beside_an_expedite_request_is_second_level(self):
        for text in (
            "We granted your request to expedite, and your appeal was denied.",
            "Following your request for an expedited appeal, we denied your appeal.",
            "Following your request for an expedited appeal we denied your appeal.",
            "Expedited Appeal Request Decision - Your appeal was denied.",
            "Expedited Appeal Request\nYour appeal was denied.",
            "In response to your expedited appeal request your appeal has been denied.",
        ):
            with self.subTest(text=text):
                denial = _FakeDenial(denial_text=text)
                self.assertEqual(appeal_level(denial), APPEAL_LEVEL_SECOND)

    def test_rights_for_after_an_appeal_is_denied_are_still_first_level(self):
        for notice in (
            "You can ask for an external review after your appeal is denied.",
            "After your appeal has been denied you can ask for an external review.",
            "When your appeal is denied in whole or in part, we will send you a "
            "letter explaining external review.",
            "You have the right to an external review when your appeal is denied.",
            "You must wait until your appeal is denied before requesting a hearing.",
            "You can request a State Fair Hearing after the appeal is denied.",
            "You can ask for an external review after\nthis appeal is denied.",
        ):
            with self.subTest(notice=notice):
                denial = _FakeDenial(
                    denial_text=f"We have denied your request for an MRI. {notice}"
                )
                self.assertEqual(appeal_level(denial), APPEAL_LEVEL_FIRST)

    def test_a_denial_after_something_else_still_counts(self):
        for text, level in (
            ("After careful review, your appeal is denied.", APPEAL_LEVEL_SECOND),
            (
                "After your first-level appeal was denied, you asked us to look again.",
                APPEAL_LEVEL_SECOND,
            ),
            (
                "After second-level review, the denial is upheld.",
                APPEAL_LEVEL_FINAL,
            ),
        ):
            with self.subTest(text=text):
                denial = _FakeDenial(denial_text=text)
                self.assertEqual(appeal_level(denial), level)

    def test_a_later_level_appeal_not_yet_decided_is_not_final(self):
        for text in (
            "Your second-level appeal has not been decided.",
            "Your second-level appeal has not yet been decided.",
        ):
            with self.subTest(text=text):
                denial = _FakeDenial(denial_text=text)
                self.assertNotEqual(appeal_level(denial), APPEAL_LEVEL_FINAL)

    def test_a_denied_second_level_appeal_is_final(self):
        denial = _FakeDenial(denial_text="Your second-level appeal was denied.")
        self.assertEqual(appeal_level(denial), APPEAL_LEVEL_FINAL)

    def test_no_letter_text_names_no_level(self):
        for text in ("", "   ", None):
            with self.subTest(text=text):
                self.assertIsNone(appeal_level(_FakeDenial(denial_text=text)))


TRIAGE_ON = dict(TYPESAFE_API_KEY="k", TYPESAFE_DENIAL_TRIAGE_ENABLED=True)


class JevRegulatorReasonsTest(TestCase):
    """Jev's stored triage answers are a second way to see each trigger."""

    def setUp(self):
        self.denial = Denial.objects.create(
            denial_text="Your request for prep has been denied as not medically necessary.",
            hashed_email=Denial.get_hashed_email("jev@example.com"),
            use_external=True,
        )

    def _triage(self, **overrides):
        values = dict(
            triage_category="medical_necessity",
            triage_category_confidence=0.9,
            triage_regulation="unknown",
            triage_regulation_confidence=0.9,
            triage_pre_service=0.84,
            triage_urgent=0.03,
            triage_regulator=0.02,
            triage_source=denial_triage.SOURCE,
            triage_text_hash=denial_triage.text_hash(self.denial.denial_text),
            triaged_at=timezone.now(),
        )
        values.update(overrides)
        Denial.objects.filter(pk=self.denial.pk).update(**values)
        self.denial.refresh_from_db()
        return self.denial

    @override_settings(**TRIAGE_ON)
    def test_a_plain_first_denial_jev_calls_routine_gives_no_reason(self):
        self.assertEqual(regulator_escalation_reasons(self._triage()), [])

    @override_settings(**TRIAGE_ON)
    def test_jev_saying_internal_appeals_are_done_is_a_reason(self):
        reasons = regulator_escalation_reasons(self._triage(triage_regulator=0.9))
        self.assertEqual(len(reasons), 1)
        self.assertIn("final decision on your internal appeals", reasons[0])

    @override_settings(**TRIAGE_ON)
    def test_jev_saying_the_care_is_time_critical_is_a_reason(self):
        reasons = regulator_escalation_reasons(self._triage(triage_urgent=0.9))
        self.assertEqual(len(reasons), 1)
        self.assertIn("time-critical", reasons[0])

    @override_settings(**TRIAGE_ON)
    def test_urgent_marked_by_the_person_is_said_once(self):
        self._triage(triage_urgent=0.9)
        self.denial.urgent = True
        reasons = regulator_escalation_reasons(self.denial)
        self.assertEqual(len(reasons), 1)
        self.assertIn("You marked this care as urgent", reasons[0])

    @override_settings(**TRIAGE_ON)
    def test_unsure_jev_answers_are_not_a_reason(self):
        denial = self._triage(triage_urgent=0.5, triage_regulator=0.5)
        self.assertEqual(regulator_escalation_reasons(denial), [])

    @override_settings(**TRIAGE_ON)
    def test_jev_saying_internal_appeals_are_done_makes_it_final(self):
        denial = self._triage(triage_regulator=0.9)
        self.assertEqual(appeal_level(denial), APPEAL_LEVEL_FINAL)

    @override_settings(**TRIAGE_ON)
    def test_jev_calling_it_routine_leaves_it_first_level(self):
        self.assertEqual(appeal_level(self._triage()), APPEAL_LEVEL_FIRST)

    def test_jev_answers_are_ignored_while_triage_is_off(self):
        denial = self._triage(triage_urgent=0.9, triage_regulator=0.9)
        self.assertEqual(regulator_escalation_reasons(denial), [])

    @override_settings(**TRIAGE_ON)
    def test_jev_answers_are_ignored_without_external_model_consent(self):
        self._triage(triage_regulator=0.9)
        Denial.objects.filter(pk=self.denial.pk).update(use_external=False)
        self.denial.refresh_from_db()
        self.assertEqual(regulator_escalation_reasons(self.denial), [])

    @override_settings(**TRIAGE_ON)
    def test_a_triage_of_a_replaced_letter_is_ignored(self):
        self._triage(triage_regulator=0.9)
        self.denial.denial_text = "A different letter."
        self.assertEqual(regulator_escalation_reasons(self.denial), [])


class RegulatorLetterPromptTest(TestCase):
    """Prompt construction for the LLM."""

    def test_doi_prompt_mentions_state_and_insurance_company(self):
        recipient = EscalationRecipient(
            recipient_type="doi",
            name="California Department of Insurance",
            extra={
                "state_name": "California",
                "external_review_available": True,
            },
        )
        denial = _FakeDenial()
        prompt = make_regulator_letter_prompt(denial, recipient)
        self.assertIn("California", prompt)
        self.assertIn("external (independent) medical review", prompt)
        self.assertIn("Aetna", prompt)
        self.assertIn("MRI", prompt)

    def test_dol_ebsa_prompt_mentions_erisa(self):
        recipient = EscalationRecipient(
            recipient_type="dol_ebsa",
            name=DOL_EBSA_NAME,
        )
        denial = _FakeDenial()
        prompt = make_regulator_letter_prompt(denial, recipient)
        self.assertIn("ERISA", prompt)
        self.assertIn("29 C.F.R. § 2560.503-1", prompt)

    def test_medical_director_prompt_uses_peer_to_peer_framing(self):
        recipient = EscalationRecipient(
            recipient_type="medical_director",
            name="Medical Director, Aetna",
        )
        denial = _FakeDenial()
        prompt = make_regulator_letter_prompt(denial, recipient)
        self.assertIn("peer-to-peer", prompt.lower())

    def _prompt_for_letter(self, denial_text):
        recipient = EscalationRecipient(recipient_type="doi", name="Regulator")
        return make_regulator_letter_prompt(
            _FakeDenial(denial_text=denial_text), recipient
        )

    def test_a_first_denial_says_an_appeal_is_being_pursued(self):
        prompt = self._prompt_for_letter("Not medically necessary.")
        self.assertIn("An internal appeal is being pursued", prompt)

    def test_a_second_level_denial_says_one_appeal_was_turned_down(self):
        prompt = self._prompt_for_letter("We denied your first-level appeal.")
        self.assertIn("already turned down one internal appeal", prompt)

    def test_a_final_denial_never_says_an_appeal_is_being_pursued(self):
        prompt = self._prompt_for_letter("This is our final adverse determination.")
        self.assertIn("Do NOT say that an internal appeal is pending", prompt)
        self.assertNotIn("in parallel", prompt)


class RecipientConstantsTest(TestCase):
    """The escalation_addresses module re-exports model constants."""

    def test_constants_match_model(self):
        self.assertEqual(RECIPIENT_DOI, RegulatorEscalation.RECIPIENT_DOI)
        self.assertEqual(
            RECIPIENT_MEDICAL_DIRECTOR,
            RegulatorEscalation.RECIPIENT_MEDICAL_DIRECTOR,
        )
        self.assertEqual(RECIPIENT_DOL_EBSA, RegulatorEscalation.RECIPIENT_DOL_EBSA)


class GetDenialForActionTest(TestCase):
    """The shared denial lookup used by views and the escalation helper."""

    def setUp(self):
        self.email = "lookup@example.com"
        self.denial = Denial.objects.create(
            denial_text="x",
            hashed_email=Denial.get_hashed_email(self.email),
            insurance_company="Aetna",
        )

    def test_returns_denial_when_all_match(self):
        result = get_denial_for_action(
            self.denial.denial_id, self.email, self.denial.semi_sekret
        )
        self.assertEqual(result.pk, self.denial.pk)

    def test_returns_none_for_wrong_sekret(self):
        result = get_denial_for_action(self.denial.denial_id, self.email, "wrong")
        self.assertIsNone(result)

    def test_returns_none_for_missing_args(self):
        self.assertIsNone(get_denial_for_action(None, self.email, "x"))
        self.assertIsNone(get_denial_for_action(1, "", "x"))
        self.assertIsNone(get_denial_for_action(1, self.email, ""))

    def test_returns_none_for_non_integer_denial_id(self):
        self.assertIsNone(
            get_denial_for_action("not-a-number", self.email, self.denial.semi_sekret)
        )


class RegulatorEscalationModelTest(TestCase):
    """Smoke tests for the new model."""

    def _make_denial(self):
        return Denial.objects.create(
            denial_text="some denial",
            hashed_email="abc123",
            insurance_company="Aetna",
            your_state="CA",
        )

    def test_create_escalation_row(self):
        denial = self._make_denial()
        escalation = RegulatorEscalation.objects.create(
            for_denial=denial,
            hashed_email="abc123",
            recipient_type=RegulatorEscalation.RECIPIENT_DOI,
            recipient_name="California Department of Insurance",
            letter_text="Dear Commissioner,",
        )
        self.assertEqual(escalation.recipient_type, "doi")
        self.assertFalse(escalation.chosen)
        self.assertFalse(escalation.edited)
        self.assertEqual(
            list(denial.regulator_escalations.values_list("id", flat=True)),
            [escalation.id],
        )


class EscalationPacketViewTest(TestCase):
    """Smoke tests for the new views and URL routes."""

    def setUp(self):
        self.client = Client()
        # Create a denial that resolves through the GET path.
        self.email = "tester@example.com"
        self.denial = Denial.objects.create(
            denial_text="denial body",
            hashed_email=Denial.get_hashed_email(self.email),
            insurance_company="Aetna",
            your_state="CA",
        )

    def test_escalation_packet_get_redirects_without_params(self):
        url = reverse("escalation_packet")
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)

    def test_escalation_packet_get_renders_when_valid(self):
        response = self.client.get(
            back_link(self.client, "escalation_packet", self.denial, self.email)
        )
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "escalation_packet.html")
        # Medical director recipient is always present.
        self.assertContains(response, "Medical Director")

    @patch("fighthealthinsurance.escalation_addresses.get_state_help_by_abbreviation")
    def test_escalation_packet_page_shows_regulator_phone_number(self, mock_state):
        """The recipient checklist should surface each regulator's phone
        number so users can call before (or instead of) mailing."""
        mock_state.return_value = StateHelp(CALIFORNIA_DATA)
        response = self.client.get(
            back_link(self.client, "escalation_packet", self.denial, self.email)
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "1-888-466-2219")

    def _set_plan_source(self, name):
        from fighthealthinsurance.models import PlanSource

        source, _ = PlanSource.objects.get_or_create(
            name=name, defaults={"regex": "zzznever", "negative_regex": "zzznever"}
        )
        self.denial.plan_source.add(source)

    def test_the_state_regulator_link_says_what_it_is_for(self):
        self.assertContains(self._post_packet(), ">File your complaint online</a>")

    def test_a_medicare_plan_shows_its_overseer(self):
        self._set_plan_source("Medicare Advantage")
        response = self._post_packet()
        self.assertContains(response, 'id="escalation-overseer"')
        self.assertContains(
            response, "overseen by the Centers for Medicare &amp; Medicaid Services"
        )

    def test_a_medicare_plan_is_not_asked_for_a_state(self):
        self._set_plan_source("Medicare Advantage")
        self.denial.your_state = ""
        self.denial.save()
        response = self._post_packet()
        self.assertNotContains(response, 'id="escalation-state-picker"')

    def _medicaid_without_a_state(self):
        self._set_plan_source("Medicaid")
        self.denial.your_state = ""
        self.denial.save()

    def test_a_medicaid_plan_is_asked_for_its_state(self):
        self._medicaid_without_a_state()
        self.assertContains(self._post_packet(), "Which state is your Medicaid plan in?")

    def test_a_medicaid_plans_picked_state_shows_its_agency(self):
        self._medicaid_without_a_state()
        response = self._post_packet(your_state="AL")
        self.assertContains(response, "Alabama Medicaid Agency")
        self.assertNotContains(response, 'id="escalation-state-picker"')

    def test_saving_a_letter_keeps_contact_details_refreshed_meanwhile(self):
        escalation = RegulatorEscalation.objects.create(
            for_denial=self.denial,
            hashed_email=self.denial.hashed_email,
            recipient_type=RegulatorEscalation.RECIPIENT_DOI,
            recipient_url="https://example.com/old",
            letter_text="draft",
        )
        load = RegulatorEscalation.objects.get

        def load_then_refresh(**kwargs):
            row = load(**kwargs)
            RegulatorEscalation.objects.filter(pk=row.pk).update(
                recipient_url="https://example.com/new"
            )
            return row

        with patch.object(
            RegulatorEscalation.objects, "get", side_effect=load_then_refresh
        ):
            EscalationPacketHelper.save_chosen_letter(
                escalation_uuid=str(escalation.uuid),
                denial_id=self.denial.denial_id,
                email=self.email,
                semi_sekret=self.denial.semi_sekret,
                letter_text="edited",
            )
        escalation.refresh_from_db()
        self.assertEqual(escalation.recipient_url, "https://example.com/new")
        self.assertEqual(escalation.letter_text, "edited")

    def test_a_private_plan_shows_no_overseer(self):
        self._set_plan_source("Employer -- Private")
        self.assertNotContains(self._post_packet(), 'id="escalation-overseer"')

    def _post_packet(self, **extra):
        return self.client.post(
            reverse("escalation_packet"),
            {
                "denial_id": self.denial.denial_id,
                "email": self.email,
                "semi_sekret": self.denial.semi_sekret,
                **extra,
            },
        )

    def test_escalation_packet_offers_a_state_when_none_is_known(self):
        self.denial.your_state = ""
        self.denial.save()
        response = self._post_packet()
        self.assertContains(response, 'id="escalation-state-picker"')
        self.assertContains(response, '<option value="CA">California</option>')

    def test_escalation_packet_does_not_offer_a_state_when_one_is_known(self):
        response = self._post_packet()
        self.assertNotContains(response, 'id="escalation-state-picker"')

    def test_escalation_packet_saves_a_picked_state(self):
        self.denial.your_state = ""
        self.denial.save()
        self._post_packet(your_state="ny")
        self.denial.refresh_from_db()
        self.assertEqual(self.denial.your_state, "NY")

    def test_escalation_packet_adds_the_doi_for_a_picked_state(self):
        self.denial.your_state = ""
        self.denial.save()
        response = self._post_packet(your_state="NY")
        self.assertNotContains(response, 'id="escalation-state-picker"')
        self.assertContains(response, "letters for:")
        self.assertEqual(response.context["recipients_count"], 2)

    def test_escalation_packet_saves_the_state_mirror_too(self):
        self.denial.your_state = ""
        self.denial.save()
        self._post_packet(your_state="NY")
        self.denial.refresh_from_db()
        self.assertEqual(self.denial.state, "NY")

    @patch("fighthealthinsurance.escalation_addresses.get_state_help_by_abbreviation")
    def test_a_stale_picker_never_overwrites_a_usable_state(self, mock_state):
        mock_state.return_value = StateHelp(CALIFORNIA_DATA)
        self._post_packet(your_state="NY")
        self.denial.refresh_from_db()
        self.assertEqual(self.denial.your_state, "CA")

    def test_the_state_picker_holds_drafting_until_skipped(self):
        """No letter is drafted under the picker, so none can be edited and
        then lost when picking a state reloads the page."""
        self.denial.your_state = ""
        self.denial.save()
        response = self._post_packet()
        self.assertContains(response, 'id="escalation-skip-state"')
        self.assertContains(response, "display:none;")

    def test_escalation_packet_ignores_an_unknown_state(self):
        self.denial.your_state = ""
        self.denial.save()
        self._post_packet(your_state="ZZ")
        self.denial.refresh_from_db()
        self.assertEqual(self.denial.your_state, "")

    def test_appeals_generation_page_exposes_escalation_button(self):
        """The appeals.html page (where users choose between drafts) must
        link to the regulator escalation flow. Without this, the only entry
        point is the final review page, which many users never reach.
        """
        response = self.client.get(
            back_link(self.client, "generate_appeal", self.denial, self.email)
        )
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "appeals.html")
        self.assertContains(response, 'id="generate_escalation_packet"')
        self.assertContains(response, reverse("escalation_packet"))

    def test_appeals_generation_page_shows_the_callout_above_and_below(self):
        """Once above the drafts, where it is on screen during the wait, and
        once below them, each button with its own id."""
        response = self.client.get(
            back_link(self.client, "generate_appeal", self.denial, self.email)
        )
        body = response.content.decode()
        self.assertEqual(body.count('class="alert-box alert-box-info fhi-regulator-callout'), 2)
        self.assertEqual(body.count('id="generate_escalation_packet"'), 1)
        self.assertEqual(body.count('id="generate_escalation_packet_below"'), 1)
        self.assertIn("(opens in a new tab)", body)
        self.assertIn("don't have to wait for your appeal drafts", body)

    def test_appeals_generation_page_callout_is_normal_size_without_a_reason(self):
        response = self.client.get(
            back_link(self.client, "generate_appeal", self.denial, self.email)
        )
        self.assertNotContains(response, "fhi-regulator-callout-likely")
        self.assertContains(response, "Send a copy to the people who regulate your plan")

    def test_appeals_generation_page_callout_stays_normal_after_one_upheld_appeal(
        self,
    ):
        self.denial.denial_text = "We have upheld our original decision."
        self.denial.save()
        response = self.client.get(
            back_link(self.client, "generate_appeal", self.denial, self.email)
        )
        self.assertNotContains(response, "fhi-regulator-callout-likely")

    def test_appeals_generation_page_callout_grows_after_the_final_decision(self):
        self.denial.denial_text = "This is our final adverse benefit determination."
        self.denial.save()
        response = self.client.get(
            back_link(self.client, "generate_appeal", self.denial, self.email)
        )
        self.assertContains(response, "fhi-regulator-callout-likely", count=2)
        self.assertContains(
            response, "Your denial looks like one a regulator should hear about"
        )
        self.assertContains(response, "final decision on your internal appeals")

    def _send_page(self):
        response = self.client.post(
            reverse("choose_appeal"),
            {
                "denial_id": self.denial.denial_id,
                "email": self.email,
                "semi_sekret": self.denial.semi_sekret,
                "appeal_text": "Dear Aetna, please reconsider.",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "appeal.html")
        return response

    def test_send_page_shows_the_same_callout(self):
        response = self._send_page()
        self.assertContains(response, 'id="generate_escalation_packet"')
        self.assertContains(response, reverse("escalation_packet"))
        self.assertContains(response, "Draft my regulator letters")
        self.assertNotContains(response, "fhi-regulator-callout-likely")

    def test_send_page_callout_grows_for_an_urgent_denial(self):
        self.denial.urgent = True
        self.denial.save()
        response = self._send_page()
        self.assertContains(response, "fhi-regulator-callout-likely")
        self.assertContains(response, "You marked this care as urgent")

    def test_choose_escalation_letter_rejects_invalid_form(self):
        url = reverse("choose_escalation_letter")
        response = self.client.post(url, {"letter_text": "x"})
        self.assertEqual(response.status_code, 302)

    def test_choose_escalation_letter_persists_chosen_text(self):
        escalation = RegulatorEscalation.objects.create(
            for_denial=self.denial,
            hashed_email=self.denial.hashed_email,
            recipient_type=RegulatorEscalation.RECIPIENT_DOI,
            recipient_name="California Department of Insurance",
            letter_text="Original draft.",
        )
        url = reverse("choose_escalation_letter")
        response = self.client.post(
            url,
            {
                "denial_id": str(self.denial.denial_id),
                "email": self.email,
                "semi_sekret": self.denial.semi_sekret,
                "escalation_uuid": escalation.uuid,
                "letter_text": "User-edited text.",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "escalation_packet_review.html")
        escalation.refresh_from_db()
        self.assertTrue(escalation.chosen)
        self.assertTrue(escalation.edited)
        self.assertEqual(escalation.letter_text, "User-edited text.")

    def _review_state_letter(self, recipient_name):
        """The review page for a saved California letter with an old link."""
        self.denial.your_state = "CA"
        self.denial.save()
        escalation = RegulatorEscalation.objects.create(
            for_denial=self.denial,
            hashed_email=self.denial.hashed_email,
            recipient_type=RegulatorEscalation.RECIPIENT_DOI,
            recipient_name=recipient_name,
            recipient_url="https://example.com/old",
            letter_text="Original draft.",
        )
        return self.client.post(
            reverse("choose_escalation_letter"),
            {
                "denial_id": str(self.denial.denial_id),
                "email": self.email,
                "semi_sekret": self.denial.semi_sekret,
                "escalation_uuid": escalation.uuid,
                "letter_text": "Final text.",
            },
        )

    def test_review_page_shows_current_contact_details(self):
        current = next(
            r
            for r in get_recipients_for_denial(self.denial)
            if r.recipient_type == RegulatorEscalation.RECIPIENT_DOI
        )
        response = self._review_state_letter(current.name)
        self.assertNotContains(response, "https://example.com/old")
        self.assertContains(response, current.url)
        self.assertContains(response, "ready to send")

    def test_review_page_flags_a_letter_to_a_former_recipient(self):
        response = self._review_state_letter("California Department of Insurance")
        self.assertContains(response, 'id="escalation-recipient-changed"')
        self.assertNotContains(response, "ready to send")

    def test_review_page_does_not_linkify_non_http_stored_url(self):
        """Stored recipient URLs are linkified on the review page; a
        non-http(s) scheme (e.g. from hand-edited data) must not render."""
        escalation = RegulatorEscalation.objects.create(
            for_denial=self.denial,
            hashed_email=self.denial.hashed_email,
            recipient_type=RegulatorEscalation.RECIPIENT_DOI,
            recipient_name="California Department of Insurance",
            recipient_url="javascript:alert(1)",
            letter_text="Original draft.",
        )
        response = self.client.post(
            reverse("choose_escalation_letter"),
            {
                "denial_id": str(self.denial.denial_id),
                "email": self.email,
                "semi_sekret": self.denial.semi_sekret,
                "escalation_uuid": escalation.uuid,
                "letter_text": "Final text.",
            },
        )
        self.assertNotContains(response, "javascript:")

    def test_choose_escalation_letter_rejects_malformed_uuid(self):
        url = reverse("choose_escalation_letter")
        response = self.client.post(
            url,
            {
                "denial_id": str(self.denial.denial_id),
                "email": self.email,
                "semi_sekret": self.denial.semi_sekret,
                "escalation_uuid": "not-a-uuid",
                "letter_text": "x",
            },
        )
        self.assertEqual(response.status_code, 302)


def _collect_stream(parameters: dict):
    """Drive the async generator to completion and return parsed JSON records.

    Fails the caller's test if any chunk is non-empty but not valid JSON —
    we never want a malformed stream record to be silently dropped.
    """

    async def _consume():
        results = []
        async for chunk in EscalationPacketHelper.generate_escalation_letters(
            parameters
        ):
            line = chunk.strip()
            if not line:
                continue
            results.append(json.loads(line))
        return results

    return async_to_sync(_consume)()


class EscalationStreamReusesExistingTest(TestCase):
    """The streaming generator must not regenerate or duplicate prior drafts.

    Without this, every revisit to the escalation page (e.g. clicking
    "Back to all regulator letters" from the review screen) would burn
    fresh LLM calls and accumulate duplicate `RegulatorEscalation` rows.
    """

    def setUp(self):
        self.email = "stream@example.com"
        self.denial = Denial.objects.create(
            denial_text="some denial",
            hashed_email=Denial.get_hashed_email(self.email),
            insurance_company="Aetna",
            # No state -> only the medical_director recipient is built.
            your_state="",
        )

    def _params(self):
        return {
            "denial_id": self.denial.denial_id,
            "email": self.email,
            "semi_sekret": self.denial.semi_sekret,
        }

    def test_existing_letter_is_streamed_without_calling_llm(self):
        existing = RegulatorEscalation.objects.create(
            for_denial=self.denial,
            hashed_email=self.denial.hashed_email,
            recipient_type=RegulatorEscalation.RECIPIENT_MEDICAL_DIRECTOR,
            recipient_name="Medical Director, Aetna",
            letter_text="A previously generated draft we should reuse.",
        )

        # If the LLM is invoked we fail the test loudly.
        with patch(
            "fighthealthinsurance.generate_regulator_letter.generate_regulator_letter",
            new=AsyncMock(side_effect=AssertionError("LLM must not be called")),
        ):
            results = _collect_stream(self._params())

        letters = [r for r in results if r.get("type") == "letter"]
        self.assertEqual(len(letters), 1)
        self.assertEqual(letters[0]["escalation_id"], str(existing.uuid))
        self.assertEqual(letters[0]["content"], existing.letter_text)
        # No duplicate row was created.
        self.assertEqual(
            RegulatorEscalation.objects.filter(for_denial=self.denial).count(),
            1,
        )

    def test_a_reused_draft_gets_the_current_contact_details(self):
        """Drafts saved before regulators linked their complaint page hold it
        as the address."""
        self.denial.your_state = "NY"
        self.denial.save()
        doi = get_recipients_for_denial(self.denial)[0]
        existing = RegulatorEscalation.objects.create(
            for_denial=self.denial,
            hashed_email=self.denial.hashed_email,
            recipient_type=doi.recipient_type,
            recipient_name=doi.name,
            recipient_address="https://example.com/complaint",
            recipient_url="https://example.com/",
            letter_text="My edited letter.",
        )
        with patch(
            "fighthealthinsurance.generate_regulator_letter.generate_regulator_letter",
            new=AsyncMock(return_value="A fresh letter."),
        ):
            _collect_stream(self._params())
        existing.refresh_from_db()
        self.assertEqual(
            (existing.recipient_address, existing.recipient_url, existing.letter_text),
            ("", doi.url, "My edited letter."),
        )

    def test_a_failed_contact_refresh_still_delivers_the_letter(self):
        RegulatorEscalation.objects.create(
            for_denial=self.denial,
            hashed_email=self.denial.hashed_email,
            recipient_type=RegulatorEscalation.RECIPIENT_MEDICAL_DIRECTOR,
            recipient_name="Medical Director, Aetna",
            recipient_phone="old",
            letter_text="My letter.",
        )
        with patch.object(
            RegulatorEscalation, "asave", new=AsyncMock(side_effect=RuntimeError)
        ):
            results = _collect_stream(self._params())
        contents = [r["content"] for r in results if r.get("type") == "letter"]
        self.assertEqual(contents, ["My letter."])
        self.assertTrue(results[-1]["complete"])

    def test_a_draft_to_another_regulator_is_not_reused(self):
        """A draft addressed to one state's regulator is never shown as the
        letter to another's."""
        self.denial.your_state = "NY"
        self.denial.save()
        RegulatorEscalation.objects.create(
            for_denial=self.denial,
            hashed_email=self.denial.hashed_email,
            recipient_type=RegulatorEscalation.RECIPIENT_DOI,
            recipient_name="Texas Department of Insurance",
            letter_text="Dear Texas.",
        )
        with patch(
            "fighthealthinsurance.generate_regulator_letter.generate_regulator_letter",
            new=AsyncMock(return_value="A fresh letter."),
        ):
            results = _collect_stream(self._params())
        contents = [r["content"] for r in results if r.get("type") == "letter"]
        self.assertEqual(contents, ["A fresh letter."] * 2)

    def test_missing_recipient_is_generated_existing_is_reused(self):
        # Pre-seed only the medical_director letter; pretend the denial is
        # also ERISA-flagged so DOL EBSA is in the recipient list and must
        # be generated fresh.
        self.denial.your_state = ""
        self.denial.save()
        # Mark the denial as ERISA-likely via the insurance_company_obj path.
        from fighthealthinsurance.models import InsuranceCompany

        ic = InsuranceCompany.objects.create(
            name="SomeTPA", is_tpa=True, regex="sometpa", negative_regex="zzznever"
        )
        self.denial.insurance_company_obj = ic
        self.denial.save()

        existing_md = RegulatorEscalation.objects.create(
            for_denial=self.denial,
            hashed_email=self.denial.hashed_email,
            recipient_type=RegulatorEscalation.RECIPIENT_MEDICAL_DIRECTOR,
            recipient_name="Medical Director, Aetna",
            letter_text="Existing MD letter.",
        )

        async def fake_llm(denial, recipient, use_external=False):
            return f"Fresh letter for {recipient.recipient_type}"

        with patch(
            "fighthealthinsurance.generate_regulator_letter.generate_regulator_letter",
            new=AsyncMock(side_effect=fake_llm),
        ) as mock_llm:
            results = _collect_stream(self._params())

        letters = [r for r in results if r.get("type") == "letter"]
        types = {r["recipient_type"] for r in letters}
        self.assertIn(RegulatorEscalation.RECIPIENT_MEDICAL_DIRECTOR, types)
        self.assertIn(RegulatorEscalation.RECIPIENT_DOL_EBSA, types)
        # LLM was only invoked for the missing recipient.
        self.assertEqual(mock_llm.call_count, 1)
        called_recipient = mock_llm.call_args.args[1]
        self.assertEqual(
            called_recipient.recipient_type, RegulatorEscalation.RECIPIENT_DOL_EBSA
        )
        # Existing MD row was reused, not duplicated.
        md_rows = RegulatorEscalation.objects.filter(
            for_denial=self.denial,
            recipient_type=RegulatorEscalation.RECIPIENT_MEDICAL_DIRECTOR,
        )
        self.assertEqual(md_rows.count(), 1)
        self.assertEqual(md_rows.first().pk, existing_md.pk)
        # A new EBSA row exists.
        self.assertEqual(
            RegulatorEscalation.objects.filter(
                for_denial=self.denial,
                recipient_type=RegulatorEscalation.RECIPIENT_DOL_EBSA,
            ).count(),
            1,
        )

    def test_fresh_run_generates_one_row_per_recipient(self):
        async def fake_llm(denial, recipient, use_external=False):
            return f"Letter for {recipient.recipient_type}"

        with patch(
            "fighthealthinsurance.generate_regulator_letter.generate_regulator_letter",
            new=AsyncMock(side_effect=fake_llm),
        ):
            results = _collect_stream(self._params())

        letters = [r for r in results if r.get("type") == "letter"]
        self.assertEqual(len(letters), 1)
        self.assertEqual(
            letters[0]["recipient_type"],
            RegulatorEscalation.RECIPIENT_MEDICAL_DIRECTOR,
        )
        # Exactly one row per recipient.
        self.assertEqual(
            RegulatorEscalation.objects.filter(for_denial=self.denial).count(),
            1,
        )

    def test_invalid_denial_yields_error(self):
        results = _collect_stream(
            {
                "denial_id": self.denial.denial_id,
                "email": self.email,
                "semi_sekret": "wrong",
            }
        )
        errors = [r for r in results if r.get("type") == "error"]
        self.assertTrue(errors)
        self.assertEqual(
            RegulatorEscalation.objects.filter(for_denial=self.denial).count(), 0
        )

    def test_missing_parameters_yield_error(self):
        results = _collect_stream({"denial_id": "", "email": "", "semi_sekret": ""})
        errors = [r for r in results if r.get("type") == "error"]
        self.assertTrue(errors)
