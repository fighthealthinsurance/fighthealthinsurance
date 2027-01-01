import asyncio
import contextvars
import html
import os
import re
import shlex
import tempfile
from typing import Awaitable, Callable, Mapping, Optional, ParamSpec, Tuple, TypeVar

import asyncssh
import requests
from asgiref.sync import sync_to_async
from paramiko import SSHClient
from pypdf import PdfReader, PdfWriter
from requests import Session
from loguru import logger

from .fax_status import (
    FAILURE_BUSY,
    FAILURE_DISCONNECTED,
    FAILURE_INVALID_NUMBER,
    FAILURE_NO_ANSWER,
    FAILURE_OUR_SIDE,
    FAILURE_VOICE,
    REMOTE_LINE_FAILURES,
    WRONG_NUMBER_FAILURES,
)
from .utils import _try_pandoc_engines, pandoc_convert_command

# ExternalServiceHealth row for FaxyMcFaxFace's modem check (the staff status
# page reads it).
FAXY_MODEM_HEALTH_SERVICE = "fax_modem_faxymcfaxface"

_P = ParamSpec("_P")
_R = TypeVar("_R")


def _off_loop(fn: Callable[_P, _R]) -> Callable[_P, Awaitable[_R]]:
    """Run a blocking call (Sonic's HTTP, paramiko's ssh) in a worker thread.

    On the event loop a stalled call would freeze every task, and
    FlexibleFaxMagic's asyncio.timeout could not fire until it returned. In a
    thread it holds only that thread, for as long as the call's own timeout
    lets it, and the send can give up on it. Plain asgiref, not
    database_sync_to_async: these touch no ORM. thread_sensitive=False so a
    hung call doesn't also stall everything queued on the shared sync thread.
    """
    return sync_to_async(fn, thread_sensitive=False)


FROM_FAX = os.getenv("FROM_FAX", "4158407591")
FROM_VOICE = os.getenv("FROM_VOICE", "2029383266")


# What the fax backends say when a call fails, mapped to why. Checked in
# order: a number that is out of service often also reports "no answer", so
# the more specific reasons come first. HylaFAX's wording is from its
# call-status table (faxstat's Status column, sendfax -w's output); Sonic's
# history page shows the carrier's message beside "failed".
_FAILURE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        # Our own phone line / modem: first, so "modem busy" is ours.
        FAILURE_OUR_SIDE,
        re.compile(
            r"no local dial ?tone|no dial ?tone|no modem"
            r"|modem (?:is )?(?:busy|wedged|not ready|error|in use)"
            r"|unable to (?:open|lock|setup) modem",
            re.IGNORECASE,
        ),
    ),
    (
        FAILURE_DISCONNECTED,
        re.compile(
            r"disconnected|not in service|no longer in service|out of service"
            r"|unobtainable|unallocated|vacant (?:code|number)"
            r"|special information tone|intercept"
            r"|cannot be completed|can ?not be completed|has been changed"
            r"|call rejected|number changed",
            re.IGNORECASE,
        ),
    ),
    (
        FAILURE_INVALID_NUMBER,
        re.compile(
            r"invalid (?:dial ?string|dialing|number|destination|phone)"
            r"|bad (?:dial ?string|number)|no calling|special svc",
            re.IGNORECASE,
        ),
    ),
    (
        FAILURE_VOICE,
        re.compile(
            # A person or a phone menu picked up: no fax tone ever came.
            # Not training / protocol failures ("Failure to train remote
            # modem", "Phase A failure", "No response to DCS"): there a fax
            # machine did answer and the two couldn't agree, so those stay
            # unclassified rather than blame a real fax number.
            r"voice|human|ringback detected, no answer without ced"
            r"|no answer without ced|no carrier|no fax (?:tone|carrier|answer)"
            r"|not a fax|no remote fax|no ced",
            re.IGNORECASE,
        ),
    ),
    (FAILURE_BUSY, re.compile(r"\bbusy\b", re.IGNORECASE)),
    (FAILURE_NO_ANSWER, re.compile(r"no answer|not answer", re.IGNORECASE)),
)

_TAG = re.compile(r"<[^>]+>")


def classify_fax_failure(text: Optional[str]) -> Optional[str]:
    """Why a fax failed, from whatever text a backend gave back.

    Returns one of the ``FAILURE_*`` constants in :mod:`fax_status`, or None
    when nothing in ``text`` is recognised. HTML (Sonic's history rows) is
    reduced to its text first so a tag never reads as a reason.
    """
    if not text:
        return None
    plain = html.unescape(_TAG.sub(" ", text))
    for reason, pattern in _FAILURE_PATTERNS:
        if pattern.search(plain):
            return reason
    return None


