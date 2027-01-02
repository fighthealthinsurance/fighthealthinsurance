"""The coverage rules for the kinds of care we have built-in text for."""

import re
from itertools import chain
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from fighthealthinsurance.generate_appeal import AppealGenerator
from fighthealthinsurance.medicaid_state_policies import (
    GENDER_AFFIRMING_CARE,
    GENETIC_TESTING,
    NECESSITY,
    STATE_MEDICAID_POLICIES,
    THERAPY,
    WEIGHT_LOSS_DRUGS,
)
from fighthealthinsurance.medicaid_api import _ABBR_TO_NAME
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
from fighthealthinsurance.service_coverage import (
    MAX_CASES,
    SERVICE_CASES,
    get_service_coverage_context,
    service_cases_for,
    state_code,
)

CASES = {c.key: c for c in SERVICE_CASES}


def _denial(procedure="", denial_text="", **extra):
    return SimpleNamespace(procedure=procedure, denial_text=denial_text, **extra)


def _keys(procedure="", denial_text=""):
    return [c.key for c in service_cases_for(_denial(procedure, denial_text))]


def _block(key, programs, state=None):
    return get_service_coverage_context([CASES[key]], programs, state) or ""


@pytest.mark.parametrize(
    "procedure, expected",
    [
        ("PrEP (Descovy)", "prep"),
        ("Wegovy", "weight_loss_drugs"),
        ("semaglutide for obesity", "weight_loss_drugs"),
        ("gender-affirming surgery", "gender_affirming_care"),
        ("BRCA1 genetic testing", "genetic_testing"),
        ("home sleep study", "sleep_study"),
        ("MRI of the lumbar spine", "imaging"),
        ("72148", "imaging"),
        ("psychotherapy, 60 minutes", "mental_health"),
        ("residential treatment", "mental_health"),
        ("skilled nursing facility stay", "rehab_facility"),
        ("physical therapy", "therapy"),
        ("speech-language therapy for aphasia", "therapy"),
        ("inpatient admission", "inpatient_stay"),
        ("power wheelchair", "devices"),
        ("hearing aids", "devices"),
        ("ambulance transport", "ground_ambulance"),
        ("Humira", "prescription_drugs"),
        ("flu vaccine", "preventive"),
        ("lipid panel", "lab_work"),
    ],
)
def test_procedure_picks_its_case(procedure, expected):
    assert _keys(procedure)[0] == expected


@pytest.mark.parametrize(
    "procedure", ["", "knee replacement", "meal prep service", "air ambulance", "CTA"]
)
def test_unrelated_procedure_picks_no_wrong_case(procedure):
    assert set(_keys(procedure)) <= {"imaging"}


def test_letter_is_read_when_the_procedure_names_no_case():
    assert _keys("", "Your claim for physical therapy was denied.") == ["therapy"]


def test_procedure_outranks_other_care_named_in_the_letter():
    letter = "Your claim was denied. We denied your claim for physical therapy too."
    assert _keys("MRI of the knee", letter) == ["imaging"]


def test_care_listed_away_from_the_denial_does_not_count():
    letter = (
        "Your claim was denied. Your handbook describes many benefits in its later "
        "chapters, and members may read there about hearing aids."
    )
    assert _keys("", letter) == []


def test_cases_are_capped():
    procedure = "MRI, physical therapy, wheelchair, psychotherapy, lab work"
    assert len(_keys(procedure)) == MAX_CASES


@pytest.mark.parametrize(
    "programs, shown, hidden",
    [
        ({ERISA}, "Private plans:", ("Medicare:", "Medicaid (")),
        ({MARKETPLACE}, "Private plans:", ("Medicare:", "Medicaid (")),
        ({MEDICARE}, "Medicare:", ("Private plans:", "Medicaid (")),
        ({MEDICARE_ADVANTAGE}, "Medicare:", ("Private plans:", "Medicaid (")),
        ({MEDICAID}, "Medicaid (Ohio):", ("Private plans:", "Medicare:")),
        # A third-party administrator of a public program is not a second plan.
        ({MEDICAID, TPA}, "Medicaid (Ohio):", ("Private plans:", "Medicare:")),
    ],
)
def test_each_coverage_gets_only_its_own_rules(programs, shown, hidden):
    lines = _block("therapy", programs, "OH").splitlines()
    assert shown in lines
    assert not [line for line in lines if line.startswith(hidden)]


def test_va_care_gets_no_block():
    assert _block("therapy", {VA}) == ""


def test_fehb_is_told_to_use_the_brochure():
    block = _block("therapy", {FEHB})
    assert "brochure" in block
    assert "18022" not in block


def test_unknown_plan_gets_private_rules_with_a_caveat():
    block = _block("imaging", set())
    assert "Private plans:" in block
    assert "kind of plan is not known" in block


def test_two_kinds_of_coverage_get_a_caveat():
    block = _block("imaging", {MEDICARE, MEDICAID}, "OH")
    assert "More than one kind of coverage" in block


