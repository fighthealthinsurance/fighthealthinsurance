"""check_links: the chat checks a link works before giving it to someone.

Hermetic: every test hands the checker a fake fetch and a fake SSRF
validator, so nothing here touches the network or DNS.
"""

import asyncio
import re
from typing import Dict, Tuple

import pytest

from fighthealthinsurance.chat.tools import CHECK_LINKS_REGEX, LinkCheckTool
from fighthealthinsurance.chat.tools.link_check_tool import (
    BROKEN,
    MAX_BODY_BYTES,
    MAX_CHECKS_PER_SESSION,
    MAX_LINKS_PER_CALL,
    UNCONFIRMED,
    WORKS,
    _title_of,
    check_link,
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
