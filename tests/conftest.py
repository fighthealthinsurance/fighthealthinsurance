"""
Pytest configuration for the test suite.

Sets up environment variables needed for tests to match tox configuration.
"""

import os
import shutil
import ssl
import subprocess
import tempfile
import urllib.error
import urllib.request

import pytest
from django.test import override_settings

# Set TESTING=True to match tox.ini configuration
# This is needed for SessionRequiredMixin and other test-aware code
os.environ["TESTING"] = "True"


def _has_ssl_intercepting_proxy() -> bool:
    """Detect environments where api.stripe.com can't be reached with a valid
    certificate.

    Covers env-var-configured proxies, transparent SSL-intercepting proxies
    (which set no proxy env vars), and fully firewalled sandboxes. The E2E
    Stripe tests can't pass in any of those, so they should skip rather than
    fail on connect.

    The probe verifies against the Stripe SDK's bundled CA file — the same
    bundle the SDK uses at request time. A sandbox that injects its MITM CA
    into the *system* trust store would otherwise pass a default-context
    probe while every real SDK call still fails certificate verification.
    """
    try:
        import stripe

        ssl_context = ssl.create_default_context(cafile=stripe.ca_bundle_path)
    except Exception:
        ssl_context = ssl.create_default_context()
    try:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler(),
            urllib.request.HTTPSHandler(context=ssl_context),
        )
        opener.open("https://api.stripe.com", timeout=5)
        return False
    except urllib.error.HTTPError:
        # An HTTP error status still means we reached Stripe with a valid
        # TLS handshake; only transport/verification failures mean blocked.
        return False
    except (ssl.SSLError, ssl.SSLCertVerificationError, urllib.error.URLError, OSError):
        return True


# The Stripe end-to-end tests need STRIPE_TEST_SECRET_KEY and a reachable
# api.stripe.com. Deciding that used to happen HERE, at import, with a real
# HTTPS request whenever the key was in the environment: running any test at
# all from a shell that happened to hold the key contacted Stripe before a
# single test ran (review; the hermeticity rule in AGENTS.md). The decision is
# now made lazily, once per process, the first time a test carrying the marker
# is about to run. A test that never touches Stripe never triggers it.
STRIPE_E2E_MARKER = "stripe_e2e"
skip_if_stripe_ssl_blocked = pytest.mark.stripe_e2e

_stripe_e2e_decided = False
_stripe_e2e_skip_reason: str | None = None


def _stripe_e2e_skip_reason_lazy() -> str | None:
    """Why a Stripe E2E test should be skipped, or None to run it. Decided once."""
    global _stripe_e2e_decided, _stripe_e2e_skip_reason
    if not _stripe_e2e_decided:
        if not os.environ.get("STRIPE_TEST_SECRET_KEY"):
            _stripe_e2e_skip_reason = (
                "Stripe not configured (STRIPE_TEST_SECRET_KEY unset)"
            )
        elif _has_ssl_intercepting_proxy():
            _stripe_e2e_skip_reason = "SSL-intercepting proxy blocks api.stripe.com"
        else:
            _stripe_e2e_skip_reason = None
        _stripe_e2e_decided = True
    return _stripe_e2e_skip_reason


# Tests that render a real PDF through pandoc (fax assembly) need more than the
# pandoc binary: they need one of the PDF engines _try_pandoc_engines tries,
# plus the LaTeX packages pandoc's template loads. A machine with pandoc but no
# TeX (or TeX without lmodern) used to run these tests and fail with only a
# "Failed ... with all engines" warning to go on. The probe renders a one-line
# file with the production command and engine list, lazily and once per
# process, and the skip reason carries pandoc's own error. Under CI the probe
# never skips: CI installs TeX, so a broken install there must fail the tests
# rather than quietly drop them.
PANDOC_PDF_MARKER = "pandoc_pdf"
skip_if_pandoc_cannot_make_pdf = pytest.mark.pandoc_pdf

_pandoc_pdf_decided = False
_pandoc_pdf_skip_reason: str | None = None


