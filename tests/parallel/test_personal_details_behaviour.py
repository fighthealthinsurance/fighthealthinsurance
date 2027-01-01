"""Personal details come out of the letter without a press, and can go back.

Compiles the real personal_details.ts and runs it in node over a fake page
(tests/js/personal_details_behaviour.cjs). What is looked for in the letter is
scrub_scrub.ts's, tested in test_scrub_whole_words_behaviour.py.

Skipped where node or the front-end toolchain is not installed. Every name,
address and number here is made up.
"""

import itertools
import json
import pathlib
import subprocess

import pytest

from tests.parallel.test_entity_fetcher_behaviour import NODE, needs_node
from tests.parallel.test_scrub_whole_words_behaviour import (
    JS,
    REPO_ROOT,
    compile_typescript,
)

DRIVER = REPO_ROOT / "tests" / "js" / "personal_details_behaviour.cjs"
NOTHING = "Nothing removed from your letter yet."
LETTER = "To Ann Doe. The patient has asthma. Ann, your claim was denied."

pytestmark = needs_node


@pytest.fixture(scope="module")
def compiled(tmp_path_factory) -> pathlib.Path:
    out = tmp_path_factory.mktemp("personal-details")
    compile_typescript(
        out, [JS / "personal_details.ts", JS / "letter_details.ts"], cwd=JS
    )
    return out / "personal_details.js"


