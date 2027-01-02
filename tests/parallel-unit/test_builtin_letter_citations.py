"""The built-in letter text goes to plans of every kind, so a rule that binds
only some of them must say which."""

import re
from pathlib import Path

import pytest
import yaml

import fighthealthinsurance
from fighthealthinsurance.forms import questions
from fighthealthinsurance.generate_appeal import SPECIALIZED_DENIAL_TEMPLATES

_FIXTURE = Path(fighthealthinsurance.__file__).parent / "fixtures" / "initial.yaml"


def _form_text(form_class, **answers):
    form = form_class(answers)
    assert form.is_valid(), form.errors
    return " ".join(form.main())


def _texts():
    for row in yaml.safe_load(_FIXTURE.read_text()):
        text = row["fields"].get("appeal_text")
        if row["model"] == "fighthealthinsurance.denialtypes" and text:
            yield f"fixture: {row['fields']['name']}", text
    for template in SPECIALIZED_DENIAL_TEMPLATES:
        yield f"template: {template.__name__}", template.static_appeal()
    yield "form: therapy", _form_text(
        questions.TherapyRehabQuestions, progress_made="True"
    )
    yield "form: aphasia", _form_text(questions.AphasiaTreatmentQuestions)
    yield "form: device", _form_text(questions.AssistiveDeviceQuestions)
    yield "form: AAC", _form_text(
        questions.AssistiveDeviceQuestions, device_type="aac_high_tech"
    )
    yield "form: genetic", _form_text(
        questions.GeneticTestingQuestions, guideline_recommended="True"
    )
    yield "form: inpatient", _form_text(
        questions.InpatientHospitalQuestions, observation_reclassified="True"
    )
    yield "form: emergency", _form_text(
        questions.EmergencyServicesQuestions, stabilization_needed="True"
    )
    yield "form: lab", _form_text(questions.LabWorkQuestions, preventive="True")
    yield "form: mental health", _form_text(questions.MentalHealthQuestions)


TEXTS = dict(_texts())


@pytest.mark.parametrize("name", TEXTS)
@pytest.mark.parametrize("rule", ["Jimmo", "Two-Midnight"])
def test_medicare_only_rules_name_medicare_first(name, rule):
    text = TEXTS[name]
    if rule in text:
        assert "Medicare Advantage plan" in text[: text.index(rule)]


@pytest.mark.parametrize("name", TEXTS)
def test_essential_benefits_name_the_plans_that_owe_them(name):
    text = TEXTS[name]
    if re.search("essential health benefit", text, re.IGNORECASE):
        assert "small-group" in text


@pytest.mark.parametrize("name", TEXTS)
def test_drug_exception_rule_is_cited_for_drugs_alone(name):
    for sentence in re.split(r"(?<=[.])\s+(?=[A-Z])", TEXTS[name]):
        assert not ("156.122" in sentence and "diagnostic" in sentence)


def test_prudent_layperson_standard_is_not_credited_to_emtala():
    for name in ("form: emergency", "fixture: Emergency Services"):
        text = TEXTS[name]
        assert "45 CFR § 149.110" in text
        assert "prudent layperson standard (42 U.S.C. § 1395dd" not in text
