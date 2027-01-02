"""check_coverage_sources: which coverage entries need rereading."""

import datetime
from io import StringIO
from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from fighthealthinsurance.management.commands import check_coverage_sources as command
from fighthealthinsurance.state_policies import StatePolicy

TODAY = datetime.date.today()
QUOTE = "The plan shall cover thirty visits in each calendar year."
PAGE = "<p>The plan shall cover&nbsp;thirty visits in each calendar year.</p>" + (
    "<p>Other words of the rule.</p>" * 30
)


def _table(**changes):
    fields = {
        "source": "Ohio rule 1",
        "url": "https://example.gov/rule",
        "dated": "",
        "text": "Covers 30 visits.",
        "quote": QUOTE,
        "checked": TODAY,
    }
    return {"OH": {"therapy": (StatePolicy(**{**fields, **changes}),)}}


def _run(table, *args, page=None, amended=datetime.date(2020, 1, 1)):
    """The command's output and its error, with the network replaced."""
    out = StringIO()
    error = None
    with (
        patch.object(command, "STATE_MEDICAID_POLICIES", table),
        patch.object(command, "STATE_SERVICE_LAWS", {}),
        patch.object(command, "_fetch", return_value=page),
        patch.object(command, "_last_amended", return_value=amended),
    ):
        try:
            call_command("check_coverage_sources", *args, stdout=out)
        except CommandError as e:
            error = str(e)
    return out.getvalue(), error


def test_unchanged_source_is_not_reported():
    out, error = _run(_table(), page=command.page_text(PAGE.encode()))
    assert error is None
    assert "Ohio rule 1" not in out


def test_source_without_the_quote_is_changed():
    out, error = _run(_table(), page="The plan shall cover twenty visits.")
    assert error == "1 sources changed."
    assert "CHANGED: 1\n  OH Medicaid therapy: Ohio rule 1" in out


def test_unreadable_source_is_not_called_changed():
    out, error = _run(_table(), page=None)
    assert error is None
    assert "COULD NOT READ: 1\n  OH Medicaid therapy: Ohio rule 1" in out


def test_regulation_amended_since_the_last_reading_is_changed():
    later = command.RULES_CHECKED + datetime.timedelta(days=1)
    out, error = _run(_table(), page=QUOTE, amended=later)
    assert error is not None
    assert f"42 C.F.R. § 423.120 amended {later}" in out


@pytest.mark.parametrize(
    "changes, line",
    [
        ({"ends": TODAY - datetime.timedelta(days=1)}, "remove or replace"),
        ({"ends": TODAY + datetime.timedelta(days=30)}, "ends 2"),
        ({"starts": TODAY + datetime.timedelta(days=30)}, "starts 2"),
        ({"checked": TODAY - datetime.timedelta(days=181)}, "last read 2"),
    ],
)
def test_dates_are_reported_without_fetching(changes, line):
    with patch.object(command.requests, "get") as get:
        out, _ = _run(_table(**changes), "--offline", "--state", "oh")
    get.assert_not_called()
    assert line in out


def test_entry_in_force_and_just_read_has_no_date_to_report():
    out, _ = _run(_table(), "--offline", "--state", "OH")
    assert "DATES: 0" in out


def test_unknown_state_is_an_error():
    assert _run(_table(), "--state", "ZZ")[1] == "No state entry has that state and topic."


@pytest.mark.parametrize(
    "page",
    [
        "The plan shall\n  cover thirty visits in each calendar year.",
        # A bill numbers its lines.
        "1  The plan shall cover\n2  thirty visits in each\n3  calendar year.",
    ],
)
def test_quote_is_found_however_the_page_sets_it(page):
    assert command.has_quote(page, QUOTE)


def test_changed_number_is_noticed():
    assert not command.has_quote("A BMI of 35 or more.", "A BMI of 30 or more.")


def test_script_and_style_text_is_left_out():
    html = b"<script>var a = 1;</script><style>p{}</style><p>Rule &amp; text</p>"
    assert command.page_text(html) == "Rule & text"


@pytest.mark.parametrize(
    "body",
    [
        "<title>Captcha</title>" + "<p>Please show that you are a person.</p>" * 20,
        "<p>Not found</p>",
    ],
)
def test_block_and_error_pages_are_unreadable(body):
    with patch.object(command.requests, "get") as get:
        get.return_value.content = body.encode()
        assert command._fetch("https://example.gov/rule") is None


def test_full_page_is_readable():
    with patch.object(command.requests, "get") as get:
        get.return_value.content = PAGE.encode()
        assert command.has_quote(command._fetch("https://example.gov/rule"), QUOTE)