def _run_pandoc(command: list[str]) -> subprocess.CompletedProcess | None:
    """Run a pandoc render, or return None if it could not finish."""
    try:
        return subprocess.run(command, capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        return None


def _pandoc_pdf_failure(probe_path: str) -> str | None:
    """None if pandoc renders probe_path to a PDF with any engine production
    tries, else pandoc's error for its default engine, trimmed to the line
    that names the cause (LaTeX errors start with "!")."""
    from fighthealthinsurance.utils import (
        PANDOC_PDF_ENGINES,
        pandoc_convert_command,
        pandoc_engine_args,
    )

    command = pandoc_convert_command(probe_path)
    for engine in PANDOC_PDF_ENGINES:
        result = _run_pandoc(command + pandoc_engine_args(engine))
        if result is not None and result.returncode == 0:
            return None
    result = _run_pandoc(command)
    if result is None:
        return "pandoc did not finish"
    lines = [line.strip() for line in result.stderr.splitlines() if line.strip()]
    for line in lines:
        if line.startswith("!"):
            return line
    return lines[-1] if lines else f"pandoc exited {result.returncode}"


def _pandoc_pdf_skip_reason_lazy() -> str | None:
    """Why a test that renders a PDF with pandoc should be skipped, or None to
    run it. Decided once per process."""
    global _pandoc_pdf_decided, _pandoc_pdf_skip_reason
    if not _pandoc_pdf_decided:
        if shutil.which("pandoc") is None:
            _pandoc_pdf_skip_reason = "pandoc is not installed"
        else:
            with tempfile.TemporaryDirectory() as probe_dir:
                probe_path = os.path.join(probe_dir, "probe.txt")
                with open(probe_path, "w") as f:
                    f.write("Probe\n")
                failure = _pandoc_pdf_failure(probe_path)
            if failure is not None:
                _pandoc_pdf_skip_reason = (
                    f"pandoc cannot render a PDF with any engine ({failure}); "
                    "install texlive and lmodern (see docs/local-development.md)"
                )
        _pandoc_pdf_decided = True
    if os.environ.get("CI"):
        return None
    return _pandoc_pdf_skip_reason


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        f"{STRIPE_E2E_MARKER}: end-to-end test against the live Stripe test API; "
        "skipped unless STRIPE_TEST_SECRET_KEY is set and api.stripe.com is "
        "reachable, decided lazily the first time such a test is about to run",
    )
    config.addinivalue_line(
        "markers",
        "real_ocr: reads with the real OCR; without it, sync tests stand OCR in "
        "with an empty reading (tests/sync/conftest.py)",
    )
    config.addinivalue_line(
        "markers",
        f"{PANDOC_PDF_MARKER}: renders a real PDF with pandoc; skipped (outside "
        "CI) when no PDF engine on this machine can, decided lazily the first "
        "time such a test is about to run",
    )


def _as_sendable(value):
    """value if xdist can send it between processes as it is, else its repr.

    Exact types: execnet refuses subclasses too, such as a StrEnum member.
    """
    if value is None or type(value) in (str, int, float, bool):
        return value
    return repr(value)


@pytest.hookimpl(wrapper=True)
def pytest_report_to_serializable():
    """Let subTest(day=some_date) run under xdist.

    pytest 9.0 reports each subTest with its arguments, and an xdist worker
    fails the test with a DumpError if one is a date, an enum or a model
    instance. pytest 9.1 fixes this (pytest #13963), so drop this hook once
    seleniumbase's pin lets us have it.
    """
    data = yield
    context = data.get("_subtest.context") if data else None
    if context:
        context["msg"] = _as_sendable(context["msg"])
        context["kwargs"] = {
            name: _as_sendable(value) for name, value in context["kwargs"].items()
        }
    return data


def pytest_terminal_summary(terminalreporter):
    """Show the first failure of each test that passed only on a retry.

    tox retries once in some suites, and pytest-rerunfailures shows such a
    test as an R and says no more, so a flaky one stays unseen. A test that
    failed both times is in pytest's own list of failures.
    """
    stats = terminalreporter.stats
    failed = {r.nodeid for key in ("failed", "error") for r in stats.get(key, ())}
    retried = [r for r in stats.get("rerun", ()) if r.nodeid not in failed]
    if not retried:
        return
    terminalreporter.section("passed only on a retry")
    for report in retried:
        terminalreporter.section(report.nodeid, sep="_")
        terminalreporter.write_line(report.longreprtext)


def pytest_runtest_setup(item):
    if item.get_closest_marker(STRIPE_E2E_MARKER) is not None:
        reason = _stripe_e2e_skip_reason_lazy()
        if reason:
            pytest.skip(reason)
    if item.get_closest_marker(PANDOC_PDF_MARKER) is not None:
        reason = _pandoc_pdf_skip_reason_lazy()
        if reason:
            pytest.skip(reason)


skip_if_no_pandoc = pytest.mark.skipif(
    shutil.which("pandoc") is None,
    reason="pandoc is not installed",
)

# Tests that OCR a page need tesseract. CI installs it, so there they never
# skip: a broken install must fail them rather than quietly drop them.
skip_if_no_tesseract = pytest.mark.skipif(
    shutil.which("tesseract") is None and not os.environ.get("CI"),
    reason="tesseract is not installed",
)

skip_if_no_nice_api_key = pytest.mark.skipif(
    not os.environ.get("NICE_API_KEY"),
    reason="NICE_API_KEY environment variable is not set",
)


