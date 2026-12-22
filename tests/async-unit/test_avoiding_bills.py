"""Avoiding the Bills: its rules, letters and chat block (avoiding_bills.py).

The page and the chat both read the same module, so these pin what both
rely on: letters that cite only their own plan's rule, placeholders a
person can find, a detector that attaches the chat block only on topic, and
a block that is sent only when it is.
"""

import re

import pytest
from django.test import override_settings

from fighthealthinsurance import avoiding_bills
from fighthealthinsurance.avoiding_bills import (
    EMERGENCY_RULES,
    LETTERS,
    LOWER_COST_CARE,
    PAGE_PATH,
    PROTECTIONS,
    chat_mentions_network,
    chat_prompt_block,
    letters_by_slug,
)
from fighthealthinsurance.microsites import is_valid_attribution_slug
from fighthealthinsurance.ml.ml_models import RemoteOpenLike


def _chat_model() -> RemoteOpenLike:
    return RemoteOpenLike(
        api_base="http://example.invalid",
        token="test-token",
        model="test-model",
        system_prompts_map={},
    )


def test_letter_slugs_are_unique():
    assert len(letters_by_slug()) == len(LETTERS)


def test_protection_slugs_are_unique():
    # Emergency rules share the page's rule-<slug> anchors with PROTECTIONS.
    rules = PROTECTIONS + EMERGENCY_RULES
    assert len({p.slug for p in rules}) == len(rules)


@pytest.mark.parametrize("letter", LETTERS, ids=lambda letter: letter.slug)
def test_letter_brackets_are_balanced(letter):
    # An unclosed bracket hides where the person must fill something in.
    depth = 0
    for char in letter.body:
        depth += {"[": 1, "]": -1}.get(char, 0)
        assert depth >= 0, f"{letter.slug} closes a bracket it never opened"
    assert depth == 0, f"{letter.slug} leaves a bracket open"


@pytest.mark.parametrize("letter", LETTERS, ids=lambda letter: letter.slug)
def test_letter_has_nothing_left_for_python_to_fill(letter):
    # The network-gap letters are built with str.format; a stray brace
    # would mean a rule paragraph never went in.
    assert "{" not in letter.body and "}" not in letter.body


@pytest.mark.parametrize(
    "slug, own_cite, other_cites",
    [
        (
            "network-gap-medicare-advantage",
            "422.112(a)(1)(iii)",
            ("438.206", "network exception under its own"),
        ),
        (
            "network-gap-medicaid",
            "438.206(b)(4)",
            ("422.112", "network exception under its own"),
        ),
        (
            "network-gap-private",
            "network exception under its own",
            ("422.112", "438.206"),
        ),
    ],
)
def test_network_gap_letter_cites_only_its_own_plans_rule(slug, own_cite, other_cites):
    body = letters_by_slug()[slug].body
    assert own_cite in body
    for other in other_cites:
        assert other not in body


@pytest.mark.parametrize(
    "slug", ["written-network-answer", "continuity-of-care", "directory-reliance"]
)
def test_no_surprises_act_letters_say_which_plans_they_reach(slug):
    # These rules don't reach Medicare, Medicaid or VA care.
    assert letters_by_slug()[slug].reaches == avoiding_bills.NSA_PLANS


def test_every_protection_cites_a_section_and_links_its_source():
    for protection in PROTECTIONS + EMERGENCY_RULES + LOWER_COST_CARE:
        assert "§" in protection.citation, protection.slug
        assert protection.source_url.startswith("https://"), protection.slug


def test_chat_slug_is_a_valid_attribution_slug():
    assert is_valid_attribution_slug(avoiding_bills.CHAT_SLUG)


@pytest.mark.parametrize(
    "message",
    [
        "Is Dr. Patel in network for my Aetna plan?",
        "I got an out-of-network bill from the anesthesiologist",
        "My oncologist is leaving the network next month",
        "Does the No Surprises Act cover this?",
        "the provider directory said she was participating",
        "can I get a single-case agreement?",
        "I'm self-pay, can I get a good faith estimate?",
        "They balance billed me $3,000",
    ],
)
def test_network_questions_are_detected(message):
    assert chat_mentions_network(message, None, None)


@pytest.mark.parametrize(
    "message",
    [
        "My GLP-1 was denied as not medically necessary",
        "Which network news channel covered the story?",
        "My son Zoon needs an MRI",
        "Help me appeal my physical therapy denial",
    ],
)
def test_other_questions_are_not_detected(message):
    assert not chat_mentions_network(message, None, None)


def test_detection_reads_the_summary_and_history():
    assert chat_mentions_network("yes", "Discussing an out-of-network ER bill.", None)
    assert chat_mentions_network(
        "what next?",
        None,
        [{"role": "user", "content": "My doctor left the network"}],
    )


def test_chat_block_names_every_rule_and_letter():
    block = chat_prompt_block()
    for protection in PROTECTIONS:
        assert protection.citation in block
    for letter in LETTERS:
        assert letter.title in block


def test_chat_block_gives_the_model_no_urls_to_repeat():
    # Like regulatory_citations: source URLs are for the page, not the model.
    assert not re.search(r"https?://", chat_prompt_block())


def test_chat_block_has_no_braces():
    # The system prompt is an f-string; keep the block safe to drop into one.
    block = chat_prompt_block()
    assert "{" not in block and "}" not in block


def test_system_prompt_carries_the_block_only_when_on_topic():
    model = _chat_model()
    marker = "***AVOIDING THE BILLS"
    on = model.build_chat_system_prompt(is_professional=False, is_network_related=True)
    off = model.build_chat_system_prompt(is_professional=False)
    assert marker in on
    assert marker not in off


def test_chat_block_reminds_the_insurers_list_can_be_out_of_date():
    block = chat_prompt_block()
    assert "out of date" in block
    assert "record what it says" in block


def test_chat_block_carries_every_reminders_short_version():
    block = chat_prompt_block()
    for reminder in avoiding_bills.REMINDERS:
        assert reminder.chat_note in block


def test_reminders_short_versions_are_shorter():
    for reminder in avoiding_bills.REMINDERS:
        assert len(reminder.chat_note) < len(reminder.text), reminder.slug


def test_chat_block_says_taking_an_insurer_is_not_being_in_network():
    assert "Taking an insurance company is not being in network" in chat_prompt_block()


def test_chat_block_says_to_check_directory_links_first():
    assert "check_links" in chat_prompt_block()


def test_reminder_slugs_are_unique():
    slugs = [r.slug for r in avoiding_bills.REMINDERS]
    assert len(set(slugs)) == len(slugs)


@override_settings(AVOIDING_THE_BILLS_PAGE_ENABLED=True)
def test_chat_block_names_the_page_while_it_is_live():
    assert PAGE_PATH in chat_prompt_block()


@override_settings(AVOIDING_THE_BILLS_PAGE_ENABLED=False)
def test_chat_block_does_not_send_anyone_to_the_page_while_it_is_off():
    assert PAGE_PATH not in chat_prompt_block()


@override_settings(AVOIDING_THE_BILLS_PAGE_ENABLED=False)
def test_chat_block_still_offers_every_letter_while_the_page_is_off():
    block = chat_prompt_block()
    for letter in LETTERS:
        assert letter.title in block