class FaxSendReport(object):
    """What one send learned about why it failed, for the caller to keep.

    ``FlexibleFaxMagic.send_fax`` puts it in a context variable for the
    duration of the send, so the backends can note what they saw without
    every backend's signature (and every test double of one) changing.
    What a call actually reached beats what broke on our side: a reason
    about the number itself (voice / dead / invalid) wins over busy or no
    answer, which win over our own trouble (a backend login, a modem). So
    "Sonic's login failed, then HylaFAX reached a phone menu" reads as the
    phone menu. Ties keep the first reason.
    """

    def __init__(self) -> None:
        self.failure_reason: Optional[str] = None
        self.details: list[str] = []

    def note(
        self,
        detail: str,
        reason: Optional[str] = None,
        classify: bool = True,
        otherwise: Optional[str] = None,
    ) -> None:
        """Record a backend's failure message, classifying it when no reason
        is given and ``classify`` is set; ``otherwise`` is the reason when
        nothing in it is recognised. Details are kept short: they go in a
        support email."""
        detail = " ".join(html.unescape(_TAG.sub(" ", detail)).split())[:300]
        if detail and detail not in self.details:
            self.details.append(detail)
        if reason is None and classify:
            reason = classify_fax_failure(detail)
        if reason is None:
            reason = otherwise
        if reason is None:
            return
        if self.failure_reason is None or _rank(reason) > _rank(self.failure_reason):
            self.failure_reason = reason

    @property
    def detail(self) -> str:
        return " | ".join(self.details)[:1000]


def _rank(reason: str) -> int:
    if reason in WRONG_NUMBER_FAILURES:
        return 3
    if reason in REMOTE_LINE_FAILURES:
        return 2
    return 1


_current_report: contextvars.ContextVar[Optional[FaxSendReport]] = (
    contextvars.ContextVar("fax_send_report", default=None)
)


def note_fax_failure(
    detail: str,
    reason: Optional[str] = None,
    classify: bool = True,
    otherwise: Optional[str] = None,
) -> None:
    """Note a failure message on the report of the send in progress, if any.

    Pass ``classify=False`` for text that is not a call result (a Python
    exception, a vendor web page), where words like "voice" mean nothing
    about the number we dialed."""
    report = _current_report.get()
    if report is not None:
        report.note(detail, reason, classify, otherwise)


class FaxSenderBase(object):
    base_cost = 0
    cost_per_page = 0
    # Avoid calling 211/etc.: the N11 service codes (211, 311, ..., 911),
    # either dialed bare or sitting where a geographic number's exchange
    # would be. N11 is never an assignable central-office code inside a
    # geographic area code, so "415-211-xxxx" can only be a typo or a trap.
    special_naps = re.compile(r"^1?(\d11|\d\d\d\d11)")
    # Toll-free numbers are handed out as flat 7-digit blocks, and their
    # middle three digits routinely look like a service code: 855-211-3699
    # is a real insurer fax line (fax 658, 2026-09-11, refused by both
    # backends and never dialed). The exchange half of the rule above does
    # not apply to them.
    toll_free_area_codes = ("800", "833", "844", "855", "866", "877", "888")
    professional = False

    def estimate_cost(self, destination: str, pages: int) -> int:
        return self.base_cost + self.cost_per_page * pages

    def parse_phone_number(self, input: str) -> str:
        """Parse a phone number, raise exception if it's a \"bad\" one."""
        numbers = re.findall(r"\d+", input)
        number_str = "".join(map(str, numbers))
        # Add 1 in front of any phone number we call
        if number_str[0] != "1":
            number_str = f"1{number_str}"
        if number_str.startswith("1900"):
            raise Exception("No calling 1900 numbers")
        if number_str.startswith("1911"):
            raise Exception("No trying to call 911 this is for faxes.")
        if number_str.startswith("10"):
            raise Exception("No trying to call the operator")
        if self.special_naps.match(number_str) and not self._is_toll_free(number_str):
            raise Exception("No calling special svc numbers")
        return number_str

    def _is_toll_free(self, number_str: str) -> bool:
        """True for a normalized 1NPANXXXXXX number whose area code is toll-free."""
        return len(number_str) == 11 and number_str[1:4] in self.toll_free_area_codes

    async def send_fax(
        self,
        destination: str,
        path: str,
        dest_name: Optional[str] = None,
        blocking: bool = False,
    ) -> bool:
        try:
            destination = self.parse_phone_number(destination)
        except Exception as e:
            note_fax_failure(str(e), FAILURE_INVALID_NUMBER)
            raise
        if blocking:
            return await self.send_fax_blocking(
                destination=destination, path=path, dest_name=dest_name
            )
        else:
            return await self.send_fax_nonblocking(
                destination=destination, path=path, dest_name=dest_name
            )

    async def send_fax_blocking(
        self, destination: str, path: str, dest_name: Optional[str] = None
    ) -> bool:
        return True

    async def send_fax_nonblocking(
        self, destination: str, path: str, dest_name: Optional[str] = None
    ) -> bool:
        return True

    def check_health(self, timeout: Optional[float] = None) -> bool:
        """Return whether this backend is healthy.

        Base backends are assumed healthy once configured; only backends that
        support a cheap liveness probe (e.g. :class:`SonicFax`, which can do a
        login round-trip) override this. ``timeout`` is accepted (and ignored
        here) so callers can pass a probe budget uniformly to any backend.
        """
        return True