@pytest.fixture(autouse=True)
def _no_plan_document_matching():
    """Pin PLAN_DOCUMENT_MATCHING_ENABLED off for every suite.

    tox passes the environment through, so a developer's exported flag
    would have extraction and appeal generation match the plan-document
    corpus, with model calls, in any suite. A test that wants the
    behaviour wraps itself in override_settings(PLAN_DOCUMENT_MATCHING_ENABLED=True),
    which wins over this outer override.
    """
    with override_settings(PLAN_DOCUMENT_MATCHING_ENABLED=False):
        yield


@pytest.fixture(autouse=True)
def _clear_pa_resolver_cache():
    """Reset the PA-requirement regex-resolver cache between tests.

    ``fighthealthinsurance.pa_requirements._regex_candidates`` is an
    ``lru_cache``d helper keyed on a 5-minute time bucket. Without this
    fixture, candidates that were registered as ``InsuranceCompany`` rows
    by test A leak into test B (because both run inside the same bucket),
    causing flaky resolver hits. The import is local so test runs that
    never touch the PA module don't pay an import cost.
    """
    try:
        from fighthealthinsurance.pa_requirements import _regex_candidates
    except Exception:
        yield
        return
    _regex_candidates.cache_clear()
    yield
    _regex_candidates.cache_clear()


@pytest.fixture(autouse=True)
def _stub_denied_items_analysis_dispatch():
    """Stub the denied-items analysis Ray dispatch for the whole suite.

    ``OngoingChatConsumer.disconnect`` enqueues analysis on a detached Ray
    actor. In tests there is no Ray cluster, so the first unpatched chat
    disconnect would lazily start an in-process Ray instance whose detached
    actor crash-loops against the test database and eventually hard-kills
    the pytest process mid-suite. Tests that assert on dispatch behavior
    patch the same attribute themselves; their innermost patch wins.
    """
    from unittest.mock import patch as _patch

    try:
        with _patch(
            "fighthealthinsurance.denied_items_analysis_actor_ref.denied_items_analysis_actor_ref"
        ) as mock_ref:
            mock_ref.get.run_analysis.remote.return_value = None
            yield
    except (ImportError, AttributeError):
        yield


def _rollback_leaked_transactions() -> None:
    """Roll back any transaction left open on the calling thread's connections.

    Runs inside the thread that owns the connections -- a sqlite connection may
    only be rolled back from its own thread.
    """
    from django.db import connections

    for conn in connections.all(initialized_only=True):
        try:
            raw = conn.connection
            # in_transaction is sqlite's; other backends just fall through.
            if raw is None or not raw.in_transaction:
                continue
            # Reset Django's own transaction bookkeeping first: a block that
            # never unwound leaves in_atomic_block set, and rollback() refuses
            # to run inside one. needs_rollback is deliberately left alone --
            # rollback() clears it itself once it succeeds, so a rollback that
            # raises leaves the connection honestly marked as still dirty.
            conn.in_atomic_block = False
            conn.savepoint_ids = []
            conn.atomic_blocks = []
            conn.rollback()
            conn.set_autocommit(True)
        except Exception:
            # Best effort: a connection we can't reset is no worse than the
            # one we started with.
            pass


@pytest.fixture(autouse=True)
def _settle_thread_sensitive_db_work():
    """Drain asgiref's shared thread-sensitive executor at the end of each test.

    In a plain ``async def`` test (nothing wraps it in ``async_to_sync``), the
    native async ORM and ``database_sync_to_async`` both run their sync body on
    asgiref's process-wide ``SyncToAsync.single_thread_executor``. Two things
    leak out of a test that way:

    * a call whose awaiting task was abandoned when the test's event loop closed
      keeps running there afterwards, so its queries can still be in flight
      during the next test, and
    * that thread's connection can be left mid-transaction -- an ``atomic``
      whose COMMIT failed against a lock the main thread held, say. Django never
      closes an in-memory sqlite connection (closing would destroy the
      database), so ``close_old_connections`` doesn't drop the broken one the
      way it would in production, and nothing else clears it.

    Either one holds a sqlite table lock, and shared-cache sqlite answers a
    conflicting lock with an immediate "database table is locked" rather than
    honouring the busy timeout. The next ``transaction=True`` test then dies in
    its teardown flush ("Database ... couldn't be flushed") and the rows that
    flush failed to delete leak into every test after it.

    The executor is a single-worker FIFO queue, so waiting on one task of our
    own is exactly a barrier: every call queued ahead of it has finished by the
    time it runs. The task then rolls back whatever was left open.

    ``_drain_fire_and_forget_threads`` requests this fixture so that the two run
    in the right order: teardown is the reverse of setup, so those threads are
    joined first and the DB work they queued onto this same executor is drained
    here. Pytest orders same-scope autouse fixtures with no dependency between
    them arbitrarily, so the request is what makes that hold -- not the order
    they appear in this file.
    """
    yield
    try:
        from asgiref.sync import SyncToAsync
    except Exception:
        return
    executor = getattr(SyncToAsync, "single_thread_executor", None)
    if executor is None:
        return
    try:
        executor.submit(_rollback_leaked_transactions).result(timeout=10.0)
    except Exception:
        # Draining is best effort: if the queued work is itself blocked on a
        # lock this test still holds, timing out leaves us no worse off.
        pass


