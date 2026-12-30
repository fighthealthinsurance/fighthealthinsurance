"""check_links: the chat checks a link works before giving it to someone.

Hermetic: every test hands the checker a fake fetch and a fake SSRF
validator, or a fake name lookup, so nothing here touches the network or DNS.
One test connects to a server it starts itself on this machine.
"""

import asyncio
import re
import socket
from typing import Dict, Tuple
from unittest.mock import AsyncMock, patch

import aiohttp
import pytest

from fighthealthinsurance.chat.tools import CHECK_LINKS_REGEX, LinkCheckTool
from fighthealthinsurance.chat.tools.link_check_tool import (
    BROKEN,
    MAX_BODY_BYTES,
    MAX_CHECKS_PER_SESSION,
    MAX_LINKS_PER_CALL,
    UNCONFIRMED,
    WORKS,
    LinkCheck,
    _PublicAddressResolver,
    _title_of,
    _urls_from,
    check_link,
    check_links,
    format_results,
    read_page_head,
)
from fighthealthinsurance.chat.tools.patterns import contains_tool_call


def _fake_fetch(pages: Dict[str, Tuple[int, str, bytes]]):
    async def fetch_once(url: str) -> Tuple[int, str, bytes]:
        result = pages[url]
        if isinstance(result, BaseException):
            raise result
        return result

    return fetch_once


async def _allow_all(url: str) -> None:
    return None


def _validator_refusing(prefix: str, message: str):
    async def validator(url: str) -> None:
        if url.startswith(prefix):
            raise ValueError(message)

    return validator


def _page(title: str) -> bytes:
    return f"<html><head><title>{title}</title></head><body>hi</body></html>".encode()


@pytest.mark.asyncio
async def test_a_page_that_loads_works_and_reports_its_title():
    fetch = _fake_fetch({"https://a.example/": (200, "", _page("Find a Doctor | Plan"))})
    result = await check_link("https://a.example/", fetch, _allow_all)
    assert result.verdict == WORKS
    assert result.title == "Find a Doctor | Plan"


@pytest.mark.asyncio
async def test_redirects_are_followed_to_the_final_page():
    fetch = _fake_fetch(
        {
            "https://a.example/old": (301, "/new", b""),
            "https://a.example/new": (200, "", _page("New page")),
        }
    )
    result = await check_link("https://a.example/old", fetch, _allow_all)
    assert result.verdict == WORKS
    assert result.final_url == "https://a.example/new"


@pytest.mark.asyncio
async def test_a_404_is_broken():
    fetch = _fake_fetch({"https://a.example/gone": (404, "", b"")})
    assert (await check_link("https://a.example/gone", fetch, _allow_all)).verdict == BROKEN


@pytest.mark.asyncio
async def test_a_page_titled_not_found_is_broken_even_with_a_200():
    fetch = _fake_fetch({"https://a.example/x": (200, "", _page("Page Not Found"))})
    assert (await check_link("https://a.example/x", fetch, _allow_all)).verdict == BROKEN


@pytest.mark.asyncio
async def test_a_site_that_blocks_the_check_is_unconfirmed_not_broken():
    # Medicare's Plan Finder, among others, answers 403 to automated checks.
    fetch = _fake_fetch({"https://a.example/": (403, "", b"")})
    assert (await check_link("https://a.example/", fetch, _allow_all)).verdict == UNCONFIRMED


@pytest.mark.asyncio
async def test_a_timeout_is_unconfirmed():
    fetch = _fake_fetch({"https://a.example/": asyncio.TimeoutError()})
    assert (await check_link("https://a.example/", fetch, _allow_all)).verdict == UNCONFIRMED


@pytest.mark.asyncio
async def test_a_host_that_does_not_resolve_is_broken():
    validator = _validator_refusing("https://nope.example", "Cannot resolve hostname: nope.example")
    result = await check_link("https://nope.example/", _fake_fetch({}), validator)
    assert result.verdict == BROKEN
    assert "DNS" in result.detail


@pytest.mark.asyncio
async def test_a_redirect_to_a_private_address_is_refused_before_it_is_fetched():
    fetch = _fake_fetch({"https://a.example/": (302, "http://10.0.0.1/admin", b"")})
    validator = _validator_refusing("http://10.", "Cannot fetch from non-global IP address: 10.0.0.1")
    result = await check_link("https://a.example/", fetch, validator)
    assert result.verdict == BROKEN
    assert result.detail == "not a public web address"


def test_results_tell_the_model_never_to_give_a_broken_link():
    note = format_results([])
    assert "Never give a BROKEN link" in note


def test_the_call_is_recognized_as_a_tool_call():
    reply = '**check_links {"urls": ["https://a.example/"]}**'
    assert re.search(CHECK_LINKS_REGEX, reply)
    assert contains_tool_call(reply)


