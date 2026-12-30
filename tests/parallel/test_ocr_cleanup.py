"""OCR misreads are repaired on the device, and nothing else is touched.

``static/js/ocr_cleanup.ts`` repairs what OCR gets wrong on denial letters
("MR1", "HbAlc", "CPT 7O553"). A wrong repair is worse than a misread, so
half of these hold what must stay exactly as read: codes that look like a
misread acronym, member and claim numbers, and correct text.

The real TypeScript is compiled with the repo's own ``tsc`` (the flags of
test_entity_fetcher_behaviour.py) and run in node. Skipped, not silently
passed, where node or the front-end toolchain is not installed.
"""

import json
import pathlib
import subprocess

import pytest

from tests.parallel.test_entity_fetcher_behaviour import (
    NODE,
    SHIP_LIB,
    SHIP_TARGET,
    TSC,
    needs_node,
)

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
APP = REPO_ROOT / "fighthealthinsurance"
JS = APP / "static" / "js"
DRIVER = REPO_ROOT / "tests" / "js" / "ocr_cleanup_behaviour.cjs"

# (as OCR read it, as the letter has it)
REPAIRED = [
    # Acronyms
    ("an MR1 of the brain", "an MRI of the brain"),
    ("two MRls and an MR1/CT", "two MRIs and an MRI/CT"),
    ("your HM0 or PP0 plan", "your HMO or PPO plan"),
    ("under HlPAA and ER1SA", "under HIPAA and ERISA"),
    ("lVIG infusions, IVlG", "IVIG infusions, IVIG"),
    ("C0PD and a BMl of 41", "COPD and a BMI of 41"),
    ("an SSR1 for PT5D", "an SSRI for PTSD"),
    ("see your E0B", "see your EOB"),
    ("lV antibiotics", "IV antibiotics"),
    # Terms with a digit in them
    ("HbAlc 9.1, HgbAIc 8.0", "HbA1c 9.1, HgbA1c 8.0"),
    ("Hemoglobin Alc of 9", "Hemoglobin A1c of 9"),
    ("Hemoglobin AIC test", "Hemoglobin A1c test"),
    ("an AIC of 9.1 and AIc: 8.2", "an A1c of 9.1 and A1c: 8.2"),
    ("AIC level was 7.4% in May", "A1c level was 7.4% in May"),
    ("AIC (8.2%), AIC > 9", "A1c (8.2%), A1c > 9"),
    ("AIC greater than 9%", "A1c greater than 9%"),
    ("a GLP-l agonist", "a GLP-1 agonist"),
    ("PD-Ll and PD-l", "PD-L1 and PD-1"),
    ("BRCAl positive", "BRCA1 positive"),
    ("BRCAL, positive", "BRCA1, positive"),
    ("vitamin Bl2", "vitamin B12"),
    ("COVlD-l9", "COVID-19"),
    ("fusion at L4-LS and L5-Sl", "fusion at L4-L5 and L5-S1"),
    ("type ll diabetes", "type II diabetes"),
    ("Class Ill obesity", "Class III obesity"),
    # Words
    ("not rnedically necessary", "not medically necessary"),
    ("Mernber and Patlent", "Member and Patient"),
    ("lnsurance c1aim", "Insurance claim"),
    ("Member lnformation", "Member Information"),
    ("NOTICE OF DENlAL", "NOTICE OF DENIAL"),
    ("MEDlCARE and CIaim", "MEDICARE and Claim"),
    ("intemal and extemal review", "internal and external review"),
    ("pre-authorizatlon", "pre-authorization"),
    ("certi\ufb01cation of bene\ufb01ts", "certification of benefits"),
    # Codes, after a label
    ("CPT 7O553", "CPT 70553"),
    ("CPT codes: 7O551, 9921l and 7O553-26", "CPT codes: 70551, 99211 and 70553-26"),
    ("Procedure code O042T", "Procedure code 0042T"),
    ("HCPC5 JO135", "HCPCS J0135"),
    ("lCD-1O: MS4.5", "ICD-10: M54.5"),
    ("ICD-10 code El1.9", "ICD-10 code E11.9"),
    ("ICD-10: M54.16, 110, E11.9", "ICD-10: M54.16, I10, E11.9"),
    ("ICD-10: 110 Essential hypertension", "ICD-10: I10 Essential hypertension"),
    ("ICD-10 125.10 (heart disease)", "ICD-10 I25.10 (heart disease)"),
    ("ICD-10: 110\nUnits: 4", "ICD-10: I10\nUnits: 4"),
    ("ICD-10 Code: 125.10\nVisits Requested: 12", "ICD-10 Code: I25.10\nVisits Requested: 12"),
    ("Diagnosis code: l10", "Diagnosis code: I10"),
    # Doses
    ("1O mg twice daily", "10 mg twice daily"),
    ("l0mg or O.5 mL", "10mg or 0.5 mL"),
    ("25 rng and 40 mg/m1", "25 mg and 40 mg/mL"),
    ("1O.l mg", "10.1 mg"),
    ("8O% coinsurance", "80% coinsurance"),
]