@pytest.fixture(autouse=True)
def _drain_fire_and_forget_threads(_settle_thread_sensitive_db_work):
    """Drain fire-and-forget background threads at the end of each test.

    ``fire_and_forget_in_new_threadpool`` runs coroutines -- often sqlite writes,
    e.g. chooser task prefill or chat context summaries -- in detached daemon
    threads. If one outlives the test that started it, its DB work can hold a
    table lock during the next test's fixture load, surfacing as a flaky
    "database table is locked" in the parallel integration suite. Joining outstanding
    threads at teardown (which runs before the next class's setUpClass) keeps
    that work inside the test that started it. The per-thread timeout is a safety
    cap; leaked threads normally finish in milliseconds.

    Requests ``_settle_thread_sensitive_db_work`` only for the ordering: these
    threads queue their DB work onto that same executor, so they must be joined
    before it is drained, and requesting the fixture is what puts this teardown
    ahead of that one.
    """
    yield
    try:
        from fighthealthinsurance.utils import join_fire_and_forget_threads
    except Exception:
        return
    join_fire_and_forget_threads(timeout=10.0)


@pytest.fixture(autouse=True)
def _no_health_news_feeds():
    """No page load in any suite reaches kffhealthnews.org.

    Several tests load /other-resources on the way to something else, and
    the test configurations use DummyCache, so each of those would fetch
    three feeds for real. With the feed table emptied there is nothing to
    fetch. tests/sync/test_health_news.py puts the real table back for
    itself and fakes the network.
    """
    from unittest.mock import patch

    with patch("fighthealthinsurance.health_news.FEEDS", {}):
        yield


@pytest.fixture(autouse=True)
def _no_citation_registry_lookups():
    """No test reaches doi.org, NCBI or eCFR to check a citation.

    Citation generation now checks the identifiers in model-written
    citations against those registries (ml/citation_verification.py), and
    many tests feed backends that return DOIs. The checks are off unless a
    test turns them on; tests/parallel-unit/test_citation_verification.py does,
    with the network faked.
    """
    from unittest.mock import patch

    try:
        from fighthealthinsurance.ml import citation_verification
    except Exception:
        yield
        return
    with patch.object(citation_verification, "checks_enabled", return_value=False):
        yield


@pytest.fixture(autouse=True)
def _no_rxnav_lookups():
    """No test asks rxnav.nlm.nih.gov about a drug name.

    A PubMed search first checks whether its words name a drug, so tests about
    something else reached RxNav on the way. It answers here that they do not;
    tests/parallel-unit/test_rxnorm_tools.py puts its own replies in.
    """
    from unittest.mock import patch

    from tests.nih_fakes import rxnav_reply

    try:
        from fighthealthinsurance.rxnorm_tools import RxNormTools
    except Exception:
        yield
        return
    with patch.object(RxNormTools, "_fetch_json", rxnav_reply):
        yield


@pytest.fixture(autouse=True)
def _fresh_spend_ledger():
    """Each test starts with no recorded provider spend and no pauses
    (ml/spend.py keeps them in process memory when its worker is off)."""
    try:
        from fighthealthinsurance.ml import spend, typesafe
    except Exception:
        yield
        return
    spend._ledger.reset_for_tests()
    # TypeSafe's cooldown after a refusal is process-wide too.
    typesafe.reset_cooldown_for_tests()
    yield
    spend._ledger.reset_for_tests()
    typesafe.reset_cooldown_for_tests()
    # The worker is a daemon thread with no way to stop it: once a test
    # starts it (FHI_SPEND_BACKGROUND=True without stubbing _ensure_worker),
    # it keeps ticking for the rest of the process, under every later test.
    # So report it on every test after, where a rerun can't make it pass:
    # the first test to fail this way is the one that started it.
    worker = spend._ledger._thread
    if worker is not None and worker.is_alive():
        pytest.fail(
            "The ml/spend.py ledger worker thread is running. A test turned "
            "on FHI_SPEND_BACKGROUND without patching "
            "spend._Ledger._ensure_worker; the first test to fail this way "
            "started it."
        )
