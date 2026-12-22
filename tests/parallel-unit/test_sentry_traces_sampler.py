"""Probe and scrape requests are never traced; everything else is sampled.

The kubelet's probes hit /ziggy/rest/ping and the Prometheus PodMonitor hits
/metrics on a timer, around six requests a minute per pod. With every request
traced, that was a steady stream of identical transactions (and their spans)
that nobody reads. ``make_traces_sampler`` returns 0 for those paths and the
configured rate, or an incoming trace's own decision, for the rest.
"""

import os
from unittest.mock import patch

import pytest
import sentry_sdk
from sentry_sdk.integrations.asgi import SentryAsgiMiddleware
from sentry_sdk.transport import Transport

from fighthealthinsurance.sentry_filters import (
    DEFAULT_TRACES_SAMPLE_RATE,
    make_traces_sampler,
    parse_traces_sample_rate,
)


def _context(path, parent_sampled=None):
    return {
        "transaction_context": {"name": path, "op": "http.server"},
        "parent_sampled": parent_sampled,
        "asgi_scope": {"type": "http", "path": path},
    }


class TestTracesSampler:
    @pytest.mark.parametrize(
        "path", ["/ziggy/rest/ping", "/ziggy/rest/ping/", "/metrics", "/metrics/"]
    )
    def test_probe_and_scrape_paths_are_never_traced(self, path):
        assert make_traces_sampler(1.0)(_context(path)) == 0.0

    def test_probe_is_not_traced_even_when_a_parent_trace_was_sampled(self):
        sampler = make_traces_sampler(1.0)
        assert sampler(_context("/ziggy/rest/ping", parent_sampled=True)) == 0.0

    @pytest.mark.parametrize(
        "path", ["/", "/ziggy/rest/pingback", "/metrics-dashboard", "/appeal/"]
    )
    def test_other_paths_use_the_configured_rate(self, path):
        assert make_traces_sampler(0.25)(_context(path)) == 0.25

    def test_sampled_parent_trace_is_kept_whole(self):
        assert make_traces_sampler(0.1)(_context("/appeal/", True)) == 1.0

    def test_unsampled_parent_trace_stays_unsampled(self):
        assert make_traces_sampler(1.0)(_context("/appeal/", False)) == 0.0

    @pytest.mark.parametrize(
        "context",
        [None, "nope", {}, {"asgi_scope": "nope"}, {"asgi_scope": {"path": 7}}],
    )
    def test_unreadable_context_falls_back_to_the_rate(self, context):
        assert make_traces_sampler(0.5)(context) == 0.5


class TestParseTracesSampleRate:
    @pytest.mark.parametrize("value", [None, "", "   ", "lots", "nan", 0.5])
    def test_unset_or_unreadable_value_uses_the_default(self, value):
        assert parse_traces_sample_rate(value) == DEFAULT_TRACES_SAMPLE_RATE

    def test_valid_rate_is_used(self):
        assert parse_traces_sample_rate(" 0.2 ") == 0.2

    def test_zero_turns_tracing_of_ordinary_requests_off(self):
        assert parse_traces_sample_rate("0") == 0.0

    @pytest.mark.parametrize("value,expected", [("-1", 0.0), ("7", 1.0)])
    def test_out_of_range_rate_is_clamped(self, value, expected):
        assert parse_traces_sample_rate(value) == expected


class _Capture(Transport):
    def __init__(self, options=None):
        super().__init__(options)
        self.events: list = []

    def capture_envelope(self, envelope):
        for item in envelope.items:
            payload = item.payload.json
            if payload is not None:
                self.events.append(payload)


@pytest.fixture
def sentry_capture():
    """A real client with the sampler, sending to a list. SENTRY_DSN is
    removed for the test so nothing can reach a real project, and the client
    in place before is put back afterwards."""
    previous = sentry_sdk.get_client()
    env = {k: v for k, v in os.environ.items() if k != "SENTRY_DSN"}
    transport = _Capture()
    with patch.dict(os.environ, env, clear=True):
        sentry_sdk.init(
            dsn="https://public@sentry.invalid/1",
            transport=transport,
            traces_sampler=make_traces_sampler(1.0),
            default_integrations=False,
            auto_enabling_integrations=False,
        )
        try:
            yield transport
        finally:
            sentry_sdk.get_client().close()
            sentry_sdk.get_global_scope().set_client(previous)


async def _no_content_app(scope, receive, send):
    await send({"type": "http.response.start", "status": 204, "headers": []})
    await send({"type": "http.response.body", "body": b""})


async def _request(path):
    """Send one GET for ``path`` through Sentry's ASGI middleware, the layer
    DjangoIntegration wraps Django's ASGI handler in."""
    app = SentryAsgiMiddleware(_no_content_app)
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "root_path": "",
        "query_string": b"",
        "headers": [(b"host", b"www.fighthealthinsurance.com")],
        "server": ("10.0.0.1", 80),
        "client": ("10.0.0.2", 1234),
    }

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        pass

    await app(scope, receive, send)


def _transaction_names(events):
    return [e.get("transaction") for e in events if e.get("type") == "transaction"]


@pytest.mark.asyncio
async def test_probe_request_through_the_sdk_sends_no_transaction(sentry_capture):
    await _request("/ziggy/rest/ping")
    sentry_sdk.flush()
    assert _transaction_names(sentry_capture.events) == []


@pytest.mark.asyncio
async def test_ordinary_request_through_the_sdk_is_still_traced(sentry_capture):
    await _request("/appeal/")
    sentry_sdk.flush()
    names = _transaction_names(sentry_capture.events)
    assert len(names) == 1 and names[0].endswith("/appeal/")


def test_asgi_init_uses_the_sampler_and_drops_signal_spans():
    """sentry_sdk.init in asgi.py must pass the sampler rather than a flat
    traces_sample_rate (which would trace every probe again), and keep
    signal-receiver spans off."""
    import ast
    from pathlib import Path

    import fighthealthinsurance

    source = (Path(fighthealthinsurance.__file__).parent / "asgi.py").read_text()
    init_call = next(
        node
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "init"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "sentry_sdk"
    )
    keywords = {kw.arg: kw.value for kw in init_call.keywords}
    assert "traces_sample_rate" not in keywords
    assert "make_traces_sampler" in ast.unparse(keywords["traces_sampler"])
    assert "signals_spans=False" in ast.unparse(keywords["integrations"])
