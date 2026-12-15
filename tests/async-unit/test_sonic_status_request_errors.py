"""Once Sonic has taken a fax, a status request that fails (a timeout, a
dropped connection) is no news for that round. It used to raise out of the
send, and FlexibleFaxMagic's second attempt then submitted the same fax
again. Nothing here reaches Sonic: its HTTP is stubbed and no sleep waits."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest
import requests

from fighthealthinsurance.fax_status import FAILURE_OUR_SIDE
from fighthealthinsurance.fax_utils import FaxSendReport, FlexibleFaxMagic, SonicFax

FILE = "fax_send_crumpler_appeal.pdf"
PATH = f"/tmp/{FILE}"
NUMBER = "14255555555"


def _page(status: str = "") -> str:
    """Sonic's send history: someone else's fax, and ours once it has a
    ``status``."""
    ours = f"<tr ><td>{FILE}</td><td>{status}</td></tr>" if status else ""
    return f"<table><tr ><td>mahoney.pdf</td><td>failed</td></tr>{ours}</table>"


class _Sonic(SonicFax):
    """Sonic with login and submit stubbed and counted. Each status request
    takes the next of ``answers``, a page's text or an error to raise; the
    last one repeats."""

    base_cost = 0
    cost_per_page = 0

    def __init__(self, *answers) -> None:
        self.answers = answers
        self.submitted = 0
        self.asked = 0

    def _login(self, s, timeout=None):
        return {}

    def _send_fax_non_blocking(self, s, cookies, destination, path, dest_name=None):
        self.submitted += 1

    def status_request(self, *args, **kwargs):
        """Stands in for the session's get."""
        answer = self.answers[min(self.asked, len(self.answers) - 1)]
        self.asked += 1
        if isinstance(answer, Exception):
            raise answer
        return SimpleNamespace(text=answer)


async def _no_sleep(_seconds) -> None:
    return None


def _stubbed(sonic: _Sonic):
    return (
        patch("fighthealthinsurance.fax_utils.asyncio.sleep", _no_sleep),
        patch.object(requests.Session, "get", side_effect=sonic.status_request),
    )


async def _send(sonic: _Sonic):
    """Send one fax through FlexibleFaxMagic, as the app does."""
    report = FaxSendReport()

    async def _one_transmission(*args, **kwargs):
        return [PATH]

    no_sleep, get = _stubbed(sonic)
    with (
        patch.object(FlexibleFaxMagic, "assemble_outputs", _one_transmission),
        patch("fighthealthinsurance.fax_utils.PdfReader") as reader,
        patch("fighthealthinsurance.fax_utils.time.sleep"),
        no_sleep,
        get,
    ):
        reader.return_value.pages = [object()]
        sent = await FlexibleFaxMagic([sonic]).send_fax(
            input_paths=["/tmp/letter.pdf"],
            extra="",
            destination=NUMBER,
            blocking=True,
            professional=False,
            report=report,
        )
    return sent, report


async def _send_on_sonic(sonic: _Sonic):
    """One send on Sonic alone; what it returned and what it noted."""
    no_sleep, get = _stubbed(sonic)
    with (
        no_sleep,
        get,
        patch("fighthealthinsurance.fax_utils.note_fax_failure") as note,
    ):
        sent = await sonic.send_fax_blocking(destination=NUMBER, path=PATH)
    return sent, [call.args for call in note.call_args_list]


TIMED_OUT = requests.Timeout("read timed out")
DROPPED = requests.ConnectionError("connection reset")


@pytest.mark.asyncio
async def test_a_status_request_that_times_out_once_does_not_send_the_fax_again():
    sonic = _Sonic(_page(), TIMED_OUT, _page("in-queue"), _page("success"))
    sent, _report = await _send(sonic)
    assert (sent, sonic.submitted) == (True, 1)