def test_original_medicare_gets_no_medicare_advantage_rule():
    assert "Medicare Advantage basic benefit rule" not in _block("therapy", {MEDICARE})
    assert "Medicare Advantage basic benefit rule" in _block(
        "therapy", {MEDICARE_ADVANTAGE}
    )


def test_jimmo_is_a_rule_for_medicare_alone():
    assert "Cite only if" in _block("therapy", {MEDICARE})
    assert "- Medicare maintenance therapy standard" in _block("therapy", {MEDICARE})
    assert "- Medicare maintenance therapy standard" not in _block("therapy", {ERISA})


def test_no_case_and_no_medicaid_gives_no_block():
    assert get_service_coverage_context([], {ERISA}) is None


def test_medicaid_gets_state_definition_even_without_a_case():
    block = get_service_coverage_context([], {MEDICAID}, "Ohio") or ""
    assert "Ohio Medicaid's definition of medical necessity" in block
    assert "§ 1396d(r)(5)" in block


def test_medicaid_states_get_their_own_policy():
    assert (
        STATE_MEDICAID_POLICIES["NC"][WEIGHT_LOSS_DRUGS][0].source
        in _block("weight_loss_drugs", {MEDICAID}, "NC")
    )
    assert (
        STATE_MEDICAID_POLICIES["NC"][WEIGHT_LOSS_DRUGS][0].source
        not in _block("weight_loss_drugs", {MEDICAID}, "OH")
    )


def test_state_exclusion_is_marked_as_not_for_the_letter():
    assert STATE_MEDICAID_POLICIES["OH"][WEIGHT_LOSS_DRUGS][0].excludes
    assert "not for the letter" in _block("weight_loss_drugs", {MEDICAID}, "OH")


def test_all_of_a_states_entries_on_a_topic_are_shown():
    block = _block("therapy", {MEDICAID}, "ND")
    entries = STATE_MEDICAID_POLICIES["ND"][THERAPY]
    assert len(entries) == 2
    assert all(e.source in block for e in entries)


def test_missing_state_policy_says_not_to_describe_one():
    with patch.dict(STATE_MEDICAID_POLICIES, {"OH": {}}):
        block = _block("weight_loss_drugs", {MEDICAID}, "OH")
    assert "no checked Ohio Medicaid policy" in block
    assert "no checked Ohio Medicaid definition" in block


def test_unknown_state_names_no_state():
    block = _block("weight_loss_drugs", {MEDICAID}, None)
    assert "Medicaid (state not known):" in block
    assert "no checked" not in block


def test_expansion_benefit_is_withheld_in_a_state_without_expansion():
    rule = "- Medicaid expansion adults' preventive benefit"
    assert rule in _block("preventive", {MEDICAID}, "OH")
    texas = _block("preventive", {MEDICAID}, "TX")
    assert rule not in texas
    assert "Texas has not adopted" in texas


@pytest.mark.parametrize(
    "given, expected", [("oh", "OH"), ("Ohio", "OH"), ("Nowhere", None), (None, None)]
)
def test_state_code(given, expected):
    assert state_code(given) == expected


def test_every_case_says_something_for_every_coverage():
    for case in SERVICE_CASES:
        assert case.private or case.private_note, case.key
        assert case.medicare or case.medicare_note, case.key


def test_every_rule_has_sources_and_renders_none_of_them():
    for case in SERVICE_CASES:
        for rule in case.private + case.medicare + case.medicaid:
            assert rule.sources, rule.name
            assert rule.summary.endswith(".") and rule.cite_when.endswith("."), (
                rule.name
            )
        for programs in ({ERISA}, {MEDICARE_ADVANTAGE}, {MEDICAID}):
            assert "https://" not in _block(case.key, programs, "OH")


def test_state_policies_are_well_formed():
    topics = {
        NECESSITY,
        WEIGHT_LOSS_DRUGS,
        GENETIC_TESTING,
        THERAPY,
        GENDER_AFFIRMING_CARE,
    }
    for state, policies in STATE_MEDICAID_POLICIES.items():
        assert state.lower() in _ABBR_TO_NAME
        assert set(policies) <= topics
        for policy in chain.from_iterable(policies.values()):
            assert policy.source and policy.url.startswith("https://")
            assert re.search(r"\.$", policy.text), (state, policy.source)
            assert "STUB" not in policy.text


def test_generator_joins_the_block_for_the_denials_state():
    denial = _denial("Wegovy", "Your claim was denied.", your_state=None, state="NC")
    block = AppealGenerator._collect_service_coverage_context(denial, {MEDICAID})
    assert block and "Medicaid (North Carolina):" in block


def test_generator_survives_a_failure():
    with patch(
        "fighthealthinsurance.service_coverage.service_cases_for",
        side_effect=ValueError("boom"),
    ):
        assert (
            AppealGenerator._collect_service_coverage_context(_denial("MRI"), {ERISA})
            is None
        )