class SonicFax(FaxSenderBase):
    base_cost = 10
    cost_per_page = 2
    csrf_regex = re.compile(r"\"csrfKey\" value=\"(.*?)\"")
    headers = {
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7",
        "accept-encoding": "gzip, deflate, br, zstd",
        "accept-language": "en-US,en;q=0.9",
    }
    token: str
    password: str
    username: str
    # Each HTTP request to Sonic while sending; requests' own default is none.
    request_timeout_s = 30.0

    def __init__(self):
        username = os.getenv("SONIC_USERNAME")
        if username is None:
            raise Exception("Missing sonic username")
        else:
            self.username = username
        password = os.getenv("SONIC_PASSWORD")
        if password is None:
            raise Exception("Missing sonic password")
        else:
            self.password = password
        token = os.getenv("SONIC_TOKEN")
        if token is None:
            raise Exception("We need a token SONIC_TOKEN")
        else:
            self.token = token
        self.notification_email = os.getenv(
            "SONIC_NOTIFICATION_EMAIL", "support42@fighthealthinsurance.com"
        )

    def check_health(self, timeout: Optional[float] = None) -> bool:
        """Verify we can authenticate against the Sonic fax service.

        Logs in and then confirms the session can actually reach a
        members-only page. ``_login`` alone only rejects a response that
        contains the literal ``"Member Login"`` text, so a 4xx/5xx or
        maintenance page would otherwise be treated as a successful login.
        Here we additionally require the fax page to return HTTP 2xx
        (``raise_for_status``) and not be the login form, so the dashboard
        only reports Sonic healthy when it genuinely is.

        ``timeout`` is applied per HTTP request so a hung/slow Sonic can't
        stall the caller (e.g. the staff status page) indefinitely; it
        defaults to 3s when not supplied. The signature matches
        ``FaxSenderBase.check_health`` (``Optional[float]``) so the probe can
        pass its budget uniformly to any backend.
        """
        if timeout is None:
            timeout = 3.0
        with requests.Session() as s:
            cookies = self._login(s, timeout=timeout)
            r = s.get(
                "https://members.sonic.net/labs/fax/?a=history",
                headers=self.headers,
                cookies=cookies,
                timeout=timeout,
            )
            # 4xx/5xx (incl. 403/500/maintenance) -> not healthy.
            r.raise_for_status()
            # A bounced/expired session renders the login form instead.
            if "Member Login" in r.text:
                raise Exception("Sonic session not authenticated (got login page)")
            return True

    async def send_fax_blocking(
        self, destination: str, path: str, dest_name: Optional[str] = None
    ) -> bool:
        with requests.Session() as s:
            cookies = await _off_loop(self._login)(s, timeout=self.request_timeout_s)
            await _off_loop(self._send_fax_non_blocking)(
                s=s,
                cookies=cookies,
                destination=destination,
                path=path,
                dest_name=dest_name,
            )
            return await self._blocking_check_fax_status(
                s=s,
                cookies=cookies,
                destination=destination,
                path=path,
                dest_name=dest_name,
            )

    def _login(self, s: Session, timeout: Optional[float] = None) -> dict[str, str]:
        cookies = {"mt2FAToken": self.token}
        r = s.get(
            "https://members.sonic.net/",
            headers=self.headers,
            cookies=cookies,
            timeout=timeout,
        )
        r = s.post(
            "https://members.sonic.net/",
            data={"login": "login", "user": self.username, "pw": self.password},
            headers=self.headers,
            cookies=cookies,
            timeout=timeout,
        )
        if "Member Login" in r.text:
            raise Exception(f"Error logging into sonic got back {r.text}")
        return cookies

    async def _blocking_check_fax_status(
        self,
        s: Session,
        cookies: dict[str, str],
        destination: str,
        path: str,
        dest_name: Optional[str] = None,
    ) -> bool:
        # Sonic has the fax by now, so a status request that fails is no
        # news for that round, never a reason to raise and send it again.
        seen = await self._history_text(s, cookies) or ""
        # Get the filename but also just the name
        filename = self._get_filename(path)
        filename = filename.split("/")[-1]
        c = 0
        max_initial_count = 5
        max_final_count = 25
        # Polling check for the filename
        while c < max_initial_count:
            seen = await self._history_text(s, cookies) or ""
            c = c + 1
            await asyncio.sleep(c)
            if filename in seen:
                break
        if filename not in seen:
            note_fax_failure(
                "Sonic: fax never showed up in the send history",
                FAILURE_OUR_SIDE,
            )
            return False
        # A two page fax normally takes about two minutes
        await asyncio.sleep(120)
        c = 0
        chunk = None
        full = None
        while c < max_final_count:
            c = c + 1
            await asyncio.sleep(10 + c)
            page = await self._history_text(s, cookies)
            if page is None:
                # The last page seen still stands.
                continue
            full = page
            chunks = page.split("<tr ")
            for chunk in chunks:
                if filename in chunk:
                    # Core states we care about
                    if ">failed<" in chunk:
                        logger.warning(f"Fax failed: {chunk}")
                        note_fax_failure(f"Sonic: {chunk}")
                        return False
                    elif ">success<" in chunk:
                        logger.info(f"Fax succeeded: {chunk}")
                        return True
                    # More delay states
                    elif "in-queue" in chunk:
                        await asyncio.sleep(c * 3)
                        pass
                    elif "retrying" in chunk:
                        await asyncio.sleep(c * 5)
                    elif "transmitting" in chunk:
                        await asyncio.sleep(c * 2)
                        pass
                    else:
                        logger.debug(f"No status in chunk for {filename}")
                        pass
        logger.warning(f"Timed out waiting for fax status on file {filename}")
        # Sonic keeps retrying a number that won't answer as a fax; the last
        # row we saw may still say why.
        last_row = next((c for c in (full or "").split("<tr ") if filename in c), None)
        note_fax_failure(
            "Sonic: timed out waiting for a final status"
            + (f": {last_row}" if last_row else "")
        )
        return False

    async def _history_text(self, s: Session, cookies: dict[str, str]) -> Optional[str]:
        """The send history page, or None when the request for it failed
        (a timeout, a dropped connection)."""
        try:
            return (await self._history(s, cookies)).text
        except requests.RequestException as e:
            logger.warning(
                f"Sonic: a fax status request failed, polling on: {type(e).__name__}"
            )
            return None

    async def _history(self, s: Session, cookies: dict[str, str]) -> requests.Response:
        return await _off_loop(s.get)(
            "https://members.sonic.net/labs/fax/?a=history",
            headers=self.headers,
            cookies=cookies,
            timeout=self.request_timeout_s,
        )

    def _get_filename(self, path: str) -> str:
        _head, tail = os.path.split(path)
        return tail

    def _send_fax_non_blocking(
        self,
        s: Session,
        cookies: dict[str, str],
        destination: str,
        path: str,
        dest_name: Optional[str] = None,
    ):
        r = s.get(
            "https://members.sonic.net/labs/fax",
            headers=self.headers,
            cookies=cookies,
            timeout=self.request_timeout_s,
        )
        r.raise_for_status()
        csrf_matched = self.csrf_regex.search(r.text)
        if csrf_matched is None:
            raise Exception(f"No CSRF found in {r.text}")
        csrf_key = csrf_matched.group(1)
        filename = self._get_filename(path)
        with open(path, "rb") as f:
            r = s.post(
                "https://members.sonic.net/labs/fax/?a=upload",
                files={"filename": (filename, f)},
                timeout=60,
            )
        r.raise_for_status()
        r = s.post(
            "https://members.sonic.net/labs/fax/",
            data={
                "destination": destination,
                "a": "sendFax",
                "csrfKey": csrf_key,
                "coverTo": dest_name or destination or "HealthCo",
                "coverFrom": "Fight Health Insurance",
                "MAX_FILE_SIZE": "52428800",
                "email": self.notification_email,
                "fromVoice": FROM_VOICE,
                "fromFax": FROM_FAX,
                "message": "Fight Health Insurance",
                "includeCover": "1",
            },
            timeout=60,
        )
        r.raise_for_status()


