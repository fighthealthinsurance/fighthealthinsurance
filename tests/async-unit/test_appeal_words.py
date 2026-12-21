"""How a letter's words are counted and split (ml/appeal_words.py)."""

import time
from types import SimpleNamespace

from fighthealthinsurance.ml import appeal_words


def test_words_are_lowercased_and_counted_without_stopwords():
    assert appeal_words.words("The MRI is necessary. An mri helps.") == {
        "mri": 2,
        "necessary": 1,
        "helps": 1,
    }


def test_anything_holding_a_digit_is_left_out():
    """Dates, claim numbers and codes identify people, not writing."""
    assert appeal_words.words("Claim AB123 of 2026, CPT 72148: denied") == {
        "claim": 1,
        "cpt": 1,
        "denied": 1,
    }


def test_blanks_links_and_addresses_are_left_out():
    """A draft's blanks are filled in on the sent copy only."""
    text = (
        "[Your Name] {claim_id} {{SCSID}} $insurance_company "
        "https://example.org/study someone@example.com appeal"
    )
    assert appeal_words.words(text) == {"appeal": 1}


def test_a_long_unbroken_string_is_read_quickly():
    """The pick waits for this, and its text has no length limit."""
    start = time.process_time()
    assert appeal_words.words("a" * 100_000 + " appeal") == {"appeal": 1}
    assert time.process_time() - start < 2


def test_a_possessive_counts_as_its_word_with_either_apostrophe():
    assert appeal_words.words("patient's patient\u2019s patient") == {"patient": 3}


def test_no_text_has_no_words():
    assert appeal_words.words(None) == {}


def test_a_letter_splits_into_new_and_matching_words():
    new, matching = appeal_words.split_words(
        "Lumbar MRI guidelines support MRI", appeal_words.words("lumbar mri denied")
    )
    assert new == {"guidelines": 1, "support": 1}
    assert matching == {"lumbar": 1, "mri": 2}


def test_the_input_is_everything_the_person_gave_us():
    denial = SimpleNamespace(
        denial_text="refused",
        health_history="arthritis",
        procedure="infusion",
        diagnosis="psoriasis",
        insurance_company="Acme",
        qa_context='{"Tried methotrexate?": "nausea"}',
    )
    assert set(appeal_words.words(appeal_words.input_text(denial))) == {
        "refused",
        "arthritis",
        "infusion",
        "psoriasis",
        "acme",
        "tried",
        "methotrexate",
        "nausea",
    }