class _Recorder:
    def __init__(self):
        self.urls = []

    async def __call__(self, url):
        self.urls.append(url)
        return (200, "", _page("ok"))


async def _no_status(_message):
    return None


@pytest.mark.asyncio
async def test_the_tool_checks_at_most_the_per_call_limit(monkeypatch):
    monkeypatch.setattr(
        "fighthealthinsurance.chat.tools.link_check_tool.validate_url", _allow_all
    )
    recorder = _Recorder()
    tool = LinkCheckTool(_no_status, fetch_once=recorder)
    urls = [f"https://a.example/{i}" for i in range(MAX_LINKS_PER_CALL + 3)]
    note, _ = await tool.run({"urls": urls})
    assert len(recorder.urls) == MAX_LINKS_PER_CALL
    assert "WORKS" in note


@pytest.mark.asyncio
async def test_the_tool_stops_at_the_session_limit():
    recorder = _Recorder()
    tool = LinkCheckTool(
        _no_status, check_count=[MAX_CHECKS_PER_SESSION], fetch_once=recorder
    )
    note, _ = await tool.run({"urls": ["https://a.example/"]})
    assert recorder.urls == []
    assert "used its link checks" in note


@pytest.mark.asyncio
async def test_the_tool_does_nothing_without_urls():
    tool = LinkCheckTool(_no_status, fetch_once=_Recorder())
    assert await tool.run({"urls": []}) == ("", "")


class _ChunkedStream:
    """A response body that arrives in pieces, like StreamReader.read(n)."""

    def __init__(self, *chunks: bytes):
        self.chunks = list(chunks)
        self.reads = 0

    async def read(self, n: int = -1) -> bytes:
        self.reads += 1
        if not self.chunks:
            return b""
        chunk = self.chunks.pop(0)
        return chunk[:n] if n >= 0 else chunk


@pytest.mark.asyncio
async def test_a_title_split_across_chunks_is_read_whole():
    # One read() returns only what has arrived: the title can end later.
    stream = _ChunkedStream(b"<html><head><title>Page Not", b" Found</title></head>", b"<body>")
    body = await read_page_head(stream)
    assert _title_of(body) == "Page Not Found"


@pytest.mark.asyncio
async def test_reading_stops_once_the_title_has_closed():
    stream = _ChunkedStream(b"<title>Plan</title>", b"<body>rest of a big page</body>")
    await read_page_head(stream)
    assert stream.reads == 1


@pytest.mark.asyncio
async def test_reading_stops_at_the_limit_without_a_title():
    stream = _ChunkedStream(*([b"x" * 4096] * (MAX_BODY_BYTES // 4096 + 5)))
    body = await read_page_head(stream)
    assert len(body) == MAX_BODY_BYTES


def test_results_show_a_link_with_its_query():
    # Medicare's coverage pages need theirs: without lcdid it is a search page.
    url = "https://a.example/lcd.aspx?lcdid=33822"
    note = format_results([LinkCheck(url, WORKS, "HTTP 200", url, "Glucose Monitors")])
    assert f"- {url}: WORKS" in note
    assert "ends up at" not in note


def test_results_leave_out_a_username_and_password():
    url = "https://user:pw@a.example/x?y=1"
    note = format_results([LinkCheck(url, UNCONFIRMED, "HTTP 403")])
    assert "- https://a.example/x?y=1: UNCONFIRMED" in note


def test_a_fragment_alone_is_not_a_different_final_page():
    check = LinkCheck(
        "https://a.example/x?y=1#part", WORKS, "HTTP 200", "https://a.example/x?y=1"
    )
    assert "ends up at" not in format_results([check])


def test_a_link_that_cannot_be_parsed_still_gets_a_result_line():
    check = LinkCheck("https://[broken", BROKEN, "not a public web address")
    assert "- https://[broken: BROKEN" in format_results([check])


@pytest.mark.asyncio
async def test_a_redirect_keeps_the_query_of_the_page_it_ends_at():
    fetch = _fake_fetch(
        {
            "https://a.example/old": (301, "/new?id=2", b""),
            "https://a.example/new?id=2": (200, "", _page("New page")),
        }
    )
    result = await check_link("https://a.example/old", fetch, _allow_all)
    assert "ends up at https://a.example/new?id=2;" in format_results([result])


async def _verdict_for_title(title: str) -> str:
    fetch = _fake_fetch({"https://a.example/x": (200, "", _page(title))})
    return (await check_link("https://a.example/x", fetch, _allow_all)).verdict


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "title",
    [
        "20 CFR § 404.1520 - Evaluation of disability in general. | LII",
        "20 CFR 404 - FEDERAL OLD-AGE, SURVIVORS AND DISABILITY INSURANCE",
        "§ 404. Permits for dredged or fill material",
        "Legislature - Section 15-404",
        "404-555-0100 | Member Services",
        "Provider not found in your directory?",
        "Request access to your health records | Plan",
        "Access Denied: How Insurers Limit Care",
        "When will my Social Security check arrive? | SSA",
    ],
)
async def test_a_real_page_that_shares_words_with_an_error_page_works(title):
    assert await _verdict_for_title(title) == WORKS


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "title",
    [
        "404",
        "404 Not Found",
        "404 - File or directory not found.",
        "Error 404 (Not Found)!!1",
        "Site Name - 404",
        "Site Name | 404 | Agency",
        "Not Found",
        "Site Name - Not Found",
        "Oops! Not found",
        "Page not found | CMS",
        "The page cannot be found",
        "The page you requested was not found",
        "This page doesn't exist",
        "Page no longer available",
        "The page you're looking for was not found",
        "Article Not Found | Example Health",
        "Not Found · GitHub",
        "Not Found (404)",
        "File or directory not found.",
    ],
)
async def test_an_error_page_title_is_broken(title):
    assert await _verdict_for_title(title) == BROKEN


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "title",
    [
        "Just a moment...",
        "Attention Required! | Cloudflare",
        "Access Denied",
        "Access to this page has been denied.",
        "Pardon Our Interruption",
        "Agency - Security Check",
        "Verifying you are human",
        "Checking your browser...",
    ],
)
async def test_a_page_that_turns_the_checker_away_is_unconfirmed(title):
    assert await _verdict_for_title(title) == UNCONFIRMED