def run(compiled: pathlib.Path, **spec) -> dict:
    result = subprocess.run(
        [NODE, str(DRIVER), str(compiled), json.dumps(spec)],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def last(compiled: pathlib.Path, *steps, letter: str = LETTER, **spec) -> dict:
    return run(compiled, letter=letter, steps=steps, **spec)["states"][-1]


def test_filling_in_a_field_takes_it_out_and_says_so(compiled):
    before, after = run(
        compiled, letter=LETTER, steps=[["type", "store_fname", "Ann"]]
    )["states"]
    assert before["letter"] == LETTER
    assert (before["status"], before["review"]) == (NOTHING, False)
    assert after["letter"] == (
        "To {{FIRST_NAME}} Doe. The patient has asthma. "
        "{{FIRST_NAME}}, your claim was denied."
    )
    assert after["status"] == "2 personal details removed from your letter."
    assert after["review"]


def test_the_letter_without_the_details_is_what_the_browser_keeps(compiled):
    state = last(compiled, ["type", "store_fname", "Ann"])
    assert state["stored"] == state["letter"]


def test_the_list_says_what_came_out_where_and_why(compiled):
    (row,) = last(compiled, ["type", "store_fname", "Ann"])["rows"]
    assert "Ann is now {{FIRST_NAME}} (2 times)" in row
    assert "Matched the first name you typed." in row
    assert "To Ann Doe. The patient has" in row


def test_what_is_filled_in_when_the_page_opens_comes_out_then(compiled):
    state = last(compiled, typed={"store_lname": "Doe"})
    assert state["letter"].startswith("To Ann {{LAST_NAME}}.")


def test_nothing_moves_until_the_press_that_left_the_field_is_over(compiled):
    assert last(compiled, ["leave", "store_fname", "Ann"])["letter"] == LETTER


def test_sending_the_form_does_not_wait(compiled):
    state = last(compiled, ["leave", "store_fname", "Ann"], ["submit"])
    assert "Ann" not in state["letter"]


def test_text_put_in_with_no_event_comes_out_when_the_form_is_sent(compiled):
    state = last(
        compiled,
        ["letter", "Ann was denied."],
        ["submit"],
        letter="",
        typed={"store_fname": "Ann"},
    )
    assert state["letter"] == "{{FIRST_NAME}} was denied."


def test_put_back_restores_every_place_and_stays_through_later_passes(compiled):
    state = last(
        compiled,
        ["type", "store_fname", "Ann"],
        ["press", "Put back", "Ann"],
        ["type", "store_lname", "Doe"],
        ["submit"],
    )
    assert state["letter"] == LETTER.replace("Doe", "{{LAST_NAME}}")
    assert state["rows"][-1].startswith("Ann was put back")


def test_remove_again_takes_it_back_out(compiled):
    state = last(
        compiled,
        ["type", "store_fname", "Ann"],
        ["press", "Put back", "Ann"],
        ["press", "Remove again", "Ann"],
    )
    assert "Ann" not in state["letter"]


def test_put_back_follows_what_was_typed_since(compiled):
    state = last(
        compiled,
        ["type", "store_fname", "Ann"],
        ["edit", "Ref 7. To {{FIRST_NAME}} was denied."],
        ["edit", "Ref 7. To {{FIRST_NAME}} was not denied."],
        ["press", "Put back", "Ann"],
        letter="To Ann was denied.",
    )
    assert state["letter"] == "Ref 7. To Ann was not denied."


def test_a_name_put_back_in_one_letter_comes_out_of_the_next(compiled):
    state = last(
        compiled,
        ["type", "store_fname", "Ann"],
        ["press", "Put back", "Ann"],
        ["letter", "A second letter, about Ann."],
        ["submit"],
    )
    assert state["letter"] == "A second letter, about {{FIRST_NAME}}."


def test_emptying_a_field_does_not_return_the_name_to_the_letter(compiled):
    state = last(
        compiled, ["type", "store_fname", "Ann"], ["type", "store_fname", ""]
    )
    assert "Ann" not in state["letter"]


def test_a_label_inside_another_goes_back_as_the_letter_first_said_it(compiled):
    """Both "Dear" and "Patient" find Bob: one entry, holding the name."""
    said = "Dear Patient Bob, denied."
    removed, back = run(
        compiled, letter=said, steps=[["press", "Put back", "Bob"]]
    )["states"]
    assert "Bob" not in removed["letter"]
    assert back["letter"] == said


def test_prose_about_a_patient_is_left_alone(compiled):
    prose = "The patient has tried this. Your inpatient stay. PATIENT was seen."
    assert last(compiled, letter=prose)["letter"] == prose


def test_a_second_pass_changes_nothing(compiled):
    letter = (
        "Dear Ann Doe,\nPatient: Ann Doe\nMember: Ann Doe\n"
        "Subscriber ID: XYZ1\nGroup number: 55\nGroup: 77\n"
    )
    first, second = run(
        compiled, letter=letter, typed={"store_fname": "Ann"}, steps=[["submit"]]
    )["states"]
    assert first == second


def test_the_on_device_pass_finds_the_text_as_it_was_read(compiled):
    state = last(
        compiled,
        ["type", "store_fname", "Ann"],
        ["swap", "To Ann Doe.", "To Ann B. Doe."],
    )
    assert state["letter"].startswith("To {{FIRST_NAME}} B. Doe.")
    assert "Ann" not in state["letter"]


@pytest.mark.parametrize("now_typed", ["", "Joan"])
@pytest.mark.parametrize(
    "swap",
    [
        # The model's pass ends with a message only, and changes nothing.
        ("denied", "denied"),
        # Its reading of the page the name is on replaces the text.
        ("To Ann Doe. The", "To: Ann  Doe. A"),
        # Its reading is added below, with the name in it a second time.
        ("denied.", "denied. To Ann Doe."),
    ],
)
def test_the_on_device_pass_returns_no_name_the_field_no_longer_has(
    compiled, now_typed, swap
):
    state = last(
        compiled,
        ["type", "store_fname", "Ann"],
        ["type", "store_fname", now_typed],
        ["swap", *swap],
        ["submit"],
    )
    assert "Ann" not in state["letter"]
    assert "Ann is now {{FIRST_NAME}}" in state["rows"][0]


def test_undoing_a_reading_that_misread_the_name_does_not_return_it(compiled):
    state = last(
        compiled,
        ["type", "store_fname", "Ann"],
        ["type", "store_fname", ""],
        ["swap", "Ann", "Arn"],
        ["swap", "Arn", "Ann"],
    )
    assert "Ann" not in state["letter"]


def test_the_on_device_pass_leaves_in_what_the_person_put_back(compiled):
    state = last(
        compiled,
        ["type", "store_fname", "Ann"],
        ["press", "Put back", "Ann"],
        ["type", "store_fname", ""],
        ["swap", "asthma", "eczema"],
    )
    assert state["letter"] == LETTER.replace("asthma", "eczema")


def test_a_reading_that_replaces_most_of_the_letter_keeps_what_was_put_back(compiled):
    reading = "Page one of a much longer reading: Ann has asthma."
    state = last(
        compiled,
        ["type", "store_fname", "Ann"],
        ["press", "Put back", "Ann"],
        ["swap", "To Ann.", reading],
        letter="To Ann.",
    )
    assert state["letter"] == reading


def test_a_name_typed_in_the_wrong_box_gets_the_right_placeholder(compiled):
    state = last(
        compiled,
        ["type", "store_fname", "Doe"],
        ["type", "store_fname", "Ann"],
        ["type", "store_lname", "Doe"],
        letter="To Doe. Ann, denied.",
    )
    assert state["letter"] == "To {{LAST_NAME}}. {{FIRST_NAME}}, denied."
    assert "Matched the last name you typed." in state["rows"][0]


def test_a_removal_with_a_new_placeholder_can_still_be_put_back(compiled):
    result = run(
        compiled,
        letter="To Doe. Ann, denied. Doe",
        steps=[
            ["type", "store_fname", "Doe"],
            ["type", "store_fname", "Ann"],
            ["type", "store_lname", "Doe"],
            ["press", "Put back", "Doe"],
        ],
    )
    assert result["states"][-1]["letter"] == "To Doe. {{FIRST_NAME}}, denied. Doe"
    # And scrub.ts was told of every change.
    length = len("To Doe. Ann, denied. Doe")
    for start, end, now, _ in result["edits"]:
        length += now - (end - start)
    assert length == len(result["states"][-1]["letter"])


@pytest.mark.parametrize(
    "box, value, read, expected",
    [
        ("store_lname", "Doe", "For Doe.", "For {{LAST_NAME}}."),
        ("store_street", "5 Doe St", "At 5 Doe St.", "At {{ADDRESS}}."),
    ],
)
def test_a_reading_comes_out_as_the_fields_are_now(
    compiled, box, value, read, expected
):
    state = last(
        compiled,
        ["type", "store_fname", "Doe"],
        ["type", "store_fname", "Ann"],
        ["type", box, value],
        ["swap", "Denied.", read],
        letter="To Doe. Denied.",
    )
    assert state["letter"].endswith(expected)


def test_remove_again_works_after_the_field_is_emptied(compiled):
    state = last(
        compiled,
        ["type", "store_fname", "Ann"],
        ["press", "Put back", "Ann"],
        ["type", "store_fname", ""],
        ["press", "Remove again", "Ann"],
    )
    assert "Ann" not in state["letter"]


def test_no_name_is_offered_where_it_may_have_been_another_ones(compiled):
    """Both lines read the same once the names are out, so which of them was
    deleted can't be told, and neither name can be put back."""
    line = "Dear {{FIRST_NAME}} {{LAST_NAME}}"
    state = last(
        compiled,
        ["edit", line],
        ["submit"],
        letter="Dear Ann Doe\nDear Bob Roe",
    )
    assert (state["letter"], state["rows"]) == (line, [])


def test_deleting_one_line_leaves_the_others_to_be_put_back(compiled):
    state = last(
        compiled,
        ["edit", "Dear {{FIRST_NAME}} {{LAST_NAME}}\nClaim denied."],
        ["submit"],
        ["press", "Put back", "Ann Doe"],
        letter="Dear Ann Doe\nPage 1\nClaim denied.",
    )
    assert state["letter"] == "Dear Ann Doe\nClaim denied."


def test_each_change_is_reported_as_the_letter_stood(compiled):
    """scrub.ts moves the page it is following by these."""
    result = run(
        compiled,
        letter=LETTER,
        steps=[["type", "store_fname", "Ann"], ["press", "Put back", "Ann"]],
    )
    lengths = len(LETTER)
    for start, end, length, _ in result["edits"]:
        assert 0 <= start < end <= lengths
        lengths += length - (end - start)
    assert lengths == len(LETTER)
    assert len(result["edits"]) == 4


def test_nothing_of_the_person_is_logged(compiled):
    logs = run(compiled, letter=LETTER, steps=[["type", "store_fname", "Ann"]])["logs"]
    assert not any("Ann" in line for line in logs), logs


ABOUT_YOU = [
    ["type", "store_fname", "Ann"],
    ["type", "store_lname", "Doe"],
    ["type", "email", "ann.doe@example.com"],
    ["type", "store_street", "77 Doe St"],
]


def test_the_order_the_fields_are_filled_in_does_not_matter(compiled):
    letter = "Dear Ann Doe, we wrote to ann.doe@example.com and 77 Doe St."
    ends = {
        last(compiled, *steps, letter=letter)["letter"]
        for steps in itertools.permutations(ABOUT_YOU)
    }
    assert ends == {
        "Dear {{FIRST_NAME}} {{LAST_NAME}}, we wrote to "
        "{{Your Email Address}} and {{ADDRESS}}."
    }


def test_a_longer_name_leaves_no_part_of_it_behind(compiled):
    state = last(
        compiled,
        ["type", "store_fname", "Ann"],
        ["type", "store_fname", "Ann-Marie"],
        letter="We saw Ann-Marie.",
    )
    assert state["letter"] == "We saw {{FIRST_NAME}}."


def test_an_old_name_and_a_street_that_overlap_both_come_out(compiled):
    state = last(
        compiled,
        ["type", "store_fname", "Ann Smith"],
        ["type", "store_fname", ""],
        ["type", "store_street", "Smith Road 12345"],
        ["swap", "seen.", "seen at Ann Smith Road 12345."],
        letter="Ann Smith was seen.",
    )
    assert state["letter"] == (
        "{{FIRST_NAME}} was seen at {{FIRST_NAME}} {{ADDRESS}}."
    )


@pytest.mark.parametrize(
    "letter, original",
    [
        ("Dear Ann Doe\nYour claim is denied.", "Ann Doe"),
        ("Dear Ann\nYour claim is denied.", "Ann"),
        ("Member: Ann Doe was seen.", "Ann"),
        ("Patient: Ann Doe was seen.", "Ann"),
        ("Patient Name: Ann Doe\nSeen.", "Ann Doe"),
        ("Subscriber ID: XYZ 123-45.", "XYZ 123-45"),
        ("Group ID: 55555.", "55555"),
        ("Group: 55555.", "55555"),
    ],
)
def test_what_a_label_took_out_stays_in_once_put_back(compiled, letter, original):
    states = run(
        compiled, letter=letter, steps=[["press", "Put back", original], ["submit"]]
    )["states"]
    assert states[0]["letter"] != letter
    assert states[-1]["letter"] == letter


@pytest.mark.parametrize("label", ["Dear", "Patient name:", "Member name:"])
def test_a_first_name_put_back_goes_back_after_a_label_too(compiled, label):
    state = last(
        compiled,
        ["press", "Put back", "Ann"],
        ["submit"],
        letter=f"{label} Ann Doe, we saw Ann.",
        typed={"store_fname": "Ann", "store_lname": "Doe"},
    )
    assert state["letter"] == f"{label} Ann {{{{LAST_NAME}}}}, we saw Ann."


def test_words_a_half_typed_name_took_go_back(compiled):
    state = last(
        compiled,
        ["type", "store_fname", "A"],
        ["type", "store_fname", "Ann"],
        letter="Ann had a cold and a cough.",
    )
    assert state["letter"] == "{{FIRST_NAME}} had a cold and a cough."


def test_a_full_name_split_over_two_fields_gets_both_placeholders(compiled):
    state = last(
        compiled,
        ["type", "store_fname", "Ann Doe"],
        ["type", "store_fname", "Ann"],
        ["type", "store_lname", "Doe"],
        letter="To Ann Doe.",
    )
    assert state["letter"] == "To {{FIRST_NAME}} {{LAST_NAME}}."


def test_a_reading_uses_the_placeholders_of_the_last_correction(compiled):
    state = last(
        compiled,
        ["type", "store_fname", "Doe"],
        ["type", "store_fname", ""],
        ["type", "store_lname", "Doe"],
        ["type", "store_lname", ""],
        ["swap", "seen.", "seen. Doe was well."],
        letter="Doe was seen.",
    )
    assert state["letter"] == "{{LAST_NAME}} was seen. {{LAST_NAME}} was well."


def test_cutting_most_of_the_letter_keeps_what_was_put_back(compiled):
    state = last(
        compiled,
        ["type", "store_fname", "Ann"],
        ["press", "Put back", "Ann"],
        ["edit", "To Ann Doe."],
        ["submit"],
    )
    assert state["letter"] == "To Ann Doe."


def test_deleting_one_of_a_repeated_name_keeps_the_rest_put_back(compiled):
    state = last(
        compiled,
        ["type", "store_fname", "Ann"],
        ["press", "Put back", "Ann"],
        ["edit", "Ann Ann."],
        ["submit"],
        letter="Ann Ann Ann.",
    )
    assert state["letter"] == "Ann Ann."


def test_a_page_added_while_typing_keeps_what_can_be_put_back(compiled):
    state = last(
        compiled,
        ["type", "store_fname", "Ann"],
        ["append", " Page two for Ann."],
        ["edit", "So: {{FIRST_NAME}} was denied. Page two for Ann."],
        ["submit"],
        ["press", "Put back", "Ann"],
        letter="Ann was denied.",
    )
    assert state["letter"] == "So: Ann was denied. Page two for Ann."


BOBS_PAGE = (
    "\nBob Rivera\n123 Sample Street\nSpringfield, IL 62701\n\n"
    "Patient Name: Bob Rivera\nMember ID: XYZ000000\n\nDear Bob Rivera,\n"
)


@pytest.mark.parametrize(
    "first_page, first_name",
    [("Your claim was denied.\n", "Bob"), ("Dear Jordan Example,\n", "")],
)
def test_a_second_page_is_not_read_as_the_only_person(
    compiled, first_page, first_name
):
    """Jordan's name is out of the letter by the time Bob's page arrives, and
    two people in one letter fill in neither."""
    state = last(
        compiled, ["submit"], ["append", BOBS_PAGE], ["fill"], letter=first_page
    )
    assert state["fields"]["store_fname"] == first_name


def test_placeholders_there_when_the_page_opens_are_counted(compiled):
    state = last(compiled, letter="To {{FIRST_NAME}} {{LAST_NAME}}.")
    assert state["status"] == "2 placeholders were already in your letter."


def test_what_was_put_back_stays_in_when_the_page_opens_again(compiled):
    first = run(
        compiled,
        letter=LETTER,
        steps=[["type", "store_fname", "Ann"], ["press", "Put back", "Ann"]],
    )
    again = last(
        compiled,
        ["submit"],
        letter=first["states"][-1]["letter"],
        typed={"store_fname": "Ann"},
        stored=first["store"],
    )
    assert again["letter"] == LETTER


def test_what_was_put_back_in_another_letter_is_not_kept(compiled):
    first = run(
        compiled,
        letter=LETTER,
        steps=[["type", "store_fname", "Ann"], ["press", "Put back", "Ann"]],
    )
    other = last(
        compiled,
        letter="For Ann.",
        typed={"store_fname": "Ann"},
        stored=first["store"],
    )
    assert other["letter"] == "For {{FIRST_NAME}}."


def test_undo_after_a_removal_takes_back_the_typing_and_no_name(compiled):
    states = run(
        compiled,
        letter="Ann was denied.",
        steps=[
            ["edit", "Ann was denied. Please help."],
            ["type", "store_fname", "Ann"],
            ["undo"],
            ["redo"],
        ],
    )["states"]
    assert [state["letter"] for state in states[2:]] == [
        "{{FIRST_NAME}} was denied. Please help.",
        "{{FIRST_NAME}} was denied.",
        "{{FIRST_NAME}} was denied. Please help.",
    ]


def test_undo_of_a_deleted_line_brings_its_name_back_taken_out(compiled):
    state = last(
        compiled,
        ["type", "store_fname", "Ann"],
        ["edit", "Denied."],
        ["undo"],
        letter="Ann was seen. Denied.",
    )
    assert state["letter"] == "{{FIRST_NAME}} was seen. Denied."


@pytest.mark.parametrize(
    "prose",
    [
        "Inpatient Hospital stay",
        "Outpatient Surgery Center",
        "The Patient Protection and Affordable Care Act",
        "Patient Responsibility: $50",
        "The Patient Bill of Rights",
        "the patient may appeal",
        "Patient name:\nClaim 627012",
        "Dear Appeals Department,",
        "Use the group number on your card",
        "the patient has tried it and the patient responded",
    ],
)
def test_words_after_a_label_that_are_nobodys_stay(compiled, prose):
    assert last(compiled, letter=prose)["letter"] == prose


@pytest.mark.parametrize(
    "said, left",
    [
        ("the patient jordan was denied", "jordan"),
        ("Patient Name: Jordan A. Rivera", "Rivera"),
        ("Dear Bill,", "Bill"),
        ("Patient: May was seen", "May"),
        ("Ref G12Patient: Kim", "Kim"),
        ("Patient's name: Zoë Núñez-O’Neill", "Neill"),
    ],
)
def test_a_name_after_a_label_comes_out(compiled, said, left):
    assert left not in last(compiled, letter=said)["letter"]


@pytest.mark.parametrize(
    "letter, key, value",
    [
        ("Subscriber ID: XYZ123", "subscriber_id", "XYZ123"),
        ("Subscriber number 998-77", "subscriber_id", "998-77"),
        ("Subscriber ID: ABC-123-XY", "subscriber_id", "ABC-123-XY"),
        ("Group ID: 55555 12 Day St", "group_id", "55555"),
        ("Group ID: 55555Patient: Kim", "group_id", "55555"),
        ("Group ID 55555", "group_id", "55555"),
        ("Group #: 55555", "group_id", "55555"),
        ("Group ID: A123GROUP456.", "group_id", "A123GROUP456"),
        ("Group ID: G123Dear Ann", "group_id", "G123"),
    ],
)
def test_the_whole_id_is_kept_for_the_appeal(compiled, letter, key, value):
    assert json.loads(run(compiled, letter=letter)["store"][key])["value"] == value


@pytest.mark.parametrize("word", ["GROUP", "SUBSCRIBER", "MEMBER", "PATIENT", "DEAR"])
def test_a_label_word_inside_an_id_comes_out_with_it(compiled, word):
    state = last(compiled, letter=f"Subscriber ID: AB123{word}456. Denied.")
    assert state["letter"] == "Subscriber ID: {{SCSID}}. Denied."


def test_two_ids_run_together_both_come_out(compiled):
    state = last(compiled, letter="Subscriber ID: G123Group ID: 456")
    assert state["letter"] == "Subscriber ID: {{SCSID}}Group ID: {{GPID}}"


def test_no_id_is_kept_from_prose(compiled):
    store = run(compiled, letter="The group number on your card.")["store"]
    assert "group_id" not in store