# Text that must come out exactly as it went in.
LEFT_ALONE = [
    # ICD-10 codes that look like POS and DOS
    "P05 and D05.12",
    "ICD-10 S52.501S",
    "ICD-10-PCS 0SR9019",
    # A count after the codes, and an ICD-9 code, not ICD-10's I codes
    "ICD-10 E11.9, 120 units",
    "ICD-10: E11.9, 100 Units of insulin daily",
    "ICD-10: M17.11; 120 TABLETS",
    "ICD-10 Code: E66.01 / 180 Day Supply",
    "ICD-10: E66.01, 180-Day Supply",
    "Diagnosis code: 110",
    # HCPCS codes that start with a letter OCR also makes of a digit
    "CPT S9083, B4185",
    "CPT SO6O1",
    # Loose in the text, there is no telling what it is
    "the JO135 form",
    "CPT is a trademark",
    # Numbers to copy, not to read
    "Member ID: HM0 1234567",
    "Claim # 20394 MR1",
    "Claim MR1-20394",
    "Claim # C1AIM-20394",
    "Member ID: C1AIM",
    "Ref 20394-CLAlM",
    "Group No. PP0",
    "Ref 7O553",
    "help@c1aims.example.com www.medlcal.example.org",
    # Could have been more than one thing
    "1CD of images",
    "stage l",
    "50 meg",
    "Alc use: none",
    "O2 at 2 L/min",
    # The l or I may have been a slash: 5/325, 1/2, 10/325
    "hydrocodone 5l325 mg",
    "Symbicort 160l4.5 mcg",
    "Take 1I2 tablet daily",
    "Take ll2 tablet daily",
    "1Ol325 mg",
    # An ambulatory infusion center, and a claims examiner's designation
    "infusion at an ambulatory infusion center (AIC) instead",
    "an AIC is a lower-cost site of care",
    "the AIC is 2.5 miles away and 15 miles from the hospital",
    "an AIC is 15% less than the hospital",
    "the AIC at 12 Oak Street",
    "Jane Smith, AIC, Claims Examiner",
    # A name styled with a digit
    "services billed by Med1Care, LLC are not covered",
    # Real words that lookalikes fold near
    "medial meniscus, modern modem, ileum and ilium",
    "arterial phase ill-defined lesion",
    "end stage ill patients",
    "Type III, Grade 3, IV, IVF, MRI, L5-S1, HbA1c, GLP-1",
    "column one\tcolumn two\n\n  indented  \n",
    "",
]


@pytest.fixture(scope="module")
def clean(tmp_path_factory):
    out = tmp_path_factory.mktemp("ocr-cleanup")
    result = subprocess.run(
        [
            NODE,
            str(TSC),
            "--target",
            SHIP_TARGET,
            "--module",
            "commonjs",
            "--moduleResolution",
            "node",
            "--lib",
            SHIP_LIB,
            "--strict",
            "--skipLibCheck",
            "--outDir",
            str(out),
            str(JS / "ocr_cleanup.ts"),
        ],
        cwd=str(JS),
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert result.returncode == 0, result.stdout + result.stderr

    def run(texts: list[str]) -> list[str]:
        ran = subprocess.run(
            [NODE, str(DRIVER), str(out / "ocr_cleanup.js")],
            input=json.dumps(texts),
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert ran.returncode == 0, ran.stderr
        return json.loads(ran.stdout)

    return run


@needs_node
@pytest.mark.parametrize("read, meant", REPAIRED)
def test_a_misread_is_repaired(clean, read, meant):
    assert clean([read]) == [meant]


@needs_node
@pytest.mark.parametrize("text", LEFT_ALONE)
def test_what_may_be_right_is_left_alone(clean, text):
    assert clean([text]) == [text]


@needs_node
def test_repaired_text_is_not_changed_again(clean):
    meant = [pair[1] for pair in REPAIRED]
    assert clean(meant) == meant


@needs_node
def test_our_own_correct_prose_comes_through_unchanged(clean):
    """The blog and the fixtures are full of real plan, drug and code names,
    so a rule that is too eager shows up here."""
    files = sorted((APP / "static" / "blog").glob("*.md"))
    files += sorted(
        path
        for path in (APP / "fixtures").iterdir()
        if path.suffix in (".yaml", ".json")
    )
    assert len(files) > 10
    texts = [path.read_text(encoding="utf-8") for path in files]
    changed = [
        (path.name, before, after)
        for path, text, cleaned in zip(files, texts, clean(texts))
        for before, after in zip(text.splitlines(), cleaned.splitlines())
        if before != after
    ]
    assert changed == []


def test_every_ocr_read_is_cleaned_and_a_text_layer_is_not():
    """The merge is what every engine's text passes through. The PDF text
    layer is exact, and is what an OCR read is checked against."""
    source = (JS / "scrub_ocr.ts").read_text(encoding="utf-8")
    assert source.count("cleanOCRText(") == 1
    assert "return cleanOCRText(best.text);" in source


def test_no_pattern_uses_lookbehind():
    """Safari before 16.4 fails to parse one, and the bundle with it."""
    source = (JS / "ocr_cleanup.ts").read_text(encoding="utf-8")
    assert "(?<" not in source
