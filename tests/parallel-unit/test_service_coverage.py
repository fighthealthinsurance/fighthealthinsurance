"""The coverage rules for the kinds of care we have built-in text for."""

import datetime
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
from fighthealthinsurance.state_policies import StatePolicy
from fighthealthinsurance.state_service_laws import (
    BIOMARKER_TESTING,
    FERTILITY,
    GROUND_AMBULANCE,
    MID_YEAR_DRUG_CHANGE,
    STATE_SERVICE_LAWS,
    STEP_THERAPY,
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
        ("clinical trial routine care", "clinical_trial"),
        ("IVF", "fertility"),
        ("gastric sleeve", "bariatric_surgery"),
        ("breast reconstruction after mastectomy", "breast_reconstruction"),
        ("home health aide visits", "home_health"),
        ("Dexcom G7", "diabetes_devices"),
        ("home oxygen therapy", "oxygen"),
        ("cardiac rehab", "cardiac_rehab"),
        ("prenatal care", "maternity"),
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


def test_calling_a_treatment_unproven_outside_a_trial_is_no_trial_case():
    letter = "We denied this claim. It is not proven outside a clinical trial."
    assert _keys("", letter) == []


def test_hyperbaric_oxygen_is_not_home_oxygen():
    assert _keys("hyperbaric oxygen therapy") == []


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


@pytest.mark.parametrize(
    "table, topics",
    [
        (
            STATE_MEDICAID_POLICIES,
            {
                NECESSITY,
                WEIGHT_LOSS_DRUGS,
                GENETIC_TESTING,
                THERAPY,
                GENDER_AFFIRMING_CARE,
            },
        ),
        (
            STATE_SERVICE_LAWS,
            {
                BIOMARKER_TESTING,
                FERTILITY,
                GROUND_AMBULANCE,
                MID_YEAR_DRUG_CHANGE,
                STEP_THERAPY,
            },
        ),
    ],
)
def test_state_entries_are_well_formed(table, topics):
    for state, policies in table.items():
        assert state.lower() in _ABBR_TO_NAME
        assert set(policies) <= topics
        for policy in chain.from_iterable(policies.values()):
            where = (state, policy.source)
            assert policy.source and policy.url.startswith("https://"), where
            assert re.search(r"\.$", policy.text), where
            assert policy.quote, where
            assert not (policy.starts and policy.ends and policy.starts > policy.ends)


def _policy(source, **dates):
    return StatePolicy(
        source=source,
        url="https://example.gov/",
        dated="",
        text="Covers it.",
        quote="Covers it.",
        checked=datetime.date(2027, 1, 2),
        **dates,
    )


JUNE_30 = datetime.date(2027, 6, 30)
JULY_1 = datetime.date(2027, 7, 1)
MID_YEAR_CHANGE = (_policy("Old rule", ends=JUNE_30), _policy("New rule", starts=JULY_1))


@pytest.mark.parametrize(
    "table, topic, case, programs",
    [
        (STATE_MEDICAID_POLICIES, THERAPY, "therapy", {MEDICAID}),
        (STATE_SERVICE_LAWS, FERTILITY, "fertility", {MARKETPLACE}),
    ],
)
@pytest.mark.parametrize(
    "day, shown, hidden",
    [(JUNE_30, "Old rule", "New rule"), (JULY_1, "New rule", "Old rule")],
)
def test_mid_year_change_shows_the_entry_in_force(
    table, topic, case, programs, day, shown, hidden
):
    with patch.dict(table, {"OH": {topic: MID_YEAR_CHANGE}}):
        block = get_service_coverage_context([CASES[case]], programs, "OH", day) or ""
    assert shown in block
    assert hidden not in block


def test_glp1_bridge_stops_showing_after_its_last_day():
    def block(day):
        case = [CASES["weight_loss_drugs"]]
        return get_service_coverage_context(case, {MEDICARE}, as_of=day) or ""

    assert "GLP-1 Bridge (CMS" in block(datetime.date(2027, 12, 31))
    assert "GLP-1 Bridge (CMS" not in block(datetime.date(2028, 1, 1))


@pytest.mark.parametrize(
    "programs, state, shown",
    [
        ({MARKETPLACE}, "OH", True),
        ({ERISA}, "OH", True),
        (set(), "OH", True),
        ({MARKETPLACE}, "MI", False),
        ({MARKETPLACE}, None, False),
        ({ERISA, TPA}, "OH", False),
        ({MEDICARE}, "OH", False),
        ({MEDICAID}, "OH", False),
    ],
)
def test_state_law_reaches_only_plans_that_may_be_insured(programs, state, shown):
    laws = {"OH": {FERTILITY: (_policy("Ohio fertility law"),)}, "MI": {}}
    with patch.dict(STATE_SERVICE_LAWS, laws):
        assert ("Ohio fertility law" in _block("fertility", programs, state)) is shown


def test_medicaid_denial_says_how_to_keep_care_during_an_appeal():
    block = get_service_coverage_context([], {MEDICAID}, "OH") or ""
    assert "§ 438.420" in block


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