@pytest.mark.asyncio
async def test_a_status_request_that_times_out_is_not_noted_as_a_failure():
    sonic = _Sonic(_page(), TIMED_OUT, _page("in-queue"), _page("success"))
    _sent, report = await _send(sonic)
    assert (report.failure_reason, report.details) == (None, [])


@pytest.mark.asyncio
async def test_the_first_status_request_failing_does_not_send_the_fax_again():
    sonic = _Sonic(TIMED_OUT, _page("in-queue"), _page("success"))
    sent, _report = await _send(sonic)
    assert (sent, sonic.submitted) == (True, 1)


@pytest.mark.asyncio
async def test_a_dropped_connection_while_waiting_for_the_result_is_polled_past():
    sonic = _Sonic(
        _page("in-queue"), _page("in-queue"), DROPPED, TIMED_OUT, _page("success")
    )
    sent, _report = await _send(sonic)
    assert (sent, sonic.submitted) == (True, 1)


@pytest.mark.asyncio
async def test_a_fax_sonic_reports_failed_after_a_lost_request_is_still_a_failure():
    sonic = _Sonic(_page("in-queue"), _page("in-queue"), TIMED_OUT, _page("failed"))
    sent, notes = await _send_on_sonic(sonic)
    assert sent is False
    assert len(notes) == 1 and notes[0][0].startswith("Sonic: ")


@pytest.mark.asyncio
async def test_status_requests_that_all_fail_end_as_a_fax_that_never_showed_up():
    sonic = _Sonic(TIMED_OUT)
    sent, notes = await _send_on_sonic(sonic)
    assert sent is False
    assert notes == [
        ("Sonic: fax never showed up in the send history", FAILURE_OUR_SIDE)
    ]


@pytest.mark.asyncio
async def test_status_requests_that_all_fail_are_asked_no_more_often_than_before():
    sonic = _Sonic(TIMED_OUT)
    await _send_on_sonic(sonic)
    # The one before the loop, then five looking for the fax.
    assert sonic.asked == 6


@pytest.mark.asyncio
async def test_requests_failing_once_the_fax_showed_up_end_as_timed_out_waiting():
    sonic = _Sonic(_page("in-queue"), _page("in-queue"), TIMED_OUT)
    sent, notes = await _send_on_sonic(sonic)
    assert sent is False
    assert notes == [("Sonic: timed out waiting for a final status",)]
    # The two that showed the fax, then 25 waiting for its result.
    assert sonic.asked == 27


@pytest.mark.asyncio
async def test_the_last_row_seen_is_still_noted_when_later_requests_fail():
    sonic = _Sonic(_page("in-queue"), _page("in-queue"), _page("retrying"), TIMED_OUT)
    _sent, notes = await _send_on_sonic(sonic)
    ((detail,),) = notes
    assert detail.startswith("Sonic: timed out waiting for a final status: ")
    assert "retrying" in detail and "mahoney" not in detail


@pytest.mark.asyncio
async def test_an_error_that_is_not_a_request_failing_still_raises():
    sonic = _Sonic(_page(), ValueError("not a requests error"))
    with pytest.raises(ValueError):
        await _send_on_sonic(sonic)


@pytest.mark.asyncio
async def test_a_submit_that_fails_still_raises():
    class _SubmitFails(_Sonic):
        def _send_fax_non_blocking(self, *args, **kwargs):
            raise requests.Timeout("upload timed out")

    sonic = _SubmitFails(_page("success"))
    with pytest.raises(requests.Timeout):
        await _send_on_sonic(sonic)
    assert sonic.asked == 0


@pytest.mark.asyncio
async def test_a_login_that_fails_still_raises():
    class _LoginFails(_Sonic):
        def _login(self, s, timeout=None):
            raise requests.ConnectionError("no route")

    sonic = _LoginFails(_page("success"))
    with pytest.raises(requests.ConnectionError):
        await _send_on_sonic(sonic)
    assert (sonic.submitted, sonic.asked) == (0, 0)