@pytest.mark.asyncio
async def test_a_redirect_to_a_request_access_page_is_unconfirmed():
    # eCFR does this for any section, whether or not there is one.
    fetch = _fake_fetch(
        {
            "https://a.example/x": (302, "https://unblock.example/", b""),
            "https://unblock.example/": (
                200,
                "",
                _page("Federal Register :: Request Access"),
            ),
        }
    )
    result = await check_link("https://a.example/x", fetch, _allow_all)
    assert result.verdict == UNCONFIRMED


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "errno, verdict",
    [(socket.EAI_AGAIN, UNCONFIRMED), (socket.EAI_NONAME, BROKEN)],
)
async def test_only_a_name_that_does_not_exist_is_broken(errno, verdict):
    async def validator(url: str) -> None:
        cause = socket.gaierror(errno, "lookup failed")
        raise ValueError("Cannot resolve hostname: a.example") from cause

    result = await check_link("https://a.example/", _fake_fetch({}), validator)
    assert result.verdict == verdict


@pytest.mark.parametrize(
    "given, checked",
    [
        ("www.medicare.gov/care-compare", "https://www.medicare.gov/care-compare"),
        ("a.example:8443?x=1", "https://a.example:8443?x=1"),
        ("http://a.example/", "http://a.example/"),
        ("mailto:help@a.example", "mailto:help@a.example"),
    ],
)
def test_a_link_without_its_scheme_is_checked_over_https(given, checked):
    assert _urls_from({"urls": [given]}) == [checked]


def test_a_link_given_with_and_without_its_scheme_is_checked_once():
    urls = ["a.example/x", "https://a.example/x"]
    assert _urls_from({"urls": urls}) == ["https://a.example/x"]


def _lookup_answering(*addresses: str, port: int = 443):
    """Stand in for the real name lookup under the checker's own."""
    answers = [
        {
            "hostname": "a.example",
            "host": address,
            "port": port,
            "family": socket.AF_INET6 if ":" in address else socket.AF_INET,
            "proto": 0,
            "flags": 0,
        }
        for address in addresses
    ]
    return patch.object(
        aiohttp.DefaultResolver, "resolve", AsyncMock(return_value=answers)
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "addresses", [("10.0.0.5",), ("8.8.8.8", "169.254.1.1"), ("::1",)]
)
async def test_a_name_with_a_non_public_address_is_refused(addresses):
    with _lookup_answering(*addresses):
        with pytest.raises(OSError):
            await _PublicAddressResolver().resolve("a.example", 443)


@pytest.mark.asyncio
async def test_a_name_with_only_public_addresses_is_looked_up_as_usual():
    with _lookup_answering("8.8.8.8", "2606:4700:4700::1111"):
        results = await _PublicAddressResolver().resolve("a.example", 443)
    assert [r["host"] for r in results] == ["8.8.8.8", "2606:4700:4700::1111"]


@pytest.mark.asyncio
async def test_no_connection_is_made_when_the_address_changes_after_the_check():
    # The validator let the name through; the connection's own lookup then
    # answers with this machine, where a server is listening.
    connections = []

    async def on_connect(_reader, writer):
        connections.append(1)
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(on_connect, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        with _lookup_answering("127.0.0.1", port=port):
            [result] = await check_links(
                [f"http://a.example:{port}/"], validator=_allow_all
            )
    finally:
        server.close()
    assert connections == []
    assert result.verdict == UNCONFIRMED