class HylaFaxClient(FaxSenderBase):
    base_cost = 0
    cost_per_page = 0
    host: Optional[str]
    professional = True
    # The ExternalServiceHealth row the modem check records on, which the
    # staff status page shows (None: not recorded).
    modem_health_service: Optional[str] = None
    # Going above 9600 causes issues sometimes
    max_speed = 9600
    # Default is no modem specified which uses any modem on host
    default_modem: Optional[str] = None
    # Mapping from prefixes to modem names (e.g. so 1800 numbers)
    modem_mapping: Mapping[str, list[Optional[str]]] = {}

    def estimate_cost(self, destination: str, pages: int) -> int:
        if self.host is not None:
            return self.base_cost + self.cost_per_page * pages
        else:
            return 9999999999999999

    async def send_fax_blocking(
        self, destination: str, path: str, dest_name: Optional[str] = None
    ) -> bool:
        return await self._send_fax(
            destination=destination, path=path, dest_name=dest_name, blocking=True
        )

    async def send_fax_nonblocking(
        self, destination: str, path: str, dest_name: Optional[str] = None
    ) -> bool:
        return await self._send_fax(
            destination=destination, path=path, dest_name=dest_name, blocking=False
        )

    def _choose_modems(self, destination: str) -> list[Optional[str]]:
        """Choose the modem for a diven destination, returns any mapped modems + default"""
        prefix: str = destination[0:4]
        return self.modem_mapping.get(prefix, []) + [self.default_modem]

    def _host_strings(
        self, destination: str, modems: Optional[list[Optional[str]]] = None
    ) -> list[str]:
        """Compute the different host strings, this depends on if there is custom modem mappings.

        ``modems`` defaults to every modem ``_choose_modems`` picks for the destination.
        """
        if self.host is None:
            raise Exception("Need host")
        if modems is None:
            modems = self._choose_modems(destination)

        def __host_string(modem: Optional[str]) -> str:
            # Yes this is silly but mypy...
            if self.host is None:
                raise Exception("Need host")
            if modem is None:
                return self.host
            else:
                return f"{modem}@{self.host}"

        return list(map(__host_string, modems))

    async def _modem_problem(self, modem: str) -> Optional[Tuple[str, str]]:
        """Why ``modem`` can't place a call right now, or None when it can.

        A USB modem that drops off the fax host takes its faxgetty with it,
        but faxq keeps accepting jobs and ``faxstat -s`` keeps showing the
        modem's last status, so a ``sendfax -w`` would sit out the whole send
        timeout for a call nothing will ever place (FaxyMcFaxFace, Oct-Nov
        2026: every fax waited 20 minutes before going out through Sonic).
        The device node is the signal that doesn't lie.

        Returns ``(state, detail)``: state is "missing" (no device) or
        "unchecked" (the check itself failed, e.g. no ssh to the host)."""
        device = f"/dev/{modem}"
        exit_code, result_text = await self._run_command(["test", "-e", device])
        if exit_code == 0:
            return None
        if exit_code == 1:
            return ("missing", f"modem {modem} is not attached ({device} is missing)")
        return ("unchecked", f"could not check modem {modem}: {result_text}")

    async def _usable_modems(self, destination: str) -> list[Optional[str]]:
        """The modems ``_choose_modems`` picks for ``destination`` that are
        attached. An unnamed modem (HylaFAX's choice) can't be checked and is
        kept."""
        usable: list[Optional[str]] = []
        problems: list[str] = []
        for modem in self._choose_modems(destination):
            problem = None if modem is None else await self._modem_problem(modem)
            if problem is None:
                usable.append(modem)
                continue
            state, detail = problem
            logger.warning(f"Not faxing via {self}: {detail}")
            note_fax_failure(f"HylaFAX: {detail}", FAILURE_OUR_SIDE, classify=False)
            problems.append(f"{modem} {state}")
        await self._record_modem_health(problems)
        return usable

    async def _record_modem_health(self, problems: list[str]) -> None:
        """Record the modem check on this backend's ExternalServiceHealth row
        for the staff status page, which runs on pods with no ssh to the fax
        host. ``problems`` are "<modem> missing"/"<modem> unchecked", nothing
        from the host's output.
        Best effort, like every ExternalServiceHealth write."""
        if self.modem_health_service is None:
            return
        from fighthealthinsurance.models import ExternalServiceHealth

        if problems:
            await ExternalServiceHealth.anote_failure(
                self.modem_health_service, ", ".join(problems)
            )
        else:
            await ExternalServiceHealth.anote_success(self.modem_health_service)

    async def _upload_file(self, path: str) -> Optional[str]:
        """Upload files to remote host if needed. Returns None on failure. Return remote path."""
        return path

    async def _remove_uploaded_file(self, uploaded_path: str) -> None:
        """Remove a file _upload_file put on a remote host; nothing is uploaded here."""
        return None

    async def _run_command(self, command: list[str]) -> Tuple[int, str]:
        """Return the command and it's output"""
        proc = await asyncio.create_subprocess_exec(
            *command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await proc.communicate()
        logger.debug(f"Command {command} exited with code {proc.returncode}")
        result_text = f"STDOUT: {stdout.decode()} STDERR: {stderr.decode()}"
        if proc.returncode is None:
            return (254, result_text)
        return (proc.returncode, result_text)

    @staticmethod
    def _note_job_failure(job_id: str, faxstat_output: str) -> None:
        """Note why HylaFAX gave up on ``job_id``, from its faxstat -d line.

        The line's last column (Status) holds the call result for a failed
        job, e.g. "No carrier detected" or "Busy signal detected"."""
        line = next(
            (
                line
                for line in faxstat_output.splitlines()
                if re.match(rf"^\s*{re.escape(job_id)}\s", line)
            ),
            None,
        )
        note_fax_failure(
            f"HylaFAX job {job_id}: {line.strip() if line else 'no faxstat line'}"
        )

    async def _send_fax(
        self,
        destination: str,
        path: str,
        dest_name: Optional[str] = None,
        blocking: bool = False,
    ) -> bool:
        if self.host is None:
            raise Exception("Can not send fax without a host to fax from")
        modems = await self._usable_modems(destination)
        if not modems:
            # Fail now so the next backend gets the fax, rather than queueing
            # a job no modem will pick up and waiting out the send timeout.
            return False
        host_strings = self._host_strings(destination, modems)
        with tempfile.NamedTemporaryFile(
            suffix=".txt", prefix="dest", mode="w+t", delete=True
        ) as f:
            logger.debug(f"Wrote phone number {destination} to {f.name}")
            f.write(destination)
            f.flush()
            os.sync()
            await asyncio.sleep(FILE_SETTLE_SECONDS)
            uploaded: list[str] = []
            try:
                uploaded_destination_file = await self._upload_file(f.name)
                if uploaded_destination_file is None:
                    return False
                uploaded.append(uploaded_destination_file)
                uploaded_path = await self._upload_file(path)
                if uploaded_path is None:
                    return False
                uploaded.append(uploaded_path)
                command = ["sendfax", "-n", f"-B{self.max_speed}"]
                # For a blocking send cycle through the fax modems until one works
                if blocking:
                    command.append("-w")
                for host_string in host_strings:
                    command.extend(
                        [
                            f"-h{host_string}",
                            uploaded_path,
                            f"-z{uploaded_destination_file}",  # It is important this is last
                        ]
                    )
                    exitcode, result_text = await self._run_command(command)
                    if exitcode != 0:
                        # A call result if it says one; otherwise sendfax
                        # itself (or the ssh hop to it) broke.
                        note_fax_failure(
                            f"HylaFAX sendfax: {result_text}",
                            otherwise=FAILURE_OUR_SIDE,
                        )
                        continue
                    if not blocking:
                        return True
                    else:
                        # Regex to match the job id
                        pattern = r"request id is (\d+)"

                        match = re.search(pattern, result_text, re.MULTILINE)

                        # Extracting the job ID
                        if match:
                            job_id = match.group(1)
                            logger.debug(f"Job ID: {job_id}")
                            exit_code, result_text = await self._run_command(
                                ["faxstat", "-d"]
                            )
                            if exit_code != 0:
                                note_fax_failure(
                                    f"HylaFAX faxstat failed: {result_text}",
                                    FAILURE_OUR_SIDE,
                                    classify=False,
                                )
                                continue
                            # Regular expression pattern to check if the job ID succeeded
                            pattern = rf"^{job_id}\s+\d+\s+D\b"

                            match = re.search(pattern, result_text, re.MULTILINE)

                            # Checking if the job succeeded
                            if match:
                                logger.info(f"Job ID {job_id} succeeded.")
                                return True
                            else:
                                logger.warning(f"Job ID {job_id} did not succeed.")
                                self._note_job_failure(job_id, result_text)
                                return False
                        else:
                            logger.warning("No job ID found.")
                            note_fax_failure(
                                f"HylaFAX sendfax gave no job id: {result_text}",
                                FAILURE_OUR_SIDE,
                                classify=False,
                            )
                            return False
                return False
            finally:
                # sendfax has stored its own copy on the fax server once it returns.
                for uploaded_file in uploaded:
                    await self._remove_uploaded_file(uploaded_file)


class SshHylaFaxClient(HylaFaxClient):
    """HylaFaxClient that uses ssh to connect to a remote host, this is useful
    since the default ftp is... less than ideal (and does not do well with NAT)"""

    username = os.getenv("USERNAME", "idk")
    remote_host: Optional[str]
    # paramiko's connect, handshake and each sftp read; its defaults wait forever.
    ssh_timeout_s = 30.0

    def _create_ssh_client(self) -> SSHClient:
        if self.remote_host is None:
            raise Exception("Can not send fax without a host to fax from")
        from paramiko import SSHClient
        from paramiko.client import AutoAddPolicy

        ssh = SSHClient()
        ssh.load_system_host_keys()
        ssh.set_missing_host_key_policy(AutoAddPolicy)
        ssh.connect(
            self.remote_host,
            timeout=self.ssh_timeout_s,
            banner_timeout=self.ssh_timeout_s,
            auth_timeout=self.ssh_timeout_s,
        )
        return ssh

    def _create_async_ssh_client(self):
        if self.remote_host is None:
            raise Exception("Can not send fax without a host to fax from")
        # Set known_hosts to none to skip ssh key check since we're all inside VPN
        return asyncssh.connect(self.remote_host, known_hosts=None)

    async def _upload_file(self, path: str) -> Optional[str]:
        ssh = await _off_loop(self._create_ssh_client)()
        target = f"/tmp/{self.username}/{path}"
        # Avoid //s
        if path[0] == "/":
            target = f"/tmp/{self.username}{path}"
        try:
            sftp_client = await _off_loop(ssh.open_sftp)()
            channel = sftp_client.get_channel()
            if channel is not None:
                channel.settimeout(self.ssh_timeout_s)
            # Make the remote directory if needed.
            dir = os.path.dirname(target)
            exit_code, _result_text = await self._run_command(["mkdir", "-p", dir])
            if exit_code != 0:
                logger.warning("Failed to make dir")
                return None
            await _off_loop(sftp_client.put)(path, target)
            return target
        except Exception as e:
            logger.error(
                f"Error during upload: {e} sending remote file {path} to {target} on {self.remote_host}"
            )
            # A partly written copy is still a copy of the fax.
            await self._remove_uploaded_file(target)
            return None

    async def _remove_uploaded_file(self, uploaded_path: str) -> None:
        exit_code, _result_text = await self._run_command(["rm", "-f", uploaded_path])
        if exit_code != 0:
            logger.warning(f"Failed to remove {uploaded_path} on {self.remote_host}")

    async def _run_command(self, command: list[str]) -> Tuple[int, str]:
        try:
            async with self._create_async_ssh_client() as conn:
                process = conn.run(" ".join(shlex.quote(c) for c in command))
                result = await process
                exit_code: int = result.exit_status
                result_text = f"STDOUT: {result.stdout} STDERR: {result.stderr}"
                if exit_code != 0:
                    logger.warning(f"Remote command {command} failed: {result}")
                else:
                    logger.debug(f"Remote command {command} succeeded")
                return (exit_code, result_text)
        except Exception as e:
            logger.error(f"Error sending command {command} -- {e}")
            return (254, f"{e} from {command}")


class FaxyMcFaxFace(SshHylaFaxClient):
    base_cost = 0
    cost_per_page = 1
    host = "localhost"
    remote_host = os.getenv("FAXYMCFAXFACE_HOST")
    max_speed = 9600
    default_modem = "ttyACM0"
    modem_health_service = FAXY_MODEM_HEALTH_SERVICE
    # IAX is... not working great right now
    # modem_mapping = {"1800": ["ttyIAX0"], "1844": ["ttyIAX0"], "1877": ["ttyIAX0"], "1888": ["ttyIAX0"]}


#: How long one backend may take over both its attempts (each is itself held
#: to 600s by FlexibleFaxMagic._try_send) before the next backend is tried.
BACKEND_SEND_TIMEOUT_SECONDS = 1300.0

#: How long a send waits before it uploads the file it wrote the phone number
#: to, and before it removes the files it sent.
FILE_SETTLE_SECONDS = 1.0


class FlexibleFaxMagic(object):
    """Fax interface that routes to different backends and chops pages etc."""

    def __init__(self, backends: list[FaxSenderBase], max_pages: int = 10):
        self.backends = backends
        self.max_pages = max_pages

    def _add_backend(self, backend: FaxSenderBase) -> None:
        self.backends.append(backend)

    @property
    def professional_backends(self) -> list[FaxSenderBase]:
        return list(filter(lambda backend: backend.professional, self.backends))

    async def assemble_outputs(
        self,
        user_header: str,
        extra: str,
        input_paths: list[str],
        workdir: Optional[str] = None,
    ) -> list[str]:
        """Assemble the outputs into chunks of max_pages length, writing the
        headers and transmissions in workdir (the system temp directory when
        it is None)."""
        if len(input_paths) == 0:
            raise Exception(f"Empty fax request")
        # Keep track of the total pages
        total_input_pages = 0
        modified_paths = []
        # Start with converting everything into pdf & counting the pages
        tasks = []

        async def _convert_path(input_path: str) -> Tuple[Optional[str], int]:
            reader = None
            pages = 0
            try:
                # Don't double convert pdfs
                if input_path.endswith(".pdf"):
                    reader = PdfReader(input_path)
                    pages = len(reader.pages)
                    return (input_path, pages)
                else:
                    command = pandoc_convert_command(input_path)
                    await _try_pandoc_engines(command)
                    reader = PdfReader(f"{input_path}.pdf")
                    pages = len(reader.pages)
                    return (f"{input_path}.pdf", pages)
            except Exception as e:
                logger.warning(f"Skipping input {input_path} {e}")
                return (None, 0)

        for input_path in input_paths:
            task = asyncio.create_task(_convert_path(input_path))
            tasks.append(task)
        modified_paths_and_counts = await asyncio.gather(*tasks)
        for modified_path, page_count in modified_paths_and_counts:
            if page_count > 0 and modified_path:
                modified_paths.append(modified_path)
                total_input_pages += page_count
        if len(modified_paths) == 0:
            raise Exception(f"Rejected all inputs from {input_paths}")
        # How many transmissions it takes, rounding up: a page count that
        # fills the last one exactly doesn't get another holding only a cover.
        number_of_transmissions = -(-total_input_pages // self.max_pages)
        results: list[str] = []
        # Iterate through making the chunks
        input_index = 0
        current_input_file = PdfReader(modified_paths[0])
        index_in_current_file = 0
        for i in range(1, number_of_transmissions + 1):
            # Compute the number of pages in this transmission.
            x_pages = self.max_pages
            if i == number_of_transmissions:
                x_pages = total_input_pages - self.max_pages * (i - 1)
            # Write out the header
            header_path = ""
            with tempfile.NamedTemporaryFile(
                suffix=".txt", prefix="header", mode="w+t", delete=False, dir=workdir
            ) as t:
                header = f"""This part of transmission {user_header} which is transmission {i} of {number_of_transmissions} with {x_pages}  pages in this transmission in addition to the cover page [this page]. {extra}"""
                t.write(header)
                t.flush()
                command = pandoc_convert_command(t.name)
                await _try_pandoc_engines(command)
                header_path = f"{t.name}.pdf"
            with tempfile.NamedTemporaryFile(
                suffix=".pdf", prefix="combined", mode="w+t", delete=False, dir=workdir
            ) as t:
                results.append(t.name)
                w = PdfWriter()
                header_reader = PdfReader(header_path)
                w.add_page(header_reader.pages[0])
                transmission_page_count = 0
                while transmission_page_count < self.max_pages:
                    if index_in_current_file < len(current_input_file.pages):
                        w.add_page(current_input_file.pages[index_in_current_file])
                        transmission_page_count += 1
                        index_in_current_file += 1
                    elif input_index + 1 < len(input_paths):
                        index_in_current_file = 0
                        input_index += 1
                        current_input_file = PdfReader(modified_paths[input_index])
                    else:
                        break
                w.write(t.name)
        return results

    async def send_fax(
        self,
        input_paths: list[str],
        extra: str,
        destination: str,
        blocking: bool,
        professional: bool,
        report: Optional[FaxSendReport] = None,
    ) -> bool:
        """Send ``input_paths`` to ``destination``. When ``report`` is given
        the backends note on it why a failed send failed."""
        token = _current_report.set(report)
        try:
            return await self._send_all(
                input_paths, extra, destination, blocking, professional
            )
        finally:
            _current_report.reset(token)

    async def _send_all(
        self,
        input_paths: list[str],
        extra: str,
        destination: str,
        blocking: bool,
        professional: bool,
    ) -> bool:
        import uuid

        myuuid = uuid.uuid4()
        myuuidStr = str(myuuid)
        # Headers carry claim IDs and names, so nothing outlives the send.
        with tempfile.TemporaryDirectory(prefix="fax_send") as workdir:
            transmission_files = await self.assemble_outputs(
                myuuidStr, extra, input_paths, workdir=workdir
            )
            for transmission in transmission_files:
                r = await self._send_fax(
                    path=transmission,
                    destination=destination,
                    blocking=blocking,
                    professional=professional,
                )
                if r is False:
                    return r
            await asyncio.sleep(FILE_SETTLE_SECONDS)
        return True

    async def _try_send(
        self, backend, destination: str, path: str, blocking: bool
    ) -> bool:
        """Try sending a fax on a single backend, returns True on success."""
        r = await asyncio.wait_for(
            backend.send_fax(destination=destination, path=path, blocking=blocking),
            timeout=600,
        )
        if r is True:
            logger.info(f"Sent fax to {destination} using {backend}")
            return True
        else:
            logger.warning(f"Failed sending to {destination} using {backend}")
            return False

    async def _send_fax(
        self, path: str, destination: str, blocking: bool, professional: bool
    ) -> bool:
        page_count = len(PdfReader(path).pages)
        backends_by_cost = sorted(
            self.backends,
            key=lambda backend: backend.estimate_cost(destination, page_count),
        )
        if professional:
            backends_by_cost = sorted(
                self.professional_backends,
                key=lambda backend: backend.estimate_cost(destination, page_count),
            )
        for backend in backends_by_cost:
            # asyncio's timeout, not a thread one: this runs on the event loop,
            # where a thread timeout's exception lands in whichever task is
            # running when it fires, not necessarily this one.
            try:
                async with asyncio.timeout(BACKEND_SEND_TIMEOUT_SECONDS):
                    for attempt in range(2):
                        try:
                            logger.debug(
                                f"Calling backend {backend} (attempt {attempt + 1})"
                            )
                            if await self._try_send(
                                backend, destination, path, blocking
                            ):
                                return True
                        except Exception as e:
                            # Not a call result: a bad number was already noted
                            # (and outranks this) where it was refused, and
                            # anything else (a login page, a timeout, an ssh
                            # error) is our end breaking, not the number.
                            note_fax_failure(
                                f"{type(backend).__name__}: {e}",
                                FAILURE_OUR_SIDE,
                                classify=False,
                            )
                            if attempt == 0:
                                logger.warning(
                                    f"Error {e} sending fax on {backend}, retrying once"
                                )
                            else:
                                logger.warning(
                                    f"Error {e} sending fax on {backend}, moving on to next backend"
                                )
            except TimeoutError:
                # Only the block's own timeout gets here: the attempts above
                # catch everything they raise.
                note_fax_failure(
                    f"{type(backend).__name__}: no answer within "
                    f"{BACKEND_SEND_TIMEOUT_SECONDS:g}s",
                    FAILURE_OUR_SIDE,
                    classify=False,
                )
                logger.warning(
                    f"Timed out sending fax on {backend}, moving on to next backend"
                )

        logger.warning(f"Unable to send fax to {destination} using {self.backends}")
        return False


flexible_fax_magic = FlexibleFaxMagic([FaxyMcFaxFace()])

# Add Sonic if we can support it
try:
    s = SonicFax()
    flexible_fax_magic._add_backend(s)
except Exception:
    logger.debug("SonicFax init failed, skipping backend")
